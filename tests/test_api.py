"""What the web API answers an owner, over a small database with known contents.

The addresses here cover every server at once and are for owners (the bot's operators)
only. What the people of one server get is in ``tests/test_api_servers.py``.
"""

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, UTC

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import event

from api.access import Access
from api.app import create_app
from api.auth import AuthSettings, DiscordAuth
from db.models import (
    CommandUsageDaily,
    DiscordChannel,
    GiftCode,
    GiftCodeAnnouncement,
    GiftCodeRedemption,
    GuildConfiguration,
    RegisteredPlayer,
    ScheduledReminder,
    TranslationLog,
    User,
)
from tests.sqlite_helpers import SqliteDb

NOW = datetime.now(UTC)
TODAY = NOW.date()
ANNA, BORYS, NOBODY = 111111111111111111, 222222222222222222, 333333333333333333
FKA_SERVER, QUIET_SERVER = 900000000000000001, 900000000000000002
ANNOUNCE_CHANNEL, ANNOUNCE_MESSAGE = 555000000000000001, 777000000000000001


def ago(**delta) -> datetime:
    return NOW - timedelta(**delta)


SITE = "https://kingshot.test"
AUTH = DiscordAuth(
    AuthSettings(client_id="1", client_secret="secret", public_url=SITE, admin_ids=frozenset({ANNA}))
)
# What a page of the site sends with a change.
FROM_SITE = {"Origin": SITE}


def client(db, who: int | None, *, site_dir=None) -> httpx.AsyncClient:
    """A browser on the site: signed in as ``who`` (Anna is the owner), or not at all."""
    app = create_app(db=db, auth=AUTH, site_dir=site_dir, access=Access(ttl_seconds=0))
    browser = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=SITE)
    if who is not None:
        browser.cookies.set(AUTH.session_cookie, AUTH.issue_session(AUTH.user(who, "someone")))
    return browser


def redemption(code, player, *, user=ANNA, ok=True, error=None, message=None, when=None, guild=FKA_SERVER):
    return GiftCodeRedemption(
        user_id=user,
        guild_id=guild,
        player_id=player,
        gift_code=code,
        success=ok,
        error_code=error,
        response_message=message,
        created_at=when or ago(hours=1),
    )


def database() -> SqliteDb:
    db = SqliteDb()
    # The shared helper leaves out the tables only the site reads in tests.
    ScheduledReminder.__table__.create(db.engine)
    GuildConfiguration.__table__.create(db.engine)
    DiscordChannel.__table__.create(db.engine)
    return db


