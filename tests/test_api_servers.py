"""The web API for the people of a server: each sees and changes their own server's
accounts only, by list, by id and in bulk; managers change all of their server's, members
the ones they added, the owner everything."""

from datetime import datetime, timedelta, UTC

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from api.access import Access
from api.actions import ListLimits
from api.app import create_app
from api.auth import AuthSettings, DiscordAuth
from db.models import (
    DiscordChannel,
    DiscordGuild,
    DiscordMember,
    GiftCode,
    GiftCodeAnnouncement,
    GiftCodeRedemption,
    GuildConfiguration,
    RegisteredPlayer,
    ScheduledReminder,
    User,
)
from services.site_jobs import ADD_PLAYERS, CATCH_UP_CODES, MAX_OPEN_PER_VISITOR, SiteJobRunner
from tests.redis_helpers import all_jobs, backdate, queue_for
from tests.sqlite_helpers import SqliteDb

# Whole seconds: a timestamp's microseconds could hold one of the ids a test looks for ("7002").
NOW = datetime.now(UTC).replace(microsecond=0)
SITE = "https://kingshot.test"
FROM_SITE = {"Origin": SITE}

OWNER = 100000000000000001
ALMA, ARNO, ADA = 200000000000000001, 200000000000000002, 200000000000000003  # of server A
BELA, BRUNO = 300000000000000001, 300000000000000002  # of server B
OUTSIDER = 400000000000000001  # signed in once, in no server now
A, B, GONE = 900000000000000001, 900000000000000002, 900000000000000003
A_CHANNEL, B_CHANNEL = 555000000000000001, 555000000000000002
PEOPLE = {
    OWNER: "the owner", ALMA: "manager of A", ARNO: "member of A", ADA: "another member of A",
    BELA: "manager of B", BRUNO: "member of B", OUTSIDER: "in no server",
}

AUTH = DiscordAuth(AuthSettings(client_id="1", client_secret="secret", public_url=SITE, admin_ids=frozenset({OWNER})))
LIMITS = ListLimits(max_self_registered=2, max_players_per_server=4)


def ago(**delta) -> datetime:
    return NOW - timedelta(**delta)


def player(player_id, name, owner, server, *, enabled=True, kingdom="830", days=1):
    return RegisteredPlayer(
        player_id=player_id, player_name=name, kingdom=kingdom, castle_level="30", enabled=enabled,
        added_by_user_id=owner, added_in_guild_id=server, created_at=ago(days=days), updated_at=ago(days=days),
    )


def redemption(code, player_id, *, ok=True, error=None, user=OWNER, guild=None):
    return GiftCodeRedemption(
        user_id=user, guild_id=guild, player_id=player_id, gift_code=code, success=ok, error_code=error,
        response_message="OK" if ok else "TIME ERROR.", created_at=ago(hours=1),
    )


@pytest_asyncio.fixture
async def db():
    db = SqliteDb()
    for model in (ScheduledReminder, GuildConfiguration, DiscordChannel):
        model.__table__.create(db.engine)
    async with db.session() as session:
        session.add_all(
            [
                *(User(id=user_id, username=f"user_{name.replace(' ', '_')}", display_name=name.title())
                  for user_id, name in PEOPLE.items()),
                DiscordGuild(guild_id=A, name="Alpha Hall", bot_present=True),
                DiscordGuild(guild_id=B, name="Beta Keep", bot_present=True),
                # The bot was removed from this one; a stale member row must open nothing.
                DiscordGuild(guild_id=GONE, name="Gone Fort", bot_present=False),
                DiscordMember(guild_id=A, user_id=ALMA, is_manager=True),
                DiscordMember(guild_id=A, user_id=ARNO, is_manager=False),
                DiscordMember(guild_id=A, user_id=ADA, is_manager=False),
                DiscordMember(guild_id=B, user_id=BELA, is_manager=True),
                DiscordMember(guild_id=B, user_id=BRUNO, is_manager=False),
                DiscordMember(guild_id=GONE, user_id=ARNO, is_manager=True),
                DiscordChannel(channel_id=A_CHANNEL, guild_id=A, name="alpha-gifts", kind="text", position=0),
                DiscordChannel(channel_id=B_CHANNEL, guild_id=B, name="beta-gifts", kind="text", position=0),
                # Server A: one account of each of its people.
                player("a1", "Arno Prime", ARNO, A, days=4),
                player("a2", "Ada Castle", ADA, A, days=3),
                player("a3", "Alma Alt", ALMA, A, enabled=False, days=2),
                # Server B.
                player("b1", "Bruno Keep", BRUNO, B, days=4),
                player("b2", "Bela Tower", BELA, B, kingdom="795", days=3),
                # Arno added this one in B while he was there; he has left B since.
                player("b3", "Arno Abroad", ARNO, B, days=2),
                # Added before accounts belonged to servers: of no server.
                player("n1", "Arno Legacy", ARNO, None, days=9),
                player("n2", "Stray", OUTSIDER, None, days=8),
                GiftCode(id=1, code="WINTER", created_at_api=ago(days=1), discovered_at=ago(days=1),
                         expires_at=ago(days=-5), auto_redeem_status="completed"),
                redemption("WINTER", "a1"),
                redemption("WINTER", "a2", ok=False, error="40007"),
                redemption("WINTER", "b1", user=BRUNO, guild=B),
                redemption("WINTER", "b2", ok=False, error="40014"),
                redemption("WINTER", "b3"),
                redemption("WINTER", "n1"),
                redemption("WINTER", "removed-long-ago"),
                GiftCodeAnnouncement(gift_code="WINTER", channel_id=A_CHANNEL, message_id=7001, created_at=ago(days=1)),
                GiftCodeAnnouncement(gift_code="WINTER", channel_id=B_CHANNEL, message_id=7002, created_at=ago(days=1)),
            ]
        )
    return db


