"""Alliance notices: what is read from the API, when it is posted, and in which languages.

The Data API, Discord and the translator are fakes; the settings are real, on SQLite."""

import asyncio
import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import discord
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

from db.models import GuildConfiguration
from handlers.alliance_notices import NOTICE_SECONDS, RETRY_SECONDS, AllianceNoticeHandler, parse_notice
from services.guild_configuration_service import GuildConfigurationService
from services.alliance_notice_source import DataUnavailable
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
        self.settings = GuildConfigurationService(db_manager=self.db)
        self.channels = {20: FakeChannel(20), 21: FakeChannel(21)}
        self.guild = SimpleNamespace(id=1, get_channel=self.channels.get)
        self.api, self.translator = api or FakeApi(), translator or FakeTranslator()
        self.now = 1000.0
        self.handler = self.make_handler()

    def make_handler(self):
        return AllianceNoticeHandler(
            SimpleNamespace(guilds=[self.guild]), self.settings, self.api, self.translator, clock=lambda: self.now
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
async def test_a_notice_is_posted_once_in_the_servers_languages_with_the_original_last():
    world = World()
    await world.choose()

    assert await world.run() == 1
    assert await world.run(after=120) == 0  # the alliance is not even asked about again yet
    assert world.api.reads == [(AID, KINGDOM)]
    assert await world.run(after=NOTICE_SECONDS) == 0 and len(world.api.reads) == 2

    [message] = world.sent
    english, ukrainian, original = message["embeds"]
    assert english.author.name == "📢 [KOR] Serendipity · alliance notice"
    assert [embed.title for embed in message["embeds"]] == ["🇬🇧 English", "🇺🇦 Українська", "Original · Korean"]
    # A player's text is shown as typed, and pings nobody.
    assert english.description == f"English: \\*{KOREAN}\\*" and original.description == KOREAN
    assert message["allowed_mentions"].everyone is False
    assert original.footer.text == "Written in the game by BongBong"
    assert original.timestamp == datetime.fromtimestamp(WRITTEN, UTC) and english.timestamp is None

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
    assert len(world.sent[0]["embeds"]) == 2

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
