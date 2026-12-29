"""Reminders, event pings and the daily calendar when something around them fails: kingshot.net
is down, Discord's answer is lost, a panel is old, the bot left the server."""

import asyncio
import re
import time
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiohttp
import discord
import pytest
from sqlalchemy.orm import Session

import services.event_scheduler_service as scheduler_module
from db.models import DiscordGuild, ScheduledReminder
from handlers.calendar_pings import CalendarPingView, bear_trap_lines
from handlers.event_handler import EventHandler, EventListView, _missing_roles, seconds_to_next_minute
from handlers.reminder_texts import (
    form_problem, last_problem, mentioned, ping_problem, ping_warning, plain_text, repeat_words,
)
from handlers.ui import send_nonce
from services.calendar_ping_service import (
    MAX_EVENTS, BearTrap, CalendarPingService, PingSettings, check_ping_settings, event_choices, parse_bear_trap_time,
)
from services.event_scheduler_service import EventSchedulerService
from services.kingshot_calendar_service import CalendarUnavailableError, KingdomCalendar
from services.kvk_tracker import tracked_kingdoms
from services.reminder_rules import NO_PING, ReminderProblem, check_reminder, ping_labels, read_typed_time, typed_when
from tests.test_calendar_handler import make_handler, settings
from tests.test_calendar_handler import utc as november
from tests.test_calendar_ping_service import CHANNEL, GUILD, NOON, NOW, World, event, utc
from tests.test_event_handler_ui import guild_interaction
from tests.test_event_scheduler_loop import FakeChannel, _setup
from tests.test_kingshot_calendar_service import WEEK_ONE, WEEK_TWO, FakeCalendarService, payload

DOWN = CalendarUnavailableError("kingshot.net timed out")
UK = discord.Locale.ukrainian


# --- the calendar when kingshot.net fails --------------------------------------------------


