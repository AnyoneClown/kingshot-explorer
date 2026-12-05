"""Who the web API lets in: only a Cloudflare Access token it has verified itself."""

import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from api.app import create_app
from api.auth import AccessDenied, AccessSettings, AccessVerifier

TEAM = "https://kingshot.cloudflareaccess.com"
AUDIENCE = "aud-tag-of-the-site"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwks(*keys):
    return {
        "keys": [
            {**RSAAlgorithm.to_jwk(key.public_key(), as_dict=True), "kid": kid, "alg": "RS256", "use": "sig"}
            for kid, key in keys
        ]
    }


def token(*, key=KEY, kid="key-1", algorithm="RS256", **claims):
    payload = {"iss": TEAM, "aud": [AUDIENCE], "exp": int(time.time()) + 300, "email": "admin@example.com"}
    payload.update(claims)
    payload = {name: value for name, value in payload.items() if value is not None}
    return jwt.encode(payload, key, algorithm=algorithm, headers={"kid": kid})


class Keys:
    """Stands in for the team's key address and counts how often it is read."""

    def __init__(self, document=None, error=None):
        self.document = document or jwks(("key-1", KEY))
        self.error = error
        self.urls = []

    async def __call__(self, url):
        self.urls.append(url)
        if self.error:
            raise self.error
        return self.document


def verifier(keys=None, **settings):
    values = {"team_domain": TEAM, "audience": AUDIENCE, **settings}
    return AccessVerifier(AccessSettings(**values), fetch_json=keys or Keys())


async def refusal(check: AccessVerifier, value, **options) -> str:
    with pytest.raises(AccessDenied) as refused:
        await check.authenticate(value, **options)
    return str(refused.value)


@pytest.mark.asyncio
async def test_a_valid_token_signs_its_email_in_and_keys_are_read_once():
    keys = Keys()
    check = verifier(keys)

    assert await check.authenticate(token()) == "admin@example.com"
    assert await check.authenticate(token(email="second@example.com")) == "second@example.com"
    assert keys.urls == [f"{TEAM}/cdn-cgi/access/certs"]


@pytest.mark.asyncio
async def test_without_access_settings_everyone_is_refused():
    check = AccessVerifier(AccessSettings(), fetch_json=Keys())

    assert "not configured" in await refusal(check, token())
    assert "not configured" in await refusal(check, None, local=True)


@pytest.mark.asyncio
async def test_development_sign_in_needs_a_local_request_and_unset_access():
    local_only = AccessVerifier(AccessSettings(dev_email="dev@localhost"), fetch_json=Keys())

    assert await local_only.authenticate(None, local=True) == "dev@localhost"
    assert "not configured" in await refusal(local_only, None, local=False)
    # Once Access is set up, the development address opens nothing.
    assert "No Cloudflare Access token" in await refusal(verifier(dev_email="dev@localhost"), None, local=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_token",
    [
        pytest.param(lambda: token(aud=["another-site"]), id="another audience"),
        pytest.param(lambda: token(iss="https://evil.cloudflareaccess.com"), id="another team"),
        pytest.param(lambda: token(exp=int(time.time()) - 60), id="expired"),
        pytest.param(lambda: token(exp=None), id="no expiry"),
        pytest.param(lambda: token(key=OTHER_KEY), id="signed by another key"),
        pytest.param(lambda: token(kid="unknown-key"), id="unknown key id"),
        pytest.param(lambda: token(key="shared-secret-of-thirty-two-bytes!!", algorithm="HS256"), id="HS256"),
        pytest.param(lambda: jwt.encode({"email": "admin@example.com"}, None, algorithm="none"), id="unsigned"),
        pytest.param(lambda: "not-a-token", id="garbage"),
    ],
)
async def test_a_token_that_does_not_check_out_is_refused(bad_token):
    assert await refusal(verifier(), bad_token()) == "The Cloudflare Access token is not valid."


@pytest.mark.asyncio
async def test_a_token_without_an_email_is_refused():
    assert "names no email" in await refusal(verifier(), token(email=None))


