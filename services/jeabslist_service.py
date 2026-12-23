"""Client of the Jeabslist public API v1 (https://jeabslist.com): live game data, read-only.

The contract is in docs/jeabslist/api-v1.md, how this project uses it in docs/game-data-api.md.

Every method answers with the same envelope: ``{"success": True, "status_code": 200,
"data": ...}``, or ``{"success": False, "status_code": ..., "error_code": ...,
"error_message": ...}``; none raises for a failed request.

Players are known by Governor ID only. The API has no use for the internal ``uid`` that some
answers carry, and the two number ranges overlap: a uid sent here may return a stranger.

The plan's limits (10 a second, 100 a minute, 8,000 a day) are one budget for the bot and
the worker, which hold the same token. Each process keeps to its own share of the pace
(``Pace``), waits out a short 429, and stops asking until a long one is over. Long lists of
players (``bulk``) have a slower pace of their own in front of it, so that a command never
waits behind fifty of them. Work that can wait (photos, KvK details) asks
``has_spare_budget`` first, so the last requests of a day are left for people's commands.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import httpx

from config.logging_config import describe_error
from services.text_utils import positive_int

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://jeabslist.com"
# The API refuses the default names of HTTP libraries.
USER_AGENT = "kingshot-bot/1.0"

# One process's share of the plan's 10 a second and 100 a minute.
REQUESTS_PER_SECOND = 5
REQUESTS_PER_MINUTE = 50
# The part of the minute that long lists may take.
BULK_REQUESTS_PER_MINUTE = 25
# A 429 or 503 that asks for a longer pause is told to the caller instead of waited out.
LONGEST_WAIT_SECONDS = 10.0
# With the day's requests used up, one request in this time looks whether that is over.
LONGEST_PAUSE_SECONDS = 30 * 60.0
# Background work stops when fewer requests than this are left for the day.
RESERVED_REQUESTS = 1500
# What was left for the day is known from the last answer only. An older count is dropped:
# the day may have changed since, and background work must be able to start again by itself.
BUDGET_KNOWN_SECONDS = 60 * 60.0
# An answer this recent shows that the API works: no request is spent on asking.
HEALTH_FRESH_SECONDS = 15 * 60.0
# A refused token or a lapsed plan is reported this long, unless the same address answers again.
REFUSAL_KEPT_SECONDS = 60 * 60.0

_ERROR_CODES = {
    400: "BAD_REQUEST",
    401: "AUTH_ERROR",
    402: "PREMIUM_REQUIRED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    422: "BAD_REQUEST",
    429: "RATE_LIMITED",
}


class Pace:
    """Lets requests start no faster than so many a second and a minute, in turn."""

    def __init__(self, per_second: int, per_minute: int, *, clock: Callable[[], float] = time.monotonic):
        self._limits = ((per_second, 1.0), (per_minute, 60.0))
        self._clock = clock
        self._started: deque[float] = deque(maxlen=max(per_second, per_minute))
        self._turn = asyncio.Lock()

    async def wait(self, stopped: Callable[[], bool] | None = None) -> bool:
        """Wait for a turn. False, and no turn taken, as soon as ``stopped`` says that nothing
        may be asked any more: everyone still waiting then leaves within a second."""
        async with self._turn:
            while True:
                if stopped is not None and stopped():
                    return False
                if (pause := self._pause()) <= 0:
                    break
                await asyncio.sleep(pause if stopped is None else min(pause, 1.0))
            self._started.append(self._clock())
            return True

    def _pause(self) -> float:
        now = self._clock()
        pause = 0.0
        for count, seconds in self._limits:
            if len(self._started) >= count:
                pause = max(pause, self._started[-count] + seconds - now)
        return pause


class JeabslistService:
    """Reads players, alliances, kingdoms, rankings and KvK from the Jeabslist API."""

    def __init__(
        self,
        *,
        api_token: str | None,
        base_url: str = DEFAULT_BASE_URL,
        timeout_seconds: int = 30,
        max_retries: int = 3,
        pace: Pace | None = None,
        bulk_pace: Pace | None = None,
        clock: Callable[[], float] = time.monotonic,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        if api_token and not api_token.isascii():
            # It cannot be sent in a header. The value itself is never logged.
            logger.error("JEABSLIST_API_TOKEN has letters no token has, so it is not used")
            api_token = None
        self._api_token = api_token
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._clock = clock
        self._pace = pace or Pace(REQUESTS_PER_SECOND, REQUESTS_PER_MINUTE)
        self._bulk_pace = bulk_pace or Pace(REQUESTS_PER_SECOND, BULK_REQUESTS_PER_MINUTE)
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._blocked_until = 0.0
        self._blocked_by_day = False
        self._answered_at: float | None = None
        # How many requests were left for the day, and when an answer said so.
        self._remaining_today: tuple[int, float] | None = None
        # The last 401, 402 or 403: which address, when, and what it said.
        self._refusal: tuple[str, float, dict[str, Any]] | None = None

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def configured(self) -> bool:
        return bool(self._api_token)

    def _blocked(self) -> bool:
        """Whether a 429 asked for a pause that is not over yet."""
        return self._clock() < self._blocked_until

    def has_spare_budget(self, path: str | None = None) -> bool:
        """Whether work nobody is waiting for may still use today's requests.

        With ``path`` (``/players``) a plan that refuses another address does not count.
        """
        if self._blocked() or self._refused(path):
            return False
        if self._remaining_today is None:
            return True
        remaining, read_at = self._remaining_today
        return remaining > RESERVED_REQUESTS or self._clock() - read_at > BUDGET_KNOWN_SECONDS

    # ------------------------------------------------------------------ players

    async def get_player(
        self, player_id: str | int, *, cached: bool = False, refresh: bool = False, bulk: bool = False
    ) -> dict[str, Any]:
        """A player's profile by Governor ID, with ``hero_gear`` when their heroes are stored.

        ``cached`` takes the stored profile as it is; a 404 then says only that none is stored.
        ``refresh`` has it read in the game now, even when the stored one is minutes old.
        ``bulk`` is for one of many: it takes its turn in the slower line.
        """
        return await self._get(
            f"/players/{_id(player_id)}", cached=cached, bulk=bulk, refresh="1" if refresh else None
        )

    async def get_hero_gear(self, player_id: str | int) -> dict[str, Any]:
        """The player's five heroes with their gear, as last stored; asks the game nothing."""
        return await self._get(f"/players/{_id(player_id)}/hero-gear")

    async def get_player_history(self, player_id: str | int, *, limit: int = 100) -> dict[str, Any]:
        """The player's stored numbers over time, the newest first; asks the game nothing."""
        return await self._get(f"/players/{_id(player_id)}/history", limit=limit)

    async def get_player_prep(self, player_id: str | int) -> dict[str, Any]:
        """What the player scored in each KvK preparation, as far as it was captured."""
        return await self._get(f"/players/{_id(player_id)}/prep")

    # ---------------------------------------------------- alliances and kingdoms

    async def get_alliance(self, aid: str | int, kid: str | int | None = None) -> dict[str, Any]:
        """An alliance and its members, each with a Governor ID."""
        return await self._get(f"/alliances/{_id(aid)}", kid=kid)

    async def get_kingdom(self, kid: str | int) -> dict[str, Any]:
        """A kingdom's strongest alliances (up to 100), first players, totals and grade."""
        return await self._get(f"/kingdoms/{_id(kid)}")

    async def get_ranked_alliances(self, kid: str | int) -> dict[str, Any]:
        """The alliances of ``get_kingdom`` as rows of one shape, the strongest first.

        ``{"alliances": [{aid, abbr, name, power, rank, member_count}]}``. The tag, the name and
        the member count are None for an alliance whose page has not been read yet.
        """
        result = await self.get_kingdom(kid)
        if not result["success"]:
            return result
        listed = result["data"].get("alliances") if isinstance(result["data"], dict) else None
        if not isinstance(listed, list):
            return _failure(result["status_code"], "BAD_ANSWER", "The kingdom's alliances are missing.")
        return {**result, "data": {"alliances": _alliance_rows(listed)}}

    async def get_kingdom_board(self, board_type: str | int, kid: str | int) -> dict[str, Any]:
        """The top 100 players of one ranking of a kingdom. Rankings of alliances are refused."""
        return await self._get(f"/kingdoms/{_id(kid)}/leaderboards/{_id(board_type)}")

    async def get_kingdom_events(self, kid: str | int) -> dict[str, Any]:
        """The kingdom's current and last special events, each with its newest stored ranking."""
        return await self._get(f"/kingdoms/{_id(kid)}/events")

    # ---------------------------------------------------------------- transfers

    async def get_transfer_groups(self, *, event: int | None = None) -> dict[str, Any]:
        """A transfer event with its kingdom ranges. Without ``event``: the last one, not the next."""
        return await self._get("/transfers/groups", event=event)

    async def get_transfer_group(self, group: int, *, event: int | None = None) -> dict[str, Any]:
        """The kingdoms of one transfer group with their Transfer Score. Groups change per event."""
        return await self._get(f"/transfers/groups/{_id(group)}", event=event)

    # ---------------------------------------------------------------------- KvK

    async def get_kvk_matchups(self, *, season: int | None = None, kid: str | int | None = None) -> dict[str, Any]:
        """Who meets whom in a KvK season (the newest without ``season``)."""
        return await self._get("/kvk/matchups", season=season, kid=kid)

    async def get_kvk_record(self, kid: str | int) -> dict[str, Any]:
        """Every KvK of a kingdom with the winners of the preparation and of the battle."""
        return await self._get(f"/kingdoms/{_id(kid)}/kvk")

    async def get_kvk_prep(
        self, kid: str | int, *, season: int | None = None, day: int | None = None
    ) -> dict[str, Any]:
        """Both sides' preparation points, and the players' top of one ``day`` (1-5) or of all days."""
        return await self._get(f"/kingdoms/{_id(kid)}/kvk/prep", season=season, board=day)

    async def get_kvk_forecast(self, kid: str | int) -> dict[str, Any]:
        """The kingdoms this one may meet in the next KvK, the likeliest first."""
        return await self._get(f"/kingdoms/{_id(kid)}/kvk/forecast")

    # ------------------------------------------------------------------- health

    async def get_health(self) -> dict[str, Any]:
        """Whether the API answers and accepts the token; asks only when nothing else just did."""
        if (refusal := self._refused()) is not None:
            return refusal
        # A pause of a minute says nothing about the API; a used-up day stops every command.
        if self._blocked_by_day and self._blocked():
            return self._over_the_limit()
        if self._answered_at is not None and self._clock() - self._answered_at < HEALTH_FRESH_SECONDS:
            return {"success": True, "status_code": 200, "data": {"status": "ok"}}
        # The API has no health address. This read is small and never goes to the game.
        return await self.get_kvk_matchups(kid=1)

    # ------------------------------------------------------------------ requests

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=httpx.Timeout(self._timeout_seconds),
                headers={
                    "Accept": "application/json",
                    "User-Agent": USER_AGENT,
                    "Authorization": f"Bearer {self._api_token}",
                },
                transport=self._transport,
            )
        return self._client

    async def _get(self, path: str, *, cached: bool = False, bulk: bool = False, **params: Any) -> dict[str, Any]:
        query = {name: str(value) for name, value in params.items() if value is not None}
        if cached:
            query["cached"] = "1"
        return await self._request("GET", path, bulk=bulk, params=query)

    async def _request(self, method: str, path: str, *, bulk: bool = False, **kwargs: Any) -> dict[str, Any]:
        if not self._api_token:
            return _failure(None, "MISSING_API_KEY", "The Jeabslist API token is not configured.")

        for attempt in range(1, self._max_retries + 1):
            last = attempt == self._max_retries
            for pace in (self._bulk_pace, self._pace) if bulk else (self._pace,):
                if not await pace.wait(self._blocked):
                    return self._over_the_limit()
            try:
                response = await self._ensure_client().request(method, f"/api/v1{path}", **kwargs)
            # Also a kept-alive connection the server had closed, and a body that cannot be unpacked.
            except httpx.RequestError as error:
                if last:
                    logger.error("Network error while calling %s: %s", path, describe_error(error))
                    self._answered_at = None
                    return _failure(None, "NETWORK_ERROR", describe_error(error))
                await self._back_off(attempt)
                continue

            self._note_budget(response)
            status = response.status_code
            payload = _json(response)
            if status in (200, 202):
                if payload is None:
                    return _failure(status, "BAD_ANSWER", "The answer is not JSON.")
                self._note_answer(path)
                return {"success": True, "status_code": status, "data": payload}

            message = _reason(payload, status)
            if status == 429 or status >= 500:
                wait = _retry_after(response)
                if status == 429 and (wait is None or wait > LONGEST_WAIT_SECONDS):
                    self._blocked_by_day = response.headers.get("X-RateLimit-Remaining-Day") == "0"
                    self._blocked_until = self._clock() + min(wait or 60.0, LONGEST_PAUSE_SECONDS)
                    logger.warning("The Jeabslist API asked for a pause of %s s: %s", round(wait or 60), message)
                    return self._over_the_limit()
                if not last and (wait is None or wait <= LONGEST_WAIT_SECONDS):
                    await self._back_off(attempt, wait)
                    continue
                if status != 429:
                    self._answered_at = None
                return _failure(status, _ERROR_CODES.get(status, "GATEWAY_ERROR"), message)

            if status == 404 and not (isinstance(payload, dict) and payload.get("error")):
                # A proxy's page or a wrong base URL. The API's own 404 says what was not found;
                # without the status nobody takes this one for "no such player".
                self._answered_at = None
                return _failure(None, "BAD_ANSWER", "The 404 is not an answer of the API.")
            failure = _failure(status, _ERROR_CODES.get(status, "HTTP_ERROR"), message)
            if status in (401, 402, 403):
                logger.error("The Jeabslist API refused %s: %s %s", path, status, message)
                self._refusal = (_route(path), self._clock(), failure)
            elif status == 404:
                # An answer about what was asked, not about the service.
                self._note_answer(path)
            return failure

        raise AssertionError("unreachable: the last attempt always returns")

    def _note_budget(self, response: httpx.Response) -> None:
        remaining = response.headers.get("X-RateLimit-Remaining-Day")
        if remaining is None or not remaining.isdigit():
            return
        before = self._remaining_today
        self._remaining_today = (int(remaining), self._clock())
        if int(remaining) <= RESERVED_REQUESTS and (before is None or before[0] > RESERVED_REQUESTS):
            logger.warning("Only %s Jeabslist requests are left today: background reads pause", remaining)

    def _note_answer(self, path: str) -> None:
        self._answered_at = self._clock()
        # A plan that covers one address may not cover another, so only the same one clears it.
        # A refused token is refused everywhere: any answer clears that.
        if self._refusal and (self._refusal[0] == _route(path) or self._refusal[2]["status_code"] == 401):
            self._refusal = None

    def _refused(self, path: str | None = None) -> dict[str, Any] | None:
        """The last refusal of the token or the plan, while it is recent; with ``path`` only one
        that also holds there: a refused token does everywhere, a plan for its own address."""
        if self._refusal is None or self._clock() - self._refusal[1] > REFUSAL_KEPT_SECONDS:
            return None
        if path is not None and self._refusal[2]["status_code"] != 401 and self._refusal[0] != _route(path):
            return None
        return self._refusal[2]

    def _over_the_limit(self) -> dict[str, Any]:
        if self._blocked_by_day:
            return _failure(429, "DAILY_LIMIT", "Today's Jeabslist requests are used up.")
        return _failure(429, "RATE_LIMITED", "Too many Jeabslist requests at once. Try again in a minute.")

    @staticmethod
    async def _back_off(attempt: int, seconds: float | None = None) -> None:
        await asyncio.sleep(seconds if seconds is not None else 0.8 * 2 ** (attempt - 1))


