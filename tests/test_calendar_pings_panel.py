"""**Event pings**: anyone sees what the server is pinged about, a manager gets the controls."""

import asyncio
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import discord
import pytest

from handlers.calendar_pings import (
    PINGS_BUTTON_ID,
    BearTrapModal,
    CalendarPingView,
    bear_trap_lines,
    open_ping_panel,
    utc_offset_note,
)
from services.calendar_ping_service import BearTrap, PingSettings, first_ping
from services.kingshot_calendar_service import CalendarEvent, KingdomCalendar
from tests.test_calendar_handler import make_interaction
from tests.test_calendar_ping_service import GUILD as WORLD_GUILD, World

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


EVERYONE = SimpleNamespace(id=GUILD, name="@everyone", mentionable=False, is_default=lambda: True)
OFFICERS = SimpleNamespace(id=ROLE, name="Officers", mentionable=True, is_default=lambda: False)
UK = discord.Locale.ukrainian


def guild(channel):
    member = SimpleNamespace(id=1, roles=[])
    return SimpleNamespace(
        id=GUILD, roles=[EVERYONE, OFFICERS],
        me=SimpleNamespace(id=99), get_channel={CHANNEL: channel}.get, get_member={1: member}.get,
    )


class Service:
    def __init__(self, settings=None, calendar=CALENDAR):
        self.settings, self.saved, self.calendar = settings, [], calendar

    def now(self):
        return NOW

    async def get(self, guild_id):
        return self.settings

    async def calendar_for(self, guild_id):
        return 795, self.calendar

    async def next_ping(self, settings, calendar, time_zone):
        return first_ping(calendar, settings.events, NOW, time_zone, settings.bear_traps, lead=settings.lead)

    async def save(self, guild_id, **values):
        self.saved.append(values)
        self.settings = PingSettings(guild_id, values["channel_id"], values["lead_minutes"], values["role_id"],
                                     tuple(values["targets"]), tuple(values["events"]),
                                     bear_traps=tuple(values.get("bear_traps") or ()))
        return self.settings

    async def load_artwork(self, keys):
        return {}

    async def turn_off(self, guild_id):
        self.settings = PingSettings(guild_id, self.settings.channel_id, self.settings.lead_minutes,
                                     self.settings.role_id, self.settings.targets, (),
                                     bear_traps=self.settings.bear_traps)


def access(manager=True):
    return SimpleNamespace(
        can_manage=AsyncMock(return_value=manager), require_manager=AsyncMock(return_value=manager),
        is_banned=lambda user_id: False,
    )


def interaction(channel=None, user_id=1, locale=None):
    channel = channel or Channel()
    found = make_interaction(user_id=user_id, guild_id=GUILD)
    found.guild = guild(channel)
    found.channel_id = CHANNEL
    found.data = {"custom_id": PINGS_BUTTON_ID}
    found.locale = locale
    found.response.edit_message = AsyncMock()
    found.response.send_modal = AsyncMock()
    # discord.py says so once a press is put off.
    found.response.is_done = lambda: found.response.defer.await_count > 0
    found.edit_original_response = AsyncMock()
    found.delete_original_response = AsyncMock()
    found.original_response = AsyncMock()
    return found


def saved_settings(*events, lead=10, role=None, targets=("everyone",), traps=()):
    return PingSettings(GUILD, CHANNEL, lead, role, targets, events or ("castle-battle",), bear_traps=traps)


async def panel(service, locale=None, **config):
    """The panel a manager gets who presses the button."""
    pressed = interaction(locale=locale)
    await open_ping_panel(
        pressed, service=service, access=access(),
        guild_configuration_service=SimpleNamespace(get_settings=AsyncMock(return_value=SimpleNamespace(**config))),
    )
    sent = pressed.followup.send.call_args.kwargs
    # A message of components carries no text or embed of its own.
    assert sent["ephemeral"] is True and set(sent) == {"view", "ephemeral", "wait"}
    view = sent["view"]
    assert view.message is pressed.followup.send.return_value and view.timeout == 840
    return view


def texts(view):
    return [item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay)]


