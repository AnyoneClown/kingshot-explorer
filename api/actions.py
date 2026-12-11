"""What a visitor can change from the web site.

Each action goes through the same repository or service the bot's own commands use, so
the site and the bot cannot disagree about what "switched off" or "removed" means, and
the rule for who may change an account is the bot's own (``services.server_roles``). The
bot reads this state from the database on every pass, so a change takes effect without a
restart.

Only plain database changes are made here. What needs Discord or the game (adding an
account means looking it up in the game) is handed to the bot as a job
(``services/site_jobs.py``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC

from sqlalchemy import or_, select, update

from api import queries
from api.access import View
from api.auth import SiteUser
from api.schemas import BulkResult, ReminderRow
from db.models import RegisteredPlayer
from repositories.discord_repositories import UserRepository
from services.event_scheduler_service import EventSchedulerService
from services.player_registry_service import MoveOutcome, PlayerRegistryService
from services.server_roles import may_manage_account
from services.site_jobs import ADD_PLAYERS, CATCH_UP_CODES, Job, SiteJobQueue
from services.transactions import run_db_operation

logger = logging.getLogger(__name__)

ENABLE, DISABLE, REMOVE = "enable", "disable", "remove"


@dataclass(frozen=True)
class ListLimits:
    """The bot's limits on the gift-code list (``config/bot_config.py``), read from the
    same environment variables so the site shows and applies the numbers the bot does."""

    max_self_registered: int = 3
    max_players_per_server: int | None = 500

    @classmethod
    def from_env(cls, env: dict[str, str]) -> ListLimits:
        def number(name: str, default: int) -> int:
            value = env.get(name, "").strip()
            return int(value) if value.isdigit() else default

        per_server = number("MAX_PLAYERS_PER_SERVER", 500)
        return cls(
            max_self_registered=number("MAX_SELF_REGISTERED_PLAYERS", 3),
            max_players_per_server=per_server if per_server > 0 else None,
        )


async def remember_user(db, user: SiteUser) -> None:
    """Make sure the visitor has a row in ``users`` (the accounts they add point at it)."""

    async def operation(session) -> None:
        users = UserRepository(session)
        # Someone the bot has met keeps the row the bot wrote: it knows their names better.
        if await users.get_by_id(user.id) is None:
            await users.upsert(user.id, user.username or user.name, None, user.name)

    await run_db_operation(db, operation, retry_on_integrity_error=True)


def _covers(view: View, entry) -> bool:
    """Whether the account is among those the request's address is about."""
    if view.guild_id is not None and entry.added_in_guild_id != view.guild_id:
        return False
    return not view.own_only or entry.added_by_user_id == view.user_id


async def change_players(
    db, registry: PlayerRegistryService, visitor: SiteUser, view: View, player_ids: list[str], action: str
) -> BulkResult:
    """Switch several accounts on or off, or take them off the list.

    Checked and changed in one transaction, account by account: one outside ``view``
    (another server's, or not on the list at all) is reported as not found, one the
    visitor sees but may not change as refused, and the rest are changed.
    """
    wanted = list(dict.fromkeys(player_ids))

    async def operation(session) -> BulkResult:
        entries = await registry.get_entries(wanted, session=session)
        result = BulkResult(changed=[], refused=[], not_found=[])
        for player_id in wanted:
            entry = entries.get(player_id)
            if entry is None or not _covers(view, entry):
                result.not_found.append(player_id)
            elif not may_manage_account(
                entry, user_id=view.user_id, is_owner=view.is_owner, managed_guild_id=view.managed_guild_id
            ):
                result.refused.append(player_id)
            else:
                result.changed.append(player_id)
        if result.changed and action == REMOVE:
            await registry.remove_players(result.changed, session=session)
        elif result.changed:
            await registry.set_players_enabled(result.changed, action == ENABLE, session=session)
        return result

    result = await run_db_operation(db, operation)
    if result.changed:
        logger.info(
            "Site: user %s (%s) %s %s account(s) (server %s): %s",
            visitor.id, visitor.name, action, len(result.changed), view.guild_id, ", ".join(result.changed[:20]),
        )
    return result


