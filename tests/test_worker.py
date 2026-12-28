"""The worker: one at a time (the lease), its report for /status, and the gift-code runs the
bot reaches through Redis. Redis is fakeredis; Discord is never called."""

import asyncio
from datetime import datetime, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config.bot_config import BotConfig
from handlers.event_handler import SchedulerHealth
from handlers.gift_members import (
    CHECK_ACCEPTED,
    CHECK_UNAVAILABLE,
    RERUN_QUEUED,
    RERUN_UNAVAILABLE,
    CodeRerun,
)
from handlers.gift_runs import RemoteGiftRuns, WorkerGiftJobs
from handlers.status_handler import StatusHandler
from handlers.worker_status import CALENDAR, GIFT_CODES, REMINDERS, STATUS_KEY, WorkerHeartbeat, WorkerStatus
from services.discord_rest import RestDiscord
from services.leases import Lease
from services.site_jobs import CATCH_UP_CODES, CHECK_CODE, DONE, GIFT_RERUN, PENDING, WORKER, SiteJobQueue, SiteJobRunner
from tests.redis_helpers import fake_redis
from tests.sqlite_helpers import SqliteDb

GUILD, MEMBER = 42, 7


# --- one worker at a time ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_one_holder_of_the_lease_at_a_time_and_the_next_takes_it_once_it_is_given_up():
    redis = fake_redis()
    first, second = Lease(redis, "worker", token="first"), Lease(redis, "worker", token="second")

    assert await first.acquire() is True
    assert await second.acquire() is False
    assert await first.acquire() is True  # its own: renewed
    assert await second.renew() is False
    assert 0 < await redis.pttl("ds:lease:worker") <= 60_000

    await second.release()  # not its lease: nothing happens
    assert await redis.get("ds:lease:worker") == "first"
    await first.release()
    assert await second.acquire() is True


@pytest.mark.asyncio
async def test_a_holder_whose_lease_was_taken_is_told_to_stop():
    redis = fake_redis()
    lease = Lease(redis, "worker", ttl_seconds=0.2, token="old")
    assert await lease.acquire()
    lost = AsyncMock()
    keeping = asyncio.create_task(lease.keep(lost, every_seconds=0.02))
    await asyncio.sleep(0.05)
    assert not keeping.done()  # renewed while it holds it

    await redis.set("ds:lease:worker", "new")
    await asyncio.wait_for(keeping, timeout=1)

    lost.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_holder_that_cannot_reach_redis_for_its_whole_lease_stops():
    lease = Lease(fake_redis(), "worker", ttl_seconds=0.2, token="me")
    assert await lease.acquire()
    lease.renew = AsyncMock(side_effect=ConnectionError("Redis is away"))
    lost = AsyncMock()

    await asyncio.wait_for(lease.keep(lost, every_seconds=0.02), timeout=1)

    lost.assert_awaited_once()
    # It tried again for as long as the lease could still be its own.
    assert lease.renew.await_count >= 3


# --- what /status shows -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_bot_answers_status_from_the_workers_report_until_it_expires():
    redis = fake_redis()
    checked = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
    health = SchedulerHealth(
        running=True, last_run_at=checked, last_success_at=checked, last_error="timeout", last_error_at=checked,
        failed_count=1, sent_count=12, missed_count=0,
    )
    heartbeat = WorkerHeartbeat(
        redis, {REMINDERS: lambda: True, GIFT_CODES: lambda: True, CALENDAR: lambda: False},
        scheduler_health=lambda: health,
    )
    status = WorkerStatus(redis)

    await status.refresh_status()
    assert (status.is_scheduler_running(), status.is_polling_running(), status.is_daily_post_running()) == (
        False, False, False,
    )  # no worker yet

    await heartbeat.beat()
    await status.refresh_status()
    assert (status.is_scheduler_running(), status.is_polling_running(), status.is_daily_post_running()) == (
        True, True, False,
    )
    assert status.scheduler_health() == health
    assert 0 < await redis.ttl(STATUS_KEY) <= 75

    await heartbeat.clear()
    await status.refresh_status()
    assert status.is_scheduler_running() is False


@pytest.mark.asyncio
async def test_status_reads_the_workers_report_once_before_it_answers():
    status = WorkerStatus(fake_redis())
    status.refresh_status = AsyncMock()
    handler = StatusHandler(
        SimpleNamespace(), SimpleNamespace(), event_handler=status, gift_code_handler=status, calendar_handler=status,
        started_at=datetime.now(UTC),
    )

    await handler._refresh_components()

    status.refresh_status.assert_awaited_once()


# --- the gift-code runs, reached through Redis ------------------------------------------


class FakeRuns:
    """The worker's GiftCodeHandler, as far as its job kinds reach it."""

    def __init__(self):
        self.calls = []

    async def catch_up_new_accounts(self):
        self.calls.append(("catch_up",))
        return 2

    async def check_new_code(self, code, *, guild_id, requester_id, channel_id=None):
        self.calls.append(("check", code, guild_id, requester_id, channel_id))
        return {"status": CHECK_ACCEPTED, "ownReceived": True, "targets": 9, "here": 3}

    async def request_rerun(self, code, guild_id, *, is_operator):
        self.calls.append(("rerun", code, guild_id, is_operator))
        return CodeRerun(RERUN_QUEUED, missing=4, total=10, run_seconds=150.0)