async def seed(db: SqliteDb) -> None:
    async with db.session() as session:
        session.add_all(
            [
                User(id=ANNA, username="anna", display_name="Anna K", joined_at=ago(days=90), last_seen=ago(hours=2)),
                User(id=BORYS, username="borys", display_name=None, joined_at=ago(days=60), last_seen=ago(days=20)),
                User(id=NOBODY, username="quiet_one", joined_at=ago(days=5), last_seen=ago(days=3)),
                RegisteredPlayer(
                    player_id="1001", player_uid="uid-1", player_name="Dragon", kingdom="830", castle_level="30",
                    enabled=True, added_by_user_id=ANNA, added_in_guild_id=FKA_SERVER,
                    created_at=ago(days=10), updated_at=ago(days=1),
                ),
                RegisteredPlayer(
                    player_id="1002", player_name="dragonfly", kingdom="830", enabled=False,
                    added_by_user_id=ANNA, added_in_guild_id=FKA_SERVER, created_at=ago(days=9), updated_at=ago(days=2),
                ),
                RegisteredPlayer(
                    player_id="1003", player_name="Zed 100%", kingdom="831", enabled=True,
                    added_by_user_id=BORYS, added_in_guild_id=QUIET_SERVER, created_at=ago(days=8), updated_at=ago(days=3),
                ),
                # Added before accounts belonged to servers: it has none.
                RegisteredPlayer(
                    player_id="1004", player_name=None, kingdom=None, enabled=True,
                    added_by_user_id=BORYS, created_at=ago(days=7), updated_at=ago(days=4),
                ),
                GiftCode(
                    id=1, code="FRESH2026", created_at_api=ago(days=1), discovered_at=ago(days=1),
                    expires_at=ago(days=-5), auto_redeem_status="pending",
                ),
                GiftCode(
                    id=2, code="OLDCODE", created_at_api=ago(days=50), discovered_at=ago(days=50),
                    expires_at=ago(days=40), auto_redeem_status="completed", auto_redeem_completed_at=ago(days=49),
                ),
                redemption("FRESH2026", "1001"),
                redemption("FRESH2026", "1002", ok=False, error="40007", message="TIME ERROR."),
                redemption("FRESH2026", "1003", user=BORYS, ok=False, error="40007", message="TIME ERROR."),
                redemption("FRESH2026", "1003", user=BORYS, ok=False, error="40014", message="CDK NOT FOUND."),
                redemption("FRESH2026", "1001", when=ago(days=2), guild=None),
                redemption("OLDCODE", "1001", when=ago(days=45)),
                GiftCodeAnnouncement(
                    gift_code="FRESH2026", channel_id=ANNOUNCE_CHANNEL, message_id=ANNOUNCE_MESSAGE, created_at=ago(days=1)
                ),
                CommandUsageDaily(usage_date=TODAY, guild_id=FKA_SERVER, command_name="gift", uses=7),
                CommandUsageDaily(usage_date=TODAY - timedelta(days=3), guild_id=FKA_SERVER, command_name="scout", uses=2),
                CommandUsageDaily(usage_date=TODAY - timedelta(days=60), guild_id=FKA_SERVER, command_name="gift", uses=40),
                CommandUsageDaily(usage_date=TODAY, guild_id=QUIET_SERVER, command_name="help", uses=1),
                CommandUsageDaily(usage_date=TODAY, guild_id=0, command_name="help", uses=99),
                GuildConfiguration(
                    guild_id=FKA_SERVER, kingdom_id=830, time_zone="Europe/Kyiv", translation_languages="en,uk",
                    use_random_replies=True, gift_code_channel_id=555, created_at=ago(days=80), updated_at=ago(days=1),
                ),
                ScheduledReminder(
                    guild_id=FKA_SERVER, channel_id=42, reminder_time=ago(days=-1), role_names_json='["R4", "R5"]',
                    message="Bear trap", repeat_every_days=2, is_active=True, created_by_user_id=ANNA,
                    last_error="Missing Access", created_at=ago(days=6),
                ),
                ScheduledReminder(
                    guild_id=FKA_SERVER, channel_id=42, reminder_time=ago(days=-2), role_names_json="not json",
                    message="Old one", is_active=False, created_at=ago(days=30),
                ),
                TranslationLog(
                    user_id=ANNA, guild_id=QUIET_SERVER, channel_id=9, source_language="uk", target_language="en",
                    original_text="Привіт", translated_text="Hello", translation_type="auto", created_at=ago(hours=3),
                ),
            ]
        )


@pytest_asyncio.fixture
async def db():
    db = database()
    await seed(db)
    return db


@pytest_asyncio.fixture
async def api(db):
    """The site as the owner sees it."""
    async with client(db, ANNA) as browser:
        yield browser


@pytest_asyncio.fixture
async def as_user(db):
    """The site as any other signed-in Discord account gets it."""
    async with client(db, BORYS) as browser:
        yield browser