def browser(db, who: int | None) -> httpx.AsyncClient:
    # The jobs are in a Redis of the test's own (fakeredis), shared by every page it opens.
    app = create_app(
        db=db, auth=AUTH, site_dir=None, access=Access(ttl_seconds=0), limits=LIMITS, jobs=queue_for(db)
    )
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=SITE)
    if who is not None:
        client.cookies.set(AUTH.session_cookie, AUTH.issue_session(AUTH.user(who, PEOPLE[who])))
    return client


async def get(db, who, path, **params):
    async with browser(db, who) as client:
        response = await client.get(f"/api{path}", params=params)
    assert response.status_code == 200, (PEOPLE[who], path, response.text)
    return response.json()


async def send(db, who, method, path, body=None):
    async with browser(db, who) as client:
        return await client.request(method, f"/api{path}", json=body, headers=FROM_SITE)


async def accounts(db) -> dict[str, tuple[bool, int | None]]:
    async with db.session() as session:
        rows = (await session.execute(select(RegisteredPlayer))).scalars()
        return {row.player_id: (row.enabled, row.added_in_guild_id) for row in rows}


def ids(listing) -> list[str]:
    return sorted(row["playerId"] for row in listing["rows"])


# --- who you are ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_me_lists_the_visitors_servers_with_a_role_in_each(db):
    arno, alma, owner, outsider = [await get(db, who, "/me") for who in (ARNO, ALMA, OWNER, OUTSIDER)]

    for answer in (arno, alma, owner, outsider):
        assert set(answer.pop("publicSignup")) >= {"open", "redeem", "canAdd", "owned", "maxAccounts"}
    assert arno == {
        "id": str(ARNO), "name": "member of A", "avatar": None, "isOwner": False,
        # The server the bot left is not one of them, whatever was once written about it.
        "servers": [{"id": str(A), "name": "Alpha Hall", "icon": None, "role": "member"}],
        "limits": {"maxOwned": 2, "serverLimit": 4},
    }
    assert [(server["name"], server["role"]) for server in alma["servers"]] == [("Alpha Hall", "manager")]
    assert (owner["isOwner"], [(server["name"], server["role"]) for server in owner["servers"]]) == (
        True, [("Alpha Hall", "owner"), ("Beta Keep", "owner")],
    )
    # Still signed in from before, in no server now: nothing to open, and they are told so.
    assert (outsider["isOwner"], outsider["servers"]) == (False, [])


# --- each role against each address -----------------------------------------------------

SERVER_READS = [
    "/overview", "/players", "/players?q=arno&sort=name&mine=true", "/players/a1", "/codes", "/codes/WINTER",
    "/redemptions", "/redemptions?player=a1&result=ok", "/search?q=arno",
]
EVERYONE = [OWNER, ALMA, ARNO, ADA, BELA, BRUNO, OUTSIDER]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", SERVER_READS)
async def test_a_servers_addresses_answer_its_people_and_the_owner_and_nobody_else(db, path):
    answers = {}
    for who in EVERYONE:
        async with browser(db, who) as client:
            response = await client.get(f"/api/servers/{A}{path}")
        answers[who] = response.status_code
        if response.status_code == 404:
            assert response.json() == {"error": "Not found"}

    assert answers == {OWNER: 200, ALMA: 200, ARNO: 200, ADA: 200, BELA: 404, BRUNO: 404, OUTSIDER: 404}
    async with browser(db, None) as signed_out:
        assert (await signed_out.get(f"/api/servers/{A}{path}")).status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("server", [GONE, 123456789, "abc", "99999999999999999999999"])
async def test_a_server_the_bot_is_not_in_answers_like_one_that_does_not_exist(db, server):
    for who in (ARNO, ALMA, OWNER):
        async with browser(db, who) as client:
            for path in ("/overview", "/players", "/players/a1", "/codes", "/jobs/1"):
                response = await client.get(f"/api/servers/{server}{path}")
                assert (response.status_code, response.json()) == (404, {"error": "Not found"}), (who, path)


