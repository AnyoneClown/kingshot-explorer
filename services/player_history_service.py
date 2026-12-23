"""One player over time: power and kills of the last 90 days, and the last KvK preparations.

For the player drawer of the site (``services/game_snapshots.py`` keeps the copy for a day).
Two requests per player: the stored readings (``/players/{id}/history``) and the preparation
points (``/players/{id}/prep``). Neither asks the game.

What the answers are like decides how they are read here:

- Readings are stored when something changed, so they are hours, days or weeks apart. Each
  keeps its own time, and a change is given with the number of days it really took.
- A reading may lack its power or kills. That, and a 0, is unknown.
- Power drops for a day when troops are away. Such a reading stays in the list, but no change
  is counted from or to it.
- The API also judges the player (rating, tier, badges, missed preparations, deductions).
  None of that is read: it is another site's opinion of a person.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from statistics import median
from typing import Any

from services.text_utils import positive_int

logger = logging.getLogger(__name__)

EMPTY, UNAVAILABLE = "empty", "unavailable"

SPAN = timedelta(days=90)
# The most readings asked for: 90 days of a player who is read twice a day, with some to spare.
MAX_READINGS = 250
# The newest KvK preparations told.
MAX_PREPARATIONS = 5

# A change is told over about a month: the reading nearest to 30 days back, within these.
CHANGE_DAYS = 30
CHANGE_FROM, CHANGE_TO = timedelta(days=25), timedelta(days=40)
# A reading this far below what is usual within three days of it is a dip that passes.
AROUND = timedelta(days=3)
DIP = 0.95

# An answer is kept here this long too. The site saves a copy only when there is something in
# it, so without this each look at a player with nothing stored would cost two requests again.
KEEP_SECONDS = 60 * 60.0
KEEP_PLAYERS = 64


@dataclass(frozen=True)
class Reading:
    at: datetime
    power: int | None = None
    kills: int | None = None


@dataclass(frozen=True)
class Change:
    by: int
    days: int


@dataclass(frozen=True)
class Preparation:
    """What the player scored in one KvK preparation."""

    # The API's own number of the KvK. Not for people: kingshot.net, whose numbers the bot
    # shows, counts 3 lower, and the site's KvK page tells a KvK by its day and opponent.
    season: int
    points: int
    # The points are not all known, so the player has at least these.
    at_least: bool = False
    # The kingdom the player fought for then, their place in it, and whom it met.
    kingdom: int | None = None
    rank: int | None = None
    opponent: int | None = None
    # The day of the castle battle.
    battle_day: date | None = None


@dataclass(frozen=True)
class PlayerHistory:
    """``error`` is ``empty`` when nothing is stored, ``unavailable`` when it could not be read."""

    since: datetime
    until: datetime
    readings: list[Reading] = field(default_factory=list)
    power_change: Change | None = None
    kills_change: Change | None = None
    preparations: list[Preparation] = field(default_factory=list)
    error: str = ""


class PlayerHistoryService:
    def __init__(
        self,
        data_service,
        *,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        # ``services.jeabslist_service.JeabslistService``
        self._data = data_service
        self._clock = clock or (lambda: datetime.now(UTC))
        self._monotonic = monotonic
        self._kept: dict[str, tuple[float, PlayerHistory]] = {}
        # Histories on their way: whoever asks for the same player meanwhile gets the same answer.
        self._fetching: dict[str, asyncio.Task[PlayerHistory]] = {}

    async def get_history(self, player_id: str) -> PlayerHistory:
        """The player's history by Governor ID; a failure is told in ``error``, never raised."""
        kept = self._kept.get(player_id)
        if kept is not None and self._monotonic() - kept[0] < KEEP_SECONDS:
            return kept[1]
        fetching = self._fetching.get(player_id)
        if fetching is None:
            fetching = self._fetching[player_id] = asyncio.create_task(self._fetch_and_keep(player_id))
            fetching.add_done_callback(lambda _: self._fetching.pop(player_id, None))
        # Someone who gives up waiting does not take the answer from the others.
        return await asyncio.shield(fetching)

    async def _fetch_and_keep(self, player_id: str) -> PlayerHistory:
        history = await self._fetch(player_id)
        # Only a failed read is tried again: that nothing is stored is an answer too.
        if history.error != UNAVAILABLE:
            self._kept.pop(player_id, None)
            while len(self._kept) >= KEEP_PLAYERS:
                self._kept.pop(next(iter(self._kept)))
            self._kept[player_id] = (self._monotonic(), history)
        return history

    async def _fetch(self, player_id: str) -> PlayerHistory:
        now = self._clock()
        nothing = {"since": now - SPAN, "until": now}
        # Nice to have: the last requests of a day are left for people's commands.
        if not self._data.has_spare_budget():
            return PlayerHistory(**nothing, error=UNAVAILABLE)
        try:
            stored, prep = await asyncio.gather(
                self._data.get_player_history(player_id, limit=MAX_READINGS),
                self._data.get_player_prep(player_id),
            )
            rows, seasons, scores = _rows(stored, "history"), _rows(prep, "seasons"), _rows(prep, "scores")
        except Exception:
            logger.warning("Could not read the history of player %s", player_id, exc_info=True)
            return PlayerHistory(**nothing, error=UNAVAILABLE)
        # Half a history would be kept for a day as if it were all there is.
        if rows is None or seasons is None:
            failed = stored if rows is None else prep
            logger.warning("The history of player %s could not be read: %s", player_id, failed.get("error_message"))
            return PlayerHistory(**nothing, error=UNAVAILABLE)

        readings = _readings(rows, now - SPAN)
        preparations = _preparations(seasons, scores or [])
        if not readings and not preparations:
            return PlayerHistory(**nothing, error=EMPTY)
        return PlayerHistory(
            **nothing,
            readings=readings,
            power_change=change([(reading.at, reading.power) for reading in readings if reading.power]),
            kills_change=change([(reading.at, reading.kills) for reading in readings if reading.kills]),
            preparations=preparations,
        )


