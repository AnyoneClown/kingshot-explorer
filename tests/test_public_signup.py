"""The public sign-up: anyone signed in with Discord adds their own accounts without a
server, within three rules, and the owners can close it or stop its codes at any time
(services/public_signup.py, docs/web.md "Public sign-up")."""

from datetime import datetime, timedelta, UTC
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from api.access import Access
from api.actions import ListLimits
from api.app import create_app
from api.auth import AuthSettings, DiscordAuth
from db.models import DiscordGuild, DiscordMember, RegisteredPlayer, User
from handlers.site_jobs import SiteJobs
from services import public_signup
from services.player_info_service import PlayerLookupUnavailable
from services.player_registry_service import PlayerRegistryService
from services.public_signup import (
    DISCORD_EPOCH_MS,
    PublicSignupRules,
    castle_level_number,
    discord_created_at,
)
from services.site_jobs import ADD_PUBLIC_PLAYERS, CATCH_UP_CODES, Job, JobFailed
from tests.redis_helpers import all_jobs, queue_for
from tests.sqlite_helpers import SqliteDb

NOW = datetime.now(UTC)
SITE = "https://kingshot.test"
FROM_SITE = {"Origin": SITE}


def made(days_ago: float, number: int = 1) -> int:
    """A Discord id of an account made ``days_ago`` days ago."""
    ms = int((NOW - timedelta(days=days_ago)).timestamp() * 1000)
    return ((ms - DISCORD_EPOCH_MS) << 22) + number


OWNER = made(2000, 1)
MEMBER = made(900, 2)  # in a server with the bot
STRANGER = made(400, 3)  # in no server: comes through the public sign-up
NEWCOMER = made(5, 4)  # in no server, Discord account made five days ago
SERVER = 900000000000000001
PEOPLE = {OWNER: "the owner", MEMBER: "a member", STRANGER: "a stranger", NEWCOMER: "a newcomer"}

AUTH = DiscordAuth(AuthSettings(client_id="1", client_secret="secret", public_url=SITE, admin_ids=frozenset({OWNER})))
RULES = PublicSignupRules(max_accounts=2, min_account_days=30, min_castle_level=10)


# --- the rules ----------------------------------------------------------------------------


def test_a_discord_accounts_age_is_read_from_its_id():
    assert abs(discord_created_at(made(10)) - (NOW - timedelta(days=10))) < timedelta(seconds=1)
    assert RULES.account_old_enough(made(31)) and not RULES.account_old_enough(made(29))
    assert abs(RULES.account_allowed_from(made(10)) - (NOW + timedelta(days=20))) < timedelta(seconds=1)


@pytest.mark.parametrize(
    ("stored", "number"),
    [("25", 25), ("55", 55), (" 9 ", 9), ("TG3", 33), ("tg 1", 31), (12, 12), ("", None), (None, None), ("?", None)],
)
def test_a_stored_town_center_level_is_read_as_a_number(stored, number):
    assert castle_level_number(stored) == number


def test_an_unknown_level_passes_and_a_low_one_does_not():
    assert RULES.castle_level_ok("10") and RULES.castle_level_ok("TG1") and RULES.castle_level_ok(None)
    # A level that was not collected yet is no reason to refuse a real account.
    assert RULES.castle_level_ok(0) and not RULES.castle_level_ok("9")


def test_the_rules_come_from_the_environment_with_defaults():
    assert PublicSignupRules.from_env({}) == PublicSignupRules(3, 30, 10)
    assert PublicSignupRules.from_env(
        {"PUBLIC_SIGNUP_MAX_ACCOUNTS": "5", "PUBLIC_SIGNUP_MIN_ACCOUNT_DAYS": "0", "PUBLIC_SIGNUP_MIN_CASTLE_LEVEL": "x"}
    ) == PublicSignupRules(5, 0, 10)


@pytest.mark.asyncio
async def test_both_switches_are_on_until_an_owner_changes_them():
    db = SqliteDb()
    async with db.session() as session:
        assert await public_signup.read_state(session) == public_signup.PublicSignupState(True, True)
        assert await public_signup.save_state(session, user_id=OWNER, open=True) == []  # as it was
        assert await public_signup.save_state(session, user_id=OWNER, redeem=False) == [public_signup.REDEEM_KEY]
    async with db.session() as session:
        state = await public_signup.read_state(session)
    assert (state.open, state.redeem, state.updated_by_user_id) == (True, False, OWNER)


# --- the site -----------------------------------------------------------------------------