def buttons(view):
    return [item for item in view.walk_children() if isinstance(item, discord.ui.Button)]


def picked(menu):
    return [option.value for option in menu.options if option.default]


async def choose(view, menu, *values, **sender):
    """Pick ``values`` in ``menu``, the way Discord reports it."""
    menu._values = list(values)
    pressed = interaction(**sender)
    await menu.callback(pressed)
    return pressed


PING_AT = f"<t:{int((NOW + timedelta(hours=2, minutes=-10)).timestamp())}:F>"


def test_a_member_sees_the_pings_without_controls():
    async def check():
        async def seen(service, locale=None):
            pressed = interaction(locale=locale)
            await open_ping_panel(pressed, service=service, access=access(manager=False))
            sent = pressed.followup.send.call_args.kwargs
            assert sent["ephemeral"] is True and "view" not in sent
            return sent["embed"]

        embed = await seen(Service(saved_settings()))
        assert embed.title == "Event pings" and embed.description.splitlines() == [
            f"In <#{CHANNEL}>, 10 min before each start, mentions @everyone.", f"Next ping {PING_AT}: Castle Battle",
        ]
        assert [(field.name, field.value) for field in embed.fields] == [("Events", "Castle Battle")]

        trap = BearTrap(2, NOW + timedelta(hours=1))
        embed = await seen(Service(saved_settings("bear-trap-2", role=ROLE, targets=(str(ROLE),), traps=(trap,))), UK)
        assert embed.title == "Сповіщення про події" and embed.description.splitlines()[0] == (
            f"У <#{CHANNEL}>, за 10 хв до початку, згадує <@&{ROLE}>."
        )
        assert embed.description.splitlines()[1].endswith(": Bear Trap 2")
        assert [field.name for field in embed.fields] == ["Події", "Bear Trap"]

        assert (await seen(Service(saved_settings(targets=("nobody",))))).description.splitlines()[0].endswith(
            "before each start, mentions nobody."
        )
        off = await seen(Service())
        assert off.description == "Off. A server manager can turn them on." and not off.fields

    asyncio.run(check())


def test_the_panel_is_one_message_with_a_heading_above_each_menu():
    async def check():
        view = await panel(Service(saved_settings()))
        assert isinstance(view, CalendarPingView)
        found = texts(view)
        assert found[0] == f"## Event pings\nOn, next ping {PING_AT}: Castle Battle"
        # Bear Trap first; nothing is said about a list that is not there.
        assert found[1:] == [
            "**Bear Trap**\nNo times yet.", "**Events**", "**Channel**", "**Minutes before the start**",
            "**Who to mention**",
        ]
        assert [(item.label, item.style, item.disabled) for item in buttons(view)] == [
            ("Set times", discord.ButtonStyle.secondary, False), ("Save", discord.ButtonStyle.primary, False),
            ("Preview", discord.ButtonStyle.secondary, False), ("Turn off", discord.ButtonStyle.secondary, False),
        ]
        assert [option.value for option in view.event_select.options] == ["castle-battle"]  # no packs
        assert picked(view.lead_select) == ["10"]
        assert [value.id for value in view.channel_select.default_values] == [CHANNEL]
        # What Discord allows in one message.
        assert len(list(view.walk_children())) <= 40 and sum(map(len, found)) <= 4000

        off = await panel(Service(), UK)
        assert texts(off) == [
            "## Сповіщення про події\nВимкнено. Спершу оберіть події.", "**Bear Trap**\nЧасу ще не вказано.",
            "**Події**", "**Канал**", "**За скільки хвилин**", "**Кого згадати**",
        ]
        assert [item.label for item in buttons(off)] == ["Вказати час", "Зберегти", "Перегляд", "Вимкнути"]
        # Nothing to save, to preview or to turn off.
        assert [item.disabled for item in buttons(off)] == [False, True, True, True]

    asyncio.run(check())


