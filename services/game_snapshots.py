"""Game data for the web site: the kingdom calendar, KvK history and the rankings.

The site's process never asks the game or kingshot.net (docs/web.md). When a page needs
game data the API reads the last copy the bot saved in ``game_data_snapshots``; when
there is none, or it is older than its ``TTL``, the API queues a ``game.refresh`` job and
the bot fetches it through the services the Discord commands use (with their own caches),
then saves it here. The page shows the copy it has and asks again a few seconds later.

Copies are small JSON documents, one per ``key``:

- ``calendar:<kingdom>``: the events of this and next week, and the kingdom's group in the
  next transfer (``calendar_payload``, ``services/transfer_service.py``);
- ``kvk:<kingdom>``: a kingdom's KvK record and history, with the preparation points and
  the newest KvK's details the worker keeps (``kvk_payload``, ``services/kvk_tracker.py``),
  and the next KvK until its opponent is drawn (``services/kvk_forecast_service.py``);
- ``kvk-compare:<kingdom>:<opponent>``: two kingdoms side by side (``compare_payload``);
- ``leaderboard:<board>:<kingdom>``: the top 100 of a ranking (``board_payload``);
- ``event-boards:<kingdom>``: the top 100 of each special event that runs or ended lately
  (``event_boards_payload``, ``services/event_boards_service.py``);
- ``player-history:<Governor ID>``: a player's power and kills over 90 days and their KvK
  preparations (``player_history_payload``, ``services/player_history_service.py``).

A failed fetch is saved too (``error``), so a page does not queue a job a second for a
source that is down: the next try is after ``RETRY_AFTER``. Copies nobody asked for in
``KEEP`` are deleted when the bot saves the next one.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
from typing import Any
from collections.abc import Callable

from sqlalchemy import delete, select

from db.models import GameDataSnapshot
from services.event_boards_service import EventBoard, EventBoards
from services.kvk_forecast_service import KvkForecast
from services.leaderboard_service import BOARDS_BY_TYPE, BoardEntry
from services.player_history_service import Change, PlayerHistory
from services.transactions import run_db_operation

CALENDAR, KVK, KVK_COMPARE, LEADERBOARD = "calendar", "kvk", "kvk-compare", "leaderboard"
PLAYER_HISTORY = "player-history"
EVENT_BOARDS = "event-boards"
TTL = {
    CALENDAR: timedelta(minutes=10),
    KVK: timedelta(minutes=30),
    KVK_COMPARE: timedelta(minutes=30),
    # The source reads a ranking in the game once a day at most.
    LEADERBOARD: timedelta(hours=1),
    # Two requests for one player, and little that changes within a day.
    PLAYER_HISTORY: timedelta(hours=24),
    # The source reads the rankings of events about once a day too, and one copy holds them all.
    EVENT_BOARDS: timedelta(hours=3),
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


def valid_player(value: Any) -> bool:
    """Whether ``value`` can be a Governor ID, as the list stores it."""
    return isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 20


def calendar_key(kingdom: int) -> str:
    return f"{CALENDAR}:{kingdom}"


def kvk_key(kingdom: int) -> str:
    return f"{KVK}:{kingdom}"


def compare_key(kingdom: int, opponent: int) -> str:
    return f"{KVK_COMPARE}:{kingdom}:{opponent}"


def board_key(board: int, kingdom: int) -> str:
    return f"{LEADERBOARD}:{board}:{kingdom}"


def player_history_key(player_id: str) -> str:
    return f"{PLAYER_HISTORY}:{player_id}"


def event_boards_key(kingdom: int) -> str:
    return f"{EVENT_BOARDS}:{kingdom}"


def request_for(key: str) -> dict[str, Any] | None:
    """The job payload that refreshes ``key`` (the inverse of the ``*_key`` functions)."""
    parts = key.split(":")
    try:
        if parts[0] in (CALENDAR, KVK, EVENT_BOARDS) and len(parts) == 2:
            return {"what": parts[0], "kingdom": int(parts[1])}
        if parts[0] == KVK_COMPARE and len(parts) == 3:
            return {"what": KVK_COMPARE, "kingdom": int(parts[1]), "opponent": int(parts[2])}
        if parts[0] == LEADERBOARD and len(parts) == 3:
            request = {"what": LEADERBOARD, "board": int(parts[1]), "kingdom": int(parts[2])}
            # Copies of rankings that are gone (all kingdoms, Alliance Kills) may still be saved.
            return request if key_for(request) else None
        if parts[0] == PLAYER_HISTORY and len(parts) == 2:
            return {"what": PLAYER_HISTORY, "player": parts[1]}
    except ValueError:
        return None
    return None


def key_for(request: Any) -> str | None:
    """The key a job payload refreshes, or None when the payload is not a valid request."""
    if not isinstance(request, dict):
        return None
    what, kingdom = request.get("what"), request.get("kingdom")
    if what in (CALENDAR, KVK) and valid_kingdom(kingdom):
        return calendar_key(kingdom) if what == CALENDAR else kvk_key(kingdom)
    if what == EVENT_BOARDS and valid_kingdom(kingdom):
        return event_boards_key(kingdom)
    if what == KVK_COMPARE and valid_kingdom(kingdom) and valid_kingdom(request.get("opponent")):
        if request["opponent"] == kingdom:
            return None
        return compare_key(kingdom, request["opponent"])
    board = request.get("board")
    if what == LEADERBOARD and valid_kingdom(kingdom) and isinstance(board, int) and not isinstance(board, bool):
        if board in BOARDS_BY_TYPE:
            return board_key(board, kingdom)
    if what == PLAYER_HISTORY and valid_player(request.get("player")):
        return player_history_key(request["player"])
    return None


def ttl_of(key: str) -> timedelta:
    return TTL.get(key.split(":", 1)[0], timedelta(minutes=10))


# ------------------------------------------------------------------ copies


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


@dataclass(frozen=True)
class Snapshot:
    key: str
    payload: dict[str, Any] | None
    fetched_at: datetime | None
    checked_at: datetime
    error: str | None

    def is_fresh(self, now: datetime) -> bool:
        return self.payload is not None and self.fetched_at is not None and now - self.fetched_at < ttl_of(self.key)

    def failed_recently(self, now: datetime) -> bool:
        return self.error is not None and now - self.checked_at < RETRY_AFTER

    @classmethod
    def from_row(cls, row: GameDataSnapshot) -> Snapshot:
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


async def read_snapshot(session, key: str) -> Snapshot | None:
    row = (await session.execute(select(GameDataSnapshot).where(GameDataSnapshot.key == key))).scalar_one_or_none()
    return Snapshot.from_row(row) if row is not None else None


class SnapshotStore:
    """The bot's side: save what it fetched, or why it could not."""

    def __init__(self, db_manager, *, clock: Callable[[], datetime] | None = None):
        self._db = db_manager
        self._clock = clock or (lambda: datetime.now(UTC))

    def now(self) -> datetime:
        return self._clock()

    async def get(self, key: str) -> Snapshot | None:
        async with self._db.session() as session:
            return await read_snapshot(session, key)

    async def save(self, key: str, payload: dict[str, Any] | None, error: str | None = None) -> None:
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


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def transfer_group_payload(transfer: Any) -> dict[str, Any] | None:
    """A ``NextTransfer`` as the page reads it, or None when there is nothing to show."""
    if transfer is None:
        return None
    return {
        "firstKingdom": transfer.first_kingdom,
        "lastKingdom": transfer.last_kingdom,
        "kingdomsExpected": transfer.kingdoms_expected,
        "powerLimit": transfer.power_limit,
        "powerLimitExpected": transfer.power_limit_expected,
        "place": transfer.place,
        "places": transfer.places,
        "leadingChance": transfer.leading_chance,
    }


