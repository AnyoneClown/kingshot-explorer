from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from discord import app_commands
from discord.ext import commands

from handlers.help_handler import COMMANDS, MANAGER_COMMANDS, HelpHandler
from handlers.ui import OwnedView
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


@pytest.mark.asyncio
async def test_the_welcome_has_clickable_commands_and_a_link_to_the_servers_settings(monkeypatch):
    from config.bot_config import BotConfig
    from main import TranslatorBot

    monkeypatch.delenv("WEB_PUBLIC_URL", raising=False)
    config = BotConfig(
        discord_token="test-token",
        database_url="postgresql+asyncpg://user:pass@localhost/test",
        nvidia_api_key="test-key",
    )
    app = TranslatorBot(config, redis=fake_redis())
    try:
        app.help_handler.remember_commands(
            [SimpleNamespace(name=name, id=index) for index, name in enumerate(("settings", "gift", "help"), 1)]
        )
        allowed = SimpleNamespace(send_messages=True)
        channel = SimpleNamespace(send=AsyncMock(), permissions_for=lambda member: allowed)
        guild = SimpleNamespace(id=55, system_channel=channel, me=object(), text_channels=[channel])
        await app._send_welcome(guild)
        sent = channel.send.call_args.kwargs
        managers, everyone = sent["embed"].fields
        assert (managers.name, everyone.name) == ("For server managers", "For everyone")
        assert "</settings:1>" in managers.value and "</gift:2>" in everyone.value and "</help:3>" in everyone.value
        text = managers.value + everyone.value
        assert "`/settings`" not in text
        (button,) = sent["view"].children
        assert button.label == "Set up on the web"
        assert button.url == "https://kingshot.anyoneclown.com/s/55/settings"
    finally:
        await app.bot.close()
        await app.db_manager.close()
        if app.nvidia_client:
            await app.nvidia_client.close()
