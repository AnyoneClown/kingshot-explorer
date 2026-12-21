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

    sent = []
    owner_alerts = alerts(fake_redis(), [check], sent=sent, delivered=False)
    await owner_alerts.run_once()
    await owner_alerts.run_once()
    assert len(sent) == 2


def checks(redis, *, health=None, codes=()):
    return OwnerChecks(
        WorkerStatus(redis),
        SimpleNamespace(get_health=AsyncMock(return_value=health or {"success": True})),
        SimpleNamespace(list_pending_gift_codes=AsyncMock(return_value=list(codes))),
    )


@pytest.mark.asyncio
async def test_the_worker_check_tells_a_gone_worker_from_a_stopped_loop_and_from_redis_being_away():
    redis = fake_redis()
    assert [problem.key for problem in await checks(redis).worker()] == ["worker"]

    failing_since = datetime.now(UTC) - timedelta(hours=3)
    loops = {REMINDERS: lambda: True, GIFT_CODES: lambda: True, CALENDAR: lambda: False}
    await WorkerHeartbeat(redis, loops, code_list_failing_since=lambda: failing_since).beat()
    stopped, code_list = await checks(redis).worker()
    assert (stopped.key, code_list.key) == ("loops", "code-list")
    assert "the daily calendar" in stopped.text and "reminders" not in stopped.text
    assert f"<t:{int(failing_since.timestamp())}:f>" in code_list.text

    loops[CALENDAR] = lambda: True
    await WorkerHeartbeat(redis, loops, code_list_failing_since=lambda: datetime.now(UTC)).beat()
    assert await checks(redis).worker() == []

    broken = SimpleNamespace(get=AsyncMock(side_effect=ConnectionError("redis")))
    assert await checks(broken).worker() is None


@pytest.mark.asyncio
async def test_the_api_check_gives_the_apis_own_reason_and_the_code_check_only_old_codes():
    down = {"success": False, "error_code": "GATEWAY_ERROR", "error_message": "version_freeze_active: 1.15.23"}
    (problem,) = await checks(fake_redis(), health=down).data_api()
    assert "version_freeze_active: 1.15.23" in problem.text
    assert await checks(fake_redis()).data_api() == []

    now = datetime.now(UTC)
    codes = [
        SimpleNamespace(code="FRESH", discovered_at=now - timedelta(minutes=20)),
        SimpleNamespace(code="STUCK_ONE", discovered_at=(now - timedelta(hours=5)).replace(tzinfo=None)),
    ]
    (stuck,) = await checks(fake_redis(), codes=codes).codes()
    assert stuck.key == "code:STUCK_ONE" and "STUCK\\_ONE" in stuck.title