@pytest.mark.asyncio
async def test_every_change_in_a_server_is_refused_to_outsiders_as_not_found_and_nothing_changes(db):
    before = await accounts(db)
    changes = [
        ("POST", "/players", {"playerIds": ["9001"]}),
        ("POST", "/players/bulk", {"action": "remove", "playerIds": ["a1", "a2"]}),
        ("PATCH", "/players/a1", {"enabled": False}),
        ("DELETE", "/players/a1", None),
    ]
    for who in (BELA, BRUNO, OUTSIDER):
        for method, path, body in changes:
            response = await send(db, who, method, f"/servers/{A}{path}", body)
            assert (response.status_code, response.json()) == (404, {"error": "Not found"}), (PEOPLE[who], path)
    for method, path, body in changes:
        async with browser(db, None) as signed_out:
            response = await signed_out.request(method, f"/api/servers/{A}{path}", json=body, headers=FROM_SITE)
        assert response.status_code == 401
        # A member's own browser, made to send the change by a page of another site.
        async with browser(db, ARNO) as forged:
            response = await forged.request(method, f"/api/servers/{A}{path}", json=body)
        assert (response.status_code, response.json()) == (403, {"error": "Cross-site request refused"})

    assert await accounts(db) == before
    assert await all_jobs(queue_for(db)) == []


# --- a server's people see their own server only ----------------------------------------

OF_B = ["b1", "b2", "b3", "Bruno Keep", "Bela Tower", "Arno Abroad", "Beta Keep", str(B), str(B_CHANNEL), "7002",
        str(BELA), str(BRUNO), "Manager Of B", "Member Of B", "user_member_of_B", "40014"]
OF_NOBODY = ["n1", "n2", "Arno Legacy", "Stray", "removed-long-ago", str(OUTSIDER)]


@pytest.mark.asyncio
@pytest.mark.parametrize("who", [ARNO, ALMA])
async def test_nothing_of_another_server_is_in_anything_a_servers_people_read(db, who):
    paths = [
        "/overview", "/players", "/players?limit=200&sort=name", "/players?q=b", "/players?q=keep", "/players?kingdom=795",
        "/players/a1", "/codes", "/codes/WINTER", "/redemptions", "/redemptions?limit=200", "/redemptions?player=b1",
        "/redemptions?error=40014", "/redemptions?mine=true", "/redemptions?code=win", "/redemptions?result=already",
        "/players?sort=castle", "/search?q=b1", "/search?q=keep", "/search?q=bruno", f"/search?q={B}",
        "/search?q=arno", "/search?q=beta",
    ]
    async with browser(db, who) as client:
        for path in paths:
            response = await client.get(f"/api/servers/{A}{path}")
            assert response.status_code == 200, path
            for secret in OF_B + OF_NOBODY:
                assert secret not in response.text, f"{secret!r} in {path} for {PEOPLE[who]}"


@pytest.mark.asyncio
async def test_a_servers_lists_and_counts_cover_its_own_accounts(db):
    listing = await get(db, ARNO, f"/servers/{A}/players")
    assert (ids(listing), listing["total"]) == (["a1", "a2", "a3"], 3)
    assert listing["kingdoms"] == [{"kingdom": "830", "players": 3}] and listing["servers"] == []
    assert ids(await get(db, ARNO, f"/servers/{A}/players", state="off")) == ["a3"]
    assert ids(await get(db, ARNO, f"/servers/{A}/players", mine="true")) == ["a1"]
    assert ids(await get(db, BRUNO, f"/servers/{B}/players")) == ["b1", "b2", "b3"]

    overview = await get(db, ARNO, f"/servers/{A}/overview")
    assert overview["server"] == {"id": str(A), "name": "Alpha Hall", "icon": None, "role": "member"}
    assert overview["limits"] == {"maxOwned": 2, "serverLimit": 4}
    assert overview["totals"] == {
        "players": 3, "playersEnabled": 2,
        # Arno has one account here and three in all (one in B, one of no server).
        "myPlayers": 1, "myOwned": 3, "limitUsed": 3,
        "codes": 1, "codesActive": 1, "codesPending": 0,
        "redemptions30d": 2, "redemptionsOk30d": 1, "redemptionsAlready30d": 0,
    }
    # Which settings are missing is for the server's managers.
    assert overview["setup"] is None
    assert [(day["ok"], day["failed"]) for day in overview["redemptionsByDay"]] == [(1, 1)]

    (code,) = await get(db, ARNO, f"/servers/{A}/codes")
    assert (code["code"], code["ok"], code["failed"], code["players"]) == ("WINTER", 1, 1, 2)
    (code,) = await get(db, BRUNO, f"/servers/{B}/codes")
    assert (code["ok"], code["failed"], code["players"]) == (2, 1, 3)
    detail = await get(db, ARNO, f"/servers/{A}/codes/WINTER")
    assert detail["errors"] == [{"errorCode": "40007", "count": 1, "sample": "TIME ERROR."}]

    redemptions = await get(db, ARNO, f"/servers/{A}/redemptions")
    assert sorted(row["playerId"] for row in redemptions["rows"]) == ["a1", "a2"] and redemptions["total"] == 2
    assert redemptions["errorCodes"] == [{"errorCode": "40007", "count": 1}]
    # Who asked for a redemption and where is the owner's to know.
    assert {(row["userId"], row["guildId"]) for row in redemptions["rows"]} == {(None, None)}

    # Three accounts are named Arno; one of them is this server's.
    found = await get(db, ARNO, f"/servers/{A}/search", q="arno")
    assert [row["playerId"] for row in found["players"]] == ["a1"]
    assert (found["users"], found["guilds"]) == ([], [])
    # Gift codes are the game's: the same for everyone.
    assert (await get(db, ARNO, f"/servers/{A}/search", q="wint"))["codes"] == [{"code": "WINTER"}]


