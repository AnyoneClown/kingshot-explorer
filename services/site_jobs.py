"""Work the web site asks the bot to do.

The site never talks to Discord or the game (docs/web.md): what needs either is written
as a row of ``site_jobs`` and done by the bot, which is connected to both.

    site: ``SiteJobQueue.enqueue`` -> row ``pending`` -> the page polls ``SiteJobQueue.get``
    bot:  ``SiteJobRunner.run_once`` every few seconds -> ``running`` -> ``done`` / ``failed``

A job kind is a name and an async function registered with the runner; the function gets
the ``Job`` and returns a JSON-ready dict (the result the page shows) or raises
``JobFailed`` with a reason for the visitor. The runner knows nothing about what a job
does, so a new kind is a function and one ``register`` call.

Jobs that nobody takes are not left hanging: one still ``pending`` after
``PICKUP_TIMEOUT`` fails with ``bot_unavailable`` (the bot is down or restarting), and one
``running`` longer than a job may take fails with ``timeout`` (the bot died in the middle).
Both sides apply these rules when they look at a job, so the site reports them even while
no bot is running.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from sqlalchemy import delete, func, select, update

from db.models import SiteJob
from services.transactions import run_db_operation

logger = logging.getLogger(__name__)

# The job kinds. What each does is in ``handlers/site_jobs.py``; the site only names them.
ADD_PLAYERS = "players.add"
CATCH_UP_CODES = "codes.catch_up"
UPDATE_SETTINGS = "settings.update"
SAVE_REMINDER = "reminders.save"
LIST_ALLIANCES = "alliances.list"
IMPORT_ALLIANCE = "alliances.import"
RERUN_CODE = "codes.rerun"
CANCEL_REMINDER = "reminders.cancel"
# Game data for the site's Calendar, KvK and Leaderboard pages, and the server's pings
# before calendar events (``handlers/game_site_jobs.py``).
GAME_REFRESH = "game.refresh"
SAVE_CALENDAR_PINGS = "calendar_pings.save"
# Kinds only a server's managers may ask for: their result is for a manager too, so
# someone who stopped managing the server no longer reads it (``api/app.py``).
MANAGER_KINDS = frozenset(
    {UPDATE_SETTINGS, SAVE_REMINDER, CANCEL_REMINDER, LIST_ALLIANCES, IMPORT_ALLIANCE, RERUN_CODE, SAVE_CALENDAR_PINGS}
)

PENDING, RUNNING, DONE, FAILED = "pending", "running", "done", "failed"
OPEN = (PENDING, RUNNING)

# Jobs one visitor, and all visitors together, may have waiting or running.
MAX_OPEN_PER_VISITOR = 3
MAX_OPEN = 20
# The bot polls every few seconds; a job still waiting after this has no bot to run it.
PICKUP_TIMEOUT = timedelta(minutes=2)
# The longest a job may run (an alliance import with its lookups takes a minute or two).
RUN_TIMEOUT = timedelta(minutes=10)
# Finished jobs are kept this long for the page that asked, then deleted.
KEEP_FINISHED = timedelta(days=7)

BOT_UNAVAILABLE = "bot_unavailable"
TIMED_OUT = "timeout"
MESSAGES = {
    BOT_UNAVAILABLE: "The bot is not answering right now. Try again in a few minutes.",
    TIMED_OUT: "The bot did not finish this in time. Check the result and try again if needed.",
    "error": "Something went wrong in the bot. Try again in a minute.",
    "unknown_kind": "The bot does not know how to do this yet.",
}


class JobRefused(Exception):
    """The job was not queued; ``code`` is ``too_many_own`` or ``too_many``."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class JobFailed(Exception):
    """Raised by a job function: the work cannot be done, and the visitor is told why.

    ``code`` is a short name for the page; ``message`` a sentence it may show. Neither
    may say anything about another server.
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Job:
    id: int
    kind: str
    guild_id: int | None
    requested_by_user_id: int
    payload: dict[str, Any]
    status: str
    result: dict[str, Any] | None
    error: str | None
    message: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    # How far a long job is, while it runs (what it wrote last).
    progress: dict[str, Any] | None = None

    @classmethod
    def from_row(cls, row: SiteJob) -> "Job":
        return cls(
            id=int(row.id),
            kind=row.kind,
            guild_id=row.guild_id,
            requested_by_user_id=int(row.requested_by_user_id),
            payload=_json(row.payload) or {},
            status=row.status,
            result=_json(row.result),
            error=row.error,
            message=row.message,
            created_at=_utc(row.created_at),
            started_at=_utc(row.started_at),
            finished_at=_utc(row.finished_at),
            progress=_json(row.progress),
        )


def _json(text: str | None) -> dict[str, Any] | None:
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _utc(value: datetime | None) -> datetime | None:
    # The database keeps UTC; SQLite (tests) hands it back without the zone.
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _now() -> datetime:
    return datetime.now(timezone.utc)


class SiteJobQueue:
    """The ``site_jobs`` table: the site adds and reads jobs, the bot takes and finishes them."""

    def __init__(self, db_manager, *, clock: Callable[[], datetime] = _now):
        self._db = db_manager
        self._clock = clock

    async def _run(self, operation):
        return await run_db_operation(self._db, operation)

    @staticmethod
    async def _expire(session, now: datetime) -> None:
        """Fail the jobs no bot took in time and the ones that ran too long."""
        for status, moment, limit, code in (
            (PENDING, SiteJob.created_at, PICKUP_TIMEOUT, BOT_UNAVAILABLE),
            (RUNNING, SiteJob.started_at, RUN_TIMEOUT + timedelta(minutes=1), TIMED_OUT),
        ):
            await session.execute(
                update(SiteJob)
                .where(SiteJob.status == status, moment < now - limit)
                .values(status=FAILED, error=code, message=MESSAGES[code], finished_at=now)
            )

    def is_stale(self, job: Job) -> bool:
        """Whether ``_expire`` would fail this job now."""
        now = self._clock()
        if job.status == PENDING:
            return job.created_at < now - PICKUP_TIMEOUT
        if job.status == RUNNING and job.started_at is not None:
            return job.started_at < now - RUN_TIMEOUT - timedelta(minutes=1)
        return False

    # --- the site's side ----------------------------------------------------------------

    async def enqueue(
        self,
        kind: str,
        *,
        user_id: int,
        guild_id: int | None = None,
        payload: dict[str, Any] | None = None,
        limited: bool = True,
        once: bool = False,
    ) -> Job:
        """Queue a job for the bot and return it.

        Raises ``JobRefused`` when the visitor, or everyone together, already has too
        many jobs open. ``limited=False`` is for jobs the site queues on its own (no
        visitor can ask for more of them); with ``once`` a job of this kind and server
        that is still waiting is returned instead of queuing a second one.
        """
        now = self._clock()
        text = json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":"))

        async def operation(session) -> Job:
            await self._expire(session, now)
            if once:
                waiting = (
                    await session.execute(
                        select(SiteJob)
                        .where(SiteJob.kind == kind, SiteJob.status == PENDING)
                        .where(SiteJob.guild_id.is_(None) if guild_id is None else SiteJob.guild_id == guild_id)
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if waiting is not None:
                    return Job.from_row(waiting)
            if limited:
                open_jobs = select(func.count()).select_from(SiteJob).where(SiteJob.status.in_(OPEN))
                own = (
                    await session.execute(open_jobs.where(SiteJob.requested_by_user_id == user_id))
                ).scalar_one()
                if own >= MAX_OPEN_PER_VISITOR:
                    raise JobRefused("too_many_own")
                if (await session.execute(open_jobs)).scalar_one() >= MAX_OPEN:
                    raise JobRefused("too_many")
            row = SiteJob(
                kind=kind, guild_id=guild_id, requested_by_user_id=user_id, payload=text, status=PENDING,
                created_at=now,
            )
            session.add(row)
            await session.flush()
            return Job.from_row(row)

        # The limits are a count read before the insert: under SERIALIZABLE two posts at
        # the same moment cannot both read "one place left" (the second is retried and
        # then counts the first).
        return await run_db_operation(
            self._db, operation, retry_on_integrity_error=True, isolation_level="SERIALIZABLE"
        )

    async def get(self, job_id: int) -> Job | None:
        """One job as it stands now (a job left hanging is failed first)."""

        async def read(session) -> Job | None:
            row = (await session.execute(select(SiteJob).where(SiteJob.id == job_id))).scalar_one_or_none()
            return None if row is None else Job.from_row(row)

        async with self._db.session() as session:
            job = await read(session)
        if job is None or not self.is_stale(job):
            return job
        now = self._clock()

        async def expire(session) -> Job | None:
            await self._expire(session, now)
            return await read(session)

        return await self._run(expire)

    # --- the bot's side -----------------------------------------------------------------

    async def open_jobs(self, limit: int = 50) -> list[Job]:
        """Jobs waiting or running, oldest first: what one poll of the bot looks at."""
        reader = getattr(self._db, "read_session", None) or self._db.session
        async with reader() as session:
            rows = (
                await session.execute(
                    select(SiteJob).where(SiteJob.status.in_(OPEN)).order_by(SiteJob.id).limit(limit)
                )
            ).scalars()
            return [Job.from_row(row) for row in rows]

    async def expire(self) -> None:
        now = self._clock()

        async def operation(session) -> None:
            await self._expire(session, now)

        await self._run(operation)

    async def claim(self, job_id: int) -> bool:
        """Take a waiting job; False when another poll (or a second bot) took it first."""
        now = self._clock()

        async def operation(session) -> bool:
            result = await session.execute(
                update(SiteJob)
                .where(SiteJob.id == job_id, SiteJob.status == PENDING)
                .values(status=RUNNING, started_at=now)
            )
            return result.rowcount == 1

        return await self._run(operation)

    async def _close(self, job_id: int, **values) -> None:
        now = self._clock()

        async def operation(session) -> None:
            # Only a job still running: one the site already gave up on stays failed.
            await session.execute(
                update(SiteJob)
                .where(SiteJob.id == job_id, SiteJob.status == RUNNING)
                .values(finished_at=now, **values)
            )

        await self._run(operation)

    async def report(self, job_id: int, progress: dict[str, Any]) -> None:
        """Say how far a running job is. The page that polls the job reads it."""
        text = json.dumps(progress, ensure_ascii=False, separators=(",", ":"), default=str)

        async def operation(session) -> None:
            await session.execute(
                update(SiteJob).where(SiteJob.id == job_id, SiteJob.status == RUNNING).values(progress=text)
            )

        await self._run(operation)

    async def finish(self, job_id: int, result: dict[str, Any] | None) -> None:
        text = json.dumps(result or {}, ensure_ascii=False, separators=(",", ":"), default=str)
        await self._close(job_id, status=DONE, result=text)

    async def fail(self, job_id: int, code: str, message: str | None = None) -> None:
        await self._close(job_id, status=FAILED, error=code[:50], message=(message or MESSAGES.get(code, ""))[:500])

    async def purge_finished(self) -> int:
        """Delete jobs that ended more than ``KEEP_FINISHED`` ago; returns how many."""
        cutoff = self._clock() - KEEP_FINISHED

        async def operation(session) -> int:
            result = await session.execute(
                delete(SiteJob).where(SiteJob.status.in_((DONE, FAILED)), SiteJob.finished_at < cutoff)
            )
            return int(result.rowcount or 0)

        return await self._run(operation)


JobFunction = Callable[[Job], Awaitable[dict[str, Any] | None]]


class SiteJobRunner:
    """The bot's side: takes waiting jobs and runs the function registered for their kind."""

    def __init__(self, queue: SiteJobQueue, *, max_running: int = 3):
        self._queue = queue
        self._max_running = max_running
        self._kinds: dict[str, tuple[JobFunction, float]] = {}
        self._running: dict[int, asyncio.Task] = {}

    def register(self, kind: str, function: JobFunction, *, timeout: float | None = None) -> None:
        """``timeout`` (seconds) may shorten how long this kind may run, never lengthen it."""
        longest = RUN_TIMEOUT.total_seconds()
        self._kinds[kind] = (function, min(timeout or longest, longest))

    @property
    def kinds(self) -> list[str]:
        return sorted(self._kinds)

    async def run_once(self) -> None:
        """One poll: start the jobs that wait. Never raises (it runs in a loop)."""
        try:
            jobs = await self._queue.open_jobs()
            if any(self._queue.is_stale(job) for job in jobs):
                await self._queue.expire()
            for job in jobs:
                if len(self._running) >= self._max_running:
                    break
                if job.status != PENDING or self._queue.is_stale(job) or job.id in self._running:
                    continue
                if not await self._queue.claim(job.id):
                    continue
                task = asyncio.create_task(self._run(job), name=f"site-job-{job.id}")
                self._running[job.id] = task
                task.add_done_callback(lambda _task, job_id=job.id: self._running.pop(job_id, None))
        except Exception:
            logger.exception("Could not look for jobs from the web site")

    async def _run(self, job: Job) -> None:
        function, timeout = self._kinds.get(job.kind, (None, 0.0))
        try:
            if function is None:
                logger.warning("Job %s from the web site has an unknown kind %r", job.id, job.kind)
                await self._queue.fail(job.id, "unknown_kind")
                return
            try:
                result = await asyncio.wait_for(function(job), timeout=timeout)
            except JobFailed as refusal:
                logger.info("Job %s (%s) for user %s failed: %s", job.id, job.kind, job.requested_by_user_id, refusal.code)
                await self._queue.fail(job.id, refusal.code, refusal.message)
            except asyncio.TimeoutError:
                logger.warning("Job %s (%s) ran longer than %s s", job.id, job.kind, timeout)
                await self._queue.fail(job.id, TIMED_OUT)
            except Exception:
                # The visitor is told that it failed, never what the bot's error says.
                logger.exception("Job %s (%s) from the web site crashed", job.id, job.kind)
                await self._queue.fail(job.id, "error")
            else:
                logger.info(
                    "Job %s (%s) for user %s in guild %s is done", job.id, job.kind, job.requested_by_user_id, job.guild_id
                )
                await self._queue.finish(job.id, result)
        except Exception:
            logger.exception("Could not save the outcome of job %s", job.id)

    async def wait(self) -> None:
        """Wait for the jobs running now (tests, and a tidy shutdown)."""
        if self._running:
            await asyncio.wait(list(self._running.values()))

    async def stop(self, grace_seconds: float = 5.0) -> None:
        """Give running jobs a moment, then cancel them and tell the page why (the bot is closing)."""
        running = dict(self._running)
        if not running:
            return
        await asyncio.wait(list(running.values()), timeout=grace_seconds)
        for job_id, task in running.items():
            if task.done():
                continue
            task.cancel()
            try:
                await self._queue.fail(job_id, BOT_UNAVAILABLE, "The bot restarted before it finished. Try again in a minute.")
            except Exception:
                logger.warning("Could not close job %s on shutdown", job_id, exc_info=True)
