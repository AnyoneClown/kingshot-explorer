import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest
import pytest_asyncio
from discord import app_commands
from discord.ext import commands

from handlers import kingdom_default
from handlers.calendar_handler import CalendarTabButton
from handlers.help_handler import COMMANDS, MANAGER_COMMANDS, HelpHandler
from handlers.ui import OwnedView
from services.guild_configuration_service import GuildSettings
from tests.redis_helpers import fake_redis


def interaction(user_id=1, *, guild=True):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        guild=SimpleNamespace(id=10) if guild else None,
        response=SimpleNamespace(
            send_message=AsyncMock(), send_modal=AsyncMock(), edit_message=AsyncMock(), defer=AsyncMock()
        ),
        followup=SimpleNamespace(send=AsyncMock()),
        original_response=AsyncMock(),
    )


def make_bot(*, local=False):
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())

    @bot.tree.command(name="player")
    async def player(ctx: discord.Interaction, player_id: str):
        pass

    @bot.tree.command(name="kvk")
    async def kvk(ctx: discord.Interaction, kingdom: int | None = None):
        pass

    @bot.tree.command(name="status")
    async def status(ctx: discord.Interaction):
        pass

    if local:
        admin = app_commands.Group(name="giftadmin", description="Gift code management")

        @bot.tree.command(name="gift")
        async def gift(ctx: discord.Interaction):
            pass

        @admin.command(name="redeem")
        async def redeem(ctx: discord.Interaction, gift_code: str):
            pass

        @admin.command(name="import")
        async def import_alliance(ctx: discord.Interaction, kid: int, alliance: str):
            pass

        bot.tree.add_command(admin)

        @bot.tree.command(name="settings")
        async def settings(ctx: discord.Interaction):
            pass

        @bot.command(name="t")
        async def translate(ctx):
            pass

    return bot


def fields(embed):
    return {field.name: field.value for field in embed.fields}


def test_help_lists_only_registered_commands_and_keeps_manager_commands_for_managers():
    bot = make_bot()
    bot.tree.remove_command("status")
    embed = HelpHandler(bot, {1}).build_embed(in_guild=True, is_manager=True)
    # Nothing of a feature that is not registered, and no empty section.
    assert embed.fields == []
    assert "`/player`" in embed.description and "`/kvk`" in embed.description and "scout" not in embed.description

    handler = HelpHandler(make_bot(local=True), {1})
    member = handler.build_embed(in_guild=True, is_manager=False)
    assert "`/gift`" in member.description and "settings" not in member.description
    # What a server switches on is not named without its settings.
    assert fields(member) == {
        "Chat": "To translate a message only for you, hold it → **Apps → Translate**. "
        "For everyone, reply to it with `!en` or `!t Polish`."
    }
    manager = fields(handler.build_embed(in_guild=True, is_manager=True))["For server managers"]
    assert "`/settings`" in manager and "`/giftadmin import`" in manager and "`/giftadmin redeem`" in manager
    assert "giftadmin roster" not in manager  # not registered on this bot


def test_help_hides_server_only_commands_in_direct_messages():
    embed = HelpHandler(make_bot(local=True), {1}).build_embed(in_guild=False, is_manager=True)
    assert "`/gift`" not in embed.description and "`/player`" in embed.description
    assert "settings" not in fields(embed)["For server managers"]


def test_help_fits_a_phone_screen_in_both_languages():
    """One line per command on a phone, where about 45 characters fit; a mention is a little narrower."""
    handler = HelpHandler(make_bot(local=True), {1})
    everything_on = SimpleNamespace(use_random_replies=True, translation_languages="en,uk,ko")
    for locale in (discord.Locale.american_english, discord.Locale.ukrainian):
        embed = handler.build_embed(in_guild=True, is_manager=True, locale=locale, settings=everything_on)
        assert len(embed) < 1200 and embed.footer.text is None
    for name, (english, ukrainian) in (*COMMANDS, *MANAGER_COMMANDS):
        assert english and ukrainian and english != ukrainian
        assert max(len(f"/{name} {text}") for text in (english, ukrainian)) <= 48, name


