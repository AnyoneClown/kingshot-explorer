"""An alliance's current in-game notice, from the old KingShot Data API (https://ks.jeab.dev).

The notice is the one thing the bot shows that the API in use (services/jeabslist_service.py)
does not have, so this is all that is left of the old client. Without ``KS_DATA_API_KEY``
notices are not posted and everything else works. The old API is described in
docs/kingshot-data-api.md.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from typing import Any

import httpx

from config.logging_config import describe_error
from services.text_utils import positive_int

logger = logging.getLogger(__name__)

# The most uids ``POST /v1/players/resolve`` takes.
PROFILES_PER_REQUEST = 50
ATTEMPTS = 3


class DataUnavailable(Exception):
    """The API did not answer, which says nothing about what was asked."""


class AllianceNoticeSource:
    """Reads notices and the names of the people who wrote them."""

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str = "https://ks.jeab.dev",
        timeout_seconds: int = 30,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    @property
    def configured(self) -> bool:
        return bool(self._api_key)

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def get_alliance_notice(self, aid: str | int, kid: int | str) -> dict[str, Any]:
        """Any alliance's current notice, with its tag and name; 404 when the kingdom has no such alliance."""
        return await self._request("GET", f"/v1/alliances/{aid}/notice", params={"kid": str(kid)})

    async def resolve_players(self, uids: Iterable[str | int]) -> dict[str, dict[str, Any]]:
        """Profiles by internal player uid (the keys are strings), at most fifty.

        A uid that is missing was not found. ``DataUnavailable`` when the API did not answer.
        """
        wanted = list(dict.fromkeys(number for uid in uids if (number := positive_int(uid)) is not None))
        if not wanted:
            return {}
        result = await self._request("POST", "/v1/players/resolve", json={"uids": wanted[:PROFILES_PER_REQUEST]})
        data = result.get("data") if result["success"] else None
        players = data.get("players") if isinstance(data, dict) else None
        if not isinstance(players, list) or data.get("error"):
            reason = data.get("error") if isinstance(data, dict) else result.get("error_message")
            raise DataUnavailable(str(reason or "unreadable answer"))
        return {
            str(uid): player
            for player in players
            if isinstance(player, dict) and (uid := positive_int(player.get("uid"))) is not None
        }

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        if not self._api_key:
            return _failure(None, "MISSING_API_KEY", "KS_DATA_API_KEY is not set.")
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=httpx.Timeout(self._timeout_seconds),
                headers={"Accept": "application/json", "X-API-Key": self._api_key},
                transport=self._transport,
            )
        failure: dict[str, Any] = {}
        for attempt in range(ATTEMPTS):
            if attempt:
                await asyncio.sleep(0.8 * 2 ** (attempt - 1))
            try:
                response = await self._client.request(method, path, **kwargs)
            # TransportError also covers a kept-alive connection the server had closed.
            except httpx.TransportError as error:
                failure = _failure(None, "NETWORK_ERROR", describe_error(error))
                continue
            try:
                payload = response.json()
            except ValueError:
                payload = None
            status = response.status_code
            if status == 200:
                return {"success": True, "status_code": status, "data": payload}
            failure = _failure(status, _error_code(status), _reason(payload, status))
            if status not in (502, 503, 504):
                break
        if failure["status_code"] is None or failure["status_code"] >= 500:
            logger.warning("The old data API did not answer %s: %s", path, failure["error_message"])
        return failure


def _failure(status_code: int | None, error_code: str, message: str) -> dict[str, Any]:
    return {"success": False, "status_code": status_code, "error_code": error_code, "error_message": message}


def _error_code(status: int) -> str:
    if status == 401:
        return "AUTH_ERROR"
    if status in (502, 503, 504):
        return "GATEWAY_ERROR"
    return "HTTP_ERROR"


def _reason(payload: Any, status: int) -> str:
    detail = payload.get("detail") or payload.get("error") if isinstance(payload, dict) else None
    return detail if isinstance(detail, str) and detail.strip() else f"HTTP {status}"
