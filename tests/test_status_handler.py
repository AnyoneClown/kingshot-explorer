from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from config.bot_config import BotConfig
from handlers import command_mentions
from handlers.alliance_notices import OriginalNoticeButton
from handlers.status_handler import StatusHandler
from main import TranslatorBot
from services.database_health_service import DatabaseHealthService
from tests.redis_helpers import fake_redis


class FakeResponse:
    def __init__(self):
        self.deferred = False

    async def defer(self, **kwargs):
        self.deferred = True
        self.defer_kwargs = kwargs


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append({"content": content, **kwargs})


class FakeBot:
    pass


class FakeDatabaseHealth:
    def __init__(self, result=(True, "Reachable")):
        self.result = result

    async def check_database(self):
        return self.result


class FakeDataHealth:
    def __init__(self, result):
        self.result = result

    async def get_health(self):
        return self.result


class FakeWorker:
    def __init__(self, running: bool):
        self.running = running

    def is_scheduler_running(self):
        return self.running

    def is_polling_running(self):
        return self.running

    def is_daily_post_running(self):
        return self.running


def make_config():
    return BotConfig(
        discord_token="token",
        database_url="postgresql+asyncpg://user:pass@localhost/test",
        nvidia_api_key="key",
        admin_user_ids={111},
    )


OPERATOR_ID, MANAGER_ID, MEMBER_ID = 111, 222, 999
UK = discord.Locale.ukrainian


def make_handler(*, database=(True, "Reachable"), data=None, worker=None, **kwargs) -> StatusHandler:
    """A bot whose worker runs everything, unless told otherwise."""
    worker = worker or FakeWorker(running=True)
    parts = {"event_handler": worker, "gift_code_handler": worker, "calendar_handler": worker}
    return StatusHandler(
        FakeBot(), make_config(), FakeDatabaseHealth(database),
        kingshot_data_service=FakeDataHealth(data or {"success": True}),
        **{**parts, "started_at": datetime.now(UTC) - timedelta(days=3, hours=2), **kwargs},
    )


async def answer(handler: StatusHandler, user_id: int, locale=discord.Locale.american_english, guild=None) -> dict:
    """What ``/status`` sends privately to this user."""
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        guild=guild,
        locale=locale,
        response=FakeResponse(),
        followup=FakeFollowup(),
    )
    await handler._handle_status(interaction)
    assert interaction.response.deferred is True
    assert interaction.response.defer_kwargs == {"thinking": True, "ephemeral": True}
    [sent] = interaction.followup.messages
    assert sent["ephemeral"] is True and len(sent["content"]) <= 2000
    return sent


async def owner_status(handler: StatusHandler, locale=discord.Locale.american_english, guild=None) -> list[str]:
    """The lines a bot owner gets, above a link to the site."""
    sent = await answer(handler, OPERATOR_ID, locale, guild)
    [link] = sent["view"].children
    assert link.label == ("Відкрити на сайті" if locale == UK else "Open on the site")
    return sent["content"].splitlines()


async def member_status(handler: StatusHandler, locale=discord.Locale.american_english) -> str:
    """The sentence anyone else gets, and nothing beside it."""
    sent = await answer(handler, MEMBER_ID, locale)
    assert set(sent) == {"content", "ephemeral"}
    return sent["content"]


@pytest.mark.asyncio
async def test_a_switched_off_part_is_not_a_fault_and_a_stopped_one_is():
    handler = make_handler(worker=FakeWorker(running=False), calendar_handler=None, gift_polling_enabled=False)

    assert await owner_status(handler) == [
        "Not working right now:",
        "- reminders and event pings: stopped in the worker.",
        "Running for 3 days.",
        "NVIDIA answers and translates.",
    ]
    assert await member_status(handler) == "Not working right now: reminders and event pings."


@pytest.mark.asyncio
async def test_the_owners_read_why_something_is_down_and_no_secret_of_the_database():
    handler = make_handler(
        database=(False, "password=do-not-leak"), data={"success": False, "error_code": "AUTH_ERROR"}
    )
    assert (await owner_status(handler))[:4] == [
        "Not working right now:",
        "- the database: it does not answer, so most commands do not work.",
        "- player profiles and rankings: the game data API refuses the token.",
        "Running for 3 days.",
    ]
    assert "do-not-leak" not in "".join(await owner_status(handler))
    unknown = make_handler(data={"success": False, "error_code": "SOMETHING_NEW"})
    assert (await owner_status(unknown, UK))[1] == "- профілі гравців і рейтинги: сервіс даних гри не відповідає."

    # One reason for several parts is one line.
    silent = FakeWorker(running=False)
    silent.reachable, silent.reported = True, False
    assert (await owner_status(make_handler(worker=silent)))[1] == (
        "- reminders and event pings, gift codes, the daily calendar: the worker is not running."
    )
    silent.reachable = False
    assert "Redis" in (await owner_status(make_handler(worker=silent), UK))[1]