def test_the_chat_field_names_only_what_is_on_in_this_server():
    def chat(handler=HelpHandler(make_bot(), {1}), locale=None, **settings):
        embed = handler.build_embed(
            in_guild=True, is_manager=False, locale=locale, settings=SimpleNamespace(**settings)
        )
        return fields(embed).get("Чат" if locale == "uk" else "Chat")

    assert chat(use_random_replies=False, translation_languages=None) is None
    assert chat(use_random_replies=True) == "Mention the bot to ask about the game, a player or a screenshot."
    assert chat(HelpHandler(make_bot(), {1}, sees_pictures=False), use_random_replies=True) == (
        "Mention the bot to ask about the game or a player."
    )
    assert chat(translation_languages="en") == "Messages are translated into English."
    assert chat(translation_languages="en,uk,ko") == "Messages are translated between English, Ukrainian and Korean."
    assert chat(locale="uk", use_random_replies=True, translation_languages="en,uk") == (
        "Згадайте бота, щоб спитати про гру, гравця чи скриншот.\n"
        "Повідомлення перекладаються між англійською та українською."
    )
    assert chat(locale="uk", translation_languages="uk") == "Повідомлення перекладаються українською."


def test_commands_are_clickable_mentions_once_their_ids_are_known():
    handler = HelpHandler(make_bot(local=True), {1})
    assert handler.mention("gift") == "`/gift`"
    handler.remember_commands(
        [SimpleNamespace(name="gift", id=11), SimpleNamespace(name="giftadmin", id=22), SimpleNamespace(name="x", id=None)]
    )
    assert handler.mention("gift") == "</gift:11>"
    # A subcommand is mentioned with the ID of its group.
    assert handler.mention("giftadmin import") == "</giftadmin import:22>"
    assert handler.mention("player") == "`/player`"
    manager = fields(handler.build_embed(in_guild=True, is_manager=True))["For server managers"]
    assert "</giftadmin import:22>" in manager


@pytest.mark.asyncio
async def test_help_is_one_private_message_with_a_link_to_the_site(monkeypatch):
    monkeypatch.delenv("WEB_PUBLIC_URL", raising=False)
    bot = make_bot(local=True)
    settings = SimpleNamespace(get_settings=AsyncMock(return_value=SimpleNamespace(use_random_replies=True)))
    handler = HelpHandler(bot, {1}, guild_configuration_service=settings)
    handler.register_commands()
    ctx = interaction(2)
    await bot.tree.get_command("help").callback(ctx)
    ctx.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
    sent = ctx.followup.send.call_args.kwargs
    assert sent["ephemeral"] is True and "Mention the bot" in fields(sent["embed"])["Chat"]
    (link,) = sent["view"].children
    assert (link.label, link.url) == ("Open the site", "https://kingshot.anyoneclown.com")
    assert "For server managers" not in fields(sent["embed"])

    # Help is shown without the server's settings too.
    settings.get_settings.side_effect = RuntimeError("no database")
    ctx = interaction(1)
    await bot.tree.get_command("help").callback(ctx)
    shown = fields(ctx.followup.send.call_args.kwargs["embed"])
    assert "For server managers" in shown and "Mention the bot" not in shown["Chat"]


@pytest.mark.asyncio
async def test_help_loads_command_ids_itself_when_the_sync_did_not_and_survives_a_failure():
    listing = AsyncMock(side_effect=RuntimeError("discord is down"))
    bot = SimpleNamespace(application_id=1, http=SimpleNamespace(get_global_commands=listing), _connection=None)
    handler = HelpHandler(bot, {1})
    await handler.ensure_command_ids()
    assert handler.mention("player") == "`/player`"
    # A failed lookup is not repeated on every /help.
    await handler.ensure_command_ids()
    assert listing.await_count == 1

    listing.side_effect = None
    listing.return_value = [
        {"id": "5", "application_id": "1", "name": "player", "description": "x", "type": 1, "options": []}
    ]
    handler = HelpHandler(bot, {1})
    await handler.ensure_command_ids()
    assert handler.mention("player") == "</player:5>"