def _failure(status_code: int | None, error_code: str, message: str) -> dict[str, Any]:
    return {"success": False, "status_code": status_code, "error_code": error_code, "error_message": message}


def _id(value: str | int) -> str:
    """An ID as one part of an address, whatever a person or a model typed."""
    return quote(str(value).strip(), safe="")


def _route(path: str) -> str:
    """The address without its numbers: one name for every player, kingdom or board."""
    return "/".join(part for part in path.split("/") if not part.isdigit())


def _alliance_rows(listed: list[Any]) -> list[dict[str, Any]]:
    rows = []
    for alliance in listed:
        aid = positive_int(alliance.get("id")) if isinstance(alliance, dict) else None
        if aid is None:
            continue
        rows.append(
            {
                "aid": aid,
                "abbr": _text(alliance.get("abbr")),
                "name": _text(alliance.get("name")),
                "power": positive_int(alliance.get("power")),
                "rank": len(rows) + 1,
                "member_count": positive_int(alliance.get("member_count")),
            }
        )
    return rows


def _text(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _reason(payload: Any, status: int) -> str:
    """The API's own words for a failure, or the status."""
    if isinstance(payload, dict):
        for key in ("message", "error"):
            if isinstance(payload.get(key), str) and payload[key].strip():
                return payload[key]
    return f"HTTP {status}"


def _retry_after(response: httpx.Response) -> float | None:
    seconds = positive_int(response.headers.get("Retry-After"))
    return float(seconds) if seconds is not None else None
