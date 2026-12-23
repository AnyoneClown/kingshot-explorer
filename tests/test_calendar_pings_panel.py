"""/calendar → Event pings: anyone sees what the server is pinged about, a manager gets the controls."""

import asyncio
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from handlers.calendar_handler import CalendarView
from handlers.calendar_pings import (
    PINGS_BUTTON_ID,
    BearTrapModal,
    CalendarPingView,
    bear_trap_lines,
    describe_settings,
    open_ping_panel,
    utc_offset_note,
)
from services.calendar_ping_service import BearTrap, Occurrence, PingSettings, ping_details
from services.kingshot_calendar_service import CalendarEvent, KingdomCalendar
from tests.test_calendar_handler import make_handler, make_interaction

GUILD, CHANNEL, ROLE = 1234, 5678, 91
NOW = datetime.now(UTC)
CALENDAR = KingdomCalendar(
    kingdom=795, fetched_at=NOW, current_week=1,
    events=(
        CalendarEvent("castle-battle", "Castle Battle", "WAR", NOW + timedelta(hours=2), NOW + timedelta(hours=8)),
        CalendarEvent("growth-pack", "Growth Pack", "PACK", NOW + timedelta(hours=2), NOW + timedelta(hours=8)),
    ),
)


def perms(**changed):
    return SimpleNamespace(**{"view_channel": True, "send_messages": True, "mention_everyone": True, **changed})


class Channel:
    def __init__(self, author=None):
        self.id = CHANNEL
        self.author = author or perms()

    def permissions_for(self, member):
        return perms() if member.id == 99 else self.author


def guild(channel):
    member = SimpleNamespace(id=1, roles=[])
    return SimpleNamespace(
        id=GUILD, roles=[SimpleNamespace(id=ROLE, name="Officers", mentionable=True, is_default=lambda: False)],
        me=SimpleNamespace(id=99), get_channel={CHANNEL: channel}.get, get_member={1: member}.get,
    )


class Service:
    def __init__(self, settings=None):
        self.settings, self.saved = settings, []

    def now(self):
        return NOW

    async def get(self, guild_id):
        return self.settings

    async def calendar_for(self, guild_id):
        return 795, CALENDAR

    async def upcoming(self, guild_id, limit=5):
        return []

    async def save(self, guild_id, **values):
        self.saved.append(values)
        self.settings = PingSettings(guild_id, values["channel_id"], values["lead_minutes"], values["role_id"],
                                     tuple(values["targets"]), tuple(values["events"]),
                                     bear_traps=tuple(values.get("bear_traps") or ()))
        return self.settings


def access(manager=True):
    return SimpleNamespace(
        can_manage=AsyncMock(return_value=manager), require_manager=AsyncMock(return_value=manager),
        is_banned=lambda user_id: False,
    )


def interaction(channel, user_id=1):
    found = make_interaction(user_id=user_id, guild_id=GUILD)
    found.guild = guild(channel)
    found.channel_id = CHANNEL
    found.data = {"custom_id": PINGS_BUTTON_ID}
    found.response.edit_message = AsyncMock()
    return found


def test_the_calendar_offers_event_pings_in_a_server_to_anyone_who_presses():
    async def check():
        handler, _, _ = make_handler()
        plain = CalendarView(handler, handler.service.calendar, author_id=1)
        assert PINGS_BUTTON_ID not in [getattr(item, "custom_id", None) for item in plain.children]
        view = CalendarView(handler, handler.service.calendar, author_id=1, pings=True)
        assert PINGS_BUTTON_ID in [item.custom_id for item in view.children]
        # Someone else's calendar: the button opens the pings, not a copy of the calendar.
        stranger = interaction(Channel(), user_id=2)
        assert await view.interaction_check(stranger) is True
        stranger.followup.send.assert_not_awaited()

    asyncio.run(check())


def test_a_member_sees_the_pings_without_controls():
    async def check():
        service = Service(PingSettings(GUILD, CHANNEL, 10, None, ("everyone",), ("castle-battle",)))
        pressed = interaction(Channel())
        await open_ping_panel(pressed, service=service, access=access(manager=False))
        sent = pressed.followup.send.call_args.kwargs
        assert sent["ephemeral"] is True and "view" not in sent
        embed = sent["embed"]
        assert "@everyone" in embed.description and "On" in embed.description
        assert any("Castle Battle" in field.value for field in embed.fields)

    asyncio.run(check())


def test_a_manager_picks_events_and_saves_them_with_the_reminder_rules():
    async def check():
        service = Service()
        pressed = interaction(Channel())
        await open_ping_panel(pressed, service=service, access=access())
        view = pressed.followup.send.call_args.kwargs["view"]
        assert isinstance(view, CalendarPingView)
        assert [option.value for option in view.event_select.options] == ["castle-battle"]  # no packs
        assert [option.value for option in view.lead_select.options if option.default] == ["10"]
        assert view.channel_id == CHANNEL  # where /calendar was used

        view.events = ["castle-battle"]
        await view._save(interaction(Channel()), list(view.events))
        assert service.saved == [{"channel_id": CHANNEL, "lead_minutes": 10, "role_id": None, "targets": ["everyone"],
                                  "events": ["castle-battle"], "user_id": 1, "bear_traps": []}]

        # Who may not post in the channel cannot have pings posted there.
        closed = interaction(Channel(author=perms(send_messages=False)))
        await view._save(closed, ["castle-battle"])
        assert len(service.saved) == 1 and "can't post" in view.notes[0]

        # Who may not ping @everyone saves pings without a mention, and is told.
        quiet = interaction(Channel(author=perms(mention_everyone=False)))
        await view._save(quiet, ["castle-battle"])
        assert service.saved[-1]["targets"] == ["nobody"] and "without a mention" in view.notes[1]

    asyncio.run(check())


