"""The welcome of a new server, its setup form, and the kingdom a command asks a manager for."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from discord.app_commands.namespace import Namespace
from discord.ext import commands

from handlers.gift_panel import PANEL_ADD_ID
from handlers.kingdom_default import answer_no_kingdom, defer_for_kingdom, use_setup
from handlers.permissions import AccessPolicy
from handlers.server_setup import SETUP_ID, Draft, ServerSetup, SetupForm, WelcomeView
from handlers.ui import EmbedColors
from services.kingshot_calendar_service import CalendarUnavailableError, KingdomNotTrackedError
from tests.settings_fakes import (
    EVENTS,
    GAME_CODES,
    GUILD,
    MEMBER,
    READ_ONLY,
    FakeCalendar,
    FakeGift,
    FakeSettings,
    Press,
    fake_guild,
    http_error,
)

GREETING = (
    "The bot redeems gift codes for you, posts the kingdom's events and translates the chat. "
    "It needs your kingdom and a channel to start."
)


def make_setup(service=None, *, calendar=None, gift=None, banned=()):
    service = service or FakeSettings()
    setup = ServerSetup(
        access_policy=AccessPolicy(guild_configuration_service=service, banned_user_ids=banned),
        guild_configuration_service=service,
        calendar_handler=calendar or FakeCalendar(),
        gift_handler=gift or FakeGift(service),
    )
    return setup, service


def labels(view):
    return [(item.label, item.style) for item in view.children]


async def open_form(setup, guild, **options) -> tuple[Press, SetupForm]:
    pressed = Press(guild, **options)
    await setup.press_welcome(pressed)
    return pressed, pressed.modal


async def send(form, guild, *, kingdom="777", channel=GAME_CODES, languages=(), **options) -> Press:
    """Fill the form in and submit it."""
    form.kingdom._value = kingdom
    if form.channel is not None:
        form.channel._values = [guild.get_channel(channel) or SimpleNamespace(id=channel)]
        form.languages._values = list(languages)
    submitted = Press(guild, **options)
    await form.on_submit(submitted)
    return submitted


# ------------------------------------------------------------------------- the welcome


@pytest.mark.asyncio
async def test_a_new_server_reads_two_sentences_and_two_buttons():
    guild = fake_guild(GAME_CODES, EVENTS)
    guild.system_channel = guild.get_channel(EVENTS)
    setup, _ = make_setup()
    await setup.send_welcome(guild)
    guild.get_channel(GAME_CODES).send.assert_not_awaited()
    (text,), sent = guild.system_channel.send.call_args
    assert text == GREETING and "embed" not in sent
    assert labels(sent["view"]) == [
        ("Set up", discord.ButtonStyle.primary), ("Add my ID", discord.ButtonStyle.secondary),
    ]


@pytest.mark.asyncio
async def test_the_welcome_goes_only_where_the_bot_may_write():
    guild = fake_guild(GAME_CODES, EVENTS, closed=(GAME_CODES,))
    guild.system_channel = guild.get_channel(GAME_CODES)
    setup, _ = make_setup()
    await setup.send_welcome(guild)
    guild.get_channel(GAME_CODES).send.assert_not_awaited()
    guild.get_channel(EVENTS).send.assert_awaited_once()

    # Nowhere to write, or Discord refuses: the bot joins all the same.
    await setup.send_welcome(fake_guild(GAME_CODES, permissions={GAME_CODES: READ_ONLY}))
    guild.get_channel(EVENTS).send = AsyncMock(side_effect=http_error())
    await setup.send_welcome(guild)


@pytest.mark.asyncio
async def test_a_server_that_had_the_bot_before_is_told_what_is_on():
    values = {"kingdom_id": 795, "gift_code_channel_id": GAME_CODES, "calendar_channel_id": EVENTS}
    guild = fake_guild(GAME_CODES, EVENTS)
    setup, _ = make_setup(FakeSettings(**values))
    await setup.send_welcome(guild)
    (text,), sent = guild.get_channel(GAME_CODES).send.call_args
    assert text == f"Kingdom 795. New codes come to <#{GAME_CODES}>, the event calendar to <#{EVENTS}>."
    assert labels(sent["view"]) == [("Add my ID", discord.ButtonStyle.primary)]

    guild = fake_guild(GAME_CODES, EVENTS)
    setup, _ = make_setup(FakeSettings(**values, translation_languages="uk"))
    await setup.send_welcome(guild)
    (text,), sent = guild.get_channel(GAME_CODES).send.call_args
    assert text == f"Королівство 795. Нові коди приходять у <#{GAME_CODES}>, календар подій у <#{EVENTS}>."
    assert labels(sent["view"]) == [("Додати свій ID", discord.ButtonStyle.primary)]

    # Its channels are gone: nothing works any more, so it is asked to set up again.
    guild = fake_guild(1)
    setup, _ = make_setup(FakeSettings(**values))
    await setup.send_welcome(guild)
    assert guild.get_channel(1).send.call_args.args == (GREETING,)


@pytest.mark.asyncio
async def test_the_buttons_of_a_welcome_answer_after_a_restart_and_before_it():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    setup, _ = make_setup()
    setup.press_welcome = AsyncMock()
    setup.register_persistent_views(bot)
    setup.register_persistent_views(bot)
    store = bot._connection._view_store
    button = discord.ComponentType.button.value
    assert list(store._views[None]) == [(button, SETUP_ID)]

    # A welcome this process posted: discord.py keeps its view by the message's id. The
    # panel's button must not be among it, or the press would end in that empty copy.
    store.add_view(WelcomeView(setup), 42)
    assert list(store._views[42]) == [(button, SETUP_ID)] and PANEL_ADD_ID in {
        item.custom_id for item in WelcomeView(setup).children
    }
    for message_id in (41, 42):  # from before the restart, and from after it
        interaction = SimpleNamespace(message=SimpleNamespace(id=message_id), data={}, client=bot)
        store.dispatch_view(button, SETUP_ID, interaction)
    await asyncio.sleep(0)
    assert setup.press_welcome.await_count == 2


# ------------------------------------------------------------------- opening the form


@pytest.mark.asyncio
async def test_only_managers_open_the_form():
    guild = fake_guild(GAME_CODES)
    setup, _ = make_setup(banned={5})
    pressed, form = await open_form(setup, guild, user_id=MEMBER, manager=False)
    assert form is None and pressed.last("send")["embed"].title == "Not allowed" and pressed.last("send")["ephemeral"]
    pressed, form = await open_form(setup, guild, user_id=5, locale="uk")
    assert form is None and pressed.last("send")["embed"].description == "Ви не можете користуватися цим ботом."
    pressed, form = await open_form(setup, guild)
    assert form is not None and pressed.answers == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("locale", "title", "expected"),
    [
        ("en-US", "Set up", ["Kingdom number", "Channel for codes and events", "Chat languages (optional)"]),
        ("uk", "Налаштувати бота", ["Номер королівства", "Канал для кодів і подій", "Мови чату (необов'язково)"]),
    ],
)
async def test_the_form_has_three_fields_and_keeps_within_discords_limits(locale, title, expected):
    guild = fake_guild(GAME_CODES)
    setup, _ = make_setup(FakeSettings(gift_code_channel_id=GAME_CODES, translation_languages="en,uk"))
    _, form = await open_form(setup, guild, locale=locale)
    sent = form.to_dict()
    assert sent["title"] == title and len(title) <= 45
    parts = sent["components"]
    assert [part["label"] for part in parts] == expected and all(len(label) <= 45 for label in expected)
    assert all(len(part.get("description") or "") <= 100 for part in parts)
    kingdom, channel, languages = (part["component"] for part in parts)
    assert kingdom["type"] == discord.ComponentType.text_input.value
    # What is set already is filled in.
    assert channel["default_values"] == [{"id": GAME_CODES, "type": "channel"}] and channel["required"] is True
    assert languages["required"] is False and languages["max_values"] == 3 and len(languages["options"]) <= 25
    assert [option["value"] for option in languages["options"] if option["default"]] == ["en", "uk"]


@pytest.mark.asyncio
async def test_a_deleted_channel_is_not_filled_in():
    form = SetupForm(None, Draft(channel_id=GAME_CODES), None, guild=fake_guild(EVENTS))
    assert form.channel.default_values == []


@pytest.mark.asyncio
async def test_a_sent_form_is_read_back_through_discord_py():
    guild = fake_guild(GAME_CODES)
    _, form = await open_form(make_setup()[0], guild)
    picked = {"id": str(GAME_CODES), "name": "kingshot", "type": 0, "permissions": "0"}
    fields = [
        {"type": 4, "custom_id": form.kingdom.custom_id, "value": " 777 "},
        {"type": 8, "custom_id": form.channel.custom_id, "values": [str(GAME_CODES)]},
        {"type": 3, "custom_id": form.languages.custom_id, "values": ["en", "uk"]},
    ]
    interaction = SimpleNamespace(guild_id=GUILD, guild=guild, _state=SimpleNamespace(_get_guild=lambda guild_id: guild))
    form._refresh(
        interaction,
        [{"type": 18, "id": number, "component": field} for number, field in enumerate(fields)],
        Namespace._get_resolved_items(interaction, {"channels": {str(GAME_CODES): picked}}),
    )
    assert form.draft() == Draft(kingdom="777", channel_id=GAME_CODES, languages=("en", "uk"))


@pytest.mark.asyncio
async def test_settings_that_cannot_be_read_are_said_and_open_no_form(monkeypatch):
    setup, service = make_setup()
    monkeypatch.setattr("handlers.server_setup.SETTINGS_SECONDS", 0.01)

    async def never(guild_id):
        await asyncio.sleep(60)

    service.get_or_create_for_guild = never
    pressed, form = await open_form(setup, fake_guild(GAME_CODES))
    assert form is None and pressed.last("send")["embed"].title == "The settings could not be loaded"
    assert pressed.last("send")["embed"].description == "Try again in a minute."


# ---------------------------------------------------------------------- sending the form


@pytest.mark.asyncio
async def test_one_form_sets_the_server_up_and_the_welcome_becomes_one_line():
    guild, calendar = fake_guild(GAME_CODES), FakeCalendar()
    setup, service = make_setup(calendar=calendar)
    pressed, form = await open_form(setup, guild)
    submitted = await send(form, guild, languages=("en", "uk"))

    now = service.now
    assert (now.kingdom_id, now.gift_code_channel_id, now.calendar_channel_id) == (777, GAME_CODES, GAME_CODES)
    assert now.translation_languages == "en,uk" and calendar.verified == [777]
    # The panel and the calendar are there at once, as a visible check.
    assert setup._gift.posted == [GAME_CODES] and calendar.posted == [GUILD]
    changed = pressed.message.edit.call_args.kwargs
    assert changed["content"] == f"Kingdom 777. New codes and the event calendar come to <#{GAME_CODES}>."
    assert labels(changed["view"]) == [("Add my ID", discord.ButtonStyle.primary)]
    # Answered within Discord's 3 seconds, and the private receipt is gone again.
    assert submitted.answers == [("defer", {"thinking": True, "ephemeral": True}), ("delete", {})]


@pytest.mark.asyncio
async def test_a_server_that_chats_in_ukrainian_reads_the_result_in_ukrainian():
    guild = fake_guild(GAME_CODES)
    pressed, form = await open_form(make_setup()[0], guild)
    await send(form, guild, languages=("uk",))
    changed = pressed.message.edit.call_args.kwargs
    assert changed["content"] == f"Королівство 777. Нові коди й календар подій приходять у <#{GAME_CODES}>."
    assert labels(changed["view"])[0][0] == "Додати свій ID"


@pytest.mark.asyncio
async def test_a_wrong_kingdom_keeps_the_form_as_it_was_filled_in():
    guild, calendar = fake_guild(GAME_CODES), FakeCalendar(KingdomNotTrackedError(4242))
    setup, service = make_setup(calendar=calendar)
    pressed, form = await open_form(setup, guild)
    submitted = await send(form, guild, kingdom="4242", languages=("en", "uk"))
    refusal = submitted.last("edit")
    assert refusal["embed"].title == "There is no kingdom 4242 on kingshot.net"
    assert service.updates == [] and pressed.message.edit.await_count == 0

    again = Press(guild)
    await refusal["view"].reopen_button.callback(again)
    form = again.modal
    assert form.kingdom.default == "4242" and [value.id for value in form.channel.default_values] == [GAME_CODES]
    assert [option.value for option in form.languages.options if option.default] == ["en", "uk"]

    calendar.verify_error = None
    fixed = await send(form, guild, kingdom="777", languages=("en", "uk"))
    assert service.now.kingdom_id == 777 and pressed.message.edit.await_count == 1
    # Both private messages are gone: the one about the mistake and the new receipt.
    assert submitted.kinds()[-1] == "delete" and fixed.kinds() == ["defer", "delete"]


@pytest.mark.asyncio
@pytest.mark.parametrize("typed", ["", "abc", "0", "100000"])
async def test_what_is_not_a_number_is_said_in_the_readers_language(typed):
    guild = fake_guild(GAME_CODES)
    setup, service = make_setup()
    _, form = await open_form(setup, guild)
    embed = (await send(form, guild, kingdom=typed, locale="uk")).last("edit")["embed"]
    assert (embed.title, embed.description) == ("Це не номер королівства", "Введіть лише номер, наприклад `795`.")
    assert service.updates == []


@pytest.mark.asyncio
async def test_a_channel_closed_to_the_bot_is_refused_before_anything_is_saved():
    permissions = discord.Permissions(view_channel=True, embed_links=True)
    guild = fake_guild(GAME_CODES, permissions={GAME_CODES: permissions})
    setup, service = make_setup()
    _, form = await open_form(setup, guild)
    refusal = (await send(form, guild)).last("edit")
    assert refusal["embed"].title == "I can't post in that channel"
    assert refusal["embed"].description == f"Allow me Send Messages in <#{GAME_CODES}>, or pick another channel."
    assert "reopen_button" in vars(refusal["view"]) and service.updates == []
    embed = (await send(form, guild, locale="uk")).last("edit")["embed"]
    assert embed.description == f"Дозвольте мені «Надсилати повідомлення» у <#{GAME_CODES}> або оберіть інший канал."

    # Deleted while the form was open.
    embed = (await send(form, guild, channel=1)).last("edit")["embed"]
    assert embed.title == "The bot can't use this channel" and service.updates == []


@pytest.mark.asyncio
@pytest.mark.parametrize("broken", ["get_or_create_for_guild", "update_for_guild"])
async def test_a_failure_while_saving_keeps_the_form_as_it_was_filled_in(broken):
    guild = fake_guild(GAME_CODES)
    setup, service = make_setup()
    pressed, form = await open_form(setup, guild)
    working = getattr(service, broken)
    setattr(service, broken, AsyncMock(side_effect=RuntimeError("db")))
    submitted = await send(form, guild, languages=("en", "uk"))
    answer = submitted.last("edit")
    assert (answer["embed"].title, answer["embed"].description) == (
        "The settings could not be saved", "Try again in a minute."
    )
    assert answer["embed"].color == EmbedColors.ERROR
    assert service.now.kingdom_id is None and pressed.message.edit.await_count == 0
    embed = (await send(form, guild, locale="uk")).last("edit")["embed"]
    assert (embed.title, embed.description) == ("Не вдалося зберегти налаштування", "Спробуйте ще раз за хвилину.")

    again = Press(guild)
    await answer["view"].reopen_button.callback(again)
    form = again.modal
    assert form.kingdom.default == "777" and [value.id for value in form.channel.default_values] == [GAME_CODES]
    assert [option.value for option in form.languages.options if option.default] == ["en", "uk"]
    setattr(service, broken, working)
    await send(form, guild, languages=("en", "uk"))
    assert service.now.kingdom_id == 777 and submitted.kinds()[-1] == "delete"


@pytest.mark.asyncio
async def test_a_panel_the_bot_may_not_pin_is_left_to_the_manager():
    guild = fake_guild(GAME_CODES)
    for locale, title, text in (
        ("en-US", "Saved, but take a look", f"Pin the gift-code panel in <#{GAME_CODES}> so members can always find it."),
        (
            "uk", "Збережено, але зверніть увагу",
            f"Закріпіть панель подарункових кодів у <#{GAME_CODES}>, щоб її завжди було легко знайти.",
        ),
    ):
        service = FakeSettings()
        setup, _ = make_setup(service, gift=FakeGift(service, pinned=False))
        pressed, form = await open_form(setup, guild, locale=locale)
        embed = (await send(form, guild, locale=locale)).last("edit")["embed"]
        assert (embed.title, embed.description) == (title, text)
        assert setup._gift.posted == [GAME_CODES] and pressed.message.edit.await_count == 1


@pytest.mark.asyncio
async def test_what_did_not_work_after_saving_is_said_privately():
    guild = fake_guild(GAME_CODES)
    service = FakeSettings()
    calendar = FakeCalendar(CalendarUnavailableError("down"), post_result=(False, "Could not post the calendar: later."))
    setup, _ = make_setup(service, calendar=calendar, gift=FakeGift(service, error=http_error()))
    pressed, form = await open_form(setup, guild)
    submitted = await send(form, guild)
    embed = submitted.last("edit")["embed"]
    assert embed.title == "Saved, but take a look"
    assert embed.description.splitlines() == [
        "kingshot.net is not answering, so kingdom 777 could not be checked. It is saved anyway.",
        "The gift-code panel could not be posted. Open `/settings`, Channels, and post it there.",
        "Could not post the calendar: later.",
    ]
    assert service.now.kingdom_id == 777 and pressed.message.edit.await_count == 1

    # The welcome was deleted meanwhile: the receipt says what is on.
    setup, _ = make_setup()
    pressed, form = await open_form(setup, guild)
    pressed.message.edit = AsyncMock(side_effect=http_error(discord.NotFound, 404))
    submitted = await send(form, guild)
    assert submitted.last("edit")["content"].startswith("Saved. Kingdom 777. New codes and the event calendar come to")


@pytest.mark.asyncio
async def test_a_channel_that_was_set_already_only_fills_in_the_other_one():
    guild = fake_guild(GAME_CODES, EVENTS)
    setup, service = make_setup(FakeSettings(gift_code_channel_id=GAME_CODES))
    _, form = await open_form(setup, guild)
    await send(form, guild)
    assert (service.now.gift_code_channel_id, service.now.calendar_channel_id) == (GAME_CODES, GAME_CODES)
    assert setup._gift.posted == []  # its panel is not touched

    setup, service = make_setup(FakeSettings(gift_code_channel_id=GAME_CODES))
    _, form = await open_form(setup, guild)
    await send(form, guild, channel=EVENTS)
    assert (service.now.gift_code_channel_id, service.now.calendar_channel_id) == (EVENTS, EVENTS)


@pytest.mark.asyncio
async def test_set_up_in_a_server_that_is_set_up_only_updates_the_welcome():
    guild = fake_guild(GAME_CODES)
    setup, _ = make_setup(FakeSettings(kingdom_id=795, gift_code_channel_id=GAME_CODES))
    pressed, form = await open_form(setup, guild)
    assert form is None and pressed.kinds() == ["edit"]
    assert pressed.last("edit")["content"] == f"Kingdom 795. New codes come to <#{GAME_CODES}>."
    assert labels(pressed.last("edit")["view"]) == [("Add my ID", discord.ButtonStyle.primary)]


@pytest.mark.asyncio
async def test_a_manager_who_stopped_being_one_cannot_send_the_form():
    guild = fake_guild(GAME_CODES)
    setup, service = make_setup()
    _, form = await open_form(setup, guild)
    submitted = await send(form, guild, manager=False)
    assert submitted.kinds() == ["send"] and submitted.last("send")["embed"].title == "Not allowed"
    assert service.updates == []


# --------------------------------------------------------- a command without a kingdom


async def no_kingdom(rerun=None, *, command="kvk", setup=None, **options):
    """What ``/kvk`` in a server without a kingdom answers."""
    use_setup(setup)
    asked = Press(fake_guild(), **options)
    result = await defer_for_kingdom(asked, None, FakeSettings(), command=command, receipt="Ready.", rerun=rerun)
    assert result == (None, None) and asked.answers[0] == ("defer", {"thinking": True, "ephemeral": True})
    return asked


@pytest.mark.asyncio
async def test_a_member_is_told_how_to_name_a_kingdom():
    setup, _ = make_setup()
    embed = (await no_kingdom(setup=setup, user_id=MEMBER, manager=False)).last("edit")["embed"]
    assert (embed.title, embed.description) == (
        "Which kingdom?", "Add the kingdom number, for example `/kvk kingdom:830`."
    )
    embed = (await no_kingdom(setup=setup, user_id=MEMBER, manager=False, locale="uk")).last("edit")["embed"]
    assert embed.description == "Додайте номер королівства, наприклад `/kvk kingdom:830`."
    # Without the setup (the bot is still starting) a manager reads the same.
    assert (await no_kingdom()).last("edit")["embed"].title == "Which kingdom?"


@pytest.mark.asyncio
async def test_a_manager_sets_the_kingdom_and_the_command_goes_on():
    setup, service = make_setup()
    ran = []

    async def rerun(interaction, kingdom):
        # As a command starts, and as it answers in the channel.
        await interaction.response.defer(thinking=True, ephemeral=True)
        await interaction.edit_original_response(content="Ready.")
        await interaction.followup.send(embed="answer")
        ran.append((interaction.user.id, kingdom))

    asked = await no_kingdom(rerun, setup=setup)
    answer = asked.last("edit")
    assert answer["embed"].description == "This server has no kingdom yet."
    assert labels(answer["view"]) == [("Set the kingdom", discord.ButtonStyle.primary)]

    pressed = Press(fake_guild())
    await answer["view"].set_button.callback(pressed)
    assert pressed.modal.channel is None and pressed.modal.languages is None
    submitted = await send(pressed.modal, fake_guild(), kingdom="830")
    assert service.now.kingdom_id == 830 and ran == [(submitted.user.id, 830)]
    # One acknowledgement for Discord, the command's own answer, and nothing over it.
    assert submitted.kinds() == ["defer", "edit", "followup"]
    assert asked.kinds()[-1] == "delete"


@pytest.mark.asyncio
async def test_a_kingdom_that_could_not_be_checked_is_said_after_the_commands_answer():
    setup, _ = make_setup(calendar=FakeCalendar(CalendarUnavailableError("down")))
    asked = await no_kingdom(AsyncMock(), setup=setup, locale="uk")
    answer = asked.last("edit")
    assert answer["embed"].description == "Королівство сервера ще не вказано."
    assert answer["view"].set_button.label == "Вказати королівство"
    pressed = Press(fake_guild(), locale="uk")
    await answer["view"].set_button.callback(pressed)
    submitted = await send(pressed.modal, fake_guild(), kingdom="830", locale="uk")
    note = submitted.last("followup")
    assert note["ephemeral"] is True and "не вдалося перевірити" in note["embed"].description


@pytest.mark.asyncio
async def test_a_command_that_cannot_run_again_still_gets_its_kingdom():
    setup, service = make_setup()
    use_setup(setup)
    asked = Press(fake_guild())
    await answer_no_kingdom(asked, command="kvk")
    pressed = Press(fake_guild())
    await asked.last("edit")["view"].set_button.callback(pressed)
    submitted = await send(pressed.modal, fake_guild(), kingdom="830")
    assert service.now.kingdom_id == 830 and submitted.last("edit") == {"content": "Saved. Kingdom 830."}


@pytest.mark.asyncio
async def test_a_refusal_of_the_command_that_ran_again_replaces_the_receipt():
    setup, _ = make_setup()

    async def rerun(interaction, kingdom):
        assert interaction.response.is_done() is False
        await interaction.response.send_message("Not now.", ephemeral=True)
        assert interaction.response.is_done() is True

    asked = await no_kingdom(rerun, setup=setup)
    pressed = Press(fake_guild())
    await asked.last("edit")["view"].set_button.callback(pressed)
    submitted = await send(pressed.modal, fake_guild(), kingdom="830")
    assert submitted.answers == [
        ("defer", {"thinking": True, "ephemeral": True}), ("edit", {"content": "Not now."}),
    ]
