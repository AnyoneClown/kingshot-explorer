"""Work handed from one process to another through Redis: the web site's jobs, and what the
bot asks the worker to do.

The site never talks to Discord or the game (docs/web.md): what needs either is a job. The
API queues it, the process that can do it (the bot or the worker, ``CONSUMERS``) takes it,
runs it and writes the result, and the page reads the result back from Redis:

    site:   ``SiteJobQueue.enqueue`` -> ``pending`` -> the page polls ``SiteJobQueue.get``
    bot:    ``SiteJobRunner.run_once`` every second -> ``running`` -> ``done`` / ``failed``
    worker: the same runner, on its own list of jobs

The bot asks the worker the same way (``SiteJobQueue.call``): it queues a job for the
worker and waits a few seconds for the result.

A job kind is a name and an async function registered with the runner; the function gets
the ``Job`` and returns a JSON-ready dict (the result the page shows) or raises
``JobFailed`` with a reason for the visitor. The runner knows nothing about what a job
does, so a new kind is a function and one ``register`` call.

Jobs that nobody takes are not left hanging: one still ``pending`` after
``PICKUP_TIMEOUT`` fails with ``bot_unavailable`` (the bot is down or restarting), and one
``running`` longer than a job may take fails with ``timeout`` (the bot died in the middle).
Both sides apply these rules when they look at a job, so the site reports them even while
no bot is running.

What is kept in Redis (``KEY_PREFIX``): a hash per job, a list of waiting job ids per
consumer, the open jobs (all of them, and those counted against the limits, per visitor)
and a counter for job ids. A finished job expires after ``KEEP_FINISHED``. Nothing here
is the only copy of anything that matters: what a job changes is in the database.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
from typing import Any
from collections.abc import Awaitable, Callable

from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

# The job kinds. What each does is in ``handlers/site_jobs.py`` (the bot) and
# ``worker.py`` (the worker); the site only names them.
ADD_PLAYERS = "players.add"
# The public sign-up: someone adds their own accounts without a server (services/public_signup.py).
ADD_PUBLIC_PLAYERS = "players.add_public"
CATCH_UP_CODES = "codes.catch_up"
UPDATE_SETTINGS = "settings.update"
SAVE_REMINDER = "reminders.save"
LIST_ALLIANCES = "alliances.list"
IMPORT_ALLIANCE = "alliances.import"
RERUN_CODE = "codes.rerun"
CANCEL_REMINDER = "reminders.cancel"
# Asked by the bot of the worker, never by the site: the worker holds the gift-code runs.
CHECK_CODE = "gift.check_code"
GIFT_RERUN = "gift.rerun"
# Game data for the site's Calendar, KvK and Leaderboard pages, and the server's pings
# before calendar events (``handlers/game_site_jobs.py``).
GAME_REFRESH = "game.refresh"
SAVE_CALENDAR_PINGS = "calendar_pings.save"
# Kinds only a server's managers may ask for: their result is for a manager too, so
# someone who stopped managing the server no longer reads it (``api/routes/servers.py``).
MANAGER_KINDS = frozenset(
    {UPDATE_SETTINGS, SAVE_REMINDER, CANCEL_REMINDER, LIST_ALLIANCES, IMPORT_ALLIANCE, RERUN_CODE, SAVE_CALENDAR_PINGS}
)

# Who takes a job. The bot is connected to Discord's gateway: what asks for a member's
# roles or their permissions in a channel is its. The worker runs the gift codes.
BOT, WORKER = "bot", "worker"
CONSUMERS = {CATCH_UP_CODES: WORKER, CHECK_CODE: WORKER, GIFT_RERUN: WORKER}

PENDING, RUNNING, DONE, FAILED = "pending", "running", "done", "failed"
OPEN = (PENDING, RUNNING)

# Jobs one visitor, and all visitors together, may have waiting or running.
MAX_OPEN_PER_VISITOR = 3
MAX_OPEN = 20
# The runners look every second; a job still waiting after this has nobody to run it.
PICKUP_TIMEOUT = timedelta(minutes=2)
# The longest a job may run (an alliance import with its lookups takes a minute or two).
RUN_TIMEOUT = timedelta(minutes=10)
# Finished jobs are kept this long for the page that asked, then Redis drops them.
KEEP_FINISHED = timedelta(days=7)
# An open job outlives any rule above; this only bounds what a lost update could leave.
KEEP_OPEN = timedelta(days=1)

BOT_UNAVAILABLE = "bot_unavailable"
TIMED_OUT = "timeout"
MESSAGES = {
    BOT_UNAVAILABLE: "The bot is not answering right now. Try again in a few minutes.",
    TIMED_OUT: "The bot did not finish this in time. Check the result and try again if needed.",
    "error": "Something went wrong in the bot. Try again in a minute.",
    "unknown_kind": "The bot does not know how to do this yet.",
}

KEY_PREFIX = "ds:jobs:"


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
    # How long it may wait for a runner before it fails with ``bot_unavailable``.
    pickup_timeout: timedelta = PICKUP_TIMEOUT

    @classmethod
    def from_hash(cls, data: dict[str, str]) -> Job:
        return cls(
            id=int(data["id"]),
            kind=data.get("kind", ""),
            guild_id=_int(data.get("guild_id")),
            requested_by_user_id=int(data.get("user_id") or 0),
            payload=_json(data.get("payload")) or {},
            status=data.get("status", PENDING),
            result=_json(data.get("result")),
            error=data.get("error") or None,
            message=data.get("message") or None,
            created_at=_moment(data.get("created_at")) or _now(),
            started_at=_moment(data.get("started_at")),
            finished_at=_moment(data.get("finished_at")),
            progress=_json(data.get("progress")),
            pickup_timeout=timedelta(seconds=float(data["pickup"])) if data.get("pickup") else PICKUP_TIMEOUT,
        )


def _json(text: str | None) -> dict[str, Any] | None:
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _dump(value: dict[str, Any] | None) -> str:
    # Whatever is not JSON (a datetime in a result) is written as text rather than losing the job.
    return json.dumps(value or {}, ensure_ascii=False, separators=(",", ":"), default=str)


def _int(text: str | None) -> int | None:
    return int(text) if text not in (None, "") else None


def _moment(text: str | None) -> datetime | None:
    if not text:
        return None
    value = datetime.fromisoformat(text)
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _now() -> datetime:
    return datetime.now(UTC)


def consumer_of(kind: str) -> str:
    """The process that takes jobs of this kind."""
    return CONSUMERS.get(kind, BOT)


class SiteJobQueue:
    """The jobs in Redis: the site (and the bot) add and read them, a runner takes and finishes them.

    ``redis`` is a ``redis.asyncio.Redis`` that answers text (``decode_responses=True``).
    """

    def __init__(self, redis, *, clock: Callable[[], datetime] = _now, prefix: str = KEY_PREFIX):
        self._redis = redis
        self._clock = clock
        self._prefix = prefix

    # --- keys ---------------------------------------------------------------------------

    def _job_key(self, job_id: int | str) -> str:
        return f"{self._prefix}job:{job_id}"

    def _list_key(self, consumer: str) -> str:
        return f"{self._prefix}queue:{consumer}"

    @property
    def _live_key(self) -> str:
        # Every job still pending or running: what the time-outs are checked against.
        return f"{self._prefix}live"

    @property
    def _open_key(self) -> str:
        # The open jobs that count against the limits.
        return f"{self._prefix}open"

    def _own_key(self, user_id: int) -> str:
        return f"{self._prefix}open:user:{user_id}"

    def _once_key(self, kind: str, guild_id: int | None) -> str:
        return f"{self._prefix}once:{kind}:{'-' if guild_id is None else guild_id}"

    @property
    def _id_key(self) -> str:
        return f"{self._prefix}last_id"

    # --- reading ------------------------------------------------------------------------

    def is_stale(self, job: Job) -> bool:
        """Whether the job has waited or run longer than it may, so fails when looked at."""
        now = self._clock()
        if job.status == PENDING:
            return job.created_at < now - job.pickup_timeout
        if job.status == RUNNING and job.started_at is not None:
            return job.started_at < now - RUN_TIMEOUT - timedelta(minutes=1)
        return False

    async def _read(self, job_id: int | str) -> Job | None:
        data = await self._redis.hgetall(self._job_key(job_id))
        return Job.from_hash(data) if data and "id" in data else None

    async def get(self, job_id: int) -> Job | None:
        """One job as it stands now (a job left hanging is failed first)."""
        job = await self._read(job_id)
        if job is None or not self.is_stale(job):
            return job
        await self._expire_one(job_id)
        return await self._read(job_id)

    async def live_jobs(self) -> list[Job]:
        """Jobs waiting or running, oldest first."""
        ids = await self._redis.zrange(self._live_key, 0, -1)
        jobs = [await self._read(job_id) for job_id in ids]
        return [job for job in jobs if job is not None and job.status in OPEN]

    async def has_open(self, kind: str, payload: dict[str, Any]) -> bool:
        """Whether a job of ``kind`` with exactly this payload is waiting or running (anyone's).

        The site's game pages use it so many visitors of one copy cost one request to the game.
        """
        return any(
            job.kind == kind and job.payload == payload and not self.is_stale(job) for job in await self.live_jobs()
        )

    # --- changing a job -----------------------------------------------------------------

    async def _change(self, job_id: int | str, decide: Callable[[Job], dict[str, str] | None], *, final: bool = False) -> bool:
        """Apply ``decide(job)`` (the fields to write, or None: leave it) as one transaction.

        A job another process changes at the same moment is read again and decided anew.
        """
        key = self._job_key(job_id)

        async def operation(pipe) -> bool:
            data = await pipe.hgetall(key)
            job = Job.from_hash(data) if data and "id" in data else None
            fields = decide(job) if job is not None else None
            if not fields:
                return False
            pipe.multi()
            pipe.hset(key, mapping=fields)
            if final:
                pipe.expire(key, int(KEEP_FINISHED.total_seconds()))
                pipe.zrem(self._live_key, str(job.id))
                pipe.srem(self._open_key, str(job.id))
                pipe.srem(self._own_key(job.requested_by_user_id), str(job.id))
            return True

        return bool(await self._redis.transaction(operation, key, value_from_callable=True))

    async def _expire_one(self, job_id: int | str) -> bool:
        now = self._clock()

        def decide(job: Job) -> dict[str, str] | None:
            if not self.is_stale(job):
                return None
            code = BOT_UNAVAILABLE if job.status == PENDING else TIMED_OUT
            return {"status": FAILED, "error": code, "message": MESSAGES[code], "finished_at": now.isoformat()}

        return await self._change(job_id, decide, final=True)

    async def expire(self) -> int:
        """Fail every job no runner took in time and every one that ran too long."""
        expired = 0
        for job_id in await self._redis.zrange(self._live_key, 0, -1):
            job = await self._read(job_id)
            if job is None or job.status not in OPEN:
                # Gone (or finished) without leaving the set: nothing to wait for.
                await self._redis.zrem(self._live_key, job_id)
                await self._redis.srem(self._open_key, job_id)
                continue
            if self.is_stale(job) and await self._expire_one(job_id):
                expired += 1
        return expired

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
        counted: bool = True,
        pickup_timeout: timedelta = PICKUP_TIMEOUT,
    ) -> Job:
        """Queue a job for the process that runs its kind and return it.

        Raises ``JobRefused`` when the visitor, or everyone together, already has too
        many jobs open. ``limited=False`` is for jobs the site queues on its own (no
        visitor can ask for more of them); with ``once`` a job of this kind and server
        that is still waiting is returned instead of queuing a second one. A job that is
        not ``counted`` takes no visitor's place (the bot's own questions to the worker).
        ``pickup_timeout`` is how long it may wait for its runner.
        """
        now = self._clock()
        await self.expire()
        once_key = self._once_key(kind, guild_id)
        own_key = self._own_key(user_id)
        consumer = consumer_of(kind)

        async def operation(pipe) -> Job:
            if once:
                waiting_id = await pipe.get(once_key)
                if waiting_id:
                    waiting = await self._read(waiting_id)
                    if waiting is not None and waiting.status == PENDING and not self.is_stale(waiting):
                        return waiting
            if limited:
                if await pipe.scard(own_key) >= MAX_OPEN_PER_VISITOR:
                    raise JobRefused("too_many_own")
                if await pipe.scard(self._open_key) >= MAX_OPEN:
                    raise JobRefused("too_many")
            job_id = await self._next_id(pipe)
            job = Job(
                id=job_id, kind=kind, guild_id=guild_id, requested_by_user_id=int(user_id),
                payload=dict(payload or {}), status=PENDING, result=None, error=None, message=None,
                created_at=now, started_at=None, finished_at=None, pickup_timeout=pickup_timeout,
            )
            key = self._job_key(job_id)
            pipe.multi()
            pipe.hset(
                key,
                mapping={
                    "id": str(job_id), "kind": kind, "guild_id": "" if guild_id is None else str(guild_id),
                    "user_id": str(int(user_id)), "payload": _dump(payload), "status": PENDING,
                    "created_at": now.isoformat(), "consumer": consumer,
                    "pickup": str(pickup_timeout.total_seconds()),
                },
            )
            pipe.expire(key, int(KEEP_OPEN.total_seconds()))
            pipe.zadd(self._live_key, {str(job_id): now.timestamp()})
            if counted:
                pipe.sadd(self._open_key, str(job_id))
                pipe.sadd(own_key, str(job_id))
                pipe.expire(own_key, int(KEEP_OPEN.total_seconds()))
            if once:
                pipe.set(once_key, str(job_id), ex=max(1, int(pickup_timeout.total_seconds())))
            pipe.rpush(self._list_key(consumer), str(job_id))
            return job

        # The limits are counted and the job added in one transaction over the counted
        # sets: when another post changes them in between, this one is counted again.
        return await self._redis.transaction(
            operation, self._open_key, own_key, once_key, value_from_callable=True
        )

    async def _next_id(self, pipe) -> int:
        # Ids continue from the moment the counter was first made (Unix seconds), so they
        # never repeat one the old table, or a Redis that lost its data, handed out.
        await pipe.set(self._id_key, int(time.time()), nx=True)
        return int(await pipe.incr(self._id_key))

    async def call(
        self,
        kind: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float,
        user_id: int = 0,
        guild_id: int | None = None,
        once: bool = False,
        pickup_timeout: timedelta = PICKUP_TIMEOUT,
        poll_seconds: float = 0.25,
    ) -> Job:
        """Queue a job of the bot's own and wait up to ``timeout`` seconds for it to end.

        Returns the job as it stands then: ``done``, ``failed`` or still open (the
        worker is busy or away; the job may still run later).
        """
        job = await self.enqueue(kind, user_id=user_id, guild_id=guild_id, payload=payload, limited=False,
                                 once=once, counted=False, pickup_timeout=pickup_timeout)
        deadline = time.monotonic() + timeout
        while job.status in OPEN and time.monotonic() < deadline:
            await asyncio.sleep(poll_seconds)
            job = await self.get(job.id) or job
        return job

    # --- the runner's side --------------------------------------------------------------

    async def claim(self, job_id: int) -> bool:
        """Take a waiting job; False when another runner took it first, or it is over."""
        now = self._clock()

        def decide(job: Job) -> dict[str, str] | None:
            if job.status != PENDING or self.is_stale(job):
                return None
            return {"status": RUNNING, "started_at": now.isoformat()}

        return await self._change(job_id, decide)

    async def take(self, consumer: str) -> Job | None:
        """The next waiting job of this consumer, claimed; None when there is none."""
        while True:
            job_id = await self._redis.lpop(self._list_key(consumer))
            if job_id is None:
                return None
            if await self.claim(int(job_id)):
                return await self._read(job_id)
            # Failed already (nobody took it in time) or taken by another runner.

    async def report(self, job_id: int, progress: dict[str, Any]) -> None:
        """Say how far a running job is. The page that polls the job reads it."""
        text = _dump(progress)
        await self._change(job_id, lambda job: {"progress": text} if job.status == RUNNING else None)

    async def finish(self, job_id: int, result: dict[str, Any] | None) -> None:
        await self._close(job_id, {"status": DONE, "result": _dump(result)})

    async def fail(self, job_id: int, code: str, message: str | None = None) -> None:
        await self._close(
            job_id, {"status": FAILED, "error": code[:50], "message": (message or MESSAGES.get(code, ""))[:500]}
        )

    async def _close(self, job_id: int, fields: dict[str, str]) -> None:
        now = self._clock()
        # Only a job still running: one the site already gave up on stays failed.
        await self._change(
            job_id,
            lambda job: {**fields, "finished_at": now.isoformat()} if job.status == RUNNING else None,
            final=True,
        )


JobFunction = Callable[[Job], Awaitable[dict[str, Any] | None]]


class SiteJobRunner:
    """One process's side: takes its waiting jobs and runs the function registered for their kind."""

    # The time-outs are checked at most this often by a runner (the site checks them too).
    EXPIRE_EVERY_SECONDS = 15.0

    def __init__(self, queue: SiteJobQueue, *, consumer: str = BOT, max_running: int = 5):
        self._queue = queue
        self._consumer = consumer
        self._max_running = max_running
        self._kinds: dict[str, tuple[JobFunction, float]] = {}
        self._running: dict[int, asyncio.Task] = {}
        self._expired_at: float | None = None

    def register(self, kind: str, function: JobFunction, *, timeout: float | None = None) -> None:
        """``timeout`` (seconds) may shorten how long this kind may run, never lengthen it."""
        longest = RUN_TIMEOUT.total_seconds()
        self._kinds[kind] = (function, min(timeout or longest, longest))

    @property
    def kinds(self) -> list[str]:
        return sorted(self._kinds)

    @property
    def consumer(self) -> str:
        return self._consumer

    async def run_once(self) -> None:
        """One look: start the jobs that wait. Never raises (it runs in a loop)."""
        try:
            now = time.monotonic()
            if self._expired_at is None or now - self._expired_at >= self.EXPIRE_EVERY_SECONDS:
                self._expired_at = now
                await self._queue.expire()
            while len(self._running) < self._max_running:
                job = await self._queue.take(self._consumer)
                if job is None:
                    break
                task = asyncio.create_task(self._run(job), name=f"site-job-{job.id}")
                self._running[job.id] = task
                task.add_done_callback(lambda _task, job_id=job.id: self._running.pop(job_id, None))
        except (RedisError, OSError) as error:
            logger.warning("Could not look for jobs (%s): %s", self._consumer, error)
        except Exception:
            logger.exception("Could not look for jobs (%s)", self._consumer)

    async def _run(self, job: Job) -> None:
        function, timeout = self._kinds.get(job.kind, (None, 0.0))
        try:
            if function is None:
                logger.warning("Job %s has a kind %r that %s does not know", job.id, job.kind, self._consumer)
                await self._queue.fail(job.id, "unknown_kind")
                return
            try:
                result = await asyncio.wait_for(function(job), timeout=timeout)
            except JobFailed as refusal:
                logger.info("Job %s (%s) for user %s failed: %s", job.id, job.kind, job.requested_by_user_id, refusal.code)
                await self._queue.fail(job.id, refusal.code, refusal.message)
            except TimeoutError:
                logger.warning("Job %s (%s) ran longer than %s s", job.id, job.kind, timeout)
                await self._queue.fail(job.id, TIMED_OUT)
            except Exception:
                # The visitor is told that it failed, never what the error says.
                logger.exception("Job %s (%s) crashed", job.id, job.kind)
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
        """Give running jobs a moment, then cancel them and tell the page why (the process is closing)."""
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
