"""Who a visitor is in each Discord server: the rule every server address checks.

The site never asks Discord. The bot writes who is in each server it is in, and whether
they manage the bot there (``discord_members``, ``services/discord_directory_service.py``);
the site reads that. A visitor's servers are the ones the bot is in *and* they are in. An
owner (a bot operator) is an owner in every server the bot is in, member or not.

Nothing of this is kept in the session: it is read again for a request, with answers kept
in memory for a few seconds (``ttl_seconds``) because one page makes several requests. So
a member who left a server, or lost the manager role, loses the access within that time.

The same holds for whose pictures a visitor may have (``Access.pictures``): a page asks for
dozens at once, so they are answered from one read per visitor, not one read each.
Requests that find nothing kept share a single read rather than each starting their own.

``View`` then says what a database read may return (``api/queries.py``): only rows of one
server, or only the visitor's own, unless the visitor is an owner.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import TypeVar
from collections.abc import Awaitable, Callable

from sqlalchemy import or_, select

from api.auth import SiteUser
from db.models import DiscordGuild, DiscordMember, RegisteredPlayer
from services.server_roles import MANAGER, MEMBER, OWNER

# How long a visitor's servers and roles are kept in memory.
ROLE_CACHE_SECONDS = 30.0
# Visitors remembered at once; the least recently asked about goes first.
MAX_CACHED_VISITORS = 2000

T = TypeVar("T")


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


@dataclass(frozen=True)
class Pictures:
    """Whose pictures a visitor who is not an owner may have, besides their own avatar.

    ``players``: the accounts they added or that belong to one of their servers (the
    in-game photos). ``users``: who added an account in a server they manage (that
    Discord account's avatar).
    """

    players: frozenset[str] = frozenset()
    users: frozenset[int] = frozenset()


class Access:
    def __init__(self, ttl_seconds: float = ROLE_CACHE_SECONDS, *, clock=time.monotonic):
        self._ttl = ttl_seconds
        self._clock = clock
        # kind ("servers" or "pictures") -> visitor -> (when, as an owner, answer)
        self._cache: dict[str, dict[int, tuple[float, bool, object]]] = {"servers": {}, "pictures": {}}
        self._loading: dict[tuple[str, int, bool], asyncio.Future] = {}
        self._forgotten = 0  # how many times ``forget`` ran: a read begun before it is not kept

    async def _kept(self, kind: str, user: SiteUser, load: Callable[[], Awaitable[T]]) -> T:
        """``load()``'s answer for this visitor, kept for ``ttl_seconds``; one load at a time."""
        cache = self._cache[kind]
        cached = cache.get(user.id)
        # An answer worked out for an owner is not one for a plain visitor, and back.
        if cached is not None and cached[1] == user.is_owner and self._clock() - cached[0] < self._ttl:
            return cached[2]  # type: ignore[return-value]

        key = (kind, user.id, user.is_owner)
        running = self._loading.get(key)
        if running is None:
            started, forgotten = self._clock(), self._forgotten

            async def work():
                found = await load()
                if self._ttl > 0 and forgotten == self._forgotten:
                    cache.pop(user.id, None)
                    cache[user.id] = (started, user.is_owner, found)
                    while len(cache) > MAX_CACHED_VISITORS:
                        cache.pop(next(iter(cache)))
                return found

            running = self._loading[key] = asyncio.ensure_future(work())

            def done(task: asyncio.Future) -> None:
                if self._loading.get(key) is task:
                    del self._loading[key]
                if not task.cancelled():
                    task.exception()  # read, so a failure nobody waits for is not reported as lost

            running.add_done_callback(done)
        # A request that goes away does not cancel the read the others wait for.
        return await asyncio.shield(running)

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

        async def load():
            async with db.read_session() as session:
                return await self._load(session, user)

        return await self._kept("servers", user, load)

    async def pictures(self, db, user: SiteUser) -> Pictures:
        """Whose pictures this visitor may have; an owner may have everyone's (not listed)."""
        if user.is_owner:
            return Pictures()
        servers = await self.servers(db, user)

        async def load():
            server_ids = [server.id for server in servers]
            managed = [server.id for server in servers if server.manages]
            allowed = [RegisteredPlayer.added_by_user_id == user.id]
            if server_ids:
                allowed.append(RegisteredPlayer.added_in_guild_id.in_(server_ids))
            async def read(statement) -> list:
                async with db.read_session() as session:
                    return (await session.execute(statement)).all()

            # Each on a connection of its own, at once (see ``api.queries.together``).
            reads = [read(select(RegisteredPlayer.player_id).where(or_(*allowed)).distinct())]
            if managed:
                reads.append(
                    read(
                        select(RegisteredPlayer.added_by_user_id)
                        .where(RegisteredPlayer.added_in_guild_id.in_(managed))
                        .distinct()
                    )
                )
            players, *users = await asyncio.gather(*reads)
            return Pictures(
                frozenset(row[0] for row in players),
                frozenset(row[0] for row in (users[0] if users else ()) if row[0] is not None),
            )

        return await self._kept("pictures", user, load)

    async def server(self, db, user: SiteUser, guild_id: int) -> ServerAccess | None:
        """This visitor in one server; None when they may not open it (or there is no such server)."""
        return next((server for server in await self.servers(db, user) if server.id == guild_id), None)

    def forget(self, user_id: int | None = None) -> None:
        self._forgotten += 1
        for key in [key for key in self._loading if user_id is None or key[1] == user_id]:
            del self._loading[key]  # the next request reads again
        for cache in self._cache.values():
            if user_id is None:
                cache.clear()
            else:
                cache.pop(user_id, None)
