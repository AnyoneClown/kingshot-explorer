"""Service client for read-only KingShot data API."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import httpx

from services.text_utils import positive_int
from config.logging_config import describe_error


logger = logging.getLogger(__name__)

# The most uids ``POST /v1/players/resolve`` takes: one page of the game's own alliance list.
PROFILES_PER_REQUEST = 50


class DataUnavailable(Exception):
    """The API did not answer, which says nothing about what was asked."""


@dataclass
class _RankedAllianceBatch:
    """One reusable leaderboard snapshot and its in-flight metadata resolutions."""

    status_code: int | None
    candidates: list[dict[str, int]]
    tasks: list[asyncio.Task[dict[str, Any] | None]]
    cleanup_handle: asyncio.TimerHandle | None = None


class KingshotDataService:
    """Client for KingShot read-only data endpoints."""

    _ALLIANCE_POWER_BOARD_TYPE = 1
    _ALLIANCE_RESOLUTION_CONCURRENCY = 25
    # Discord needs the AID choices before alliance metadata finishes resolving.
    _ALLIANCE_RESOLUTION_DEADLINE_SECONDS = 0.0
    _ALLIANCE_RESOLVER_MAX_LIFETIME_SECONDS = 10.0
    _ALLIANCE_BATCH_RETENTION_SECONDS = 30.0

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str = "https://ks.jeab.dev",
        timeout_seconds: int = 30,
        max_retries: int = 3,
    ):
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._client: httpx.AsyncClient | None = None
        self._ranked_alliance_batches: dict[tuple[str, int], _RankedAllianceBatch] = {}

    async def __aenter__(self):
        """Initialize shared async client for context-manager usage."""
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(self._timeout_seconds),
            headers=self._build_headers(),
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Close shared async client."""
        await self.close()

    async def close(self) -> None:
        """Close the shared async client."""
        batches = list(self._ranked_alliance_batches.values())
        self._ranked_alliance_batches.clear()
        retained_tasks = []
        for batch in batches:
            if batch.cleanup_handle is not None:
                batch.cleanup_handle.cancel()
                batch.cleanup_handle = None
            retained_tasks.extend(batch.tasks)

        for task in retained_tasks:
            if not task.done():
                task.cancel()
        if retained_tasks:
            await asyncio.gather(*retained_tasks, return_exceptions=True)

        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def ensure_client(self) -> httpx.AsyncClient:
        """Initialize client lazily if not already created."""
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=httpx.Timeout(self._timeout_seconds),
                headers=self._build_headers(),
            )
        return self._client

    async def get_health(self) -> dict[str, Any]:
        """Fetch unauthenticated KingShot Data API and gateway health.

        The summary: the full answer lists every game account behind the API (2.4 MB in
        December 2026), and nothing here reads that list.
        """
        return await self._request("GET", "/healthz", params={"summary": "1"}, require_api_key=False)

    async def get_arena(self, uid: str) -> dict[str, Any]:
        """Fetch arena team for internal player uid."""
        return await self._request("GET", f"/v1/arena/{uid}")

    async def get_player(self, uid: str | int) -> dict[str, Any]:
        """Fetch player profile by internal player uid."""
        return await self._request("GET", f"/v1/players/{uid}")

    async def resolve_players(self, uids: Iterable[str | int]) -> dict[str, dict[str, Any]]:
        """Profiles by internal player uid (the keys are strings), fifty per request.

        A uid that is missing was not found, or its page could not be read; the pages that
        failed are logged. ``DataUnavailable`` when no page could be read at all. A profile
        has what ``get_player`` gives except ``raw``.
        """
        wanted = list(dict.fromkeys(number for uid in uids if (number := positive_int(uid)) is not None))
        found: dict[str, dict[str, Any]] = {}
        failures: list[str] = []
        pages = [
            wanted[start : start + PROFILES_PER_REQUEST] for start in range(0, len(wanted), PROFILES_PER_REQUEST)
        ]
        for page in pages:
            result = await self._request("POST", "/v1/players/resolve", json={"uids": page})
            data = result.get("data") if result.get("success") else None
            players = data.get("players") if isinstance(data, dict) else None
            if not isinstance(players, list) or data.get("error"):
                reason = data.get("error") if isinstance(data, dict) else result.get("error_message")
                failures.append(str(reason or "unreadable answer"))
                logger.warning("Could not read %s player profiles at once: %s", len(page), failures[-1])
                continue
            for player in players:
                uid = positive_int(player.get("uid")) if isinstance(player, dict) else None
                if uid is not None:
                    found[str(uid)] = player
        if pages and len(failures) == len(pages):
            raise DataUnavailable(failures[-1])
        return found

    async def get_alliance_notice(self, aid: str | int, kid: int | str) -> dict[str, Any]:
        """Any alliance's current notice, with its tag and name; 404 when the kingdom has no such alliance."""
        return await self._request("GET", f"/v1/alliances/{aid}/notice", params={"kid": str(kid)})

    async def get_alliance(self, aid: str | int, kid: int | str) -> dict[str, Any]:
        """Fetch alliance summary and roster."""
        return await self._request("GET", f"/v1/alliances/{aid}", params={"kid": str(kid)})

    # /full fetches every member profile server-side with polite pacing, so it is slow
    # for big alliances: give it a long read timeout and never repeat it on timeout.
    FULL_ROSTER_TIMEOUT_SECONDS = 85.0

    async def get_alliance_full(self, aid: str | int, kid: int | str) -> dict[str, Any]:
        """Fetch alliance summary and full member profiles."""
        return await self._request(
            "GET",
            f"/v1/alliances/{aid}/full",
            params={"kid": str(kid)},
            timeout=self.FULL_ROSTER_TIMEOUT_SECONDS,
            retry_on_timeout=False,
        )

    async def get_ranked_alliances(
        self,
        kid: int | str,
        limit: int = 25,
        *,
        exhaustive: bool = False,
    ) -> dict[str, Any]:
        """Fetch ranked alliances, optionally waiting for every metadata resolution.

        Bounded calls retain unfinished work. A prompt exhaustive call with the same
        kingdom and limit reuses that batch instead of repeating its API requests.
        """
        requested_limit = max(1, int(limit))
        batch_key = (str(kid), requested_limit)
        batch = self._ranked_alliance_batches.get(batch_key)
        if batch is not None:
            self._retain_ranked_alliance_batch(batch_key, batch)

        if batch is None:
            batch_result = await self._start_ranked_alliance_batch(
                kid,
                requested_limit,
                batch_key,
            )
            if isinstance(batch_result, dict):
                return batch_result
            batch = batch_result

        if batch.tasks:
            if exhaustive:
                completion = asyncio.gather(*batch.tasks, return_exceptions=True)
                await asyncio.shield(completion)
            elif self._ALLIANCE_RESOLUTION_DEADLINE_SECONDS > 0:
                await asyncio.wait(
                    batch.tasks,
                    timeout=self._ALLIANCE_RESOLUTION_DEADLINE_SECONDS,
                )

        self._retain_ranked_alliance_batch(batch_key, batch)
        return self._ranked_alliance_batch_result(batch)

    async def _start_ranked_alliance_batch(
        self,
        kid: int | str,
        requested_limit: int,
        batch_key: tuple[str, int],
    ) -> _RankedAllianceBatch | dict[str, Any]:
        """Fetch a leaderboard and start reusable alliance-resolution tasks."""
        board_result = await self.get_kingdom_board(
            self._ALLIANCE_POWER_BOARD_TYPE,
            kid,
            limit=requested_limit,
            resolve=False,
        )
        if not board_result.get("success"):
            return board_result

        board_payload = board_result.get("data")
        entries = board_payload.get("entries") if isinstance(board_payload, dict) else None
        if not isinstance(entries, list):
            entries = []

        candidates_by_aid: dict[int, dict[str, int]] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue

            # Alliance boards use the generic leaderboard entry's `uid` field for aid.
            aid = positive_int(entry.get("aid")) or positive_int(entry.get("uid"))
            power = self._nonnegative_int(entry.get("score"))
            rank = positive_int(entry.get("rank"))
            if aid is None or power is None or rank is None:
                continue

            candidate = {"aid": aid, "power": power, "rank": rank}
            previous = candidates_by_aid.get(aid)
            if previous is None or (power, -rank) > (previous["power"], -previous["rank"]):
                candidates_by_aid[aid] = candidate

        candidates = sorted(
            candidates_by_aid.values(),
            key=lambda alliance: (-alliance["power"], alliance["rank"], alliance["aid"]),
        )[:requested_limit]
        semaphore = asyncio.Semaphore(self._ALLIANCE_RESOLUTION_CONCURRENCY)

        async def resolve(candidate: dict[str, int]) -> dict[str, Any] | None:
            try:
                async with asyncio.timeout(self._ALLIANCE_RESOLVER_MAX_LIFETIME_SECONDS):
                    async with semaphore:
                        return await self._resolve_ranked_alliance(candidate, kid)
            except TimeoutError:
                logger.warning(
                    "Alliance tag resolution timed out for aid %s in kingdom %s",
                    candidate["aid"],
                    kid,
                )
                return None
            except Exception:
                logger.warning(
                    "Could not resolve alliance tag for aid %s in kingdom %s",
                    candidate["aid"],
                    kid,
                    exc_info=True,
                )
                return None

        resolution_tasks = [asyncio.create_task(resolve(candidate)) for candidate in candidates]
        status_code = board_result.get("status_code", 200)
        if not isinstance(status_code, int):
            status_code = None
        batch = _RankedAllianceBatch(
            status_code=status_code,
            candidates=candidates,
            tasks=resolution_tasks,
        )
        self._ranked_alliance_batches[batch_key] = batch
        for task in resolution_tasks:
            task.add_done_callback(
                lambda completed, key=batch_key, current=batch: self._ranked_alliance_task_done(
                    key,
                    current,
                    completed,
                )
            )
        self._retain_ranked_alliance_batch(batch_key, batch)
        return batch

    def _ranked_alliance_task_done(
        self,
        batch_key: tuple[str, int],
        batch: _RankedAllianceBatch,
        task: asyncio.Task[dict[str, Any] | None],
    ) -> None:
        """Consume task failures and retain a completed batch briefly for a waiter."""
        if not task.cancelled():
            try:
                error = task.exception()
            except asyncio.CancelledError:
                error = None
            if error is not None:
                logger.warning(
                    "Unexpected ranked-alliance resolution failure",
                    exc_info=(type(error), error, error.__traceback__),
                )

        if all(resolution.done() for resolution in batch.tasks):
            self._retain_ranked_alliance_batch(batch_key, batch)

    def _retain_ranked_alliance_batch(
        self,
        batch_key: tuple[str, int],
        batch: _RankedAllianceBatch,
    ) -> None:
        """Give a completed batch a short reuse window before removing it."""
        if self._ranked_alliance_batches.get(batch_key) is not batch:
            return
        if batch.cleanup_handle is not None:
            batch.cleanup_handle.cancel()
            batch.cleanup_handle = None
        if all(task.done() for task in batch.tasks):
            batch.cleanup_handle = asyncio.get_running_loop().call_later(
                self._ALLIANCE_BATCH_RETENTION_SECONDS,
                self._expire_ranked_alliance_batch,
                batch_key,
                batch,
            )

    def _expire_ranked_alliance_batch(
        self,
        batch_key: tuple[str, int],
        batch: _RankedAllianceBatch,
    ) -> None:
        """Remove a completed batch only when it is still the cached instance."""
        if self._ranked_alliance_batches.get(batch_key) is batch:
            self._ranked_alliance_batches.pop(batch_key, None)
        batch.cleanup_handle = None

    @staticmethod
    def _ranked_alliance_batch_result(batch: _RankedAllianceBatch) -> dict[str, Any]:
        """Build a backward-compatible envelope with resolution progress metadata."""
        alliances = []
        resolved_count = 0
        for candidate, task in zip(batch.candidates, batch.tasks, strict=True):
            alliance = None
            if task.done() and not task.cancelled():
                try:
                    alliance = task.result()
                except Exception:
                    pass
            if alliance is not None:
                resolved_count += 1
            alliances.append(alliance or KingshotDataService._ranked_alliance(candidate, None, None, None))

        alliances.sort(key=lambda alliance: (-alliance["power"], alliance["rank"], alliance["aid"]))
        resolution_complete = all(task.done() for task in batch.tasks)
        return {
            "success": True,
            "status_code": batch.status_code,
            "data": alliances,
            "partial": resolved_count < len(batch.candidates),
            "resolution_complete": resolution_complete,
            "candidate_count": len(batch.candidates),
            "resolved_count": resolved_count,
        }

    async def _resolve_ranked_alliance(
        self,
        candidate: dict[str, int],
        kid: int | str,
    ) -> dict[str, Any] | None:
        aid = candidate["aid"]
        alliance_result = await self.get_alliance(aid, kid)
        if not alliance_result.get("success"):
            return None

        payload = alliance_result.get("data")
        if not isinstance(payload, dict):
            return None

        members = payload.get("members")
        readable_members = (
            [member for member in members if isinstance(member, dict)]
            if isinstance(members, list)
            else []
        )
        member_count = len(readable_members)
        tag = self._alliance_tag(payload.get("abbr"))
        payload_aid = positive_int(payload.get("aid"))
        if tag is not None and (payload_aid is None or payload_aid == aid):
            return self._ranked_alliance(candidate, tag, payload.get("name"), member_count)
        fallback_name = payload.get("name") if payload_aid is None or payload_aid == aid else None

        if not isinstance(members, list):
            return self._ranked_alliance(candidate, None, fallback_name, None)

        ordered_members = [
            *(member for member in readable_members if positive_int(member.get("rank")) == 5),
            *(member for member in readable_members if positive_int(member.get("rank")) != 5),
        ]
        representative_uids: list[int] = []
        for member in ordered_members:
            member_uid = positive_int(member.get("uid"))
            if member_uid is not None and member_uid not in representative_uids:
                representative_uids.append(member_uid)
            if len(representative_uids) == 3:
                break

        for member_uid in representative_uids:
            player_result = await self.get_player(member_uid)
            if not player_result.get("success"):
                continue

            player = player_result.get("data")
            alliance = player.get("alliance") if isinstance(player, dict) else None
            if not isinstance(alliance, dict) or positive_int(alliance.get("aid")) != aid:
                continue

            tag = self._alliance_tag(alliance.get("abbr"))
            if tag is not None:
                return self._ranked_alliance(candidate, tag, alliance.get("name"), member_count)
        return self._ranked_alliance(candidate, None, fallback_name, member_count)

    async def get_alliance_identity(self, aid: int | str, kid: int | str) -> dict[str, Any] | None:
        """Tag and name of one alliance; None when the kingdom has no such alliance.
        Raises ``DataUnavailable`` when the API did not answer.

        Read from the alliance's notice: ``/v1/alliances/{aid}`` often returns the roster
        without them.
        """
        normalized_aid = positive_int(aid)
        if normalized_aid is None:
            return None
        result = await self.get_alliance_notice(normalized_aid, kid)
        if not result.get("success"):
            if result.get("status_code") == 404:
                return None
            raise DataUnavailable(result.get("error_message") or "request failed")
        data = result.get("data")
        if not isinstance(data, dict) or positive_int(data.get("aid")) != normalized_aid:
            return None
        name = data.get("name")
        tag, name = self._alliance_tag(data.get("abbr")), name.strip() if isinstance(name, str) else None
        return {"aid": normalized_aid, "abbr": tag, "name": name} if tag or name else None

    @staticmethod
    def _ranked_alliance(
        candidate: dict[str, int],
        tag: str | None,
        name: Any,
        member_count: int | None,
    ) -> dict[str, Any]:
        readable_name = name.strip() if isinstance(name, str) and name.strip() else None
        return {
            **candidate,
            "abbr": tag,
            "name": readable_name,
            "member_count": member_count,
        }

    @staticmethod
    def _alliance_tag(value: Any) -> str | None:
        if not isinstance(value, str) or len(value) != 3 or not value.isalnum():
            return None
        return value

    @staticmethod
    def _nonnegative_int(value: Any) -> int | None:
        if isinstance(value, bool):
            return None
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return None
        return parsed if parsed >= 0 else None

    async def get_player_by_fid(self, fid: str | int) -> dict[str, Any]:
        """Fetch player profile by Governor ID (fid)."""
        return await self._request("GET", f"/v1/players/by-fid/{fid}")

    async def get_kingdom_board(
        self,
        board_type: int | str,
        kid: int | str,
        limit: int = 100,
        resolve: bool = False,
    ) -> dict[str, Any]:
        """Fetch kingdom leaderboard for a board type."""
        return await self._request(
            "GET",
            f"/v1/leaderboards/kingdom/{board_type}",
            params={"kid": str(kid), "limit": str(limit), "resolve": str(resolve).lower()},
        )

    async def get_global_board(
        self,
        board_type: int | str,
        limit: int = 100,
        resolve: bool = False,
    ) -> dict[str, Any]:
        """Fetch global leaderboard for a board type."""
        return await self._request(
            "GET",
            f"/v1/leaderboards/global/{board_type}",
            params={"limit": str(limit), "resolve": str(resolve).lower()},
        )

    async def search_leaderboard(
        self,
        board_type: int | str,
        uid: str,
        kid: int | str,
        *,
        aid: int | str = 0,
        rank_id: int | str = 0,
    ) -> dict[str, Any]:
        """Search one player's leaderboard entry."""
        return await self._request(
            "GET",
            "/v1/leaderboards/search",
            params={
                "type": str(board_type),
                "uid": str(uid),
                "kid": str(kid),
                "aid": str(aid),
                "rank_id": str(rank_id),
            },
        )

    async def get_kingdom_castle(
        self,
        kid: int | str,
        *,
        history: bool = True,
        kvk: bool = False,
        resolve: bool = False,
        aid: int | str | None = None,
    ) -> dict[str, Any]:
        """Fetch a kingdom's castle snapshot (``KingdomCastle``).

        Current king and castle owner (``owner_kid``/``foreign_owner``); with
        ``history`` the reign log and per-king tally; with ``kvk`` the ruling
        alliance's cross-kingdom wins (one extra gateway lookup; ``aid`` overrides
        the alliance); with ``resolve`` each tallied king's present-day identity.
        """
        params = {
            "history": self._bool_param(history),
            "kvk": self._bool_param(kvk),
            "resolve": self._bool_param(resolve),
        }
        if aid is not None:
            params["aid"] = str(aid)
        return await self._request("GET", f"/v1/kingdoms/{kid}/castle", params=params)

    async def get_kingdom_kings(self, kid: int | str, *, resolve: bool = False) -> dict[str, Any]:
        """Fetch a kingdom's throne reign history and per-player king tally."""
        return await self._request(
            "GET",
            f"/v1/kingdoms/{kid}/kings",
            params={"resolve": self._bool_param(resolve)},
        )

    async def get_player_reigns(
        self,
        uid: int | str,
        *,
        kid: int | str | None = None,
        resolve: bool = False,
    ) -> dict[str, Any]:
        """Fetch one player's reign tally from a kingdom's hall.

        Without ``kid`` the API reads the player's home-kingdom hall, which does
        not include conquests of other kingdoms (there is no global index).
        """
        params = {"resolve": self._bool_param(resolve)}
        if kid is not None:
            params["kid"] = str(kid)
        return await self._request("GET", f"/v1/players/{uid}/reigns", params=params)

    # --- KvK (docs/kingshot-data-api.md, "KvK details") ---------------------------------
    # ``/v1/kvk/matchups`` reads the API's ledger only. The three per-kingdom routes may
    # log a character in to the kingdom ("live"), which costs the API's operator a login:
    # services/kvk_tracker.py calls them sparingly, around the event only.

    async def get_kvk_matchups(self, *, season: int | None = None, kid: int | str | None = None) -> dict[str, Any]:
        """Every pairing of a season on record (the newest season without ``season``)."""
        params: dict[str, str] = {}
        if season is not None:
            params["season"] = str(season)
        if kid is not None:
            params["kid"] = str(kid)
        return await self._request("GET", "/v1/kvk/matchups", params=params)

    async def get_kingdom_kvk(self, kid: int | str, *, refresh: bool = False) -> dict[str, Any]:
        """A kingdom's pairing this season: from the ledger while it runs, else live."""
        return await self._request("GET", f"/v1/kingdoms/{kid}/kvk", params={"refresh": self._bool_param(refresh)})

    async def get_kingdom_kvk_prep(self, kid: int | str, *, refresh: bool = False) -> dict[str, Any]:
        """A kingdom's preparation points against its opponent, per day and in total."""
        return await self._request(
            "GET", f"/v1/kingdoms/{kid}/kvk/prep", params={"refresh": self._bool_param(refresh)}
        )

    async def get_kvk_leaderboard(self, kid: int | str, *, rtype: int, limit: int = 100) -> dict[str, Any]:
        """A KvK match's personal top N of both kingdoms (always live, never stored by the API).

        ``rtype`` 1–5 are the boards of preparation days 1–5.
        """
        return await self._request(
            "GET",
            f"/v1/kingdoms/{kid}/kvk/leaderboard",
            params={"rtype": str(rtype), "limit": str(max(1, min(500, int(limit))))},
        )

    @staticmethod
    def _bool_param(value: bool) -> str:
        return "true" if value else "false"

    def _build_headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self._api_key:
            headers["X-API-Key"] = self._api_key
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        require_api_key: bool = True,
        timeout: float | None = None,
        retry_on_timeout: bool = True,
    ) -> dict[str, Any]:
        if require_api_key and not self._api_key:
            logger.warning("KingShot Data API request blocked: missing API key")
            return {
                "success": False,
                "status_code": None,
                "error_code": "MISSING_API_KEY",
                "error_message": "KingShot Data API key is not configured.",
            }

        params = params or {}
        request_kwargs: dict[str, Any] = {"timeout": timeout} if timeout is not None else {}
        if json is not None:
            request_kwargs["json"] = json
        for attempt in range(1, self._max_retries + 1):
            try:
                client = await self.ensure_client()
                response = await client.request(method=method, url=path, params=params, **request_kwargs)
            # TransportError also covers RemoteProtocolError ("server disconnected" on a
            # reused keep-alive connection), which is as retryable as a network error.
            except httpx.TransportError as exc:
                if isinstance(exc, httpx.TimeoutException) and not retry_on_timeout:
                    # Only slow, server-paced calls opt out of timeout retries; callers fall back.
                    logger.warning("Timed out calling %s (not retried): %s", path, describe_error(exc))
                    return {
                        "success": False,
                        "status_code": None,
                        "error_code": "NETWORK_ERROR",
                        "error_message": f"Timed out: {exc}",
                    }
                if attempt >= self._max_retries:
                    logger.error("Network error after retries while calling %s: %s", path, describe_error(exc))
                    return {
                        "success": False,
                        "status_code": None,
                        "error_code": "NETWORK_ERROR",
                        "error_message": str(exc),
                    }

                await self._sleep_backoff(attempt)
                continue

            payload = self._safe_json(response)
            status_code = response.status_code
            if status_code == 200:
                return {
                    "success": True,
                    "status_code": status_code,
                    "data": payload,
                }

            if status_code in {401, 422}:
                error_code = "AUTH_ERROR" if status_code == 401 else "BAD_REQUEST"
                return {
                    "success": False,
                    "status_code": status_code,
                    "error_code": error_code,
                    "error_message": self._extract_error(payload, status_code),
                }

            if status_code in {502, 503, 504}:
                if attempt >= self._max_retries:
                    return {
                        "success": False,
                        "status_code": status_code,
                        "error_code": "GATEWAY_ERROR",
                        "error_message": self._extract_error(payload, status_code),
                    }

                await self._sleep_backoff(attempt)
                continue

            return {
                "success": False,
                "status_code": status_code,
                "error_code": "HTTP_ERROR",
                "error_message": self._extract_error(payload, status_code),
            }

        return {
            "success": False,
            "status_code": None,
            "error_code": "MAX_RETRIES_EXCEEDED",
            "error_message": "Request did not succeed after retrying.",
        }

    @staticmethod
    def _safe_json(response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            return {"raw": response.text}

    @staticmethod
    def _extract_error(payload: Any, status_code: int) -> str:
        """The API's own words, whichever of its error shapes it used (``detail``: FastAPI's)."""
        if isinstance(payload, dict):
            for key in ("error", "message", "detail"):
                if isinstance(payload.get(key), str) and payload[key].strip():
                    return payload[key]
        return f"HTTP {status_code}"

    @staticmethod
    async def _sleep_backoff(attempt: int) -> None:
        delay = 0.8 * (2 ** (attempt - 1))
        await asyncio.sleep(delay)