@pytest.mark.asyncio
@pytest.mark.parametrize("who", [BRUNO, BELA])
@pytest.mark.parametrize("target", ["a1", "n1", "n2", "no-such-player"])
async def test_an_account_of_another_server_cannot_be_reached_by_id(db, who, target):
    before = await accounts(db)

    read = await send(db, who, "GET", f"/servers/{B}/players/{target}")
    switch = await send(db, who, "PATCH", f"/servers/{B}/players/{target}", {"enabled": False})
    remove = await send(db, who, "DELETE", f"/servers/{B}/players/{target}")
    photo = await send(db, who, "GET", f"/players/{target}/photo?v=abc")
    check = await send(db, who, "POST", f"/players/{target}/photo-check")

    # One answer whether the account is another server's, of no server, or does not exist.
    for response in (read, switch, remove, photo, check):
        assert (response.status_code, response.json()) == (404, {"error": "Not found"})
    assert await accounts(db) == before


@pytest.mark.asyncio
async def test_a_bulk_change_reaches_only_the_servers_own_accounts(db):
    before = await accounts(db)

    response = await send(
        db, BELA, "POST", f"/servers/{B}/players/bulk",
        {"action": "disable", "playerIds": ["b1", "a1", "a2", "n1", "nope", "b1"]},
    )

    assert response.status_code == 200
    # Another server's accounts are reported exactly like ones that do not exist.
    assert response.json() == {"changed": ["b1"], "refused": [], "notFound": ["a1", "a2", "n1", "nope"]}
    after = await accounts(db)
    assert after["b1"] == (False, B)
    assert {key: value for key, value in after.items() if key != "b1"} == {
        key: value for key, value in before.items() if key != "b1"
    }

    removed = await send(db, BELA, "POST", f"/servers/{B}/players/bulk", {"action": "remove", "playerIds": ["a1", "a3"]})
    assert removed.json() == {"changed": [], "refused": [], "notFound": ["a1", "a3"]}
    assert set(await accounts(db)) == set(before)


# --- members, managers, the owner -------------------------------------------------------


@pytest.mark.asyncio
async def test_a_member_is_told_whose_accounts_are_theirs_and_a_manager_who_added_each(db):
    as_member = {row["playerId"]: row for row in (await get(db, ARNO, f"/servers/{A}/players"))["rows"]}
    as_manager = {row["playerId"]: row for row in (await get(db, ALMA, f"/servers/{A}/players"))["rows"]}
    as_owner = {row["playerId"]: row for row in (await get(db, OWNER, f"/servers/{A}/players"))["rows"]}

    assert {key: (row["mine"], row["canManage"]) for key, row in as_member.items()} == {
        "a1": (True, True), "a2": (False, False), "a3": (False, False),
    }
    for row in as_member.values():
        assert (row["addedById"], row["addedByName"], row["addedByAvatar"]) == (None, None, None)
        assert (row["serverId"], row["serverName"]) == (str(A), "Alpha Hall")
    assert {key: (row["mine"], row["canManage"], row["addedById"], row["addedByName"]) for key, row in as_manager.items()} == {
        "a1": (False, True, str(ARNO), "Member Of A"),
        "a2": (False, True, str(ADA), "Another Member Of A"),
        "a3": (True, True, str(ALMA), "Manager Of A"),
    }
    assert {row["canManage"] for row in as_owner.values()} == {True}
    # Finding accounts by who added them is for those who are told who that was.
    assert (await get(db, ARNO, f"/servers/{A}/players", q="another"))["total"] == 0
    assert ids(await get(db, ALMA, f"/servers/{A}/players", q="another")) == ["a2"]

    # A manager sees where a code was announced in their server; a member does not.
    assert (await get(db, ARNO, f"/servers/{A}/codes/WINTER"))["announcements"] == []
    announced = (await get(db, ALMA, f"/servers/{A}/codes/WINTER"))["announcements"]
    assert [(entry["channelId"], entry["channelName"], entry["messageId"]) for entry in announced] == [
        (str(A_CHANNEL), "alpha-gifts", "7001")
    ]
    assert len((await get(db, OWNER, "/codes/WINTER"))["announcements"]) == 2


