"""Private messages to the bot's owners when something they rely on stays broken.

``/status`` shows the same things, but only to someone who asks. The bot checks every
``CHECK_MINUTES`` and writes once when a problem has lasted its ``after``, and once more
when it is over: the worker is gone, a loop of it stopped, the game data API or the
list of gift codes does not answer, a gift code is still not redeemed.

What was told is kept in Redis, so a restart in the middle of an outage does not tell it again.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
from typing import Any

import discord

from handlers.command_mentions import mention
from handlers.ui import EmbedColors, build_status_embed
from handlers.worker_status import CALENDAR, GIFT_CODES, REMINDERS, WorkerStatus

logger = logging.getLogger(__name__)

CHECK_MINUTES = 5
STATE_KEY = "ds:owner-alerts"
# A problem nobody saw end (the bot was off, a code was deleted) is forgotten after this.
STATE_SECONDS = 30 * 24 * 3600
# A message no owner got (their DMs are closed) is tried again after 5 minutes, then after
# twice as long each time, up to a day.
RETRY_SECONDS, LONGEST_RETRY_SECONDS = 300, 24 * 3600

LOOP_NAMES = {REMINDERS: "reminders", GIFT_CODES: "gift codes", CALENDAR: "the daily calendar"}
# A code normally takes minutes; its last retry comes within about an hour.
CODE_PENDING_AFTER = timedelta(hours=3)


@dataclass(frozen=True)
class Problem:
    """Something that is wrong right now. ``key`` names it from one check to the next."""

    key: str
    title: str
    # ``{since}`` in it: when the problem was first seen, however often the worker restarted.
    text: str
    # Said when it is over.
    recovered: str
    # How long it must last before the owners hear of it.
    after: timedelta = timedelta(0)


class OwnerAlerts:
    """Finds problems (``checks``) and tells the owners when one starts and when it ends."""

    def __init__(
        self,
        redis: Any,
        send: Callable[[int, discord.Embed], Awaitable[bool]],
        owner_ids: Iterable[int],
        checks: Iterable[Callable[[], Awaitable[list[Problem] | None]]],
    ):
        self._redis = redis
        self._send = send
        self._owner_ids = sorted(owner_ids)
        self._checks = list(checks)
        # {key: {"since": unix time, "told": bool, "recovered": text, "check": name}}, and
        # "tries" and "next_try" while a message about it reached no owner.
        self._open: dict[str, dict[str, Any]] | None = None

    async def run_once(self) -> None:
        """One round of checks; never raises (it runs in a loop)."""
        if not self._owner_ids:
            return
        try:
            if self._open is None:
                self._open = await self._load()
            before = json.dumps(self._open, sort_keys=True)
            for check in self._checks:
                await self._run_check(check)
            if json.dumps(self._open, sort_keys=True) != before:
                await self._save()
        except Exception:
            logger.exception("Could not check what the owners should hear about")

    async def _run_check(self, check: Callable[[], Awaitable[list[Problem] | None]]) -> None:
        name = check.__name__
        try:
            problems = await check()
        except Exception:
            logger.exception("Owner check %s failed", name)
            return
        if problems is None:
            return  # It could not tell: what is open stays open.
        assert self._open is not None
        now = time.time()
        for problem in problems:
            entry = self._open.setdefault(problem.key, {"since": now, "told": False, "check": name})
            entry["recovered"] = problem.recovered
            if entry["told"] or now - entry["since"] < problem.after.total_seconds() or now < entry.get("next_try", 0):
                continue
            text = problem.text.replace("{since}", f"<t:{int(entry['since'])}:f>")
            entry["told"] = await self._tell(problem.title, text, EmbedColors.WARNING)
            if entry["told"]:
                entry.pop("tries", None)
                entry.pop("next_try", None)
            else:
                tries = entry["tries"] = entry.get("tries", 0) + 1
                entry["next_try"] = now + min(RETRY_SECONDS * 2 ** min(tries - 1, 16), LONGEST_RETRY_SECONDS)
        current = {problem.key for problem in problems}
        for key, entry in list(self._open.items()):
            if entry.get("check") != name or key in current:
                continue
            del self._open[key]
            if entry["told"]:
                since = f"<t:{int(entry['since'])}:R>"
                await self._tell(entry["recovered"], f"The problem began {since}.", EmbedColors.SUCCESS)

    async def _tell(self, title: str, text: str, color: discord.Color) -> bool:
        embed = build_status_embed(title=title, description=text, color=color)
        told = False
        for owner_id in self._owner_ids:
            if await self._send(owner_id, embed):
                told = True
            else:
                logger.info("Could not DM owner %s: %s", owner_id, title)
        return told

    async def _load(self) -> dict[str, dict[str, Any]]:
        text = await self._redis.get(STATE_KEY)
        state = json.loads(text) if text else {}
        return state if isinstance(state, dict) else {}

    async def _save(self) -> None:
        try:
            if self._open:
                await self._redis.set(STATE_KEY, json.dumps(self._open), ex=STATE_SECONDS)
            else:
                await self._redis.delete(STATE_KEY)
        except Exception:
            logger.warning("Could not store what the owners were told", exc_info=True)


class OwnerChecks:
    """The checks themselves, over what the bot already has."""

    def __init__(self, worker_status: WorkerStatus, kingshot_data_service: Any, gift_code_service: Any):
        self._worker = worker_status
        self._data_api = kingshot_data_service
        self._gift_codes = gift_code_service

    def all(self) -> list[Callable[[], Awaitable[list[Problem] | None]]]:
        return [self.worker, self.loops, self.code_list, self.data_api, self.codes]

    async def worker(self) -> list[Problem] | None:
        await self._worker.refresh_status()
        if not self._worker.reachable:
            return None  # Redis itself does not answer: this says nothing about the worker.
        if self._worker.reported:
            return []
        return [
            Problem(
                "worker",
                "The worker is not running",
                "Reminders, gift codes and the daily calendar are not being sent. "
                "On the server: `docker compose ps` and `docker compose logs --tail 50 worker`.",
                "The worker runs again",
                timedelta(minutes=10),
            )
        ]

    async def loops(self) -> list[Problem] | None:
        await self._worker.refresh_status()
        if not self._worker.reported:
            return None  # What the worker does is known only from the worker.
        stopped = [name for loop, name in LOOP_NAMES.items() if not self._worker.loop_running(loop)]
        if not stopped:
            return []
        return [
            Problem(
                "loops",
                "Part of the worker stopped",
                f"The worker runs, but not its part for {' and '.join(stopped)}. "
                "To restart it: `docker compose restart worker`.",
                "Every part of the worker runs again",
                timedelta(minutes=10),
            )
        ]

    async def code_list(self) -> list[Problem] | None:
        await self._worker.refresh_status()
        readable = self._worker.code_list_readable()
        if readable is None:
            return None  # No report, or a worker that has just started and not asked yet.
        if readable:
            return []
        return [
            Problem(
                "code-list",
                "New gift codes are not being found",
                "kingshot.net has not given the list of gift codes since {since}. "
                f"A code entered by hand with {mention('gift')} is still redeemed for everyone.",
                "The list of gift codes can be read again",
                timedelta(hours=2),
            )
        ]

    async def data_api(self) -> list[Problem] | None:
        result = await self._data_api.get_health()
        if result.get("success") is True:
            return []
        code = result.get("error_code")
        if code == "RATE_LIMITED":
            return None  # Too many questions within one minute: this says nothing about the API.
        commands = f"{mention('player')}, {mention('scout')}, {mention('leaderboard')} and adding accounts"
        reason = str(result.get("error_message") or code or "no answer")[:300]
        if code == "DAILY_LIMIT":
            title = "Today's requests for game data are used up"
            text = f"{commands} do not work until the plan's daily limit starts again."
            solved = "Game data can be read again"
        elif code in {"MISSING_API_KEY", "AUTH_ERROR", "PREMIUM_REQUIRED", "FORBIDDEN"}:
            title = "The game data API refuses the bot's token"
            text = (
                f"{commands} do not work. It answers: `{reason}`. "
                "Check the subscription on jeabslist.com and `JEABSLIST_API_TOKEN` on the server."
            )
            solved = "The game data API accepts the bot's token again"
        else:
            title = "The game data API is down"
            text = f"{commands} may not work. It answers: `{reason}`. Only its owner can fix it."
            solved = "The game data API answers again"
        return [Problem("data-api", title, text, solved, timedelta(hours=1))]

    async def codes(self) -> list[Problem]:
        now = datetime.now(UTC)
        problems = []
        for row in await self._gift_codes.list_pending_gift_codes():
            found = row.discovered_at if row.discovered_at.tzinfo else row.discovered_at.replace(tzinfo=UTC)
            if now - found < CODE_PENDING_AFTER:
                continue
            code = discord.utils.escape_markdown(str(row.code))
            problems.append(
                Problem(
                    f"code:{row.code}",
                    f"Gift code {code} is still not redeemed for everyone",
                    f"It was found <t:{int(found.timestamp())}:R>. Normally a code takes minutes. "
                    "The accounts still without it are retried until the code expires.",
                    f"Gift code {code} is done",
                    # A manager's re-run makes an old code pending again: give it its time too.
                    CODE_PENDING_AFTER,
                )
            )
        return problems
