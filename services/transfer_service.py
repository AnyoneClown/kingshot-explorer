"""Who may move where in the next or running kingdom transfer, and the power limit.

``/calendar`` and the site's Calendar page count down to the transfer by kingshot.net. This
adds what Jeabslist knows about the same transfer: the kingdoms of the group and the power
limit, and for the site also the kingdom's place in the group by Transfer Score and the chance
that it will be a Leading kingdom, when there is a forecast for it.

What to know about the source (docs/jeabslist/api-v1.md, live answers of 2026-12-23):

- ``/transfers/groups`` without ``event`` answers for the last transfer. The coming ones are
  only named in its ``events``, so the first of them is asked for by its number.
- The groups are cut anew for every transfer: group 3 of one is not group 3 of the next.
- A power limit may be the API's own guess (``predicted``), and the newest group has none.
- ``leading`` 0 or null means "not known". ``transfers_in`` and ``transfers_out`` are always
  equal and mean nothing. Neither is read.

One list of groups serves every kingdom and one list of places the whole group, both for
hours, so this costs about four requests a day and one more for each group asked about.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, UTC
from typing import Any

from services.kingshot_calendar_service import MAX_KINGDOM_NUMBER, CalendarStatus
from services.text_utils import positive_int

logger = logging.getLogger(__name__)

# The two sources name the same transfer when their dates are no further apart than this.
SAME_TRANSFER = timedelta(days=1)
# A transfer that kingshot.net calls running started no longer ago than this: it takes about a week.
RUNNING = timedelta(days=14)


@dataclass(frozen=True)
class NextTransfer:
    """The next transfer as one kingdom sees it. None: not known."""

    first_kingdom: int
    last_kingdom: int | None  # None: every newer kingdom too
    kingdoms_expected: bool = False  # worked out by the API, not published by the game
    power_limit: int | None = None
    power_limit_expected: bool = False
    # The kingdom's place in its group by Transfer Score, among so many.
    place: int | None = None
    places: int | None = None
    # From 0 to 1; only for a kingdom that has a forecast.
    leading_chance: float | None = None


@dataclass(frozen=True)
class _Group:
    number: int
    first: int
    last: int | None
    power_limit: int | None
    power_limit_expected: bool

    def has(self, kingdom: int) -> bool:
        return self.first <= kingdom and (self.last is None or kingdom <= self.last)


@dataclass(frozen=True)
class _Transfer:
    event: int
    starts: datetime
    published: bool
    groups: tuple[_Group, ...]


@dataclass(frozen=True)
class _Places:
    # kingdom -> (its place or None, its chance to be Leading or None)
    kingdoms: dict[int, tuple[int | None, float | None]]
    ranked: int


class _NotRead(Exception):
    """The API did not answer, or not with what was asked."""


class TransferService:
    """Reads and keeps the next transfer; ``beside`` never raises."""

    GROUPS_SECONDS = 12 * 60 * 60
    PLACES_SECONDS = 24 * 60 * 60
    FAILED_SECONDS = 10 * 60
    # ``/calendar`` does not wait longer for an extra; a later answer is kept for the next time.
    WAIT_SECONDS = 5.0

    def __init__(self, data_service: Any, *, clock: Callable[[], datetime] | None = None):
        self._data = data_service
        self._clock = clock or (lambda: datetime.now(UTC))
        # (0,) for the next transfer, (1,) for the running one, (event, group) for the places of a group
        # -> (until when it is kept, the answer or None)
        self._kept: dict[tuple[int, ...], tuple[datetime, Any]] = {}
        self._reading: dict[tuple[int, ...], asyncio.Task[Any]] = {}

    async def beside(
        self, kingdom: int, status: CalendarStatus | None, *, places: bool = True, wait: float | None = None
    ) -> NextTransfer | None:
        """What to show beside kingshot.net's line about the transfer (``status``).

        None when there is no such line, when the API means another transfer than the
        countdown does, and when it could not be read. Without ``places`` the kingdom's place and
        its chance to lead are neither read nor waited for. ``wait``: how many seconds to wait for
        the API (``WAIT_SECONDS``).
        """
        if status is None or (status.phase == "countdown" and status.target is None):
            return None
        # Once a transfer has begun, the time in ``status`` is the end of its phase and cannot be
        # compared with a start: the running transfer is found by its own date.
        running = status.phase != "countdown"
        found = None
        try:
            async with asyncio.timeout(self.WAIT_SECONDS if wait is None else wait):
                transfer = await self._keep(
                    (int(running),), self.GROUPS_SECONDS, lambda: self._read_transfer(running)
                )
                if transfer is None:
                    return None
                # A kept answer may be of the transfer before.
                if not (
                    _is_running(transfer.starts, self._clock())
                    if running
                    else abs(status.target - transfer.starts) <= SAME_TRANSFER
                ):
                    return None
                group = next((group for group in transfer.groups if group.has(kingdom)), None)
                if group is None:
                    return None
                found = NextTransfer(
                    first_kingdom=group.first,
                    last_kingdom=group.last,
                    kingdoms_expected=not transfer.published,
                    power_limit=group.power_limit,
                    power_limit_expected=group.power_limit_expected,
                )
                if not places:
                    return found
                ranking = await self._keep(
                    (transfer.event, group.number),
                    self.PLACES_SECONDS,
                    lambda: self._read_places(transfer.event, group.number),
                )
                if ranking is not None and kingdom in ranking.kingdoms:
                    place, chance = ranking.kingdoms[kingdom]
                    found = replace(
                        found, place=place, places=ranking.ranked if place else None, leading_chance=chance
                    )
        except TimeoutError:
            logger.info("The next transfer of kingdom %s is slow: shown without what is missing", kingdom)
        except Exception:
            logger.warning("Could not look up the next transfer of kingdom %s", kingdom, exc_info=True)
        return found

    async def _keep(self, key: tuple[int, ...], seconds: float, read: Callable[[], Awaitable[Any]]) -> Any:
        """The kept answer, or a new one; whoever asks meanwhile waits for the same read."""
        kept = self._kept.get(key)
        if kept is not None and self._clock() < kept[0]:
            return kept[1]
        reading = self._reading.get(key)
        if reading is None:
            reading = self._reading[key] = asyncio.create_task(self._read(key, seconds, read))
            reading.add_done_callback(lambda _: self._reading.pop(key, None))
        # Someone who stops waiting does not end the read for the others.
        return await asyncio.shield(reading)

    async def _read(self, key: tuple[int, ...], seconds: float, read: Callable[[], Awaitable[Any]]) -> Any:
        try:
            answer = await read()
            if answer is None:
                # The API names no such transfer yet.
                seconds = self.FAILED_SECONDS
        except Exception as error:
            what = f"group {key[1]} of transfer {key[0]}" if len(key) == 2 else "the kingdom transfer"
            logger.warning("Could not read %s: %s", what, error, exc_info=not isinstance(error, _NotRead))
            # The last answer still stands: groups and limits change about once per transfer.
            answer, seconds = self._kept.get(key, (None, None))[1], self.FAILED_SECONDS
        if len(key) == 2:
            # Places of an earlier transfer are of no use to anyone.
            for old in [other for other in self._kept if len(other) == 2 and other[0] != key[0]]:
                del self._kept[old]
        self._kept[key] = (self._clock() + timedelta(seconds=seconds), answer)
        return answer

    async def _read_transfer(self, running: bool) -> _Transfer | None:
        """The running or the first coming transfer, or None when the API names none."""
        answer = _data(await self._data.get_transfer_groups())
        found = (_running if running else _first_coming)(answer.get("events"), self._clock())
        if found is None:
            return None
        event, starts = found
        if positive_int(answer.get("event")) != event:
            answer = _data(await self._data.get_transfer_groups(event=event))
            if positive_int(answer.get("event")) != event:
                raise _NotRead(f"asked for event {event}, got {answer.get('event')}")
        groups = answer.get("groups")
        if not isinstance(groups, list):
            raise _NotRead("the answer has no groups")
        return _Transfer(
            event=event,
            starts=starts,
            published=answer.get("announced") is True,
            groups=tuple(group for raw in groups if (group := _group(raw)) is not None),
        )

    async def _read_places(self, event: int, group: int) -> _Places:
        answer = _data(await self._data.get_transfer_group(group, event=event))
        rows = answer.get("kingdoms")
        if positive_int(answer.get("event")) != event or not isinstance(rows, list):
            raise _NotRead(f"asked for event {event}, got {answer.get('event')}")
        kingdoms = {}
        for row in rows:
            number = positive_int(row.get("kid")) if isinstance(row, dict) else None
            if number is not None:
                # A place of 0 means that the API has no reading of the kingdom.
                kingdoms[number] = positive_int(row.get("transfer_group_rank")), _chance(row.get("lead_forecast"))
        return _Places(kingdoms=kingdoms, ranked=sum(place is not None for place, _ in kingdoms.values()))


def _data(result: Any) -> dict[str, Any]:
    """The payload of the client's envelope."""
    if not isinstance(result, dict) or not result.get("success"):
        raise _NotRead(result.get("error_message") if isinstance(result, dict) else "no answer")
    if not isinstance(result.get("data"), dict):
        raise _NotRead("the answer is not an object")
    return result["data"]


