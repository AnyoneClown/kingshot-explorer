"""``/settings``: one message made of components (LayoutView) with a summary and three screens."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from handlers import command_mentions
from handlers.guild_config_handler import GuildConfigHandler, GuildConfigView
from handlers.permissions import AccessPolicy
from handlers.settings_texts import service_message
from handlers.ui import EmbedColors, site_url
from services.kingshot_calendar_service import CalendarUnavailableError, KingdomNotTrackedError
from services.time_zones import MENU_ZONES, clock_in
from tests.settings_fakes import (
    BOT,
    EVENTS,
    GAME_CODES,
    GUILD,
    KVK,
    MANAGER,
    MEMBER,
    NEWS,
    FakeCalendar,
    FakeGift,
    FakeSettings,
    PanelMessage,
    Press,
    fake_guild,
    http_error,
    synced,
)

ENGLISH, UKRAINIAN = discord.Locale.american_english, discord.Locale.ukrainian
ALL_CHANNELS = (GAME_CODES, EVENTS, KVK, NEWS, BOT)
FULL = {
    "kingdom_id": 795, "gift_code_channel_id": GAME_CODES, "calendar_channel_id": EVENTS, "manager_role_id": 5,
    "time_zone": "Europe/Kyiv", "translation_languages": "en,uk", "use_random_replies": True,
    "update_news_channel_id": BOT, "alliance_notice_aid": 7, "alliance_notice_channel_id": NEWS,
    "alliance_notice_name": "[FKA] Fearless Knights", "kvk_post_channel_id": KVK,
}
PINGS = SimpleNamespace(enabled=True, channel_id=EVENTS, lead_minutes=10, targets=("5", "everyone"))


def flat(components):
    for component in components:
        yield component
        yield from flat(component.get("components") or ())
        if "accessory" in component:
            yield component["accessory"]


def text_of(view) -> str:
    """All the text of a panel, from what would be sent to Discord."""
    texts = [
        part["content"]
        for part in flat(view.to_components())
        if part["type"] == discord.ComponentType.text_display.value
    ]
    return "\n".join(texts)


def block(view, name) -> list[str]:
    """The lines of one setting: the text that starts with its name in bold."""
    texts = [item.content.splitlines() for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay)]
    return next(lines[1:] for lines in texts if lines[0] == f"**{name}**")


def buttons(view) -> list[str]:
    return [item.label for item in view.walk_children() if isinstance(item, discord.ui.Button)]


def picked(select) -> list[int]:
    return [value.id for value in select.default_values]


def panel(service=None, *, guild=None, calendar=None, gift=None, **options) -> GuildConfigView:
    view = GuildConfigView(
        guild_id=GUILD, author_id=MANAGER, guild_config_service=service or FakeSettings(),
        guild=guild, calendar=calendar, gift=gift, **options,
    )
    view.message = PanelMessage()
    return view


async def press(view, button, **options) -> Press:
    interaction = Press(view._guild, **options)
    await button.callback(interaction)
    return interaction


async def pick(view, select, *values) -> Press:
    select._values = [SimpleNamespace(id=value) if isinstance(value, int) else value for value in values]
    return await press(view, select)


async def opened(screen, service=None, **options) -> GuildConfigView:
    """The panel on one of its screens."""
    view = panel(service, **options)
    await view.build()
    if screen:
        await press(view, getattr(view, f"{screen}_button"))
    return view


def check_limits(view) -> int:
    """What Discord accepts in one message made of components."""
    parts = list(flat(view.to_components()))
    assert len(parts) == view.total_children_count <= 40
    assert sum(len(part.get("content", "")) for part in parts) <= 4000
    ids = [part["custom_id"] for part in parts if "custom_id" in part]
    assert len(ids) == len(set(ids))
    for part in parts:
        assert len(part.get("label") or "") <= 80 and len(part.get("placeholder") or "") <= 150
        assert len(part.get("default_values") or ()) <= part.get("max_values", 1)
        if part["type"] == discord.ComponentType.select.value:
            assert 1 <= len(part["options"]) <= 25
            assert all(len(option["label"]) <= 100 for option in part["options"])
        if part["type"] == discord.ComponentType.action_row.value:
            assert 1 <= len(part["components"]) <= 5
    return len(parts)


# -------------------------------------------------------------------- who may open it


def handler(service=None, admins=(MANAGER,)):
    return GuildConfigHandler(
        bot=SimpleNamespace(), guild_config_service=service or FakeSettings(), admin_user_ids=set(admins)
    )


@pytest.mark.asyncio
async def test_configure_rejects_members_without_manage_server():
    interaction = Press(fake_guild(), MEMBER, manager=False)
    await handler()._handle_configure(interaction)
    assert interaction.kinds() == ["send"]
    assert interaction.last("send")["embed"].title == "Not allowed" and interaction.last("send")["ephemeral"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("user_id", "manager"), [(MEMBER, True), (MANAGER, False)], ids=["manager", "bot owner"])
async def test_configure_opens_privately_for_managers_and_bot_owners(user_id, manager):
    interaction = Press(fake_guild(), user_id, manager=manager)
    await handler()._handle_configure(interaction)
    assert interaction.answers[0] == ("defer", {"ephemeral": True, "thinking": True})
    assert text_of(interaction.last("edit")["view"]).startswith("## Server settings\n")


@pytest.mark.asyncio
async def test_configure_outside_a_server_says_so():
    interaction = Press(None, locale="uk")
    await handler()._handle_configure(interaction)
    assert interaction.last("send")["embed"].description == "Цією командою можна користуватися лише на сервері."


@pytest.mark.asyncio
async def test_only_the_manager_who_opened_the_panel_may_press_and_only_while_a_manager():
    view = panel()
    stranger = Press(user_id=MEMBER)
    assert await view.interaction_check(stranger) is False
    assert stranger.last("send") == {
        "content": "Only the person who opened this panel can use its buttons.", "ephemeral": True,
    }
    demoted = Press(manager=False)
    assert await view.interaction_check(demoted) is False and "Manage Server" in demoted.last("send")["embed"].description
    assert await view.interaction_check(Press()) is True


# ----------------------------------------------------------------------- the summary


@pytest.mark.asyncio
async def test_the_summary_is_the_settings_in_sentences():
    service = FakeSettings(**FULL)
    view = await opened(None, service, guild=fake_guild(*ALL_CHANNELS))
    assert text_of(view).splitlines() == [
        "## Server settings",
        "**Kingdom 795**",
        f"Gift codes in <#{GAME_CODES}>, calendar in <#{EVENTS}>, KvK news in <#{KVK}>, notices of [FKA] in <#{NEWS}>, "
        f"bot news in <#{BOT}>.",
        "Chat is translated between English and Ukrainian. AI replies are on.",
        "Reminders use Europe/Kyiv time. Managers: <@&5>.",
    ]
    assert buttons(view) == ["Channels", "Chat", "General", "Open on the site"]
    (link,) = [item for item in view.walk_children() if getattr(item, "url", None)]
    assert link.url == site_url(f"/s/{GUILD}/settings")

    view = await opened(None, service, guild=fake_guild(*ALL_CHANNELS), locale=UKRAINIAN)
    assert text_of(view).splitlines() == [
        "## Налаштування сервера",
        "**Королівство 795**",
        f"Коди в <#{GAME_CODES}>, календар у <#{EVENTS}>, новини KvK у <#{KVK}>, оголошення [FKA] у <#{NEWS}>, "
        f"новини бота в <#{BOT}>.",
        "Чат перекладається між англійською та українською. Відповіді ШІ увімкнено.",
        "Нагадування за часом Europe/Kyiv. Менеджери: <@&5>.",
    ]
    assert buttons(view) == ["Канали", "Чат", "Загальне", "Відкрити на сайті"]


@pytest.mark.asyncio
async def test_the_summary_names_a_channel_once_and_leaves_out_what_is_off():
    values = {"kingdom_id": 795, "gift_code_channel_id": GAME_CODES, "calendar_channel_id": GAME_CODES}
    calendar = FakeCalendar(pings=SimpleNamespace(enabled=True, channel_id=GAME_CODES))
    view = await opened(
        None, FakeSettings(**values, update_news_enabled=False), guild=fake_guild(GAME_CODES), calendar=calendar
    )
    assert text_of(view).splitlines()[2:] == [
        f"Gift codes, calendar and event pings in <#{GAME_CODES}>.",
        "Chat is not translated. AI replies are off.",
        "Reminders use UTC.",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("locale", "label", "sentence"),
    [
        (ENGLISH, "Set up", "The bot needs your kingdom and a channel to start."),
        (UKRAINIAN, "Налаштувати", "Для початку боту потрібні королівство й канал."),
    ],
    ids=str,
)
async def test_without_a_kingdom_the_setup_form_is_the_one_colored_button(locale, label, sentence):
    view = await opened(None, FakeSettings(), locale=locale)
    assert sentence in text_of(view)
    colored = [item for item in view.walk_children() if getattr(item, "style", None) is discord.ButtonStyle.primary]
    assert [item.label for item in colored] == [label]
    interaction = await press(view, view.setup_button)
    assert interaction.modal.channel is not None and interaction.modal.languages is not None

    view = await opened(None, FakeSettings(kingdom_id=795), locale=locale)
    assert label not in buttons(view)

    # The bot news go to the general channel by themselves: the server is not set up by that.
    guild = fake_guild(NEWS)
    guild.system_channel = guild.get_channel(NEWS)
    view = await opened(None, FakeSettings(), guild=guild, locale=locale)
    assert sentence in text_of(view) and f"<#{NEWS}>" in text_of(view)


@pytest.mark.asyncio
async def test_the_setup_form_redraws_the_panel_it_was_opened_from():
    service, calendar = FakeSettings(), FakeCalendar()
    guild = fake_guild(GAME_CODES)
    view = await opened(None, service, guild=guild, calendar=calendar, gift=FakeGift(service))
    form = (await press(view, view.setup_button)).modal
    form.kingdom._value, form.channel._values, form.languages._values = "777", [guild.channels[0]], ["en", "uk"]
    submitted = Press(guild)
    await form.on_submit(submitted)

    shown = text_of(view.message.edits[-1]["view"])
    # The bot news follow the gift codes until somebody picks a channel for them.
    assert "**Kingdom 777**" in shown and f"Gift codes, calendar and bot news in <#{GAME_CODES}>." in shown
    assert f"-# Saved. Posted the calendar in <#{EVENTS}>." in shown
    # Nothing is left to say, so the private receipt goes away.
    assert submitted.kinds() == ["defer", "delete"]


@pytest.mark.asyncio
async def test_a_panel_that_expired_under_an_open_form_stays_expired():
    service = FakeSettings(kingdom_id=795)
    view = await opened("general", service, guild=fake_guild(), calendar=FakeCalendar())
    form = (await press(view, view.kingdom_button)).modal
    view.stop()
    await view.on_timeout()
    form.kingdom._value = "830"
    submitted = Press(view._guild)
    await form.on_submit(submitted)
    # The answer to the form says what was saved instead.
    assert service.now.kingdom_id == 830 and submitted.last("edit")["content"] == "Saved. Kingdom 830."
    assert text_of(view).endswith("This panel has expired. Open `/settings` again.") and len(view.message.edits) == 1
    assert view.kingdom_button.disabled


@pytest.mark.asyncio
async def test_every_screen_replaces_the_message_and_leads_back():
    view = await opened(None, FakeSettings(kingdom_id=795))
    for button, heading in (
        (view.channels_button, "## Channels"), (view.chat_button, "## Chat"), (view.general_button, "## General"),
    ):
        interaction = await press(view, button)
        assert interaction.kinds() == ["defer", "edit"]
        assert text_of(view).startswith(heading) and buttons(view)[-1] == "Back"
        await press(view, view.back_button)
        assert text_of(view).startswith("## Server settings")


@pytest.mark.asyncio
@pytest.mark.parametrize("locale", [ENGLISH, UKRAINIAN], ids=str)
async def test_every_screen_fits_in_a_message_even_when_everything_is_set_and_broken(locale):
    long = {
        **FULL, "time_zone": "America/Argentina/ComodRivadavia", "translation_languages": "en,uk,ko",
        "alliance_notice_name": "[FKA] " + "N" * 94, "translation_skip_channel_ids": ",".join(map(str, range(1000, 1030))),
    }
    skipped = range(1000, 1030)
    alliances = [{"aid": str(aid), "abbr": "ABC", "name": "N" * 120, "member_count": 100} for aid in range(1, 40)]
    counts = []
    for guild in (
        fake_guild(*ALL_CHANNELS, *skipped),
        fake_guild(*ALL_CHANNELS, *skipped, closed=ALL_CHANNELS, roles=()),
        fake_guild(),
    ):
        service = FakeSettings(**long)
        view = await opened(
            None, service, guild=guild, calendar=FakeCalendar(pings=PINGS), gift=FakeGift(service, alliances=alliances),
            joins_the_chat=True, locale=locale,
        )
        counts.append(check_limits(view))
        for button in (view.channels_button, view.chat_button, view.general_button):
            await press(view, button)
            # A change just made says one thing more under its setting.
            for key in ("kingdom", "gift", "calendar", "kvk", "notices", "news", "translation", "time_zone", "ai", "role"):
                view._saved(key, "x" * 150)
            await view.build()
            counts.append(check_limits(view))
    # The fullest one: Channels with a warning on top and the button that posts a missing panel.
    assert max(counts) == 28


@pytest.mark.asyncio
async def test_an_expired_panel_disables_every_control_but_the_link_and_says_so():
    command_mentions.remember([SimpleNamespace(name="settings", id=5)])
    view = await opened(None, FakeSettings(**FULL), guild=fake_guild(*ALL_CHANNELS))
    message = view.message
    await view.on_timeout()
    controls = [item for item in view.walk_children() if hasattr(item, "disabled")]
    assert [item.label for item in controls if not item.disabled] == ["Open on the site"]
    assert text_of(view).endswith("This panel has expired. Open </settings:5> again.") and len(message.edits) == 1

    view = await opened("channels", FakeSettings(**FULL), guild=fake_guild(*ALL_CHANNELS), locale=UKRAINIAN)
    await view.on_timeout()
    assert text_of(view).endswith("Час цієї панелі минув. Відкрийте </settings:5> ще раз.")
    assert check_limits(view) and all(item.disabled for item in view.walk_children() if hasattr(item, "disabled"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("locale", "title", "text"),
    [
        (ENGLISH, "That did not work", "Try again in a minute."),
        (UKRAINIAN, "Не вдалося це зробити", "Спробуйте ще раз за хвилину."),
    ],
    ids=str,
)
async def test_a_failed_press_is_answered_and_the_panel_stays_usable(locale, title, text):
    view, interaction = panel(), Press(locale=locale)
    await view.on_error(interaction, RuntimeError("down"), view.kingdom_button)
    answer = interaction.last("send")
    assert answer["ephemeral"] is True and "content" not in answer
    assert (answer["embed"].title, answer["embed"].description) == (title, text)
    assert answer["embed"].color == EmbedColors.ERROR


@pytest.mark.asyncio
async def test_what_was_said_about_a_change_is_gone_on_the_next_press():
    view = await opened("chat", FakeSettings())
    await press(view, view.toggle_random_replies_button)
    # Redrawn while nobody pressed anything: there is no reason to take it back.
    for _ in range(2):
        assert block(view, "AI replies") == ["On. The bot answers when mentioned.", "-# Saved."]
        await view.redraw()
    await pick(view, view.translation_languages_select)
    assert block(view, "AI replies") == ["On. The bot answers when mentioned."]
    await press(view, view.back_button)
    await press(view, view.chat_button)
    assert "Saved" not in text_of(view)


# --------------------------------------------------------- channels that do not work


@pytest.mark.asyncio
async def test_one_warning_names_the_closed_channels_together_and_only_what_is_missing():
    no_send = discord.Permissions(view_channel=True, embed_links=True, attach_files=True)
    no_files = discord.Permissions(view_channel=True, send_messages=True, embed_links=True)
    guild = fake_guild(
        *ALL_CHANNELS, permissions={GAME_CODES: no_send, EVENTS: no_send, NEWS: no_send, KVK: no_files}
    )
    for screen in (None, "channels"):
        view = await opened(screen, FakeSettings(**{**FULL, "update_news_channel_id": 1}), guild=guild)
        warning = view.children[0]
        assert isinstance(warning, discord.ui.Container) and len(view.children) == 2
        assert [item.content for item in warning.children] == [
            f"I can't post in <#{GAME_CODES}>, <#{EVENTS}> and <#{NEWS}>. Allow me Send Messages there.\n"
            f"In <#{KVK}> I post without pictures. Allow me Attach Files there.\n"
            "Bot news: the channel was deleted. Pick another one."
        ]
    # Not "posted every day" about a channel nothing can go to.
    assert block(view, "Daily event calendar") == []

    view = await opened("channels", FakeSettings(**{**FULL, "update_news_channel_id": 1}), guild=guild, locale=UKRAINIAN)
    assert view.children[0].children[0].content == (
        f"Не можу писати в <#{GAME_CODES}>, <#{EVENTS}> і <#{NEWS}>. Дозвольте мені там «Надсилати повідомлення».\n"
        f"У <#{KVK}> публікую без картинок. Дозвольте мені там «Прикріплювати файли».\n"
        "Новини бота: канал видалено. Оберіть інший."
    )

    view = await opened("channels", FakeSettings(**FULL), guild=fake_guild(*ALL_CHANNELS))
    assert len(view.children) == 1 and block(view, "Daily event calendar")[0].startswith("Posted every day at <t:")


@pytest.mark.asyncio
async def test_a_deleted_channel_or_role_is_not_preselected_and_a_thread_is_named():
    values = {**FULL, "calendar_channel_id": 1, "kvk_post_channel_id": KVK}
    guild = fake_guild(GAME_CODES, NEWS, BOT, KVK, kinds={KVK: discord.ChannelType.public_thread}, roles=())
    view = await opened("channels", FakeSettings(**values), guild=guild)
    assert picked(view.gift_channel_select) == [GAME_CODES] and picked(view.calendar_channel_select) == []
    assert picked(view.kvk_channel_select) == [] and f"Now in <#{KVK}>." in block(view, "KvK news")
    await press(view, view.general_button)
    assert picked(view.manager_role_select) == []
    for _ in range(2):  # once, however often the panel is drawn
        assert block(view, "Manager role") == ["The role was deleted. Pick another one."]
        await view.redraw()


# ------------------------------------------------------------------------- channels


@pytest.mark.asyncio
async def test_an_empty_menu_is_off_and_a_channel_in_it_is_on():
    view = await opened("channels", FakeSettings(kingdom_id=795, update_news_enabled=False), guild=fake_guild(BOT))
    menus = [
        view.gift_channel_select, view.calendar_channel_select, view.kvk_channel_select, view.notice_channel_select,
        view.news_channel_select,
    ]
    assert {menu.placeholder for menu in menus} == {"Off. Pick a channel"} and not any(map(picked, menus))
    assert "Turn off" not in buttons(view) and "Turn on" not in buttons(view)
    assert block(view, "KvK news") == ["The opponent, the daily score and the winner."]
    assert block(view, "Alliance notices") == ["The alliance's notice from the game, translated."]

    view = await opened("channels", FakeSettings(), locale=UKRAINIAN)
    assert view.gift_channel_select.placeholder == "Вимкнено. Оберіть канал"
    assert block(view, "Новини KvK") == ["Суперник, щоденний рахунок і переможець."]
    assert block(view, "Оголошення альянсу") == ["Оголошення альянсу з гри, з перекладом."]


@pytest.mark.asyncio
async def test_bot_news_show_the_channel_they_go_to_and_clearing_it_switches_them_off():
    # Nobody chose: they go to the general channel, and the menu shows that one.
    guild = fake_guild(BOT)
    guild.system_channel = guild.channels[0]
    service = FakeSettings(kingdom_id=795)
    view = await opened("channels", service, guild=guild)
    assert picked(view.news_channel_select) == [BOT]

    await pick(view, view.news_channel_select)
    assert service.updates[-1] == {"update_news_channel_id": None, "update_news_enabled": False}
    assert picked(view.news_channel_select) == [] and block(view, "Bot news")[-1] == "-# Saved."
    await pick(view, view.news_channel_select, BOT)
    assert service.updates[-1] == {"update_news_channel_id": BOT, "update_news_enabled": True}
    assert picked(view.news_channel_select) == [BOT]


@pytest.mark.asyncio
async def test_picking_the_gift_channel_posts_the_panel_there():
    service = FakeSettings(kingdom_id=795)
    gift, guild = FakeGift(service), fake_guild(GAME_CODES, NEWS)
    view = await opened("channels", service, guild=guild, gift=gift)
    await pick(view, view.gift_channel_select, GAME_CODES)
    assert gift.posted == [GAME_CODES] and service.now.gift_code_channel_id == GAME_CODES
    assert block(view, "Gift codes") == [f"-# Saved. Members can add their Governor ID in <#{GAME_CODES}> now."]
    assert "Post the gift-code panel" not in buttons(view)

    # Cleared: the panel goes away with the channel.
    await pick(view, view.gift_channel_select)
    assert guild.get_channel(GAME_CODES).messages == set()
    assert (service.now.gift_code_channel_id, service.now.gift_panel_message_id) == (None, None)
    assert block(view, "Gift codes") == ["New codes and their results.", "-# Saved."]

    # Where the bot may not pin it, a manager is asked to.
    gift.pinned, view.locale = False, UKRAINIAN
    await pick(view, view.gift_channel_select, NEWS)
    assert block(view, "Подарункові коди") == [
        f"-# Збережено. Учасники вже можуть додати свій ID правителя в <#{NEWS}>. "
        "Закріпіть панель, щоб її завжди було легко знайти."
    ]


@pytest.mark.asyncio
async def test_the_button_that_posts_the_panel_is_there_only_when_it_is_gone():
    service = FakeSettings(
        kingdom_id=795, gift_code_channel_id=GAME_CODES, gift_panel_channel_id=GAME_CODES, gift_panel_message_id=8000
    )
    gift, guild = FakeGift(service), fake_guild(GAME_CODES)
    channel = guild.get_channel(GAME_CODES)
    channel.messages.add(8000)
    view = await opened("channels", service, guild=guild, gift=gift)
    assert block(view, "Gift codes") == [] and "Post the gift-code panel" not in buttons(view)

    channel.messages.clear()  # somebody deleted it
    view = await opened("channels", service, guild=guild, gift=gift)
    assert block(view, "Gift codes") == ["Members have no buttons there now."]
    assert view.post_panel_button.style is discord.ButtonStyle.secondary
    await press(view, view.post_panel_button)
    assert gift.posted == [GAME_CODES] and "Post the gift-code panel" not in buttons(view)
    assert block(view, "Gift codes") == [f"-# Members can add their Governor ID in <#{GAME_CODES}> now."]

    view = await opened("channels", FakeSettings(gift_code_channel_id=GAME_CODES), guild=guild, locale=UKRAINIAN)
    assert block(view, "Подарункові коди") == ["Кнопок для учасників там зараз немає."]
    assert "Опублікувати панель подарункових кодів" in buttons(view)


@pytest.mark.asyncio
async def test_a_panel_that_cannot_be_posted_is_explained_and_the_button_stays():
    service = FakeSettings(kingdom_id=795)
    gift = FakeGift(service, error=http_error())
    view = await opened("channels", service, guild=fake_guild(GAME_CODES), gift=gift)
    await pick(view, view.gift_channel_select, GAME_CODES)
    assert service.now.gift_code_channel_id == GAME_CODES
    assert block(view, "Gift codes") == ["Members have no buttons there now.", "-# Saved."]
    await press(view, view.post_panel_button)
    assert block(view, "Gift codes")[-1] == "The panel could not be posted. Try again in a minute."

    # In a closed channel the warning on top says why.
    view = await opened("channels", service, guild=fake_guild(GAME_CODES, closed=(GAME_CODES,)), gift=gift)
    await press(view, view.post_panel_button)
    assert "I can't post in" in text_of(view) and block(view, "Gift codes") == ["Members have no buttons there now."]

    # A deleted channel has nowhere to post the panel to.
    view = await opened("channels", service, guild=fake_guild(), gift=gift)
    assert "Post the gift-code panel" not in buttons(view)
    # Cleared on the site while the panel was open.
    await service.update_for_guild(GUILD, gift_code_channel_id=None)
    await press(view, view.post_panel_button)
    assert block(view, "Gift codes") == ["New codes and their results."]


@pytest.mark.asyncio
async def test_picking_a_calendar_channel_with_a_kingdom_saves_and_posts():
    service, calendar = FakeSettings(kingdom_id=795), FakeCalendar()
    view = await opened("channels", service, guild=fake_guild(EVENTS), calendar=calendar)
    await pick(view, view.calendar_channel_select, EVENTS)
    assert service.updates == [{"calendar_channel_id": EVENTS, "calendar_last_posted_on": None}]
    assert calendar.posted == [GUILD]
    at = int(datetime.now(UTC).replace(hour=8, minute=0, second=0, microsecond=0).timestamp())
    assert block(view, "Daily event calendar") == [
        f"Posted every day at <t:{at}:t>.", f"-# Saved. Posted the calendar in <#{EVENTS}>.",
    ]

    calendar.post_result = (False, "Could not post the calendar: Discord rejected the message (400).")
    view.locale = UKRAINIAN
    await pick(view, view.calendar_channel_select, EVENTS)
    assert block(view, "Щоденний календар подій") == [
        f"Публікується щодня о <t:{at}:t>.", "-# Збережено.",
        "Не вдалося опублікувати календар: Discord відхилив повідомлення (400).",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("posted", "said"),
    [
        (True, [f"-# Saved. Posted today's calendar in <#{EVENTS}>."]),
        (False, ["-# Saved.", "Could not post the calendar: kingshot.net is not answering."]),
    ],
)
async def test_the_alliances_that_arrive_later_leave_what_was_said_about_a_change(posted, said):
    service, arrive = FakeSettings(kingdom_id=795), asyncio.Event()
    calendar, gift = FakeCalendar(), FakeGift(service)
    if not posted:
        calendar.post_result = (False, said[-1])
    listed = gift.look_up_alliances

    async def slow(kingdom):
        await arrive.wait()
        return await listed(kingdom)

    gift.look_up_alliances = slow
    view = await opened(None, service, guild=fake_guild(EVENTS), calendar=calendar, gift=gift)
    opening = asyncio.create_task(press(view, view.channels_button))
    while not view._loading:
        await asyncio.sleep(0)
    await pick(view, view.calendar_channel_select, EVENTS)
    assert block(view, "Daily event calendar")[1:] == said and view.alliance_select.disabled
    arrive.set()
    await opening
    assert block(view, "Daily event calendar")[1:] == said and not view.alliance_select.disabled


@pytest.mark.asyncio
async def test_two_changes_of_one_setting_at_once_are_said_as_one():
    service = FakeSettings(kingdom_id=795)
    view = await opened("channels", service, guild=fake_guild(EVENTS), gift=FakeGift(service))
    save, first_saved = service.update_for_guild, asyncio.Event()

    async def slow(guild_id, **changes):
        settings = await save(guild_id, **changes)
        if "alliance_notice_aid" in changes:
            await first_saved.wait()
        return settings

    service.update_for_guild = slow
    view.alliance_select._values = ["83900004"]
    alliance = asyncio.create_task(press(view, view.alliance_select))
    while not service.updates:
        await asyncio.sleep(0)
    await pick(view, view.notice_channel_select, EVENTS)
    said = block(view, "Alliance notices")
    assert said[-1].startswith(f"-# Saved. The current notice appears in <#{EVENTS}>")
    first_saved.set()
    await alliance
    assert len([line for line in block(view, "Alliance notices") if "Saved." in line]) == 1


@pytest.mark.asyncio
async def test_a_panel_that_cannot_be_drawn_again_does_not_fail_the_change():
    service = FakeSettings(kingdom_id=795)
    view = await opened("general", service, guild=fake_guild(), calendar=FakeCalendar())
    form = (await press(view, view.kingdom_button)).modal
    read, view._settings = view._settings, AsyncMock(side_effect=RuntimeError("db"))
    # The event pings call this after saving, too.
    assert await view.redraw() is False
    form.kingdom._value = "830"
    submitted = Press(view._guild)
    await form.on_submit(submitted)
    assert service.now.kingdom_id == 830 and submitted.last("edit")["content"] == "Saved. Kingdom 830."
    view._settings = read
    assert await view.redraw() is True


@pytest.mark.asyncio
async def test_clearing_the_calendar_channel_stops_the_daily_post():
    service, calendar = FakeSettings(calendar_channel_id=EVENTS, kingdom_id=795), FakeCalendar()
    view = await opened("channels", service, calendar=calendar)
    await pick(view, view.calendar_channel_select)
    assert service.updates == [{"calendar_channel_id": None}] and calendar.posted == []
    assert block(view, "Daily event calendar")[0].startswith("The week's events, every day at <t:")


@pytest.mark.asyncio
async def test_picking_a_calendar_channel_without_a_kingdom_asks_for_the_kingdom_and_saves_both():
    service, calendar = FakeSettings(), FakeCalendar()
    guild = fake_guild(EVENTS)
    view = await opened("channels", service, guild=guild, calendar=calendar, gift=FakeGift(service))
    form = (await pick(view, view.calendar_channel_select, EVENTS)).modal
    assert form is not None and form.channel is None and service.updates == []
    # The form may be closed without an answer: the menu is empty again until it is sent.
    assert len(view.message.edits) == 1 and picked(view.calendar_channel_select) == []

    form.kingdom._value = " 795 "
    submitted = Press(guild)
    await form.on_submit(submitted)
    await asyncio.gather(*view._background)
    assert calendar.verified == [795] and calendar.posted == [GUILD]
    assert service.updates == [{"kingdom_id": 795, "calendar_last_posted_on": None, "calendar_channel_id": EVENTS}]
    assert submitted.kinds() == ["defer", "delete"]
    shown = view.message.edits[1]["view"]
    assert shown is view and picked(view.calendar_channel_select) == [EVENTS]
    assert block(view, "Daily event calendar")[-1] == f"-# Saved. Posted today's calendar in <#{EVENTS}>."
    # The kingdom's alliances can be picked now.
    assert [option.value for option in view.alliance_select.options] == ["83900004", "83900001"]


@pytest.mark.asyncio
async def test_the_kvk_news_channel_is_saved_with_what_follows():
    service = FakeSettings(kingdom_id=830)
    view = await opened("channels", service, guild=fake_guild(KVK))
    await pick(view, view.kvk_channel_select, KVK)
    # The latest news is due in a new channel: it shows that the channel works.
    assert service.updates == [{"kvk_post_channel_id": KVK, "kvk_post_last": None}]
    assert block(view, "KvK news")[-1].startswith("-# Saved. During a KvK its latest news appears there")
    await pick(view, view.kvk_channel_select)
    assert service.now.kvk_post_channel_id is None and block(view, "KvK news")[-1] == "-# Saved."

    view = await opened("channels", FakeSettings(kvk_post_channel_id=KVK), guild=fake_guild(KVK))
    assert block(view, "KvK news")[1:] == ["Nothing is posted until the kingdom is set."]


@pytest.mark.asyncio
async def test_event_pings_say_where_they_go_and_open_their_own_panel():
    async def line(pings, locale=None):
        view = await opened("channels", FakeSettings(), calendar=FakeCalendar(pings=pings), locale=locale)
        return block(view, "Сповіщення про події" if locale else "Event pings"), view.pings_button.label

    assert await line(PINGS) == ([f"In <#{EVENTS}>, 10 min before, pings <@&5> and @everyone."], "Change")
    assert await line(PINGS, UKRAINIAN) == ([f"У <#{EVENTS}>, за 10 хв, згадує <@&5> і @everyone."], "Змінити")
    nobody = SimpleNamespace(**{**vars(PINGS), "targets": ("nobody",)})
    assert await line(nobody) == ([f"In <#{EVENTS}>, 10 min before."], "Change")
    # Never set up reads as off.
    for off in (None, SimpleNamespace(**{**vars(PINGS), "enabled": False})):
        assert await line(off) == (["Off."], "Set up")
    assert await line(None, UKRAINIAN) == (["Вимкнено."], "Налаштувати")

    calendar = FakeCalendar()
    view = await opened("channels", FakeSettings(), calendar=calendar)
    interaction = await press(view, view.pings_button)
    calendar.open_pings.assert_awaited_once()
    assert calendar.open_pings.await_args.args == (interaction,)
    # Saved in that panel: this one says so without another press.
    calendar.ping_service.get.return_value = PINGS
    await calendar.open_pings.await_args.kwargs["on_saved"]()
    assert block(view, "Event pings") == [f"In <#{EVENTS}>, 10 min before, pings <@&5> and @everyone."]
    assert view.pings_button.label == "Change" and len(view.message.edits) == 1


# ---------------------------------------------------------------- alliance notices


@pytest.mark.asyncio
async def test_an_alliance_and_a_channel_switch_its_notices_on_and_clearing_one_switches_them_off():
    service = FakeSettings(kingdom_id=830)
    gift = FakeGift(service)
    view = await opened("channels", service, guild=fake_guild(NEWS), gift=gift)
    # The screen is shown at once and gets the alliances a moment later.
    assert gift.asked == [830]
    assert [(option.label, option.value, option.description) for option in view.alliance_select.options] == [
        ("[KOR] Serendipity", "83900004", "92 members"), ("[AAO] Against_All_Odds", "83900001", None),
    ]
    await pick(view, view.alliance_select, "83900001")
    assert block(view, "Alliance notices")[1:] == ["Pick a channel for them too.", "-# Saved."]
    await pick(view, view.notice_channel_select, NEWS)
    assert block(view, "Alliance notices")[1:] == [
        f"-# Saved. The current notice appears in <#{NEWS}> in a few minutes, then every new one."
    ]
    assert [option.value for option in view.alliance_select.options if option.default] == ["83900001"]
    await pick(view, view.alliance_select)
    assert block(view, "Alliance notices")[1:] == ["Pick the alliance too.", "-# Saved."]
    assert service.updates == [
        {"alliance_notice_aid": 83900001, "alliance_notice_name": "[AAO] Against_All_Odds", "alliance_notice_last": None},
        {"alliance_notice_channel_id": NEWS, "alliance_notice_last": None},
        {"alliance_notice_aid": None, "alliance_notice_name": None, "alliance_notice_last": None},
    ]
    # Opening the screen again does not ask for the same list.
    await press(view, view.channels_button)
    assert gift.asked == [830]


@pytest.mark.asyncio
async def test_the_alliance_menu_says_why_it_is_empty_and_still_lets_a_saved_alliance_be_cleared():
    async def menu(gift, **values):
        view = await opened("channels", FakeSettings(**values), gift=gift)
        select = view.alliance_select
        return select.disabled, select.placeholder, [(option.label, option.default) for option in select.options]

    assert await menu(FakeGift()) == (True, "Set the server's kingdom first", [("—", False)])
    broken = FakeGift(list_error=RuntimeError("down"))
    disabled, placeholder, _ = await menu(broken, kingdom_id=830)
    assert disabled and "did not load" in placeholder
    disabled, _, options = await menu(broken, kingdom_id=830, alliance_notice_aid=5, alliance_notice_name="[OLD] Small")
    assert not disabled and options == [("[OLD] Small", True)]


@pytest.mark.asyncio
async def test_an_alliance_of_the_kingdom_before_is_not_saved():
    service = FakeSettings(kingdom_id=830)
    gift = FakeGift(service)
    view = await opened("channels", service, gift=gift)
    await service.update_for_guild(GUILD, kingdom_id=555)  # changed on the site
    service.updates.clear()
    await pick(view, view.alliance_select, "83900004")
    assert service.updates == [] and gift.asked == [830, 555]


# ----------------------------------------------------------------------------- chat


@pytest.mark.asyncio
async def test_chat_translation_menu_shows_the_saved_languages():
    async def chat(locale=None, **values):
        view = await opened("chat", FakeSettings(**values), locale=locale)
        options = view.translation_languages_select.options
        line = block(view, "Переклад чату" if locale else "Chat translation")[0]
        return line, [option.value for option in options if option.default], options

    line, chosen, options = await chat(translation_languages="en")
    assert line == "Messages in other languages are translated into English." and chosen == ["en"]
    assert len(options) <= 25 and (options[1].label, options[1].description) == ("Ukrainian", "Українська")
    line, chosen, _ = await chat(translation_languages="ko,en,uk")
    assert line == "Chat is translated between English, Ukrainian and Korean." and chosen == ["en", "uk", "ko"]
    line, _, options = await chat(UKRAINIAN, translation_languages="zh-CN,en")
    assert line == "Чат перекладається між англійською та китайською (спрощеною)."
    assert options[4].label == "Німецька"
    # One panel's saved choice does not leak into the next panel.
    line, chosen, _ = await chat()
    assert line == "Off. Pick up to 3 languages your members write in." and chosen == []


@pytest.mark.asyncio
async def test_picking_languages_turns_chat_translation_on_and_clearing_the_menu_off():
    service = FakeSettings()
    view = await opened("chat", service)
    await pick(view, view.translation_languages_select, "uk", "en")
    assert block(view, "Chat translation") == ["Chat is translated between English and Ukrainian.", "-# Saved."]
    await pick(view, view.translation_languages_select)
    # Stored as "": switched off on purpose, unlike a server that never chose.
    assert service.updates == [{"translation_languages": "en,uk"}, {"translation_languages": ""}]
    lines = block(view, "Chat translation")
    assert lines[0].startswith("Off.")
    assert lines[1] == "-# Saved. Members can still translate one message for themselves: Apps → Translate."


@pytest.mark.asyncio
async def test_channels_without_translation_are_picked_only_while_chat_is_translated():
    view = await opened("chat", FakeSettings(translation_skip_channel_ids="4,5"))
    assert view.skip_channels_select not in list(view.walk_children())

    service = FakeSettings(translation_languages="en,uk")
    guild = fake_guild(NEWS, BOT)
    view = await opened("chat", service, guild=guild)
    select = view.skip_channels_select
    assert select in list(view.walk_children()) and select.max_values == 25
    assert select.placeholder == "Channels without translation" and "Chat is not translated here:" not in text_of(view)
    await pick(view, select, BOT, NEWS)
    assert service.updates == [{"translation_skip_channel_ids": f"{BOT},{NEWS}"}]
    assert picked(select) == [BOT, NEWS] and "Chat is not translated here:" in text_of(view)
    # A channel deleted since is not offered, or Discord would refuse the message.
    view = await opened("chat", service, guild=fake_guild(BOT), locale=UKRAINIAN)
    assert picked(view.skip_channels_select) == [BOT] and "Тут чат не перекладається:" in text_of(view)
    await pick(view, view.skip_channels_select)
    assert service.now.translation_skip_channel_ids is None
    assert view.skip_channels_select.placeholder == "Канали без перекладу"


@pytest.mark.asyncio
async def test_ai_replies_are_switched_and_joining_the_chat_is_promised_only_when_it_happens():
    service = FakeSettings()
    view = await opened("chat", service)
    assert block(view, "AI replies") == ["Off. The bot does not answer mentions."]
    assert view.toggle_random_replies_button.label == "Turn on"
    interaction = await press(view, view.toggle_random_replies_button)
    assert interaction.kinds() == ["defer", "edit"] and service.updates == [{"use_random_replies": True}]
    assert block(view, "AI replies") == ["On. The bot answers when mentioned.", "-# Saved."]
    assert view.toggle_random_replies_button.label == "Turn off"

    view = await opened("chat", service, joins_the_chat=True, locale=UKRAINIAN)
    assert block(view, "Відповіді ШІ") == [
        "Увімкнено. Бот відповідає, коли його згадують, і часом сам долучається до розмови."
    ]


# -------------------------------------------------------------------------- general


@pytest.mark.asyncio
async def test_the_kingdom_form_starts_with_the_saved_kingdom_and_redraws_the_panel():
    service = FakeSettings(kingdom_id=795)
    view = await opened("general", service, calendar=FakeCalendar())
    form = (await press(view, view.kingdom_button)).modal
    assert form.kingdom.default == "795" and form.channel is None
    form.kingdom._value = "830"
    submitted = Press(fake_guild())
    await form.on_submit(submitted)
    assert service.updates == [{"kingdom_id": 830, "calendar_last_posted_on": None}]
    assert block(view, "Kingdom") == ["830", "-# Saved."] and submitted.kinds() == ["defer", "delete"]


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", ["", "abc", "0", "-5", "100000", "7.5"])
async def test_a_wrong_kingdom_number_is_explained_and_can_be_corrected(typed):
    service, calendar = FakeSettings(), FakeCalendar()
    view = await opened("general", service, calendar=calendar)
    form = (await press(view, view.kingdom_button)).modal
    form.kingdom._value = typed
    submitted = Press(fake_guild())
    await form.on_submit(submitted)
    answer = submitted.last("edit")
    assert answer["embed"].title == "This is not a kingdom number"
    reopened = Press(fake_guild())
    await answer["view"].reopen_button.callback(reopened)
    assert (reopened.modal.kingdom.default or "") == typed
    assert service.updates == [] and calendar.verified == [] and view.message.edits == []


@pytest.mark.asyncio
async def test_a_kingdom_unknown_to_the_calendar_is_not_saved_and_one_that_cannot_be_checked_is():
    service = FakeSettings()
    view = await opened("general", service, calendar=FakeCalendar(KingdomNotTrackedError(4242)))
    form = (await press(view, view.kingdom_button)).modal
    form.kingdom._value = "4242"
    submitted = Press(fake_guild(), locale="uk")
    await form.on_submit(submitted)
    assert submitted.last("edit")["embed"].title == "Королівства 4242 немає на kingshot.net" and service.updates == []

    view = await opened("general", service, calendar=FakeCalendar(CalendarUnavailableError("down")))
    form = (await press(view, view.kingdom_button)).modal
    form.kingdom._value = "795"
    submitted = Press(fake_guild())
    await form.on_submit(submitted)
    assert service.now.kingdom_id == 795
    # Saved, and the receipt stays to say that it was not checked.
    assert "could not be checked. It is saved anyway." in submitted.last("edit")["embed"].description
    assert "delete" not in submitted.kinds()


@pytest.mark.asyncio
async def test_a_new_kingdom_switches_the_old_kingdoms_alliance_off_and_says_so():
    values = {"kingdom_id": 830, "alliance_notice_aid": 83900004, "alliance_notice_name": "[KOR] Serendipity"}
    service = FakeSettings(**values)
    view = await opened("general", service)

    async def change(kingdom, locale="en-US"):
        form = (await press(view, view.kingdom_button)).modal
        form.kingdom._value = kingdom
        submitted = Press(fake_guild(), locale=locale)
        await form.on_submit(submitted)
        return submitted

    assert (await change("830")).kinds() == ["defer", "delete"] and service.now.alliance_notice_aid == 83900004
    submitted = await change("555", "uk")
    assert submitted.last("edit")["embed"].description.startswith("Оголошення альянсу вимкнено")
    assert service.now.alliance_notice_aid is None and service.now.kingdom_id == 555


@pytest.mark.asyncio
async def test_the_time_zone_menu_names_cities_with_the_time_there():
    view = await opened("general", FakeSettings())
    assert block(view, "Time zone") == ["Reminders use UTC. Pick your own time zone."]
    options = view.time_zone_select.options
    assert len(options) == len(MENU_ZONES) == 24
    now = datetime.now(UTC)
    assert any(option.label == f"Kyiv, Athens, Bucharest (now {clock_in('Europe/Kyiv', now)})" for option in options)

    service = FakeSettings(time_zone="Europe/Warsaw")
    view = await opened("general", service, locale=UKRAINIAN)
    assert block(view, "Часовий пояс") == ["Нагадування за часом Europe/Warsaw."]
    # A zone that is not in the menu is added, so that the menu shows what is set.
    options = view.time_zone_select.options
    assert len(options) == 25 and [option.value for option in options if option.default] == ["Europe/Warsaw"]
    assert any(option.label.startswith("Київ, Афіни, Бухарест (зараз ") for option in options)
    await pick(view, view.time_zone_select, "Europe/Kyiv")
    assert service.updates == [{"time_zone": "Europe/Kyiv"}]
    assert block(view, "Часовий пояс") == ["Нагадування за часом Europe/Kyiv.", "-# Збережено."]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("typed", "saved", "line"),
    [
        ("  europe/warsaw ", "Europe/Warsaw", "Reminders use Europe/Warsaw time."),
        ("Київ", "Europe/Kyiv", "Reminders use Europe/Kyiv time."),
        # Two hours ahead of UTC, whatever the tz database's own sign says.
        ("GMT+2", "Etc/GMT-2", "Reminders use UTC+2."),
        ("utc", "UTC", "Reminders use UTC."),
    ],
)
async def test_a_typed_time_zone_is_saved_as_whoever_typed_it_means(typed, saved, line):
    service = FakeSettings()
    view = await opened("general", service)
    form = (await press(view, view.time_zone_button)).modal
    form.time_zone._value = typed
    await form.on_submit(Press())
    assert service.updates == [{"time_zone": saved}] and block(view, "Time zone") == [line, "-# Saved."]


@pytest.mark.asyncio
async def test_a_form_opened_again_after_another_change_says_saved_once():
    view = await opened("general", FakeSettings(), guild=fake_guild())
    form = (await press(view, view.time_zone_button)).modal
    form.time_zone._value = "Mars"
    refused = Press(view._guild)
    await form.on_submit(refused)
    await pick(view, view.time_zone_select, "Europe/Kyiv")
    assert block(view, "Time zone") == ["Reminders use Europe/Kyiv time.", "-# Saved."]
    again = Press(view._guild)
    await refused.last("send")["view"].reopen_button.callback(again)
    again.modal.time_zone._value = "UTC+2"
    await again.modal.on_submit(Press(view._guild))
    assert block(view, "Time zone") == ["Reminders use UTC+2.", "-# Saved."]


@pytest.mark.asyncio
async def test_an_unknown_time_zone_keeps_what_was_typed_for_another_try():
    service = FakeSettings()
    view = await opened("general", service)
    form = (await press(view, view.time_zone_button)).modal
    form.time_zone._value = "Mars/*Olympus*"
    submitted = Press()
    await form.on_submit(submitted)
    answer = submitted.last("send")
    assert answer["ephemeral"] is True and answer["embed"].title == "There is no time zone “Mars/\\*Olympus\\*”"
    assert "`UTC+2`" in answer["embed"].description

    reopened = Press()
    await answer["view"].reopen_button.callback(reopened)
    assert reopened.modal.time_zone.default == "Mars/*Olympus*"
    reopened.modal.time_zone._value = "Mars"
    again = Press(locale="uk")
    await reopened.modal.on_submit(again)
    assert again.last("edit")["embed"].title == "Часового поясу «Mars» немає"
    # Right this time: the panel shows it and the message about the mistake goes away.
    reopened.modal.time_zone._value = "Tokyo"
    fixed = Press()
    await reopened.modal.on_submit(fixed)
    assert service.updates == [{"time_zone": "Asia/Tokyo"}]
    assert fixed.kinds() == ["defer", "delete"] and len(view.message.edits) == 1

    # The form belongs to the panel's owner.
    stranger = Press(user_id=MEMBER)
    await view.apply_time_zone(stranger, "Europe/Kyiv")
    assert len(service.updates) == 1 and stranger.kinds() == ["send"]


def role(role_id, *, default=False, managed=False):
    return SimpleNamespace(id=role_id, managed=managed, is_default=lambda: default)


@pytest.mark.asyncio
async def test_the_manager_role_needs_manage_server_and_says_what_its_members_can_do():
    command_mentions.remember([synced("settings", 5), synced("giftadmin", 6, "import", "roster")])
    service = FakeSettings()
    view = await opened("general", service, guild=fake_guild(), access_policy=AccessPolicy(guild_configuration_service=service))
    assert block(view, "Manager role") == ["Lets your R4s manage the bot."]

    view.manager_role_select._values = [role(5)]
    denied = await press(view, view.manager_role_select, manager=False)
    assert denied.last("send")["embed"].title == "Not allowed" and service.updates == []
    # The menu goes back to the role that is saved.
    assert len(view.message.edits) == 1 and picked(view.manager_role_select) == []

    await pick(view, view.manager_role_select, role(1, default=True))
    assert service.updates == [] and block(view, "Manager role")[-1].startswith("Pick a regular role")

    await pick(view, view.manager_role_select, role(5))
    assert service.updates == [{"manager_role_id": 5}] and picked(view.manager_role_select) == [5]
    lines = [
        "They can use the site now. For </settings:5> and `/giftadmin`, allow this role in Server Settings → Integrations."
    ]
    assert block(view, "Manager role") == [*lines, "-# Saved."]
    # Said for as long as the role is set, not only after the change.
    await press(view, view.general_button)
    assert block(view, "Manager role") == lines
    view.locale = UKRAINIAN
    await view.build()
    assert block(view, "Роль менеджера") == [
        "Сайт їм уже доступний. Щоб працювали </settings:5> і `/giftadmin`, дозвольте цю роль у Налаштуваннях "
        "сервера → Інтеграції."
    ]
    await pick(view, view.manager_role_select)
    assert service.updates[-1] == {"manager_role_id": None}


# ----------------------------------------------------------------- shared messages


def test_a_posted_calendar_is_said_in_ukrainian():
    message = f"Posted the calendar in <#{EVENTS}>."  # CalendarHandler.post_now
    assert service_message("uk", message) == f"Календар опубліковано в <#{EVENTS}>."


@pytest.mark.parametrize(
    ("reason", "ukrainian"),
    [
        ("kingdom 795 is not on the kingshot.net calendar.", "королівства 795 немає в календарі kingshot.net."),
        ("kingshot.net is not answering right now; I will retry shortly.", "kingshot.net зараз не відповідає. Спробую ще раз згодом."),
        ("the calendar channel no longer exists.", "каналу календаря вже немає."),
        (
            "I need View Channel, Send Messages and Embed Links in <#777>.",
            "у <#777> мені потрібні дозволи «Переглядати канал», «Надсилати повідомлення» й «Вбудовувати посилання».",
        ),
        ("Discord rejected the message (400).", "Discord відхилив повідомлення (400)."),
        ("something new", "something new"),
    ],
)
def test_a_failed_calendar_post_says_why_in_ukrainian(reason, ukrainian):
    message = f"Could not post the calendar: {reason}"
    assert service_message("uk", message) == f"Не вдалося опублікувати календар: {ukrainian}"
    assert service_message("en-US", message) == message
