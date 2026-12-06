"""Sign-in with Discord, sessions and roles of the web site."""

import base64
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest

from api.app import RateLimiter, create_app
from api.auth import ADMIN, USER, AuthSettings, DiscordAuth, SignInFailed
from db.models import User
from tests.sqlite_helpers import SqliteDb

SITE = "https://kingshot.anyoneclown.com"
OWNER, MEMBER = 284700000000000001, 284700000000000002


def settings(**changes) -> AuthSettings:
    values = {
        "client_id": "1234567890",
        "client_secret": "discord-client-secret",
        "public_url": SITE,
        "admin_ids": frozenset({OWNER}),
    }
    return AuthSettings(**{**values, **changes})


class Discord:
    """Stands in for Discord's three addresses and records what the site sent."""

    def __init__(self, identity=None, token_status=200):
        self.identity = identity or {"id": str(MEMBER), "username": "member", "global_name": "Member Name"}
        self.token_status = token_status
        self.requests = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/api/oauth2/token":
            return httpx.Response(self.token_status, json={"access_token": "discord-access-token", "token_type": "Bearer"})
        if request.url.path == "/api/users/@me":
            return httpx.Response(200, json=self.identity)
        return httpx.Response(200, json={})

    def sent_to(self, path: str) -> httpx.Request:
        return next(request for request in self.requests if request.url.path == path)


def auth_with(discord: Discord | None = None, **changes) -> DiscordAuth:
    return DiscordAuth(settings(**changes), transport=httpx.MockTransport(discord or Discord()))


def state_of(address: str) -> str:
    return parse_qs(urlsplit(address).query)["state"][0]


# --- settings and roles -----------------------------------------------------------------


def test_settings_come_from_the_environment_and_admins_are_the_bots_operators():
    read = AuthSettings.from_env(
        {
            "WEB_DISCORD_CLIENT_ID": " 1234567890 ",
            "WEB_DISCORD_CLIENT_SECRET": "secret",
            "WEB_PUBLIC_URL": f"{SITE}/",
            "ADMIN_USER_ID": str(OWNER),
            "ADMIN_USER_IDS": f"{MEMBER}, , not-a-number",
        }
    )

    assert read.configured and read.secure
    assert read.redirect_uri == f"{SITE}/auth/callback"
    assert read.admin_ids == {OWNER, MEMBER}
    assert read.session_days == 30 and read.dev_user_id is None
    assert not AuthSettings.from_env({"WEB_DISCORD_CLIENT_ID": "1"}).configured


def test_a_visitor_is_an_admin_only_while_on_the_operator_list():
    token = auth_with().issue_session(auth_with().user(OWNER, "Owner"))

    assert auth_with().read_session(token).role == ADMIN
    # The same session after the owner was taken off the list.
    assert auth_with(admin_ids=frozenset()).read_session(token).role == USER
    assert auth_with().user(MEMBER, "Member").role == USER


# --- sessions ---------------------------------------------------------------------------


def test_a_session_names_its_visitor():
    auth = auth_with()

    visitor = auth.read_session(auth.issue_session(auth.user(MEMBER, "Member Name")))

    assert (visitor.id, visitor.name, visitor.role) == (MEMBER, "Member Name", USER)


def test_a_session_that_does_not_check_out_is_nobody():
    auth = auth_with()
    good = auth.issue_session(auth.user(OWNER, "Owner"))
    _, waiting = auth.begin("/")
    expired = auth_with(session_days=0).issue_session(auth.user(OWNER, "Owner"))
    unsigned = jwt.encode({"typ": "session", "sub": str(OWNER), "exp": 9999999999}, None, algorithm="none")

    assert auth.read_session(None) is None
    assert auth.read_session("garbage") is None
    assert auth.read_session(good[:-2] + "xx") is None
    assert auth.read_session(unsigned) is None
    assert auth.read_session(expired) is None
    # The cookie that waits for Discord's answer is not a session.
    assert auth.read_session(waiting) is None
    # Signed with another site's secret.
    assert auth_with(client_secret="another-secret").read_session(good) is None
    # A site without Discord settings signs with an empty key: it accepts nothing.
    unconfigured = DiscordAuth(AuthSettings(admin_ids=frozenset({OWNER})))
    assert unconfigured.read_session(unconfigured.issue_session(unconfigured.user(OWNER, "Owner"))) is None


# --- the round trip to Discord ----------------------------------------------------------


