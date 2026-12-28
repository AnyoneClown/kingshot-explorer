"""The pings before calendar events, as Event pings of `/reminders` sets them in Discord."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

from fastapi import Request

from api import queries
from api.deps import manager_router
from api.game_data import game_data, server_game_facts
from api.jobs import ask_bot, refused
from api.reads import always, read
from api.schemas import (
    BearTrapRow,
    CalendarPings,
    CalendarPingsChange,
    EventChoiceRow,
    JobView,
)
from services import game_snapshots
from services.calendar_ping_service import (
    BEAR_TRAPS,
    DEFAULT_LEAD,
    LEAD_CHOICES,
    BearTrapTooFar,
    check_events,
    event_choices,
    parse_bear_trap_time,
    target_labels,
)
from services.site_jobs import SAVE_CALENDAR_PINGS

manager_routes = manager_router()
routers = [manager_routes]

# --- pings before calendar events, for managers ---------------------------------------


@manager_routes.get("/calendar-pings", response_model=CalendarPings)
async def server_calendar_pings(request: Request):
    """What ``/reminders`` -> Event pings shows a manager: the choice, and what to choose from."""
    guild_id = request.state.server.id
    now = datetime.now(UTC)

    kingdom, time_zone = await server_game_facts(request)

    async def load(session):
        return await queries.together(
            session,
            lambda own: queries.get_calendar_ping_setting(own, guild_id),
            lambda own: queries.list_text_channels(own, guild_id),
            lambda own: queries.list_roles(own, guild_id),
            lambda own: queries.list_calendar_pings(own, guild_id, time_zone, now),
        )

    (setting, channels, roles, upcoming), calendar = await asyncio.gather(
        read(request, lambda session: always(load(session))),
        game_data(
            request, game_snapshots.calendar_key(kingdom) if kingdom else None, kingdom=kingdom, time_zone=time_zone
        ),
    )
    chosen = setting.events if setting is not None else ()
    traps = setting.bear_traps if setting is not None else ()
    choices = event_choices(game_snapshots.calendar_from_payload(calendar.data), now, chosen, traps)
    known_traps = {trap.trap: trap for trap in traps}
    trap_rows = []
    for number in BEAR_TRAPS:
        trap = known_traps.get(number)
        upcoming_start = trap.next_start(now) if trap is not None else None
        trap_rows.append(
            BearTrapRow(
                trap=number,
                next_start=upcoming_start,
                value=f"{upcoming_start:%Y-%m-%d %H:%M}" if upcoming_start else "",
            )
        )
    role_names = {int(role.id): role.name for role in roles}
    return CalendarPings(
        kingdom=kingdom,
        time_zone=time_zone,
        enabled=bool(setting is not None and setting.enabled),
        events=list(chosen),
        channel_id=str(setting.channel_id) if setting is not None else None,
        lead_minutes=setting.lead_minutes if setting is not None else DEFAULT_LEAD,
        role_id=str(setting.role_id) if setting is not None and setting.role_id is not None else None,
        nobody=setting is not None and setting.role_id is None and setting.mentions_nobody,
        pings=target_labels(setting.targets, role_names) if setting is not None else [],
        choices=[
            EventChoiceRow(slot=choice.slot, title=choice.title, category=choice.category, next_start=choice.next_start)
            for choice in choices
        ],
        lead_choices=list(LEAD_CHOICES),
        channels=channels,
        roles=roles,
        upcoming=upcoming,
        refreshing=calendar.refreshing,
        bear_traps=trap_rows,
    )


@manager_routes.put("/calendar-pings", response_model=JobView, status_code=202)
async def change_server_calendar_pings(body: CalendarPingsChange, request: Request):
    """Save the server's event pings; ``events: []`` turns them off. The bot saves it after
    it has checked what the manager may post and mention in the channel, as in Discord."""
    guild_id = request.state.server.id
    channel_id = queries.parse_id(body.channel_id)
    role_id = queries.parse_id(body.role_id) if body.role_id else None
    bear_traps = None
    if body.bear_traps is not None:
        bear_traps, now = [], datetime.now(UTC)
        for change in body.bear_traps:
            if change.trap not in BEAR_TRAPS or any(item["trap"] == change.trap for item in bear_traps):
                return refused("Bear Trap 1 or 2.", "invalid_bear_trap")
            try:
                start = parse_bear_trap_time(change.start, now)
            except ValueError as error:
                # ``trap`` names the field, so the form shows the sentence under the right one;
                # ``reason`` says whether the time could not be read or is too far away.
                return refused(
                    f"Bear Trap {change.trap}: {error}",
                    "invalid_bear_trap",
                    trap=change.trap,
                    reason="too_far" if isinstance(error, BearTrapTooFar) else "format",
                )
            if start is not None:
                bear_traps.append({"trap": change.trap, "start": start.isoformat()})
    if not body.events:
        # Off: nothing is posted, so the channel (perhaps deleted) and the role are not checked.
        return await ask_bot(
            request,
            SAVE_CALENDAR_PINGS,
            {"channelId": channel_id, "leadMinutes": body.lead_minutes, "roleId": None, "events": [],
             "bearTraps": bear_traps},
        )
    if body.lead_minutes not in LEAD_CHOICES:
        return refused("Pick how many minutes before.", "invalid_lead")
    problem = check_events(body.events)
    if problem:
        return refused(problem, "invalid_events")

    async def is_channel(session) -> bool:
        return channel_id is not None and await queries.is_text_channel_of(session, guild_id, channel_id)

    async def is_role(session) -> bool:
        return not body.role_id or (role_id is not None and await queries.are_roles_of(session, guild_id, [role_id]))

    async def load(session):
        return await queries.together(
            session, lambda own: queries.get_kingdom(own, guild_id), is_channel, is_role
        )

    kingdom, channel_known, role_known = await read(request, lambda session: always(load(session)))
    if not kingdom:
        return refused("Set the server's kingdom first: the pings follow its calendar.", "no_kingdom")
    if not channel_known:
        return refused("Pick a text channel of this server.", "unknown_channel")
    if not role_known:
        return refused("Pick a role of this server.", "unknown_role")
    return await ask_bot(
        request,
        SAVE_CALENDAR_PINGS,
        {
            "channelId": channel_id,
            "leadMinutes": body.lead_minutes,
            "roleId": role_id,
            "nobody": body.nobody,
            "events": list(body.events),
            "bearTraps": bear_traps,
        },
    )
