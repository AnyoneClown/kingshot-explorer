"""Sign-in with Discord and sessions of the web site: who gets in, and as whom."""

import base64
import time
from urllib.parse import parse_qs, urlsplit

import discord
import httpx
import jwt
import pytest

from sqlalchemy import select

from api.access import Access
from api.actions import ListLimits
from api.app import RateLimiter, create_app
from api.auth import AuthSettings, DiscordAuth, SignInFailed
from db.models import DiscordGuild, DiscordMember, RegisteredPlayer, User
from services import public_signup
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


def test_settings_come_from_the_environment_and_owners_are_the_bots_operators():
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


def test_a_visitor_is_an_owner_only_while_on_the_operator_list():
    token = auth_with().issue_session(auth_with().user(OWNER, "Owner"))

    assert auth_with().read_session(token).is_owner is True
    # The same session after the owner was taken off the list.
    assert auth_with(admin_ids=frozenset()).read_session(token).is_owner is False
    assert auth_with().user(MEMBER, "Member").is_owner is False
    # The session says who, never what they may do.
    assert set(jwt.decode(token, options={"verify_signature": False})) == {"typ", "sub", "name", "iat", "exp"}


# --- sessions ---------------------------------------------------------------------------


def test_a_session_names_its_visitor():
    auth = auth_with()

    visitor = auth.read_session(auth.issue_session(auth.user(MEMBER, "Member Name")))

    assert (visitor.id, visitor.name, visitor.is_owner) == (MEMBER, "Member Name", False)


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

    assert (visitor.id, visitor.name, visitor.username, visitor.is_owner, landing) == (
        MEMBER, "Member Name", "member", False, "/players/1001",
    )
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
async def test_an_operator_comes_back_as_an_owner_and_a_plain_username_is_enough():
    auth = auth_with(Discord(identity={"id": str(OWNER), "username": "owner", "global_name": None}))
    address, waiting = auth.begin(None)

    visitor, landing = await auth.finish(code="c", state=state_of(address), cookie=waiting)

    assert (visitor.name, visitor.is_owner, landing) == ("owner", True, "/")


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
    app = create_app(
        db=db or SqliteDb(), auth=auth, site_dir=site_dir, limiter=limiter, access=Access(ttl_seconds=0),
        limits=ListLimits(max_self_registered=3, max_players_per_server=500),
    )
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
    me = who.json()
    public = me.pop("publicSignup")
    assert me == {
        "id": str(OWNER), "name": "Owner", "avatar": None, "isOwner": True, "servers": [],
        "limits": {"maxOwned": 3, "serverLimit": 500},
    }
    # An owner may always add accounts without a server.
    assert (public["open"], public["redeem"], public["canAdd"], public["owned"]) == (True, True, True, 0)
    assert after.status_code == 401


@pytest.mark.asyncio
async def test_a_failed_sign_in_lands_on_the_page_with_the_reason_and_no_session():
    async with client_for(auth_with()) as client:
        cold = await client.get("/auth/callback", params={"code": "c", "state": "x"})
        await client.get("/auth/login")
        back = await client.get("/auth/callback", params={"code": "c", "state": "é"})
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
        assert (response.json()["id"], response.json()["name"], response.json()["isOwner"]) == (str(OWNER), "dev", True)


@pytest.mark.asyncio
async def test_the_development_user_is_off_once_discord_sign_in_is_configured():
    async with client_for(auth_with(dev_user_id=OWNER), host="localhost", address="127.0.0.1") as client:
        response = await client.get("/api/me")

    assert response.status_code == 401


# --- who may come in, and how often -----------------------------------------------------


SERVER, LEFT_SERVER = 700000000000000001, 700000000000000002


async def sign_in(db, identity):
    """The whole round trip; returns where the visitor lands and what ``/api/me`` then says."""
    async with client_for(auth_with(Discord(identity=identity)), db=db) as client:
        start = await client.get("/auth/login")
        back = await client.get("/auth/callback", params={"code": "c", "state": state_of(start.headers["location"])})
        who = await client.get("/api/me")
        return back.headers["location"], who


@pytest.mark.asyncio
async def test_with_the_sign_up_closed_only_members_of_a_server_the_bot_is_in_can_sign_in_and_owners_always_can():
    db = SqliteDb()
    member = {"id": str(MEMBER), "username": "member", "global_name": "Member Name"}
    async with db.session() as session:
        # Known to the bot from long ago, but in no server with it now.
        session.add(User(id=MEMBER, username="old_name"))
        session.add(DiscordGuild(guild_id=SERVER, name="Kingdom 830", bot_present=True))
        session.add(DiscordGuild(guild_id=LEFT_SERVER, name="Left", bot_present=False))
        session.add(DiscordMember(guild_id=LEFT_SERVER, user_id=MEMBER, is_manager=True))
        await public_signup.save_state(session, user_id=OWNER, open=False)

    landing, who = await sign_in(db, member)
    assert (landing, who.status_code) == ("/?signin=signup_closed", 401)

    # While the sign-up is open, anyone may sign in to add their own accounts.
    async with db.session() as session:
        await public_signup.save_state(session, user_id=OWNER, open=True)
    landing, who = await sign_in(db, member)
    assert (landing, who.status_code, who.json()["servers"]) == ("/", 200, [])

    # After it closes, someone who added an account that way still signs in to see it.
    async with db.session() as session:
        await public_signup.save_state(session, user_id=OWNER, open=False)
        session.add(RegisteredPlayer(player_id="77", enabled=True, added_by_user_id=MEMBER, public_signup=True))
    landing, who = await sign_in(db, member)
    assert (landing, who.status_code, who.json()["publicSignup"]["canAdd"]) == ("/", 200, False)

    async with db.session() as session:
        session.add(DiscordMember(guild_id=SERVER, user_id=MEMBER, is_manager=False))
    landing, who = await sign_in(db, member)
    assert (landing, who.status_code) == ("/", 200)
    assert (who.json()["isOwner"], who.json()["servers"]) == (
        False, [{"id": str(SERVER), "name": "Kingdom 830", "icon": None, "role": "member"}],
    )

    # An owner needs no server; they are an owner in every server the bot is in.
    landing, who = await sign_in(db, {"id": str(OWNER), "username": "owner"})
    assert (landing, who.status_code) == ("/", 200)
    assert (who.json()["isOwner"], who.json()["servers"]) == (
        True, [{"id": str(SERVER), "name": "Kingdom 830", "icon": None, "role": "owner"}],
    )