@pytest.mark.asyncio
async def test_the_allow_list_ignores_case_and_refuses_others():
    check = verifier(allowed_emails=frozenset({"admin@example.com"}))

    assert await check.authenticate(token(email="Admin@Example.com")) == "Admin@Example.com"
    assert "not on the admin list" in await refusal(check, token(email="guest@example.com"))


def test_settings_come_from_the_environment():
    settings = AccessSettings.from_env(
        {
            "WEB_ACCESS_TEAM_DOMAIN": f" {TEAM}/ ",
            "WEB_ACCESS_AUD": AUDIENCE,
            "WEB_ALLOWED_EMAILS": "Admin@Example.com, , second@example.com",
        }
    )

    assert settings.configured
    assert settings.team_domain == TEAM
    assert settings.allowed_emails == {"admin@example.com", "second@example.com"}
    assert not AccessSettings.from_env({"WEB_ACCESS_TEAM_DOMAIN": TEAM}).configured


@pytest.mark.asyncio
async def test_unreachable_keys_refuse_the_request():
    keys = Keys(error=httpx.ConnectError("no route"))

    assert await refusal(verifier(keys), token()) == "The Cloudflare Access token is not valid."


@pytest.mark.asyncio
async def test_new_keys_are_fetched_for_an_unknown_key_id_but_not_on_every_request(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("api.auth.time.monotonic", lambda: clock[0])
    keys = Keys()
    check = verifier(keys)
    await check.authenticate(token())

    # Access rotated its keys: a token signed by the new one is unknown at first.
    keys.document = jwks(("key-2", OTHER_KEY))
    rotated = token(key=OTHER_KEY, kid="key-2")
    await refusal(check, rotated)
    await refusal(check, rotated)
    assert len(keys.urls) == 1

    clock[0] += 61
    assert await check.authenticate(rotated) == "admin@example.com"
    assert len(keys.urls) == 2


# --- the same rules through the HTTP layer ---------------------------------------------


def client_for(check: AccessVerifier, *, host="localhost", address="127.0.0.1"):
    app = create_app(db=object(), verifier=check, site_dir=None)
    transport = httpx.ASGITransport(app=app, client=(address, 50000))
    return httpx.AsyncClient(transport=transport, base_url=f"http://{host}")


@pytest.mark.asyncio
async def test_the_api_answers_403_without_a_token_and_names_the_signed_in_email_with_one():
    async with client_for(verifier(), host="kingshot.anyoneclown.com", address="172.18.0.2") as client:
        refused = await client.get("/api/me")
        page = await client.get("/")
        signed_in = await client.get("/api/me", headers={"Cf-Access-Jwt-Assertion": token()})

    assert refused.status_code == 403
    assert refused.text == "403 Forbidden: No Cloudflare Access token on the request."
    assert refused.headers["cache-control"] == "no-store"
    assert page.status_code == 403
    assert signed_in.json() == {"email": "admin@example.com"}


@pytest.mark.asyncio
async def test_the_health_check_is_open_and_says_nothing_else():
    async with client_for(verifier(), host="kingshot.anyoneclown.com", address="172.18.0.2") as client:
        health = await client.get("/healthz")

    assert (health.status_code, health.text) == (200, "ok")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "host, address, headers, status",
    [
        pytest.param("localhost", "127.0.0.1", {}, 200, id="a browser on this machine"),
        pytest.param("127.0.0.1", "::1", {}, 200, id="by address"),
        pytest.param("kingshot.anyoneclown.com", "127.0.0.1", {}, 403, id="the public name through a local tunnel"),
        pytest.param("localhost", "192.168.0.50", {}, 403, id="another machine claiming to be localhost"),
        pytest.param("localhost", "127.0.0.1", {"Cf-Connecting-Ip": "203.0.113.9"}, 403, id="through Cloudflare"),
        pytest.param("localhost", "127.0.0.1", {"Cf-Ray": "8f2a"}, 403, id="with a Cloudflare ray id"),
    ],
)
async def test_development_sign_in_only_for_requests_made_on_this_machine(host, address, headers, status):
    check = AccessVerifier(AccessSettings(dev_email="dev@localhost"), fetch_json=Keys())

    async with client_for(check, host=host, address=address) as client:
        response = await client.get("/api/me", headers=headers)

    assert response.status_code == status