def test_a_manager_picks_events_and_saves_them_with_the_reminder_rules():
    async def check():
        service = Service()
        view = await panel(service)
        assert view.channel_id == CHANNEL  # where the panel was opened
        pressed = await choose(view, view.event_select, "castle-battle")
        pressed.response.defer.assert_awaited_once_with()
        assert view.message is pressed.edit_original_response.return_value
        assert texts(view)[0] == "## Event pings\nOff."
        assert texts(view)[-1] == f"Not saved yet: Castle Battle, <#{CHANNEL}>, 10 min before, @everyone"
        assert service.saved == []

        await view.save_button.callback(interaction())
        assert service.saved == [{"channel_id": CHANNEL, "lead_minutes": 10, "role_id": None, "targets": ["everyone"],
                                  "events": ["castle-battle"], "user_id": 1, "bear_traps": []}]
        assert texts(view)[0] == f"## Event pings\nSaved. Next ping: Castle Battle, {PING_AT}."
        assert "Not saved" not in texts(view)[-1]
        # Said once: the next press shows how things stand again.
        await choose(view, view.lead_select, "30")
        assert texts(view)[0].startswith("## Event pings\nOn, next ping ")
        assert texts(view)[-1].endswith("30 min before, @everyone")

        # Who may not post in the channel cannot have pings posted there.
        closed = interaction(Channel(author=perms(send_messages=False)))
        await view.save_button.callback(closed)
        said = closed.response.send_message.call_args.kwargs
        assert said["ephemeral"] and said["embed"].title == "You can't post in that channel" and len(service.saved) == 1

        # Who may not mention @everyone saves pings without a mention, and is told.
        await view.save_button.callback(interaction(Channel(author=perms(mention_everyone=False))))
        assert service.saved[-1]["targets"] == ["nobody"]
        assert "so the pings are posted without a mention." in texts(view)[0]

    asyncio.run(check())


def test_everyone_is_picked_openly_and_an_empty_menu_mentions_nobody():
    async def check():
        def shown(view):
            return [value.id for value in view.role_select.default_values]

        # What is saved shows as it works today: @everyone is a role of the menu, with the server's id.
        service = Service(saved_settings())
        view = await panel(service)
        assert shown(view) == [GUILD] and not view._dirty()
        assert view.role_select.min_values == 0 and view.role_select.placeholder == "Nobody"

        await choose(view, view.role_select)
        assert shown(view) == [] and texts(view)[-1].endswith("10 min before, nobody mentioned")
        await view.save_button.callback(interaction())
        assert (service.saved[-1]["role_id"], service.saved[-1]["targets"]) == (None, ["nobody"])
        # Opened again it is still nobody, and saving it again changes nothing.
        view = await panel(service)
        assert shown(view) == [] and not view._dirty()
        await view.save_button.callback(interaction())
        assert service.saved[-1]["targets"] == ["nobody"]

        await choose(view, view.role_select, OFFICERS)
        assert shown(view) == [ROLE] and texts(view)[-1].endswith(f", <@&{ROLE}>")
        await view.save_button.callback(interaction())
        assert (service.saved[-1]["role_id"], service.saved[-1]["targets"]) == (ROLE, [str(ROLE)])

        await choose(view, view.role_select, EVERYONE)
        await view.save_button.callback(interaction())
        assert (service.saved[-1]["role_id"], service.saved[-1]["targets"]) == (None, ["everyone"])

        # A role that is shown but not mentioned: said, or the menu would promise a ping.
        dropped = await panel(Service(saved_settings(role=ROLE, targets=("nobody",))))
        assert shown(dropped) == [ROLE] and "Nobody is mentioned now: whoever saved this" in texts(dropped)[-1]
        # A deleted role or channel is not offered: Discord would refuse the whole panel.
        gone = await panel(Service(PingSettings(GUILD, 404, 10, 405, ("405",), ("castle-battle",))))
        assert shown(gone) == [] and gone.channel_select.default_values == []

    asyncio.run(check())