def test_sign_in_sends_the_visitor_to_discord_asking_only_who_they_are():
    address, _ = auth_with().begin("/players/1001")
    query = parse_qs(urlsplit(address).query)

    assert address.startswith("https://discord.com/oauth2/authorize?")
    assert query["client_id"] == ["1234567890"]
    assert query["scope"] == ["identify"]
    assert query["response_type"] == ["code"]
    assert query["redirect_uri"] == [f"{SITE}/auth/callback"]
    assert len(query["state"][0]) >= 32
    assert "discord-client-secret" not in address


@pytest.mark.asyncio
async def test_coming_back_from_discord_signs_the_visitor_in_and_keeps_nothing_of_discords():
    discord = Discord()
    auth = auth_with(discord)
    address, waiting = auth.begin("/players/1001")

    visitor, landing = await auth.finish(code="the-code", state=state_of(address), cookie=waiting)

    assert (visitor.id, visitor.name, visitor.role, landing) == (MEMBER, "Member Name", USER, "/players/1001")
    exchange = discord.sent_to("/api/oauth2/token")
    assert parse_qs(exchange.content.decode()) == {
        "grant_type": ["authorization_code"],
        "code": ["the-code"],
        "redirect_uri": [f"{SITE}/auth/callback"],
    }
    assert exchange.headers["authorization"] == "Basic " + base64.b64encode(b"1234567890:discord-client-secret").decode()
    assert discord.sent_to("/api/users/@me").headers["authorization"] == "Bearer discord-access-token"
    assert parse_qs(discord.sent_to("/api/oauth2/token/revoke").content.decode())["token"] == ["discord-access-token"]


@pytest.mark.asyncio
async def test_an_operator_comes_back_as_an_admin_and_a_plain_username_is_enough():
    auth = auth_with(Discord(identity={"id": str(OWNER), "username": "owner", "global_name": None}))
    address, waiting = auth.begin(None)

    visitor, landing = await auth.finish(code="c", state=state_of(address), cookie=waiting)

    assert (visitor.name, visitor.role, landing) == ("owner", ADMIN, "/")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "elsewhere", ["https://evil.example/", "//evil.example", "/\\evil.example", "javascript:alert(1)", "players", ""]
)
async def test_sign_in_never_lands_on_another_site(elsewhere):
    auth = auth_with()
    address, waiting = auth.begin(elsewhere)

    _, landing = await auth.finish(code="c", state=state_of(address), cookie=waiting)

    assert landing == "/"


async def failure(auth: DiscordAuth, **given) -> str:
    with pytest.raises(SignInFailed) as failed:
        await auth.finish(**given)
    return str(failed.value)


@pytest.mark.asyncio
async def test_coming_back_wrong_does_not_sign_in():
    discord = Discord()
    auth = auth_with(discord)
    address, waiting = auth.begin("/")
    state = state_of(address)
    other_address, _ = auth.begin("/")
    stale = jwt.encode(
        {"typ": "signin", "state": state, "next": "/", "exp": int(time.time()) - 1}, auth._key, algorithm="HS256"
    )

    assert await failure(auth, code="c", state=state, cookie=None) == "expired"
    assert await failure(auth, code="c", state=state, cookie=stale) == "expired"
    assert await failure(auth, code="c", state=state_of(other_address), cookie=waiting) == "mismatch"
    assert await failure(auth, code="c", state=None, cookie=waiting) == "mismatch"
    # A session cookie cannot stand in for the cookie that waits for Discord.
    session = auth.issue_session(auth.user(OWNER, "Owner"))
    assert await failure(auth, code="c", state=state, cookie=session) == "expired"
    # "Cancel" on Discord's page sends the visitor back without a code.
    assert await failure(auth, code=None, state=state, cookie=waiting) == "declined"
    assert discord.requests == []


@pytest.mark.asyncio
async def test_a_refusal_or_a_strange_answer_from_discord_does_not_sign_in():
    refused = auth_with(Discord(token_status=400))
    address, waiting = refused.begin("/")
    assert await failure(refused, code="used-twice", state=state_of(address), cookie=waiting) == "discord"

    nameless = auth_with(Discord(identity={"username": "no id"}))
    address, waiting = nameless.begin("/")
    assert await failure(nameless, code="c", state=state_of(address), cookie=waiting) == "discord"


# --- the same through HTTP --------------------------------------------------------------


def client_for(
    auth: DiscordAuth, *, host="kingshot.anyoneclown.com", address="172.18.0.2", site_dir=None, db=None, limiter=None
):
    app = create_app(db=db or object(), auth=auth, site_dir=site_dir, limiter=limiter)
    transport = httpx.ASGITransport(app=app, client=(address, 50000))
    scheme = "http" if host in ("localhost", "127.0.0.1") else "https"
    return httpx.AsyncClient(transport=transport, base_url=f"{scheme}://{host}")