def account(player_id, owner, *, server=None, public=False, enabled=True, days=1):
    return RegisteredPlayer(
        player_id=player_id, player_name=f"P{player_id}", kingdom="830", castle_level="30", enabled=enabled,
        added_by_user_id=owner, added_in_guild_id=server, public_signup=public,
        created_at=NOW - timedelta(days=days), updated_at=NOW - timedelta(days=days),
    )


@pytest_asyncio.fixture
async def db():
    db = SqliteDb()
    async with db.session() as session:
        session.add_all(
            [
                *(User(id=user_id, username=name.replace(" ", "_")) for user_id, name in PEOPLE.items()),
                DiscordGuild(guild_id=SERVER, name="Alpha Hall", bot_present=True),
                DiscordMember(guild_id=SERVER, user_id=MEMBER, is_manager=False),
                account("s1", MEMBER, server=SERVER, days=5),
                account("legacy", MEMBER, days=9),  # added before servers were recorded
                account("p1", STRANGER, public=True, days=2),
                account("p2", STRANGER, public=True, enabled=False, days=1),
            ]
        )
    return db


def browser(db, who: int) -> httpx.AsyncClient:
    app = create_app(
        db=db, auth=AUTH, site_dir=None, access=Access(ttl_seconds=0),
        limits=ListLimits(max_self_registered=3, max_players_per_server=50), jobs=queue_for(db), public_rules=RULES,
    )
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=SITE)
    client.cookies.set(AUTH.session_cookie, AUTH.issue_session(AUTH.user(who, PEOPLE[who])))
    return client


async def call(db, who, method, path, body=None) -> httpx.Response:
    async with browser(db, who) as client:
        return await client.request(method, f"/api{path}", json=body, headers=FROM_SITE)


async def set_switches(db, **switches) -> None:
    async with db.session() as session:
        await public_signup.save_state(session, user_id=OWNER, **switches)


@pytest.mark.asyncio
async def test_me_says_whether_the_visitor_may_add_an_account_without_a_server(db):
    async with db.session() as session:
        session.add(User(id=NEWCOMER + 1000, username="x"))  # unrelated row: counts nothing
    stranger = (await call(db, STRANGER, "GET", "/me")).json()["publicSignup"]
    newcomer = (await call(db, NEWCOMER, "GET", "/me")).json()["publicSignup"]
    member = (await call(db, MEMBER, "GET", "/me")).json()["publicSignup"]

    assert stranger == {
        "open": True, "redeem": True, "maxAccounts": 2, "minAccountDays": 30, "minCastleLevel": 10,
        "owned": 2, "accountAllowedFrom": stranger["accountAllowedFrom"], "canAdd": False,  # two of two
    }
    assert (newcomer["owned"], newcomer["canAdd"]) == (0, False)  # too new
    assert datetime.fromisoformat(newcomer["accountAllowedFrom"].replace("Z", "+00:00")) > NOW
    # Counted over every account the person added, in a server or not.
    assert (member["owned"], member["canAdd"]) == (2, False)

    await set_switches(db, open=False)
    owner = (await call(db, OWNER, "GET", "/me")).json()["publicSignup"]
    assert (owner["open"], owner["canAdd"]) == (False, True)  # owners are held to no rule


@pytest.mark.asyncio
async def test_adding_without_a_server_queues_a_job_only_who_asked_can_follow(db):
    async with db.session() as session:
        await session.execute(RegisteredPlayer.__table__.delete().where(RegisteredPlayer.player_id == "p2"))

    queued = await call(db, STRANGER, "POST", "/me/players", {"playerIds": ["9001", "9001"]})

    assert queued.status_code == 202
    job = queued.json()
    (row,) = await all_jobs(queue_for(db))
    assert (row.kind, row.guild_id, row.requested_by_user_id) == (ADD_PUBLIC_PLAYERS, None, STRANGER)
    assert row.payload == {"playerIds": ["9001"], "visitorName": "a stranger"}
    assert (await call(db, STRANGER, "GET", f"/me/jobs/{job['id']}")).json()["kind"] == ADD_PUBLIC_PLAYERS
    for other in (MEMBER, OWNER):
        assert (await call(db, other, "GET", f"/me/jobs/{job['id']}")).status_code == 404
    assert (await call(db, STRANGER, "GET", "/me/jobs/nope")).status_code == 404


@pytest.mark.asyncio
async def test_a_closed_sign_up_and_a_new_discord_account_are_refused_before_the_bot_is_asked(db):
    too_new = await call(db, NEWCOMER, "POST", "/me/players", {"playerIds": ["9001"]})
    assert (too_new.status_code, too_new.json()["code"]) == (403, "account_too_new")
    assert "allowedFrom" in too_new.json()

    await set_switches(db, open=False)
    closed = await call(db, STRANGER, "POST", "/me/players", {"playerIds": ["9001"]})
    assert (closed.status_code, closed.json()["code"]) == (403, "signup_closed")
    assert await all_jobs(queue_for(db)) == []

    # An owner may still add.
    assert (await call(db, OWNER, "POST", "/me/players", {"playerIds": ["9001"]})).status_code == 202