def _rows(result: dict[str, Any], name: str) -> list[dict[str, Any]] | None:
    """The rows of an answer: [] when nothing is stored, None when it could not be read."""
    if not result.get("success"):
        return [] if result.get("error_code") == "NOT_FOUND" else None
    data = result.get("data")
    rows = data.get(name) if isinstance(data, dict) else None
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else None


def _readings(rows: list[dict[str, Any]], since: datetime) -> list[Reading]:
    """The readings after ``since`` that know the power or the kills, the oldest first."""
    readings = []
    for row in rows:
        at = _moment(row.get("recorded_at"))
        power, kills = positive_int(row.get("power")), positive_int(row.get("kills"))
        if at is not None and at >= since and (power or kills):
            readings.append(Reading(at, power, kills))
    return sorted(readings, key=lambda reading: reading.at)


def change(values: list[tuple[datetime, int]]) -> Change | None:
    """How a number changed over about a month up to its last reading, or None when that is not known.

    ``values`` are the oldest first.
    """
    if not values or _dips(values, len(values) - 1):
        return None
    last_at, last = values[-1]
    before = [
        (abs(last_at - at - timedelta(days=CHANGE_DAYS)), at, value)
        for index, (at, value) in enumerate(values)
        if CHANGE_FROM <= last_at - at <= CHANGE_TO and not _dips(values, index)
    ]
    if not before:
        return None
    _, at, value = min(before)
    return Change(by=last - value, days=round((last_at - at) / timedelta(days=1)))


def _dips(values: list[tuple[datetime, int]], index: int) -> bool:
    at, value = values[index]
    return value < DIP * median(near for moment, near in values if abs(moment - at) <= AROUND)


def _preparations(seasons: list[dict[str, Any]], scores: list[dict[str, Any]]) -> list[Preparation]:
    """The newest preparations with points. One the player missed, or without a capture, has none."""
    preparations = []
    for row in seasons:
        season, points = positive_int(row.get("season")), positive_int(row.get("points"))
        if season is None or points is None:
            continue
        # ``partial``: only some days were captured. ``limited``: not everything was collected.
        # One that is not final still goes on, so its place may change too.
        final = row.get("final") is not False
        preparations.append(
            Preparation(
                season=season,
                points=points,
                at_least=bool(row.get("partial") or row.get("limited")) or not final,
                kingdom=positive_int(row.get("kid")),
                rank=positive_int(row.get("kingdom_rank")) if final else None,
                opponent=positive_int(row.get("opp_kid")),
                battle_day=_battle_day(season, scores),
            )
        )
    preparations.sort(key=lambda preparation: preparation.season, reverse=True)
    return preparations[:MAX_PREPARATIONS]


def _battle_day(season: int, scores: list[dict[str, Any]]) -> date | None:
    """The day of a KvK's castle battle, from when the player's points last changed.

    A preparation runs from Monday 00:00 UTC to Saturday 10:00, when the battle begins, so
    it is the Saturday of the week in which the points were made.
    """
    changed = [
        positive_int(score.get("updated_at")) for score in scores if positive_int(score.get("season")) == season
    ]
    last = max((moment for moment in changed if moment), default=None)
    if last is None:
        return None
    day = datetime.fromtimestamp(last, UTC).date()
    return day + timedelta(days=5 - day.weekday())


def _moment(value: Any) -> datetime | None:
    """A time as the API writes it (``2026-12-23T07:29:42Z``), or None."""
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
