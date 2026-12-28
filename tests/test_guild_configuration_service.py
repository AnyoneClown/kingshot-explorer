import asyncio
from types import SimpleNamespace

from services.guild_configuration_service import GuildConfigurationService


class FakeSession:
    def __init__(self, existing=None):
        self.existing = existing
        self.added = []
        self.flush_count = 0

    async def execute(self, statement):
        return SimpleNamespace(scalar_one_or_none=lambda: self.existing)

    def add(self, value):
        self.added.append(value)
        self.existing = value

    async def flush(self):
        self.flush_count += 1


def test_get_or_create_guild_configuration_creates_row_from_defaults():
    session = FakeSession()

    guild_config = asyncio.run(
        GuildConfigurationService.get_or_create_guild_configuration(
            session,
            guild_id=123,
            default_use_random_replies=False,
        )
    )

    assert guild_config.guild_id == 123
    assert guild_config.use_random_replies is False
    assert session.added == [guild_config]
    assert session.flush_count == 1


def test_set_use_random_replies_updates_existing_row():
    existing = SimpleNamespace(guild_id=123, use_random_replies=True)
    session = FakeSession(existing=existing)

    guild_config = asyncio.run(
        GuildConfigurationService.set_use_random_replies(
            session,
            guild_id=123,
            use_random_replies=False,
            default_use_random_replies=True,
        )
    )

    assert guild_config is existing
    assert guild_config.use_random_replies is False
    assert session.flush_count == 1


def test_time_zone_is_an_editable_setting_and_defaults_to_unset():
    from services.guild_configuration_service import EDITABLE_GUILD_SETTINGS, GuildSettings

    assert "time_zone" in EDITABLE_GUILD_SETTINGS
    assert GuildSettings(guild_id=1).time_zone is None
    # Rows read before the column existed (or test doubles without it) stay unset.
    assert GuildSettings.from_model(SimpleNamespace(guild_id=1)).time_zone is None
    stored = SimpleNamespace(guild_id=1, time_zone="Europe/Kyiv")
    assert GuildSettings.from_model(stored).time_zone == "Europe/Kyiv"


def test_translation_languages_are_an_editable_setting_and_default_to_never_chosen():
    from services.guild_configuration_service import EDITABLE_GUILD_SETTINGS, GuildSettings

    assert "translation_languages" in EDITABLE_GUILD_SETTINGS
    # None (never chosen) is not the same as "" (switched off).
    assert GuildSettings(guild_id=1).translation_languages is None
    assert GuildSettings.from_model(SimpleNamespace(guild_id=1)).translation_languages is None
    assert GuildSettings.from_model(SimpleNamespace(guild_id=1, translation_languages="")).translation_languages == ""
    stored = SimpleNamespace(guild_id=1, translation_languages="en,uk")
    assert GuildSettings.from_model(stored).translation_languages == "en,uk"


def test_typed_timezones_resolve_to_tz_database_names():
    from services.guild_configuration_service import canonical_time_zone

    for typed, name in [
        ("Europe/Kyiv", "Europe/Kyiv"),
        (" europe/kyiv ", "Europe/Kyiv"),
        ("America/New York", "America/New_York"),
        ("new york", "America/New_York"),
        ("Tokyo", "Asia/Tokyo"),
        ("UTC", "UTC"),
        ("Etc/GMT+2", "Etc/GMT+2"),
        # Two hours ahead of UTC. The database's own Etc/GMT+2 is two hours behind it.
        ("GMT+2", "Etc/GMT-2"),
        ("UTC-5", "Etc/GMT+5"),
        ("Київ", "Europe/Kyiv"),
        ("Hanoi", "Asia/Bangkok"),
    ]:
        assert canonical_time_zone(typed) == name
    for typed in (None, "", "   ", "GMT+20", "2", "Kyiv time", "Europe/Atlantis", "../etc/passwd"):
        assert canonical_time_zone(typed) is None


# ------------------------------------------------------------ loads from the database


