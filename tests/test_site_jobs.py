"""Work the web site hands to the bot: the queue in Redis, its limits and time-outs, and the job kinds."""

import asyncio
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fakeredis
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select
from sqlalchemy.orm import Session

from api.schemas import AddPlayersResult
from db.models import RegisteredPlayer, User
from handlers.gift_runs import WorkerGiftJobs
from handlers.permissions import AccessPolicy
from handlers.site_jobs import SiteJobs
from services import site_jobs
from services.interaction_tracking_service import InteractionTrackingService
from services.player_registry_service import PlayerRegistryService
from services.site_jobs import (
    ADD_PLAYERS,
    CATCH_UP_CODES,
    DONE,
    FAILED,
    MAX_OPEN,
    MAX_OPEN_PER_VISITOR,
    PENDING,
    RUNNING,
    WORKER,
    JobFailed,
    JobRefused,
    SiteJobQueue,
    SiteJobRunner,
)
from tests.sqlite_helpers import SqliteDb

GUILD, OTHER_GUILD = 10, 20
OPERATOR, MANAGER, MEMBER, STRANGER, BANNED = 900, 2, 3, 4, 5


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)

    def __call__(self):
        return self.now

    def pass_(self, **delta):
        self.now += timedelta(**delta)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def db():
    return SqliteDb()


@pytest.fixture
def redis():
    return fakeredis.FakeAsyncRedis(decode_responses=True)


@pytest.fixture
def queue(redis, clock):
    return SiteJobQueue(redis, clock=clock)


async def run(runner):
    await runner.run_once()
    await runner.wait()


# --- the life of a job ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_job_is_queued_taken_run_and_its_result_kept(queue, clock):
    seen = []

    async def work(job):
        seen.append((job.kind, job.guild_id, job.requested_by_user_id, job.payload))
        return {"added": ["1"], "at": clock.now}

    runner = SiteJobRunner(queue)
    runner.register("demo", work)
    job = await queue.enqueue("demo", user_id=MEMBER, guild_id=GUILD, payload={"playerIds": ["1"]})
    assert (job.status, job.result, job.started_at) == (PENDING, None, None)

    await run(runner)

    done = await queue.get(job.id)
    assert seen == [("demo", GUILD, MEMBER, {"playerIds": ["1"]})]
    assert (done.status, done.error, done.message) == (DONE, None, None)
    # Whatever is not JSON in a result is written as text rather than losing the job.
    assert done.result == {"added": ["1"], "at": str(clock.now)}
    assert done.started_at == clock.now and done.finished_at == clock.now
    # A finished job is not run again.
    await run(runner)
    assert len(seen) == 1
    assert await queue.get(987654) is None


@pytest.mark.asyncio
async def test_a_job_that_cannot_be_done_tells_the_visitor_why_and_a_crash_does_not(queue):
    async def refuse(job):
        raise JobFailed("not_member", "You are not in this server any more.")

    async def crash(job):
        raise RuntimeError("password=hunter2 leaked from the bot")

    runner = SiteJobRunner(queue)
    runner.register("refuse", refuse)
    runner.register("crash", crash)
    refused = await queue.enqueue("refuse", user_id=MEMBER, guild_id=GUILD)
    crashed = await queue.enqueue("crash", user_id=MEMBER, guild_id=GUILD)
    unknown = await queue.enqueue("from-a-newer-site", user_id=MEMBER, guild_id=GUILD)

    await run(runner)

    refused, crashed, unknown = [await queue.get(job.id) for job in (refused, crashed, unknown)]
    assert (refused.status, refused.error, refused.message) == (
        FAILED, "not_member", "You are not in this server any more.",
    )
    assert (crashed.status, crashed.error) == (FAILED, "error")
    assert "hunter2" not in crashed.message and crashed.message == site_jobs.MESSAGES["error"]
    assert (unknown.status, unknown.error) == (FAILED, "unknown_kind")
    assert runner.kinds == ["crash", "refuse"]


@pytest.mark.asyncio
async def test_a_job_nobody_takes_fails_when_the_bot_is_not_there(queue, clock):
    job = await queue.enqueue("demo", user_id=MEMBER, guild_id=GUILD)

    clock.pass_(seconds=110)
    assert (await queue.get(job.id)).status == PENDING
    clock.pass_(seconds=20)
    # No bot is running: the site itself finds out when the page asks.
    expired = await queue.get(job.id)

    assert (expired.status, expired.error) == (FAILED, "bot_unavailable")
    assert expired.message == "The bot is not answering right now. Try again in a few minutes."
    # A bot that comes back later does not run what the visitor was told had failed.
    runner = SiteJobRunner(queue)
    runner.register("demo", AsyncMock(return_value={}))
    await run(runner)
    assert (await queue.get(job.id)).status == FAILED


