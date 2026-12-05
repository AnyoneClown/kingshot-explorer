"""What an admin can change from the web site.

Each action goes through the same repository or service the bot's own commands use, so
the site and the bot cannot disagree about what "switched off" or "cancelled" means. The
bot reads this state from the database on every pass, so a change takes effect without a
restart.
"""

from __future__ import annotations

import logging

from api import queries
from api.auth import SiteUser
from api.schemas import PlayerRow, ReminderRow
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