def test_a_save_without_a_channel_or_a_database_says_what_to_do():
    async def check():
        service = Service()
        view = await panel(service, UK)
        await choose(view, view.event_select, "castle-battle")
        view.channel_id = None
        pressed = interaction(locale=UK)
        await view.save_button.callback(pressed)
        embed = pressed.response.send_message.call_args.kwargs["embed"]
        assert (embed.title, embed.description) == (
            "Сповіщенням бракує каналу", "Оберіть його в меню **Канал** і збережіть.",
        )

        view.channel_id = CHANNEL
        service.save = AsyncMock(side_effect=RuntimeError("db"))
        pressed = interaction()
        await view.save_button.callback(pressed)
        sent = pressed.followup.send.call_args.kwargs
        assert sent["ephemeral"] and sent["embed"].title == "The event pings were not saved"
        assert sent["embed"].description == "Try again in a minute."
        # The choice is still there to be saved.
        pressed.edit_original_response.assert_not_awaited()
        assert view.events == ["castle-battle"] and view._dirty()

    asyncio.run(check())


def test_turning_off_keeps_the_rest_of_the_choice():
    async def check():
        trap = BearTrap(1, NOW + timedelta(hours=5))
        service = Service(saved_settings("bear-trap-1", "castle-battle", lead=30, traps=(trap,)))
        view = await panel(service, UK)
        await view.off_button.callback(interaction(locale=UK))
        assert texts(view)[0] == "## Сповіщення про події\nСповіщення про події вимкнено."
        assert service.settings.bear_traps == (trap,) and picked(view.event_select) == []
        assert view.off_button.disabled and not view._dirty() and picked(view.lead_select) == ["30"]

        # Without events there is nothing to ping about: saving says so beforehand.
        service = Service(saved_settings())
        view = await panel(service)
        await choose(view, view.event_select)
        assert texts(view)[-1] == "Not saved yet: no events, so saving turns the pings off."
        await view.save_button.callback(interaction())
        assert texts(view)[0] == "## Event pings\nEvent pings are off." and service.saved[-1]["events"] == []

    asyncio.run(check())


def test_the_panel_that_opened_it_hears_of_every_saved_change_and_of_no_other():
    async def check():
        service, saved = Service(), AsyncMock()
        pressed = interaction()
        await open_ping_panel(pressed, service=service, access=access(), on_saved=saved)
        view = pressed.followup.send.call_args.kwargs["view"]
        await choose(view, view.event_select, "castle-battle")
        works, service.save = service.save, AsyncMock(side_effect=RuntimeError("db"))
        await view.save_button.callback(interaction())
        saved.assert_not_awaited()
        service.save = works
        await view.save_button.callback(interaction())
        assert saved.await_count == 1 and service.settings.enabled
        await view.off_button.callback(interaction())
        assert saved.await_count == 2 and not service.settings.enabled

    asyncio.run(check())


async def send_traps(view, one="", two="", *, form=None, **sender):
    form = form or BearTrapModal(view)
    form.inputs[1]._value, form.inputs[2]._value = one, two
    sent = interaction(**sender)
    await form.on_submit(sent)
    return sent


def test_the_bear_trap_form_only_fills_the_panel():
    async def check():
        service = Service()
        view = await panel(service)
        opened = interaction()
        await view.bear_button.callback(opened)
        assert isinstance(opened.response.send_modal.call_args.args[0], BearTrapModal)

        await send_traps(view, "19:30", "20:00")
        assert service.saved == [] and picked(view.event_select) == ["bear-trap-1", "bear-trap-2"]
        assert texts(view)[1].splitlines()[:2] == ["**Bear Trap**", "19:30 and 20:00 UTC, every 2 days"]
        assert texts(view)[-1].startswith("Not saved yet: Bear Trap 1 and 2, ")
        assert view.bear_button.label == "Change times"

        await view.save_button.callback(interaction())
        [saved] = service.saved
        assert [f"{trap.start:%H:%M}" for trap in saved["bear_traps"]] == ["19:30", "20:00"]
        assert not view._dirty()

        # The form offers the next openings; sent back as they are, nothing changed.
        form = BearTrapModal(view)
        first, second = form.inputs[1].default, form.inputs[2].default
        assert first.endswith(" 19:30") and len(first) == len("2026-12-29 19:30")
        await send_traps(view, first, second)
        assert not view._dirty()
        # Another time alone is a change worth saving.
        await send_traps(view, "21:00", second)
        assert view._dirty() and "Not saved yet" in texts(view)[-1]
        # Clearing a time drops the trap from the pings.
        await send_traps(view, "", second)
        assert picked(view.event_select) == ["bear-trap-2"]
        assert texts(view)[1].splitlines()[1] == "Bear Trap 2 at 20:00 UTC, every 2 days"
        assert len(service.saved) == 1

    asyncio.run(check())


