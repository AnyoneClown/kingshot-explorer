"""What the owners are told by themselves when something stays broken, and when it is over."""

from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import handlers.owner_alerts as module
from handlers.owner_alerts import OwnerAlerts, OwnerChecks, Problem
from handlers.worker_status import CALENDAR, GIFT_CODES, REMINDERS, WorkerHeartbeat, WorkerStatus
from tests.redis_helpers import fake_redis

OWNER = 9


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(value=1_000_000.0)
    monkeypatch.setattr(module.time, "time", lambda: now.value)
    return now


def alerts(redis, checks, *, sent, delivered=True):
    async def send(user_id, embed):
        assert "{since}" not in embed.description
        sent.append((user_id, embed.title))
        return delivered

    return OwnerAlerts(redis, send, {OWNER}, checks)


@pytest.mark.asyncio
async def test_a_problem_is_told_once_after_it_lasted_and_once_when_it_is_over(clock):
    problems = [Problem("api", "⚠️ API is down", "text", "API answers again", timedelta(hours=1))]

    async def check():
        return problems

    redis, sent = fake_redis(), []
    first = alerts(redis, [check], sent=sent)
    await first.run_once()
    clock.value += 1800
    await first.run_once()
    assert sent == []  # half an hour: may pass by itself

    clock.value += 1800
    await first.run_once()
    await first.run_once()
    assert sent == [(OWNER, "⚠️ API is down")]

    # A bot started again in the middle of the outage does not repeat it, and tells the end.
    second = alerts(redis, [check], sent=sent)
    await second.run_once()
    problems.clear()
    await second.run_once()
    await second.run_once()
    assert sent == [(OWNER, "⚠️ API is down"), (OWNER, "✅ API answers again")]
    assert await redis.get(module.STATE_KEY) is None


@pytest.mark.asyncio
async def test_a_short_problem_and_a_check_that_cannot_tell_say_nothing(clock):
    answers = [[Problem("x", "⚠️ X", "text", "ok", timedelta(minutes=10))], None, RuntimeError("no"), []]

    async def check():
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    sent = []
    owner_alerts = alerts(fake_redis(), [check], sent=sent)
    await owner_alerts.run_once()
    clock.value += 3600
    await owner_alerts.run_once()
    await owner_alerts.run_once()
    assert "x" in owner_alerts._open  # neither "I do not know" nor a crash ends a problem
    await owner_alerts.run_once()
    assert sent == [] and owner_alerts._open == {}


@pytest.mark.asyncio
async def test_a_message_that_did_not_arrive_is_tried_again(clock):
    async def check():
        return [Problem("x", "⚠️ X", "text", "ok")]

    redis, sent = fake_redis(), []
    owner_alerts = alerts(redis, [check], sent=sent, delivered=False)
    await owner_alerts.run_once()
    await owner_alerts.run_once()
    assert len(sent) == 1  # the same moment

    # An owner whose messages are closed: a few tries, then one a day, not one per check.
    for _ in range(3 * 24 * 12):
        clock.value += 300
        await owner_alerts.run_once()
    assert len(sent) == 11

    # Reached again: told, once.
    reached = alerts(redis, [check], sent=sent)
    clock.value += 24 * 3600
    await reached.run_once()
    clock.value += 24 * 3600
    await reached.run_once()
    assert len(sent) == 12


def checks(redis, *, health=None, codes=()):
    return OwnerChecks(
        WorkerStatus(redis),
        SimpleNamespace(get_health=AsyncMock(return_value=health or {"success": True})),
        SimpleNamespace(list_pending_gift_codes=AsyncMock(return_value=list(codes))),
    )


@pytest.mark.asyncio
async def test_the_worker_check_tells_a_gone_worker_from_a_stopped_loop_and_from_redis_being_away():
    redis = fake_redis()
    gone = checks(redis)
    assert [problem.key for problem in await gone.worker()] == ["worker"]
    assert await gone.loops() is None and await gone.code_list() is None

    loops = {REMINDERS: lambda: True, GIFT_CODES: lambda: True, CALENDAR: lambda: False}
    await WorkerHeartbeat(redis, loops, code_list_readable=lambda: False).beat()
    runs = checks(redis)
    assert await runs.worker() == []
    (stopped,), (code_list,) = await runs.loops(), await runs.code_list()
    assert (stopped.key, code_list.key) == ("loops", "code-list")
    assert "the daily calendar" in stopped.text and "reminders" not in stopped.text

    loops[CALENDAR] = lambda: True
    await WorkerHeartbeat(redis, loops, code_list_readable=lambda: True).beat()
    assert await runs.loops() == [] and await runs.code_list() == []

    broken = checks(SimpleNamespace(get=AsyncMock(side_effect=ConnectionError("redis"))))
    assert await broken.worker() is None and await broken.loops() is None and await broken.code_list() is None


@pytest.mark.asyncio
async def test_a_worker_started_again_does_not_end_a_problem_it_has_not_looked_at_yet(clock):
    redis, sent = fake_redis(), []
    readable = SimpleNamespace(value=False)
    loops = {name: lambda: True for name in (REMINDERS, GIFT_CODES, CALENDAR)}
    worker = WorkerHeartbeat(redis, loops, code_list_readable=lambda: readable.value)
    owner_alerts = alerts(redis, checks(redis).all(), sent=sent)

    await worker.beat()
    await owner_alerts.run_once()
    clock.value += 2 * 3600
    await worker.beat()
    await owner_alerts.run_once()
    warning = (OWNER, "⚠️ New gift codes are not being found")
    assert sent == [warning]

    await worker.clear()  # A deploy: no report, then one from a worker that has not asked yet.
    await owner_alerts.run_once()
    readable.value = None
    await worker.beat()
    await owner_alerts.run_once()
    readable.value = False
    await worker.beat()
    await owner_alerts.run_once()
    assert sent == [warning]

    readable.value = True
    await worker.beat()
    await owner_alerts.run_once()
    assert sent == [warning, (OWNER, "✅ The list of gift codes can be read again")]


@pytest.mark.asyncio
async def test_the_api_check_gives_the_apis_own_reason_and_the_code_check_only_old_codes():
    down = {"success": False, "error_code": "GATEWAY_ERROR", "error_message": "version_freeze_active: 1.15.23"}
    (problem,) = await checks(fake_redis(), health=down).data_api()
    assert "version_freeze_active: 1.15.23" in problem.text
    assert await checks(fake_redis()).data_api() == []

    # A used-up day and a refused token are not an outage: each says what to do about it.
    for code, words in {
        "DAILY_LIMIT": "until the limit of the Jeabslist plan starts again",
        "AUTH_ERROR": "`JEABSLIST_API_TOKEN`",
        "PREMIUM_REQUIRED": "Check the subscription",
    }.items():
        (problem,) = await checks(fake_redis(), health={"success": False, "error_code": code}).data_api()
        assert words in problem.text and "Only its owner" not in problem.text
    # Neither a problem nor the end of one: an outage already told about is not called solved.
    assert await checks(fake_redis(), health={"success": False, "error_code": "RATE_LIMITED"}).data_api() is None

    now = datetime.now(UTC)
    codes = [
        SimpleNamespace(code="FRESH", discovered_at=now - timedelta(minutes=20)),
        SimpleNamespace(code="STUCK_ONE", discovered_at=(now - timedelta(hours=5)).replace(tzinfo=None)),
    ]
    (stuck,) = await checks(fake_redis(), codes=codes).codes()
    assert stuck.key == "code:STUCK_ONE" and "STUCK\\_ONE" in stuck.title