@pytest.mark.asyncio
async def test_a_member_changes_their_own_accounts_and_not_another_members(db):
    own = await send(db, ARNO, "PATCH", f"/servers/{A}/players/a1", {"enabled": False})
    assert own.status_code == 200
    assert (own.json()["playerId"], own.json()["enabled"], own.json()["mine"], own.json()["addedById"]) == (
        "a1", False, True, None,
    )

    theirs = await send(db, ARNO, "PATCH", f"/servers/{A}/players/a2", {"enabled": False})
    removal = await send(db, ARNO, "DELETE", f"/servers/{A}/players/a2")
    for response in (theirs, removal):
        assert (response.status_code, response.json()) == (
            403, {"error": "You can change only the accounts you added"},
        )
    bulk = await send(
        db, ARNO, "POST", f"/servers/{A}/players/bulk", {"action": "remove", "playerIds": ["a1", "a2", "a3", "b1"]}
    )
    assert bulk.json() == {"changed": ["a1"], "refused": ["a2", "a3"], "notFound": ["b1"]}

    after = await accounts(db)
    assert "a1" not in after and after["a2"] == (True, A) and after["a3"] == (False, A) and after["b1"] == (True, B)


@pytest.mark.asyncio
async def test_a_manager_changes_every_account_of_their_server(db):
    assert (await send(db, ALMA, "PATCH", f"/servers/{A}/players/a1", {"enabled": False})).status_code == 200
    assert (await send(db, ALMA, "DELETE", f"/servers/{A}/players/a2")).status_code == 204
    bulk = await send(db, ALMA, "POST", f"/servers/{A}/players/bulk", {"action": "enable", "playerIds": ["a1", "a3"]})
    assert bulk.json() == {"changed": ["a1", "a3"], "refused": [], "notFound": []}

    after = await accounts(db)
    assert (after["a1"], after["a3"], "a2" in after) == ((True, A), (True, A), False)
    # A manager of one server is nobody in another.
    assert (await send(db, ALMA, "PATCH", f"/servers/{B}/players/b1", {"enabled": False})).status_code == 404


@pytest.mark.asyncio
async def test_the_owner_changes_anything_through_a_server_or_across_all(db):
    assert (await send(db, OWNER, "PATCH", f"/servers/{B}/players/b1", {"enabled": False})).status_code == 200
    # Through a server's address the owner still reaches that server's accounts only.
    assert (await send(db, OWNER, "DELETE", f"/servers/{B}/players/a1")).status_code == 404
    assert (await send(db, OWNER, "DELETE", "/players/n2")).status_code == 204
    assert (await send(db, OWNER, "DELETE", "/players/n2")).status_code == 404
    bulk = await send(db, OWNER, "POST", "/players/bulk", {"action": "disable", "playerIds": ["a1", "n1", "zz"]})
    assert bulk.json() == {"changed": ["a1", "n1"], "refused": [], "notFound": ["zz"]}

    after = await accounts(db)
    assert (after["b1"], after["a1"], after["n1"], "n2" in after) == ((False, B), (False, A), (False, None), False)


@pytest.mark.asyncio
async def test_a_change_must_say_what_it_wants(db):
    for body in ({"action": "explode", "playerIds": ["a1"]}, {"action": "remove", "playerIds": []},
                 {"action": "remove"}, {"action": "remove", "playerIds": ["x" * 40]},
                 {"action": "remove", "playerIds": [str(n) for n in range(501)]}):
        assert (await send(db, ALMA, "POST", f"/servers/{A}/players/bulk", body)).status_code == 422, body
    assert (await send(db, ALMA, "PATCH", f"/servers/{A}/players/a1", {"enabled": "maybe"})).status_code == 422
    empty = await send(db, ALMA, "POST", f"/servers/{A}/players", {"playerIds": []})
    assert (empty.status_code, empty.json()) == (422, {"error": "The request is not valid."})
    assert len(await accounts(db)) == 8


# --- one's own accounts, wherever they are ----------------------------------------------