@pytest.mark.asyncio
async def test_without_a_session_the_api_answers_401_and_the_health_check_stays_open():
    async with client_for(auth_with()) as client:
        refused = await client.get("/api/me")
        health = await client.get("/healthz")
        client.cookies.set("__Host-session", "garbage")
        forged = await client.get("/api/me")

    assert (refused.status_code, refused.json()) == (401, {"error": "Sign in first"})
    assert refused.headers["cache-control"] == "no-store"
    assert forged.status_code == 401
    assert (health.status_code, health.text) == (200, "ok")


@pytest.mark.asyncio
async def test_the_whole_sign_in_through_the_site():
    auth = auth_with(Discord(identity={"id": str(OWNER), "username": "owner", "global_name": "Owner"}))
    async with client_for(auth) as client:
        start = await client.get("/auth/login", params={"next": "/reminders"})
        waiting = start.headers["set-cookie"]
        back = await client.get("/auth/callback", params={"code": "c", "state": state_of(start.headers["location"])})
        who = await client.get("/api/me")
        await client.post("/auth/logout", headers={"Origin": SITE})
        after = await client.get("/api/me")

    assert start.status_code == 303 and start.headers["location"].startswith("https://discord.com/oauth2/authorize?")
    assert waiting.startswith("__Host-signin=")
    for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", "Max-Age=600"):
        assert flag in waiting
    assert (back.status_code, back.headers["location"]) == (303, "/reminders")
    session = next(value for value in back.headers.get_list("set-cookie") if value.startswith("__Host-session="))
    for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/", f"Max-Age={30 * 86400}"):
        assert flag in session
    assert "Domain" not in session
    assert who.json() == {"id": str(OWNER), "name": "Owner", "role": "admin"}
    assert after.status_code == 401


@pytest.mark.asyncio
async def test_a_failed_sign_in_lands_on_the_page_with_the_reason_and_no_session():
    async with client_for(auth_with()) as client:
        cold = await client.get("/auth/callback", params={"code": "c", "state": "x"})
        await client.get("/auth/login")
        back = await client.get("/auth/callback", params={"code": "c", "state": "made-up"})
        # One answer per attempt: the cookie that waited is gone after the first.
        again = await client.get("/auth/callback", params={"code": "c", "state": "made-up"})
        start = await client.get("/auth/login")
        cancelled = await client.get(
            "/auth/callback", params={"error": "access_denied", "state": state_of(start.headers["location"])}
        )

    assert cold.headers["location"] == "/?signin=expired"
    assert back.headers["location"] == "/?signin=mismatch"
    assert again.headers["location"] == "/?signin=expired"
    assert cancelled.headers["location"] == "/?signin=declined"
    for response in (cold, back, again, cancelled):
        assert response.status_code == 303
        assert not any(value.startswith("__Host-session=") for value in response.headers.get_list("set-cookie"))


@pytest.mark.asyncio
async def test_without_discord_settings_nobody_can_sign_in():
    unconfigured = DiscordAuth(AuthSettings(admin_ids=frozenset({OWNER})))
    async with client_for(unconfigured) as client:
        start = await client.get("/auth/login")
        who = await client.get("/api/me")

    assert (start.status_code, start.headers["location"]) == (303, "/?signin=unavailable")
    assert who.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "origin", [None, "https://evil.example", "https://kingshot.anyoneclown.com.evil.example", "null"]
)
async def test_a_change_sent_from_another_site_is_refused_before_anything_else(origin):
    auth = auth_with()
    async with client_for(auth) as client:
        client.cookies.set("__Host-session", auth.issue_session(auth.user(OWNER, "Owner")))
        headers = {"Origin": origin} if origin else {}
        refused = await client.post("/auth/logout", headers=headers)
        still_in = await client.get("/api/me")

    assert (refused.status_code, refused.json()) == (403, {"error": "Cross-site request refused"})
    assert "set-cookie" not in refused.headers
    assert still_in.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "host, address, headers, status",
    [
        pytest.param("localhost", "127.0.0.1", {}, 200, id="a browser on this machine"),
        pytest.param("127.0.0.1", "::1", {}, 200, id="by address"),
        pytest.param("kingshot.anyoneclown.com", "127.0.0.1", {}, 401, id="the public name through a local tunnel"),
        pytest.param("localhost", "192.168.0.50", {}, 401, id="another machine claiming to be localhost"),
        pytest.param("localhost", "127.0.0.1", {"Cf-Connecting-Ip": "203.0.113.9"}, 401, id="through Cloudflare"),
        pytest.param("localhost", "127.0.0.1", {"Cf-Ray": "8f2a"}, 401, id="with a Cloudflare ray id"),
    ],
)
async def test_the_development_user_exists_only_for_requests_made_on_this_machine(host, address, headers, status):
    dev = DiscordAuth(AuthSettings(admin_ids=frozenset({OWNER}), dev_user_id=OWNER))

    async with client_for(dev, host=host, address=address) as client:
        response = await client.get("/api/me", headers=headers)

    assert response.status_code == status
    if status == 200:
        assert response.json() == {"id": str(OWNER), "name": "dev", "role": "admin"}


