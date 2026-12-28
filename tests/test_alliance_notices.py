"""Alliance notices: what is read from the API, when it is posted, and in which languages.

The Data API, Discord and the translator are fakes; the settings are real, on SQLite."""

import asyncio
import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import discord
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, select, text, update

from db.models import AllianceNoticeOriginal, GuildConfiguration
from handlers.alliance_notices import (
    NOTICE_SECONDS,
    RETRY_SECONDS,
    AllianceNoticeHandler,
    OriginalNoticeButton,
    original_label,
    parse_notice,
)
from handlers.language_names import language_list, language_name
from handlers.ui import EmbedColors
from services.alliance_notice_originals import KEEP_DAYS, AllianceNoticeOriginals, NoticeOriginal
from services.guild_configuration_service import GuildConfigurationService
from services.alliance_notice_source import DataUnavailable
from services.translation_languages import SERVER_LANGUAGES
from services.translation_service import TranslationUnavailableError
from tests.sqlite_helpers import SqliteDb

AID, KINGDOM = 83900004, 830
WRITTEN = 1797986930
KOREAN = "성검 및 삼대연맹전 직접 참전 신청"


def answer(notice=KOREAN, *, written=WRITTEN, aid=AID):
    return {
        "aid": aid, "kid": KINGDOM, "name": "Serendipity", "abbr": "KOR", "notice": notice, "notice_uid": 7,
        "notice_time": written, "manifesto": "Join us",
    }


class FakeApi:
    def __init__(self, data=None):
        self.data = data or answer()
        self.status = 200
        self.reads = []
        self.author = {"7": {"uid": 7, "name": "BongBong"}}

    async def get_alliance_notice(self, aid, kid):
        self.reads.append((aid, kid))
        if self.status != 200:
            return {"success": False, "status_code": self.status, "error_message": "no"}
        return {"success": True, "status_code": 200, "data": self.data}

    async def resolve_players(self, uids):
        if self.author is None:
            raise DataUnavailable("503")
        return self.author


class FakeTranslator:
    def __init__(self, language="Korean", failures=0):
        self.language, self.failures, self.asked = language, failures, []

    async def translate_to_languages(self, body, targets):
        self.asked.append((body, tuple(targets)))
        if self.failures:
            self.failures -= 1
            raise TranslationUnavailableError("busy")
        return {
            "language": self.language,
            "translations": {name: f"{name}: *{body}*" for name in targets if name != self.language},
        }


class FakeChannel:
    def __init__(self, channel_id):
        self.id, self.sent, self.error = channel_id, [], None

    async def send(self, **kwargs):
        if self.error is not None:
            raise self.error
        self.sent.append(kwargs)


class World:
    def __init__(self, *, api=None, translator=None):
        self.db = SqliteDb()
        GuildConfiguration.__table__.create(self.db.engine)
        AllianceNoticeOriginal.__table__.create(self.db.engine)
        self.originals = AllianceNoticeOriginals(self.db)
        self.settings = GuildConfigurationService(db_manager=self.db)
        self.channels = {20: FakeChannel(20), 21: FakeChannel(21)}
        self.guild = SimpleNamespace(id=1, get_channel=self.channels.get)
        self.api, self.translator = api or FakeApi(), translator or FakeTranslator()
        self.now = 1000.0
        self.handler = self.make_handler()

    def make_handler(self):
        return AllianceNoticeHandler(
            SimpleNamespace(guilds=[self.guild]), self.settings, self.api, self.translator,
            originals=self.originals, clock=lambda: self.now,
        )

    async def choose(self, guild_id=1, **values):
        chosen = {
            "kingdom_id": KINGDOM, "alliance_notice_aid": AID, "alliance_notice_channel_id": 20,
            "translation_languages": "en,uk", "alliance_notice_last": None, **values,
        }
        await self.settings.update_for_guild(guild_id, **chosen)

    async def run(self, after=0):
        self.now += after
        return await self.handler.run_once()

    @property
    def sent(self):
        return self.channels[20].sent