@pytest.mark.asyncio
async def test_my_accounts_are_the_ones_i_added_in_any_server_or_none(db):
    mine = await get(db, ARNO, "/me/players")

    assert ids(mine) == ["a1", "b3", "n1"] and mine["total"] == 3
    by_id = {row["playerId"]: row for row in mine["rows"]}
    assert [(row["mine"], row["canManage"], row["addedById"]) for row in by_id.values()] == [(True, True, None)] * 3
    assert (by_id["n1"]["serverId"], by_id["a1"]["serverName"], by_id["b3"]["serverName"]) == (None, "Alpha Hall", "Beta Keep")
    # Someone in no server still has what they added.
    assert ids(await get(db, OUTSIDER, "/me/players")) == ["n2"]
    assert (await get(db, ARNO, "/me/players/n1"))["player"]["name"] == "Arno Legacy"

    # An account without a server, and one in a server they left, are still theirs to switch and remove.
    assert (await send(db, ARNO, "PATCH", "/me/players/n1", {"enabled": False})).json()["enabled"] is False
    assert (await send(db, ARNO, "DELETE", "/me/players/b3")).status_code == 204
    # Nobody else's is, in their own server or anywhere.
    for target in ("a2", "b1", "n2", "nope"):
        for method, body in (("GET", None), ("PATCH", {"enabled": False}), ("DELETE", None)):
            response = await send(db, ARNO, method, f"/me/players/{target}", body)
            assert (response.status_code, response.json()) == (404, {"error": "Not found"}), (method, target)

    after = await accounts(db)
    assert (after["n1"], "b3" in after, after["a2"], after["n2"]) == ((False, None), False, (True, A), (True, None))


@pytest.mark.asyncio
async def test_my_accounts_are_changed_several_at_once_and_nobody_elses_with_them(db):
    # His own in his server, in a server he left and in none; a neighbour's, another server's, a stray, nothing.
    wanted = ["a1", "b3", "n1", "a2", "b1", "n2", "nope"]

    off = await send(db, ARNO, "POST", "/me/players/bulk", {"action": "disable", "playerIds": wanted})

    assert (off.status_code, off.json()) == (
        200, {"changed": ["a1", "b3", "n1"], "refused": [], "notFound": ["a2", "b1", "n2", "nope"]},
    )
    after = await accounts(db)
    assert [after[player_id][0] for player_id in ("a1", "b3", "n1", "a2", "b1", "n2")] == [False, False, False, True, True, True]

    # A manager's own accounts are the ones she added, not the ones she manages; the same for an owner.
    assert (await send(db, ALMA, "POST", "/me/players/bulk", {"action": "enable", "playerIds": ["a3", "a1"]})).json() == {
        "changed": ["a3"], "refused": [], "notFound": ["a1"],
    }
    assert (await send(db, OWNER, "POST", "/me/players/bulk", {"action": "remove", "playerIds": ["a2"]})).json()["notFound"] == ["a2"]
    # Switching accounts on asks the bot for the codes active now, once.
    assert [job.kind for job in await all_jobs(queue_for(db))] == [CATCH_UP_CODES]

    removed = await send(db, ARNO, "POST", "/me/players/bulk", {"action": "remove", "playerIds": ["b3", "n1"]})
    assert removed.json()["changed"] == ["b3", "n1"] and set(await accounts(db)) == {"a1", "a2", "a3", "b1", "b2", "n2"}

    assert (await send(db, ARNO, "POST", "/me/players/bulk", {"action": "burn", "playerIds": ["a1"]})).status_code == 422
    async with browser(db, None) as signed_out:
        response = await signed_out.post("/api/me/players/bulk", json={"action": "remove", "playerIds": ["a1"]}, headers=FROM_SITE)
        assert response.status_code == 401
    async with browser(db, ARNO) as forged:
        response = await forged.post("/api/me/players/bulk", json={"action": "remove", "playerIds": ["a1"]})
        assert (response.status_code, response.json()) == (403, {"error": "Cross-site request refused"})
    assert "a1" in await accounts(db)


@pytest.mark.asyncio
async def test_a_servers_list_says_what_the_visitor_is_there_now(db):
    def role(listing):
        return listing["server"] and (listing["server"]["id"], listing["server"]["name"], listing["server"]["role"])

    assert role(await get(db, ARNO, f"/servers/{A}/players")) == (str(A), "Alpha Hall", "member")
    assert role(await get(db, ALMA, f"/servers/{A}/players")) == (str(A), "Alpha Hall", "manager")
    assert role(await get(db, OWNER, f"/servers/{A}/players", q="nobody")) == (str(A), "Alpha Hall", "owner")
    assert (await get(db, ALMA, f"/servers/{A}/players"))["server"] == (await get(db, ALMA, f"/servers/{A}/overview"))["server"]

    # A manager who lost the role is told so by the list she has open.
    async with db.session() as session:
        (await session.execute(select(DiscordMember).where(DiscordMember.user_id == ALMA))).scalar_one().is_manager = False
    assert role(await get(db, ALMA, f"/servers/{A}/players")) == (str(A), "Alpha Hall", "member")

    # The lists that are not a server's name none.
    assert (await get(db, ARNO, "/me/players"))["server"] is None
    assert (await get(db, OWNER, "/players"))["server"] is None


