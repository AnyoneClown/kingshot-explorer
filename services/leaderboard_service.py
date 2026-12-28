"""The ranking boards of a kingdom (the top 100 of each) from Jeabslist, ready to show.

``/leaderboard`` and the site's Rankings page read a board through this service. It knows
which boards exist and how each board's score is read (tower boards carry a band offset,
Town Center levels have Truegold names). The boards of players are the source's rankings;
the board of alliances is made from the kingdom's list of alliances, because the source has
no ranking of alliances, and none of all kingdoms either.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from collections.abc import Callable

from services.card_drawing import compact_number
from services.text_utils import positive_int

logger = logging.getLogger(__name__)

# Tower boards (types 21-26) encode the tower in the score: (type - 20) * 10000 + stages.
TOWER_BAND = 10_000

TOWN_CENTER_MAX_PLAIN_LEVEL = 30
TRUEGOLD_STEP = 5

# Why a board could not be shown (``BoardSnapshot.error``); whoever shows it finds the words.
COULD_NOT_LOAD, NOT_COLLECTED, UNKNOWN_KINGDOM = "could_not_load", "not_collected", "unknown_kingdom"


@dataclass(frozen=True)
class Board:
    """One ranking board. ``type`` is the game's board number."""

    type: int
    name: str
    unit: str
    alliance: bool = False
    # Small scores are printed whole (3,019); the rest are shortened (772.55M).
    exact: bool = False
    town_center: bool = False

    @property
    def band(self) -> int:
        return (self.type - 20) * TOWER_BAND if 21 <= self.type <= 26 else 0

    def value(self, score: Any) -> float | None:
        """The number players see in the game, or None when the score is unreadable."""
        number = _number(score)
        if number is None:
            return None
        if self.band and number >= self.band:
            number -= self.band
        return number

    def text(self, value: float | None) -> str:
        if value is None:
            return "–"
        if self.town_center:
            return town_center_label(int(value))
        if self.exact:
            return f"{int(value):,}"
        return compact_number(value)


# In the order they are offered. A Discord menu holds 25 at most, so the power of buildings (10),
# of technology (11) and of heroes without gear (12) is left out, and types 27 and 28 (a seasonal
# activity) are empty outside their season. Alliance Kills (2) has no source.
BOARDS: tuple[Board, ...] = (
    Board(3, "Personal Power", "power"),
    Board(4, "Kill Count", "kills"),
    Board(1, "Alliance Power", "alliance power", alliance=True),
    Board(5, "Town Center Level", "level", town_center=True),
    Board(19, "Transfer Score", "transfer score"),
    Board(9, "Troops Power", "troops power"),
    Board(8, "Heroes' Total Power", "all heroes"),
    Board(7, "Hero Power", "strongest hero"),
    Board(13, "Hero Gear Power", "hero gear power"),
    Board(14, "Governor Gear Power", "governor gear power"),
    Board(15, "Governor Charm Power", "governor charm power"),
    Board(16, "Total Pet Power", "pet power"),
    Board(29, "Master Total Power", "master power"),
    Board(18, "Island Prosperity", "prosperity", exact=True),
    Board(6, "Rebel Conquest", "stage", exact=True),
    Board(20, "Mystic Trial", "total stages", exact=True),
    Board(21, "Coliseum", "stages", exact=True),
    Board(22, "Forest of Life", "stages", exact=True),
    Board(23, "Crystal Cave", "stages", exact=True),
    Board(24, "Knowledge Nexus", "stages", exact=True),
    Board(25, "Molten Fort", "stages", exact=True),
    Board(26, "Radiant Spire", "stages", exact=True),
)
BOARDS_BY_TYPE = {board.type: board for board in BOARDS}
DEFAULT_BOARD = BOARDS[0]


def town_center_label(level: int) -> str:
    """``28``, ``30-2``, ``TG3`` or ``TG3-4``: a Town Center level as the game names it.

    Above level 30 every fifth level is a Truegold level and the four between are its
    steps: 35 is TG1, 40 is TG2, 70 is TG8.
    """
    if level <= TOWN_CENTER_MAX_PLAIN_LEVEL:
        return str(level)
    truegold, step = divmod(level - TOWN_CENTER_MAX_PLAIN_LEVEL, TRUEGOLD_STEP)
    base = f"TG{truegold}" if truegold else str(TOWN_CENTER_MAX_PLAIN_LEVEL)
    return f"{base}-{step}" if step else base


def town_center_name(level: Any) -> str | None:
    """``town_center_label`` of a stored level (``"55"``, ``"TG3"``, None): what is no number stays as it is."""
    text = str(level).strip() if level is not None else ""
    return town_center_label(int(text)) if text.isascii() and text.isdigit() else text or None


@dataclass
class BoardEntry:
    """One row of a board: a player, or an alliance on the board of alliances."""

    rank: int
    value: float | None
    text: str
    name: str = ""
    tag: str = ""
    # The player's Governor ID; "" when the source does not know it, and for an alliance.
    player_id: str = ""
    # On the board of alliances only.
    alliance_id: int | None = None


@dataclass
class BoardSnapshot:
    """A board of one kingdom as it was read.

    ``error`` says why there is nothing to show: ``could_not_load``, ``not_collected`` (the source
    has never read this board) or ``unknown_kingdom``. ``empty`` is no error: the board exists and
    has no rows now, as a seasonal one between its seasons.
    """

    board: Board
    kingdom: int
    entries: list[BoardEntry] = field(default_factory=list)
    error: str = ""
    empty: bool = False
    # With ``error``: the source answered, and it knows no such kingdom.
    unknown_kingdom: bool = False
    # When the source read the board in the game; None when it does not say.
    fetched_at: datetime | None = None

    @property
    def title(self) -> str:
        return f"Kingdom {self.kingdom} · {self.board.name}"