@pytest.mark.asyncio
async def test_the_owner_sees_and_flips_the_switches_and_nobody_else_can(db):
    first = await call(db, OWNER, "GET", "/public-signup")
    assert first.json() | {"updatedAt": None} == {
        "open": True, "redeem": True, "updatedAt": None, "updatedById": None, "updatedByName": None,
        "maxAccounts": 2, "minAccountDays": 30, "minCastleLevel": 10, "accounts": 2, "enabled": 1, "people": 1,
    }
    for who in (MEMBER, STRANGER):
        assert (await call(db, who, "GET", "/public-signup")).status_code == 403
        assert (await call(db, who, "PUT", "/public-signup", {"open": False})).status_code == 403

    off = (await call(db, OWNER, "PUT", "/public-signup", {"redeem": False})).json()
    assert (off["open"], off["redeem"], off["updatedById"], off["updatedByName"]) == (True, False, str(OWNER), "the_owner")
    assert await all_jobs(queue_for(db)) == []

    # Back on: the codes active now are asked for, for the accounts left out meanwhile.
    on = (await call(db, OWNER, "PUT", "/public-signup", {"redeem": True, "open": False})).json()
    assert (on["open"], on["redeem"]) == (False, True)
    assert [job.kind for job in await all_jobs(queue_for(db))] == [CATCH_UP_CODES]


@pytest.mark.asyncio
async def test_the_owner_lists_the_public_accounts_apart_from_those_added_before_servers(db):
    public = (await call(db, OWNER, "GET", "/players?server=public")).json()
    legacy = (await call(db, OWNER, "GET", "/players?server=none")).json()

    assert sorted(row["playerId"] for row in public["rows"]) == ["p1", "p2"]
    assert all(row["public"] for row in public["rows"])
    assert [row["playerId"] for row in legacy["rows"]] == ["legacy"]
    assert {(server["id"], server["players"]) for server in public["servers"]} == {
        (str(SERVER), 1), (None, 1), ("public", 2),
    }
    # The person who added them sees them among their own accounts.
    mine = (await call(db, STRANGER, "GET", "/me/players")).json()
    assert sorted(row["playerId"] for row in mine["rows"]) == ["p1", "p2"]


# --- the code runs ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_public_accounts_go_last_and_are_left_out_while_their_codes_are_off(db):
    async with db.session() as session:
        session.add(account("p0", NEWCOMER, public=True, days=30))  # the oldest account of all
    registry = PlayerRegistryService(db, operator_ids=[OWNER], server_limit=50)

    targets = [player.player_id for player in await registry.get_auto_redeem_targets(self_registered_max=3)]
    assert targets[-2:] == ["p0", "p1"] and set(targets[:-2]) == {"s1", "legacy"}

    await set_switches(db, redeem=False)
    assert {player.player_id for player in await registry.get_auto_redeem_targets()} == {"s1", "legacy"}


# --- the bot's job ------------------------------------------------------------------------


class Lookups:
    """The game's player lookup: a Town Center level per Governor ID; missing ones are not found."""

    def __init__(self, levels: dict[str, str]):
        self.levels = levels
        self.asked: list[str] = []
        self.spare = True
        self.unreadable: set[str] = set()

    def has_spare_budget(self):
        return self.spare

    async def get_player_info(self, player_id, *, bulk=False):
        assert bulk  # Never in the line of people's commands.
        self.asked.append(player_id)
        if player_id in self.unreadable:
            raise PlayerLookupUnavailable("busy")
        level = self.levels.get(player_id)
        if level is None:
            return None
        return {"playerId": player_id, "name": f"Player {player_id}", "kingdom": 830, "level": level}


class Gift:
    def __init__(self):
        self.catch_ups = 0

    async def catch_up_new_accounts(self):
        self.catch_ups += 1
        return 1


class Tracking:
    async def track_user(self, **kwargs):
        return None


def site_jobs(db, levels) -> tuple[SiteJobs, Gift]:
    gift = Gift()
    access = SimpleNamespace(is_banned=lambda user_id: False, is_super_admin=lambda user_id: user_id == OWNER)
    bot = SimpleNamespace(get_user=lambda user_id: None, get_guild=lambda guild_id: None)
    jobs = SiteJobs(
        bot,
        access_policy=access,
        player_registry_service=PlayerRegistryService(db, operator_ids=[OWNER], server_limit=50),
        player_info_service=Lookups(levels),
        interaction_tracking_service=Tracking(),
        gift_code_handler=gift,
        max_self_registered=3,
        public_signup_rules=RULES,
    )
    return jobs, gift


