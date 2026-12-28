"""A server's reminders for its managers, and every reminder for owners."""

from __future__ import annotations

from fastapi import Request

from api import actions, queries
from api.deps import manager_router, owner_only, owner_router
from api.jobs import ask_bot, refused
from api.reads import always, found, id_or_404, read
from api.schemas import (
    JobView,
    NewReminder,
    ReminderEdit,
    ReminderRow,
    ServerReminder,
    ServerReminders,
)
from services.reminder_rules import ReminderProblem, check_reminder, split_when
from services.site_jobs import CANCEL_REMINDER, SAVE_REMINDER

manager_routes = manager_router()
owner_routes = owner_router()
routers = [manager_routes, owner_routes]


@manager_routes.get("/reminders", response_model=ServerReminders)
async def server_reminders(request: Request, state: str = "active"):
    """The server's reminders: the active ones, or with ``state=all`` the finished ones too."""
    guild_id = request.state.server.id
    return await read(
        request, lambda session: queries.list_server_reminders(session, guild_id, active_only=state != "all")
    )


@manager_routes.get("/reminders/{reminder_id}", response_model=ServerReminder)
async def server_reminder(reminder_id: str, request: Request):
    guild_id, number = request.state.server.id, id_or_404(reminder_id)
    return await read(request, lambda session: queries.get_server_reminder(session, guild_id, number))


def _reminder_problem(message: str, repeat: int | None, when: str | None, time_zone: str, keep_time=None):
    """Why a reminder form cannot be saved (a 422), or None. The bot checks it again."""
    date, clock = split_when(when)
    try:
        check_reminder(message, repeat, date=date, time=clock, time_zone=time_zone, keep_time=keep_time)
    except ReminderProblem as problem:
        return refused(str(problem), problem.code)
    return None


async def _roles_known(session, guild_id: int, mentions: list[str]) -> bool:
    """Whether everything a form mentions is @everyone or a role of this server."""
    ids = [queries.parse_id(value) for value in mentions if value != "everyone"]
    return None not in ids and await queries.are_roles_of(session, guild_id, ids)


@manager_routes.post("/reminders", response_model=JobView, status_code=202)
async def create_server_reminder(body: NewReminder, request: Request):
    """Schedule a reminder in one of the server's channels. The bot saves it after it has
    checked what the author may do in that channel."""
    guild_id = request.state.server.id
    channel_id = queries.parse_id(body.channel_id)

    async def is_channel(session) -> bool:
        return channel_id is not None and await queries.is_text_channel_of(session, guild_id, channel_id)

    async def load(session):
        return await queries.together(
            session,
            is_channel,
            lambda own: _roles_known(own, guild_id, body.mentions),
            lambda own: queries.get_time_zone(own, guild_id),
        )

    known, roles_known, time_zone = await read(request, load)
    if not known:
        return refused("Pick a text channel of this server.", "unknown_channel")
    if not roles_known:
        return refused("Pick a role of this server.", "unknown_role")
    problem = _reminder_problem(body.message, body.repeat_every_days, body.when, time_zone)
    if problem is not None:
        return problem
    return await ask_bot(
        request,
        SAVE_REMINDER,
        {
            "reminderId": None,
            "channelId": channel_id,
            "when": body.when,
            "message": body.message,
            "repeatEveryDays": body.repeat_every_days,
            "mentions": body.mentions,
            "preview": body.preview,
        },
    )


@manager_routes.patch("/reminders/{reminder_id}", response_model=JobView, status_code=202)
async def change_server_reminder(reminder_id: str, body: ReminderEdit, request: Request):
    guild_id, number = request.state.server.id, id_or_404(reminder_id)
    reminder = await read(request, lambda session: queries.get_server_reminder(session, guild_id, number))
    if not reminder.is_active:
        return refused("This reminder is no longer active.", "reminder_gone", 409)
    if reminder.from_calendar:
        return refused("This ping follows the calendar: change it under Event pings.", "calendar_ping", 409)
    if not await read(request, lambda session: always(_roles_known(session, guild_id, body.mentions or []))):
        return refused("Pick a role of this server.", "unknown_role")
    keep_time = reminder.reminder_time if not split_when(body.when)[0] else None
    problem = _reminder_problem(body.message, body.repeat_every_days, body.when, reminder.time_zone, keep_time)
    if problem is not None:
        return problem
    return await ask_bot(
        request,
        SAVE_REMINDER,
        {
            "reminderId": number,
            "channelId": int(reminder.channel_id),
            "when": body.when,
            "message": body.message,
            "repeatEveryDays": body.repeat_every_days,
            "mentions": body.mentions,
            "preview": body.preview,
        },
    )


@manager_routes.post("/reminders/{reminder_id}/cancel", response_model=JobView, status_code=202)
async def cancel_server_reminder(reminder_id: str, request: Request):
    """Stop a reminder for good, as **Cancel** in ``/reminders`` does. The bot does it
    after it has checked what the manager may do in the reminder's channel, as for a change."""
    guild_id, number = request.state.server.id, id_or_404(reminder_id)
    reminder = await read(request, lambda session: queries.get_server_reminder(session, guild_id, number))
    if not reminder.is_active:
        return refused("This reminder is no longer active.", "reminder_gone", 409)
    return await ask_bot(request, CANCEL_REMINDER, {"reminderId": number, "channelId": int(reminder.channel_id)})


@owner_routes.get("/reminders", response_model=list[ReminderRow])
async def reminders(request: Request):
    return await read(request, queries.list_reminders)


@owner_routes.post("/reminders/{reminder_id}/cancel", response_model=ReminderRow)
async def cancel_reminder(reminder_id: str, request: Request):
    return found(await actions.cancel_reminder(request.app.state.db, owner_only(request), id_or_404(reminder_id)))