class LeaderboardService:
    """Reads boards and keeps them for a while."""

    # The source reads a board in the game once a day at most, so asking sooner brings nothing new.
    CACHE_SECONDS = 30 * 60.0
    CACHE_SIZE = 128
    # A ranking that has not come after this long is reported as unavailable (the API's
    # client alone would try three times for 30 s each).
    BOARD_SECONDS = 35.0

    def __init__(self, kingshot_data_service, *, clock: Callable[[], float] = time.monotonic):
        self._data = kingshot_data_service
        self._clock = clock
        self._boards: dict[tuple[int, int], tuple[float, BoardSnapshot]] = {}
        # Boards on their way: whoever asks for the same one meanwhile gets the same answer.
        self._fetching: dict[tuple[int, int], asyncio.Task[BoardSnapshot]] = {}

    async def get_board(self, board: Board, kingdom: int) -> BoardSnapshot:
        """The board of ``kingdom``; a failure is told in its ``error``, never raised."""
        key = (board.type, kingdom)
        cached = self._boards.get(key)
        if cached is not None and self._clock() - cached[0] < self.CACHE_SECONDS:
            return cached[1]
        fetching = self._fetching.get(key)
        if fetching is None:
            fetching = self._fetching[key] = asyncio.create_task(self._fetch_and_keep(key, board, kingdom))
            fetching.add_done_callback(lambda _: self._fetching.pop(key, None))
        # Someone who gives up waiting does not take the answer from the others.
        return await asyncio.shield(fetching)

    def known_players(self, kingdom: int) -> list[BoardEntry]:
        """The named players of the kingdom's rankings in memory, each once, the first places first.

        A ranking past its time counts too: the Governor ID of a player never changes.
        """
        known: dict[str, BoardEntry] = {}
        # The last read ranking first: it has the newest name of a player.
        for (_, ranked_kingdom), (_, snapshot) in reversed(self._boards.items()):
            if ranked_kingdom == kingdom:
                for entry in snapshot.entries:
                    if entry.player_id and entry.name:
                        known.setdefault(entry.player_id, entry)
        return sorted(known.values(), key=lambda entry: entry.rank)

    async def _fetch_and_keep(self, key: tuple[int, int], board: Board, kingdom: int) -> BoardSnapshot:
        snapshot = await self._fetch(board, kingdom)
        # An empty board and an unknown kingdom are answers too; only a failed read is tried again.
        if not snapshot.error or snapshot.unknown_kingdom:
            self._boards.pop(key, None)
            while len(self._boards) >= self.CACHE_SIZE:
                self._boards.pop(next(iter(self._boards)))
            self._boards[key] = (self._clock(), snapshot)
        return snapshot

    async def _fetch(self, board: Board, kingdom: int) -> BoardSnapshot:
        snapshot = BoardSnapshot(board=board, kingdom=kingdom)
        try:
            async with asyncio.timeout(self.BOARD_SECONDS):
                if board.alliance:
                    result = await self._data.get_ranked_alliances(kingdom)
                else:
                    result = await self._data.get_kingdom_board(board.type, kingdom)
        except Exception:
            logger.warning("Could not fetch board %s for kingdom %s", board.type, kingdom, exc_info=True)
            snapshot.error = COULD_NOT_LOAD
            return snapshot
        if not result.get("success"):
            message = result.get("error_message")
            logger.warning("Board %s for kingdom %s failed: %s", board.type, kingdom, message)
            # A 404 is about the kingdom, unless it says that the source dropped this board.
            if result.get("error_code") == "NOT_FOUND" and message != "unknown_board_type":
                snapshot.unknown_kingdom = True
                snapshot.error = UNKNOWN_KINGDOM
            else:
                snapshot.error = COULD_NOT_LOAD
            return snapshot

        payload = result.get("data")
        rows = payload.get("alliances" if board.alliance else "entries") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            logger.warning("Board %s for kingdom %s came without its rows", board.type, kingdom)
            snapshot.error = COULD_NOT_LOAD
            return snapshot
        snapshot.fetched_at = _moment(payload.get("fetched_at"))
        read = _alliance_entry if board.alliance else _player_entry
        snapshot.entries = [read(board, row, index) for index, row in enumerate(rows) if isinstance(row, dict)]
        if not snapshot.entries:
            if snapshot.fetched_at is None and not board.alliance:
                # No rows and no time of reading: the source has never read this board.
                snapshot.error = NOT_COLLECTED
            else:
                snapshot.empty = True
        return snapshot


def _player_entry(board: Board, row: dict[str, Any], index: int) -> BoardEntry:
    value = board.value(row.get("score"))
    return BoardEntry(
        rank=positive_int(row.get("rank")) or index + 1,
        value=value,
        text=board.text(value),
        name=_text(row.get("name")),
        tag=_text(row.get("alliance")),
        # The row's ``uid`` is the game's internal number: people never see it as an ID.
        player_id=str(positive_int(row.get("player_id")) or ""),
    )


def _alliance_entry(board: Board, row: dict[str, Any], index: int) -> BoardEntry:
    value = board.value(row.get("power"))
    return BoardEntry(
        rank=positive_int(row.get("rank")) or index + 1,
        value=value,
        text=board.text(value),
        name=_text(row.get("name")),
        tag=_text(row.get("abbr")),
        alliance_id=positive_int(row.get("aid")),
    )


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _moment(value: Any) -> datetime | None:
    """A time as the source writes it (``2026-12-23T20:05:52Z``), or None."""
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if moment.year == 1:
        # How the source writes "never" on some answers.
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
