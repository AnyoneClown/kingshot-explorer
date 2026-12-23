"""The bot saves server and channel names, avatars and in-game photos for the web site."""

import asyncio
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import event, select

from db.models import DiscordChannel, DiscordGuild, GuildConfiguration, RegisteredPlayer, User
from repositories.discord_repositories import RegisteredPlayerRepository
from services.discord_directory_service import DiscordDirectoryService
from services.kingshot_data_service import DataUnavailable
from services.picture_store import (
    PLAYERS,
    SERVERS,
    USERS,
    PictureStore,
    photo_version,
    player_picture,
    user_picture,
)
from services.player_avatar_service import PlayerAvatarService
from services.player_info_service import uploaded_photo
from tests.sqlite_helpers import SqliteDb

LONG_AGO = datetime(2026, 1, 1, tzinfo=UTC)
HASH = "0123456789abcdef0123456789abcdef"
PHOTO = "https://got-global-avatar.akamaized.net/avatar/2026/03/25/1qAkl0_1774421068.png"


def asset(key):
    return SimpleNamespace(key=key) if key else None


def guild(guild_id, name, channels=(), icon=None):
    server = SimpleNamespace(id=guild_id, name=name, icon=asset(icon), member_count=10, channels=[])
    for channel_id, channel_name, kind, position in channels:
        server.channels.append(
            SimpleNamespace(
                id=channel_id, name=channel_name, type=SimpleNamespace(name=kind), position=position,
                category_id=None, guild=server,
            )
        )
    return server


def database() -> SqliteDb:
    db = SqliteDb()
    DiscordChannel.__table__.create(db.engine)
    # Who manages a server depends on the manager role in its settings.
    GuildConfiguration.__table__.create(db.engine)
    return db


async def rows(db, model):
    async with db.session() as session:
        return list((await session.execute(select(model))).scalars())


@pytest.mark.asyncio
async def test_a_full_pass_saves_servers_channels_and_forgets_what_is_gone():
    db = database()
    service = DiscordDirectoryService(db)
    first = guild(1, "Alpha", [(10, "general", "text", 0), (11, "codes", "text", 1)], icon=HASH)
    second = guild(2, "Beta", [(20, "chat", "text", 0)])
    await service.sync_all([first, second], lambda _id: None)

    renamed = guild(1, "Alpha Renamed", [(10, "general", "text", 0), (12, "news", "news", 2)], icon=HASH)
    await service.sync_all([renamed], lambda _id: None)

    guilds = {row.guild_id: row for row in await rows(db, DiscordGuild)}
    assert (guilds[1].name, guilds[1].icon_hash, guilds[1].bot_present) == ("Alpha Renamed", HASH, True)
    # The bot left Beta: its name stays for old logs, its channels go.
    assert (guilds[2].name, guilds[2].bot_present) == ("Beta", False)
    assert sorted((row.channel_id, row.name, row.kind) for row in await rows(db, DiscordChannel)) == [
        (10, "general", "text"),
        (12, "news", "news"),
    ]


@pytest.mark.asyncio
async def test_a_server_discord_has_not_sent_yet_keeps_what_is_known_about_it():
    db = database()
    service = DiscordDirectoryService(db)
    await service.sync_all([guild(1, "Alpha", [(10, "general", "text", 0)], icon=HASH)], lambda _id: None)
    # After a restart during an outage Discord lists it by its id alone.
    waiting = guild(1, None)
    waiting.unavailable = True
    await service.sync_all([waiting], lambda _id: None)
    [row] = await rows(db, DiscordGuild)
    assert (row.name, row.icon_hash, row.bot_present) == ("Alpha", HASH, True)
    assert len(await rows(db, DiscordChannel)) == 1


