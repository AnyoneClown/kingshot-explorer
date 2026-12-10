"""Game data for the web site: the kingdom calendar, KvK history and the rankings.

The site's process never asks the game or kingshot.net (docs/web.md). When a page needs
game data the API reads the last copy the bot saved in ``game_data_snapshots``; when
there is none, or it is older than its ``TTL``, the API queues a ``game.refresh`` job and
the bot fetches it through the services the Discord commands use (with their own caches),
then saves it here. The page shows the copy it has and asks again a few seconds later.

Copies are small JSON documents, one per ``key``:

- ``calendar:<kingdom>``: the events of this and next week (``calendar_payload``);
- ``kvk:<kingdom>``: a kingdom's KvK record and history, with the preparation points and
  the newest KvK's details the worker keeps (``kvk_payload``, ``services/kvk_tracker.py``);
- ``kvk-compare:<kingdom>:<opponent>``: two kingdoms side by side (``compare_payload``);
- ``leaderboard:<board>:<kingdom or all>``: the top 100 of a ranking (``board_payload``).

A failed fetch is saved too (``error``), so a page does not queue a job a second for a
source that is down: the next try is after ``RETRY_AFTER``. Copies nobody asked for in
``KEEP`` are deleted when the bot saves the next one.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from sqlalchemy import delete, select

from db.models import GameDataSnapshot
from services.transactions import run_db_operation

CALENDAR, KVK, KVK_COMPARE, LEADERBOARD = "calendar", "kvk", "kvk-compare", "leaderboard"
TTL = {
    CALENDAR: timedelta(minutes=10),
    KVK: timedelta(minutes=30),
    KVK_COMPARE: timedelta(minutes=30),
    LEADERBOARD: timedelta(minutes=5),
}
# After a failed fetch the source is asked again no sooner than this.
RETRY_AFTER = timedelta(seconds=60)
# Copies not refreshed for this long are deleted.
KEEP = timedelta(days=7)
MAX_KINGDOM = 99999
# The KvK history kept in a copy (the newest first).
HISTORY_LIMIT = 50


# ------------------------------------------------------------------ keys


def valid_kingdom(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_KINGDOM


def calendar_key(kingdom: int) -> str:
    return f"{CALENDAR}:{kingdom}"


def kvk_key(kingdom: int) -> str:
    return f"{KVK}:{kingdom}"


def compare_key(kingdom: int, opponent: int) -> str:
    return f"{KVK_COMPARE}:{kingdom}:{opponent}"


def board_key(board: int, kingdom: Optional[int]) -> str:
    return f"{LEADERBOARD}:{board}:{kingdom if kingdom is not None else 'all'}"


def request_for(key: str) -> Optional[dict[str, Any]]:
    """The job payload that refreshes ``key`` (the inverse of the ``*_key`` functions)."""
    parts = key.split(":")
    try:
        if parts[0] in (CALENDAR, KVK) and len(parts) == 2:
            return {"what": parts[0], "kingdom": int(parts[1])}
        if parts[0] == KVK_COMPARE and len(parts) == 3:
            return {"what": KVK_COMPARE, "kingdom": int(parts[1]), "opponent": int(parts[2])}
        if parts[0] == LEADERBOARD and len(parts) == 3:
            return {"what": LEADERBOARD, "board": int(parts[1]), "kingdom": None if parts[2] == "all" else int(parts[2])}
    except ValueError:
        return None
    return None


def key_for(request: Any) -> Optional[str]:
    """The key a job payload refreshes, or None when the payload is not a valid request."""
    if not isinstance(request, dict):
        return None
    what, kingdom = request.get("what"), request.get("kingdom")
    if what in (CALENDAR, KVK) and valid_kingdom(kingdom):
        return calendar_key(kingdom) if what == CALENDAR else kvk_key(kingdom)
    if what == KVK_COMPARE and valid_kingdom(kingdom) and valid_kingdom(request.get("opponent")):
        if request["opponent"] == kingdom:
            return None
        return compare_key(kingdom, request["opponent"])
    board = request.get("board")
    if what == LEADERBOARD and isinstance(board, int) and not isinstance(board, bool):
        if kingdom is None or valid_kingdom(kingdom):
            return board_key(board, kingdom)
    return None


def ttl_of(key: str) -> timedelta:
    return TTL.get(key.split(":", 1)[0], timedelta(minutes=10))


# ------------------------------------------------------------------ copies


def _utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


@dataclass(frozen=True)
class Snapshot:
    key: str
    payload: Optional[dict[str, Any]]
    fetched_at: Optional[datetime]
    checked_at: datetime
    error: Optional[str]

    def is_fresh(self, now: datetime) -> bool:
        return self.payload is not None and self.fetched_at is not None and now - self.fetched_at < ttl_of(self.key)

    def failed_recently(self, now: datetime) -> bool:
        return self.error is not None and now - self.checked_at < RETRY_AFTER

    @classmethod
    def from_row(cls, row: GameDataSnapshot) -> "Snapshot":
        try:
            payload = json.loads(row.payload) if row.payload else None
        except ValueError:
            payload = None
        return cls(
            key=row.key,
            payload=payload if isinstance(payload, dict) else None,
            fetched_at=_utc(row.fetched_at),
            checked_at=_utc(row.checked_at),
            error=row.error,
        )


async def read_snapshot(session, key: str) -> Optional[Snapshot]:
    row = (await session.execute(select(GameDataSnapshot).where(GameDataSnapshot.key == key))).scalar_one_or_none()
    return Snapshot.from_row(row) if row is not None else None


class SnapshotStore:
    """The bot's side: save what it fetched, or why it could not."""

    def __init__(self, db_manager, *, clock: Callable[[], datetime] | None = None):
        self._db = db_manager
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def now(self) -> datetime:
        return self._clock()

    async def get(self, key: str) -> Optional[Snapshot]:
        async with self._db.session() as session:
            return await read_snapshot(session, key)

    async def save(self, key: str, payload: Optional[dict[str, Any]], error: Optional[str] = None) -> None:
        """Save a fresh copy, or (``payload`` None) a failed try that keeps the old copy."""
        now = self._clock()
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str) if payload is not None else None

        async def operation(session) -> None:
            row = (
                await session.execute(select(GameDataSnapshot).where(GameDataSnapshot.key == key).with_for_update())
            ).scalar_one_or_none()
            if row is None:
                row = GameDataSnapshot(key=key)
                session.add(row)
            if text is not None:
                row.payload = text
                row.fetched_at = now
            row.checked_at = now
            row.error = (error or None) if text is None else None
            if text is None and error is None:
                row.error = "unavailable"
            await session.execute(
                delete(GameDataSnapshot).where(GameDataSnapshot.checked_at < now - KEEP, GameDataSnapshot.key != key)
            )
            await session.flush()

        await run_db_operation(self._db, operation, retry_on_integrity_error=True)