# --- adding accounts: the bot does it ---------------------------------------------------


async def jobs_of(db):
    return await all_jobs(queue_for(db))


@pytest.mark.asyncio
async def test_adding_accounts_queues_a_job_the_visitor_follows_until_the_bot_is_done(db):
    queued = await send(db, ARNO, "POST", f"/servers/{A}/players", {"playerIds": ["9001", "9002", "9001"]})

    assert queued.status_code == 202
    job = queued.json()
    assert (job["kind"], job["status"], job["result"], job["error"]) == ("players.add", "pending", None, None)
    (row,) = await jobs_of(db)
    assert (row.kind, row.guild_id, row.requested_by_user_id) == (ADD_PLAYERS, A, ARNO)
    assert row.payload == {"playerIds": ["9001", "9002"], "visitorName": "member of A"}
    # The site itself added nothing and looked nothing up.
    assert "9001" not in await accounts(db)

    # The bot takes it and writes the result.
    async def add(taken):
        return {"added": [{"playerId": "9001", "name": "New One", "kingdom": "830"}], "notFound": ["9002"]}

    runner = SiteJobRunner(queue_for(db))
    runner.register(ADD_PLAYERS, add)
    await runner.run_once()
    await runner.wait()

    done = await get(db, ARNO, f"/servers/{A}/jobs/{job['id']}")
    assert (done["status"], done["finishedAt"] is not None) == ("done", True)
    assert done["result"] == {"added": [{"playerId": "9001", "name": "New One", "kingdom": "830"}], "notFound": ["9002"]}


@pytest.mark.asyncio
async def test_a_job_is_for_who_asked_in_the_server_it_was_asked_in(db):
    job = (await send(db, ARNO, "POST", f"/servers/{A}/players", {"playerIds": ["9001"]})).json()
    theirs = (await send(db, BRUNO, "POST", f"/servers/{B}/players", {"playerIds": ["9002"]})).json()

    async def status(who, server, job_id):
        return (await send(db, who, "GET", f"/servers/{server}/jobs/{job_id}")).status_code

    assert await status(ARNO, A, job["id"]) == 200
    assert await status(OWNER, A, job["id"]) == 200
    # Another member of the same server, its manager, and a member of another server asking
    # through their own server's address.
    assert await status(ADA, A, job["id"]) == 404
    assert await status(ALMA, A, job["id"]) == 404
    assert await status(BRUNO, B, job["id"]) == 404
    assert await status(BRUNO, A, job["id"]) == 404
    assert await status(OWNER, B, job["id"]) == 404  # not a job of that server
    assert await status(BRUNO, B, theirs["id"]) == 200
    for missing in ("999", "abc"):
        assert await status(ARNO, A, missing) == 404


@pytest.mark.asyncio
async def test_a_visitor_with_requests_still_waiting_is_asked_to_wait(db):
    for number in range(MAX_OPEN_PER_VISITOR):
        assert (await send(db, ARNO, "POST", f"/servers/{A}/players", {"playerIds": [str(number)]})).status_code == 202

    refused = await send(db, ARNO, "POST", f"/servers/{A}/players", {"playerIds": ["9"]})

    assert refused.status_code == 429 and refused.headers["retry-after"] == "15"
    assert refused.json() == {
        "error": "You already have requests waiting for the bot. Wait until they are done.", "code": "too_many_own",
    }
    assert len(await jobs_of(db)) == MAX_OPEN_PER_VISITOR
    # Others are not held up.
    assert (await send(db, ADA, "POST", f"/servers/{A}/players", {"playerIds": ["9"]})).status_code == 202


@pytest.mark.asyncio
async def test_without_redis_nothing_is_queued_and_the_page_is_told_to_try_later(db, monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    app = create_app(db=db, auth=AUTH, site_dir=None, access=Access(ttl_seconds=0), limits=LIMITS)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=SITE) as client:
        client.cookies.set(AUTH.session_cookie, AUTH.issue_session(AUTH.user(ARNO, PEOPLE[ARNO])))
        refused = await client.post(f"/api/servers/{A}/players", json={"playerIds": ["9001"]}, headers=FROM_SITE)
        # Switching an account on still works: asking for the active codes is only a bonus.
        await client.patch(f"/api/servers/{A}/players/a1", json={"enabled": False}, headers=FROM_SITE)
        switched = await client.patch(f"/api/servers/{A}/players/a1", json={"enabled": True}, headers=FROM_SITE)

    assert (refused.status_code, refused.json()) == (
        503, {"error": "The bot cannot be reached right now. Try again in a minute.", "code": "queue_unavailable"},
    )
    assert (switched.status_code, switched.json()["enabled"]) == (200, True)


