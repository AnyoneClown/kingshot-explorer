"""When the next KvK is, and which kingdoms the draw may give a kingdom as its opponent.

Between two KvKs Jeabslist answers ``/kingdoms/{kid}/kvk/forecast`` with the expected time
of the draw and of the castle battle, the range of kingdoms the opponent comes from, and the
kingdoms ordered by how close they are in strength. ``/kvk`` and the site's KvK page show
that as an extra beside the kingdom's record.

The API also gives each kingdom a likelihood. It is left out: the first one's is about 2%,
so naming it would read as a prediction, which it is not. The draw decides.

The answer changes about once a day and the bot has a daily limit of requests, so one read
serves everybody who asks about the kingdom for hours. Without a forecast (the draw is out,
the last battle is not settled, the API is down) there is nothing to show, and no error.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
from typing import Any

from services.text_utils import positive_int

logger = logging.getLogger(__name__)

# The preparation starts this long before the castle battle: five days and ten hours, the
# same in every season on record. The forecast itself names only the draw and the battle.
PREPARATION = timedelta(seconds=468_000)
CLOSEST_SHOWN = 5


@dataclass(frozen=True)
class KvkForecast:
    """The next KvK of a kingdom, before its opponent is drawn. Times are expected ones."""

    kingdom: int
    draw_at: datetime
    battle_at: datetime
    # The kingdoms the opponent comes from, both ends included.
    lowest: int
    highest: int
    # The closest in strength first.
    closest: tuple[int, ...] = ()

    @property
    def prep_start(self) -> datetime:
        return self.battle_at - PREPARATION


def parse_forecast(kingdom: int, data: Any) -> KvkForecast | None:
    """The forecast of an answer, or None when it has none (``ready`` is false after the draw)."""
    if not isinstance(data, dict) or data.get("ready") is not True:
        return None
    draw_at, battle_at = _time(data.get("draw_expected_at")), _time(data.get("next_battle_at"))
    # The bracket is the narrower range, right about 97% of the time; the group is certain.
    kingdoms = _range(data.get("bracket")) or _range(data.get("group"))
    if draw_at is None or battle_at is None or draw_at >= battle_at or kingdoms is None:
        return None
    lowest, highest = kingdoms
    closest = []
    for candidate in data.get("candidates") or []:
        number = positive_int(candidate.get("kid")) if isinstance(candidate, dict) else None
        if number is not None and number != kingdom and lowest <= number <= highest and number not in closest:
            closest.append(number)
    return KvkForecast(
        kingdom=kingdom,
        draw_at=draw_at,
        battle_at=battle_at,
        lowest=lowest,
        highest=highest,
        closest=tuple(closest[:CLOSEST_SHOWN]),
    )


class KvkForecastService:
    """Reads and keeps forecasts; ``next_kvk`` never raises."""

    CACHE_SECONDS = 6 * 60 * 60
    FAILED_SECONDS = 5 * 60
    CACHE_SIZE = 256
    # ``/kvk`` does not wait longer for an extra; a later answer is kept for the next time.
    WAIT_SECONDS = 5.0

    def __init__(self, data_service: Any, *, clock: Callable[[], datetime] | None = None):
        self._data = data_service
        self._clock = clock or (lambda: datetime.now(UTC))
        # kingdom -> (until when it is kept, the forecast or None)
        self._kept: dict[int, tuple[datetime, KvkForecast | None]] = {}
        self._reading: dict[int, asyncio.Task[KvkForecast | None]] = {}

    async def next_kvk(self, kingdom: int, *, wait: float | None = None) -> KvkForecast | None:
        """The kingdom's next KvK while its opponent is not drawn yet, else None.

        ``wait``: how many seconds to wait for the API (``WAIT_SECONDS``).
        """
        try:
            forecast = await self._forecast(kingdom, self.WAIT_SECONDS if wait is None else wait)
        except Exception:
            logger.warning("Could not read the KvK forecast of kingdom %s", kingdom, exc_info=True)
            return None
        # A kept forecast ends with the draw: from then on the opponent is known.
        return forecast if forecast is not None and forecast.draw_at > self._clock() else None

    async def _forecast(self, kingdom: int, wait: float) -> KvkForecast | None:
        if self._data is None:
            return None
        kept = self._kept.get(kingdom)
        if kept is not None and self._clock() < kept[0]:
            return kept[1]
        reading = self._reading.get(kingdom)
        if reading is None:
            reading = self._reading[kingdom] = asyncio.create_task(self._read(kingdom))
            reading.add_done_callback(lambda _: self._reading.pop(kingdom, None))
        # Not ``wait_for``: whoever stops waiting must not end the read others share.
        done, _ = await asyncio.wait([reading], timeout=wait)
        if not done:
            logger.info("The KvK forecast of kingdom %s is slow: shown without it", kingdom)
            return None
        return reading.result()

    async def _read(self, kingdom: int) -> KvkForecast | None:
        forecast, keep = None, self.FAILED_SECONDS
        try:
            answer = await self._data.get_kvk_forecast(kingdom)
            data = answer.get("data") if answer.get("success") else None
            # A kingdom the API does not know has no forecast: that is an answer too.
            if isinstance(data, dict) or answer.get("error_code") == "NOT_FOUND":
                forecast, keep = parse_forecast(kingdom, data), self.CACHE_SECONDS
        except Exception:
            logger.warning("Could not read the KvK forecast of kingdom %s", kingdom, exc_info=True)
        self._kept.pop(kingdom, None)
        while len(self._kept) >= self.CACHE_SIZE:
            self._kept.pop(next(iter(self._kept)))
        self._kept[kingdom] = (self._clock() + timedelta(seconds=keep), forecast)
        return forecast


def _time(value: Any) -> datetime | None:
    seconds = positive_int(value)
    if seconds is None:
        return None
    try:
        return datetime.fromtimestamp(seconds, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def _range(value: Any) -> tuple[int, int] | None:
    if not isinstance(value, dict):
        return None
    lowest, highest = positive_int(value.get("min")), positive_int(value.get("max"))
    return (lowest, highest) if lowest is not None and highest is not None and lowest <= highest else None
