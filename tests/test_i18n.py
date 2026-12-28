"""The bot answers one person in their Discord language; commands are described in Ukrainian too."""

import ast
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest
from discord import app_commands

from handlers.gift_panel import AddPlayerModal, GiftPanelView, build_panel_embed
from handlers.help_handler import HelpHandler
from handlers.i18n import (
    COMMAND_TEXTS_UK,
    GAME_NAMES,
    BotTranslator,
    is_ukrainian,
    locale_of,
    plural,
    plural_uk,
    tr,
    tr_count,
)
from handlers.permissions import build_denied_embed
from services.player_enrollment_service import Enrollment
from tests.redis_helpers import fake_redis
from tests.test_help_ui import make_bot
from tests import test_gift_code_rosters as rosters


def gift_db():
    """The gift-code tests' database (``tests/test_gift_code_rosters.py``)."""
    return rosters.db.__wrapped__()


UK = SimpleNamespace(locale=discord.Locale.ukrainian)
EN = SimpleNamespace(locale=discord.Locale.american_english)


def test_tr_follows_the_discord_client_language():
    assert tr(UK, "Hello", "Привіт") == "Привіт"
    assert tr(EN, "Hello", "Привіт") == "Hello"
    # Other languages, no locale at all and test doubles without one get English.
    assert (
        tr(SimpleNamespace(locale=discord.Locale.german), "Hello", "Привіт") == "Hello"
    )
    assert tr(None, "Hello", "Привіт") == "Hello"
    assert tr(SimpleNamespace(), "Hello", "Привіт") == "Hello"
    # A locale works as well as an interaction.
    assert (
        tr("uk", "Hello", "Привіт") == "Привіт"
        and tr(discord.Locale.ukrainian, "a", "б") == "б"
    )
    assert is_ukrainian(UK) and not is_ukrainian(EN)
    assert (
        locale_of(UK) == "uk"
        and locale_of(None) is None
        and locale_of(SimpleNamespace(locale=None)) is None
    )


def test_counts_agree_with_their_noun_in_both_languages():
    assert plural(1, "account") == "1 account" and plural(3, "account") == "3 accounts"
    assert plural(2, "match", "matches") == "2 matches"
    forms = ("акаунт", "акаунти", "акаунтів")
    assert [plural_uk(n, *forms) for n in (1, 2, 4, 5, 11, 12, 21, 22, 25, 111, 0)] == [
        "1 акаунт",
        "2 акаунти",
        "4 акаунти",
        "5 акаунтів",
        "11 акаунтів",
        "12 акаунтів",
        "21 акаунт",
        "22 акаунти",
        "25 акаунтів",
        "111 акаунтів",
        "0 акаунтів",
    ]
    assert tr_count(UK, 3, ("account", "accounts"), forms) == "3 акаунти"
    assert tr_count(EN, 1, ("account", "accounts"), forms) == "1 account"


@pytest.mark.asyncio
async def test_the_translator_gives_ukrainian_descriptions_and_keeps_names_english():
    translator = BotTranslator()
    command = SimpleNamespace()

    def context(location, data=command):
        return app_commands.TranslationContext(location=location, data=data)

    description = app_commands.locale_str("What the bot does and the commands for it")
    location = app_commands.TranslationContextLocation
    assert await translator.translate(
        description, discord.Locale.ukrainian, context(location.command_description)
    )
    assert (
        await translator.translate(
            description, discord.Locale.german, context(location.command_description)
        )
        is None
    )
    name = app_commands.locale_str("help")
    assert (
        await translator.translate(
            name, discord.Locale.ukrainian, context(location.command_name)
        )
        is None
    )
    assert (
        await translator.translate(
            app_commands.locale_str("kingdom"),
            discord.Locale.ukrainian,
            context(location.parameter_name),
        )
        is None
    )
    # An unknown text stays English rather than being guessed.
    assert (
        await translator.translate(
            app_commands.locale_str("Something new"),
            discord.Locale.ukrainian,
            context(location.command_description),
        )
        is None
    )


def _walk_options(options, missing, path):
    for option in options or ():
        where = f"{path} {option['name']}"
        if "uk" not in (option.get("description_localizations") or {}):
            missing.append(f"{where}: {option['description']}")
        if option.get("name_localizations"):
            missing.append(f"{where}: the option's name is translated")
        for choice in option.get("choices") or ():
            if choice["name"] not in GAME_NAMES and "uk" not in (
                choice.get("name_localizations") or {}
            ):
                missing.append(f"{where} choice: {choice['name']}")
        _walk_options(option.get("options"), missing, where)