@pytest.mark.asyncio
async def test_a_job_nobody_runs_is_reported_failed_to_the_page(db):
    job = (await send(db, ARNO, "POST", f"/servers/{A}/players", {"playerIds": ["9001"]})).json()
    await backdate(queue_for(db), job["id"], created_at=ago(minutes=5))

    stale = await get(db, ARNO, f"/servers/{A}/jobs/{job['id']}")

    assert (stale["status"], stale["error"]) == ("failed", "bot_unavailable")
    assert stale["message"] == "The bot is not answering right now. Try again in a few minutes."


@pytest.mark.asyncio
async def test_switching_accounts_on_asks_the_bot_once_to_redeem_the_active_codes(db):
    await send(db, ALMA, "PATCH", f"/servers/{A}/players/a1", {"enabled": False})
    assert await jobs_of(db) == []  # nothing to redeem for an account switched off

    await send(db, ALMA, "PATCH", f"/servers/{A}/players/a3", {"enabled": True})
    await send(db, ALMA, "POST", f"/servers/{A}/players/bulk", {"action": "enable", "playerIds": ["a1"]})

    (job,) = await jobs_of(db)
    assert (job.kind, job.guild_id, job.status) == (CATCH_UP_CODES, None, "pending")
    # It is the site's own job: not the visitor's to read, and not counted against them.
    assert (await send(db, ALMA, "GET", f"/servers/{A}/jobs/{job.id}")).status_code == 404
    assert (await send(db, ALMA, "POST", f"/servers/{A}/players", {"playerIds": ["9001"]})).status_code == 202


# --- the owner gives accounts a server --------------------------------------------------


@pytest.mark.asyncio
async def test_the_owner_moves_accounts_to_a_server_between_servers_and_to_none(db):
    moved = await send(db, OWNER, "POST", "/players/move", {"playerIds": ["n1", "nope", "a1"], "serverId": str(A)})

    assert moved.status_code == 200
    assert moved.json() == {"moved": ["n1"], "notFound": ["nope"]}  # a1 was there already
    assert ids(await get(db, ARNO, f"/servers/{A}/players")) == ["a1", "a2", "a3", "n1"]
    # Its redemptions come with it.
    assert (await get(db, ARNO, f"/servers/{A}/overview"))["totals"]["redemptions30d"] == 3

    across = await send(db, OWNER, "POST", "/players/move", {"playerIds": ["b3"], "serverId": None})
    assert across.json() == {"moved": ["b3"], "notFound": []}
    assert (await accounts(db))["b3"] == (True, None)
    assert ids(await get(db, BRUNO, f"/servers/{B}/players")) == ["b1", "b2"]
    # The bot is asked once to redeem the active codes for accounts a limit may have left out.
    assert [job.kind for job in await jobs_of(db)] == [CATCH_UP_CODES]


@pytest.mark.asyncio
async def test_a_move_keeps_to_the_servers_limit_and_to_servers_the_bot_is_in(db):
    # Server A holds three of four; two more do not fit, so neither moves.
    full = await send(db, OWNER, "POST", "/players/move", {"playerIds": ["n1", "n2"], "serverId": str(A)})

    assert full.status_code == 409
    assert full.json() == {"error": "This server has room for 1 more account(s) added by members.", "room": 1}
    for server in (GONE, 424242, "abc"):
        response = await send(db, OWNER, "POST", "/players/move", {"playerIds": ["n1"], "serverId": str(server)})
        assert (response.status_code, response.json()) == (404, {"error": "Not found"})
    assert [(await accounts(db))[key] for key in ("n1", "n2")] == [(True, None), (True, None)]

    for who in (ALMA, ARNO, OUTSIDER):
        refused = await send(db, who, "POST", "/players/move", {"playerIds": ["n1"], "serverId": str(A)})
        assert (refused.status_code, refused.json()) == (403, {"error": "Owners only"})
    assert (await accounts(db))["n1"] == (True, None)


@pytest.mark.asyncio
async def test_the_owners_list_of_everything_can_be_narrowed_to_a_server_or_to_none(db):
    everything = await get(db, OWNER, "/players", limit=200)
    assert everything["total"] == 8
    assert {(entry["id"], entry["name"], entry["players"]) for entry in everything["servers"]} == {
        (str(A), "Alpha Hall", 3), (str(B), "Beta Keep", 3), (None, None, 2),
    }
    assert ids(await get(db, OWNER, "/players", server="none")) == ["n1", "n2"]
    assert ids(await get(db, OWNER, "/players", server=str(B))) == ["b1", "b2", "b3"]
    # The filter is the owner's; in a server's list it changes nothing.
    assert ids(await get(db, ARNO, f"/servers/{A}/players", server=str(B))) == ["a1", "a2", "a3"]
    # Redemptions of an account since removed are in the owner's list alone.
    assert (await get(db, OWNER, "/redemptions"))["total"] == 7