async def get(browser: httpx.AsyncClient, path: str, **params):
    response = await browser.get(f"/api{path}", params=params)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_overview_counts_what_is_in_the_database(api):
    overview = await get(api, "/overview")

    assert overview["totals"] == {
        "users": 3,
        "usersActive7d": 2,
        "guilds": 1,
        "players": 4,
        "playersEnabled": 3,
        "codes": 2,
        "codesActive": 1,
        "codesPending": 1,
        "remindersActive": 1,
        "remindersFailing": 1,
        "translations": 1,
        # Accounts per code, not attempts: Dragon's two successes and Zed's two failures count once each.
        "redemptions30d": 3,
        "redemptionsOk30d": 1,
        "redemptionsAlready30d": 0,
    }
    by_day = {entry["day"]: (entry["ok"], entry["failed"]) for entry in overview["redemptionsByDay"]}
    # An account counts on the day of its last attempt: Dragon's earlier success is not counted again.
    assert ago(days=2).date().isoformat() not in by_day
    assert sum(ok for ok, _ in by_day.values()) == 1 and sum(failed for _, failed in by_day.values()) == 2
    # Direct messages count as use of the bot; the 60-day-old run is outside the window.
    assert overview["commands"] == [
        {"command": "help", "uses": 100},
        {"command": "gift", "uses": 7},
        {"command": "scout", "uses": 2},
    ]
    assert [code["code"] for code in overview["recentCodes"]] == ["FRESH2026", "OLDCODE"]
    assert [reminder["message"] for reminder in overview["failingReminders"]] == ["Bear trap"]
    assert [user["username"] for user in overview["recentUsers"]] == ["anna", "quiet_one", "borys"]


@pytest.mark.asyncio
async def test_ids_are_strings_and_times_carry_their_zone(api):
    anna = (await get(api, "/users"))[0]

    assert anna["id"] == str(ANNA)
    assert anna["displayName"] == "Anna K"
    assert datetime.fromisoformat(anna["lastSeen"]).utcoffset() == timedelta(0)
    assert (anna["players"], anna["translations"], anna["redemptions"]) == (2, 1, 4)


@pytest.mark.asyncio
async def test_user_page_lists_their_players_translations_and_servers(api):
    detail = await get(api, f"/users/{ANNA}")

    assert [player["playerId"] for player in detail["players"]] == ["1002", "1001"]
    assert detail["players"][0]["addedByName"] == "Anna K"
    assert [entry["original"] for entry in detail["translations"]] == ["Привіт"]
    assert (detail["redemptionsOk"], detail["redemptionsAlready"], detail["redemptionsFailed"]) == (2, 0, 1)
    assert detail["guildIds"] == [str(FKA_SERVER), str(QUIET_SERVER)]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/users/1", "/users/abc", "/users/99999999999999999999", "/users/١٢٣", "/servers/5",
                                  "/players/nope", "/codes/NOPE", "/nothing/here"])
async def test_what_does_not_exist_is_a_json_404(api, path):
    response = await api.get(f"/api{path}")

    assert response.status_code == 404
    assert response.json() == {"error": "Not found"}


@pytest.mark.asyncio
async def test_players_can_be_filtered_sorted_and_paged(api):
    everyone = await get(api, "/players")
    assert everyone["total"] == 4
    assert [row["playerId"] for row in everyone["rows"]] == ["1004", "1003", "1002", "1001"]
    assert everyone["kingdoms"] == [{"kingdom": "830", "players": 2}, {"kingdom": "831", "players": 1}]
    # How many accounts each server has, and how many belong to none.
    assert everyone["servers"] == [
        {"id": str(FKA_SERVER), "name": None, "players": 2},
        {"id": None, "name": None, "players": 1},
        {"id": str(QUIET_SERVER), "name": None, "players": 1},
    ]
    assert [row["playerId"] for row in (await get(api, "/players", server=str(FKA_SERVER)))["rows"]] == ["1002", "1001"]
    assert [row["playerId"] for row in (await get(api, "/players", server="none"))["rows"]] == ["1004"]
    assert (await get(api, "/players", server="nonsense"))["total"] == 4

    by_name = await get(api, "/players", sort="name")
    assert [row["name"] for row in by_name["rows"]] == ["Dragon", "dragonfly", "Zed 100%", None]

    page = await get(api, "/players", sort="name", limit=2, offset=1)
    assert page["total"] == 4 and [row["name"] for row in page["rows"]] == ["dragonfly", "Zed 100%"]

    assert [row["playerId"] for row in (await get(api, "/players", q="DRAGON"))["rows"]] == ["1002", "1001"]
    assert [row["playerId"] for row in (await get(api, "/players", q="borys"))["rows"]] == ["1004", "1003"]
    assert [row["playerId"] for row in (await get(api, "/players", kingdom="830", state="off"))["rows"]] == ["1002"]
    assert (await get(api, "/players", state="on"))["total"] == 3
    # A percent sign is looked for as written, not as "anything".
    assert [row["playerId"] for row in (await get(api, "/players", q="%"))["rows"]] == ["1003"]
    assert (await get(api, "/players", limit=100000))["total"] == 4


