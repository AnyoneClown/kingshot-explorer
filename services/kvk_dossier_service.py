"""KvK prep dossier: everything worth knowing about two kingdoms before a KvK.

Per kingdom (cached together for ``CACHE_TTL_SECONDS``), from three reads of the Jeabslist API:

- the kingdom itself (``get_kingdom``): its grade, the strongest alliances, the first players by power;
- its top players by kills (ranking 4);
- its KvK record (``get_kvk_record``): the castles it took and lost, and who became king the
  last time one changed hands. This is history: nobody can say who holds a castle now;

and the kingshot.net KvK match history summary (``KVKService``).

Per ordered kingdom pair: kingshot.net direct (head-to-head) match history.

Every source is fetched independently with its own timeout; a failed source becomes
an ``{"ok": False, "error": ...}`` section instead of failing the dossier. Results
with a failed section are cached briefly so a recovering source is retried soon.
Concurrent requests for the same kingdom share one in-flight load. A kingdom the API does not
know is an answer, not a failure: its sections are empty.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any
from collections.abc import Awaitable, Callable

from services.text_utils import positive_int

logger = logging.getLogger(__name__)

KILL_COUNT_BOARD = 4

KINGDOM_SECTIONS = ("castle", "alliances", "top_power", "top_kills", "kvk_history")

_ERROR_LABELS = {
    "MISSING_API_KEY": "API not configured",
    "AUTH_ERROR": "API token rejected",
    "PREMIUM_REQUIRED": "not covered by the API plan",
    "FORBIDDEN": "access refused",
    "BAD_REQUEST": "request rejected",
    "RATE_LIMITED": "too many requests",
    "DAILY_LIMIT": "today's requests are used up",
    "GATEWAY_ERROR": "API error",
    "NETWORK_ERROR": "network error",
    "BAD_ANSWER": "unexpected response",
}


def section_ok(data: Any) -> dict[str, Any]:
    return {"ok": True, "data": data, "error": None}


def section_error(message: str) -> dict[str, Any]:
    return {"ok": False, "data": None, "error": message}


class KvKDossierService:
    """Build and cache KvK prep dossiers from Jeabslist and kingshot.net."""

    CACHE_TTL_SECONDS = 600.0
    PARTIAL_CACHE_TTL_SECONDS = 60.0
    SOURCE_TIMEOUT_SECONDS = 25.0
    MAX_CACHE_ENTRIES = 128
    TOP_LIMIT = 5
    RECENT_DIRECT_MATCHES = 3

    def __init__(
        self,
        kingshot_data_service: Any,
        kvk_service: Any,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._data = kingshot_data_service
        self._kvk = kvk_service
        self._clock = clock
        self._cache: dict[tuple, tuple[float, Any]] = {}
        self._inflight: dict[tuple, asyncio.Task] = {}

    async def build_dossier(self, kingdom_a: int, kingdom_b: int) -> dict[str, Any]:
        """Assemble both kingdoms' intel and their direct match history."""
        intel_a, intel_b, head_to_head = await asyncio.gather(
            self.get_kingdom_intel(kingdom_a),
            self.get_kingdom_intel(kingdom_b),
            self.get_head_to_head(kingdom_a, kingdom_b),
        )
        return {"kingdom_a": intel_a, "kingdom_b": intel_b, "head_to_head": head_to_head}

    async def get_kingdom_intel(self, kid: int) -> dict[str, Any]:
        return await self._cached(
            ("kingdom", int(kid)),
            lambda: self._load_kingdom(int(kid)),
            lambda intel: all(intel[name]["ok"] for name in KINGDOM_SECTIONS),
        )

    async def get_head_to_head(self, kingdom_a: int, kingdom_b: int) -> dict[str, Any]:
        return await self._cached(
            ("head_to_head", int(kingdom_a), int(kingdom_b)),
            lambda: self._guard("KvK head-to-head", self._load_head_to_head(int(kingdom_a), int(kingdom_b))),
            lambda section: section["ok"],
        )

    # ------------------------------------------------------------------ cache

    async def _cached(
        self,
        key: tuple,
        loader: Callable[[], Awaitable[Any]],
        is_complete: Callable[[Any], bool],
    ) -> Any:
        entry = self._cache.get(key)
        if entry is not None and entry[0] > self._clock():
            return entry[1]

        task = self._inflight.get(key)
        if task is None:
            task = asyncio.create_task(self._load_and_store(key, loader, is_complete))
            self._inflight[key] = task
        # A cancelled caller (e.g. an expired interaction) must not cancel the shared load.
        return await asyncio.shield(task)

    async def _load_and_store(
        self,
        key: tuple,
        loader: Callable[[], Awaitable[Any]],
        is_complete: Callable[[Any], bool],
    ) -> Any:
        try:
            value = await loader()
            ttl = self.CACHE_TTL_SECONDS if is_complete(value) else self.PARTIAL_CACHE_TTL_SECONDS
            self._store(key, value, ttl)
            return value
        finally:
            self._inflight.pop(key, None)

    def _store(self, key: tuple, value: Any, ttl: float) -> None:
        now = self._clock()
        for stale in [cached for cached, (expires, _) in self._cache.items() if expires <= now]:
            del self._cache[stale]
        while len(self._cache) >= self.MAX_CACHE_ENTRIES:
            self._cache.pop(next(iter(self._cache)))
        self._cache[key] = (now + ttl, value)

    async def _guard(self, label: str, work: Awaitable[dict[str, Any]]) -> dict[str, Any]:
        """Bound one source by time and turn any failure into an error section."""
        try:
            async with asyncio.timeout(self.SOURCE_TIMEOUT_SECONDS):
                return await work
        except TimeoutError:
            logger.warning("KvK dossier source timed out: %s", label)
            return section_error("timed out")
        except Exception:
            logger.warning("KvK dossier source failed: %s", label, exc_info=True)
            return section_error("unexpected error")

    # ---------------------------------------------------------------- loaders

    async def _load_kingdom(self, kid: int) -> dict[str, Any]:
        overview, top_kills, castle, kvk_history = await asyncio.gather(
            self._guard(f"kingdom K{kid}", self._load_overview(kid)),
            self._guard(f"top kills K{kid}", self._load_kills(kid)),
            self._guard(f"castles K{kid}", self._load_castles(kid)),
            self._guard(f"KvK history K{kid}", self._load_kvk_history(kid)),
        )
        # One read gives both rankings, so they load or fail together.
        found = overview["data"] or {}
        return {
            "kid": kid,
            "fetched_at": int(time.time()),
            "grade": found.get("grade"),
            "castle": castle,
            "alliances": section_ok(found["alliances"]) if overview["ok"] else overview,
            "top_power": section_ok(found["top_power"]) if overview["ok"] else overview,
            "top_kills": top_kills,
            "kvk_history": kvk_history,
        }

    async def _read(self, method: str, *args: Any) -> tuple[dict[str, Any], str | None]:
        """What a read found (empty when the API does not know the kingdom), or why it failed."""
        if self._data is None:
            return {}, _ERROR_LABELS["MISSING_API_KEY"]
        result = await getattr(self._data, method)(*args)
        if not result.get("success"):
            return {}, None if result.get("error_code") == "NOT_FOUND" else self._error_label(result)
        payload = result.get("data")
        return (payload, None) if isinstance(payload, dict) else ({}, _ERROR_LABELS["BAD_ANSWER"])

    async def _load_overview(self, kid: int) -> dict[str, Any]:
        """The kingdom's grade, its strongest alliances and its first players by power."""
        payload, error = await self._read("get_kingdom", kid)
        if error:
            return section_error(error)
        # A 0 and an empty text mean that the API has not collected the value yet.
        alliances = [
            {
                "abbr": _text(alliance.get("abbr")),
                "name": _text(alliance.get("name")),
                "power": positive_int(alliance.get("power")),
            }
            for alliance in _rows(payload.get("alliances"))[: self.TOP_LIMIT]
        ]
        players = [
            {
                "rank": rank,
                "name": _text(player.get("name")),
                "abbr": _text(player.get("alliance_abbr")),
                "player_id": _player_id(player.get("id")),
                "score": positive_int(player.get("power")),
            }
            for rank, player in enumerate(_rows(payload.get("top_players"))[: self.TOP_LIMIT], 1)
        ]
        return section_ok({"grade": _text(payload.get("grade")), "alliances": alliances, "top_power": players})

    async def _load_kills(self, kid: int) -> dict[str, Any]:
        payload, error = await self._read("get_kingdom_board", KILL_COUNT_BOARD, kid)
        if error:
            return section_error(error)
        entries = _rows(payload.get("entries"))
        if payload and not entries and not payload.get("fetched_at"):
            # No rows and no date: the ranking was never read, which says nothing about the kingdom.
            return section_error("not collected yet")
        rows = [
            {
                "rank": positive_int(entry.get("rank")) or index,
                "name": _text(entry.get("name")),
                "abbr": _text(entry.get("alliance")),
                "player_id": _player_id(entry.get("player_id")),
                "score": positive_int(entry.get("score")),
            }
            for index, entry in enumerate(entries, 1)
        ]
        rows.sort(key=lambda row: row["rank"])
        return section_ok(rows[: self.TOP_LIMIT])

    async def _load_castles(self, kid: int) -> dict[str, Any]:
        """The castles the kingdom took and lost in KvK, and the last time one changed hands."""
        payload, error = await self._read("get_kvk_record", kid)
        if error:
            return section_error(error)
        record = payload.get("record") if isinstance(payload.get("record"), dict) else {}
        matches = sorted(_rows(payload.get("matches")), key=lambda match: str(match.get("date") or ""), reverse=True)
        last = None
        for index, match in enumerate(matches):
            loser, opponent = positive_int(match.get("castle_taken_from")), positive_int(match.get("opponent_kingdom_id"))
            if loser is None or opponent is None:
                continue
            king = match.get("conquering_king") if isinstance(match.get("conquering_king"), dict) else {}
            last = {
                "taken": loser != kid,
                "opponent": opponent,
                # The moment differs by source (the conquest, the battle's start, midnight): only the day is sure.
                "date": str(match.get("date") or "")[:10] or None,
                "king": _text(king.get("name")),
                "latest_kvk": index == 0,
            }
            break
        return section_ok(
            # A count here is a real one: it is made from the matches of the same answer.
            {"taken": _int(record.get("castles_taken")), "lost": _int(record.get("castles_lost")), "last": last}
        )

    async def _load_kvk_history(self, kid: int) -> dict[str, Any]:
        result = await self._kvk.get_kingdom_stats(kid)
        if not result.get("success"):
            return section_error("match history unavailable")
        summary = result.get("data") if isinstance(result.get("data"), dict) else {}
        return section_ok(_match_summary(summary, recent=1))

    async def _load_head_to_head(self, kingdom_a: int, kingdom_b: int) -> dict[str, Any]:
        result = await self._kvk.get_head_to_head(kingdom_a, kingdom_b)
        if not result.get("success"):
            return section_error("match history unavailable")
        data = result.get("data") if isinstance(result.get("data"), dict) else {}
        summary_a = data.get("kingdom_a") if isinstance(data.get("kingdom_a"), dict) else {}
        summary_b = data.get("kingdom_b") if isinstance(data.get("kingdom_b"), dict) else {}
        matches = [match for match in data.get("matches") or [] if isinstance(match, dict)]
        return section_ok(
            {
                "match_count": len(matches),
                "kingdom_a": _match_summary(summary_a, recent=0),
                "kingdom_b": _match_summary(summary_b, recent=0),
                "recent": matches[: self.RECENT_DIRECT_MATCHES],
            }
        )

    @staticmethod
    def _error_label(result: dict[str, Any]) -> str:
        label = _ERROR_LABELS.get(str(result.get("error_code")))
        if label:
            return label
        status_code = result.get("status_code")
        return f"HTTP {status_code}" if status_code else "request failed"


def _match_summary(summary: dict[str, Any], *, recent: int) -> dict[str, Any]:
    keys = ("matchCount", "wins", "losses", "prepWins", "prepLosses", "winRate", "prepWinRate", "currentStreak")
    result = {key: summary.get(key) for key in keys}
    history = summary.get("history") if isinstance(summary.get("history"), list) else []
    result["recent"] = [match for match in history if isinstance(match, dict)][:recent]
    return result


def _rows(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _player_id(value: Any) -> str | None:
    """A Governor ID as text; the API leaves it empty for a player it has not linked yet."""
    number = positive_int(value)
    return str(number) if number is not None else None


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None