@pytest.mark.asyncio
async def test_members_get_one_sentence_in_their_language():
    def handler(*, database=(True, "Reachable"), connected=True, running=True, health=None):
        worker = FakeWorker(running)
        worker.scheduler_health = lambda: health
        return make_handler(database=database, data={"success": connected}, worker=worker)

    assert await member_status(handler()) == "Everything works."
    assert await member_status(handler(), UK) == "Усе працює."
    assert await member_status(handler(connected=False)) == "Not working right now: player profiles and rankings."
    assert await member_status(handler(connected=False, running=False), UK) == (
        "Зараз не працює: нагадування й сповіщення про події, подарункові коди, щоденний календар, "
        "профілі гравців і рейтинги."
    )
    # Without the database hardly any command works: that is the whole answer.
    assert await member_status(handler(database=(False, "x"), running=False)) == (
        "The bot is having trouble, and most commands will not work right now."
    )
    # A scheduler that runs but gets nothing done delivers no reminders either.
    stuck = SimpleNamespace(last_success_at=datetime.now(UTC) - timedelta(minutes=6), last_error="no `route`")
    assert await member_status(handler(health=stuck)) == "Not working right now: reminders and event pings."
    assert (await owner_status(handler(health=stuck)))[1] == (
        "- reminders and event pings: no successful pass for over 5 minutes. Last error: no \\`route\\`."
    )


# --------------------------------------------------------------- the channels of a server


SERVER_ID = 10
SETTINGS = {
    "kingdom_id": 830, "gift_code_channel_id": 1, "calendar_channel_id": 2, "kvk_post_channel_id": 3,
    "alliance_notice_channel_id": 4, "alliance_notice_aid": 77, "update_news_channel_id": 5, "update_news_enabled": True,
}


def server(*, gone=(), closed=(), no_files=()):
    """A server with the channels 1 to 6."""

    def channel(channel_id):
        allowed = channel_id not in closed
        permissions = SimpleNamespace(
            view_channel=allowed, send_messages=allowed, embed_links=allowed,
            attach_files=allowed and channel_id not in no_files,
        )
        return SimpleNamespace(id=channel_id, guild=guild, permissions_for=lambda member: permissions)

    guild = SimpleNamespace(id=SERVER_ID, me=object())
    guild.get_channel = {number: channel(number) for number in range(1, 7) if number not in gone}.get
    return guild


def server_handler(pings=SimpleNamespace(enabled=True, channel_id=6), *, settings=None, **kwargs) -> StatusHandler:
    access = SimpleNamespace(
        can_manage=AsyncMock(side_effect=lambda interaction: interaction.user.id != MEMBER_ID),
        is_super_admin=lambda user_id: user_id == OPERATOR_ID,
    )
    return make_handler(
        access_policy=access,
        guild_configuration_service=SimpleNamespace(
            get_settings=AsyncMock(return_value=SimpleNamespace(**{**SETTINGS, **(settings or {})}))
        ),
        ping_service=SimpleNamespace(get=AsyncMock(return_value=pings)),
        **kwargs,
    )


async def manager_status(handler, guild, locale=discord.Locale.american_english) -> list[str]:
    sent = await answer(handler, MANAGER_ID, locale, guild)
    assert set(sent) == {"content", "ephemeral"}
    return sent["content"].splitlines()