def calendar_payload(calendar: Any, transfer: Any = None) -> dict[str, Any]:
    """A ``KingdomCalendar`` as the Calendar page reads it. Times are UTC: a game day
    runs from 00:00 UTC, and the page shows them in the server's timezone. ``transfer``: the
    kingdom's group in the transfer the calendar counts down to (``NextTransfer``)."""

    def status(value: Any) -> dict[str, Any] | None:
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
        "transferGroup": transfer_group_payload(transfer),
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
    # Both sides' preparation points, where Jeabslist knew them (kvk_tracker).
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


def forecast_payload(forecast: KvkForecast | None) -> dict[str, Any] | None:
    """The next KvK as the page reads it, or None when there is nothing to show."""
    if forecast is None:
        return None
    return {
        "drawAt": _iso(forecast.draw_at),
        "prepStart": _iso(forecast.prep_start),
        "battleAt": _iso(forecast.battle_at),
        "lowest": forecast.lowest,
        "highest": forecast.highest,
        "closest": list(forecast.closest),
    }


def kvk_payload(
    summary: dict[str, Any], details: dict[str, Any] | None = None, forecast: KvkForecast | None = None
) -> dict[str, Any]:
    """The record and history; ``details``: the newest KvK from Jeabslist
    (``kvk_tracker.details_payload``), which the page shows when it is recent; ``forecast``:
    the next one, which it shows until the draw."""
    payload = kvk_summary(summary)
    payload["details"] = details
    payload["forecast"] = forecast_payload(forecast)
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