@pytest.mark.asyncio
async def test_channel_events_keep_the_list_current():
    db = database()
    service = DiscordDirectoryService(db)
    server = guild(1, "Alpha", [(10, "general", "text", 0)])
    await service.sync_guild(server)

    server.channels[0].name = "lobby"
    await service.save_channel(server.channels[0])
    await service.save_channel(SimpleNamespace(id=99, name="dm", guild=None))
    await service.drop_channel(10)
    assert await rows(db, DiscordChannel) == []

    await service.sync_guild(server)
    await service.mark_left(1)
    assert await rows(db, DiscordChannel) == []
    assert (await rows(db, DiscordGuild))[0].bot_present is False


@pytest.mark.asyncio
async def test_avatars_are_saved_for_known_users_without_touching_last_seen():
    db = database()
    async with db.session() as session:
        session.add_all(
            [
                User(id=1, username="anna", joined_at=LONG_AGO, last_seen=LONG_AGO),
                User(id=2, username="borys", joined_at=LONG_AGO, last_seen=LONG_AGO, avatar_hash=HASH),
                User(id=3, username="gone", joined_at=LONG_AGO, last_seen=LONG_AGO, avatar_hash=HASH),
            ]
        )
    seen = {1: SimpleNamespace(id=1, avatar=asset(HASH)), 2: SimpleNamespace(id=2, avatar=None)}
    service = DiscordDirectoryService(db)

    assert await service.sync_avatars(seen.get) == 2
    await service.save_avatar(SimpleNamespace(id=404, avatar=asset(HASH)))  # not a user of the bot: ignored

    users = {row.id: row for row in await rows(db, User)}
    assert [users[key].avatar_hash for key in (1, 2, 3)] == [HASH, None, HASH]
    assert {users[key].last_seen.replace(tzinfo=UTC) for key in users} == {LONG_AGO}
    assert sorted(users) == [1, 2, 3]


@pytest.mark.asyncio
async def test_avatar_changes_are_one_executemany_and_one_update_per_changed_user():
    db = database()
    async with db.session() as session:
        session.add_all([User(id=user_id, username=f"user{user_id}", joined_at=LONG_AGO, last_seen=LONG_AGO) for user_id in (1, 2, 3)])
    sent = []
    event.listen(
        db.engine,
        "before_cursor_execute",
        lambda conn, cursor, statement, parameters, context, executemany: sent.append((statement.split()[0], executemany)),
    )
    seen = {user_id: SimpleNamespace(id=user_id, avatar=asset(HASH)) for user_id in (1, 2, 3)}
    service = DiscordDirectoryService(db)

    assert await service.sync_avatars(seen.get) == 3
    # The read of the stored hashes, then every change in one executemany.
    assert sent == [("SELECT", False), ("UPDATE", True)]

    # A user changes their picture: the UPDATE's row count tells a known user, no second read.
    sent.clear()
    await service.save_avatar(SimpleNamespace(id=1, avatar=asset(OTHER_HASH)))
    await service.save_avatar(SimpleNamespace(id=404, avatar=asset(OTHER_HASH)))
    assert sent == [("UPDATE", False), ("UPDATE", False)]

    users = {row.id: row for row in await rows(db, User)}
    assert [users[user_id].avatar_hash for user_id in (1, 2, 3)] == [OTHER_HASH, HASH, HASH]
    assert {users[user_id].last_seen.replace(tzinfo=UTC) for user_id in users} == {LONG_AGO}


@pytest.mark.asyncio
async def test_the_bot_saves_each_server_once_when_it_starts():
    from config.bot_config import BotConfig
    from main import TranslatorBot
    from tests.redis_helpers import fake_redis

    app = TranslatorBot(
        BotConfig(
            discord_token="test-token",
            database_url="postgresql+asyncpg://user:pass@localhost/test",
            nvidia_api_key="test-key",
        ),
        redis=fake_redis(),
    )
    saved = []

    class Directory:
        async def sync_guild(self, server):
            saved.append(("server", server.id))

        async def sync_all(self, servers, find_user):
            saved.append(("all", [server.id for server in servers]))

    app.discord_directory_service = Directory()
    server = SimpleNamespace(id=10)
    try:
        # Servers come up before on_ready: the directory loop's first pass saves them all.
        await app.bot.on_guild_available(server)
        assert saved == []
        app._directory_loop.start()  # What on_ready does.
        for _ in range(50):
            if saved:
                break
            await asyncio.sleep(0)
        assert saved == [("all", [])]

        # Once the loop runs, a server back from an outage on Discord's side is saved.
        saved.clear()
        await app.bot.on_guild_available(server)
        assert saved == [("server", 10)]
    finally:
        app._directory_loop.cancel()
        await app.bot.close()
        await app.db_manager.close()