@pytest.mark.asyncio
async def test_shared_controls_reject_non_owner():
    view = OwnedView(1)
    assert await view.interaction_check(interaction()) is True
    assert await view.interaction_check(interaction(2)) is False


@pytest.mark.asyncio
async def test_commands_are_registered_and_help_names_only_real_ones(monkeypatch):
    from config.bot_config import BotConfig
    from main import TranslatorBot

    config = BotConfig(
        discord_token="test-token",
        database_url="postgresql+asyncpg://user:pass@localhost/test",
        nvidia_api_key="test-key",
    )
    app = TranslatorBot(config, redis=fake_redis())
    names = {command.name for command in app.bot.tree.get_commands()}
    assert names == {
        "help", "status", "player", "scout", "leaderboard", "kvk", "calendar", "gift", "giftadmin", "reminders",
        "settings", "Translate",
    }
    # Only the manager actions are a group; everything else is one command.
    groups = {
        command.name: sorted(sub.name for sub in command.commands)
        for command in app.bot.tree.get_commands()
        if isinstance(command, app_commands.Group)
    }
    # The gift-code panel is posted from /settings only, so the group has no "panel".
    assert groups == {"giftadmin": ["import", "redeem", "roster"]}
    # discord.py's default !help is gone: the prefix "help" points to /help.
    assert app.bot.help_command is None and app.bot.get_command("help") is not None
    # Every command named in /help resolves to a registered command.
    help_handler = HelpHandler(app.bot, {1})
    listed = [name for name, _ in (*COMMANDS, *MANAGER_COMMANDS)]
    assert all(help_handler.find_command(name) is not None for name in listed)
    # And every command is in it, but /help itself.
    assert {name.split()[0] for name in listed} == names - {"help", "Translate"}
    assert help_handler.find_command("giftadmin") is None and help_handler.find_command("giftadmin nope") is None
    alliance_parameters = app.bot.tree.get_command("giftadmin").get_command("import").parameters
    assert [parameter.name for parameter in alliance_parameters] == ["alliance", "kingdom"]
    assert all(parameter.autocomplete for parameter in alliance_parameters)
    await app.bot.close()
    await app.db_manager.close()
    if app.nvidia_client:
        await app.nvidia_client.close()


@pytest.mark.asyncio
async def test_panel_edit_falls_back_to_bot_token_after_interaction_token_expires():
    from unittest.mock import Mock

    from handlers.ui import edit_panel_message

    expired = discord.HTTPException(Mock(status=401, reason="Unauthorized"), "Invalid Webhook Token")
    partial = SimpleNamespace(edit=AsyncMock(return_value="edited"))
    channel = SimpleNamespace(get_partial_message=Mock(return_value=partial))
    message = SimpleNamespace(
        id=42, channel=channel, flags=SimpleNamespace(ephemeral=False), edit=AsyncMock(side_effect=expired)
    )

    assert await edit_panel_message(message, view=None) == "edited"
    channel.get_partial_message.assert_called_once_with(42)

    message.flags.ephemeral = True
    with pytest.raises(discord.HTTPException):
        await edit_panel_message(message, view=None)


@pytest.mark.asyncio  # a discord View needs a running loop
async def test_the_site_address_comes_from_the_sites_setting_or_defaults_to_the_live_site(monkeypatch):
    from handlers.ui import site_url, site_view

    monkeypatch.delenv("WEB_PUBLIC_URL", raising=False)
    assert site_url("/me/players") == "https://kingshot.anyoneclown.com/me/players"
    monkeypatch.setenv("WEB_PUBLIC_URL", "http://localhost:8100/")
    assert site_url() == "http://localhost:8100"
    (button,) = site_view("Get codes", "/me/players").children
    assert (button.label, button.url) == ("Get codes", "http://localhost:8100/me/players")


def test_help_answers_in_ukrainian_for_a_ukrainian_discord_client():
    handler = HelpHandler(make_bot(local=True), {1})
    embed = handler.build_embed(in_guild=True, is_manager=True, locale=discord.Locale.ukrainian)
    assert embed.title == "Що вміє цей бот"
    assert "`/gift` бот активує коди за вас" in embed.description
    shown = fields(embed)
    assert list(shown) == ["Чат", "Менеджерам сервера"]
    assert "Застосунки → Перекласти" in shown["Чат"]
    # Every other language reads English.
    assert handler.build_embed(in_guild=True, is_manager=True, locale="de").title == "What this bot does"