@pytest.mark.parametrize(
    ("typed", "locale", "title", "text"),
    [
        ("25:99", None, "I can't read the time “25:99”", "in game time (UTC)."),
        ("завтра", UK, "Не вдалося прочитати час «завтра»", "за ігровим часом (UTC)."),
        ("2031-06-01 10:00", None, "That opening is too far away", "Give the nearest one."),
        ("2031-06-01 10:00", UK, "Це відкриття надто далеко", "Вкажіть найближче."),
    ],
)
def test_a_trap_time_that_cannot_be_read_opens_the_form_again(typed, locale, title, text):
    async def check():
        service = Service()
        view = await panel(service, locale)
        wrong = await send_traps(view, "19:30", typed, locale=locale)
        sent = wrong.response.send_message.call_args.kwargs
        assert sent["ephemeral"] and sent["embed"].title == title and sent["embed"].description.endswith(text)
        assert view.bear_traps == [] and service.saved == []
        [again] = sent["view"].children
        assert again.label == ("Fix the time" if locale is None else "Виправити час")

        pressed = interaction(locale=locale)
        await again.callback(pressed)
        form = pressed.response.send_modal.call_args.args[0]
        assert (form.inputs[1].default, form.inputs[2].default) == ("19:30", typed)
        # Sent right this time: the panel is filled and the solved problem goes away.
        fixed = await send_traps(view, "19:30", "20:00", form=form, locale=locale)
        fixed.delete_original_response.assert_awaited_once_with()
        assert sent["view"].is_finished()
        fixed.response.send_message.assert_not_awaited()
        assert view.message.edit.call_args.kwargs == {"view": view}
        assert picked(view.event_select) == ["bear-trap-1", "bear-trap-2"]

    asyncio.run(check())


def test_preview_shows_the_next_ping_privately_with_its_picture():
    async def check():
        view = await panel(Service(), translation_languages="uk")
        assert view.preview_button.disabled
        await choose(view, view.event_select, "castle-battle")
        pressed = interaction()
        await view.preview_button.callback(pressed)
        sent = pressed.followup.send.call_args
        assert sent.kwargs["ephemeral"] is True and sent.kwargs["file"].filename == "event-ping.png"
        assert "embed" not in sent.kwargs and not sent.kwargs["allowed_mentions"].everyone
        # As the channel will read it: in the language of the server's posts.
        assert sent.args[0].splitlines()[:2] == ["@everyone", "**Castle Battle** почнеться за 10 хв"]

        view.events = []
        nothing = interaction()
        await view.preview_button.callback(nothing)
        assert nothing.response.send_message.call_args.kwargs["embed"].title == "There is nothing to preview"

    asyncio.run(check())


def test_preview_downloads_the_artwork_the_bot_does_not_have():
    async def check():
        start = NOW + timedelta(hours=3)
        festival = CalendarEvent("winter-snowball", "Winter Snowball Festival", "SPECIAL", start, start + timedelta(hours=5))
        service = Service(calendar=KingdomCalendar(kingdom=795, fetched_at=NOW, current_week=1, events=(festival,)))
        service.load_artwork = AsyncMock(return_value={})
        view = await panel(service)
        await choose(view, view.event_select, "winter-snowball")
        await view.preview_button.callback(interaction())
        service.load_artwork.assert_awaited_once_with(["winter-snowball"])

    asyncio.run(check())


def test_the_panel_says_when_the_calendar_did_not_load():
    async def check():
        service = Service(saved_settings(), calendar=None)
        view = await panel(service)
        assert texts(view)[0].endswith("On. The calendar did not load, so the next ping is not known.")
        assert "only the events chosen before are offered" in texts(view)[2]
        # The saved choice is not lost with the calendar.
        assert picked(view.event_select) == ["castle-battle"] and not view._dirty()

        empty = KingdomCalendar(kingdom=795, fetched_at=NOW, current_week=1, events=())
        view = await panel(Service(saved_settings(), calendar=empty), UK)
        assert texts(view)[0].endswith("Увімкнено. Найближчі два тижні сповіщень не буде.")

    asyncio.run(check())


