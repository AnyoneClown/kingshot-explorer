"""What the web site knows about Discord: servers, channels, roles, members, pictures.

The bot sees all of this in its cache; the web site reads it from the database
(``discord_guilds``, ``discord_channels``, ``discord_roles``, ``discord_members``,
``users.avatar_hash``) and never asks Discord itself. A full pass runs when the bot is
ready and then every few hours; gateway events (a server renamed, a channel made or
deleted, a member joining or leaving, a role given or changed, an avatar changed) keep it
current between passes. Avatars and icons are downloaded into the picture folder at the
same moments (``services/picture_store.py``). See docs/web.md.

``discord_members`` is what the site's access rests on: who is in a server decides who
may sign in and what they see, and ``is_manager`` what they may change. It is computed
here with the same function the bot's own permission checks use
(``services.server_roles.is_server_manager``).

Because access rests on it, a row must not outlive what it stands for:

- the writes of one server run one after another, in the order they were asked for
  (``_in_turn``). Discord's events are handled as separate tasks, so without this the
  delete of a member who was kicked right after joining could be committed before the
  insert of the join;
- what is written is what the bot's cache says at that moment, not what the event
  carried: a member the server no longer has is not written, nor is anything of a server
  the bot has left;
- a write that fails is not left for the next full pass, hours away: the whole server is
  saved again shortly (``_repair_later``).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from collections.abc import Callable, Iterable

from sqlalchemy import bindparam, delete, select, update

from db.models import DiscordChannel, DiscordGuild, DiscordMember, DiscordRole, GuildConfiguration, User
from services.picture_store import SERVERS, USERS, PictureStore, server_picture, user_picture
from services.server_roles import is_server_manager
from services.transactions import run_db_operation

logger = logging.getLogger(__name__)

NAME_LENGTH = 100
# Users updated per statement batch during a full pass.
AVATAR_BATCH = 500

_USERS = User.__table__
# One user's avatar, run once per user of a batch (an executemany). last_seen is set to
# itself: it updates itself on any change, and an avatar is not activity.
_SET_AVATAR = (
    update(_USERS)
    .where(_USERS.c.id == bindparam("user_key"))
    .values(avatar_hash=bindparam("new_avatar_hash"), last_seen=_USERS.c.last_seen)
)

# After a failed write the server is saved again: after these waits (seconds), one try
# each. When all of them fail too, the next full pass is what is left.
RETRY_DELAYS = (15.0, 60.0, 300.0)


def guild_record(guild: Any) -> dict[str, Any]:
    icon = getattr(guild, "icon", None)
    return {
        "guild_id": int(guild.id),
        "name": str(guild.name or guild.id)[:NAME_LENGTH],
        "icon_hash": getattr(icon, "key", None) if icon is not None else None,
        "member_count": getattr(guild, "member_count", None),
    }


def channel_record(channel: Any, can_post: Callable[[Any], bool] | None = None) -> dict[str, Any]:
    """``can_post(channel)`` says whether the bot may post there; a category holds no messages."""
    kind = getattr(getattr(channel, "type", None), "name", None) or "text"
    return {
        "channel_id": int(channel.id),
        "guild_id": int(channel.guild.id),
        "name": str(channel.name or channel.id)[:NAME_LENGTH],
        "kind": kind[:20],
        "category_id": getattr(channel, "category_id", None),
        "position": int(getattr(channel, "position", 0) or 0),
        "bot_can_post": bool(can_post(channel)) if can_post is not None and kind != "category" else None,
    }


def role_record(role: Any) -> dict[str, Any]:
    color = getattr(role, "color", None)
    return {
        "role_id": int(role.id),
        "guild_id": int(role.guild.id),
        "name": str(role.name or role.id)[:NAME_LENGTH],
        "position": int(getattr(role, "position", 0) or 0),
        "color": int(getattr(color, "value", color) or 0),
        "mentionable": bool(getattr(role, "mentionable", False)),
        "managed": bool(getattr(role, "managed", False)),
    }


def _is_everyone(role: Any) -> bool:
    """@everyone is every member, not a role to pick: its id is the server's."""
    return int(role.id) == int(role.guild.id)


def _guild_roles(guild: Any) -> list[dict[str, Any]]:
    return [role_record(role) for role in getattr(guild, "roles", None) or () if not _is_everyone(role)]


def _people(guild: Any) -> list[Any]:
    """The server's members without bots: a bot never signs in to the site."""
    return [member for member in getattr(guild, "members", None) or () if not getattr(member, "bot", False)]


def avatar_hash(user: Any) -> str | None:
    """The user's own avatar hash; None for Discord's default picture."""
    avatar = getattr(user, "avatar", None)
    return getattr(avatar, "key", None) if avatar is not None else None