def test_uploaded_photo_tells_none_from_not_looked():
    assert uploaded_photo({"avatar_url": PHOTO}) == PHOTO
    assert uploaded_photo({"avatar_url": None, "image": 1035}) == ""
    assert uploaded_photo({"avatar_url": "javascript:alert(1)"}) == ""
    assert uploaded_photo(None) is None


@pytest.mark.asyncio
async def test_a_profile_refresh_stores_the_photo_only_when_it_was_looked_at():
    db = SqliteDb()
    async with db.session() as session:
        session.add(User(id=1, username="anna"))
        repository = RegisteredPlayerRepository(session)
        await repository.add_or_update_many(
            [{"player_id": "1", "added_by_user_id": 1, "avatar_url": PHOTO}, {"player_id": "2", "added_by_user_id": 1}]
        )
        await repository.sync_metadata_many([{"player_id": "1", "player_name": "Renamed"}])
    players = {row.player_id: row for row in await rows(db, RegisteredPlayer)}
    assert players["1"].avatar_url == PHOTO and players["1"].avatar_checked_at is not None
    assert players["2"].avatar_url is None and players["2"].avatar_checked_at is None

    async with db.session() as session:
        await RegisteredPlayerRepository(session).upsert_profile(player_id="1", avatar_url="")
    assert {row.player_id: row.avatar_url for row in await rows(db, RegisteredPlayer)}["1"] is None


EMPTY_PROFILE = {
    "uid": 11, "fid": None, "name": None, "kid": None, "power": None, "avatar_url": None, "image": None,
}


class FakeDataApi:
    def __init__(self, answers):
        self.answers = answers
        self.asked = []

    async def _answer(self, key):
        self.asked.append(key)
        return self.answers[key]

    async def resolve_players(self, uids):
        self.asked.append("uids:" + ",".join(uids))
        if "uids" not in self.answers:
            raise DataUnavailable("503")
        return self.answers["uids"]

    async def get_player_by_fid(self, fid):
        return await self._answer(f"fid:{fid}")


@pytest.mark.asyncio
async def test_the_photo_job_checks_unchecked_players_and_stops_when_the_service_struggles():
    db = SqliteDb()
    recent = datetime.now(UTC) - timedelta(days=1)
    async with db.session() as session:
        session.add(User(id=1, username="anna"))
        session.add_all(
            [
                RegisteredPlayer(player_id="1", player_uid="11", added_by_user_id=1, updated_at=LONG_AGO),
                RegisteredPlayer(player_id="2", added_by_user_id=1, avatar_url=PHOTO, updated_at=LONG_AGO),
                RegisteredPlayer(player_id="3", added_by_user_id=1, updated_at=LONG_AGO),
                RegisteredPlayer(player_id="4", added_by_user_id=1, updated_at=LONG_AGO),
                RegisteredPlayer(player_id="5", added_by_user_id=1, avatar_checked_at=recent),
            ]
        )
    api = FakeDataApi(
        {
            "uids": {"11": {"uid": 11, "avatar_url": PHOTO}},
            "fid:2": {"success": True, "status_code": 200, "data": {"name": "Bo", "avatar_url": None}},
            "fid:3": {"success": True, "status_code": 200, "data": {"error": "fid not found"}},
            "fid:4": {"success": False, "status_code": 503},
        }
    )

    assert await PlayerAvatarService(db, api, pause_seconds=0).refresh_batch() == 3

    assert api.asked == ["uids:11", "fid:2", "fid:3", "fid:4"]
    players = {row.player_id: row for row in await rows(db, RegisteredPlayer)}
    assert [players[key].avatar_url for key in "1234"] == [PHOTO, None, None, None]
    assert [players[key].avatar_checked_at is not None for key in "1234"] == [True, True, True, False]
    # A photo is not a change of the profile.
    assert {players[key].updated_at.replace(tzinfo=UTC) for key in "1234"} == {LONG_AGO}


