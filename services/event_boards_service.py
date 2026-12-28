"""The rankings of a kingdom's special events: those that run now and those that ended lately.

``/leaderboard`` offers them in a second menu and the site's Rankings page in a group of its
own. One answer of Jeabslist (``/kingdoms/{kid}/events``, about 150 KB) holds every event with
its newest stored ranking. Only what is shown is kept from it, for an hour, and one read serves
everybody who asks about the kingdom meanwhile.

What to know about the source (docs/jeabslist/api-v1.md, a live answer of 2026-12-23):

- Its ``final: true`` means "the last ranking we have". One such ranking was read 26 minutes
  after the event began. The results are final only when they were read after the end
  (``EventBoard.is_final``); before that a ranking is shown with the time it was read.
- Some events rank several kingdoms together: the Fishing Tournament has 259 players of
  kingdom 830 among its 500, the preparation of a KvK has both sides. Only the kingdom's own
  players are kept. The Strongest Governor also says it is of a group of kingdoms, but its rows
  name no kingdom and are the kingdom's own top, so they all stay.
- An event of two days comes back under another number (Officer Project is 2400013 and
  2400014), and the same number comes back later. A run is known by its number and its start,
  and called by its name.
- A row may lack the Governor ID, the name or the tag. Its ``uid`` is the game's internal
  number, which nobody knows as an ID: it is not read.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from services.leaderboard_service import Board, BoardEntry, BoardSnapshot
from services.text_utils import positive_int

logger = logging.getLogger(__name__)

# Why there are no rankings, in the words of the site's copies (services/game_snapshots.py).
UNAVAILABLE, NOT_TRACKED = "unavailable", "not_tracked"

UNIT = "points"
MAX_ENTRIES = 100
# The place whose score the source gives for most events: the last one with a better reward.
CUTOFF_RANK = 200
# From this first score on, scores are shortened as the game does (2.75M); lower ones are whole (28,834).
SHORTENED_FROM = 1_000_000
# Rankings over more than one kingdom: a group of them, or the two of a KvK.
SHARED_SCOPES = frozenset({"group", "match"})
# The source may leave out a name. This one it gives only while the event is still to come.
KNOWN_NAMES = {2305001: "Kingdom of Power"}
NO_NAME = "Special event"


@dataclass(frozen=True, slots=True)
class EventEntry:
    """One player of an event's ranking. ``score`` is None when it could not be read."""

    rank: int
    score: int | None
    name: str = ""
    tag: str = ""
    # The Governor ID; "" when the source does not know it.
    player_id: str = ""


@dataclass(frozen=True, slots=True)
class EventBoard:
    """The ranking of one run of an event."""

    event_id: int
    name: str
    start: datetime
    end: datetime
    # When the source read the ranking in the game; None when it does not say.
    captured_at: datetime | None
    entries: tuple[EventEntry, ...]
    # The score of the 200th place, where the source gives it.
    top_200: int | None = None
    # The game ranks several kingdoms together here: other kingdoms' players were left out and
    # the places counted anew.
    own_players_only: bool = False

    @property
    def key(self) -> str:
        """Names this run in a menu and in an address of the site."""
        return f"{self.event_id}-{int(self.start.timestamp())}"

    @property
    def is_final(self) -> bool:
        return self.captured_at is not None and self.captured_at >= self.end

    def is_running(self, now: datetime) -> bool:
        return now < self.end

    @property
    def last_day(self) -> datetime:
        """The last game day (UTC): an event ends when the day after it begins."""
        return self.end - timedelta(seconds=1)

    def snapshot(self, kingdom: int) -> BoardSnapshot:
        """The ranking in the shape of the other rankings, for whatever shows those."""
        first = max((entry.score or 0 for entry in self.entries), default=0)
        board = Board(0, self.name, UNIT, exact=first < SHORTENED_FROM)
        return BoardSnapshot(
            board=board,
            kingdom=kingdom,
            entries=[
                BoardEntry(
                    rank=entry.rank,
                    value=entry.score,
                    text=board.text(entry.score),
                    name=entry.name,
                    tag=entry.tag,
                    player_id=entry.player_id,
                )
                for entry in self.entries
            ],
            fetched_at=self.captured_at,
        )


@dataclass(frozen=True, slots=True)
class EventBoards:
    """A kingdom's event rankings, the running events first.

    None at all is no error: ``error`` is ``unavailable`` when they could not be read, and
    ``not_tracked`` when the source does not know the kingdom.
    """

    kingdom: int
    boards: tuple[EventBoard, ...] = ()
    error: str = ""