@pytest.mark.asyncio
async def test_a_job_that_runs_too_long_is_stopped(queue):
    async def slow(job):
        await asyncio.sleep(30)

    runner = SiteJobRunner(queue)
    runner.register("slow", slow, timeout=0.01)
    job = await queue.enqueue("slow", user_id=MEMBER, guild_id=GUILD)

    await run(runner)

    stopped = await queue.get(job.id)
    assert (stopped.status, stopped.error) == (FAILED, "timeout")


@pytest.mark.asyncio
async def test_a_job_left_running_by_a_bot_that_died_fails_and_a_late_result_is_dropped(queue, clock):
    job = await queue.enqueue("demo", user_id=MEMBER, guild_id=GUILD)
    assert await queue.claim(job.id) is True
    assert await queue.claim(job.id) is False  # a second poll, or a second bot

    clock.pass_(minutes=10)
    assert (await queue.get(job.id)).status == RUNNING
    clock.pass_(minutes=2)
    stuck = await queue.get(job.id)
    assert (stuck.status, stuck.error) == (FAILED, "timeout")

    # The bot was only slow after all: what the visitor was told stands.
    await queue.finish(job.id, {"added": ["1"]})
    assert (await queue.get(job.id)).status == FAILED


@pytest.mark.asyncio
async def test_a_restart_fails_what_was_running_and_says_so(queue):
    started = asyncio.Event()

    async def slow(job):
        started.set()
        await asyncio.sleep(30)

    runner = SiteJobRunner(queue)
    runner.register("slow", slow)
    job = await queue.enqueue("slow", user_id=MEMBER, guild_id=GUILD)
    await runner.run_once()
    await started.wait()

    await runner.stop(grace_seconds=0.01)

    closed = await queue.get(job.id)
    assert (closed.status, closed.error) == (FAILED, "bot_unavailable")
    assert "restarted" in closed.message


# --- limits -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_visitor_and_all_visitors_together_have_a_limit_of_waiting_jobs(queue):
    for _ in range(MAX_OPEN_PER_VISITOR):
        await queue.enqueue("demo", user_id=MEMBER, guild_id=GUILD)
    with pytest.raises(JobRefused) as refused:
        await queue.enqueue("demo", user_id=MEMBER, guild_id=OTHER_GUILD)
    assert refused.value.code == "too_many_own"
    # Someone else is not held up by them.
    await queue.enqueue("demo", user_id=MANAGER, guild_id=GUILD)

    for visitor in range(100, 100 + MAX_OPEN - MAX_OPEN_PER_VISITOR - 1):
        await queue.enqueue("demo", user_id=visitor, guild_id=GUILD)
    with pytest.raises(JobRefused) as full:
        await queue.enqueue("demo", user_id=STRANGER, guild_id=GUILD)
    assert full.value.code == "too_many"
    assert len(await queue.live_jobs()) == MAX_OPEN

    # A finished job makes room again.
    runner = SiteJobRunner(queue, max_running=MAX_OPEN)
    runner.register("demo", AsyncMock(return_value={}))
    await run(runner)
    assert (await queue.enqueue("demo", user_id=MEMBER, guild_id=GUILD)).status == PENDING


@pytest.mark.asyncio
async def test_posts_at_the_same_moment_cannot_both_take_the_last_place(queue):
    # The count and the addition are one transaction over the counted sets: of two posts
    # that both read "one place left", the second is counted again and refused.
    for _ in range(MAX_OPEN_PER_VISITOR - 1):
        await queue.enqueue("demo", user_id=MEMBER, guild_id=GUILD)

    outcomes = await asyncio.gather(
        *(queue.enqueue("demo", user_id=MEMBER, guild_id=GUILD) for _ in range(4)), return_exceptions=True
    )

    assert sum(1 for outcome in outcomes if isinstance(outcome, JobRefused)) == 3
    assert len(await queue.live_jobs()) == MAX_OPEN_PER_VISITOR