def job(who, ids) -> Job:
    return Job(
        id=1, kind=ADD_PUBLIC_PLAYERS, guild_id=None, requested_by_user_id=who,
        payload={"playerIds": ids, "visitorName": PEOPLE.get(who, "?")}, status="running", result=None,
        error=None, message=None, created_at=NOW, started_at=NOW, finished_at=None,
    )


@pytest.mark.asyncio
async def test_a_stranger_cannot_spend_the_bots_requests_on_numbers_that_do_not_exist(db):
    jobs, _ = site_jobs(db, {})
    wrong = [str(9000 + number) for number in range(50)]

    # Room for two, five more in case some are mistyped, and the rest is left unasked.
    result = await jobs.add_public_players(job(made(200, 9), wrong))
    assert jobs._player_info.asked == result["notFound"] == wrong[:7]
    assert (result["unchecked"], result["overLimit"]) == (wrong[7:], [])

    # The last requests of a day are for commands.
    jobs._player_info.spare = False
    result = await jobs.add_public_players(job(made(200, 9), wrong[:3]))
    assert len(jobs._player_info.asked) == 7 and result["unchecked"] == wrong[:3]


@pytest.mark.asyncio
async def test_one_unreadable_id_does_not_stop_somebody_with_one_place_left(db):
    jobs, _ = site_jobs(db, {"7001": "35", "7003": "35"})
    who = made(200, 9)
    await jobs.add_public_players(job(who, ["7001"]))
    jobs._player_info.unreadable = {"6661", "6662", "6663"}

    # One place left, so the IDs are looked up one by one: two failures in a row are an outage.
    result = await jobs.add_public_players(job(who, ["6661", "6662", "7003"]))
    assert (result["added"], result["unchecked"]) == ([], ["6661", "6662", "7003"])
    result = await jobs.add_public_players(job(who, ["6661", "7003"]))
    assert [added["playerId"] for added in result["added"]] == ["7003"] and result["unchecked"] == ["6661"]


@pytest.mark.asyncio
async def test_the_bot_adds_accounts_without_a_server_within_the_rules(db):
    jobs, gift = site_jobs(db, {"7001": "35", "7002": "8", "7003": "TG2", "5001": "40"})
    other = made(200, 9)
    async with db.session() as session:
        session.add(User(id=other, username="other"))
        session.add(account("5001", MEMBER, server=SERVER))

    # 7002 is refused for its level and takes none of the person's room: 7003 still fits.
    result = await jobs.add_public_players(job(other, ["7001", "7002", "5001", "7004", "7003", "abc"]))

    assert [added["playerId"] for added in result["added"]] == ["7001", "7003"]
    assert (result["castleTooLow"], result["minCastleLevel"]) == (["7002"], 10)
    assert (result["alreadyElsewhere"], result["notFound"], result["invalid"]) == (["5001"], ["7004"], ["abc"])
    assert (result["ownedAfter"], result["maxOwned"], result["catchingUp"]) == (2, 2, True)
    async with db.session() as session:
        rows = {
            row.player_id: (row.public_signup, row.added_in_guild_id, row.added_by_user_id, row.enabled)
            for row in (await session.execute(select(RegisteredPlayer))).scalars()
        }
    assert rows["7001"] == rows["7003"] == (True, None, other, True)
    assert "7002" not in rows and gift.catch_ups == 1

    # Two of two: one more is over the person's limit; one already theirs is said so.
    more = await jobs.add_public_players(job(other, ["7001", "7005"]))
    assert (more["alreadyHere"], more["overLimit"], more["added"]) == (["7001"], ["7005"], [])


@pytest.mark.asyncio
async def test_the_bot_checks_the_switch_and_the_account_age_again(db):
    jobs, _ = site_jobs(db, {"7001": "35"})

    with pytest.raises(JobFailed) as too_new:
        await jobs.add_public_players(job(NEWCOMER, ["7001"]))
    assert too_new.value.code == "account_too_new"

    await set_switches(db, open=False)
    with pytest.raises(JobFailed) as closed:
        await jobs.add_public_players(job(made(300, 8), ["7001"]))
    assert closed.value.code == "signup_closed"

    # An owner is held to neither rule, nor to the level.
    jobs, _ = site_jobs(db, {"7009": "2"})
    owned = await jobs.add_public_players(job(OWNER, ["7009"]))
    assert ([added["playerId"] for added in owned["added"]], owned["maxOwned"]) == (["7009"], None)