@pytest.mark.asyncio
async def test_the_development_user_is_off_once_discord_sign_in_is_configured():
    async with client_for(auth_with(dev_user_id=OWNER), host="localhost", address="127.0.0.1") as client:
        response = await client.get("/api/me")

    assert response.status_code == 401


# --- who may come in, and how often -----------------------------------------------------


@pytest.mark.asyncio
async def test_only_accounts_the_bot_knows_can_sign_in_and_operators_always_can():
    db = SqliteDb()

    async def sign_in(identity):
        async with client_for(auth_with(Discord(identity=identity)), db=db) as client:
            start = await client.get("/auth/login")
            back = await client.get("/auth/callback", params={"code": "c", "state": state_of(start.headers["location"])})
            return back.headers["location"], (await client.get("/api/me")).status_code

    member = {"id": str(MEMBER), "username": "member"}
    assert await sign_in(member) == ("/?signin=unknown", 401)
    async with db.session() as session:
        session.add(User(id=MEMBER, username="member"))
    assert await sign_in(member) == ("/", 200)
    # An operator needs no history with the bot.
    assert await sign_in({"id": str(OWNER), "username": "owner"}) == ("/", 200)


@pytest.mark.asyncio
async def test_a_banned_account_cannot_sign_in_and_its_session_stops_working():
    assert AuthSettings.from_env({"BANNED_PLAYERS": f"{MEMBER}, x"}).banned_ids == {MEMBER}
    before = auth_with()
    session = before.issue_session(before.user(MEMBER, "Member"))
    banned = auth_with(banned_ids=frozenset({MEMBER}))
    address, waiting = banned.begin("/")

    with pytest.raises(SignInFailed, match="refused"):
        await banned.finish(code="c", state=state_of(address), cookie=waiting)
    assert before.read_session(session) is not None and banned.read_session(session) is None


@pytest.mark.asyncio
async def test_a_visitor_who_asks_too_fast_waits_but_pictures_and_others_are_not_held_up():
    clock = [0.0]
    limiter = RateLimiter(burst=3, per_second=1.0, clock=lambda: clock[0])
    auth = auth_with()
    async with client_for(auth, limiter=limiter) as client:
        client.cookies.set("__Host-session", auth.issue_session(auth.user(MEMBER, "Member")))
        answers = [(await client.get("/api/me")).status_code for _ in range(4)]
        held = await client.get("/api/me")
        pictures = {(await client.get(f"/api/players/{n}/photo")).status_code for n in range(10)}
        client.cookies.clear()
        stranger = await client.get("/api/me")
        clock[0] = 2.0
        client.cookies.set("__Host-session", auth.issue_session(auth.user(MEMBER, "Member")))
        later = await client.get("/api/me")

    assert answers == [200, 200, 200, 429]
    assert held.status_code == 429 and held.headers["retry-after"] == "1"
    assert held.json() == {"error": "Too many requests. Wait a few seconds."}
    assert 429 not in pictures
    assert stranger.status_code == 401
    assert later.status_code == 200


def test_the_rate_limiter_forgets_the_least_recent_visitors():
    limiter = RateLimiter(burst=1, per_second=0.001, max_visitors=2, clock=lambda: 0.0)
    assert limiter.wait("a") == 0 and limiter.wait("b") == 0 and limiter.wait("c") == 0
    assert limiter.wait("c") > 0
    # "a" was forgotten, so it starts with a full bucket again.
    assert limiter.wait("a") == 0


@pytest.mark.asyncio
async def test_https_responses_tell_browsers_to_stay_on_https():
    async with client_for(auth_with()) as client:
        response = await client.get("/healthz")
    assert response.headers["strict-transport-security"] == "max-age=31536000"
    async with client_for(auth_with(public_url="http://localhost:8100"), host="localhost") as client:
        assert "strict-transport-security" not in (await client.get("/healthz")).headers