@pytest.mark.asyncio
async def test_every_registered_command_has_ukrainian_descriptions():
    """What Discord gets at sync: a Ukrainian description of every command, option and choice."""
    from config.bot_config import BotConfig
    from main import TranslatorBot

    config = BotConfig(
        discord_token="test-token",
        database_url="postgresql+asyncpg://user:pass@localhost/test",
        nvidia_api_key="test-key",
    )
    app = TranslatorBot(config, redis=fake_redis())
    tree, translator = app.bot.tree, BotTranslator()
    missing: list[str] = []
    try:
        for command in tree.get_commands():
            payload = await command.get_translated_payload(tree, translator)
            if isinstance(command, app_commands.ContextMenu):
                assert payload["name_localizations"] == {"uk": "Перекласти"}
                continue
            assert not payload.get("name_localizations"), (
                f"/{command.name}: command names stay English"
            )
            if "uk" not in payload.get("description_localizations", {}):
                missing.append(f"/{command.name}: {payload['description']}")
            _walk_options(payload.get("options"), missing, f"/{command.name}")
    finally:
        await app.bot.close()
        await app.db_manager.close()
        if app.nvidia_client:
            await app.nvidia_client.close()
    assert missing == [], "add these to handlers.i18n.COMMAND_TEXTS_UK:\n" + "\n".join(
        missing
    )
    # No translation is left over from a description that changed.
    assert all(text.strip() for text in COMMAND_TEXTS_UK.values())
    # Discord refuses the whole sync when one description or choice is over 100 characters.
    too_long = [text for text in COMMAND_TEXTS_UK.values() if len(text) > 100]
    assert too_long == [], "Discord allows up to 100 characters:\n" + "\n".join(too_long)


# Names the bot had for things the site calls differently (the glossary in docs/web.md), and
# what it calls them now.
RETIRED_NAMES = {
    "Update news": "Bot news",
    "Новини оновлень": "Новини бота",
    "Timezone": "Time zone",
    "Вибрати королівство": "Вказати королівство",
    "Кого кличе": "Згадки",
    "Яку роль кликати": "Кого згадати",
    "Unnamed player": "No name",
    "Гравець без імені": "Без імені",
}


def test_the_bot_uses_the_sites_names():
    found = []
    for path in sorted((Path(__file__).parents[1] / "handlers").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        # Docstrings are for whoever reads the code.
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body and isinstance(node.body[0], ast.Expr)
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
                found += [
                    f"{path.name}:{node.lineno}: {old} → {new}"
                    for old, new in RETIRED_NAMES.items()
                    if old in node.value
                ]
    assert found == []


def test_refusals_and_help_are_in_ukrainian_for_a_ukrainian_reader():
    assert build_denied_embed("…", UK).title == "Немає доступу"
    assert build_denied_embed("…", EN).title == "Not allowed"
    handler = HelpHandler(make_bot(local=True), set())
    ukrainian = handler.build_embed(in_guild=True, is_manager=True, locale=UK)
    english = handler.build_embed(in_guild=True, is_manager=True, locale=EN)
    assert ukrainian.title != english.title
    # Command names stay as they are typed.
    assert "`/gift`" in ukrainian.description


@pytest.mark.asyncio
async def test_the_gift_code_panel_and_its_form_speak_the_readers_language():
    embed = build_panel_embed(2, UK)
    assert embed.title == "Подарункові коди" and "Додайте свій ID правителя" in embed.description
    modal = AddPlayerModal(handler=None, locale=UK)
    assert modal.title == "Додати свій ID правителя"
    # Where the ID is stands under the label, where it stays while the ID is typed.
    assert modal.player_ids.placeholder == "123456789 або кілька через кому"
    assert modal.children[0].text == "ID правителя" and "торкніться свого аватара" in modal.children[0].description
    english = AddPlayerModal(handler=None, locale=EN)
    assert english.player_ids.placeholder == "123456789, or several with commas"
    assert english.children[0].text == "Governor ID" and "tap your avatar" in english.children[0].description
    labels = {item.label for item in GiftPanelView(handler=None, locale=UK).children}
    assert {"Додати свій ID", "Мої акаунти"} <= labels
    # The panel posted in a channel stays English.
    assert "Add my ID" in {item.label for item in GiftPanelView(handler=None).children}


@pytest.mark.asyncio
async def test_the_reply_about_added_accounts_is_in_the_readers_language():
    handler = rosters.make_handler(gift_db())
    enrollment = Enrollment(
        added=["123", "456", "789"], names={"123": "Gov"}, owned_after=3, max_owned=5
    )
    member = handler._build_add_player_embed(enrollment, locale=UK)
    assert member.title == "Додано 3 акаунти"
    assert "Можна додати ще 2." in member.description and "/giftadmin roster" not in member.description
    manager = handler._build_add_player_embed(enrollment, is_manager=True, locale=EN)
    assert manager.title == "Added 3 accounts" and "`/giftadmin roster`" in manager.description
    one = handler._build_add_player_embed(Enrollment(added=["123"]), locale=EN)
    assert one.title == "Added 1 account"
    full = handler._build_add_player_embed(Enrollment(added=["123"], owned_after=3, max_owned=3), locale=UK)
    assert "Ваш ліміт: 3 акаунти, більше додати не можна." in full.description
