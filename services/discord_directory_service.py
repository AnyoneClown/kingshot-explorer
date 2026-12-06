"""What Discord calls things: server and channel names, server icons, user avatars.

The bot sees all of this in its cache; the web site reads it from the database
(``discord_guilds``, ``discord_channels``, ``users.avatar_hash``) and never asks Discord
itself. A full pass runs when the bot is ready and then every few hours; gateway events
(a server renamed, a channel made or deleted, an avatar changed) keep it current between
passes. Avatars and icons are downloaded into the picture folder at the same moments
(``services/picture_store.py``). See docs/web.md.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable

from sqlalchemy import delete, select, update

from db.models import DiscordChannel, DiscordGuild, User
from services.picture_store import SERVERS, USERS, PictureStore, server_picture, user_picture
from services.transactions import run_db_operation

logger = logging.getLogger(__name__)

NAME_LENGTH = 100
# Users updated per statement batch during a full pass.
AVATAR_BATCH = 500


def guild_record(guild: Any) -> dict[str, Any]:
    icon = getattr(guild, "icon", None)
    return {
        "guild_id": int(guild.id),
        "name": str(guild.name or guild.id)[:NAME_LENGTH],
        "icon_hash": getattr(icon, "key", None) if icon is not None else None,
        "member_count": getattr(guild, "member_count", None),
    }


def channel_record(channel: Any) -> dict[str, Any]:
    kind = getattr(getattr(channel, "type", None), "name", None) or "text"
    return {
        "channel_id": int(channel.id),
        "guild_id": int(channel.guild.id),
        "name": str(channel.name or channel.id)[:NAME_LENGTH],
        "kind": kind[:20],
        "category_id": getattr(channel, "category_id", None),
        "position": int(getattr(channel, "position", 0) or 0),
    }


def avatar_hash(user: Any) -> str | None:
    """The user's own avatar hash; None for Discord's default picture."""
    avatar = getattr(user, "avatar", None)
    return getattr(avatar, "key", None) if avatar is not None else None


class DiscordDirectoryService:
    def __init__(self, db_manager, pictures: PictureStore | None = None):
        self._db = db_manager
        self._pictures = pictures

    async def _run(self, operation):
        return await run_db_operation(self._db, operation, retry_on_integrity_error=True)

    async def _mirror(self, kind: str, wanted: dict, *, complete: bool) -> None:
        """Pictures follow the database; a failure here never undoes or stops the database work."""
        if self._pictures is None:
            return
        try:
            await self._pictures.mirror(kind, wanted, complete=complete)
        except Exception:
            logger.exception("Could not update the %s pictures", kind)

    # --- servers and channels -----------------------------------------------------------

    @staticmethod
    async def _save_guild(session, record: dict[str, Any]) -> None:
        row = (
            await session.execute(select(DiscordGuild).where(DiscordGuild.guild_id == record["guild_id"]))
        ).scalar_one_or_none()
        if row is None:
            session.add(DiscordGuild(bot_present=True, **record))
            return
        for key, value in record.items():
            setattr(row, key, value)
        row.bot_present = True

    @staticmethod
    async def _save_channels(session, guild_id: int, records: list[dict[str, Any]], *, complete: bool) -> None:
        """Write the channels; with ``complete`` the list is all of the server's, so drop the rest."""
        ids = [record["channel_id"] for record in records]
        existing = {}
        if ids:
            existing = {
                row.channel_id: row
                for row in (
                    await session.execute(select(DiscordChannel).where(DiscordChannel.channel_id.in_(ids)))
                ).scalars()
            }
        for record in records:
            row = existing.get(record["channel_id"])
            if row is None:
                session.add(DiscordChannel(**record))
            elif any(getattr(row, key) != value for key, value in record.items()):
                for key, value in record.items():
                    setattr(row, key, value)
        if complete:
            gone = delete(DiscordChannel).where(DiscordChannel.guild_id == guild_id)
            if ids:
                gone = gone.where(DiscordChannel.channel_id.not_in(ids))
            await session.execute(gone)
        await session.flush()

    async def sync_guild(self, guild: Any) -> None:
        """The server's name, icon and every channel the bot can see."""
        record = guild_record(guild)
        channels = [channel_record(channel) for channel in getattr(guild, "channels", [])]

        async def operation(session):
            await self._save_guild(session, record)
            await self._save_channels(session, record["guild_id"], channels, complete=True)

        await self._run(operation)
        await self._mirror(
            SERVERS, {record["guild_id"]: server_picture(record["guild_id"], record["icon_hash"])}, complete=False
        )

    async def save_guild(self, guild: Any) -> None:
        """Only the server's own name and icon (after a rename)."""
        record = guild_record(guild)

        async def operation(session):
            await self._save_guild(session, record)
            await session.flush()

        await self._run(operation)
        await self._mirror(
            SERVERS, {record["guild_id"]: server_picture(record["guild_id"], record["icon_hash"])}, complete=False
        )

    async def mark_left(self, guild_id: int) -> None:
        """The bot is gone: keep the name for old logs, drop the channels."""

        async def operation(session):
            await session.execute(
                update(DiscordGuild).where(DiscordGuild.guild_id == guild_id).values(bot_present=False)
            )
            await session.execute(delete(DiscordChannel).where(DiscordChannel.guild_id == guild_id))

        await self._run(operation)

    async def save_channel(self, channel: Any) -> None:
        if getattr(channel, "guild", None) is None:
            return
        record = channel_record(channel)

        async def operation(session):
            await self._save_channels(session, record["guild_id"], [record], complete=False)

        await self._run(operation)

    async def drop_channel(self, channel_id: int) -> None:
        async def operation(session):
            await session.execute(delete(DiscordChannel).where(DiscordChannel.channel_id == channel_id))

        await self._run(operation)

    # --- avatars ------------------------------------------------------------------------

    @staticmethod
    async def _set_avatars(session, changes: dict[int, str | None]) -> None:
        for user_id, value in changes.items():
            # last_seen updates itself on any change; an avatar is not activity.
            await session.execute(
                update(User).where(User.id == user_id).values(avatar_hash=value, last_seen=User.last_seen)
            )

    async def save_avatar(self, user: Any) -> None:
        """A user changed their picture; stored only for users the bot already knows."""
        changes = {int(user.id): avatar_hash(user)}

        async def operation(session):
            await self._set_avatars(session, changes)

        await self._run(operation)
        # Only for a user the bot knows: one it does not has no row and gets no file.
        async with self._db.session() as session:
            known = (await session.execute(select(User.id).where(User.id == int(user.id)))).first()
        if known is not None:
            await self._mirror(USERS, {user.id: user_picture(user.id, changes[int(user.id)])}, complete=False)

    async def sync_avatars(self, find_user) -> int:
        """Refresh the avatar of every known user the bot can see; return how many changed.

        ``find_user(id)`` is ``bot.get_user``: users the bot no longer shares a server
        with keep the hash they had.
        """
        async with self._db.session() as session:
            known = {row.id: row.avatar_hash for row in await session.execute(select(User.id, User.avatar_hash))}
        changes = {}
        for user_id, stored in known.items():
            user = find_user(user_id)
            if user is None:
                continue
            current = avatar_hash(user)
            if current != stored:
                changes[user_id] = current
        items = list(changes.items())
        for start in range(0, len(items), AVATAR_BATCH):
            batch = dict(items[start : start + AVATAR_BATCH])

            async def operation(session, batch=batch):
                await self._set_avatars(session, batch)

            await self._run(operation)
        return len(changes)

    # --- everything -----------------------------------------------------------------------

    async def sync_all(self, guilds: Iterable[Any], find_user) -> None:
        """A full pass: every server the bot is in, servers it left meanwhile, avatars."""
        present = set()
        for guild in guilds:
            present.add(int(guild.id))
            try:
                await self.sync_guild(guild)
            except Exception:
                logger.exception("Could not save the names of server %s", guild.id)

        async def forget_left(session):
            statement = update(DiscordGuild).where(DiscordGuild.bot_present.is_(True))
            if present:
                statement = statement.where(DiscordGuild.guild_id.not_in(present))
            await session.execute(statement.values(bot_present=False))
            gone = delete(DiscordChannel)
            if present:
                gone = gone.where(DiscordChannel.guild_id.not_in(present))
            await session.execute(gone)

        await self._run(forget_left)
        changed = await self.sync_avatars(find_user)
        logger.info("Saved names of %s servers; %s avatars changed", len(present), changed)
        await self.sync_pictures()

    async def sync_pictures(self) -> None:
        """Every avatar and icon the database names is on disk, and nothing else is."""
        if self._pictures is None:
            return
        async with self._db.session() as session:
            users = {row.id: user_picture(row.id, row.avatar_hash) for row in await session.execute(select(User.id, User.avatar_hash))}
            servers = {
                row.guild_id: server_picture(row.guild_id, row.icon_hash)
                for row in await session.execute(select(DiscordGuild.guild_id, DiscordGuild.icon_hash))
            }
        await self._mirror(USERS, users, complete=True)
        await self._mirror(SERVERS, servers, complete=True)