@pytest.mark.asyncio
async def test_signing_in_makes_sure_the_visitor_has_a_row_the_bot_can_point_at():
    db = SqliteDb()
    async with db.session() as session:
        session.add(DiscordGuild(guild_id=SERVER, name="Kingdom 830", bot_present=True))
        session.add(DiscordMember(guild_id=SERVER, user_id=MEMBER, is_manager=False))
        session.add(User(id=OWNER, username="as_the_bot_knows_them", display_name="Bot Name"))

    await sign_in(db, {"id": str(MEMBER), "username": "member", "global_name": "Member Name"})
    await sign_in(db, {"id": str(OWNER), "username": "owner", "global_name": "Site Name"})

    async with db.session() as session:
        users = {row.id: (row.username, row.display_name) for row in (await session.execute(select(User))).scalars()}
    # Someone new gets a row; someone the bot has met keeps the one the bot wrote.
    assert users == {MEMBER: ("member", "Member Name"), OWNER: ("as_the_bot_knows_them", "Bot Name")}


@pytest.mark.asyncio
async def test_roles_are_read_for_each_request_not_kept_in_the_session():
    db = SqliteDb()
    async with db.session() as session:
        session.add(DiscordGuild(guild_id=SERVER, name="Kingdom 830", bot_present=True))
        session.add(DiscordMember(guild_id=SERVER, user_id=MEMBER, is_manager=False))
    auth = auth_with()

    async def roles(client):
        return [server["role"] for server in (await client.get("/api/me")).json()["servers"]]

    async with client_for(auth, db=db) as client:
        client.cookies.set("__Host-session", auth.issue_session(auth.user(MEMBER, "Member")))
        assert await roles(client) == ["member"]
        # The bot records that they were given the manager role, then that they left.
        async with db.session() as session:
            (await session.execute(select(DiscordMember))).scalar_one().is_manager = True
        assert await roles(client) == ["manager"]
        async with db.session() as session:
            await session.delete((await session.execute(select(DiscordMember))).scalar_one())
        assert await roles(client) == []
        # Still signed in, with nothing to open.
        assert (await client.get(f"/api/servers/{SERVER}/players")).status_code == 404


@pytest.mark.asyncio
async def test_a_visitors_servers_are_remembered_for_a_few_seconds_only():
    db = SqliteDb()
    async with db.session() as session:
        session.add(DiscordGuild(guild_id=SERVER, name="Kingdom 830", bot_present=True))
        session.add(DiscordMember(guild_id=SERVER, user_id=MEMBER, is_manager=False))
    clock = [0.0]
    access = Access(ttl_seconds=30, clock=lambda: clock[0])
    member, owner = auth_with().user(MEMBER, "Member"), auth_with(admin_ids=frozenset({MEMBER})).user(MEMBER, "Member")

    assert [server.role for server in await access.servers(db, member)] == ["member"]
    async with db.session() as session:
        await session.delete((await session.execute(select(DiscordMember))).scalar_one())
    assert len(await access.servers(db, member)) == 1  # within the half minute
    # Made an owner meanwhile: what was remembered for a plain visitor is not used.
    assert [server.role for server in await access.servers(db, owner)] == ["owner"]
    clock[0] = 31.0
    assert await access.servers(db, member) == ()
    assert await access.server(db, member, SERVER) is None


@pytest.mark.asyncio
async def test_a_sign_in_that_cannot_reach_the_database_says_so():
    class Down:
        def read_session(self):
            from sqlalchemy.exc import OperationalError

            raise OperationalError("SELECT 1", {}, Exception("no route"))

    landing, who = await sign_in(Down(), {"id": str(MEMBER), "username": "member"})

    assert (landing, who.status_code) == ("/?signin=busy", 401)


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


@pytest.mark.asyncio
async def test_the_invite_address_adds_the_bot_of_the_sites_own_application():
    async with client_for(auth_with()) as client:
        invite = await client.get("/auth/invite")
    async with client_for(auth_with(client_id="")) as client:
        unset = await client.get("/auth/invite")

    assert invite.status_code == 303
    address = urlsplit(invite.headers["location"])
    query = parse_qs(address.query)
    assert f"{address.scheme}://{address.netloc}{address.path}" == "https://discord.com/oauth2/authorize"
    assert query["client_id"] == [auth_with().settings.client_id]
    assert query["scope"] == ["bot applications.commands"]
    asked = discord.Permissions(int(query["permissions"][0]))
    # What a post with a picture needs, and what the gift-code panel is pinned with.
    assert asked.view_channel and asked.send_messages and asked.embed_links and asked.attach_files
    assert asked.pin_messages and not asked.administrator
    assert unset.headers["location"] == "/?signin=unavailable"