@pytest.mark.asyncio
async def test_the_sites_own_jobs_are_not_counted_and_are_queued_once(queue):
    for _ in range(MAX_OPEN_PER_VISITOR):
        await queue.enqueue("demo", user_id=MEMBER, guild_id=GUILD)

    first = await queue.enqueue(CATCH_UP_CODES, user_id=MEMBER, limited=False, once=True)
    again = await queue.enqueue(CATCH_UP_CODES, user_id=MANAGER, limited=False, once=True)

    assert first.id == again.id and first.guild_id is None
    assert len(await queue.live_jobs()) == MAX_OPEN_PER_VISITOR + 1


@pytest.mark.asyncio
async def test_the_bot_runs_a_few_jobs_at_a_time_and_the_rest_wait_their_turn(queue):
    release = asyncio.Event()
    running = []

    async def work(job):
        running.append(job.id)
        await release.wait()
        return {}

    runner = SiteJobRunner(queue, max_running=2)
    runner.register("demo", work)
    jobs = [await queue.enqueue("demo", user_id=visitor, guild_id=GUILD) for visitor in (1, 2, 3)]

    await runner.run_once()
    await asyncio.sleep(0)
    assert running == [jobs[0].id, jobs[1].id]
    assert [(await queue.get(job.id)).status for job in jobs] == [RUNNING, RUNNING, PENDING]

    release.set()
    await runner.wait()
    await run(runner)
    assert [(await queue.get(job.id)).status for job in jobs] == [DONE, DONE, DONE]


@pytest.mark.asyncio
async def test_finished_jobs_expire_after_a_week_and_a_broken_poll_does_not_stop_the_loop(queue, redis):
    runner = SiteJobRunner(queue)
    runner.register("demo", AsyncMock(return_value={}))
    done = await queue.enqueue("demo", user_id=MEMBER, guild_id=GUILD)
    await run(runner)
    waiting = await queue.enqueue("demo", user_id=MANAGER, guild_id=GUILD)

    # Redis drops a finished job a week after it ended; an open one is kept for a day at most.
    assert 6 * 86400 < await redis.ttl(f"ds:jobs:job:{done.id}") <= 7 * 86400
    assert 0 < await redis.ttl(f"ds:jobs:job:{waiting.id}") <= 86400

    class Down:
        def __getattr__(self, name):
            raise RedisConnectionError("Redis is away")

    await SiteJobRunner(SiteJobQueue(Down())).run_once()  # logged, not raised


@pytest.mark.asyncio
async def test_each_process_takes_only_its_own_kinds(queue):
    """The bot takes what needs the gateway; what reaches the gift-code runs is the worker's."""
    bot, worker = SiteJobRunner(queue), SiteJobRunner(queue, consumer=WORKER)
    bot.register("demo", AsyncMock(return_value={"by": "bot"}))
    worker.register(CATCH_UP_CODES, AsyncMock(return_value={"codes": 1}))
    for_bot = await queue.enqueue("demo", user_id=MEMBER, guild_id=GUILD)
    for_worker = await queue.enqueue(CATCH_UP_CODES, user_id=MEMBER, limited=False, once=True)

    await run(bot)
    assert (await queue.get(for_bot.id)).status == DONE
    assert (await queue.get(for_worker.id)).status == PENDING

    await run(worker)
    assert (await queue.get(for_worker.id)).result == {"codes": 1}


@pytest.mark.asyncio
async def test_the_bot_waits_for_the_workers_answer_and_does_not_hold_a_visitors_place(queue):
    worker = SiteJobRunner(queue, consumer=WORKER)
    worker.register(CATCH_UP_CODES, AsyncMock(return_value={"codes": 3}))
    for _ in range(MAX_OPEN_PER_VISITOR):
        await queue.enqueue("demo", user_id=MEMBER, guild_id=GUILD)

    async def worker_takes_it():
        await asyncio.sleep(0.05)
        await run(worker)

    asking = asyncio.create_task(queue.call(CATCH_UP_CODES, {}, timeout=5, user_id=MEMBER, poll_seconds=0.01))
    await worker_takes_it()
    answered = await asking

    assert (answered.status, answered.result) == (DONE, {"codes": 3})
    # Nobody to answer: the job is returned as it stands, still waiting for the worker.
    unanswered = await queue.call("gift.rerun", {"code": "X"}, timeout=0.05, poll_seconds=0.01)
    assert unanswered.status == PENDING


@pytest.mark.asyncio
async def test_a_job_may_wait_longer_for_its_runner_when_asked_to(queue, clock):
    patient = await queue.enqueue(
        CATCH_UP_CODES, user_id=0, limited=False, counted=False, pickup_timeout=timedelta(minutes=30)
    )
    clock.pass_(minutes=20)
    assert (await queue.get(patient.id)).status == PENDING
    clock.pass_(minutes=11)
    assert (await queue.get(patient.id)).error == "bot_unavailable"