def _settings_db():
    """A SQLite database with the settings table that counts its reads."""
    from contextlib import asynccontextmanager

    from db.models import GuildConfiguration
    from tests.sqlite_helpers import SqliteDb

    db = SqliteDb()
    GuildConfiguration.__table__.create(db.engine)
    db.reads = 0
    session = db.session

    @asynccontextmanager
    async def read_session():
        db.reads += 1
        await asyncio.sleep(0)  # The other caller arrives while this read runs.
        async with session() as opened:
            yield opened

    db.read_session = read_session
    return db


def test_callers_that_miss_the_cache_together_share_one_read_and_write_nothing():
    from db.models import GuildConfiguration

    db = _settings_db()
    service = GuildConfigurationService(db_manager=db)

    async def check():
        async with db.session() as session:
            session.add(GuildConfiguration(guild_id=5, use_random_replies=True, translation_languages="en"))

        # A message's translation and chat gates ask at once.
        first, second = await asyncio.gather(service.get_settings(5), service.get_or_create_for_guild(5))
        assert first == second and first.translation_languages == "en"
        # One read in the autocommit pool; no write transaction for a row that is there.
        assert (db.reads, db.transactions) == (1, [])
        assert service._loading == {}

        # A server without a row: still one read, then one transaction creates it.
        new_first, new_second = await asyncio.gather(service.get_settings(6), service.get_settings(6))
        assert new_first == new_second and new_first.guild_id == 6
        assert (db.reads, db.transactions) == (2, [True])

        # Both are cached now.
        await service.get_settings(5)
        await service.get_settings(6)
        assert db.reads == 2

    asyncio.run(check())
    async def stored():
        async with db.session() as session:
            return await session.execute(GuildConfiguration.__table__.select())

    assert sorted(row.guild_id for row in asyncio.run(stored())) == [5, 6]


async def _settle():
    """Let the tasks that were started run up to where they wait."""
    for _ in range(5):
        await asyncio.sleep(0)


def test_a_caller_after_a_settings_change_does_not_get_a_load_started_before_it():
    from services.guild_configuration_service import GuildSettings

    async def check():
        service = GuildConfigurationService(db_manager=object())
        stored = {"update_news_last_id": None}
        loads, release = [], asyncio.Event()

        async def load(guild_id):
            snapshot = GuildSettings(guild_id=guild_id, **stored)
            loads.append(snapshot)
            await release.wait()
            return snapshot

        async def claim(operation, *, retry_on_integrity_error=False):
            stored["update_news_last_id"] = "note-1"
            return True

        service._load = load
        early = [asyncio.create_task(service.get_settings(5)) for _ in range(2)]
        await _settle()
        assert len(loads) == 1  # The second caller joined the first one's load.

        service._run = claim
        assert await service.claim_update_news(5, None, "note-1")
        late = asyncio.create_task(service.get_settings(5))
        await _settle()
        assert len(loads) == 2  # Its own load, which sees the change.

        release.set()
        assert {(await task).update_news_last_id for task in early} == {None}
        assert (await late).update_news_last_id == "note-1"
        # The load that started before the change is not what stays cached.
        assert service._cached(5).update_news_last_id == "note-1"

    asyncio.run(check())


def test_a_cancelled_caller_does_not_stop_the_load_another_caller_waits_for():
    from services.guild_configuration_service import GuildSettings

    async def check():
        service = GuildConfigurationService(db_manager=object())
        release = asyncio.Event()

        async def load(guild_id):
            await release.wait()
            return GuildSettings(guild_id=guild_id, translation_languages="uk")

        service._load = load
        gone = asyncio.create_task(service.get_settings(5))
        waiting = asyncio.create_task(service.get_settings(5))
        await _settle()
        gone.cancel()
        await _settle()
        release.set()
        assert (await waiting).translation_languages == "uk"
        assert gone.cancelled()

    asyncio.run(check())


def test_reading_every_server_fills_the_cache():
    from db.models import GuildConfiguration

    db = _settings_db()
    service = GuildConfigurationService(db_manager=db)

    async def check():
        async with db.session() as session:
            session.add_all([GuildConfiguration(guild_id=guild_id) for guild_id in (1, 2, 3)])

        assert sorted(item.guild_id for item in await service.list_all()) == [1, 2, 3]
        for guild_id in (1, 2, 3):
            await service.get_settings(guild_id)
        # One read for all of them, in the autocommit pool.
        assert (db.reads, db.transactions) == (1, [])

    asyncio.run(check())