def test_an_answer_about_another_alliance_is_no_notice():
    notice = parse_notice(answer(f"  {KOREAN}\n"), AID)

    assert (notice.alliance, notice.text, notice.written_at, notice.author_uid) == ("[KOR] Serendipity", KOREAN, WRITTEN, 7)
    assert parse_notice(answer(aid=5), AID) is None and parse_notice(None, AID) is None
    # The same words published again are a new notice; the marker fits its column.
    again = parse_notice(answer(written=WRITTEN + 60), AID)
    assert again.marker != notice.marker and len(notice.marker) <= 40
    assert parse_notice(answer(), AID).marker == notice.marker


@pytest.mark.asyncio
async def test_a_notice_is_posted_once_in_the_servers_languages_with_the_original_behind_a_button():
    world = World()
    await world.choose()

    assert await world.run() == 1
    assert await world.run(after=120) == 0  # the alliance is not even asked about again yet
    assert world.api.reads == [(AID, KINGDOM)]
    assert await world.run(after=NOTICE_SECONDS) == 0 and len(world.api.reads) == 2

    [message] = world.sent
    english, ukrainian = message["embeds"]
    assert english.author.name == "[KOR] Serendipity"
    assert [embed.title for embed in message["embeds"]] == ["🇬🇧 English", "🇺🇦 Українська"]
    # A player's text is shown as typed, and pings nobody.
    assert english.description == f"English: \\*{KOREAN}\\*"
    assert message["allowed_mentions"].everyone is False
    assert ukrainian.footer.text == "Written in the game by BongBong"
    assert ukrainian.timestamp == datetime.fromtimestamp(WRITTEN, UTC) and english.timestamp is None
    [button] = message["view"].children
    assert (button.item.label, button.item.style) == ("Original (Korean)", discord.ButtonStyle.secondary)
    assert await world.originals.get(button.key) == NoticeOriginal(KOREAN, "Korean")

    # A restarted worker knows it from the database; a new notice is posted.
    world.handler = world.make_handler()
    assert await world.run() == 0
    world.api.data = answer("새 공지", written=WRITTEN + 900)
    assert await world.run(after=NOTICE_SECONDS) == 1 and len(world.sent) == 2


@pytest.mark.asyncio
async def test_a_notice_in_one_of_the_servers_languages_is_not_repeated_as_the_original():
    world = World(translator=FakeTranslator(language="English"), api=FakeApi(answer("Bear at 13:30")))
    await world.choose()
    await world.run()
    assert [(embed.title, embed.description) for embed in world.sent[0]["embeds"]][0] == ("🇬🇧 English", "Bear at 13:30")
    # Nothing is behind a button then, and nothing is kept for one.
    assert len(world.sent[0]["embeds"]) == 2 and "view" not in world.sent[0]
    with world.db.engine.connect() as connection:
        assert connection.execute(select(AllianceNoticeOriginal.key)).all() == []

    # One language, and it is the notice's own: no heading is needed.
    alone = World(translator=FakeTranslator(language="English"), api=FakeApi(answer("Bear at 13:30")))
    alone.api.author = None
    await alone.choose(translation_languages=None)
    await alone.run()
    [embed] = alone.sent[0]["embeds"]
    assert embed.title is None and embed.footer.text == "Written in the game"


@pytest.mark.asyncio
async def test_nothing_is_read_or_posted_until_everything_is_chosen_or_without_a_notice():
    world = World(api=FakeApi(answer("  ")))
    await world.choose(alliance_notice_channel_id=None)
    await world.choose(guild_id=2)  # a server the bot has left
    assert await world.run() == 0 and world.api.reads == []

    await world.choose()
    assert await world.run() == 0 and world.sent == [] and len(world.api.reads) == 1

    world.api.status = 404
    assert await world.run(after=NOTICE_SECONDS) == 0


@pytest.mark.asyncio
async def test_a_failed_read_is_tried_again_sooner_and_a_new_choice_is_posted_from_the_last_reading():
    world = World()
    world.api.status = 503
    await world.choose()
    assert await world.run() == 0
    world.api.status = 200
    assert await world.run(after=RETRY_SECONDS - 1) == 0 and len(world.api.reads) == 1
    assert await world.run(after=1) == 1 and len(world.api.reads) == 2

    # Another channel: the current notice again, without asking the game.
    await world.choose(alliance_notice_channel_id=21)
    assert await world.run(after=60) == 1
    assert len(world.channels[21].sent) == 1 and len(world.api.reads) == 2