@pytest.mark.asyncio
async def test_players_known_by_their_internal_id_are_checked_in_one_request():
    db = SqliteDb()
    async with db.session() as session:
        session.add(User(id=1, username="anna"))
        session.add_all(
            [RegisteredPlayer(player_id=str(n), player_uid=str(10 + n), added_by_user_id=1) for n in (1, 2, 3)]
        )
    api = FakeDataApi({"uids": {"11": {"name": "A", "avatar_url": PHOTO}, "12": {"name": "B"}, "13": {"name": "C"}}})

    assert await PlayerAvatarService(db, api).refresh_batch() == 3
    assert api.asked == ["uids:11,12,13"]
    assert {row.player_id: row.avatar_url for row in await rows(db, RegisteredPlayer)} == {"1": PHOTO, "2": None, "3": None}

    # An outage of that request leaves everyone unchecked, for the next run.
    async with db.session() as session:
        session.add(RegisteredPlayer(player_id="4", player_uid="14", added_by_user_id=1))
    assert await PlayerAvatarService(db, FakeDataApi({})).refresh_batch() == 0
    assert {row.player_id for row in await rows(db, RegisteredPlayer) if row.avatar_checked_at is None} == {"4"}


@pytest.mark.asyncio
async def test_the_photo_job_does_nothing_without_the_data_api():
    assert await PlayerAvatarService(SqliteDb(), None).refresh_batch() == 0


# --- the picture folder ------------------------------------------------------------------

PNG = b"\x89PNG\r\n\x1a\n picture"
OTHER_HASH = "fedcba9876543210fedcba9876543210"


class FakeCdn:
    def __init__(self, broken=()):
        self.asked = []
        self.broken = set(broken)

    def __call__(self, request):
        url = str(request.url)
        self.asked.append(url)
        if any(part in url for part in self.broken):
            return httpx.Response(404)
        if "text" in url:
            return httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"})
        return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})


def store(tmp_path, cdn):
    return PictureStore(tmp_path, transport=httpx.MockTransport(cdn), pause_seconds=0)


def files(root):
    return sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())


@pytest.mark.asyncio
async def test_the_folder_keeps_the_current_version_only(tmp_path):

    cdn = FakeCdn()
    pictures = store(tmp_path, cdn)

    assert await pictures.mirror(USERS, {1: user_picture(1, HASH), 2: user_picture(2, HASH)}, complete=True) == 2
    # Nothing new: nothing is downloaded again.
    assert await pictures.mirror(USERS, {1: user_picture(1, HASH), 2: user_picture(2, HASH)}, complete=True) == 0
    assert len(cdn.asked) == 2

    # User 1 changed the picture, user 2 went back to Discord's default, user 3 is not known.
    (tmp_path / "users" / "3").mkdir()
    await pictures.mirror(USERS, {1: user_picture(1, OTHER_HASH), 2: user_picture(2, None)}, complete=True)

    assert files(tmp_path) == [f"users/1/{OTHER_HASH}.png"]
    assert (tmp_path / "users" / "1" / f"{OTHER_HASH}.png").read_bytes() == PNG
    assert pictures.find(USERS, 1, OTHER_HASH)[1] == "image/png"
    assert pictures.find(USERS, 1, HASH) is None


