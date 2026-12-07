"""Server and channel names, and pictures served from the folder the bot fills."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, update

from api import images
from api.access import Access
from api.app import create_app
from db.models import DiscordChannel, DiscordGuild, DiscordMember, RegisteredPlayer, User
from services.picture_store import photo_version
from tests.test_api import (
    ANNA,
    ANNOUNCE_CHANNEL,
    AUTH,
    BORYS,
    FKA_SERVER,
    FROM_SITE,
    NOBODY,
    SITE,
    database,
    get,
    seed,
)

ANNA_AVATAR = "0123456789abcdef0123456789abcdef"
FKA_ICON = "a_fedcba9876543210fedcba9876543210"
NEW_SERVER, LEFT_SERVER = 900000000000000003, 900000000000000004
PHOTO = "https://got-global-avatar.akamaized.net/avatar/2026/03/25/1qAkl0_1774421068.png"
PNG = b"\x89PNG\r\n\x1a\n picture"
JPEG = b"\xff\xd8\xff jpeg"


async def seed_names(db) -> None:
    async with db.session() as session:
        session.add_all(
            [
                DiscordGuild(guild_id=FKA_SERVER, name="FKA Kingdom", icon_hash=FKA_ICON, member_count=120),
                DiscordGuild(guild_id=NEW_SERVER, name="New Place", member_count=4),
                DiscordGuild(guild_id=LEFT_SERVER, name="Gone Server", bot_present=False),
                # Borys is a member of the server Anna's two accounts belong to.
                DiscordMember(guild_id=FKA_SERVER, user_id=BORYS, is_manager=False),
                DiscordChannel(channel_id=555, guild_id=FKA_SERVER, name="gift-codes", kind="text", position=2),
                DiscordChannel(channel_id=42, guild_id=FKA_SERVER, name="reminders", kind="text", position=1),
                DiscordChannel(channel_id=7, guild_id=FKA_SERVER, name="Info", kind="category", position=0),
                DiscordChannel(
                    channel_id=ANNOUNCE_CHANNEL, guild_id=NEW_SERVER, name="announcements", kind="news", position=0
                ),
            ]
        )
        await session.execute(update(User).where(User.id == ANNA).values(avatar_hash=ANNA_AVATAR))
        await session.execute(
            update(RegisteredPlayer).where(RegisteredPlayer.player_id == "1001").values(avatar_url=PHOTO)
        )
        # A stored address on another host is never downloaded, so it gets no picture address.
        await session.execute(
            update(RegisteredPlayer)
            .where(RegisteredPlayer.player_id == "1003")
            .values(avatar_url="https://evil.example/x.png")
        )


def fill(root) -> None:
    """The folder as the bot leaves it."""
    for relative, content in {
        f"users/{ANNA}/{ANNA_AVATAR}.png": PNG,
        f"servers/{FKA_SERVER}/{FKA_ICON}.png": PNG,
        f"players/1001/{photo_version(PHOTO)}.jpg": JPEG,
    }.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


@pytest_asyncio.fixture
async def db():
    db = database()
    await seed(db)
    await seed_names(db)
    return db


@pytest.fixture
def folder(tmp_path):
    fill(tmp_path)
    return tmp_path


def browser(db, folder, who):
    app = create_app(
        db=db, auth=AUTH, site_dir=None, pictures=images.PictureFiles(folder), access=Access(ttl_seconds=0)
    )
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=SITE)
    client.cookies.set(AUTH.session_cookie, AUTH.issue_session(AUTH.user(who, "someone")))
    return client


@pytest_asyncio.fixture
async def api(db, folder):
    async with browser(db, folder, ANNA) as client:
        yield client


@pytest_asyncio.fixture
async def as_user(db, folder):
    async with browser(db, folder, BORYS) as client:
        yield client


@pytest.mark.asyncio
async def test_servers_carry_their_discord_names_and_icons(api):
    servers = {server["id"]: server for server in await get(api, "/servers")}

    fka = servers[str(FKA_SERVER)]
    assert (fka["name"], fka["botPresent"], fka["memberCount"]) == ("FKA Kingdom", True, 120)
    assert fka["icon"] == f"/api/servers/{FKA_SERVER}/icon?v={FKA_ICON}"
    # A server the bot is in is listed even before any setting or command.
    assert servers[str(NEW_SERVER)]["name"] == "New Place" and servers[str(NEW_SERVER)]["icon"] is None
    # A server the bot left is not, and one never named has no name.
    assert str(LEFT_SERVER) not in servers
    assert [s["name"] for s in servers.values() if s["name"] is None] == [None]


@pytest.mark.asyncio
async def test_server_page_lists_its_channels(api):
    detail = await get(api, f"/servers/{FKA_SERVER}")

    assert [(c["name"], c["kind"]) for c in detail["channels"]] == [
        ("Info", "category"),
        ("reminders", "text"),
        ("gift-codes", "text"),
    ]
    assert detail["channels"][2]["id"] == "555"


@pytest.mark.asyncio
async def test_channels_are_named_where_they_are_mentioned(api):
    reminders = await get(api, "/reminders")
    assert {reminder["channelName"] for reminder in reminders} == {"reminders"}

    code = await get(api, "/codes/FRESH2026")
    assert code["announcements"][0]["channelName"] == "announcements"
    assert code["announcements"][0]["guildId"] == str(NEW_SERVER)

    # The translation's channel was never saved: no name.
    assert [entry["channelName"] for entry in await get(api, "/translations")] == [None]


@pytest.mark.asyncio
async def test_search_finds_a_server_by_its_name(api):
    found = (await get(api, "/search", q="kingdom"))["guilds"]
    assert found == [{"id": str(FKA_SERVER), "kingdomId": 830, "name": "FKA Kingdom"}]


@pytest.mark.asyncio
async def test_rows_carry_the_sites_own_picture_addresses(api, as_user):
    users = {user["username"]: user for user in await get(api, "/users")}
    assert users["anna"]["avatar"] == f"/api/users/{ANNA}/avatar?v={ANNA_AVATAR}"
    assert users["borys"]["avatar"] is None

    players = {player["playerId"]: player for player in (await get(as_user, f"/servers/{FKA_SERVER}/players"))["rows"]}
    assert players["1001"]["avatar"].startswith("/api/players/1001/photo?v=")
    assert players["1002"]["avatar"] is None
    # A photo on another host gets no address: the site would not fetch it.
    everyone = {player["playerId"]: player for player in (await get(api, "/players"))["rows"]}
    assert everyone["1003"]["avatar"] is None
    # The owner is told who added an account, with their picture.
    assert everyone["1001"]["addedByAvatar"] == f"/api/users/{ANNA}/avatar?v={ANNA_AVATAR}"
    assert players["1001"]["addedByAvatar"] is None  # a member is not


@pytest.mark.asyncio
async def test_pictures_are_served_from_the_folder_by_their_address(api):
    users = {user["username"]: user for user in await get(api, "/users")}
    avatar = await api.get(users["anna"]["avatar"])

    assert avatar.status_code == 200 and avatar.content == PNG
    assert avatar.headers["content-type"] == "image/png"
    assert avatar.headers["cache-control"] == images.BROWSER_CACHE
    assert "img-src 'self' data:" in avatar.headers["content-security-policy"]

    servers = {server["id"]: server for server in await get(api, "/servers")}
    icon = await api.get(servers[str(FKA_SERVER)]["icon"])
    assert icon.status_code == 200 and icon.content == PNG


@pytest.mark.asyncio
async def test_a_player_photo_is_for_whoever_sees_the_player(as_user, db, folder):
    players = {player["playerId"]: player for player in (await get(as_user, f"/servers/{FKA_SERVER}/players"))["rows"]}
    photo = await as_user.get(players["1001"]["avatar"])

    assert photo.status_code == 200 and photo.content == JPEG
    assert photo.headers["content-type"] == "image/jpeg"
    # Someone signed in who is in no server with that account gets what a missing picture gets.
    async with browser(db, folder, NOBODY) as outsider:
        refused = await outsider.get(players["1001"]["avatar"])
    assert (refused.status_code, refused.json()) == (404, {"error": "Not found"})
    assert refused.headers["cache-control"] == "no-store"


class CountingReads:
    """The database, counting the reads begun on it."""

    def __init__(self, db):
        self._db, self.reads = db, 0

    def __getattr__(self, name):
        return getattr(self._db, name)

    @asynccontextmanager
    async def read_session(self):
        self.reads += 1
        await asyncio.sleep(0.01)  # a database far away: requests arrive while it answers
        async with self._db.read_session() as session:
            yield session


@pytest.mark.asyncio
async def test_a_page_of_photos_costs_one_read_not_one_each(db, folder):
    """A page asks for dozens of photos at once; the cloud database answers each read in a
    tenth of a second, so one read each held pictures back for seconds."""
    counting = CountingReads(db)
    app = create_app(
        db=counting, auth=AUTH, site_dir=None, pictures=images.PictureFiles(folder), access=Access(ttl_seconds=30)
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=SITE) as client:
        client.cookies.set(AUTH.session_cookie, AUTH.issue_session(AUTH.user(BORYS, "someone")))
        photo = f"/api/players/1001/photo?v={photo_version(PHOTO)}"
        answers = await asyncio.gather(*[client.get(photo) for _ in range(30)])
        assert {answer.status_code for answer in answers} == {200}
        assert counting.reads == 2  # the visitor's servers, then whose pictures they may have
        # The next page within the half minute reads nothing.
        assert (await client.get(photo)).status_code == 200
        assert (await client.get(f"/api/users/{ANNA}/avatar?v={ANNA_AVATAR}")).status_code == 404
        assert counting.reads == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        f"/api/users/{ANNA}/avatar",  # no version
        f"/api/users/{ANNA}/avatar?v=ffffffffffffffffffffffffffffffff",  # an old or unknown version
        f"/api/users/{BORYS}/avatar?v={ANNA_AVATAR}",
        f"/api/users/{ANNA}/avatar?v=../../servers",
        "/api/users/abc/avatar?v=x",
        "/api/players/1002/photo?v=abc",
        "/api/players/..%2F..%2Fusers/photo?v=x",
        f"/api/servers/{NEW_SERVER}/icon?v={FKA_ICON}",
    ],
)
async def test_no_file_is_a_404_that_is_not_cached(api, path):
    response = await api.get(path)
    assert response.status_code == 404, path
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_discord_pictures_follow_the_roles(as_user, db, folder):
    avatar, icon = f"/api/users/{ANNA}/avatar?v={ANNA_AVATAR}", f"/api/servers/{FKA_SERVER}/icon?v={FKA_ICON}"

    # A member sees their server's icon, and nobody's avatar but their own.
    assert (await as_user.get(icon)).status_code == 200
    assert (await as_user.get(avatar)).status_code == 404
    # A manager also sees who added an account in the server they manage.
    async with db.session() as session:
        (await session.execute(select(DiscordMember))).scalar_one().is_manager = True
    assert (await as_user.get(avatar)).status_code == 200
    assert (await as_user.get(f"/api/users/{NOBODY}/avatar?v={ANNA_AVATAR}")).status_code == 404  # added nothing here
    # Outside the server: neither.
    async with browser(db, folder, NOBODY) as outsider:
        assert [(await outsider.get(path)).status_code for path in (avatar, icon)] == [404, 404]
    # Anyone gets their own avatar.
    async with browser(db, folder, ANNA) as anna:
        assert (await anna.get(avatar)).status_code == 200


async def wanted(db, player_id):
    async with db.session() as session:
        row = (
            await session.execute(
                select(RegisteredPlayer.avatar_wanted_at, RegisteredPlayer.updated_at).where(
                    RegisteredPlayer.player_id == player_id
                )
            )
        ).one()
    return row


@pytest.mark.asyncio
async def test_opening_a_player_queues_a_photo_check_at_most_once_a_day(as_user, db):
    before = await wanted(db, "1001")
    first = await as_user.post("/api/players/1001/photo-check", headers=FROM_SITE)
    again = await as_user.post("/api/players/1001/photo-check", headers=FROM_SITE)

    assert (first.status_code, first.json()) == (200, {"queued": True})
    assert again.json() == {"queued": True}
    after = await wanted(db, "1001")
    assert after.avatar_wanted_at is not None
    assert after.updated_at == before.updated_at  # not a change of the profile

    # Checked an hour ago: not asked again today.
    async with db.session() as session:
        await session.execute(
            update(RegisteredPlayer)
            .where(RegisteredPlayer.player_id == "1002")
            .values(avatar_checked_at=datetime.now(timezone.utc) - timedelta(hours=1))
        )
    recent = await as_user.post("/api/players/1002/photo-check", headers=FROM_SITE)
    assert recent.json() == {"queued": False}
    assert (await wanted(db, "1002")).avatar_wanted_at is None

    assert (await as_user.post("/api/players/nobody/photo-check", headers=FROM_SITE)).status_code == 404


@pytest.mark.asyncio
async def test_a_photo_check_is_for_whoever_sees_the_player(db, folder):
    async with browser(db, folder, NOBODY) as outsider:
        refused = await outsider.post("/api/players/1001/photo-check", headers=FROM_SITE)

    assert (refused.status_code, refused.json()) == (404, {"error": "Not found"})
    assert (await wanted(db, "1001")).avatar_wanted_at is None


@pytest.mark.asyncio
async def test_a_photo_check_needs_sign_in_and_the_site_itself(db, folder, as_user):
    assert (await as_user.post("/api/players/1001/photo-check")).status_code == 403  # no Origin: another site
    app = create_app(db=db, auth=AUTH, site_dir=None, pictures=images.PictureFiles(folder))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=SITE) as signed_out:
        assert (await signed_out.post("/api/players/1001/photo-check", headers=FROM_SITE)).status_code == 401
    assert (await wanted(db, "1001")).avatar_wanted_at is None