@pytest.mark.asyncio
async def test_a_notice_that_cannot_be_translated_is_posted_as_written_after_three_tries():
    world = World(translator=FakeTranslator(failures=9))
    await world.choose()
    assert await world.run() == 0
    assert await world.run(after=60) == 0 and len(world.translator.asked) == 1  # not at every pass
    assert await world.run(after=RETRY_SECONDS) == 0
    assert await world.run(after=RETRY_SECONDS) == 1

    [embed] = world.sent[0]["embeds"]
    assert embed.description == KOREAN and len(world.translator.asked) == 3
    assert embed.title is None and "view" not in world.sent[0]


@pytest.mark.asyncio
async def test_a_ukrainian_server_reads_everything_around_the_notice_in_ukrainian():
    world = World()
    await world.choose(translation_languages="uk")
    await world.run()

    [message] = world.sent
    [embed] = message["embeds"]
    assert embed.title is None and embed.footer.text == "Написано в грі, автор BongBong"
    assert message["view"].children[0].item.label == "Оригінал (корейською)"

    unknown = World(translator=FakeTranslator(language=""))
    unknown.api.author = None
    await unknown.choose(translation_languages="uk")
    await unknown.run()
    assert unknown.sent[0]["embeds"][0].footer.text == "Написано в грі"
    assert unknown.sent[0]["view"].children[0].item.label == "Оригінал"


@pytest.mark.asyncio
async def test_an_original_that_cannot_be_kept_is_shown_in_the_post():
    world = World()
    world.originals.save = AsyncMock(side_effect=RuntimeError("no database"))
    await world.choose()
    assert await world.run() == 1

    [message] = world.sent
    assert [embed.title for embed in message["embeds"]] == ["🇬🇧 English", "🇺🇦 Українська", "Original (Korean)"]
    assert message["embeds"][-1].description == KOREAN and "view" not in message


@pytest.mark.asyncio
async def test_a_long_notice_has_its_button_under_the_last_message():
    world = World(api=FakeApi(answer("가" * 4000)))
    await world.choose(translation_languages="en,uk,de")
    assert await world.run() == 1
    assert len(world.sent) == 3 and ["view" in message for message in world.sent] == [False, False, True]


@pytest.mark.asyncio
async def test_originals_are_kept_for_a_while_after_the_last_post():
    world = World()
    start = datetime.now(UTC)

    def age(key, days):
        with world.db.engine.begin() as connection:
            connection.execute(
                update(AllianceNoticeOriginal)
                .where(AllianceNoticeOriginal.key == key)
                .values(created_at=start - timedelta(days=days))
            )

    for key in ("1:1:old", "1:1:again"):
        await world.originals.save(key, NoticeOriginal("text", None))
        age(key, KEEP_DAYS - 1)
    # Another server follows the alliance now and gets the same notice.
    await world.originals.save("1:1:again", NoticeOriginal("text", None))
    age("1:1:old", KEEP_DAYS + 1)
    await world.originals.save("1:1:new", NoticeOriginal("text", "x" * 100))

    assert await world.originals.get("1:1:old") is None
    assert await world.originals.get("1:1:again") == NoticeOriginal("text", None)
    assert (await world.originals.get("1:1:new")).language == "x" * 64


class Press:
    """Somebody presses a button of a message; what the bot answers."""

    def __init__(self, locale=discord.Locale.american_english):
        self.locale = locale
        self.response = SimpleNamespace(defer=AsyncMock())
        self.followup = SimpleNamespace(send=AsyncMock())

    @property
    def embed(self):
        assert self.response.defer.await_args.kwargs == {"ephemeral": True, "thinking": True}
        assert self.followup.send.await_args.kwargs["ephemeral"] is True
        return self.followup.send.await_args.kwargs["embed"]