class EventBoardsService:
    """Reads and keeps the rankings of events; ``get_boards`` never raises."""

    CACHE_SECONDS = 60 * 60
    FAILED_SECONDS = 5 * 60
    CACHE_SIZE = 64
    # The API's client alone would try three times for 30 s each.
    READ_SECONDS = 40.0

    def __init__(self, data_service: Any, *, clock: Callable[[], datetime] | None = None):
        # ``services.jeabslist_service.JeabslistService``
        self._data = data_service
        self._clock = clock or (lambda: datetime.now(UTC))
        # kingdom -> (until when it is kept, what was read)
        self._kept: dict[int, tuple[datetime, EventBoards]] = {}
        self._reading: dict[int, asyncio.Task[EventBoards]] = {}

    async def get_boards(self, kingdom: int, *, wait: float | None = None) -> EventBoards:
        """The rankings of the kingdom's events; a failure is told in ``error``.

        ``wait``: how many seconds to wait for the API. A later answer is kept for the next
        time. None: until it has answered or failed.
        """
        kept = self._kept.get(kingdom)
        if kept is not None and self._clock() < kept[0]:
            return kept[1]
        reading = self._reading.get(kingdom)
        if reading is None:
            reading = self._reading[kingdom] = asyncio.create_task(self._read_and_keep(kingdom))
            reading.add_done_callback(lambda _: self._reading.pop(kingdom, None))
        # Not ``wait_for``: whoever stops waiting must not end the read others share.
        done, _ = await asyncio.wait([reading], timeout=wait)
        return reading.result() if done else EventBoards(kingdom, error=UNAVAILABLE)

    def kept_boards(self, kingdom: int) -> tuple[EventBoard, ...]:
        """The rankings in memory, however old, without asking the API."""
        kept = self._kept.get(kingdom)
        return kept[1].boards if kept is not None else ()

    async def _read_and_keep(self, kingdom: int) -> EventBoards:
        found = await self._read(kingdom)
        self._kept.pop(kingdom, None)
        while len(self._kept) >= self.CACHE_SIZE:
            self._kept.pop(next(iter(self._kept)))
        # That the API does not know the kingdom is an answer too.
        seconds = self.FAILED_SECONDS if found.error == UNAVAILABLE else self.CACHE_SECONDS
        self._kept[kingdom] = (self._clock() + timedelta(seconds=seconds), found)
        return found

    async def _read(self, kingdom: int) -> EventBoards:
        try:
            async with asyncio.timeout(self.READ_SECONDS):
                result = await self._data.get_kingdom_events(kingdom)
            if not result.get("success"):
                logger.warning("Could not read the events of kingdom %s: %s", kingdom, result.get("error_message"))
                unknown = result.get("error_code") == "NOT_FOUND"
                return EventBoards(kingdom, error=NOT_TRACKED if unknown else UNAVAILABLE)
            data = result.get("data")
            if not isinstance(data, dict) or not isinstance(data.get("events"), list):
                logger.warning("The answer about kingdom %s has no list of events", kingdom)
                return EventBoards(kingdom, error=UNAVAILABLE)
            return EventBoards(kingdom, parse_events(kingdom, data["events"], self._clock()))
        except Exception:
            logger.warning("Could not read the events of kingdom %s", kingdom, exc_info=True)
            return EventBoards(kingdom, error=UNAVAILABLE)


def parse_events(kingdom: int, events: list[Any], now: datetime) -> tuple[EventBoard, ...]:
    """The events that have a ranking: the running ones by their end, then the last ended first."""
    boards: dict[str, EventBoard] = {}
    for raw in events:
        board = _event_board(kingdom, raw) if isinstance(raw, dict) else None
        if board is not None:
            # Once each: Discord refuses a menu in which two options have the same value.
            boards.setdefault(board.key, board)
    running = sorted((board for board in boards.values() if board.is_running(now)), key=lambda board: board.end)
    ended = sorted((board for board in boards.values() if not board.is_running(now)), key=lambda board: board.end)
    return (*running, *reversed(ended))


def _event_board(kingdom: int, raw: dict[str, Any]) -> EventBoard | None:
    """One event with its ranking, or None when it has none (it began a moment ago)."""
    event_id, start, end = positive_int(raw.get("id")), _time(raw.get("start_ts")), _time(raw.get("end_ts"))
    board = raw.get("board")
    listed = board.get("entries") if isinstance(board, dict) else None
    if event_id is None or start is None or end is None or start >= end or not isinstance(listed, list):
        return None
    rows = [row for row in listed if isinstance(row, dict)]
    own = _own_rows(kingdom, board, rows)
    if not own:
        return None
    others = len(own) < len(rows)
    return EventBoard(
        event_id=event_id,
        name=_text(raw.get("name")) or KNOWN_NAMES.get(event_id, NO_NAME),
        start=start,
        end=end,
        captured_at=_time(board.get("captured_at")),
        # The rank in the answer counts the players of every kingdom in the ranking. Under a title
        # that names one kingdom it would skip numbers (1, 2, 5, 9), which reads as rows gone
        # missing. So where others were left out these are the places within the kingdom, and
        # whoever shows them says so (``own_players_only``).
        entries=tuple(
            _entry(row, index + 1 if others else positive_int(row.get("rank")) or index + 1)
            for index, row in enumerate(own[:MAX_ENTRIES])
        ),
        # For the same reason: the 200th of all the kingdoms is no place in this list.
        top_200=None if others else _cutoff(board.get("cutoff")),
        own_players_only=others,
    )


def _own_rows(kingdom: int, board: dict[str, Any], rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kids = board.get("kids")
    shared = board.get("scope") in SHARED_SCOPES or (isinstance(kids, list) and len(kids) > 1)
    if not shared or not any(positive_int(row.get("kingdom_id")) for row in rows):
        return rows
    return [row for row in rows if positive_int(row.get("kingdom_id")) == kingdom]


def _entry(row: dict[str, Any], rank: int) -> EventEntry:
    score = row.get("score")
    return EventEntry(
        rank=rank,
        score=int(score) if isinstance(score, (int, float)) and not isinstance(score, bool) else None,
        name=_text(row.get("name")),
        tag=_text(row.get("alliance")),
        player_id=str(positive_int(row.get("player_id")) or ""),
    )


def _cutoff(marks: Any) -> int | None:
    for mark in marks if isinstance(marks, list) else ():
        if isinstance(mark, dict) and mark.get("rank") == CUTOFF_RANK:
            return positive_int(mark.get("score"))
    return None


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _time(value: Any) -> datetime | None:
    seconds = positive_int(value)
    if seconds is None:
        return None
    try:
        return datetime.fromtimestamp(seconds, UTC)
    except (OverflowError, OSError, ValueError):
        return None