async def answering(queue, runs, asking):
    """Run the worker's side until the bot's question (``asking``) has its answer."""
    runner = SiteJobRunner(queue, consumer=WORKER)
    WorkerGiftJobs(runs).register(runner)
    task = asyncio.create_task(asking)
    while not task.done():
        await runner.run_once()
        await runner.wait()
        await asyncio.sleep(0.01)
    return await task


@pytest.mark.asyncio
async def test_the_bot_asks_the_worker_and_gets_the_same_answers_its_own_runs_gave():
    queue = SiteJobQueue(fake_redis())
    runs, remote = FakeRuns(), RemoteGiftRuns(queue)

    assert await answering(queue, runs, remote.catch_up()) == 2
    checked = await answering(
        queue, runs, remote.check_code("WINTER", guild_id=GUILD, requester_id=MEMBER, channel_id=55)
    )
    assert checked == {"status": CHECK_ACCEPTED, "ownReceived": True, "targets": 9, "here": 3}
    rerun = await answering(queue, runs, remote.rerun("WINTER", GUILD, is_operator=False))
    # The worker's own estimate comes along: the bot does not know the worker's proxies.
    assert rerun == CodeRerun(RERUN_QUEUED, missing=4, total=10, run_seconds=150.0)
    assert rerun.minutes == 2

    assert runs.calls == [
        ("catch_up",), ("check", "WINTER", GUILD, MEMBER, 55), ("rerun", "WINTER", GUILD, False),
    ]
    # The bot's questions are not a visitor's jobs: none of them is held against a limit.
    assert await queue.live_jobs() == []