@pytest.mark.asyncio
async def test_the_button_shows_the_original_privately_also_after_a_restart(monkeypatch):
    world = World(api=FakeApi(answer("*공지*")))
    await world.choose()
    await world.run()
    custom_id = world.sent[0]["view"].children[0].item.custom_id
    assert len(custom_id) <= 100

    # The bot knows only the custom_id: it did not post the message, and may have restarted.
    monkeypatch.setattr(OriginalNoticeButton, "originals", world.originals)
    match = OriginalNoticeButton.__discord_ui_compiled_template__.fullmatch(custom_id)

    async def press(**kwargs):
        interaction = Press(**kwargs)
        button = await OriginalNoticeButton.from_custom_id(interaction, None, match)
        await button.callback(interaction)
        return interaction.embed

    shown = await press()
    assert (shown.title, shown.description) == ("Original (Korean)", "\\*공지\\*")
    assert (await press(locale=discord.Locale.ukrainian)).title == "Оригінал (корейською)"

    with world.db.engine.begin() as connection:
        connection.execute(text("DELETE FROM alliance_notice_originals"))
    gone = await press()
    assert gone.title == "The original is no longer kept" and gone.color == EmbedColors.WARNING
    assert (await press(locale=discord.Locale.ukrainian)).description == (
        "Його можна відкрити протягом 60 днів після публікації."
    )

    monkeypatch.setattr(world.originals, "get", AsyncMock(side_effect=RuntimeError("no database")))
    failed = await press()
    assert (failed.description, failed.color) == ("Try again in a minute.", EmbedColors.ERROR)


def test_languages_are_named_in_the_readers_language():
    # Every language a server can pick has a Ukrainian name.
    assert all(language_name(language.name, "uk") not in ("", language.name) for language in SERVER_LANGUAGES)
    assert [language_name(name, "uk") for name in ("ko", "Brazilian Portuguese", "Mandarin Chinese", "Klingon", None)] == [
        "корейською", "португальською", "китайською", "", "",
    ]
    assert [language_name(name) for name in ("ko", "Brazilian Portuguese", " ", None)] == [
        "Korean", "Brazilian Portuguese", "", "",
    ]
    assert original_label("Chinese (Simplified)") == "Original (Chinese)"
    assert original_label("Klingon", "uk") == "Оригінал" and original_label("Klingon") == "Original (Klingon)"
    assert language_list(["English", "Ukrainian", "Korean"]) == "English, Ukrainian and Korean"
    assert language_list(["English", "Ukrainian", "Korean"], "uk") == "англійською, українською та корейською"
    assert language_list(["English"], "uk") == "англійською"


@pytest.mark.asyncio
async def test_a_notice_that_was_not_sent_is_given_back_and_sent_later():
    world = World()
    await world.choose()
    world.channels[20].error = aiohttp.ClientError("reset")
    assert await world.run() == 0
    assert (await world.settings.get_settings(1)).alliance_notice_last is None
    world.channels[20].error = None
    assert await world.run(after=RETRY_SECONDS) == 1

    # The worker is stopped in the middle of a post.
    world.api.data = answer("새 공지", written=WRITTEN + 900)
    world.channels[20].error = asyncio.CancelledError()
    before = (await world.settings.get_settings(1)).alliance_notice_last
    with pytest.raises(asyncio.CancelledError):
        await world.run(after=NOTICE_SECONDS)
    assert (await world.settings.get_settings(1)).alliance_notice_last == before


@pytest.mark.asyncio
async def test_a_channel_the_bot_cannot_post_in_costs_no_translation():
    world = World()
    world.guild.me = SimpleNamespace(id=9)
    closed = world.channels[20]
    closed.guild = world.guild
    closed.permissions_for = lambda _: discord.Permissions(view_channel=True)
    await world.choose()

    assert await world.run() == 0 and world.translator.asked == []
    closed.permissions_for = lambda _: discord.Permissions(view_channel=True, send_messages=True, embed_links=True)
    assert await world.run(after=RETRY_SECONDS) == 1


def test_the_migration_adds_the_columns_once_and_takes_them_away(tmp_path):
    path = Path(__file__).parents[1] / "alembic/versions/20261223120000_add_alliance_notices.py"
    spec = importlib.util.spec_from_file_location("add_alliance_notices", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")

    def run(step):
        with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            step()
        return {column["name"] for column in inspect(engine).get_columns("guild_configurations")}

    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE guild_configurations (guild_id BIGINT PRIMARY KEY)"))
    added = {"alliance_notice_aid", "alliance_notice_name", "alliance_notice_channel_id", "alliance_notice_last"}
    assert run(migration.upgrade) == run(migration.upgrade) == {"guild_id"} | added
    assert added <= {column.name for column in GuildConfiguration.__table__.columns}
    assert run(migration.downgrade) == {"guild_id"}