# ------------------------------------------------------------------ what a copy holds


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.astimezone(timezone.utc).isoformat() if value is not None else None


def calendar_payload(calendar: Any) -> dict[str, Any]:
    """A ``KingdomCalendar`` as the Calendar page reads it. Times are UTC: a game day
    runs from 00:00 UTC, and the page shows them in the server's timezone."""

    def status(value: Any) -> Optional[dict[str, Any]]:
        if value is None:
            return None
        return {
            "kind": value.kind,
            "phase": value.phase,
            "phaseName": value.phase_name,
            "number": value.number,
            "target": _iso(value.target),
        }

    return {
        "kingdom": calendar.kingdom,
        "currentWeek": calendar.current_week,
        "includesNextWeek": calendar.includes_next_week,
        "kvk": status(calendar.kvk),
        "transfer": status(calendar.transfer),
        "events": [
            {
                "key": event.key,
                # What a server picks for its pings (services/calendar_ping_service.slot_of).
                "slot": event.key if event.phase == "event" else f"{event.key}:{event.phase}",
                "name": event.title,
                "phase": event.phase,
                "title": event.display_title,
                "category": event.category,
                "start": _iso(event.start),
                "end": _iso(event.end),
                "main": event.is_main,
                "estimated": event.estimated,
                "battle": event.is_battle,
                "dayOnly": event.day_precision,
            }
            for event in calendar.events
        ],
    }


