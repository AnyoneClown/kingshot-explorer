"""Who a visitor is in each Discord server: the rule every server address checks.

The site never asks Discord. The bot writes who is in each server it is in, and whether
they manage the bot there (``discord_members``, ``services/discord_directory_service.py``);
the site reads that. A visitor's servers are the ones the bot is in *and* they are in. An
owner (a bot operator) is an owner in every server the bot is in, member or not.

Nothing of this is kept in the session: it is read again for a request, with answers kept
in memory for a few seconds (``ttl_seconds``) because one page makes several requests. So
a member who left a server, or lost the manager role, loses the access within that time.

``View`` then says what a database read may return (``api/queries.py``): only rows of one
server, or only the visitor's own, unless the visitor is an owner.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from sqlalchemy import select

from api.auth import SiteUser
from db.models import DiscordGuild, DiscordMember
from services.server_roles import MANAGER, MEMBER, OWNER

# How long a visitor's servers and roles are kept in memory.
ROLE_CACHE_SECONDS = 30.0
# Visitors remembered at once; the least recently asked about goes first.
MAX_CACHED_VISITORS = 2000


@dataclass(frozen=True)
class ServerAccess:
    """One server a visitor may open, and as what."""

    id: int
    name: str | None
    icon_hash: str | None
    role: str  # OWNER, MANAGER or MEMBER
    # Whether Discord lets them manage the server itself (Administrator or Manage Server):
    # only such a manager, or an owner, may change which role manages the bot.
    manages_server: bool = False

    @property
    def manages(self) -> bool:
        return self.role in (OWNER, MANAGER)


@dataclass(frozen=True)
class View:
    """What one read may return, and how much of each row.

    ``level`` decides the columns: an owner gets everything, a manager who in their server
    added an account, a member only whether an account is their own. ``guild_id`` and
    ``own_only`` decide the rows: the accounts of one server, or the ones ``user_id`` added.
    Only an owner may read without either.
    """

    user_id: int
    level: str = MEMBER
    guild_id: int | None = None
    own_only: bool = False

    def __post_init__(self):
        if self.level != OWNER and self.guild_id is None and not self.own_only:
            raise ValueError("Only an owner may read across servers")

    @property
    def is_owner(self) -> bool:
        return self.level == OWNER

    @property
    def sees_who_added(self) -> bool:
        return self.level in (OWNER, MANAGER)

    @property
    def managed_guild_id(self) -> int | None:
        """The server whose accounts this visitor may change as its manager."""
        return self.guild_id if self.level in (OWNER, MANAGER) else None


class Access:
    def __init__(self, ttl_seconds: float = ROLE_CACHE_SECONDS, *, clock=time.monotonic):
        self._ttl = ttl_seconds
        self._clock = clock
        self._cache: dict[int, tuple[float, bool, tuple[ServerAccess, ...]]] = {}

    @staticmethod
    async def _load(session, user: SiteUser) -> tuple[ServerAccess, ...]:
        if user.is_owner:
            rows = await session.execute(
                select(DiscordGuild.guild_id, DiscordGuild.name, DiscordGuild.icon_hash)
                .where(DiscordGuild.bot_present.is_(True))
                .order_by(DiscordGuild.name, DiscordGuild.guild_id)
            )
            return tuple(ServerAccess(row.guild_id, row.name, row.icon_hash, OWNER, True) for row in rows)
        rows = await session.execute(
            select(
                DiscordGuild.guild_id,
                DiscordGuild.name,
                DiscordGuild.icon_hash,
                DiscordMember.is_manager,
                DiscordMember.manages_server,
            )
            .join(DiscordMember, DiscordMember.guild_id == DiscordGuild.guild_id)
            .where(DiscordMember.user_id == user.id, DiscordGuild.bot_present.is_(True))
            .order_by(DiscordGuild.name, DiscordGuild.guild_id)
        )
        return tuple(
            ServerAccess(
                row.guild_id,
                row.name,
                row.icon_hash,
                MANAGER if row.is_manager else MEMBER,
                bool(row.is_manager and row.manages_server),
            )
            for row in rows
        )

    async def servers(self, db, user: SiteUser) -> tuple[ServerAccess, ...]:
        """The servers this visitor may open, by name."""
        now = self._clock()
        cached = self._cache.get(user.id)
        # An answer worked out for an owner is not one for a plain visitor, and back.
        if cached is not None and cached[1] == user.is_owner and now - cached[0] < self._ttl:
            return cached[2]
        async with db.read_session() as session:
            found = await self._load(session, user)
        if self._ttl > 0:
            self._cache.pop(user.id, None)
            self._cache[user.id] = (now, user.is_owner, found)
            while len(self._cache) > MAX_CACHED_VISITORS:
                self._cache.pop(next(iter(self._cache)))
        return found

    async def server(self, db, user: SiteUser, guild_id: int) -> ServerAccess | None:
        """This visitor in one server; None when they may not open it (or there is no such server)."""
        return next((server for server in await self.servers(db, user) if server.id == guild_id), None)

    def forget(self, user_id: int | None = None) -> None:
        if user_id is None:
            self._cache.clear()
        else:
            self._cache.pop(user_id, None)