@pytest.mark.asyncio
async def test_next_week_is_kept_when_only_its_request_fails(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("services.kingshot_calendar_service.time.monotonic", lambda: clock[0])
    service = FakeCalendarService({(795, None): payload(WEEK_ONE), (795, 2): payload(WEEK_TWO)})
    first = await service.get_calendar(795)

    clock[0] += 700
    service.responses[(795, 2)] = DOWN
    again = await service.get_calendar(795)
    assert again.includes_next_week and [item.key for item in again.events] == [item.key for item in first.events]

    # The week after it is another week: nothing known stands in for it.
    clock[0] += 700
    service.responses[(795, None)] = payload(WEEK_TWO, current_week=2)
    service.responses[(795, 3)] = DOWN
    assert not (await service.get_calendar(795)).includes_next_week
    # Half a calendar is asked for again after a minute, not after ten.
    calls = len(service.calls)
    clock[0] += 61
    await service.get_calendar(795)
    assert len(service.calls) == calls + 2


@pytest.mark.asyncio
async def test_a_failed_calendar_is_not_asked_for_again_at_once(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("services.kingshot_calendar_service.time.monotonic", lambda: clock[0])
    service = FakeCalendarService({(795, None): DOWN})
    for _ in range(5):  # Five servers of one kingdom, one after the other.
        with pytest.raises(CalendarUnavailableError):
            await service.get_calendar(795)
    assert len(service.calls) == 1
    clock[0] += 61
    service.responses = {(795, None): payload(WEEK_ONE), (795, 2): payload(WEEK_TWO)}
    assert (await service.get_calendar(795)).includes_next_week


@pytest.mark.asyncio
async def test_pings_of_a_week_that_could_not_be_read_stay():
    world = World()
    await world.choose(["castle-battle", "kingdom-of-power:battle"])
    assert len(world.active()) == 2
    whole = world.calendar.get_calendar

    async def this_week_only(kingdom):
        calendar = await whole(kingdom)
        today = tuple(item for item in calendar.events if item.start < NOW + timedelta(hours=12))
        return KingdomCalendar(kingdom=kingdom, fetched_at=NOW, current_week=1, events=today, includes_next_week=False)

    world.calendar.get_calendar = this_week_only
    world.pings._synced.clear()
    await world.pings.sync()
    assert len(world.active()) == 2
    # What a manager changes meanwhile applies to the kept one too, and one taken off goes.
    await world.choose(["castle-battle", "kingdom-of-power:battle"], lead=30)
    assert {utc(row.expires_at) - utc(row.reminder_time) for row in world.active()} == {timedelta(minutes=30)}
    await world.choose(["castle-battle"], lead=30)
    assert len(world.active()) == 1
    # Read in full again, the calendar decides.
    world.calendar.get_calendar = whole
    world.calendar.events = ()
    await world.pings.sync()
    assert world.active() == []


@pytest.mark.asyncio
async def test_bear_traps_are_pinged_while_the_calendar_is_down():
    world = World()
    world.calendar.down = True
    await world.pings.save(
        GUILD, channel_id=CHANNEL, lead_minutes=10, role_id=None, targets=["everyone"],
        events=["castle-battle", "bear-trap-1"], user_id=1, bear_traps=[BearTrap(1, NOW + timedelta(minutes=20))],
    )
    assert [row.message.split(" starts")[0] for row in world.active()] == ["⏰ Bear Trap 1"]
    world.calendar.down = False
    await world.scheduler.claim_due_events()
    assert len(world.active()) == 2


@pytest.mark.asyncio
async def test_a_calendar_that_hangs_does_not_make_reminders_late(monkeypatch):
    monkeypatch.setattr(scheduler_module, "FEED_WAIT_SECONDS", 0.02)
    world = World()
    assert await world.scheduler.schedule_event(CHANNEL, NOW + timedelta(minutes=1), ["everyone"], "Rally", guild_id=GUILD)
    world.clock.value += timedelta(minutes=1)
    runs = []

    async def hang(now):
        runs.append(now)
        await asyncio.Event().wait()

    world.scheduler._feeders = [hang]
    started = time.monotonic()
    assert [due.message for due in (await world.scheduler.claim_due_events()).due] == ["Rally"]
    # The next pass does not wait for it at all, nor starts a second one.
    await world.scheduler.claim_due_events()
    assert time.monotonic() - started < 1 and len(runs) == 1
    await world.scheduler.close()
    assert world.scheduler._feeding.done()


@pytest.mark.asyncio
async def test_a_choice_changed_while_the_calendar_was_read_is_not_overwritten():
    world = World()
    await world.choose(["castle-battle"])
    gate = asyncio.Event()

    class Slow:
        async def get_calendar(self, kingdom):
            await gate.wait()
            return await world.calendar.get_calendar(kingdom)

    worker = CalendarPingService(world.db, Slow(), clock=world.clock.now)
    running = asyncio.create_task(worker.sync())
    await asyncio.sleep(0.01)
    world.clock.value += timedelta(seconds=2)
    await world.pings.turn_off(GUILD)
    gate.set()
    await running
    assert world.active() == []


# --- pings that are late, repeated or not wanted any more ------------------------------------


@pytest.mark.asyncio
async def test_a_ping_is_of_use_until_its_event_starts():
    world = World()
    await world.choose(["castle-battle"], lead=60)
    world.clock.value = NOON - timedelta(minutes=15)  # 45 minutes late: the bot was away.
    assert len((await world.scheduler.claim_due_events()).due) == 1
    world.clock.value = NOON
    batch = await world.scheduler.claim_due_events()
    assert batch.due == [] and len(batch.missed) == 1


@pytest.mark.asyncio
async def test_a_repeat_once_set_on_an_event_ping_does_not_ping_for_good():
    world = World()
    await world.choose(["castle-battle"])
    [ping] = world.active()
    with Session(world.db.engine) as session, session.begin():
        session.get(ScheduledReminder, ping.id).repeat_every_days = 1
    world.clock.value = NOON - timedelta(minutes=10)
    assert len((await world.deliver_due()).due) == 1
    for day in (1, 2):
        world.clock.value = NOON + timedelta(days=day)
        assert (await world.deliver_due()).due == []
    assert world.active() == []


@pytest.mark.asyncio
async def test_an_event_ping_is_not_edited_in_reminders():
    world = World()
    await world.choose(["castle-battle"])
    handler = EventHandler(world.scheduler, Mock(), {7})
    events = await world.scheduler.get_events_for_channel(CHANNEL)
    view = EventListView(handler, 7, CHANNEL, events, True)
    assert view.edit not in view.children and view.cancel in view.children
    assert view.embed().description.endswith("Set under Event pings. Here you can cancel this one.")
    clicked = guild_interaction(7)
    clicked.channel_id, clicked.data = CHANNEL, {"custom_id": f"event:edit:{events[0].id}"}
    await view.edit.callback(clicked)
    clicked.response.send_modal.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_old_panel_edits_the_reminder_as_it_is_now():
    now = datetime.now(UTC).replace(second=0, microsecond=0)
    service = EventSchedulerService()
    handler = EventHandler(service, Mock(), {7})
    await service.schedule_event(123, now + timedelta(hours=1), ["everyone"], "Rally", 1)
    old = await service.get_events_for_channel(123)
    view = EventListView(handler, 7, 123, old, True)
    # Moved on the site after the panel was drawn, and again while the form is open.
    await service.update_event(123, old[0].id, now + timedelta(hours=5), "Rally", 1)
    clicked = guild_interaction(7)
    clicked.data = {"custom_id": f"event:edit:{old[0].id}"}
    await view.edit.callback(clicked)
    form = clicked.response.send_modal.call_args.args[0]
    assert form.when.default == f"{now + timedelta(hours=5):%Y-%m-%d %H:%M}"
    await service.update_event(123, old[0].id, now + timedelta(hours=7), "Rally", 1)
    form.when._value, form.message_input._value, form.repeat._value = form.when.default, "Rally!", "1"
    submitted = guild_interaction(7)
    await form.on_submit(submitted)
    draft = submitted.response.send_message.call_args.kwargs["view"].event
    assert (draft.event_time, draft.message) == (now + timedelta(hours=7), "Rally!")
    # Cancelled meanwhile: said at once, not after the preview.
    await service.cancel_event(123, old[0].id)
    late = guild_interaction(7)
    await form.on_submit(late)
    assert late.response.send_message.call_args.kwargs["embed"].title == "This reminder is over"


@pytest.mark.asyncio
async def test_every_attempt_at_one_reminder_carries_the_same_nonce():
    channel = FakeChannel(1, failures=[aiohttp.ServerDisconnectedError()])
    nonces, send = [], channel.send

    async def recording(content, **kwargs):
        nonces.append(kwargs["nonce"])
        await send(content, **kwargs)

    channel.send = recording
    handler, service, clock = _setup([channel])
    await service.schedule_event(1, clock.value + timedelta(minutes=1), ["everyone"], "Rally", repeat_every_days=1)
    for step in (timedelta(minutes=1), timedelta(minutes=1), timedelta(days=1)):
        clock.value += step
        await handler.run_scheduler_iteration()
    # The lost answer and its retry are one message for Discord; tomorrow's is another.
    assert nonces[0] == nonces[1] != nonces[2]
    assert len(str(nonces[0])) <= 25  # What Discord accepts.
    assert send_nonce("a", "b") != send_nonce("ab")


def test_a_pass_starts_right_after_the_full_minute():
    for second in (0, 17, 59):
        wait = seconds_to_next_minute(datetime(2026, 12, 21, 12, 30, second, 400_000, tzinfo=UTC))
        assert 0 < wait <= 60.2 and (second + 0.4 + wait) % 60 == pytest.approx(0.2)


# --- servers the bot is in no more ------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_server_the_bot_left_costs_nothing_and_goes_on_when_it_returns():
    world = World()

    def present(value):
        with Session(world.db.engine) as session, session.begin():
            row = session.get(DiscordGuild, GUILD) or DiscordGuild(guild_id=GUILD, name="Server")
            row.bot_present = value
            session.add(row)

    await world.scheduler.schedule_event(CHANNEL, NOW + timedelta(minutes=1), ["everyone"], "Daily", 1, guild_id=GUILD)
    await world.choose(["castle-battle"])
    present(False)
    world.pings._synced.clear()
    calls = world.calendar.calls
    world.clock.value += timedelta(days=1, minutes=5)
    batch = await world.scheduler.claim_due_events()
    assert (batch.due, batch.missed, world.calendar.calls) == ([], [], calls)
    assert await tracked_kingdoms(world.db) == []

    present(True)
    assert await tracked_kingdoms(world.db) == [830]
    assert [due.message for due in (await world.scheduler.claim_due_events()).due] == ["Daily"]


@pytest.mark.asyncio
async def test_pings_that_are_off_are_not_written_again_and_again():
    world = World()
    await world.choose(["castle-battle"])
    await world.pings.turn_off(GUILD)
    world.pings.sync_guild = AsyncMock(return_value=True)
    for _ in range(3):
        world.clock.value += timedelta(minutes=6)
        await world.pings.sync()
    world.pings.sync_guild.assert_not_awaited()


# --- the daily calendar -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_one_servers_network_error_does_not_stop_the_daily_calendar():
    handler, config, channel = make_handler(settings(1), settings(2), settings(3), guild_ids=(1, 2, 3))
    channel.guild = None
    # A lost connection is tried once more at once, any other error is not.
    lost = aiohttp.ServerDisconnectedError()
    channel.send.side_effect = [lost, lost, RuntimeError("bug"), None]
    assert await handler.post_due_digests(november(11, 8)) == 1
    assert "could not be reached" in handler._post_failures[1]
    channel.send.side_effect = None
    assert await handler.post_due_digests(november(11, 8, 10)) == 2
    nonces = [call.kwargs["nonce"] for call in channel.send.await_args_list]
    assert nonces[0] == nonces[1] == nonces[4] and len(set(nonces)) == 3


@pytest.mark.asyncio
async def test_a_restart_lets_the_calendar_being_posted_be_recorded():
    handler, config, channel = make_handler(settings(1), settings(2), guild_ids=(1, 2))
    channel.guild = None
    sending, answer = asyncio.Event(), asyncio.Event()

    async def send(**_):
        sending.set()
        await answer.wait()

    channel.send = AsyncMock(side_effect=send)
    posting = asyncio.create_task(handler.post_due_digests(november(11, 8)))
    await sending.wait()
    stopping = asyncio.create_task(handler.shutdown())
    await asyncio.sleep(0)
    answer.set()
    await stopping
    assert [guild for guild, _ in config.updates] == [1] and await posting == 1


# --- the event pings' panel ----------------------------------------------------------------------


def test_chosen_events_keep_their_place_in_a_full_menu():
    many = tuple(event(f"event-{number:02}", NOON + timedelta(hours=number)) for number in range(MAX_EVENTS + 5))
    calendar = KingdomCalendar(kingdom=830, fetched_at=NOW, current_week=1, events=many)
    chosen = ["event-29", "not-on-the-calendar"]
    slots = [choice.slot for choice in event_choices(calendar, NOW, chosen)]
    assert len(slots) == MAX_EVENTS and set(chosen) <= set(slots)


@pytest.mark.asyncio
async def test_the_ukrainian_panel_is_ukrainian_and_reads_the_next_ping_once():
    running = event("hall-of-heroes", NOW - timedelta(hours=1), category="GROWTH")
    calendar = KingdomCalendar(kingdom=830, fetched_at=NOW, current_week=1, events=(running,))
    service = SimpleNamespace(now=lambda: NOW, next_ping=AsyncMock(return_value=None))
    saved = PingSettings(GUILD, CHANNEL, 10, None, ("everyone",), ("hall-of-heroes", "castle-battle"))
    guild = SimpleNamespace(id=GUILD, roles=[], get_channel=lambda channel_id: None)
    view = CalendarPingView(
        service, None, author_id=1, guild=guild, calendar=calendar, settings=saved,
        default_channel_id=None, time_zone="UTC", locale=UK,
    )
    await view.build()
    assert {option.value: option.description for option in view.event_select.options} == {
        "hall-of-heroes": "Триває зараз", "castle-battle": "Зараз немає в календарі",
    }
    service.next_ping.assert_awaited_once()
    assert "19:30 UTC, кожні 2 дні" in bear_trap_lines([BearTrap(1, NOW.replace(hour=19, minute=30))], NOW, UK)


# --- what is said about it all ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("days", "english", "ukrainian"),
    [
        (None, "", ""), (1, "every day", "щодня"), (2, "every 2 days", "кожні 2 дні"), (7, "every 7 days", "кожні 7 днів"),
        (21, "every 21 days", "кожен 21 день"),
    ],
)
def test_a_repeat_reads_right_in_both_languages(days, english, ukrainian):
    assert (repeat_words(days), repeat_words(days, UK)) == (english, ukrainian)


def refused(**changed):
    """Why the rules refuse a reminder that differs in ``changed`` from a good one."""
    typed = {"message": "x", "when": "2099-01-01 10:00", "tz": "UTC", "repeat": None} | changed
    with pytest.raises(ReminderProblem) as error:
        day, clock = typed_when(typed["when"], typed["tz"], NOW)
        check_reminder(typed["message"], typed["repeat"], date=day, time=clock, time_zone=typed["tz"], now=NOW)
    return error.value


def test_every_reason_of_the_rules_is_said_in_both_languages():
    found = [
        refused(message=" "), refused(when="tomorrow"), refused(when="2020-01-01 10:00"), refused(tz="No/Zone"),
        refused(when="2099-03-29 03:30", tz="Europe/Kyiv"), refused(when="2099-10-25 03:30", tz="Europe/Kyiv"),
        refused(repeat=999), ReminderProblem("cannot_post", "x"), ReminderProblem("bot_cannot_post", "x"),
    ]
    assert len({problem.code for problem in found}) == len(found)
    for problem in found:
        english = form_problem(None, problem, when="typed", repeat="999")
        ukrainian = form_problem(UK, problem, when="typed", repeat="999")
        # A title says what happened, a text what to do, and nobody reads our own words for it.
        assert all(english) and all(ukrainian) and not set(english) & set(ukrainian)
        assert not english[0].endswith(".") and english[1].endswith(".") and problem.code not in " ".join(english)
        assert re.search("[а-яіїєґ]", ukrainian[0]) and re.search("[а-яіїєґ]", ukrainian[1])


def test_every_refusal_of_the_event_pings_is_said_in_both_languages():
    can, cannot = (discord.Permissions(view_channel=True, send_messages=yes) for yes in (True, False))
    channel = SimpleNamespace(permissions_for=lambda me: cannot)
    common = dict(guild=SimpleNamespace(roles=[]), channel=channel, me=object(), events=["castle-battle"], lead_minutes=10)
    refusals = [
        check_ping_settings(permissions=can, role_id=5, **common).code,
        check_ping_settings(permissions=cannot, role_id=None, **common).code,
        check_ping_settings(permissions=can, role_id=None, **common).code,
        check_ping_settings(permissions=can, role_id=None, **common | {"lead_minutes": 7}).code,
    ]
    assert refusals[:3] == ["unknown_role", "cannot_post", "bot_cannot_post"]
    channel.permissions_for = lambda me: can
    everyone = discord.Permissions(view_channel=True, send_messages=True, mention_everyone=True)
    warnings = [
        code for permissions in (can, everyone)
        for code, _ in check_ping_settings(permissions=permissions, role_id=None, **common).warnings
    ]
    assert warnings == ["ping_dropped", "bot_cannot_ping"]
    said = [ping_problem(None, code, 5) for code in refusals] + [(ping_warning(None, code),) for code in warnings]
    translated = [ping_problem(UK, code, 5) for code in refusals] + [(ping_warning(UK, code),) for code in warnings]
    assert len(set(said)) == len(said) and not {part for texts in said for part in texts} & {
        part for texts in translated for part in texts
    }
    # Who picks nobody is not warned about a mention nobody asked for.
    assert check_ping_settings(permissions=can, role_id=None, nobody=True, **common).warnings == []


@pytest.mark.parametrize(
    ("stored", "english", "ukrainian"),
    [
        ("Missed: not delivered within 30 minutes of 2026-12-10 12:00 UTC (bot or Discord unavailable).",
         "it was not posted at <t:1796904000:f>, because the bot or Discord was not working",
         "його не надіслано <t:1796904000:f>, бо бот або Discord не працював"),
        ("Missing permission to send messages in this channel.", "I may not write in this channel",
         "я не можу писати в цьому каналі"),
        ("The bot can no longer access this channel.", "I can't see this channel any more", "я більше не бачу цього каналу"),
        ("Discord error 503: Service Unavailable", "Discord did not answer", "Discord не відповів"),
        # The exception behind it is for the log, not for a manager.
        ("Unexpected error while sending the reminder: 'NoneType' object is not callable", "something failed on my side",
         "збій на моєму боці"),
        ("Its role was deleted, so it was not pinged.", "the role was deleted, so it was not mentioned",
         "роль видалено, тож її не згадано"),
        ("Roles not found, so not pinged: R4, R5", "the roles R4, R5 were not found, so they were not mentioned",
         "ролі R4, R5 не знайдено, тож їх не згадано"),
        # Nothing is lost when the scheduler learns to say something new.
        ("Something new", "Something new", "Something new"),
    ],
)
def test_what_went_wrong_last_time_is_read_in_the_managers_language(stored, english, ukrainian):
    assert last_problem(None, stored) == english and last_problem(UK, stored) == ukrainian


def test_the_schedulers_own_errors_are_all_known():
    """A reworded error of the scheduler would reach a Ukrainian manager in English."""
    missing = [_missing_roles(names) for names in (["R4"], ["R4", "R5"], ["123456789012345678"], ["1" * 18, "R4"])]
    for stored in missing:
        assert re.search("[а-яіїєґ]", last_problem(UK, stored)) and "123456" not in stored
    assert last_problem(None, missing[-1]) == (
        "the role was deleted, so it was not mentioned; the role R4 was not found, so it was not mentioned"
    )


# --- reading a time --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        # The next one of that clock time.
        ("20:00", "2026-12-28 20:00"), ("8:05", "2026-12-29 08:05"), ("17:30", "2026-12-29 17:30"), ("20.30", "2026-12-28 20:30"),
        # The day comes first; a day that is over for this year is the next year's.
        ("31.12 20:00", "2026-12-31 20:00"), ("1.1 9:00", "2027-01-01 09:00"), ("31.12, 20:00", "2026-12-31 20:00"),
        ("15.06 20:00", "2027-06-15 20:00"),
        # Yesterday is a mistake to be told about, not a year from now.
        ("27.12 20:00", "2026-12-27 20:00"), ("28.12 17:00", "2026-12-28 17:00"),
        ("31.12.2027 20:00", "2027-12-31 20:00"), ("31.12.27 20:00", "2027-12-31 20:00"), ("27.12.2026 20:00", "2026-12-27 20:00"),
        ("2026-12-31 20:00", "2026-12-31 20:00"), ("2026-12-31T20:00", "2026-12-31 20:00"), ("  2026.12.31   20:00 ", "2026-12-31 20:00"),
        ("29.02 20:00", None),
        # A day without its time, another order, words.
        ("10.12", None), ("31/12 20:00", None), ("12/31/2026 8pm", None), ("8pm", None), ("20", None), ("", None),
        ("24:00", None), ("20:60", None), ("31.02 20:00", None), ("2026-13-01 20:00", None),
    ],
)
def test_a_time_is_read_as_people_write_it(typed, expected):
    now = datetime(2026, 12, 28, 17, 30)
    found = read_typed_time(typed, now)
    assert (f"{found:%Y-%m-%d %H:%M}" if found else None) == expected


