"""Who may use the API: a verified Cloudflare Access token, nothing else.

Cloudflare Access sits in front of the site and signs a token for every request it lets
through. The API does not trust that it is the only way in: it checks the token's
signature, issuer and audience itself, so a request that reached it some other way is
refused, and an API started without the Access settings refuses everyone.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import httpx
import jwt

logger = logging.getLogger(__name__)

KEYS_TTL_SECONDS = 3600
# After a token names an unknown key, the keys are fetched again at most this often.
KEYS_REFRESH_MIN_SECONDS = 60


class AccessDenied(Exception):
    """The request may not use the API; the message says why (safe to show)."""


async def _fetch_json(url: str) -> dict:
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.get(url)
        response.raise_for_status()
        return response.json()


@dataclass
class AccessSettings:
    team_domain: str = ""  # https://<team>.cloudflareaccess.com
    audience: str = ""  # the Access application's AUD tag
    allowed_emails: frozenset[str] = frozenset()
    # Local development only: signs this address in for requests made on the machine itself
    # while Access is unset.
    dev_email: str = ""

    @classmethod
    def from_env(cls, env: dict[str, str]) -> "AccessSettings":
        return cls(
            team_domain=env.get("WEB_ACCESS_TEAM_DOMAIN", "").strip().rstrip("/"),
            audience=env.get("WEB_ACCESS_AUD", "").strip(),
            allowed_emails=frozenset(
                entry.strip().lower() for entry in env.get("WEB_ALLOWED_EMAILS", "").split(",") if entry.strip()
            ),
            dev_email=env.get("WEB_DEV_AUTH_EMAIL", "").strip(),
        )

    @property
    def configured(self) -> bool:
        return bool(self.team_domain and self.audience)


@dataclass
class AccessVerifier:
    settings: AccessSettings
    fetch_json: Callable[[str], Awaitable[dict]] = _fetch_json
    _keys: dict[str, object] = field(default_factory=dict)
    _fetched_at: float = 0.0
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def authenticate(self, token: str | None, *, local: bool = False) -> str:
        """Return the signed-in email, or raise ``AccessDenied``.

        ``local`` says the request was made on this machine and did not come through
        Cloudflare; only such a request may use the development sign-in.
        """
        settings = self.settings
        if not settings.configured:
            if settings.dev_email and local:
                return settings.dev_email
            raise AccessDenied("Cloudflare Access is not configured for this API.")
        if not token:
            raise AccessDenied("No Cloudflare Access token on the request.")

        try:
            key_id = jwt.get_unverified_header(token).get("kid")
            key = await self._key(key_id)
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=settings.audience,
                issuer=settings.team_domain,
                options={"require": ["exp", "iss", "aud"]},
            )
        except AccessDenied:
            raise
        except (jwt.PyJWTError, httpx.HTTPError, ValueError, KeyError) as error:
            logger.warning("Access token refused: %s", type(error).__name__)
            raise AccessDenied("The Cloudflare Access token is not valid.") from error

        email = claims.get("email")
        if not isinstance(email, str) or not email:
            raise AccessDenied("The Cloudflare Access token names no email.")
        if settings.allowed_emails and email.lower() not in settings.allowed_emails:
            raise AccessDenied("This account is not on the admin list.")
        return email

    async def _key(self, key_id: str | None):
        if not key_id:
            raise AccessDenied("The Cloudflare Access token is not valid.")
        async with self._lock:
            age = time.monotonic() - self._fetched_at
            stale = not self._keys or age > KEYS_TTL_SECONDS
            unknown = key_id not in self._keys and age > KEYS_REFRESH_MIN_SECONDS
            if stale or unknown:
                document = await self.fetch_json(f"{self.settings.team_domain}/cdn-cgi/access/certs")
                self._keys = {
                    entry["kid"]: jwt.PyJWK(entry).key for entry in document.get("keys", []) if entry.get("kid")
                }
                self._fetched_at = time.monotonic()
            key = self._keys.get(key_id)
        if key is None:
            raise AccessDenied("The Cloudflare Access token is not valid.")
        return key