def _dated(events: Any) -> list[tuple[dict[str, Any], int, datetime]]:
    if not isinstance(events, list):
        raise _NotRead("the answer has no list of events")
    return [
        (event, number, day)
        for event in events
        if isinstance(event, dict)
        and (number := positive_int(event.get("event_number"))) is not None
        and (day := _day(event.get("event_date"))) is not None
    ]


def _is_running(starts: datetime, now: datetime) -> bool:
    """Whether a transfer of this day may be the one that kingshot.net says is running."""
    return starts - SAME_TRANSFER <= now < starts + RUNNING


def _running(events: Any, now: datetime) -> tuple[int, datetime] | None:
    """The number and the day of the transfer that started last, if that was not long ago."""
    begun = [entry for entry in _dated(events) if _is_running(entry[2], now)]
    if not begun:
        return None
    _, number, day = max(begun, key=lambda entry: entry[2])
    return number, day


def _first_coming(events: Any, now: datetime) -> tuple[int, datetime] | None:
    """The number and the day of the first transfer that has not started."""
    dated = _dated(events)
    # The live API marks the coming ones. Its documentation does not say so: without a mark
    # the date decides.
    coming = [entry for entry in dated if entry[0].get("upcoming") is True] or [
        entry for entry in dated if entry[2] > now
    ]
    if not coming:
        return None
    _, number, day = min(coming, key=lambda entry: entry[2])
    return number, day


def _group(raw: Any) -> _Group | None:
    if not isinstance(raw, dict):
        return None
    number, first, last = (positive_int(raw.get(name)) for name in ("group", "min_kingdom", "max_kingdom"))
    open_ended = raw.get("open_ended") is True or (last is not None and last >= MAX_KINGDOM_NUMBER)
    if number is None or first is None or (last is None and not open_ended):
        return None
    cap = raw.get("power_cap") if isinstance(raw.get("power_cap"), dict) else {}
    return _Group(
        number=number,
        first=first,
        last=None if open_ended else last,
        power_limit=positive_int(cap.get("ordinary")),
        power_limit_expected=cap.get("predicted") is True,
    )


def _chance(forecast: Any) -> float | None:
    chance = forecast.get("chance") if isinstance(forecast, dict) else None
    if isinstance(chance, bool) or not isinstance(chance, (int, float)) or not 0.01 <= chance <= 1:
        return None
    return float(chance)


def _day(value: Any) -> datetime | None:
    try:
        day = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return day.replace(tzinfo=UTC) if day.tzinfo is None else day.astimezone(UTC)