def test_a_leap_day_is_read_when_there_is_one():
    assert read_typed_time("29.02 20:00", datetime(2027, 12, 28)) == datetime(2028, 2, 29, 20)


def test_a_clock_time_is_the_servers_not_utc():
    # 23:30 in Kyiv on the 10th, when it is still 21:30 UTC.
    now = datetime(2026, 12, 10, 21, 30, tzinfo=UTC)
    assert typed_when("23:00", "Europe/Kyiv", now) == ("2026-12-11", "23:00")
    assert typed_when("23:45", "Europe/Kyiv", now) == ("2026-12-10", "23:45")


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("11.12 19:30", "2026-12-11 19:30"), ("09.12 19:30", "2026-12-09 19:30"), ("2026-12-11 19:30", "2026-12-11 19:30")],
)
def test_a_trap_takes_the_nearest_such_day(typed, expected):
    assert f"{parse_bear_trap_time(typed, NOW):%Y-%m-%d %H:%M}" == expected


# --- names ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "plain"),
    [
        ("⏰ **Castle Battle** starts at 14:00 (Europe/Kyiv) · <t:1798659000:R>", "⏰ Castle Battle starts at 14:00 (Europe/Kyiv)"),
        ("## Bear Trap", "Bear Trap"), ("> quoted __text__", "quoted text"), ("- first", "first"),
        ("Rally <@&5> in <#7>, see </reminders:9>!", "Rally in, see /reminders!"),
        ("**bold that goes on", "bold that goes on"), ("R4_meeting_notes at 5 * 3", "R4_meeting_notes at 5 * 3"),
        ("`code` ~~old~~ ||secret|| *it* _too_", "code old secret it too"), ("[Guide](https://a.b/c)", "Guide"),
        ("<:bear:123> Trap", "Trap"), ("<@&5>", ""),
    ],
)
def test_a_name_has_no_codes_in_it(typed, plain):
    assert plain_text(typed) == plain


def test_roles_are_named_for_a_picture_and_mentioned_in_a_text():
    gone = "123456789012345678"
    guild = SimpleNamespace(id=GUILD, roles=[SimpleNamespace(id=55, name="Officers")])
    stored = ["everyone", "@here", "55", "Officers", "R_4", gone]
    assert ping_labels(stored, guild) == ["@everyone", "@here", "@Officers", "@R_4", "@deleted role"]
    assert mentioned(stored, guild) == "@everyone, @here, <@&55>, @R\\_4, a deleted role"
    assert mentioned([gone], guild, UK) == "видалену роль"
    assert mentioned([NO_PING], guild) == "" and ping_labels([NO_PING], guild) == []
    assert mentioned([]) == "@everyone"
