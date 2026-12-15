"""``GET /api/dashboard``: the totals the home dashboard reads with a token, not a session."""

import json

import httpx
import pytest
import pytest_asyncio

from api.access import Access
from api.app import create_app
from api.auth import AuthSettings, DiscordAuth
from db.models import CommandUsageDaily
from tests.test_api import ANNA, AUTH, BORYS, FKA_SERVER, QUIET_SERVER, TODAY, database, seed

TOKEN = "t" * 32
INSIDE = "http://kingshot-web:8100"


def dashboard(db, *, token: str = TOKEN) -> httpx.AsyncClient:
    settings = AuthSettings(
        client_id="1", client_secret="secret", public_url="https://kingshot.test",
        admin_ids=frozenset({ANNA}), dashboard_token=token,
    )
    app = create_app(db=db, auth=DiscordAuth(settings), site_dir=None, access=Access(ttl_seconds=0))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=INSIDE)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest_asyncio.fixture
async def db():
    made = database()
    await seed(made)
    return made


@pytest.mark.asyncio
async def test_the_token_reads_the_totals(db):
    async with dashboard(db) as homepage:
        response = await homepage.get("/api/dashboard", headers=bearer(TOKEN))

    assert response.status_code == 200
    answer = response.json()
    totals = answer["totals"]
    assert (totals["players"], totals["playersEnabled"], totals["codesActive"], totals["guilds"]) == (4, 3, 1, 1)
    assert (totals["users"], totals["usersActive7d"], totals["redemptions30d"], totals["redemptionsOk30d"]) == (3, 2, 3, 1)
    assert [code["code"] for code in answer["recentCodes"]] == ["FRESH2026", "OLDCODE"]
    assert answer["commands"][0] == {"command": "help", "uses": 100}


@pytest.mark.asyncio
async def test_the_answer_names_nobody(db):
    async with dashboard(db) as homepage:
        answer = (await homepage.get("/api/dashboard", headers=bearer(TOKEN))).json()

    assert set(answer) == {"totals", "commands", "recentCodes"}
    text = json.dumps(answer, ensure_ascii=False)
    for private in (ANNA, BORYS, FKA_SERVER, QUIET_SERVER, "Anna", "borys", "Dragon", "1001", "Bear trap", "Привіт"):
        assert str(private) not in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="nothing"),
        pytest.param(bearer("x" * 32), id="another token"),
        pytest.param(bearer(""), id="an empty token"),
        pytest.param({"Authorization": TOKEN}, id="no scheme"),
        pytest.param({"Authorization": f"Bearer {TOKEN}ї".encode()}, id="not ASCII"),
        pytest.param({**bearer(TOKEN), "Cf-Connecting-Ip": "203.0.113.9"}, id="from the internet"),
        pytest.param({**bearer(TOKEN), "Cf-Ray": "8f2a"}, id="with a Cloudflare ray id"),
    ],
)
async def test_everyone_else_is_refused(db, headers):
    async with dashboard(db) as homepage:
        response = await homepage.get("/api/dashboard", headers=headers)

    assert (response.status_code, response.json()) == (401, {"error": "Sign in first"})


@pytest.mark.asyncio
async def test_without_a_token_set_nobody_reads_it(db):
    async with dashboard(db, token="") as homepage:
        for headers in ({}, bearer(""), bearer(TOKEN)):
            assert (await homepage.get("/api/dashboard", headers=headers)).status_code == 401


@pytest.mark.asyncio
async def test_the_token_opens_nothing_else_and_a_session_does_not_open_it(db):
    async with dashboard(db) as homepage:
        for path in ("/me", "/overview", "/players", "/users"):
            assert (await homepage.get(f"/api{path}", headers=bearer(TOKEN))).status_code == 401, path
        homepage.cookies.set(AUTH.session_cookie, AUTH.issue_session(AUTH.user(ANNA, "anna")))
        assert (await homepage.get("/api/dashboard")).status_code == 401


@pytest.mark.asyncio
async def test_the_numbers_are_read_once_in_a_while(db):
    async with dashboard(db) as homepage:
        first = (await homepage.get("/api/dashboard", headers=bearer(TOKEN))).json()
        async with db.session() as session:
            session.add(CommandUsageDaily(usage_date=TODAY, guild_id=FKA_SERVER, command_name="kvk", uses=500))
        assert (await homepage.get("/api/dashboard", headers=bearer(TOKEN))).json() == first


def test_a_short_token_is_not_used():
    assert AuthSettings.from_env({"WEB_DASHBOARD_TOKEN": "short"}).dashboard_token == ""
    assert AuthSettings.from_env({"WEB_DASHBOARD_TOKEN": f" {TOKEN} "}).dashboard_token == TOKEN