@pytest.mark.asyncio
async def test_prefix_help_points_to_the_slash_command():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none(), help_command=None)
    handler = HelpHandler(bot, {1})
    handler.register_commands()
    handler.remember_commands([SimpleNamespace(name="help", id=9)])
    command = bot.get_command("help")
    ctx = SimpleNamespace(reply=AsyncMock())
    await command.callback(ctx, _rest="t")
    text = ctx.reply.call_args.args[0]
    assert "</help:9>" in text and ctx.reply.call_args.kwargs["mention_author"] is False

    # A bot that keeps a help command of its own is left alone.
    default = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    HelpHandler(default, {1}).register_commands()
    assert isinstance(default.help_command, commands.DefaultHelpCommand)


@pytest_asyncio.fixture
async def app():
    from config.bot_config import BotConfig
    from main import TranslatorBot

    app = TranslatorBot(
        BotConfig(
            discord_token="test-token",
            database_url="postgresql+asyncpg://user:pass@localhost/test",
            nvidia_api_key="test-key",
        ),
        redis=fake_redis(),
    )
    yield app
    await app.bot.close()
    await app.db_manager.close()
    if app.nvidia_client:
        await app.nvidia_client.close()


@pytest.mark.asyncio
async def test_a_server_that_adds_the_bot_is_welcomed_with_the_setup(app, monkeypatch):
    service = app.guild_configuration_service
    monkeypatch.setattr(service, "get_or_create_for_guild", AsyncMock(return_value=GuildSettings(55)))
    monkeypatch.setattr(service, "update_for_guild", AsyncMock())
    monkeypatch.setattr(app.translation_handler, "adopt_translator_role", AsyncMock())
    monkeypatch.setattr(app.discord_directory_service, "sync_guild", AsyncMock())
    channel = SimpleNamespace(send=AsyncMock(), permissions_for=lambda member: discord.Permissions.all())
    guild = SimpleNamespace(
        id=55, name="Kings", member_count=3, system_channel=channel, me=object(), text_channels=[channel],
        get_channel=lambda channel_id: None,
    )
    await app.bot.on_guild_join(guild)
    assert channel.send.await_args.args[0].startswith("The bot redeems gift codes for you")
    assert [item.label for item in channel.send.await_args.kwargs["view"].children] == ["Set up", "Add my ID"]
    # A command that finds no kingdom offers a manager the same form.
    assert kingdom_default._setup is app.server_setup


@pytest.mark.asyncio
async def test_every_button_that_outlives_a_restart_refuses_a_banned_person(app, monkeypatch):
    monkeypatch.setattr(CalendarTabButton, "handler", None)  # Put back afterwards.
    app.gift_code_handler.register_persistent_views()
    app.calendar_handler.register_persistent_views()
    app.server_setup.register_persistent_views(app.bot)
    app.access_policy._banned_user_ids = {66}
    store, button = app.bot._connection._view_store, discord.ComponentType.button.value
    pressed = [
        "translation:read:uk:1500000000000000001", "notice:original:830:7:0123456789abcdef", "kvk:tops:830:914:66",
        "calendar:week:830", "giftpanel:add", "giftpanel:mine", "giftpanel:codes", "giftpanel:submit", "setup:open",
    ]
    # A new button of that kind belongs in the list above.
    fixed = {custom_id for _, custom_id in store._views[None]}
    assert fixed <= set(pressed) and len(store._dynamic_items) == len(set(pressed) - fixed)
    callbacks = []
    for item in store._dynamic_items.values():
        monkeypatch.setattr(item, "callback", AsyncMock(side_effect=lambda _press, item=item: callbacks.append(item)))

    async def press(custom_id, user_id):
        row = discord.components.ActionRow(
            {"type": 1, "components": [{"type": button, "style": 2, "label": "x", "custom_id": custom_id}]}
        )
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=user_id), client=app.bot, locale=discord.Locale.ukrainian, guild_id=55,
            guild=SimpleNamespace(id=55), data={"custom_id": custom_id, "component_type": button}, extras={},
            message=SimpleNamespace(id=5, flags=discord.MessageFlags(), components=[row]),
            response=SimpleNamespace(
                is_done=Mock(return_value=False), send_message=AsyncMock(), send_modal=AsyncMock(), defer=AsyncMock()
            ),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        store.dispatch_view(button, custom_id, interaction)
        for _ in range(5):
            await asyncio.sleep(0)
        return interaction.response

    for custom_id in pressed:
        response = await press(custom_id, 66)
        said = response.send_message.await_args.kwargs
        assert said["embed"].description == "Ви не можете користуватися цим ботом." and said["ephemeral"] is True
        response.defer.assert_not_awaited()
        response.send_modal.assert_not_awaited()
    assert callbacks == []
    # Anybody else gets through.
    for custom_id in pressed[:4]:
        assert not (await press(custom_id, 67)).send_message.await_count
    assert len(callbacks) == 4