@pytest.mark.asyncio
async def test_a_manager_reads_which_channels_of_the_server_the_bot_cannot_post_in():
    command_mentions.remember([SimpleNamespace(name="settings", id=9)])
    handler = server_handler()
    assert await manager_status(handler, server()) == ["Everything works."]

    first, line, last = await manager_status(handler, server(closed=[1]))
    assert first == "The bot works, but one thing in this server does not:"
    assert line.startswith("- gift codes: ") and "<#1>" in line
    assert last == "Fix it in </settings:9>."

    lines = await manager_status(handler, server(gone=[4], closed=[6], no_files=[1, 2]))
    assert lines[0] == "The bot works, but three things in this server do not:"
    # Gift codes are posted without a picture, so files are not asked for there.
    assert [line.split(":")[0] for line in lines[1:-1]] == ["- the daily calendar", "- alliance notices", "- event pings"]
    assert lines[-1] == "Fix them in </settings:9>."

    everything = await manager_status(handler, server(gone=range(1, 7)))
    assert everything[0] == "The bot works, but six things in this server do not:"
    ukrainian = await manager_status(handler, server(closed=[3]), UK)
    assert ukrainian[0] == "Бот працює, але на цьому сервері не все гаразд:"
    assert ukrainian[1].startswith("- новини KvK: ") and ukrainian[-1] == "Виправити можна в </settings:9>."


@pytest.mark.asyncio
async def test_only_what_the_managers_switched_on_is_checked():
    off = {name: None for name in SETTINGS} | {"update_news_enabled": True}
    nothing = server(gone=range(1, 7))
    assert await manager_status(server_handler(None, settings=off), nothing) == ["Everything works."]
    switched_off = {**off, "update_news_enabled": False, "update_news_channel_id": 5, "alliance_notice_channel_id": 4}
    pings = SimpleNamespace(enabled=False, channel_id=6)
    assert await manager_status(server_handler(pings, settings=switched_off), nothing) == ["Everything works."]

    # A channel without a kingdom gets no calendar and no KvK news either.
    lines = await manager_status(server_handler(settings={"kingdom_id": None}), server())
    assert lines[1:-1] == ["- the daily calendar, KvK news: the kingdom is not set."]


@pytest.mark.asyncio
async def test_a_member_is_not_told_about_the_servers_channels_and_a_failed_check_is_silent():
    broken = server(gone=range(1, 7))
    handler = server_handler()
    assert (await answer(handler, MEMBER_ID, guild=broken))["content"] == "Everything works."
    handler._guild_config_service.get_settings.assert_not_awaited()

    handler._guild_config_service.get_settings.side_effect = RuntimeError("no database")
    assert await manager_status(handler, broken) == ["Everything works."]


@pytest.mark.asyncio
async def test_the_servers_channels_are_told_beside_what_is_wrong_with_the_bot():
    handler = server_handler(data={"success": False})
    lines = await manager_status(handler, server(gone=[1]))
    assert lines[:2] == [
        "Not working right now: player profiles and rankings.",
        "One thing in this server does not work:",
    ]
    lines = await owner_status(server_handler(), guild=server(gone=[1, 2]))
    assert lines[:2] == ["The bot works. Running for 3 days.", "Two things in this server do not work:"]
    assert (await owner_status(server_handler(), UK, server(gone=[1])))[:2] == [
        "Бот працює, вже 3 дні без перезапуску.", "На цьому сервері не все гаразд:",
    ]


@pytest.mark.asyncio
async def test_database_and_data_api_checks_run_concurrently():
    arrivals: set[str] = set()
    ready = asyncio.Event()

    class CoordinatedDatabaseHealth:
        async def check_database(self):
            arrivals.add("database")
            if len(arrivals) == 2:
                ready.set()
            await asyncio.wait_for(ready.wait(), timeout=0.5)
            return True, "Reachable"

    class CoordinatedDataHealth:
        async def get_health(self):
            arrivals.add("data")
            if len(arrivals) == 2:
                ready.set()
            await asyncio.wait_for(ready.wait(), timeout=0.5)
            return {"success": True, "data": {"status": "ok"}}

    handler = StatusHandler(
        FakeBot(),
        make_config(),
        CoordinatedDatabaseHealth(),
        kingshot_data_service=CoordinatedDataHealth(),
        started_at=datetime.now(UTC),
    )

    await answer(handler, OPERATOR_ID)

    assert arrivals == {"database", "data"}


@pytest.mark.asyncio
async def test_database_health_service_sanitizes_connection_errors():
    class BrokenSession:
        async def __aenter__(self):
            raise RuntimeError("password=do-not-leak")

        async def __aexit__(self, exc_type, exc_value, traceback):
            return False

    class BrokenDatabase:
        def session(self):
            return BrokenSession()

    service = DatabaseHealthService(BrokenDatabase())

    assert await service.check_database() == (False, "Unavailable")


