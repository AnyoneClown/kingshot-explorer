"""A player's power and Town Center over time, from profiles the bot fetches anyway.

Nothing here asks the game. Every successful profile answer of the KingShot Data API
(``/player``, adding an account, alliance imports, the photo checks, a redemption lookup,
``/scout``) is handed to ``record_profile`` (``KingshotDataService.add_profile_observer``),
which keeps one row per player and UTC day in ``player_snapshots``: the first profile of
the day. A player looked at every day gets a daily line; one seen only by the weekly photo
check gets a weekly one.

Rows are kept for ``RETENTION`` (a year): each new row deletes that player's rows older than
that, so the table never grows past one year of days per player. What is shown:

- the site's player drawer: the growth chart (``history``);
- ``/player``: one line, "+1.2M power in 7 days" (``growth``), when the player has a row
  from 1 to 7 days ago.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Optional

from sqlalchemy import delete, select

from db.models import PlayerSnapshot
from services.card_drawing import compact_number
from services.text_utils import positive_int
from services.transactions import run_db_operation

logger = logging.getLogger(__name__)

RETENTION = timedelta(days=365)
GROWTH_WINDOW_DAYS = 7
# Players whose row of today is known to exist, so a busy day costs one write per player.
_REMEMBERED = 20_000


@dataclass(frozen=True)
class Snapshot:
    day: date
    power: Optional[int]
    town_center: Optional[int]
    kingdom: Optional[int]


@dataclass(frozen=True)
class Growth:
    """How much a player's power changed since an earlier day."""

    power: int
    days: int

    @property
    def text(self) -> str:
        sign = "+" if self.power >= 0 else "-"
        unit = "day" if self.days == 1 else "days"
        return f"{sign}{compact_number(abs(self.power))} power in {self.days} {unit}"


def snapshot_values(profile: Any) -> Optional[tuple[str, Optional[int], Optional[int], Optional[int]]]:
    """(Governor ID, power, Town Center, kingdom) of a profile, or None when it has none.

    The gateway sometimes answers with a profile of nulls: that is no data, not zero power.
    """
    if not isinstance(profile, dict) or profile.get("error"):
        return None
    player_id = positive_int(profile.get("fid"))
    power = positive_int(profile.get("power"))
    if player_id is None or power is None:
        return None
    return str(player_id), power, positive_int(profile.get("stove_lv")), positive_int(profile.get("kid"))


def growth_from(history: list[Snapshot], power_now: Optional[int], today: date) -> Optional[Growth]:
    """The change since the oldest row of the last ``GROWTH_WINDOW_DAYS`` days (not today's)."""
    if power_now is None:
        return None
    earliest = today - timedelta(days=GROWTH_WINDOW_DAYS)
    for snapshot in sorted(history, key=lambda item: item.day):
        if earliest <= snapshot.day < today and snapshot.power is not None:
            return Growth(power_now - snapshot.power, (today - snapshot.day).days)
    return None


class PlayerHistoryService:
    def __init__(self, db_manager, *, clock: Callable[[], datetime] | None = None):
        self._db = db_manager
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._seen: dict[str, date] = {}
        self._tasks: set[asyncio.Task] = set()

    def today(self) -> date:
        return self._clock().astimezone(timezone.utc).date()

    def observe(self, profile: Any) -> None:
        """Hand a fetched profile over without waiting (the observer of the data service)."""
        values = snapshot_values(profile)
        if values is None or self._seen.get(values[0]) == self.today():
            return
        try:
            task = asyncio.get_running_loop().create_task(self.record(*values))
        except RuntimeError:
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def record_profile(self, profile: Any) -> bool:
        values = snapshot_values(profile)
        return await self.record(*values) if values is not None else False

    async def record(
        self, player_id: str, power: Optional[int], town_center: Optional[int], kingdom: Optional[int]
    ) -> bool:
        """Save today's row of the player unless there is one; True when it was written. Never raises."""
        today = self.today()
        if self._seen.get(player_id) == today:
            return False
        now = self._clock()

        async def operation(session) -> bool:
            exists = (
                await session.execute(
                    select(PlayerSnapshot.day).where(PlayerSnapshot.player_id == player_id, PlayerSnapshot.day == today)
                )
            ).first()
            if exists is not None:
                return False
            session.add(
                PlayerSnapshot(
                    player_id=player_id, day=today, power=power, town_center=town_center, kingdom=kingdom,
                    captured_at=now,
                )
            )
            await session.execute(
                delete(PlayerSnapshot).where(
                    PlayerSnapshot.player_id == player_id, PlayerSnapshot.day < today - RETENTION
                )
            )
            await session.flush()
            return True

        try:
            written = await run_db_operation(self._db, operation, retry_on_integrity_error=True)
        except Exception:
            logger.warning("Could not save the daily snapshot of player %s", player_id, exc_info=True)
            return False
        if len(self._seen) >= _REMEMBERED:
            self._seen.clear()
        self._seen[player_id] = today
        return bool(written)

    async def history(self, player_id: str, days: int = 365) -> list[Snapshot]:
        since = self.today() - timedelta(days=days)
        async with self._db.session() as session:
            rows = await session.execute(
                select(PlayerSnapshot)
                .where(PlayerSnapshot.player_id == str(player_id), PlayerSnapshot.day >= since)
                .order_by(PlayerSnapshot.day)
            )
            return [Snapshot(row.day, row.power, row.town_center, row.kingdom) for row in rows.scalars()]

    async def growth(self, player_id: str, power_now: Any) -> Optional[Growth]:
        """The "+X power in N days" of ``/player``; None without an earlier row. Never raises."""
        try:
            history = await self.history(player_id, days=GROWTH_WINDOW_DAYS + 1)
        except Exception:
            logger.warning("Could not read the history of player %s", player_id, exc_info=True)
            return None
        return growth_from(history, positive_int(power_now), self.today())

    async def wait(self) -> None:
        """Let the snapshots handed over finish (tests, shutdown)."""
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