def test_a_server_without_a_kingdom_is_sent_to_the_settings():
    async def check():
        service = Service()
        service.calendar_for = AsyncMock(return_value=(None, None))
        pressed = interaction(locale=UK)
        await open_ping_panel(pressed, service=service, access=access())
        sent = pressed.followup.send.call_args.kwargs
        assert sent["ephemeral"] and sent["embed"].title == "Сервер ще не має королівства"
        assert "/settings" in sent["embed"].description

    asyncio.run(check())


@pytest.mark.asyncio
async def test_the_next_ping_is_one_that_is_still_to_come():
    world = World()
    await world.choose(["castle-battle", "kingdom-of-power:battle"])
    settings = await world.pings.get(WORLD_GUILD)
    _, calendar = await world.pings.calendar_for(WORLD_GUILD)
    first = await world.pings.next_ping(settings, calendar, "UTC")
    assert first is not None and first.reminder_time == first.start - timedelta(minutes=10)
    # Cancelled under /reminders: the one after it is next.
    [due] = [row for row in world.active() if row.reminder_time.replace(tzinfo=UTC) == first.reminder_time]
    assert await world.scheduler.cancel_event(due.channel_id, due.id)
    second = await world.pings.next_ping(settings, calendar, "UTC")
    assert second is not None and second.start > first.start


# Winter: no summer time anywhere below, so the offsets are fixed.
WINTER = datetime(2026, 12, 10, 10, tzinfo=UTC)


def test_bear_trap_times_are_read_in_game_time_with_the_next_openings():
    one, two = BearTrap(1, datetime(2026, 12, 1, 19, 30, tzinfo=UTC)), BearTrap(2, datetime(2026, 12, 2, 20, tzinfo=UTC))
    stamps = [int(trap.next_start(WINTER).timestamp()) for trap in (one, two)]
    assert bear_trap_lines([two, one], WINTER) == (
        f"19:30 and 20:00 UTC, every 2 days\nNext: <t:{stamps[0]}:f> and <t:{stamps[1]}:f>"
    )
    assert bear_trap_lines([one, two], WINTER, UK) == (
        f"19:30 і 20:00 UTC, кожні 2 дні\nНаступні: <t:{stamps[0]}:f> і <t:{stamps[1]}:f>"
    )
    assert bear_trap_lines([two], WINTER, UK) == f"Bear Trap 2 о 20:00 UTC, кожні 2 дні\nНаступна: <t:{stamps[1]}:f>"
    assert utc_offset_note("Europe/Kyiv", WINTER) == "Europe/Kyiv = UTC+2"
    assert utc_offset_note("Asia/Kolkata", WINTER) == "Asia/Kolkata = UTC+5:30"
    assert utc_offset_note("America/New_York", WINTER) == "America/New_York = UTC−5"
    assert utc_offset_note("UTC", WINTER) == "" and utc_offset_note("Nowhere/Else", WINTER) == ""


def test_the_bear_trap_form_says_how_game_time_stands_to_the_servers_clock():
    async def check():
        service = Service()
        view = await panel(service, time_zone="Europe/Kyiv")
        # A menu cannot show each reader's own time, so it has the server's.
        start = (NOW + timedelta(hours=2)).astimezone(ZoneInfo("Europe/Kyiv"))
        assert view.event_select.options[0].description == f"Next: {start:%a %d %b, %H:%M} Europe/Kyiv"
        service.now = lambda: WINTER
        modal = BearTrapModal(view)
        assert modal.inputs[1].placeholder == "19:30 or 11.12 19:30. Empty: no pings. Europe/Kyiv = UTC+2"
        view.time_zone, view.locale = "America/Argentina/ComodRivadavia", UK
        assert all(len(field.placeholder) <= 100 for field in BearTrapModal(view).inputs.values())

    asyncio.run(check())