@pytest.mark.asyncio
async def test_a_picture_that_will_not_download_is_left_for_a_day(tmp_path):

    cdn = FakeCdn(broken={"gone"})
    pictures = store(tmp_path, cdn)
    wanted = {
        "1": player_picture("https://got-global-avatar.akamaized.net/avatar/gone.png"),
        "2": player_picture("https://got-global-avatar.akamaized.net/avatar/text.png"),
    }

    assert await pictures.mirror(PLAYERS, wanted, complete=True) == 0
    assert await pictures.mirror(PLAYERS, wanted, complete=True) == 0
    assert len(cdn.asked) == 2 and files(tmp_path) == []


@pytest.mark.asyncio
async def test_only_safe_names_and_known_hosts_reach_the_disk(tmp_path):

    cdn = FakeCdn()
    pictures = store(tmp_path, cdn)
    await pictures.mirror(USERS, {"../x": ("a" * 32, "https://cdn.discordapp.com/x"), 5: user_picture(5, "../../etc")}, complete=False)
    await pictures.mirror(PLAYERS, {"7": player_picture("https://evil.example/a.png")}, complete=False)

    assert cdn.asked == [] and files(tmp_path) == []
    assert pictures.find(USERS, "..", "x") is None


@pytest.mark.asyncio
async def test_the_bot_downloads_avatars_and_icons_with_the_names(tmp_path):

    db = database()
    async with db.session() as session:
        session.add(User(id=1, username="anna", joined_at=LONG_AGO, last_seen=LONG_AGO))
    cdn = FakeCdn()
    service = DiscordDirectoryService(db, store(tmp_path, cdn))

    await service.sync_all([guild(10, "Alpha", icon=HASH)], {1: SimpleNamespace(id=1, avatar=asset(HASH))}.get)
    assert files(tmp_path) == [f"servers/10/{HASH}.png", f"users/1/{HASH}.png"]

    await service.save_avatar(SimpleNamespace(id=1, avatar=asset(OTHER_HASH)))
    await service.save_avatar(SimpleNamespace(id=404, avatar=asset(OTHER_HASH)))  # not a user of the bot
    await service.save_guild(guild(10, "Alpha", icon=None))
    assert files(tmp_path) == [f"users/1/{OTHER_HASH}.png"]
    assert all("/404/" not in url for url in cdn.asked)
    assert service._pictures.find(SERVERS, 10, HASH) is None and service._pictures.find(USERS, 1, OTHER_HASH)


@pytest.mark.asyncio
async def test_the_photo_job_brings_the_folder_up_to_date(tmp_path):

    db = SqliteDb()
    async with db.session() as session:
        session.add(User(id=1, username="anna"))
        session.add_all(
            [
                RegisteredPlayer(player_id="1", added_by_user_id=1, avatar_url=PHOTO, avatar_checked_at=datetime.now(UTC)),
                RegisteredPlayer(player_id="2", added_by_user_id=1, avatar_checked_at=datetime.now(UTC)),
            ]
        )
    (tmp_path / "players" / "2").mkdir(parents=True)
    (tmp_path / "players" / "2" / "old.png").write_bytes(PNG)
    cdn = FakeCdn()

    await PlayerAvatarService(db, FakeDataApi({}), store(tmp_path, cdn), pause_seconds=0).run()

    assert files(tmp_path) == [f"players/1/{photo_version(PHOTO)}.png"]
    assert cdn.asked == [PHOTO]