def test_bot_registers_status_command():
    app = TranslatorBot(make_config(), redis=fake_redis())

    assert app.status_handler is not None
    assert app.bot.tree.get_command("status") is not None
    assert app.bot.tree.get_command("alliance") is None
    assert app.bot.tree.get_command("calendar") is not None
    # What the manager's part of the answer reads.
    assert app.status_handler._guild_config_service is app.guild_configuration_service
    assert app.status_handler._ping_service is app.calendar_ping_service


def test_the_bot_answers_the_button_under_an_alliance_notice():
    """The worker posts it: without the registration a press would end in "This interaction failed"."""
    app = TranslatorBot(make_config(), redis=fake_redis())

    assert OriginalNoticeButton in app.bot._connection._view_store._dynamic_items.values()


@pytest.mark.asyncio
async def test_the_owners_read_who_answers_and_what_it_cost():
    import anthropic
    import httpx2

    from services.llm_client import LLMUsage, LLMUsageTracker, ProviderHealth

    now = [0.0]
    health = ProviderHealth("Claude", clock=lambda: now[0])
    usage = LLMUsageTracker()
    handler = make_handler(llm_usage=usage, claude_health=health)
    healthy = ["Everything works. Running for 3 days.", "Claude answers and translates, NVIDIA is the backup."]
    assert await owner_status(handler) == healthy

    usage.record("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b", LLMUsage(1_200, 300))
    # NVIDIA costs nothing.
    assert await owner_status(handler) == [*healthy, "Since the start: 1 request."]
    # $0.08 input + $0.10 output + $0.01 cache read + $0.025 cache write
    usage.record("claude", "claude-sonnet-5-5", LLMUsage(40_000, 10_000, 100_000, 10_000))
    assert await owner_status(handler) == [*healthy, "Since the start: 2 requests, about $0.21."]
    assert await owner_status(handler, UK) == [
        "Усе працює, вже 3 дні без перезапуску.",
        "Відповідає й перекладає Claude, NVIDIA в запасі.",
        "Від запуску: 2 запити, приблизно $0.21.",
    ]

    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    health.record_failure(
        anthropic.PaymentRequiredError("no credit", response=httpx2.Response(402, request=request), body=None)
    )
    now[0] += 30 * 60 + 5
    assert (await owner_status(handler))[1] == (
        "Claude is paused for 30 minutes: the credit or the spend limit is used up. "
        "NVIDIA answers and translates meanwhile."
    )
    assert (await owner_status(handler, UK))[1] == (
        "Claude на паузі ще 30 хвилин: вичерпано кредит або ліміт витрат. "
        "Поки що відповідає й перекладає NVIDIA."
    )


@pytest.mark.asyncio
async def test_the_cost_is_left_out_when_the_price_is_unknown_and_never_shown_as_zero():
    def line(cost, requests=1_234, locale=UK):
        used = [SimpleNamespace(provider="claude", requests=requests, estimated_cost_usd=cost)]
        return make_handler(llm_usage=SimpleNamespace(snapshot=lambda: used))._cost_line(locale)

    assert line(2.31) == "Від запуску: 1234 запити, приблизно $2.31."
    assert line(2.31, 12_345) == "Від запуску: 12\N{NO-BREAK SPACE}345 запитів, приблизно $2.31."
    assert line(0.001, locale=None) == "Since the start: 1,234 requests, less than $0.01."
    assert line(None, locale=None) == "Since the start: 1,234 requests."


@pytest.mark.asyncio
async def test_the_uptime_is_one_whole_unit():
    async def first_line(locale=UK, **ago):
        return (await owner_status(make_handler(started_at=datetime.now(UTC) - timedelta(**ago)), locale))[0]

    assert await first_line(seconds=5) == "Усе працює, вже 1 хвилину без перезапуску."
    assert await first_line(minutes=61) == "Усе працює, вже 1 годину без перезапуску."
    assert await first_line(hours=5) == "Усе працює, вже 5 годин без перезапуску."
    assert await first_line(None, hours=25) == "Everything works. Running for 1 day."


@pytest.mark.asyncio
async def test_a_data_api_that_hangs_does_not_hold_the_status(monkeypatch):
    monkeypatch.setattr("handlers.status_handler.DATA_API_SECONDS", 0.01)

    class Hanging:
        async def get_health(self):
            await asyncio.sleep(60)

    handler = StatusHandler(
        FakeBot(), make_config(), object(), kingshot_data_service=Hanging(), started_at=datetime.now(UTC)
    )

    assert await asyncio.wait_for(handler._check_data_api(), 1) == "TIMEOUT"
