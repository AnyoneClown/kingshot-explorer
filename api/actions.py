"""What an admin can change from the web site, and the one thing any visitor's view asks for.

Each action goes through the same repository or service the bot's own commands use, so
the site and the bot cannot disagree about what "switched off" or "cancelled" means. The
bot reads this state from the database on every pass, so a change takes effect without a
restart.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select, update

from api import queries
from api.auth import SiteUser
from api.schemas import PlayerRow, ReminderRow
from db.models import RegisteredPlayer
from repositories.discord_repositories import RegisteredPlayerRepository
from services.event_scheduler_service import EventSchedulerService

logger = logging.getLogger(__name__)


async def set_player_enabled(db, admin: SiteUser, player_id: str, enabled: bool) -> PlayerRow | None:
    """Switch automatic code redemption for a player on or off. None: no such player."""

    async def change(session) -> PlayerRow | None:
        if await queries.get_player_row(session, player_id) is None:
            return None
        await RegisteredPlayerRepository(session).set_enabled_many([player_id], enabled)
        return await queries.get_player_row(session, player_id, private=True)

    player = await db.run_in_transaction(change)
    if player is not None:
        logger.info("Admin %s (%s) set player %s enabled=%s", admin.id, admin.name, player_id, enabled)
    return player


# A player's photo is asked for at most this often, however many times it is opened.
PHOTO_CHECK_EVERY = timedelta(days=1)


async def want_player_photo(db, player_id: str) -> bool | None:
    """Put a player opened on the site first in the bot's photo queue.

    True when the bot will check the photo within minutes (already queued, or queued
    now); False when it was checked in the last day; None when there is no such player.
    Changes only ``avatar_wanted_at``: the bot reads it, checks the photo with the game's
    data service and downloads it; the site itself asks no one.
    """
    now = datetime.now(timezone.utc)

    async def change(session) -> bool | None:
        found = (
            await session.execute(
                select(RegisteredPlayer.avatar_wanted_at).where(RegisteredPlayer.player_id == player_id)
            )
        ).first()
        if found is None:
            return None
        if found.avatar_wanted_at is not None:
            return True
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


async def cancel_reminder(db, admin: SiteUser, reminder_id: int) -> ReminderRow | None:
    """Stop a reminder for good, as "Cancel" in the bot's /reminders does. None: no such reminder."""
    async with db.session() as session:
        reminder = await queries.get_reminder(session, reminder_id)
    if reminder is None:
        return None
    if reminder.is_active:
        await EventSchedulerService(db_manager=db).cancel_event(int(reminder.channel_id), reminder_id)
        logger.info("Admin %s (%s) cancelled reminder %s", admin.id, admin.name, reminder_id)
    async with db.session() as session:
        return await queries.get_reminder(session, reminder_id)
