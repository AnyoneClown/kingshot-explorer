"""Player registry service: the gift-code list.

One row of ``registered_players`` is one game account; a gift code is redeemed for every
enabled account, whichever server it belongs to, up to a limit per server
(``server_limit``) for accounts members added. The bot operators' own additions are not
limited.

An account belongs to the server it was added from (``added_in_guild_id``): that
server's roster is those accounts and nothing else. Its members see them, its managers
manage all of them, and a member manages the ones they added (see
``services.server_roles.may_manage_account``). Accounts without a server are seen and
managed by the bot's operators, and by whoever added them among their own accounts.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, fields
from typing import Any
from collections.abc import Iterable

from db.session import DatabaseManager, get_db
from repositories.discord_repositories import AccountViewerRepository, RegisteredPlayerRepository
from services.public_signup import is_public_account
from services.public_signup import read_state as read_public_signup
from services.transactions import run_db_operation

logger = logging.getLogger(__name__)


def kingdom_key(kingdom: Any) -> str | None:
    """A kingdom as profiles store it (``"795"``), or None when there is none."""
    if kingdom is None or isinstance(kingdom, bool):
        return None
    text = str(kingdom).strip()
    return text or None


@dataclass
class RosterEntry:
    """One account of the gift-code list."""

    player_id: str
    player_name: str | None = None
    player_uid: str | None = None
    kingdom: str | None = None
    castle_level: str | None = None
    enabled: bool = True
    added_by_user_id: int | None = None
    added_in_guild_id: int | None = None
    public_signup: bool = False

    @classmethod
    def from_profile(cls, player) -> RosterEntry:
        return cls(
            player_id=str(player.player_id),
            player_name=player.player_name,
            player_uid=player.player_uid,
            kingdom=player.kingdom,
            castle_level=player.castle_level,
            enabled=bool(player.enabled),
            added_by_user_id=player.added_by_user_id,
            added_in_guild_id=getattr(player, "added_in_guild_id", None),
            public_signup=bool(getattr(player, "public_signup", False)),
        )


@dataclass
class RegistrationOutcome:
    """Result of adding players to the list."""

    added: list[str] = field(default_factory=list)
    already_registered: list[str] = field(default_factory=list)
    reenabled: list[str] = field(default_factory=list)
    # Not added: the member's own limit of self-registered accounts was reached.
    over_limit: list[str] = field(default_factory=list)
    # Not added: the server already has as many accounts as its limit allows.
    over_server_limit: list[str] = field(default_factory=list)
    # Of ``already_registered``: the accounts of the server they were being added to.
    # The rest are on another list (another server's, or no server's), which is all the
    # person adding them is told.
    already_here: list[str] = field(default_factory=list)

    def add(self, more: RegistrationOutcome) -> None:
        """Join the result of another part of the same list."""
        for part in fields(self):
            getattr(self, part.name).extend(getattr(more, part.name))


@dataclass
class RemovalOutcome:
    removed: bool
    entry: RosterEntry | None = None


@dataclass
class MoveOutcome:
    """Result of moving accounts to a server."""

    moved: list[str] = field(default_factory=list)
    # Not on the list.
    missing: list[str] = field(default_factory=list)
    # Set when nothing was moved because the server has room for only this many more
    # accounts added by members.
    room: int | None = None


def order_redeem_targets(targets: list, self_registered_max: int) -> list:
    """Members' own accounts first, then accounts added in bulk.

    An account counts as self-registered when its owner added at most
    ``self_registered_max`` of the targets (a manager's alliance import is far above
    that). A code with a claim limit therefore reaches the people who enrolled
    themselves before bulk imports.
    """
    owned_counts: dict[Any, int] = {}
    for player in targets:
        owner = getattr(player, "added_by_user_id", None)
        owned_counts[owner] = owned_counts.get(owner, 0) + 1

    def tier(player) -> int:
        return 0 if owned_counts[getattr(player, "added_by_user_id", None)] <= self_registered_max else 1

    return sorted(targets, key=lambda player: (tier(player), str(player.player_id)))


def cap_per_server(targets: list, limit: int | None, operator_ids: Iterable[int] = ()) -> list:
    """The targets within their server's limit.

    In each server the ``limit`` earliest-added accounts that members added are kept;
    the rest are left out of redemption until room frees up. Accounts an operator added,
    and accounts with no recorded server, are not limited. Order is kept.
    """
    if not limit or limit <= 0:
        return list(targets)
    operators = {int(user_id) for user_id in operator_ids}

    def counted(player) -> bool:
        return (
            getattr(player, "added_in_guild_id", None) is not None
            and getattr(player, "added_by_user_id", None) not in operators
        )

    def added_order(player):
        created = getattr(player, "created_at", None)
        return (created is None, created.timestamp() if created is not None else 0.0, str(player.player_id))

    per_server: dict[int, int] = {}
    left_out: set[int] = set()
    for player in sorted((player for player in targets if counted(player)), key=added_order):
        guild_id = player.added_in_guild_id
        per_server[guild_id] = per_server.get(guild_id, 0) + 1
        if per_server[guild_id] > limit:
            left_out.add(id(player))
    if left_out:
        logger.info("%s account(s) are over their server's limit of %s and are not redeemed", len(left_out), limit)
    return [player for player in targets if id(player) not in left_out]


class PlayerRegistryService:
    """Service managing the shared gift-code list and its server rosters."""

    def __init__(
        self,
        db_manager: DatabaseManager | None = None,
        *,
        operator_ids: Iterable[int] = (),
        server_limit: int | None = None,
    ):
        self._db_manager = db_manager
        # Bot operators: their additions are not limited per server.
        self._operator_ids = frozenset(int(user_id) for user_id in operator_ids)
        self._server_limit = server_limit if server_limit and server_limit > 0 else None

    @property
    def server_limit(self) -> int | None:
        """How many accounts members may add per server (None: no limit)."""
        return self._server_limit

    def is_limited(self, user_id: int | None, guild_id: int | None) -> bool:
        """Whether what ``user_id`` adds in ``guild_id`` counts toward the server's limit."""
        return self._server_limit is not None and guild_id is not None and user_id not in self._operator_ids

    async def _get_db_manager(self):
        return self._db_manager or get_db()

    @asynccontextmanager
    async def _session(self, existing_session=None):
        if existing_session is not None:
            yield existing_session
            return

        db = await self._get_db_manager()
        async with db.session() as session:
            yield session

    async def _run(
        self,
        operation,
        *,
        session=None,
        retry_on_integrity_error: bool = False,
        isolation_level: str | None = None,
    ):
        if session is not None:
            return await operation(session)
        db = await self._get_db_manager()
        return await run_db_operation(
            db,
            operation,
            retry_on_integrity_error=retry_on_integrity_error,
            isolation_level=isolation_level,
        )

    # ------------------------------------------------------------------ profiles

    async def get_registered_players(self, enabled_only: bool = True, session: Any | None = None) -> list:
        """Every profile of the list (operator/diagnostic use)."""
        async with self._session(session) as db_session:
            return await RegisteredPlayerRepository(db_session).list(enabled_only=enabled_only)

    async def sync_player_metadata(
        self,
        player_id: str,
        player_uid: str | None = None,
        player_name: str | None = None,
        kingdom: str | None = None,
        castle_level: str | None = None,
        added_by_user_id: int | None = None,
        session: Any | None = None,
    ) -> bool:
        async def operation(db_session):
            return await RegisteredPlayerRepository(db_session).sync_metadata(
                player_id=player_id,
                player_uid=player_uid,
                player_name=player_name,
                kingdom=kingdom,
                castle_level=castle_level,
                added_by_user_id=added_by_user_id,
            )

        return await self._run(operation, session=session, retry_on_integrity_error=True)

    # --------------------------------------------------------- redemption targets

    async def get_auto_redeem_targets(
        self, session: Any | None = None, *, self_registered_max: int | None = None
    ) -> list:
        """Every enabled account within its server's limit: what a gift code is redeemed
        for, automatically or by hand (see ``cap_per_server``).

        With ``self_registered_max`` the run is ordered so members' own accounts go
        first (see ``order_redeem_targets``). The public sign-up's accounts always go last,
        and are left out while the owners have their codes switched off
        (``services/public_signup.py``).
        """
        async with self._session(session) as db_session:
            targets = await RegisteredPlayerRepository(db_session).list_auto_redeem_targets()
            public = await read_public_signup(db_session)
        if not public.redeem:
            skipped = sum(1 for player in targets if is_public_account(player))
            if skipped:
                logger.info("Public sign-up codes are switched off: %s public account(s) are not redeemed", skipped)
            targets = [player for player in targets if not is_public_account(player)]
        targets = cap_per_server(targets, self._server_limit, self._operator_ids)
        if self_registered_max is not None and self_registered_max > 0:
            targets = order_redeem_targets(targets, self_registered_max)
        # The servers' accounts first: a code with a claim limit reaches them before the
        # public sign-up's. ``sorted`` keeps the order within each group.
        return sorted(targets, key=is_public_account)

    async def get_public_signup_state(self, session: Any | None = None):
        """The owners' switches of the public sign-up (``services/public_signup.py``)."""
        async with self._session(session) as db_session:
            return await read_public_signup(db_session)

    # ------------------------------------------------------------------- rosters

    async def list_guild_roster(self, guild_id: int, session: Any | None = None) -> list[RosterEntry]:
        """A server's roster: the accounts added from it."""
        async with self._session(session) as db_session:
            players = await RegisteredPlayerRepository(db_session).list_added_in_guild(guild_id)
        return [RosterEntry.from_profile(player) for player in players]

    async def list_kingdom_roster(self, kingdom: Any, session: Any | None = None) -> list[RosterEntry]:
        """Every account of one kingdom, whichever server it belongs to (operators only)."""
        key = kingdom_key(kingdom)
        if key is None:
            return []
        async with self._session(session) as db_session:
            players = await RegisteredPlayerRepository(db_session).list_by_kingdom(key)
        return [RosterEntry.from_profile(player) for player in players]

    async def count_server_accounts(self, guild_id: int, session: Any | None = None) -> int:
        """Accounts members added in a server: what its limit counts."""
        async with self._session(session) as db_session:
            return await RegisteredPlayerRepository(db_session).count_added_in_guild(
                guild_id, excluding_owners=sorted(self._operator_ids)
            )

    async def server_room(self, user_id: int, guild_id: int | None, session: Any | None = None) -> int | None:
        """How many more accounts ``user_id`` may add in ``guild_id`` (None: no limit)."""
        if not self.is_limited(user_id, guild_id):
            return None
        return max(0, self._server_limit - await self.count_server_accounts(guild_id, session=session))

    async def list_owned_entries(self, owner_id: int, session: Any | None = None) -> list[RosterEntry]:
        """The accounts one member added."""
        async with self._session(session) as db_session:
            players = await RegisteredPlayerRepository(db_session).list_owned(owner_id)
        return [RosterEntry.from_profile(player) for player in players]

    async def list_viewed_entries(self, user_id: int, session: Any | None = None) -> list[RosterEntry]:
        """The accounts somebody else added that this member asked about (``remember_viewer``).

        Whether the member is still in an account's server is the caller's to check.
        """
        async with self._session(session) as db_session:
            players = await AccountViewerRepository(db_session).list_players(user_id)
        return [RosterEntry.from_profile(player) for player in players]

    async def remember_viewer(
        self, user_id: int, player_ids: list[str], *, keep: int, session: Any | None = None
    ) -> None:
        """Show these accounts to a member from now on; the oldest over ``keep`` go."""

        async def operation(db_session) -> None:
            await AccountViewerRepository(db_session).remember(user_id, player_ids, keep=keep)

        await self._run(operation, session=session, retry_on_integrity_error=True)

    async def forget_viewer(self, user_id: int, player_id: str, session: Any | None = None) -> None:
        """Stop showing an account somebody else added to this member."""

        async def operation(db_session) -> None:
            await AccountViewerRepository(db_session).forget(user_id, player_id)

        await self._run(operation, session=session)

    async def count_owned(self, owner_id: int, session: Any | None = None) -> int:
        async with self._session(session) as db_session:
            return await RegisteredPlayerRepository(db_session).count_owned(owner_id)

    async def get_entry(self, player_id: str, session: Any | None = None) -> RosterEntry | None:
        async with self._session(session) as db_session:
            player = await RegisteredPlayerRepository(db_session).get(str(player_id))
        return RosterEntry.from_profile(player) if player is not None else None

    async def get_entries(self, player_ids: list[str], session: Any | None = None) -> dict[str, RosterEntry]:
        """The listed accounts among ``player_ids``, by Governor ID."""
        async with self._session(session) as db_session:
            players = await RegisteredPlayerRepository(db_session).get_many(player_ids)
        return {player_id: RosterEntry.from_profile(player) for player_id, player in players.items()}

    async def set_players_enabled(
        self, player_ids: list[str], enabled: bool, session: Any | None = None
    ) -> int:
        """Switch redemption on or off for these accounts; returns how many changed."""
        if not player_ids:
            return 0

        async def operation(db_session) -> int:
            return await RegisteredPlayerRepository(db_session).set_enabled_many(player_ids, enabled)

        return await self._run(operation, session=session)

    async def disable_broken_players(self, player_ids: list[str], session: Any | None = None) -> int:
        """Stop redeeming for accounts that keep failing as invalid.

        A manager of the account's server, or whoever added it, can switch it back on in
        ``/giftadmin roster`` (or under "My accounts") once the Governor ID is fixed. Returns how many were disabled.
        """
        return await self.set_players_enabled(player_ids, False, session=session)

    async def register_players(
        self,
        profiles: list[dict[str, Any]],
        *,
        added_by_user_id: int,
        added_in_guild_id: int | None = None,
        max_owned: int | None = None,
        enable_existing: bool = False,
        public_signup: bool = False,
        session: Any | None = None,
    ) -> RegistrationOutcome:
        """Add accounts to the list from a server, within the member's own limit and the
        server's limit.

        ``profiles`` rows carry ``player_id`` plus optional ``player_uid``,
        ``player_name``, ``kingdom`` and ``castle_level``. An account is already on the
        list when a row has its Governor ID *or its game uid* (the same player stored
        under an older ID). Such a row keeps its owner and server. Only a caller who may
        manage it (it was added in ``added_in_guild_id`` or by ``added_by_user_id``; any
        row for an operator) changes anything about it: its name, kingdom and level are
        refreshed, an older ID is replaced by the one given, and ``enable_existing``
        switches it back on. Anyone else is only told it is listed: another server's row
        is not written to. ``max_owned`` caps how many accounts
        ``added_by_user_id`` may own and ``server_limit`` how many members may add in one
        server; both are counted and the rows inserted in one SERIALIZABLE transaction,
        so two concurrent additions cannot overshoot them together. A caller-supplied
        ``session`` keeps its own isolation level. ``public_signup`` marks the new rows as
        added through the public sign-up (``services/public_signup.py``): they have no server.
        """
        unique_profiles: dict[str, dict[str, Any]] = {}
        for profile in profiles:
            player_id = str(profile.get("player_id") or "").strip()
            if player_id and player_id not in unique_profiles:
                unique_profiles[player_id] = {**profile, "player_id": player_id}

        async def operation(db_session) -> RegistrationOutcome:
            players = RegisteredPlayerRepository(db_session)
            outcome = RegistrationOutcome()
            existing = await players.get_many(list(unique_profiles))
            by_uid = await players.list_by_uids(
                [str(profile.get("player_uid") or "") for profile in unique_profiles.values()]
            )
            capacity: int | None = None
            if max_owned is not None:
                capacity = max(0, max_owned - await players.count_owned(added_by_user_id))
            server_capacity: int | None = None
            if self.is_limited(added_by_user_id, added_in_guild_id):
                server_capacity = max(
                    0,
                    self._server_limit
                    - await players.count_added_in_guild(added_in_guild_id, excluding_owners=sorted(self._operator_ids)),
                )
            is_operator = added_by_user_id in self._operator_ids

            accepted: list[dict[str, Any]] = []
            refresh_only: list[dict[str, Any]] = []
            for player_id, profile in unique_profiles.items():
                listed = existing.get(player_id) or by_uid.get(str(profile.get("player_uid") or ""))
                if listed is not None:
                    outcome.already_registered.append(player_id)
                    if added_in_guild_id is not None and listed.added_in_guild_id == added_in_guild_id:
                        outcome.already_here.append(player_id)
                    may_manage = (
                        is_operator
                        or listed.added_by_user_id == added_by_user_id
                        or (added_in_guild_id is not None and listed.added_in_guild_id == added_in_guild_id)
                    )
                    if enable_existing and not listed.enabled and may_manage:
                        outcome.reenabled.append(player_id)
                    if may_manage:
                        refresh_only.append(profile)
                    continue
                if capacity is not None and len(accepted) >= capacity:
                    outcome.over_limit.append(player_id)
                    continue
                if server_capacity is not None and len(accepted) >= server_capacity:
                    outcome.over_server_limit.append(player_id)
                    continue
                accepted.append(profile)

            rows = [
                {
                    **profile,
                    "added_by_user_id": added_by_user_id,
                    "added_in_guild_id": added_in_guild_id,
                    "enabled": True,
                    "public_signup": public_signup and added_in_guild_id is None,
                }
                for profile in accepted
            ] + [
                {
                    **profile,
                    "added_by_user_id": added_by_user_id,
                    "enabled": True if profile["player_id"] in outcome.reenabled else None,
                }
                for profile in refresh_only
            ]
            if rows:
                await players.add_or_update_many(rows, overwrite_owner=False)
            outcome.added = [profile["player_id"] for profile in accepted]
            await db_session.flush()
            return outcome

        outcome = await self._run(
            operation,
            session=session,
            retry_on_integrity_error=True,
            isolation_level="SERIALIZABLE",
        )
        logger.info(
            "Gift-code list: %s added, %s already listed, %s over the personal limit, "
            "%s over the server limit (by user %s in guild %s)",
            len(outcome.added),
            len(outcome.already_registered),
            len(outcome.over_limit),
            len(outcome.over_server_limit),
            added_by_user_id,
            added_in_guild_id,
        )
        return outcome

    async def remove_players(self, player_ids: list[str], session: Any | None = None) -> int:
        """Take several accounts off the list; returns how many were on it."""
        if not player_ids:
            return 0

        async def operation(db_session) -> int:
            return await RegisteredPlayerRepository(db_session).remove_many(player_ids)

        return await self._run(operation, session=session)

    async def move_players(
        self, player_ids: list[str], guild_id: int | None, session: Any | None = None
    ) -> MoveOutcome:
        """Move accounts to a server, or to no server (``guild_id`` None). Operators only.

        The server's limit holds here too: accounts members added count toward it, so a
        move that would put more of them in the server than it may hold moves nothing
        (``room`` then says how many would fit). Counted and moved in one SERIALIZABLE
        transaction, like an addition.
        """
        wanted = list(dict.fromkeys(str(player_id) for player_id in player_ids))

        async def operation(db_session) -> MoveOutcome:
            players = RegisteredPlayerRepository(db_session)
            found = await players.get_many(wanted)
            moving = [player for player in found.values() if player.added_in_guild_id != guild_id]
            outcome = MoveOutcome(missing=[player_id for player_id in wanted if player_id not in found])
            if guild_id is not None and self._server_limit is not None:
                counted = [player for player in moving if player.added_by_user_id not in self._operator_ids]
                room = max(
                    0,
                    self._server_limit
                    - await players.count_added_in_guild(guild_id, excluding_owners=sorted(self._operator_ids)),
                )
                if len(counted) > room:
                    outcome.room = room
                    return outcome
            await players.set_guild_many([player.player_id for player in moving], guild_id)
            outcome.moved = [str(player.player_id) for player in moving]
            return outcome

        outcome = await self._run(operation, session=session, isolation_level="SERIALIZABLE")
        if outcome.moved:
            logger.info("Gift-code list: %s account(s) moved to guild %s", len(outcome.moved), guild_id)
        return outcome

    async def remove_player(self, player_id: str, session: Any | None = None) -> RemovalOutcome:
        """Take one account off the list."""

        async def operation(db_session) -> RemovalOutcome:
            players = RegisteredPlayerRepository(db_session)
            player = await players.get(str(player_id))
            if player is None:
                return RemovalOutcome(removed=False)
            entry = RosterEntry.from_profile(player)
            return RemovalOutcome(removed=await players.remove(entry.player_id), entry=entry)

        return await self._run(operation, session=session)