def _board_entry(entry: BoardEntry) -> dict[str, Any]:
    return {"rank": entry.rank, "name": entry.name, "tag": entry.tag, "text": entry.text, "value": entry.value}


def event_boards_payload(found: EventBoards) -> dict[str, Any]:
    """The rankings of a kingdom's events as the Rankings page reads them; none is no failure.

    Whether an event still runs is for the page to say by its ``end``: the copy lives for hours.
    """

    def event(board: EventBoard) -> dict[str, Any]:
        return {
            "key": board.key,
            "name": board.name,
            "start": _iso(board.start),
            "end": _iso(board.end),
            "capturedAt": _iso(board.captured_at),
            "final": board.is_final,
            "top200": board.top_200,
            "ownPlayersOnly": board.own_players_only,
            "entries": [
                {**_board_entry(entry), "playerId": entry.player_id} for entry in board.snapshot(found.kingdom).entries
            ],
        }

    return {"kingdom": found.kingdom, "events": [event(board) for board in found.boards]}


def board_payload(snapshot: Any) -> dict[str, Any]:
    """A ``BoardSnapshot`` (the top 100) as the Leaderboard page reads it. ``fetchedAt`` is when
    the source read it in the game, None when it does not say; a player's row has ``playerId``,
    their Governor ID or "", by which the page finds the visitor's own accounts."""
    board = snapshot.board
    return {
        "board": board.type,
        "name": board.name,
        "unit": board.unit,
        "alliance": board.alliance,
        "kingdom": snapshot.kingdom,
        "fetchedAt": _iso(snapshot.fetched_at),
        "entries": [
            {**_board_entry(entry), **({} if board.alliance else {"playerId": entry.player_id})}
            for entry in snapshot.entries
        ],
    }


def player_history_payload(history: PlayerHistory) -> dict[str, Any]:
    """A ``PlayerHistory`` as the player drawer reads it."""

    def change(value: Change | None) -> dict[str, int] | None:
        return {"by": value.by, "days": value.days} if value is not None else None

    return {
        "since": _iso(history.since),
        "until": _iso(history.until),
        "readings": [
            {"at": _iso(reading.at), "power": reading.power, "kills": reading.kills} for reading in history.readings
        ],
        "powerChange": change(history.power_change),
        "killsChange": change(history.kills_change),
        "preparations": [
            {
                "season": preparation.season,
                "battleDay": preparation.battle_day.isoformat() if preparation.battle_day else None,
                "kingdom": preparation.kingdom,
                "opponent": preparation.opponent,
                "points": preparation.points,
                "atLeast": preparation.at_least,
                "rank": preparation.rank,
            }
            for preparation in history.preparations
        ],
    }


def calendar_from_payload(payload: dict[str, Any] | None) -> Any:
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
        fetched_at=datetime.now(UTC),
        current_week=int(payload.get("currentWeek") or 0),
        events=tuple(events),
    )