async def _panel(service):
    pressed = interaction(Channel())
    await open_ping_panel(pressed, service=service, access=access())
    return pressed.followup.send.call_args.kwargs["view"]


def test_bear_trap_times_are_saved_at_once_and_picked_like_events():
    async def check():
        service = Service()
        view = await _panel(service)
        embed = await view.build_embed()
        assert any(field.name == "Bear Trap" and "no time set" in field.value for field in embed.fields)
        assert [button.label for button in view.children if isinstance(button, discord.ui.Button)] == [
            "Save", "Bear Trap times", "Preview", "Turn off",
        ]

        modal = BearTrapModal(view)
        modal.inputs[1]._value = "25:99"
        modal.inputs[2]._value = ""
        await modal.on_submit(interaction(Channel()))
        assert service.saved == [] and "Trap 1" in view.notes[0]

        modal.inputs[1]._value = "19:30"
        await modal.on_submit(interaction(Channel()))
        [saved] = service.saved
        assert saved["events"] == ["bear-trap-1"] and [trap.trap for trap in saved["bear_traps"]] == [1]
        assert saved["bear_traps"][0].start.strftime("%H:%M") == "19:30"
        assert view.event_select.options[0].value == "bear-trap-1" and view.event_select.options[0].default

        # Clearing the time drops the trap from the pings.
        modal = BearTrapModal(view)
        assert modal.inputs[1].default.endswith("19:30")
        modal.inputs[1]._value = ""
        modal.inputs[2]._value = ""
        await modal.on_submit(interaction(Channel()))
        assert service.saved[-1]["events"] == [] and service.saved[-1]["bear_traps"] == []

    asyncio.run(check())


def test_preview_shows_the_next_ping_privately_with_its_picture():
    async def check():
        view = await _panel(Service())
        assert view.preview_button.disabled
        view.events = ["castle-battle"]
        pressed = interaction(Channel())
        await view._preview(pressed)
        sent = pressed.followup.send.call_args
        assert sent.kwargs["ephemeral"] is True and sent.kwargs["file"].filename == "event-ping.png"
        assert "Castle Battle" in sent.args[0] and sent.kwargs["embed"].thumbnail.url == "attachment://event-ping.png"

        view.events = []
        nothing = interaction(Channel())
        await view._preview(nothing)
        assert "nothing to preview" in nothing.response.send_message.call_args.args[0]

    asyncio.run(check())


# Winter: no summer time anywhere below, so the offsets are fixed.
WINTER = datetime(2026, 12, 10, 10, tzinfo=UTC)


def test_the_panel_lists_events_and_pings_in_plain_words():
    settings = PingSettings(GUILD, CHANNEL, 10, None, ("everyone",), ("castle-battle", "bear-trap-2"))
    choices = {"castle-battle": SimpleNamespace(title="Castle Battle")}
    details = ping_details([Occurrence("castle-battle", "Castle Battle", NOW, category="WAR")], "UTC")
    upcoming = [SimpleNamespace(calendar_details=details, reminder_time=NOW - timedelta(minutes=10))]
    start, ping = int(NOW.timestamp()), int((NOW - timedelta(minutes=10)).timestamp())
    members = SimpleNamespace(roles=[])

    english = describe_settings(settings, choices, members, upcoming)
    assert english.description == f"**On** in <#{CHANNEL}>, **10 min** before each start.\nMentions @everyone."
    assert [(field.name, field.value) for field in english.fields] == [
        ("Events", "Castle Battle, Bear Trap 2"),
        ("Next pings", f"Castle Battle <t:{start}:R>, ping at <t:{ping}:t>"),
    ]
    ukrainian = describe_settings(settings, choices, members, upcoming, locale=discord.Locale.ukrainian)
    assert ukrainian.description == f"**Увімкнено** в <#{CHANNEL}>, за **10 хв** до початку.\nЗгадує @everyone."
    assert [field.name for field in ukrainian.fields] == ["Події", "Найближчі сповіщення"]


def test_bear_trap_times_are_also_shown_on_the_servers_clock():
    trap = BearTrap(1, datetime(2026, 12, 1, 19, 30, tzinfo=UTC))
    lines = bear_trap_lines([trap], WINTER, time_zone="Europe/Kyiv").splitlines()
    assert lines[0].startswith("**Trap 1:** every 2 days at 19:30 UTC (21:30 Europe/Kyiv), next <t:")
    # A server on UTC has nothing to convert.
    assert "(" not in bear_trap_lines([trap], WINTER, time_zone="UTC")
    assert utc_offset_note("Europe/Kyiv", WINTER) == "Europe/Kyiv = UTC+2"
    assert utc_offset_note("Asia/Kolkata", WINTER) == "Asia/Kolkata = UTC+5:30"
    assert utc_offset_note("America/New_York", WINTER) == "America/New_York = UTC−5"
    assert utc_offset_note("UTC", WINTER) == "" and utc_offset_note("Nowhere/Else", WINTER) == ""


def test_the_bear_trap_form_says_how_game_time_stands_to_the_servers_clock():
    async def check():
        service = Service()
        view = await _panel(service)
        view.time_zone = "Europe/Kyiv"
        service.now = lambda: WINTER
        modal = BearTrapModal(view)
        assert modal.inputs[1].placeholder == "19:30 or 2026-12-11 19:30. Empty: no pings. Europe/Kyiv = UTC+2"
        assert all(len(field.placeholder) <= 100 for field in modal.inputs.values())

    asyncio.run(check())