@pytest.mark.asyncio
async def test_player_page_shows_their_redemptions(api):
    detail = await get(api, "/players/1001")

    assert detail["player"]["name"] == "Dragon" and detail["player"]["castleLevel"] == "30"
    assert (detail["player"]["serverId"], detail["player"]["mine"], detail["player"]["canManage"]) == (
        str(FKA_SERVER), True, True,
    )
    # Codes, not attempts: FRESH2026 twice and OLDCODE once.
    assert (detail["ok"], detail["already"], detail["failed"]) == (2, 0, 0)
    assert [entry["code"] for entry in detail["redemptions"]] == ["FRESH2026", "FRESH2026", "OLDCODE"]
    assert detail["redemptions"][1]["guildId"] is None


@pytest.mark.asyncio
async def test_codes_carry_their_redemption_counts(api):
    fresh, old = await get(api, "/codes")

    assert (fresh["code"], fresh["status"], fresh["ok"], fresh["failed"], fresh["players"]) == (
        "FRESH2026", "pending", 1, 2, 3,
    )
    assert (fresh["already"], fresh["attempts"]) == (0, 5)
    assert (old["code"], old["status"], old["ok"], old["failed"], old["players"]) == ("OLDCODE", "completed", 1, 0, 1)
    assert old["completedAt"] is not None and fresh["completedAt"] is None


@pytest.mark.asyncio
async def test_code_page_groups_failures_by_reason(api):
    detail = await get(api, "/codes/FRESH2026")

    assert detail["errors"] == [
        {"errorCode": "40007", "count": 2, "sample": "TIME ERROR."},
        {"errorCode": "40014", "count": 1, "sample": "CDK NOT FOUND."},
    ]
    assert [(entry["channelId"], entry["messageId"]) for entry in detail["announcements"]] == [
        (str(ANNOUNCE_CHANNEL), str(ANNOUNCE_MESSAGE))
    ]


@pytest.mark.asyncio
async def test_redemptions_can_be_filtered(api):
    everything = await get(api, "/redemptions")
    assert everything["total"] == 6
    assert everything["rows"][-1]["code"] == "OLDCODE"
    assert everything["errorCodes"] == [{"errorCode": "40007", "count": 2}, {"errorCode": "40014", "count": 1}]

    assert (await get(api, "/redemptions", code="OLDCODE"))["total"] == 1
    assert (await get(api, "/redemptions", result="ok"))["total"] == 3
    assert (await get(api, "/redemptions", result="failed", error="40014"))["total"] == 1
    assert (await get(api, "/redemptions", player="1003"))["total"] == 2
    by_name = await get(api, "/redemptions", player="dragonf")
    assert [(row["playerId"], row["playerName"]) for row in by_name["rows"]] == [("1002", "dragonfly")]
    page = await get(api, "/redemptions", limit=2, offset=4)
    assert page["total"] == 6 and len(page["rows"]) == 2


@pytest.mark.asyncio
async def test_reminders_list_active_first_with_their_roles(api):
    active, stopped = await get(api, "/reminders")

    assert (active["message"], active["roles"], active["repeatEveryDays"]) == ("Bear trap", ["R4", "R5"], 2)
    assert (active["createdByName"], active["lastError"], active["guildId"]) == (
        "Anna K", "Missing Access", str(FKA_SERVER),
    )
    # Saved without targets: the bot has always read that as @everyone.
    assert (stopped["message"], stopped["roles"], stopped["isActive"]) == ("Old one", ["everyone"], False)


