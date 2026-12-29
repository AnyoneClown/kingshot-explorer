"""Sign-in with Discord and sessions.

A visitor proves who they are to Discord, and Discord tells the site their id and name
(scope ``identify``, nothing else). The site then keeps its own signed session cookie and
holds on to nothing from Discord.

The session says who the visitor is, never what they may do. Whether they are an owner
(their id is among the bot's ``ADMIN_USER_IDS``) is decided on every request, and so is
their role in each server (``api/access.py``, from what the bot wrote down), so a change
takes effect without signing in again. Accounts the bot bans (``BANNED_PLAYERS``) cannot
sign in, and a session they already hold stops working.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx
import jwt

logger = logging.getLogger(__name__)

# A shorter WEB_DASHBOARD_TOKEN is not used: it opens an address that has no sign-in.
MIN_DASHBOARD_TOKEN = 32

AUTHORIZE_URL = "https://discord.com/oauth2/authorize"
TOKEN_URL = "https://discord.com/api/oauth2/token"
REVOKE_URL = "https://discord.com/api/oauth2/token/revoke"
IDENTITY_URL = "https://discord.com/api/users/@me"

SIGN_IN_SECONDS = 600  # how long a visitor has to come back from Discord

# What the bot asks for when someone adds it to a server: view channels, send messages,
# send messages in threads, embed links, attach files, read message history, add reactions,
# pin messages (the gift-code panel).
# Managers' commands check their own rights; the bot needs no admin role.
BOT_PERMISSIONS = 1024 | 2048 | 274877906944 | 16384 | 32768 | 65536 | 64 | 1 << 51


class SignInFailed(Exception):
    """Sign-in did not complete; the message is a short code for the page to explain."""


@dataclass(frozen=True)
class SiteUser:
    id: int
    # The name to greet them with (Discord's display name).
    name: str
    # A bot operator: sees and may change everything, in every server.
    is_owner: bool = False
    # Discord's unique user name; known only right after sign-in, not kept in the session.
    username: str | None = None


def _ids(*values: str) -> frozenset[int]:
    found = set()
    for value in values:
        for entry in value.split(","):
            if entry.strip().isdigit():
                found.add(int(entry.strip()))
    return frozenset(found)


@dataclass(frozen=True)
class AuthSettings:
    client_id: str = ""
    client_secret: str = ""
    # The site's own address, e.g. https://kingshot.anyoneclown.com: Discord sends visitors back to it.
    public_url: str = ""
    admin_ids: frozenset[int] = frozenset()
    # The bot's BANNED_PLAYERS: Discord accounts the bot ignores are kept off the site too.
    banned_ids: frozenset[int] = frozenset()
    session_days: int = 30
    # Local development only: requests made on this machine are signed in as this Discord id
    # while Discord sign-in is not configured.
    dev_user_id: int | None = None
    # What the home dashboard sends to read the totals (GET /api/dashboard); empty: nobody can.
    dashboard_token: str = ""

    @classmethod
    def from_env(cls, env: dict[str, str]) -> AuthSettings:
        dev_user = env.get("WEB_DEV_USER_ID", "").strip()
        days = env.get("WEB_SESSION_DAYS", "").strip()
        dashboard_token = env.get("WEB_DASHBOARD_TOKEN", "").strip()
        if dashboard_token and len(dashboard_token) < MIN_DASHBOARD_TOKEN:
            logger.warning("WEB_DASHBOARD_TOKEN is shorter than %d characters: ignored.", MIN_DASHBOARD_TOKEN)
            dashboard_token = ""
        return cls(
            client_id=env.get("WEB_DISCORD_CLIENT_ID", "").strip(),
            client_secret=env.get("WEB_DISCORD_CLIENT_SECRET", "").strip(),
            public_url=env.get("WEB_PUBLIC_URL", "").strip().rstrip("/"),
            # The bot's own list of operators.
            admin_ids=_ids(env.get("ADMIN_USER_ID", ""), env.get("ADMIN_USER_IDS", "")),
            banned_ids=_ids(env.get("BANNED_PLAYERS", "")),
            session_days=int(days) if days.isdigit() and int(days) > 0 else 30,
            dev_user_id=int(dev_user) if dev_user.isdigit() else None,
            dashboard_token=dashboard_token,
        )

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret and self.public_url)

    @property
    def secure(self) -> bool:
        return self.public_url.startswith("https://")

    @property
    def redirect_uri(self) -> str:
        return f"{self.public_url}/auth/callback"


def _local_path(value: str | None) -> str:
    """Where to land after sign-in: a path on this site, never another site."""
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/"
    return value


class DiscordAuth:
    def __init__(self, settings: AuthSettings, *, transport: httpx.AsyncBaseTransport | None = None):
        self.settings = settings
        self._transport = transport
        # Sessions are signed with a key derived from the client secret, so the site has one
        # secret to keep. Replacing the client secret signs everyone out.
        self._key = hmac.new(
            settings.client_secret.encode(), b"kingshot-web session key v1", hashlib.sha256
        ).digest()

    # --- names of the two cookies -------------------------------------------------------

    @property
    def session_cookie(self) -> str:
        return "__Host-session" if self.settings.secure else "session"

    @property
    def sign_in_cookie(self) -> str:
        return "__Host-signin" if self.settings.secure else "signin"

    # --- roles and sessions -------------------------------------------------------------

    def user(self, user_id: int, name: str, username: str | None = None) -> SiteUser:
        return SiteUser(id=user_id, name=name, is_owner=user_id in self.settings.admin_ids, username=username)

    def dev_user(self) -> SiteUser | None:
        if self.settings.configured or self.settings.dev_user_id is None:
            return None
        return self.user(self.settings.dev_user_id, "dev")

    def issue_session(self, user: SiteUser) -> str:
        now = int(time.time())
        return self._sign(
            {
                "typ": "session",
                "sub": str(user.id),
                "name": user.name,
                "iat": now,
                "exp": now + self.settings.session_days * 86400,
            }
        )

    def read_session(self, token: str | None) -> SiteUser | None:
        claims = self._read(token, "session")
        if claims is None or not str(claims.get("sub", "")).isdigit():
            return None
        if int(claims["sub"]) in self.settings.banned_ids:
            return None
        return self.user(int(claims["sub"]), str(claims.get("name") or claims["sub"]))

    def _sign(self, claims: dict) -> str:
        return jwt.encode(claims, self._key, algorithm="HS256")

    def _read(self, token: str | None, kind: str) -> dict | None:
        if not token or not self.settings.configured:
            return None
        try:
            claims = jwt.decode(token, self._key, algorithms=["HS256"], options={"require": ["exp"]})
        except jwt.PyJWTError:
            return None
        return claims if claims.get("typ") == kind else None

    def invite_address(self) -> str:
        """Discord's page that adds the bot to a server (the site and the bot are one application)."""
        query = urlencode(
            {
                "client_id": self.settings.client_id,
                "scope": "bot applications.commands",
                "permissions": str(BOT_PERMISSIONS),
            }
        )
        return f"{AUTHORIZE_URL}?{query}"

    # --- the sign-in round trip ---------------------------------------------------------

    def begin(self, next_path: str | None) -> tuple[str, str]:
        """Return Discord's address to send the visitor to and the cookie that waits for them."""
        state = secrets.token_urlsafe(32)
        cookie = self._sign(
            {
                "typ": "signin",
                "state": state,
                "next": _local_path(next_path),
                "exp": int(time.time()) + SIGN_IN_SECONDS,
            }
        )
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self.settings.client_id,
                "scope": "identify",
                "state": state,
                "redirect_uri": self.settings.redirect_uri,
                "prompt": "none",
            }
        )
        return f"{AUTHORIZE_URL}?{query}", cookie

    async def finish(self, *, code: str | None, state: str | None, cookie: str | None) -> tuple[SiteUser, str]:
        """Check what Discord sent the visitor back with; return who they are and where to land."""
        waiting = self._read(cookie, "signin")
        if waiting is None:
            raise SignInFailed("expired")
        if not state or not hmac.compare_digest(str(waiting.get("state", "")).encode(), state.encode()):
            raise SignInFailed("mismatch")
        if not code:
            raise SignInFailed("declined")
        try:
            identity = await self._identity(code)
        except (httpx.HTTPError, ValueError, KeyError) as error:
            logger.warning("Discord sign-in failed: %s", type(error).__name__)
            raise SignInFailed("discord") from error
        user_id = str(identity.get("id", ""))
        if not user_id.isdigit():
            raise SignInFailed("discord")
        if int(user_id) in self.settings.banned_ids:
            raise SignInFailed("refused")
        username = str(identity.get("username") or user_id)[:100]
        name = str(identity.get("global_name") or username)[:64]
        return self.user(int(user_id), name, username), _local_path(waiting.get("next"))

    async def _identity(self, code: str) -> dict:
        credentials = (self.settings.client_id, self.settings.client_secret)
        async with httpx.AsyncClient(timeout=10, transport=self._transport) as client:
            granted = await client.post(
                TOKEN_URL,
                data={"grant_type": "authorization_code", "code": code, "redirect_uri": self.settings.redirect_uri},
                auth=credentials,
            )
            granted.raise_for_status()
            access_token = granted.json()["access_token"]
            identity = await client.get(IDENTITY_URL, headers={"Authorization": f"Bearer {access_token}"})
            identity.raise_for_status()
            # The site needs Discord's token for this one question only.
            try:
                await client.post(
                    REVOKE_URL, data={"token": access_token, "token_type_hint": "access_token"}, auth=credentials
                )
            except httpx.HTTPError:
                pass
            return identity.json()
