"""Pings before calendar events: written as reminders by a feeder of the reminder scheduler,
posted once per start, never after the start, and kept in step with the server's choice."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import CalendarPingSetting, DiscordRole, GuildConfiguration, ScheduledReminder
from services.calendar_ping_service import (
    BearTrap,
    CalendarPingService,
    Occurrence,
    first_ping,
    parse_bear_trap_time,
    check_ping_settings,
    event_choices,
    plan_pings,
    upcoming_occurrences,
)
from services.event_scheduler_service import EXPIRED_REASON, EventSchedulerService
from services.kingshot_calendar_service import CalendarEvent, CalendarUnavailableError, KingdomCalendar
from tests.sqlite_helpers import SqliteDb

GUILD, CHANNEL, OTHER_CHANNEL, ROLE = 10, 601, 602, 501
NOW = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
NOON = NOW.replace(hour=12)
TOMORROW = NOW + timedelta(days=1)


def event(key, start, *, hours=6, category="WAR", phase="event", day=False, title=None):
    return CalendarEvent(
        key=key, title=title or key.replace("-", " ").title(), category=category, start=start,
        end=start + timedelta(hours=hours), phase=phase, day_precision=day,
    )


EVENTS = (
    event("castle-battle", NOON),
    event("swordland-showdown", NOON, category="ALLIANCE"),
    event("growth-pack", NOON, category="PACK"),
    event("kingdom-of-power", TOMORROW, phase="battle", title="KvK"),
    event("viking-vengeance", NOW + timedelta(days=3)),
    # Started already: never pinged.
    event("hall-of-heroes", NOW - timedelta(hours=1), category="GROWTH"),
)


class Clock:
    def __init__(self, value):
        self.value = value

    def now(self):
        return self.value


class FakeCalendar:
    def __init__(self, events=EVENTS):
        self.events, self.down, self.calls = events, False, 0

    async def get_calendar(self, kingdom):
        self.calls += 1
        if self.down:
            raise CalendarUnavailableError("down")
        return KingdomCalendar(kingdom=kingdom, fetched_at=NOW, current_week=1, events=tuple(self.events))


class World:
    def __init__(self):
        self.db = SqliteDb()
        for model in (ScheduledReminder, GuildConfiguration):
            model.__table__.create(self.db.engine)
        with Session(self.db.engine) as session, session.begin():
            session.add(GuildConfiguration(guild_id=GUILD, kingdom_id=830, time_zone="Europe/Kyiv"))
            session.add(DiscordRole(role_id=ROLE, guild_id=GUILD, name="Officers", position=1))
        self.clock = Clock(NOW)
        self.calendar = FakeCalendar()
        self.pings = self.restart()

    def restart(self):
        """A new bot process: nothing kept in memory."""
        self.pings = CalendarPingService(self.db, self.calendar, clock=self.clock.now)
        self.scheduler = EventSchedulerService(self.db, now_provider=self.clock.now)
        self.scheduler.add_feeder(self.pings.sync)
        return self.pings

    async def choose(self, events, *, lead=10, channel=CHANNEL, targets=("everyone",), role=None):
        return await self.pings.save(
            GUILD, channel_id=channel, lead_minutes=lead, role_id=role, targets=list(targets), events=events, user_id=1
        )

    def rows(self):
        with Session(self.db.engine) as session:
            return sorted(session.scalars(select(ScheduledReminder)), key=lambda row: row.reminder_time)

    def active(self):
        return [row for row in self.rows() if row.is_active]

    async def deliver_due(self):
        batch = await self.scheduler.claim_due_events()
        for due in batch.due:
            assert await self.scheduler.record_delivery(due, delivered=True)
        return batch


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


# --- what is planned ---------------------------------------------------------------------


def test_events_that_start_together_share_one_ping_on_the_servers_clock():
    calendar = KingdomCalendar(kingdom=830, fetched_at=NOW, current_week=1, events=EVENTS)
    found = upcoming_occurrences(
        calendar, ["castle-battle", "swordland-showdown", "kingdom-of-power:battle", "hall-of-heroes",
                   "viking-vengeance"], NOW, timedelta(minutes=10),
    )
    # Started already, or more than a day ahead: left out.
    assert [item.key for item in found] == [
        "castle-battle@2026-12-09T12:00Z", "swordland-showdown@2026-12-09T12:00Z",
        "kingdom-of-power:battle@2026-12-10T10:00Z",
    ]
    planned = plan_pings(found, timedelta(minutes=10), NOW, "Europe/Kyiv")
    assert [(ping.reminder_time, len(ping.occurrences)) for ping in planned] == [
        (NOON - timedelta(minutes=10), 2), (TOMORROW - timedelta(minutes=10), 1),
    ]
    assert planned[0].message.startswith("⏰ Starting at 14:00 (Europe/Kyiv): Castle Battle, Swordland Showdown")
    assert f"<t:{int(NOON.timestamp())}:R>" in planned[0].message
    assert planned[1].message.startswith("⏰ KvK battle starts at 12:00 (Europe/Kyiv)")


def test_a_ping_whose_moment_passed_goes_now_and_an_hour_that_is_not_known_is_said():
    soon = Occurrence("castle-battle", "Castle Battle", NOW + timedelta(minutes=4), day_precision=True)
    [ping] = plan_pings([soon], timedelta(minutes=10), NOW, "UTC")
    assert ping.reminder_time == NOW
    assert "(the hour is not announced)" in ping.message


def test_the_menu_offers_events_not_packs_and_keeps_what_was_chosen():
    calendar = KingdomCalendar(kingdom=830, fetched_at=NOW, current_week=1, events=EVENTS)
    choices = event_choices(calendar, NOW, keep=["bear-trap"])
    slots = [choice.slot for choice in choices]
    assert "growth-pack" not in slots
    assert slots[:2] == ["castle-battle", "kingdom-of-power:battle"]  # war first
    assert "hall-of-heroes" in slots  # running now: may be chosen for its next start
    assert slots[-1] == "bear-trap" and choices[-1].title == "Bear Trap"


# --- who may set what --------------------------------------------------------------------


def perms(**changed):
    allowed = {"view_channel": True, "send_messages": True, "mention_everyone": True}
    return SimpleNamespace(**{**allowed, **changed})


def guild_with(*roles):
    return SimpleNamespace(id=GUILD, roles=list(roles))


class Channel:
    def __init__(self, bot=None):
        self.bot = bot or perms()

    def permissions_for(self, member):
        return self.bot


def role(role_id, name, *, mentionable=True):
    return SimpleNamespace(id=role_id, name=name, mentionable=mentionable, is_default=lambda: False)


def check(permissions, *, role_id=None, guild=None, channel=None, events=("castle-battle",), lead=10):
    return check_ping_settings(
        permissions=permissions, guild=guild or guild_with(role(ROLE, "Officers")), channel=channel or Channel(),
        me=SimpleNamespace(id=99), role_id=role_id, events=list(events), lead_minutes=lead,
    )


def test_pings_follow_the_reminder_rules_for_everyone_and_closed_channels():
    assert check(perms()).targets == ["everyone"]
    assert check(perms(send_messages=False)).code == "cannot_post"
    assert check(perms(), channel=Channel(bot=perms(send_messages=False))).code == "bot_cannot_post"
    # Who may not mention @everyone gets pings without a mention, and is told.
    quiet = check(perms(mention_everyone=False))
    assert quiet.ok and quiet.targets == ["nobody"] and quiet.warnings[0][0] == "ping_dropped"
    # A mentionable role is theirs to ping; one that is not is dropped.
    assert check(perms(mention_everyone=False), role_id=ROLE).targets == [str(ROLE)]
    hidden = guild_with(role(ROLE, "Officers", mentionable=False))
    assert check(perms(mention_everyone=False), role_id=ROLE, guild=hidden).targets == ["nobody"]
    assert check(perms(), channel=Channel(bot=perms(mention_everyone=False))).warnings[0][0] == "bot_cannot_ping"
    assert check(perms(), role_id=12345).code == "unknown_role"
    assert check(perms(), lead=7).code == "invalid_lead"
    assert check(perms(), events=["Not An Id!"]).code == "invalid_events"
    assert check(perms(), events=[f"event-{n}" for n in range(26)]).code == "invalid_events"


# --- the feeder and the scheduler -------------------------------------------------------


@pytest.mark.asyncio
async def test_each_start_is_pinged_once_through_the_reminder_scheduler_across_restarts():
    world = World()
    await world.choose(["castle-battle", "swordland-showdown", "kingdom-of-power:battle"], role=ROLE,
                       targets=[str(ROLE)])
    rows = world.active()
    assert [utc(row.reminder_time) for row in rows] == [NOON - timedelta(minutes=10), TOMORROW - timedelta(minutes=10)]
    first = rows[0]
    assert json.loads(first.calendar_events) == ["castle-battle@2026-12-09T12:00Z", "swordland-showdown@2026-12-09T12:00Z"]
    assert utc(first.expires_at) == NOON and first.channel_id == CHANNEL and first.guild_id == GUILD
    # The role's name, as /reminders shows it; the delivery finds the role by it.
    assert json.loads(first.role_names_json) == ["Officers"]

    # Passes before it is due write nothing new.
    assert (await world.deliver_due()).due == []
    world.clock.value = NOW + timedelta(minutes=30)
    assert (await world.deliver_due()).due == []
    assert len(world.rows()) == 2

    world.clock.value = NOON - timedelta(minutes=10)
    batch = await world.deliver_due()
    assert [due.message for due in batch.due] == [first.message] and batch.due[0].from_calendar
    assert batch.due[0].expires_at == NOON

    # The bot restarts a minute later: what was posted is remembered in the table.
    world.restart()
    world.clock.value = NOON - timedelta(minutes=9)
    assert (await world.deliver_due()).due == []
    world.pings._synced.clear()
    await world.pings.sync()
    keys = [key for row in world.rows() for key in json.loads(row.calendar_events)]
    assert keys.count("castle-battle@2026-12-09T12:00Z") == 1


@pytest.mark.asyncio
async def test_a_ping_that_could_not_go_out_before_its_event_started_is_dropped():
    world = World()
    await world.choose(["castle-battle"])
    # The bot was down from 11:45 to 12:05.
    world.clock.value = NOON + timedelta(minutes=5)
    batch = await world.scheduler.claim_due_events()
    assert batch.due == [] and [event.last_error for event in batch.missed] == [EXPIRED_REASON]
    [row] = world.rows()
    assert not row.is_active and row.last_error == EXPIRED_REASON
    # And it is not written again.
    world.pings._synced.clear()
    await world.pings.sync()
    assert [row.id for row in world.rows() if utc(row.expires_at) == NOON] == [row.id]


@pytest.mark.asyncio
async def test_a_change_rewrites_waiting_pings_and_turning_off_removes_them():
    world = World()
    await world.choose(["castle-battle", "kingdom-of-power:battle"])
    assert len(world.active()) == 2
    ids = [row.id for row in world.active()]

    await world.choose(["castle-battle", "kingdom-of-power:battle"], lead=30, channel=OTHER_CHANNEL)
    rows = world.active()
    assert [row.id for row in rows] == ids  # rewritten, not added
    assert [utc(row.reminder_time) for row in rows] == [NOON - timedelta(minutes=30), TOMORROW - timedelta(minutes=30)]
    assert {row.channel_id for row in rows} == {OTHER_CHANNEL}

    await world.choose(["kingdom-of-power:battle"])
    assert [json.loads(row.calendar_events) for row in world.active()] == [["kingdom-of-power:battle@2026-12-10T10:00Z"]]

    await world.pings.turn_off(GUILD)
    assert world.active() == []
    with Session(world.db.engine) as session:
        setting = session.get(CalendarPingSetting, GUILD)
        assert json.loads(setting.events_json) == [] and setting.lead_minutes == 10


@pytest.mark.asyncio
async def test_a_ping_that_is_due_is_left_alone_and_a_cancelled_one_stays_cancelled():
    world = World()
    await world.choose(["castle-battle", "kingdom-of-power:battle"])
    noon_ping = world.active()[0]

    # Being posted right now: a change of lead time does not move or duplicate it.
    world.clock.value = NOON - timedelta(minutes=10)
    await world.choose(["castle-battle", "kingdom-of-power:battle"], lead=5)
    assert utc(next(row for row in world.rows() if row.id == noon_ping.id).reminder_time) == NOON - timedelta(minutes=10)
    assert len([row for row in world.rows() if utc(row.expires_at) == NOON]) == 1

    # A manager cancels tomorrow's in /reminders: it is not brought back.
    tomorrow = next(row for row in world.rows() if utc(row.expires_at) == TOMORROW)
    assert await world.scheduler.cancel_event(CHANNEL, tomorrow.id)
    world.pings._synced.clear()
    await world.pings.sync()
    assert len([row for row in world.rows() if utc(row.expires_at) == TOMORROW]) == 1


@pytest.mark.asyncio
async def test_the_feeder_waits_for_the_calendar_and_never_stops_other_reminders():
    world = World()
    world.calendar.down = True
    await world.choose(["castle-battle"])
    assert world.rows() == []
    # Someone's own reminder is still delivered on that pass.
    assert await world.scheduler.schedule_event(CHANNEL, NOW + timedelta(minutes=1), ["everyone"], "Rally", guild_id=GUILD)
    world.clock.value = NOW + timedelta(minutes=1)
    assert [due.message for due in (await world.deliver_due()).due] == ["Rally"]

    # Back up: the next pass writes the ping (a server is tried again every pass until then).
    world.calendar.down = False
    await world.scheduler.claim_due_events()
    assert len(world.active()) == 1
    # Then the calendar is read again only every few minutes.
    calls = world.calendar.calls
    world.clock.value += timedelta(minutes=1)
    await world.scheduler.claim_due_events()
    assert world.calendar.calls == calls
    world.clock.value += timedelta(minutes=5)
    await world.scheduler.claim_due_events()
    assert world.calendar.calls == calls + 1


@pytest.mark.asyncio
async def test_finished_calendar_pings_are_deleted_after_a_month():
    world = World()
    await world.choose(["castle-battle"])
    world.clock.value = NOON - timedelta(minutes=10)
    await world.deliver_due()
    assert len(world.rows()) == 1
    world.clock.value = NOON + timedelta(days=31)
    world.calendar.events = ()
    await world.scheduler.claim_due_events()
    assert world.rows() == []


# --- the alliance's Bear Traps -----------------------------------------------------------


def test_a_bear_trap_time_is_read_in_game_time_and_repeats_every_two_days():
    assert parse_bear_trap_time("", NOW) is None
    # NOW is 10:00 UTC: 19:30 is later today, 09:15 is tomorrow.
    assert parse_bear_trap_time("19:30", NOW) == NOW.replace(hour=19, minute=30)
    assert parse_bear_trap_time("9.15", NOW) == TOMORROW.replace(hour=9, minute=15)
    assert parse_bear_trap_time("2026-12-11 08:00", NOW) == datetime(2026, 12, 11, 8, tzinfo=timezone.utc)
    for wrong in ("25:00", "tomorrow", "2027-06-01 10:00"):
        with pytest.raises(ValueError):
            parse_bear_trap_time(wrong, NOW)
    trap = BearTrap(1, datetime(2026, 12, 1, 19, 30, tzinfo=timezone.utc))
    assert trap.next_start(NOW) == datetime(2026, 12, 9, 19, 30, tzinfo=timezone.utc)
    assert trap.openings(NOW, NOW + timedelta(days=4)) == [
        datetime(2026, 12, 9, 19, 30, tzinfo=timezone.utc), datetime(2026, 12, 11, 19, 30, tzinfo=timezone.utc),
    ]


def test_bear_traps_with_a_time_are_offered_first_and_planned_with_their_picture():
    traps = (BearTrap(2, NOW.replace(hour=19)),)
    choices = event_choices(None, NOW, ["bear-trap-1"], traps)
    # Trap 1 has no time: nothing to ping before, so it is not offered.
    assert [(choice.slot, choice.title) for choice in choices] == [("bear-trap-2", "Bear Trap 2")]
    found = upcoming_occurrences(None, ["bear-trap-2"], NOW, timedelta(minutes=10), bear_traps=traps)
    assert [item.key for item in found] == ["bear-trap-2@2026-12-09T19:00Z"]
    assert found[0].artwork == "bear-trap" and found[0].end == NOW.replace(hour=19, minute=30)
    [ping] = plan_pings(found, timedelta(minutes=10), NOW, "Europe/Kyiv")
    details = json.loads(ping.details)
    assert details["tz"] == "Europe/Kyiv"
    assert details["events"][0] | {"start": None, "end": None} == {
        "slot": "bear-trap-2", "title": "Bear Trap 2", "category": "ALLIANCE", "art": "bear-trap",
        "start": None, "end": None, "est": False, "day": False,
    }
    preview = first_ping(None, ["bear-trap-2"], NOW, "UTC", traps)
    assert preview is not None and preview.start == NOW.replace(hour=19)


@pytest.mark.asyncio
async def test_bear_trap_pings_need_no_calendar_and_keep_their_time_when_other_things_change():
    world = World()
    world.calendar.down = True
    trap = BearTrap(1, NOW.replace(hour=19, minute=30))
    await world.pings.save(GUILD, channel_id=CHANNEL, lead_minutes=10, role_id=None, targets=["everyone"],
                           events=["bear-trap-1"], user_id=1, bear_traps=[trap])
    [row] = world.active()
    assert utc(row.reminder_time) == NOW.replace(hour=19, minute=20)
    assert json.loads(row.calendar_details)["events"][0]["title"] == "Bear Trap 1"
    assert world.calendar.calls == 0

    # A save without traps (Turn off, an older page) keeps their time.
    await world.pings.turn_off(GUILD)
    assert (await world.pings.get(GUILD)).bear_traps == (trap,)
    assert world.active() == []


@pytest.mark.asyncio
async def test_calendar_pings_store_what_their_post_shows():
    world = World()
    await world.choose(["castle-battle", "swordland-showdown"])
    [row] = world.active()
    details = json.loads(row.calendar_details)
    assert [(item["title"], item["category"], item["art"]) for item in details["events"]] == [
        ("Castle Battle", "WAR", "castle-battle"), ("Swordland Showdown", "ALLIANCE", "swordland-showdown"),
    ]
    world.clock.value = NOON - timedelta(minutes=10)
    batch = await world.deliver_due()
    assert batch.due[0].calendar_details == row.calendar_details