@pytest.mark.asyncio
async def test_players_opened_on_the_site_are_checked_and_downloaded_first(tmp_path):
    db = SqliteDb()
    now = datetime.now(UTC)
    async with db.session() as session:
        session.add(User(id=1, username="anna"))
        session.add_all(
            [
                RegisteredPlayer(player_id="1", added_by_user_id=1, avatar_wanted_at=now, updated_at=LONG_AGO),
                # Never checked, but nobody opened it: left for the regular run.
                RegisteredPlayer(player_id="2", added_by_user_id=1),
            ]
        )
    api = FakeDataApi({"fid:1": {"success": True, "status_code": 200, "data": {"avatar_url": PHOTO}}})
    cdn = FakeCdn()

    assert await PlayerAvatarService(db, api, store(tmp_path, cdn), pause_seconds=0).refresh_wanted() == 1

    assert api.asked == ["fid:1"]
    assert files(tmp_path) == [f"players/1/{photo_version(PHOTO)}.png"]
    players = {row.player_id: row for row in await rows(db, RegisteredPlayer)}
    assert players["1"].avatar_wanted_at is None and players["1"].avatar_url == PHOTO
    assert players["1"].updated_at.replace(tzinfo=UTC) == LONG_AGO
    assert players["2"].avatar_checked_at is None


@pytest.mark.asyncio
async def test_a_photo_from_player_is_saved_at_once(tmp_path):
    cdn = FakeCdn()
    service = PlayerAvatarService(SqliteDb(), None, store(tmp_path, cdn), pause_seconds=0)

    await service.save_photo("5", PHOTO)
    assert files(tmp_path) == [f"players/5/{photo_version(PHOTO)}.png"]
    await service.save_photo("5", None)  # not looked at: nothing changes
    assert len(files(tmp_path)) == 1
    await service.save_photo("5", "")  # no photo any more
    assert files(tmp_path) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [{"11": EMPTY_PROFILE}, {}], ids=["empty", "missing"])
async def test_an_empty_profile_does_not_take_a_players_photo_away(tmp_path, answer):
    db = SqliteDb()
    async with db.session() as session:
        session.add(User(id=1, username="anna"))
        session.add(RegisteredPlayer(player_id="1", player_uid="11", added_by_user_id=1, avatar_url=PHOTO))
    pictures = store(tmp_path, FakeCdn())
    await pictures.save(PLAYERS, "1", player_picture(PHOTO))
    api = FakeDataApi({"uids": answer})

    assert await PlayerAvatarService(db, api, pictures, pause_seconds=0).refresh_batch() == 1

    [player] = await rows(db, RegisteredPlayer)
    assert player.avatar_url == PHOTO and files(tmp_path) == [f"players/1/{photo_version(PHOTO)}.png"]
    # Asked about again in an hour, not in a week.
    due = player.avatar_checked_at.replace(tzinfo=UTC) + timedelta(days=7) - datetime.now(UTC)
    assert timedelta(minutes=50) < due <= timedelta(hours=1)


@pytest.mark.asyncio
async def test_pictures_are_asked_for_again_soon_after_the_server_was_unreachable(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("services.picture_store.time.monotonic", lambda: clock[0])
    answers = ["down", "busy", "up"]

    def cdn(request):
        answer = answers.pop(0)
        if answer == "down":
            raise httpx.ConnectError("no network", request=request)
        return httpx.Response(503 if answer == "busy" else 200, content=PNG, headers={"content-type": "image/png"})

    pictures = store(tmp_path, cdn)
    wanted = {"1": player_picture(PHOTO)}

    assert await pictures.mirror(PLAYERS, wanted, complete=True) == 0
    assert await pictures.mirror(PLAYERS, wanted, complete=True) == 0
    assert answers == ["busy", "up"]  # not at once
    clock[0] += 601
    assert await pictures.mirror(PLAYERS, wanted, complete=True) == 0
    clock[0] += 601
    assert await pictures.mirror(PLAYERS, wanted, complete=True) == 1


@pytest.mark.asyncio
async def test_a_huge_picture_is_not_read_to_its_end(tmp_path):
    read = []

    async def endless():
        for index in range(100):
            read.append(index)
            yield b"x" * 1024 * 1024

    pictures = store(
        tmp_path, lambda _: httpx.Response(200, content=endless(), headers={"content-type": "image/png"})
    )

    assert await pictures.mirror(PLAYERS, {"1": player_picture(PHOTO)}, complete=True) == 0
    assert len(read) == 3 and files(tmp_path) == []