# --- the job kinds ----------------------------------------------------------------------


class PlayerInfo:
    def __init__(self, missing=()):
        self.missing = set(missing)
        self.calls = []

    async def get_player_info(self, player_id, *, bulk=False):
        self.calls.append(player_id)
        if player_id in self.missing:
            return None
        return {"playerId": player_id, "name": f"Gov {player_id}", "kingdom": 830, "level": 30}


def person(user_id, *, manage=False):
    return SimpleNamespace(
        id=user_id, name=f"user{user_id}", discriminator="0", display_name=f"User {user_id}", bot=False, roles=[],
        guild_permissions=SimpleNamespace(manage_guild=manage, administrator=False),
    )


def bot_in(*guilds):
    servers = {
        guild_id: SimpleNamespace(id=guild_id, get_member={member.id: member for member in members}.get)
        for guild_id, members in guilds
    }
    return SimpleNamespace(get_guild=servers.get, get_user=lambda user_id: None)


def kinds(db, *, info=None, max_self_registered=2, caught_up=1, server_limit=None):
    gift = SimpleNamespace(catch_up_new_accounts=AsyncMock(return_value=caught_up))
    settings = SimpleNamespace(get_settings=AsyncMock(return_value=SimpleNamespace(manager_role_id=None)))
    jobs = SiteJobs(
        bot_in((GUILD, [person(MEMBER), person(MANAGER, manage=True), person(BANNED)]), (OTHER_GUILD, [person(STRANGER)])),
        access_policy=AccessPolicy({OPERATOR}, guild_configuration_service=settings, banned_user_ids={BANNED}),
        player_registry_service=PlayerRegistryService(db, operator_ids={OPERATOR}, server_limit=server_limit),
        player_info_service=info or PlayerInfo(),
        interaction_tracking_service=InteractionTrackingService(db),
        gift_code_handler=gift,
        max_self_registered=max_self_registered,
    )
    return jobs, gift


async def add(queue, jobs, user_id, player_ids, guild_id=GUILD):
    runner = SiteJobRunner(queue)
    jobs.register(runner)
    job = await queue.enqueue(
        ADD_PLAYERS, user_id=user_id, guild_id=guild_id, payload={"playerIds": player_ids, "visitorName": "From Site"}
    )
    await run(runner)
    return await queue.get(job.id)


def listed(db):
    with Session(db.engine) as session:
        return {
            row.player_id: (row.added_by_user_id, row.added_in_guild_id)
            for row in session.scalars(select(RegisteredPlayer))
        }


@pytest.mark.asyncio
async def test_a_member_adds_accounts_from_the_site_within_the_same_limits_as_in_discord(db, queue):
    info = PlayerInfo(missing={"102"})
    jobs, gift = kinds(db, info=info)

    done = await add(queue, jobs, MEMBER, ["101", "102", "103", "104", "abc"])

    assert done.status == DONE
    result = AddPlayersResult.model_validate(done.result)  # the shape the site's pages are built on
    assert [(player.player_id, player.name, player.kingdom) for player in result.added] == [("101", "Gov 101", "830")]
    assert (result.not_found, result.over_limit, result.invalid) == (["102"], ["103", "104"], ["abc"])
    assert (result.owned_after, result.max_owned, result.catching_up) == (1, 2, True)
    assert listed(db) == {"101": (MEMBER, GUILD)}
    # The visitor's row was written from the live member before the account pointed at it.
    with Session(db.engine) as session:
        assert session.get(User, MEMBER).username == f"user{MEMBER}"
    gift.catch_up_new_accounts.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_manager_has_no_personal_limit_and_the_servers_limit_still_holds(db, queue):
    jobs, _ = kinds(db, server_limit=3)

    done = await add(queue, jobs, MANAGER, ["201", "202", "203", "204"])

    result = AddPlayersResult.model_validate(done.result)
    assert [player.player_id for player in result.added] == ["201", "202", "203"]
    assert (result.over_server_limit, result.max_owned, result.server_limit) == (["204"], None, 3)