@pytest.mark.asyncio
async def test_translations_name_who_asked(api):
    (entry,) = await get(api, "/translations")

    assert (entry["userName"], entry["original"], entry["translated"], entry["type"]) == (
        "Anna K", "Привіт", "Hello", "auto",
    )


@pytest.mark.asyncio
async def test_servers_are_known_by_settings_or_by_use(api):
    fka, quiet = await get(api, "/servers")

    assert (fka["id"], fka["configured"], fka["kingdomId"], fka["timeZone"]) == (
        str(FKA_SERVER), True, 830, "Europe/Kyiv",
    )
    assert (fka["uses30d"], fka["usesTotal"], fka["lastUsedOn"]) == (9, 49, TODAY.isoformat())
    # The roster is the accounts added in the server, whatever kingdom it follows.
    assert (fka["rosterPlayers"], fka["reminders"], fka["useRandomReplies"]) == (2, 1, True)
    assert quiet["rosterPlayers"] == 1
    # Seen only through a command: no settings, and direct messages are not a server.
    assert (quiet["id"], quiet["configured"], quiet["kingdomId"], quiet["uses30d"]) == (
        str(QUIET_SERVER), False, None, 1,
    )


@pytest.mark.asyncio
async def test_server_page_shows_commands_days_and_reminders(api):
    detail = await get(api, f"/servers/{FKA_SERVER}")

    assert detail["guild"]["kingdomId"] == 830
    assert detail["commands"] == [{"command": "gift", "uses": 47}, {"command": "scout", "uses": 2}]
    assert detail["usageByDay"] == [
        {"day": (TODAY - timedelta(days=3)).isoformat(), "uses": 2},
        {"day": TODAY.isoformat(), "uses": 7},
    ]
    assert [reminder["message"] for reminder in detail["reminders"]] == ["Bear trap", "Old one"]
    assert detail["translations"] == 0
    assert (await get(api, f"/servers/{QUIET_SERVER}"))["translations"] == 1


@pytest.mark.asyncio
async def test_search_finds_people_players_codes_and_servers(api):
    by_name = await get(api, "/search", q="dragon")
    # The exact name comes before a name that only starts with the words typed.
    assert [player["name"] for player in by_name["players"]] == ["Dragon", "dragonfly"]
    assert by_name["users"] == [] and by_name["guilds"] == []

    assert [user["username"] for user in (await get(api, "/search", q="ANN"))["users"]] == ["anna"]
    assert [user["id"] for user in (await get(api, "/search", q=str(BORYS)))["users"]] == [str(BORYS)]
    assert (await get(api, "/search", q="fresh"))["codes"] == [{"code": "FRESH2026"}]
    assert (await get(api, "/search", q="830"))["guilds"] == [{"id": str(FKA_SERVER), "kingdomId": 830, "name": None}]
    assert [player["playerId"] for player in (await get(api, "/search", q="1003"))["players"]] == ["1003"]
    assert await get(api, "/search", q="d") == {"users": [], "players": [], "codes": [], "guilds": []}


@pytest.mark.asyncio
async def test_answers_are_never_cached_and_unknown_changes_are_refused(api):
    answer = await api.get("/api/users")
    assert answer.headers["cache-control"] == "no-store"
    assert answer.headers["x-content-type-options"] == "nosniff"

    for method in ("POST", "PUT", "PATCH", "DELETE"):
        refused = await api.request(method, f"/api/users/{ANNA}", headers=FROM_SITE)
        assert refused.status_code == 405, method
        assert (await api.request(method, "/api/nothing", headers=FROM_SITE)).status_code == 405, method
    assert len(await get(api, "/users")) == 3


@pytest.mark.asyncio
async def test_a_database_failure_is_reported_without_details():
    class Broken:
        def read_session(self):
            from sqlalchemy.exc import OperationalError

            raise OperationalError("SELECT secret", {}, Exception("password=hunter2"))

    async with client(Broken(), ANNA) as browser:
        response = await browser.get("/api/users")

    assert response.status_code == 503
    assert response.json() == {"error": "The database did not answer. Try again in a moment."}