@pytest.mark.asyncio
async def test_without_a_worker_the_bot_says_it_could_not_check_and_the_catch_up_waits_for_one(monkeypatch):
    queue = SiteJobQueue(fake_redis())
    remote = RemoteGiftRuns(queue)
    monkeypatch.setattr(RemoteGiftRuns, "CATCH_UP_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(RemoteGiftRuns, "RERUN_WAIT_SECONDS", 0.05)
    monkeypatch.setattr(RemoteGiftRuns, "CHECK_WAIT_SECONDS", 0.05)

    assert await remote.catch_up() == 0
    assert await remote.rerun("WINTER", GUILD, is_operator=True) == CodeRerun(RERUN_UNAVAILABLE)
    assert await remote.check_code("WINTER", guild_id=GUILD, requester_id=MEMBER) == {"status": CHECK_UNAVAILABLE}

    # The catch-up is still queued for the worker when it comes back, once.
    assert await remote.catch_up() == 0
    (waiting,) = [job for job in await queue.live_jobs() if job.kind == CATCH_UP_CODES]
    assert waiting.status == PENDING
    runs = FakeRuns()
    runner = SiteJobRunner(queue, consumer=WORKER)
    WorkerGiftJobs(runs).register(runner)
    await runner.run_once()
    await runner.wait()
    assert (await queue.get(waiting.id)).status == DONE and runs.calls.count(("catch_up",)) == 1
    # The others went nowhere: the bot already told the member.
    assert {job.kind for job in await queue.live_jobs()} <= {CHECK_CODE, GIFT_RERUN}


@pytest.mark.asyncio
async def test_a_redis_that_does_not_answer_is_the_same_as_no_worker():
    class Down:
        def __getattr__(self, name):
            raise ConnectionError("Redis is away")

    remote = RemoteGiftRuns(SiteJobQueue(Down()))

    assert await remote.catch_up() == 0
    assert (await remote.rerun("WINTER", GUILD, is_operator=False)).status == RERUN_UNAVAILABLE


def test_the_bot_never_redeems_once_its_runs_are_the_workers():
    from handlers.gift_code_handler import GiftCodeHandler

    handler = GiftCodeHandler.__new__(GiftCodeHandler)
    handler._closing = False
    handler._pending_worker = None
    handler._remote_runs = RemoteGiftRuns(SiteJobQueue(fake_redis()))

    handler._ensure_pending_worker()

    assert handler._pending_worker is None


@pytest.mark.asyncio
async def test_a_known_code_run_again_from_discord_goes_to_the_worker():
    from handlers.gift_code_handler import GiftCodeHandler

    handler = GiftCodeHandler.__new__(GiftCodeHandler)
    handler._remote_runs = SimpleNamespace(rerun=AsyncMock(return_value=CodeRerun(RERUN_QUEUED, 1, 2)))

    assert await handler.request_rerun("WINTER", GUILD, is_operator=True) == CodeRerun(RERUN_QUEUED, 1, 2)
    handler._remote_runs.rerun.assert_awaited_once_with("WINTER", GUILD, is_operator=True)


# --- the worker process -----------------------------------------------------------------


class QuietDiscord(RestDiscord):
    """Logs in to nothing: the servers' picture is empty and taken at once."""

    async def start_rest(self, token):
        self._pictured.set()

    async def keep_fresh(self):
        await asyncio.Event().wait()


def make_worker(redis):
    from worker import Worker

    config = BotConfig(
        discord_token="test-token",
        database_url="postgresql+asyncpg://user:pass@localhost/test",
        nvidia_api_key="test-key",
        redis_url="redis://unused",
    )
    worker = Worker(config, redis=redis, discord_client=QuietDiscord(), db=SqliteDb())
    started = []
    for name, handler, method in (
        (REMINDERS, worker.event_handler, "start_scheduler_task"),
        (GIFT_CODES, worker.gift_code_handler, "start_polling_task"),
        (CALENDAR, worker.calendar_handler, "start_daily_task"),
        ("news", worker.update_news_handler, "start"),
        ("notices", worker.alliance_notice_handler, "start"),
        ("kvk", worker.kvk_post_handler, "start"),
    ):
        setattr(handler, method, lambda name=name: started.append(name))
    worker.event_handler.shutdown_scheduler = AsyncMock()
    return worker, started


@pytest.mark.asyncio
async def test_a_second_worker_waits_and_runs_nothing_until_the_first_one_stops(monkeypatch):
    import worker as worker_module

    redis = fake_redis()
    monkeypatch.setattr(worker_module, "BEAT_SECONDS", 0.01)
    first, first_started = make_worker(redis)
    second, second_started = make_worker(redis)
    real_wait = second.lease.wait
    second.lease.wait = lambda: real_wait(retry_seconds=0.01)

    await first.start()
    waiting = asyncio.create_task(second.start())
    await asyncio.sleep(0.05)

    assert first_started == [REMINDERS, GIFT_CODES, CALENDAR, "news", "notices", "kvk"]
    assert second_started == [] and not waiting.done()
    assert await redis.get("ds:lease:worker") == first.lease.token
    assert await redis.get(STATUS_KEY) is not None  # the first one's report

    # The first one stops (a deploy): it gives the lease up, and the second one starts at once.
    await first.shutdown()
    first.event_handler.shutdown_scheduler.assert_awaited_once()
    await asyncio.wait_for(waiting, timeout=2)
    assert second_started == [REMINDERS, GIFT_CODES, CALENDAR, "news", "notices", "kvk"]
    assert await redis.get("ds:lease:worker") == second.lease.token

    await second.shutdown()
    assert await redis.get("ds:lease:worker") is None and await redis.get(STATUS_KEY) is None


@pytest.mark.asyncio
async def test_a_worker_stopped_while_it_waits_leaves_the_running_ones_lease_alone():
    redis = fake_redis()
    await redis.set("ds:lease:worker", "the running one", px=60_000)
    await redis.set(STATUS_KEY, "{}")
    waiting, started = make_worker(redis)

    code = asyncio.create_task(waiting.run())
    await asyncio.sleep(0.05)
    waiting.stop()

    assert await asyncio.wait_for(code, timeout=5) == 0
    assert started == []
    assert await redis.get("ds:lease:worker") == "the running one" and await redis.get(STATUS_KEY) == "{}"


@pytest.mark.asyncio
async def test_the_worker_takes_its_own_jobs_and_stops_with_an_error_when_its_lease_is_lost():
    redis = fake_redis()
    worker, _ = make_worker(redis)
    worker.gift_code_handler.catch_up_new_accounts = AsyncMock(return_value=1)
    assert set(worker.runner.kinds) == {CATCH_UP_CODES, CHECK_CODE, GIFT_RERUN}

    running = asyncio.create_task(worker.run())
    job = await worker.jobs.enqueue(CATCH_UP_CODES, user_id=MEMBER, limited=False, once=True)
    for _ in range(100):
        if (await worker.jobs.get(job.id)).status == DONE:
            break
        await asyncio.sleep(0.05)
    assert (await worker.jobs.get(job.id)).result == {"codes": 1}

    await worker._lost_lease()
    assert await asyncio.wait_for(running, timeout=5) == 1


def test_the_worker_can_download_the_artwork_of_an_event_ping():
    worker, _ = make_worker(fake_redis())
    assert worker.event_handler._load_artwork == worker.calendar_ping_service.load_artwork


def test_the_worker_keeps_the_event_pings_current():
    """The reminder scheduler runs in the worker, so the calendar pings feed it there."""
    worker, _ = make_worker(fake_redis())
    assert worker.event_scheduler_service._feeders == [worker.calendar_ping_service.sync]


@pytest.mark.asyncio
async def test_a_channel_of_a_type_discord_py_does_not_know_is_skipped_not_fatal():
    client = RestDiscord()
    guild = SimpleNamespace(id=GUILD)
    base = {"guild_id": str(GUILD), "position": 0, "permission_overwrites": [], "nsfw": False, "parent_id": None}
    client.http.get_all_guild_channels = AsyncMock(
        return_value=[
            {**base, "id": "1", "type": 0, "name": "general"},
            {**base, "id": "2", "type": 20, "name": "something-new"},
        ]
    )

    channels = await client._fetch_channels(guild)

    assert [channel.id for channel in channels] == [1]
    assert channels[0].name == "general"
    await client.close()