@pytest.mark.asyncio
async def test_an_account_on_another_servers_list_is_only_said_to_be_elsewhere(db, queue):
    jobs, gift = kinds(db, caught_up=0)
    await add(queue, jobs, STRANGER, ["301"], guild_id=OTHER_GUILD)

    done = await add(queue, jobs, MEMBER, ["301"])

    result = AddPlayersResult.model_validate(done.result)
    assert (result.added, result.already_here, result.already_elsewhere) == ([], [], ["301"])
    assert result.catching_up is False
    # Nothing of the other server is in what the page gets.
    assert str(OTHER_GUILD) not in str(done.result) and "Gov 301" not in str(done.result)
    assert listed(db) == {"301": (STRANGER, OTHER_GUILD)}

    again = AddPlayersResult.model_validate((await add(queue, jobs, STRANGER, ["301"], guild_id=OTHER_GUILD)).result)
    assert (again.already_here, again.already_elsewhere) == (["301"], [])


@pytest.mark.asyncio
async def test_the_bot_checks_the_visitor_against_discord_again(db, queue):
    jobs, _ = kinds(db)

    # Not in that server (any more), a server the bot is not in, and someone the bot bans.
    stranger = await add(queue, jobs, STRANGER, ["401"])
    nowhere = await add(queue, jobs, MEMBER, ["401"], guild_id=12345)
    banned = await add(queue, jobs, BANNED, ["401"])

    assert [(job.status, job.error) for job in (stranger, nowhere, banned)] == [
        (FAILED, "not_member"), (FAILED, "not_member"), (FAILED, "forbidden"),
    ]
    assert stranger.message == nowhere.message  # one answer, whether the server exists or not
    assert listed(db) == {}


@pytest.mark.asyncio
async def test_an_owner_adds_to_any_server_without_being_in_it(db, queue):
    jobs, _ = kinds(db, server_limit=1)

    done = await add(queue, jobs, OPERATOR, ["501", "502"])

    assert [player["playerId"] for player in done.result["added"]] == ["501", "502"]  # owners are not limited
    assert listed(db) == {"501": (OPERATOR, GUILD), "502": (OPERATOR, GUILD)}
    # Discord could not name them, so the row carries the name the site signed them in with.
    with Session(db.engine) as session:
        assert session.get(User, OPERATOR).username == "From Site"
    assert (await add(queue, jobs, OPERATOR, ["503"], guild_id=12345)).error == "not_found"


@pytest.mark.asyncio
async def test_members_cannot_add_when_self_registration_is_off(db, queue):
    jobs, _ = kinds(db, max_self_registered=0)

    done = await add(queue, jobs, MEMBER, ["601"])

    result = AddPlayersResult.model_validate(done.result)
    assert result.self_registration_off is True and result.added == [] and listed(db) == {}
    assert [p["playerId"] for p in (await add(queue, jobs, MANAGER, ["601"])).result["added"]] == ["601"]


@pytest.mark.asyncio
async def test_switching_accounts_on_from_the_site_redeems_the_active_codes_for_them(db, queue):
    _, gift = kinds(db, caught_up=2)
    # The gift-code runs are the worker's: it takes this job, not the bot.
    runner = SiteJobRunner(queue, consumer=WORKER)
    WorkerGiftJobs(gift).register(runner)
    job = await queue.enqueue(CATCH_UP_CODES, user_id=MEMBER, limited=False, once=True)

    await run(runner)

    assert (await queue.get(job.id)).result == {"codes": 2}
    gift.catch_up_new_accounts.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_player_listed_elsewhere_under_an_older_id_is_not_taken_over_by_adding_the_new_one(db, queue):
    # The same player (one game uid) is on another server's list, switched off, under an older Governor ID.
    with Session(db.engine) as session, session.begin():
        session.add(User(id=STRANGER, username="stranger"))
        session.add(RegisteredPlayer(player_id="900", player_uid="U1", player_name="Old", enabled=False,
                                     added_by_user_id=STRANGER, added_in_guild_id=OTHER_GUILD))

    class SamePlayer(PlayerInfo):
        async def get_player_info(self, player_id, *, bulk=False):
            return {**await super().get_player_info(player_id), "playerUid": "U1"}

    jobs, gift = kinds(db, info=SamePlayer())

    done = await add(queue, jobs, MEMBER, ["901"])

    result = AddPlayersResult.model_validate(done.result)
    assert (result.added, result.already_here, result.already_elsewhere, result.owned_after) == ([], [], ["901"], 0)
    with Session(db.engine) as session:
        (row,) = session.scalars(select(RegisteredPlayer)).all()
    assert (row.player_id, row.player_name, row.enabled, row.added_by_user_id, row.added_in_guild_id) == (
        "900", "Old", False, STRANGER, OTHER_GUILD,
    )
    gift.catch_up_new_accounts.assert_not_awaited()