async def move_players(
    registry: PlayerRegistryService, owner: SiteUser, player_ids: list[str], guild_id: int | None
) -> MoveOutcome:
    """An owner moves accounts to a server, or to none."""
    outcome = await registry.move_players(player_ids, guild_id)
    if outcome.moved:
        logger.info("Site: owner %s (%s) moved %s account(s) to server %s", owner.id, owner.name, len(outcome.moved), guild_id)
    return outcome


async def queue_add_players(
    jobs: SiteJobQueue, visitor: SiteUser, guild_id: int, player_ids: list[str]
) -> Job:
    """Ask the bot to look the Governor IDs up in the game and add them to the server's list."""
    return await jobs.enqueue(
        ADD_PLAYERS,
        user_id=visitor.id,
        guild_id=guild_id,
        payload={"playerIds": list(dict.fromkeys(player_ids)), "visitorName": visitor.username or visitor.name},
    )


async def ask_bot(jobs: SiteJobQueue, kind: str, visitor: SiteUser, guild_id: int | None, payload: dict) -> Job:
    """Hand a visitor's request to the bot (``handlers/site_jobs.py``), which checks the
    visitor again before it does anything: against the live server for a server's request,
    against the public sign-up's switch and rules for one without a server."""
    return await jobs.enqueue(
        kind,
        user_id=visitor.id,
        guild_id=guild_id,
        payload={**payload, "visitorName": visitor.username or visitor.name},
    )


async def queue_catch_up(jobs: SiteJobQueue, visitor: SiteUser) -> None:
    """Accounts were switched on or moved: ask the bot to redeem the active codes for them.

    As the bot does itself after the same change in Discord. Never fails the change that
    was just saved: without it the accounts get the next code like everyone else.
    """
    try:
        await jobs.enqueue(CATCH_UP_CODES, user_id=visitor.id, limited=False, once=True)
    except Exception:
        logger.warning("Could not ask the bot to redeem the active codes", exc_info=True)


# A player's photo is asked for at most this often, however many times it is opened.
PHOTO_CHECK_EVERY = timedelta(days=1)


async def want_player_photo(db, player_id: str) -> bool | None:
    """Put a player opened on the site first in the bot's photo queue.

    True when the bot will check the photo within minutes (already queued, or queued
    now); False when it was checked in the last day; None when there is no such player.
    Changes only ``avatar_wanted_at``: the bot reads it, checks the photo with the game's
    data service and downloads it; the site itself asks no one.
    """
    now = datetime.now(UTC)
    # Usually the photo is queued or fresh already: one read answers, with no transaction.
    async with db.read_session() as session:
        found = (
            await session.execute(
                select(RegisteredPlayer.avatar_wanted_at, RegisteredPlayer.avatar_checked_at).where(
                    RegisteredPlayer.player_id == player_id
                )
            )
        ).first()
    if found is None:
        return None
    if found.avatar_wanted_at is not None:
        return True
    checked_at = found.avatar_checked_at
    if checked_at is not None and checked_at.tzinfo is None:
        checked_at = checked_at.replace(tzinfo=UTC)
    if checked_at is not None and checked_at >= now - PHOTO_CHECK_EVERY:
        return False

    async def change(session) -> bool:
        # The same conditions again: the bot may have checked or queued it since the read.
        result = await session.execute(
            update(RegisteredPlayer)
            .where(
                RegisteredPlayer.player_id == player_id,
                RegisteredPlayer.avatar_wanted_at.is_(None),
                or_(
                    RegisteredPlayer.avatar_checked_at.is_(None),
                    RegisteredPlayer.avatar_checked_at < now - PHOTO_CHECK_EVERY,
                ),
            )
            # Not a change of the player's profile on the site.
            .values(avatar_wanted_at=now, updated_at=RegisteredPlayer.updated_at)
        )
        return result.rowcount > 0

    return await db.run_in_transaction(change)


async def cancel_reminder(db, owner: SiteUser, reminder_id: int) -> ReminderRow | None:
    """Stop a reminder for good, as "Cancel" in the bot's /reminders does. None: no such reminder."""
    async with db.read_session() as session:
        reminder = await queries.get_reminder(session, reminder_id)
    if reminder is None:
        return None
    if reminder.is_active:
        await EventSchedulerService(db_manager=db).cancel_event(int(reminder.channel_id), reminder_id)
        logger.info("Site: owner %s (%s) cancelled reminder %s", owner.id, owner.name, reminder_id)
    async with db.read_session() as session:
        return await queries.get_reminder(session, reminder_id)