_MATCH_FIELDS = (
    ("season_id", "season"),
    ("title", "title"),
    ("season_date", "date"),
    ("opponent", "opponent"),
    ("side", "side"),
    ("prepResult", "prep"),
    ("castleResult", "castle"),
    ("castle_captured", "castleCaptured"),
    # Both sides' preparation points, where the KingShot Data API knew them (kvk_tracker).
    ("prepPoints", "prepPoints"),
    ("opponentPrepPoints", "opponentPrepPoints"),
)
_SUMMARY_FIELDS = (
    "kingdom", "matchCount", "wins", "losses", "undecided", "winRate", "prepWins", "prepLosses",
    "prepWinRate", "attacks", "defenses", "castleCaptures", "defensesHeld", "currentStreak",
)


def _match(match: dict[str, Any]) -> dict[str, Any]:
    return {name: match.get(field) for field, name in _MATCH_FIELDS}


def kvk_summary(summary: dict[str, Any], history_limit: int = HISTORY_LIMIT) -> dict[str, Any]:
    """A kingdom's record (``KVKService.get_kingdom_stats``) with the fields the page shows."""
    result = {name: summary.get(name) for name in _SUMMARY_FIELDS}
    history = summary.get("history") if isinstance(summary.get("history"), list) else []
    result["history"] = [_match(match) for match in history[:history_limit] if isinstance(match, dict)]
    return result


def kvk_payload(summary: dict[str, Any], details: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """The record and history; ``details``: the newest KvK from the KingShot Data API
    (``kvk_tracker.details_payload``), which the page shows when it is recent."""
    payload = kvk_summary(summary)
    payload["details"] = details
    return payload


def compare_payload(data: dict[str, Any]) -> dict[str, Any]:
    """``KVKService.compare_kingdoms``: both records, who leads what, and their meetings."""
    head = data.get("head_to_head") if isinstance(data.get("head_to_head"), dict) else {}
    meetings = head.get("matches") if isinstance(head.get("matches"), list) else []
    return {
        "kingdomA": kvk_summary(data.get("kingdom_a") or {}, history_limit=10),
        "kingdomB": kvk_summary(data.get("kingdom_b") or {}, history_limit=10),
        "advantages": {name: winner for name, winner in (data.get("advantages") or {}).items()},
        "score": data.get("score") or {},
        "headToHead": {
            "available": bool(head.get("available")),
            "matches": [_match(match) for match in meetings[:20] if isinstance(match, dict)],
            "winsA": (head.get("kingdom_a") or {}).get("wins", 0),
            "winsB": (head.get("kingdom_b") or {}).get("wins", 0),
        },
    }


def board_payload(snapshot: Any) -> dict[str, Any]:
    """A ``BoardSnapshot`` (the top 100) as the Leaderboard page reads it."""
    board = snapshot.board
    return {
        "board": board.type,
        "name": board.name,
        "unit": board.unit,
        "alliance": board.alliance,
        "kingdom": snapshot.kingdom,
        "entries": [
            {"rank": entry.rank, "name": entry.name, "tag": entry.tag, "text": entry.text, "value": entry.value}
            for entry in snapshot.entries
        ],
    }


def calendar_from_payload(payload: Optional[dict[str, Any]]) -> Any:
    """The events of a saved calendar copy as ``KingdomCalendar`` (for the ping choices)."""
    from services.kingshot_calendar_service import CalendarEvent, KingdomCalendar

    if not isinstance(payload, dict):
        return None
    events = []
    for raw in payload.get("events") or ():
        try:
            events.append(
                CalendarEvent(
                    key=str(raw["key"]),
                    title=str(raw.get("name") or raw.get("title") or raw["key"]),
                    category=str(raw.get("category") or ""),
                    start=datetime.fromisoformat(raw["start"]),
                    end=datetime.fromisoformat(raw["end"]),
                    is_main=bool(raw.get("main")),
                    estimated=bool(raw.get("estimated")),
                    phase=str(raw.get("phase") or ("battle" if raw.get("battle") else "event")),
                    day_precision=bool(raw.get("dayOnly")),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return KingdomCalendar(
        kingdom=int(payload.get("kingdom") or 0),
        fetched_at=datetime.now(timezone.utc),
        current_week=int(payload.get("currentWeek") or 0),
        events=tuple(events),
    )