@pytest.mark.asyncio
async def test_a_banned_person_is_told_so_by_a_command_and_gets_no_suggestions(app):
    app.access_policy._banned_user_ids = {66}
    kinds = discord.InteractionType
    for kind, user_id, may in (
        (kinds.application_command, 66, False), (kinds.application_command, 67, True),
        (kinds.autocomplete, 66, False), (kinds.autocomplete, 67, True),
    ):
        interaction = SimpleNamespace(
            type=kind, user=SimpleNamespace(id=user_id), locale="en-US", guild_id=55, command=None,
            response=SimpleNamespace(is_done=Mock(return_value=False), send_message=AsyncMock()),
        )
        assert await app.bot.tree.interaction_check(interaction) is may
        # Discord takes no message as the answer to a request for suggestions.
        told = not may and kind is kinds.application_command
        assert interaction.response.send_message.await_count == told


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "locale", "title", "text"),
    [
        (app_commands.CommandOnCooldown(app_commands.Cooldown(1, 30), 12.4), "en-US", "Slow down", "Try again in 12 s."),
        (app_commands.CommandOnCooldown(app_commands.Cooldown(1, 30), 0.2), "uk", "Не так швидко", "Спробуйте ще раз за 1 с."),
        (app_commands.CheckFailure("no"), "en-US", "Not allowed", "You can't use this command here."),
        (RuntimeError("down"), "en-US", "The command did not work", "Try again in a minute."),
        (RuntimeError("down"), "uk", "Команда не спрацювала", "Спробуйте ще раз за хвилину."),
    ],
)
async def test_a_command_that_fails_says_what_happened_and_what_to_do(app, error, locale, title, text):
    for answered in (False, True):
        interaction = SimpleNamespace(
            command=SimpleNamespace(qualified_name="kvk"), user=SimpleNamespace(id=7), guild_id=55, locale=locale,
            response=SimpleNamespace(is_done=Mock(return_value=answered), send_message=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        await app.bot.tree.on_error(interaction, error)
        sent = (interaction.followup.send if answered else interaction.response.send_message).await_args
        assert sent.kwargs["ephemeral"] is True and sent.args == ()
        assert (sent.kwargs["embed"].title, sent.kwargs["embed"].description) == (title, text)


@pytest.mark.asyncio
async def test_a_text_command_that_fails_points_at_the_help(app):
    parameter = commands.Parameter("code", commands.Parameter.POSITIONAL_ONLY)
    for error, title in (
        (commands.MissingRequiredArgument(parameter), "Something is missing"),
        (commands.BadArgument("no"), "The command was not understood"),
        (commands.CommandError("down"), "The command did not work"),
    ):
        ctx = SimpleNamespace(command=None, author="user", send=AsyncMock())
        await app.bot.on_command_error(ctx, error)
        embed = ctx.send.await_args.kwargs["embed"]
        assert embed.title == title and "❌" not in embed.description
        assert ("`/help`" in embed.description) is (title != "The command did not work")
