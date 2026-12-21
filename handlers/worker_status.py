"""What the worker is doing, for the bot's ``/status``.

The scheduled work runs in the worker (``worker.py``), so the bot cannot ask its loops
whether they run. The worker writes a short report to Redis every ``BEAT_SECONDS``
(``WorkerHeartbeat``); it expires when the worker stops writing it. The bot reads it
(``WorkerStatus``) and answers ``/status`` from it as it did from its own loops.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, fields
from datetime import datetime, UTC
from typing import Any
from collections.abc import Callable

from handlers.event_handler import SchedulerHealth

logger = logging.getLogger(__name__)

STATUS_KEY = "ds:worker:status"
BEAT_SECONDS = 20
# A report older than this says the worker is gone.
EXPIRES_SECONDS = 75

# The loops the report names, as ``/status`` shows them.
REMINDERS, GIFT_CODES, CALENDAR = "reminders", "gift_codes", "calendar"


def _encode(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


def _decode_health(data: dict[str, Any] | None) -> SchedulerHealth | None:
    if not isinstance(data, dict):
        return None
    values = {}
    for field in fields(SchedulerHealth):
        value = data.get(field.name)
        if field.name.endswith("_at") and isinstance(value, str):
            value = datetime.fromisoformat(value)
            if value.tzinfo is None:
                value = value.replace(tzinfo=UTC)
        values[field.name] = value
    try:
        return SchedulerHealth(**values)
    except TypeError:
        return None


class WorkerHeartbeat:
    """The worker's side: says which loops run and how the reminder scheduler is doing."""

    def __init__(
        self,
        redis,
        loops: dict[str, Callable[[], bool]],
        *,
        scheduler_health: Callable[[], SchedulerHealth | None] | None = None,
        code_list_failing_since: Callable[[], datetime | None] | None = None,
    ):
        self._redis = redis
        self._loops = loops
        self._scheduler_health = scheduler_health
        self._code_list_failing_since = code_list_failing_since

    def report(self) -> dict[str, Any]:
        loops = {}
        for name, is_running in self._loops.items():
            try:
                loops[name] = bool(is_running())
            except Exception:
                loops[name] = False
        health = self._scheduler_health() if self._scheduler_health is not None else None
        failing_since = self._code_list_failing_since() if self._code_list_failing_since is not None else None
        return {
            "at": datetime.now(UTC).isoformat(),
            "loops": loops,
            "code_list_failing_since": _encode(failing_since),
            "scheduler": {key: _encode(value) for key, value in asdict(health).items()} if health is not None else None,
        }

    async def beat(self) -> None:
        """Write the report; never raises (it runs in a loop)."""
        try:
            await self._redis.set(STATUS_KEY, json.dumps(self.report()), ex=EXPIRES_SECONDS)
        except Exception:
            logger.warning("Could not write the worker's status", exc_info=True)

    async def clear(self) -> None:
        try:
            await self._redis.delete(STATUS_KEY)
        except Exception:
            logger.debug("Could not clear the worker's status", exc_info=True)


class WorkerStatus:
    """The bot's side: the worker's last report, in the shape ``StatusHandler`` asks of the loops.

    Stands in for the event, gift-code and calendar handlers there: ``refresh_status``
    reads the report, the other methods answer from it.
    """

    def __init__(self, redis):
        self._redis = redis
        self._report: dict[str, Any] | None = None
        # False when Redis itself did not answer the last ``refresh_status``.
        self.reachable = False

    async def refresh_status(self) -> None:
        try:
            text = await self._redis.get(STATUS_KEY)
            self._report = json.loads(text) if text else None
            self.reachable = True
        except Exception:
            logger.warning("Could not read the worker's status", exc_info=True)
            self._report = None
            self.reachable = False

    @property
    def reported(self) -> bool:
        """Whether the worker wrote a report in the last ``EXPIRES_SECONDS``."""
        return self._report is not None

    def loop_running(self, loop: str) -> bool:
        return bool(((self._report or {}).get("loops") or {}).get(loop))

    def is_scheduler_running(self) -> bool:
        return self.loop_running(REMINDERS)

    def is_polling_running(self) -> bool:
        return self.loop_running(GIFT_CODES)

    def is_daily_post_running(self) -> bool:
        return self.loop_running(CALENDAR)

    def code_list_failing_since(self) -> datetime | None:
        """Since when the worker cannot read the list of gift codes (None: it can)."""
        value = (self._report or {}).get("code_list_failing_since")
        return datetime.fromisoformat(value) if isinstance(value, str) else None

    def scheduler_health(self) -> SchedulerHealth | None:
        return _decode_health((self._report or {}).get("scheduler"))