# --- nobody but an owner ---------------------------------------------------------------

OWNER_ONLY = [
    "/overview", "/players", "/players?q=dragon&sort=name", "/players/1001", "/players/1003", "/codes",
    "/codes/FRESH2026", "/redemptions", "/redemptions?player=1003", "/search?q=anna", "/search?q=dragon",
    "/users", f"/users/{ANNA}", f"/users/{BORYS}", "/servers", f"/servers/{FKA_SERVER}", "/reminders", "/translations",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", OWNER_ONLY)
async def test_what_covers_every_server_is_for_owners(as_user, path, db):
    response = await as_user.get(f"/api{path}")

    assert (response.status_code, response.json()) == (403, {"error": "Owners only"})
    async with client(db, None) as signed_out:
        assert (await signed_out.get(f"/api{path}")).status_code == 401


@pytest.mark.asyncio
async def test_nobody_signed_out_reads_anything(db):
    async with client(db, None) as signed_out:
        for path in ["/me", "/me/players", f"/servers/{FKA_SERVER}/players", *OWNER_ONLY]:
            assert (await signed_out.get(f"/api{path}")).status_code == 401, path


@pytest.mark.asyncio
async def test_who_added_a_player_can_be_searched_by_name(api):
    assert (await get(api, "/players", q="borys"))["total"] == 2
    theirs = (await get(api, "/players/1003"))["player"]
    assert (theirs["addedById"], theirs["addedByName"], theirs["mine"]) == (str(BORYS), "borys", False)
    redemption = (await get(api, "/redemptions", player="1003"))["rows"][0]
    assert (redemption["userId"], redemption["guildId"], redemption["playerName"]) == (
        str(BORYS), str(FKA_SERVER), "Zed 100%",
    )


# --- what an owner can change ----------------------------------------------------------


async def stored(db, model, **where):
    from sqlalchemy import select

    async with db.session() as session:
        return (await session.execute(select(model).filter_by(**where))).scalar_one()


@pytest.mark.asyncio
async def test_an_owner_switches_code_redemption_for_a_player_off_and_on(api, db):
    off = await api.patch("/api/players/1001", json={"enabled": False}, headers=FROM_SITE)

    assert off.status_code == 200
    assert (off.json()["playerId"], off.json()["enabled"], off.json()["addedByName"]) == ("1001", False, "Anna K")
    assert (await stored(db, RegisteredPlayer, player_id="1001")).enabled is False
    assert (await get(api, "/players", state="off"))["total"] == 2

    again = await api.patch("/api/players/1001", json={"enabled": False}, headers=FROM_SITE)
    on = await api.patch("/api/players/1001", json={"enabled": True}, headers=FROM_SITE)
    assert (again.json()["enabled"], on.json()["enabled"]) == (False, True)
    assert (await stored(db, RegisteredPlayer, player_id="1001")).enabled is True


@pytest.mark.asyncio
async def test_a_change_to_a_player_needs_a_player_and_a_clear_answer(api, db):
    missing = await api.patch("/api/players/9999", json={"enabled": False}, headers=FROM_SITE)
    vague = await api.patch("/api/players/1001", json={"enabled": "maybe"}, headers=FROM_SITE)
    empty = await api.patch("/api/players/1001", json={}, headers=FROM_SITE)

    assert (missing.status_code, vague.status_code, empty.status_code) == (404, 422, 422)
    assert (await stored(db, RegisteredPlayer, player_id="1001")).enabled is True


@pytest.mark.asyncio
async def test_an_owner_cancels_a_reminder_for_good(api, db):
    reminder = await stored(db, ScheduledReminder, message="Bear trap")

    cancelled = await api.post(f"/api/reminders/{reminder.id}/cancel", headers=FROM_SITE)
    again = await api.post(f"/api/reminders/{reminder.id}/cancel", headers=FROM_SITE)

    assert cancelled.status_code == 200 and again.status_code == 200
    assert (cancelled.json()["message"], cancelled.json()["isActive"], again.json()["isActive"]) == (
        "Bear trap", False, False,
    )
    ended = await stored(db, ScheduledReminder, message="Bear trap")
    # Its last error goes too: with one, the lists would say that the bot gave up on it.
    assert (ended.is_active, ended.last_error) == (False, None)
    assert (await get(api, "/overview"))["totals"]["remindersActive"] == 0
    for unknown in ("999999", "abc"):
        assert (await api.post(f"/api/reminders/{unknown}/cancel", headers=FROM_SITE)).status_code == 404


@pytest.mark.asyncio
async def test_only_an_owner_on_the_site_itself_can_change_anything_here(api, as_user, db):
    reminder = await stored(db, ScheduledReminder, message="Bear trap")
    changes = [
        ("PATCH", "/api/players/1001", {"enabled": False}),
        ("DELETE", "/api/players/1001", None),
        ("POST", "/api/players/bulk", {"action": "remove", "playerIds": ["1001"]}),
        ("POST", "/api/players/move", {"playerIds": ["1001"], "serverId": None}),
        ("POST", f"/api/reminders/{reminder.id}/cancel", None),
    ]
    for method, path, body in changes:
        as_a_user = await as_user.request(method, path, json=body, headers=FROM_SITE)
        assert (as_a_user.status_code, as_a_user.json()) == (403, {"error": "Owners only"}), path
        async with client(db, None) as signed_out:
            assert (await signed_out.request(method, path, json=body, headers=FROM_SITE)).status_code == 401, path
        # The admin's own browser, made to send the change by a page of another site.
        for origin in ({}, {"Origin": "https://evil.example"}):
            forged = await api.request(method, path, json=body, headers=origin)
            assert (forged.status_code, forged.json()) == (403, {"error": "Cross-site request refused"}), path

    kept = await stored(db, RegisteredPlayer, player_id="1001")
    assert (kept.enabled, kept.added_in_guild_id) == (True, FKA_SERVER)
    assert (await stored(db, ScheduledReminder, message="Bear trap")).is_active is True


# --- the built site --------------------------------------------------------------------


@pytest_asyncio.fixture
async def site(tmp_path):
    """The built site as a visitor who has not signed in gets it: the page holds no data."""
    built = tmp_path / "dist"
    (built / "assets").mkdir(parents=True)
    (built / "index.html").write_text("<!doctype html><title>FKA</title>")
    (built / "assets" / "app-abc123.js").write_text("console.log('fka')")
    (built / "assets" / "portrait-abc123.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBP")
    (built / "favicon.svg").write_text("<svg/>")
    (tmp_path / "secret.txt").write_text("outside the site")
    async with client(SqliteDb(), None, site_dir=built) as browser:
        yield browser


@pytest.mark.asyncio
async def test_any_page_address_gets_the_page_with_its_security_headers(site):
    for path in ("/", "/players/1001", "/codes"):
        page = await site.get(path)
        assert page.status_code == 200 and "<title>FKA</title>" in page.text, path
        # It holds no data: kept, but asked for again on every visit.
        assert page.headers["cache-control"] == "no-cache"
        assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
        assert page.headers["x-frame-options"] == "DENY"
        assert page.headers["x-robots-tag"] == "noindex, nofollow"


@pytest.mark.asyncio
async def test_built_files_are_served_and_hashed_ones_are_cached(site):
    script = await site.get("/assets/app-abc123.js")
    icon = await site.get("/favicon.svg")
    missing = await site.get("/assets/gone.js")
    no_icon = await site.get("/favicon.ico")
    head = await site.head("/players")

    assert (no_icon.status_code, head.status_code, head.text) == (404, 200, "")
    assert script.text == "console.log('fka')"
    assert script.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert icon.text == "<svg/>" and icon.headers["cache-control"] == "no-cache"
    assert missing.status_code == 404 and missing.headers["cache-control"] == "no-store"
    # Sent with nosniff, so a picture must say what it is.
    assert (await site.get("/assets/portrait-abc123.webp")).headers["content-type"] == "image/webp"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/../secret.txt", "/%2e%2e/secret.txt", "/assets/../../secret.txt", "/..%2fsecret.txt"])
async def test_files_outside_the_site_are_never_served(site, path):
    response = await site.get(path)

    assert "outside the site" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/%00", "/" + "a" * 5000, "/assets/%00.js"])
async def test_an_address_no_file_can_have_is_not_an_error(site, path):
    assert (await site.get(path)).status_code == (404 if path.endswith(".js") else 200)


@pytest.mark.asyncio
async def test_unknown_api_addresses_do_not_fall_through_to_the_page(site):
    response = await site.get("/api/nothing")

    assert response.status_code == 404
    assert response.json() == {"error": "Not found"}
    assert (await site.get("/api/players")).status_code == 401


def test_a_reminder_posted_without_a_ping_lists_no_mentions():
    from api.queries import _mentioned

    assert _mentioned('["nobody"]') == []
    assert _mentioned('["R4", "everyone"]') == ["R4", "everyone"]
    assert _mentioned("[]") == _mentioned(None) == _mentioned("broken") == ["everyone"]


@pytest.mark.asyncio
async def test_a_read_on_a_dead_connection_is_tried_once_more():
    from sqlalchemy.exc import DBAPIError

    db = database()
    await seed(db)
    tries = []

    @asynccontextmanager
    async def flaky():
        tries.append(1)
        if len(tries) == 1:
            raise DBAPIError("SELECT 1", None, ConnectionResetError("gone"), connection_invalidated=True)
        async with db.session() as session:
            yield session

    db.read_session = flaky
    # Reads outside a page's own: who the visitor is, a photo check, a cancelled reminder.
    for who, method, path in (
        (ANNA, "GET", "/api/codes"), (BORYS, "GET", "/api/me"), (ANNA, "POST", "/api/players/1001/photo-check"),
        (ANNA, "POST", "/api/reminders/999/cancel"),
    ):
        tries.clear()
        async with client(db, who) as browser:
            response = await browser.request(method, path, headers=FROM_SITE)
        assert response.status_code in (200, 404) and len(tries) >= 2, path


@pytest.mark.asyncio
async def test_a_body_no_page_sends_is_refused_unread(db):
    for body in (b"x" * 70_000, (b"x" * 1000 for _ in range(5000))):
        sent = [0]

        async def chunks(body=body, sent=sent):
            for piece in ([body] if isinstance(body, bytes) else body):
                sent[0] += len(piece)
                yield piece

        async with client(db, None) as browser:
            # Also without a Content-Length, and from someone who is not signed in.
            refused = await browser.request("PATCH", "/api/players/1001", content=chunks(), headers=FROM_SITE)
        assert refused.status_code in (401, 413) and sent[0] <= 100_000
    async with client(db, ANNA) as browser:
        fine = await browser.patch("/api/players/1001", json={"enabled": True}, headers=FROM_SITE)
        large = await browser.patch("/api/players/1001", json={"enabled": True, "x": "a" * 70_000}, headers=FROM_SITE)
    assert (fine.status_code, large.status_code) == (200, 413)


@pytest.mark.asyncio
async def test_the_overview_is_counted_once_in_a_while_and_after_a_change(db):
    statements = []
    event.listen(db.engine, "before_cursor_execute", lambda c, cursor, text, *_: statements.append(text))
    async with client(db, ANNA) as browser:
        first = (await browser.get("/api/overview")).json()
        statements.clear()
        assert (await browser.get("/api/overview")).json() == first and statements == []
        await browser.patch("/api/players/1001", json={"enabled": False}, headers=FROM_SITE)
        changed = (await browser.get("/api/overview")).json()
    assert changed["totals"]["playersEnabled"] == first["totals"]["playersEnabled"] - 1