class DiscordDirectoryService:
    def __init__(
        self,
        db_manager,
        pictures: PictureStore | None = None,
        *,
        can_post: Callable[[Any], bool] | None = None,
        find_guild: Callable[[int], Any] | None = None,
        retry_delays: Iterable[float] = RETRY_DELAYS,
    ):
        self._db = db_manager
        self._pictures = pictures
        # Whether the bot may post in a channel (``handlers.setup_prompts.bot_can_post``).
        self._can_post = can_post
        # ``bot.get_guild``: the server as the bot has it now, None once it has left.
        # Without it (tests, tools) every server handed in is taken as it is.
        self._find_guild = find_guild
        self._retry_delays = tuple(retry_delays)
        self._locks: dict[int, asyncio.Lock] = {}
        # Servers with a failed write, waiting to be saved again.
        self._to_repair: set[int] = set()
        self._repair_task: asyncio.Task | None = None

    async def _run(self, operation):
        return await run_db_operation(self._db, operation, retry_on_integrity_error=True)

    # --- one server's writes, in order ----------------------------------------------------

    async def _in_turn(self, guild_id: int, work: Callable[[], Any], *, left: bool = False) -> bool:
        """Do ``work()`` as this server's next write. False: it was not done, because the
        bot is no longer in the server (with ``left``: because it is in it again).

        The check is made here, when the write's turn has come, not when the event
        arrived: by then the bot may have left the server, or come back to it.
        """
        lock = self._locks.setdefault(guild_id, asyncio.Lock())
        async with lock:
            if self._find_guild is not None and (self._find_guild(guild_id) is None) is not left:
                return False
            try:
                await work()
            except Exception:
                self._repair_later(guild_id)
                raise
            return True

    def _repair_later(self, guild_id: int) -> None:
        """A write of this server failed: what the site reads may be wrong (someone who
        left still listed, a manager who is none any more), so save the server again soon."""
        if self._find_guild is None or not self._retry_delays:
            return
        self._to_repair.add(guild_id)
        if self._repair_task is None or self._repair_task.done():
            self._repair_task = asyncio.create_task(self._repair(), name="discord-directory-repair")

    async def _repair(self) -> None:
        for delay in self._retry_delays:
            await asyncio.sleep(delay)
            waiting, self._to_repair = self._to_repair, set()
            for guild_id in waiting:
                try:
                    guild = self._find_guild(guild_id)
                    if guild is None:
                        await self.mark_left(guild_id)
                    else:
                        await self.sync_guild(guild)
                except Exception:
                    # The failed write has put the server back among those waiting.
                    logger.warning("Could not save server %s again for the web site", guild_id, exc_info=True)
            if not self._to_repair:
                return
        logger.error(
            "Servers %s are not saved for the web site after %s tries; the next full pass saves them",
            sorted(self._to_repair), len(self._retry_delays),
        )
        self._to_repair.clear()

    async def close(self) -> None:
        """Stop saving servers again (the bot is closing)."""
        task, self._repair_task = self._repair_task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _mirror(self, kind: str, wanted: dict, *, complete: bool) -> None:
        """Pictures follow the database; a failure here never undoes or stops the database work."""
        if self._pictures is None:
            return
        try:
            await self._pictures.mirror(kind, wanted, complete=complete)
        except Exception:
            logger.exception("Could not update the %s pictures", kind)

    # --- servers ------------------------------------------------------------------------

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

    @staticmethod
    async def _save_roles(session, guild_id: int, records: list[dict[str, Any]], *, complete: bool) -> None:
        """Write the roles; with ``complete`` the list is all of the server's, so drop the rest."""
        ids = [record["role_id"] for record in records]
        existing = {}
        if ids:
            existing = {
                row.role_id: row
                for row in (await session.execute(select(DiscordRole).where(DiscordRole.role_id.in_(ids)))).scalars()
            }
        for record in records:
            row = existing.get(record["role_id"])
            if row is None:
                session.add(DiscordRole(**record))
            elif any(getattr(row, key) != value for key, value in record.items()):
                for key, value in record.items():
                    setattr(row, key, value)
        if complete:
            gone = delete(DiscordRole).where(DiscordRole.guild_id == guild_id)
            if ids:
                gone = gone.where(DiscordRole.role_id.not_in(ids))
            await session.execute(gone)
        await session.flush()

    @staticmethod
    async def _save_members(session, guild_id: int, members: list[Any], *, complete: bool) -> None:
        """Write who is in the server and who manages the bot there.

        The manager role is read here, in the same transaction, never from a cache: a
        role chosen a second ago must count. With ``complete`` the list is everyone in
        the server, so the rest have left.
        """
        manager_role_id = (
            await session.execute(
                select(GuildConfiguration.manager_role_id).where(GuildConfiguration.guild_id == guild_id)
            )
        ).scalar_one_or_none()
        # (manages the bot, has Manage Server itself): the second is the first without a role.
        wanted = {
            int(member.id): (is_server_manager(member, manager_role_id), is_server_manager(member, None))
            for member in members
        }
        query = select(DiscordMember).where(DiscordMember.guild_id == guild_id)
        if not complete:
            if not wanted:
                return
            query = query.where(DiscordMember.user_id.in_(list(wanted)))
        existing = {row.user_id: row for row in (await session.execute(query)).scalars()}
        for user_id, (manages, manages_server) in wanted.items():
            row = existing.get(user_id)
            if row is None:
                session.add(
                    DiscordMember(
                        guild_id=guild_id, user_id=user_id, is_manager=manages, manages_server=manages_server
                    )
                )
            elif (row.is_manager, row.manages_server) != (manages, manages_server):
                row.is_manager, row.manages_server = manages, manages_server
        if complete:
            left = [user_id for user_id in existing if user_id not in wanted]
            for start in range(0, len(left), AVATAR_BATCH):
                await session.execute(
                    delete(DiscordMember).where(
                        DiscordMember.guild_id == guild_id,
                        DiscordMember.user_id.in_(left[start : start + AVATAR_BATCH]),
                    )
                )
        await session.flush()

    @staticmethod
    def _knows_everyone(guild: Any) -> bool:
        """Whether the bot holds the server's whole member list (it asks Discord for it on start).

        Until it does, members it has not been told about must not be taken for gone.
        """
        return getattr(guild, "chunked", True) is not False

    async def sync_guild(self, guild: Any) -> bool:
        """The server's name, icon, channels, roles and members. False: the bot is no
        longer in it, so nothing was written."""
        guild_id = int(guild.id)
        if getattr(guild, "unavailable", False):
            # Discord has not sent it (an outage, a slow start): it looks like a server without
            # a name, channels or roles. What is stored stays until ``on_guild_available``.
            return True
        icon: dict[int, str | None] = {}

        async def work():
            # Read when the write's turn has come: what waited behind another write
            # saves the server as it is now.
            record = guild_record(guild)
            icon[guild_id] = record["icon_hash"]
            channels = [channel_record(channel, self._can_post) for channel in getattr(guild, "channels", [])]
            roles = _guild_roles(guild)
            members = _people(guild)
            complete = self._knows_everyone(guild)

            async def operation(session):
                await self._save_guild(session, record)
                await self._save_channels(session, guild_id, channels, complete=True)
                await self._save_roles(session, guild_id, roles, complete=True)
                await self._save_members(session, guild_id, members, complete=complete)

            await self._run(operation)

        if not await self._in_turn(guild_id, work):
            return False
        await self._mirror(SERVERS, {guild_id: server_picture(guild_id, icon[guild_id])}, complete=False)
        return True

    async def save_guild(self, guild: Any) -> None:
        """Only the server's own name and icon (after a rename)."""
        record = guild_record(guild)

        async def work():
            async def operation(session):
                await self._save_guild(session, record)
                await session.flush()

            await self._run(operation)

        if await self._in_turn(record["guild_id"], work):
            await self._mirror(
                SERVERS, {record["guild_id"]: server_picture(record["guild_id"], record["icon_hash"])}, complete=False
            )

    @staticmethod
    async def _forget(session, guild_id: int) -> None:
        await session.execute(update(DiscordGuild).where(DiscordGuild.guild_id == guild_id).values(bot_present=False))
        for model in (DiscordChannel, DiscordRole, DiscordMember):
            await session.execute(delete(model).where(model.guild_id == guild_id))

    async def mark_left(self, guild_id: int) -> None:
        """The bot is gone: keep the name for old logs; drop the channels, the roles and
        the members, who lose their access to this server on the site with them.

        Nothing is dropped when the bot is in the server (again) by the time this runs.
        """

        async def work():
            async def operation(session):
                await self._forget(session, guild_id)

            await self._run(operation)

        await self._in_turn(guild_id, work, left=True)

    # --- members and roles --------------------------------------------------------------

    async def sync_members(self, guild: Any) -> None:
        """Everyone in the server again: after a role's permissions, the manager role of
        ``/settings`` or the server's owner changed, any member may have become a manager
        or stopped being one."""
        guild_id = int(guild.id)

        async def work():
            members, complete = _people(guild), self._knows_everyone(guild)

            async def operation(session):
                await self._save_members(session, guild_id, members, complete=complete)

            await self._run(operation)

        await self._in_turn(guild_id, work)

    async def save_member(self, member: Any) -> None:
        """A member joined, or their roles changed.

        Written as the server has them when the write's turn comes; someone it no
        longer has (kicked a moment after joining) is not written at all.
        """
        if getattr(member, "bot", False) or getattr(member, "guild", None) is None:
            return
        guild, user_id = member.guild, int(member.id)
        guild_id = int(guild.id)

        async def work():
            current = member
            find_member = getattr(guild, "get_member", None)
            if callable(find_member):
                current = find_member(user_id)
                if current is None:
                    return

            async def operation(session):
                await self._save_members(session, guild_id, [current], complete=False)

            await self._run(operation)

        await self._in_turn(guild_id, work)

    async def drop_member(self, guild_id: int, user_id: int) -> None:
        """A member left, or was removed or banned (and has not come back since)."""

        async def work():
            guild = self._find_guild(guild_id) if self._find_guild is not None else None
            if guild is not None and guild.get_member(user_id) is not None:
                return

            async def operation(session):
                await session.execute(
                    delete(DiscordMember).where(DiscordMember.guild_id == guild_id, DiscordMember.user_id == user_id)
                )

            await self._run(operation)

        await self._in_turn(guild_id, work)

    async def save_role(self, role: Any) -> None:
        if getattr(role, "guild", None) is None or _is_everyone(role):
            return
        record = role_record(role)

        async def work():
            async def operation(session):
                await self._save_roles(session, record["guild_id"], [record], complete=False)

            await self._run(operation)

        await self._in_turn(record["guild_id"], work)

    # --- channels -----------------------------------------------------------------------

    async def save_channel(self, channel: Any) -> None:
        if getattr(channel, "guild", None) is None:
            return
        record = channel_record(channel, self._can_post)

        async def work():
            async def operation(session):
                await self._save_channels(session, record["guild_id"], [record], complete=False)

            await self._run(operation)

        await self._in_turn(record["guild_id"], work)

    async def drop_channel(self, channel_id: int, guild_id: int | None = None) -> None:
        """A channel was deleted. With its server's id the delete takes its turn among
        that server's writes."""

        async def work():
            async def operation(session):
                await session.execute(delete(DiscordChannel).where(DiscordChannel.channel_id == channel_id))

            await self._run(operation)

        if guild_id is None:
            await work()
        else:
            await self._in_turn(guild_id, work)

    # --- avatars ------------------------------------------------------------------------

    @staticmethod
    async def _set_avatars(session, changes: dict[int, str | None]) -> None:
        """Every change in one executemany (the driver sends them together)."""
        if changes:
            await session.execute(
                _SET_AVATAR,
                [{"user_key": user_id, "new_avatar_hash": value} for user_id, value in changes.items()],
            )

    async def save_avatar(self, user: Any) -> None:
        """A user changed their picture; stored only for users the bot already knows."""
        user_id = int(user.id)
        value = avatar_hash(user)

        async def operation(session) -> int:
            # A single execute, so the driver reports the row count (an executemany's it may not).
            result = await session.execute(_SET_AVATAR, {"user_key": user_id, "new_avatar_hash": value})
            return int(result.rowcount or 0)

        # Only for a user the bot knows: one it does not has no row and gets no file.
        if await self._run(operation):
            await self._mirror(USERS, {user.id: user_picture(user.id, value)}, complete=False)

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
        """A full pass: every server the bot is in (names, channels, roles, members), servers
        it left meanwhile, avatars.

        ``guilds`` is the list as it was when the pass began, and the pass takes a while:
        each server is looked at again when its turn comes (``sync_guild``), so one the
        bot left meanwhile is not written back after its leave was handled.
        """
        present = set()
        for guild in guilds:
            try:
                if await self.sync_guild(guild):
                    present.add(int(guild.id))
            except Exception:
                # Not saved, yet the bot is in it: what is stored of it stays.
                present.add(int(guild.id))
                logger.exception("Could not save the names of server %s", guild.id)

        if present:
            await self._forget_left(present)
        else:
            # A bot that sees no server at all has more likely lost its view of Discord
            # (a pass during a reconnect) than left every server: forgetting everyone
            # would lock all visitors out of the site. A server it really leaves is
            # handled when it leaves (``mark_left``).
            logger.warning("The bot reports no servers: nothing is marked as left in this pass")
        changed = await self.sync_avatars(find_user)
        logger.info("Saved names of %s servers; %s avatars changed", len(present), changed)
        await self.sync_pictures()

    async def _forget_left(self, present: set[int]) -> None:
        """Servers with rows that this pass did not see: the bot has left them.

        Each is forgotten in its own turn and only if the bot is not in it then: a
        server joined after the pass began was not seen by it either.
        """
        async with self._db.session() as session:
            stored = set(
                (
                    await session.execute(select(DiscordGuild.guild_id).where(DiscordGuild.bot_present.is_(True)))
                ).scalars()
            )
            for model in (DiscordChannel, DiscordRole, DiscordMember):
                stored.update((await session.execute(select(model.guild_id).distinct())).scalars())
        for guild_id in sorted(stored - present):
            try:
                await self.mark_left(guild_id)
            except Exception:
                logger.exception("Could not forget server %s, which the bot has left", guild_id)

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
