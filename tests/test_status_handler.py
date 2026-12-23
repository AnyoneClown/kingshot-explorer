from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace

import discord
import pytest

from config.bot_config import BotConfig
from handlers.status_handler import StatusHandler
from handlers.ui import EmbedColors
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
    latency = 0.042
    guilds = [object(), object()]

    def is_closed(self):
        return False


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


def make_config():
    return BotConfig(
        discord_token="token",
        database_url="postgresql+asyncpg://user:pass@localhost/test",
        nvidia_api_key="key",
        admin_user_ids={111},
    )


def field_values(embed: discord.Embed) -> dict[str, str]:
    return {field.name: field.value for field in embed.fields}


OPERATOR_ID = 111


async def answer(handler: StatusHandler, user_id: int, locale=discord.Locale.american_english) -> dict:
    """What ``/status`` sends privately to this user."""
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        locale=locale,
        response=FakeResponse(),
        followup=FakeFollowup(),
    )
    await handler._handle_status(interaction)
    assert interaction.response.deferred is True
    assert interaction.response.defer_kwargs == {"thinking": True, "ephemeral": True}
    assert interaction.followup.messages[0]["ephemeral"] is True
    return interaction.followup.messages[0]


async def render_status(handler: StatusHandler) -> discord.Embed:
    """The technical status, for a bot owner."""
    return (await answer(handler, OPERATOR_ID))["embed"]


async def member_status(handler: StatusHandler, locale=discord.Locale.american_english) -> str:
    """The sentence anyone else gets, and nothing beside it."""
    sent = await answer(handler, 999, locale)
    assert set(sent) == {"content", "ephemeral"}
    return sent["content"]


@pytest.mark.asyncio
async def test_status_distinguishes_disabled_and_stopped_workers():
    handler = StatusHandler(
        FakeBot(),
        make_config(),
        FakeDatabaseHealth(),
        event_handler=FakeWorker(running=False),
        gift_code_handler=FakeWorker(running=False),
        kingshot_data_service=FakeDataHealth(
            {"success": True, "data": {"status": "ok", "connected": True}}
        ),
        started_at=datetime.now(UTC),
        gift_polling_enabled=False,
    )

    embed = await render_status(handler)
    fields = field_values(embed)

    assert fields["Scheduler"] == "⚠️ Stopped"
    assert fields["Gift polling"] == "⏸️ Disabled"
    # Without an Anthropic key the NVIDIA model answers everything.
    assert fields["AI models"] == "**NVIDIA** · answering\n`nvidia/nemotron-3.5-super-vl-120b-a12b`"
    assert embed.color == EmbedColors.WARNING

    # A worker that is switched off is not a fault, so members are not told about it.
    assert await member_status(handler) == (
        "Not working right now: reminders and event pings. The bot owners can see the details."
    )


@pytest.mark.asyncio
async def test_enabled_gift_polling_and_data_gateway_failures_affect_health():
    handler = StatusHandler(
        FakeBot(),
        make_config(),
        FakeDatabaseHealth(result=(False, "password=do-not-leak")),
        event_handler=FakeWorker(running=True),
        gift_code_handler=FakeWorker(running=False),
        kingshot_data_service=FakeDataHealth(
            {"success": True, "data": {"status": "ok", "connected": False}}
        ),
        started_at=datetime.now(UTC),
    )

    embed = await render_status(handler)
    fields = field_values(embed)

    assert fields["Database"] == "⚠️ Unavailable"
    assert "do-not-leak" not in str(embed.to_dict())
    assert fields["KingShot Data API"] == "⚠️ Degraded"
    assert fields["Scheduler"] == "✅ Running"
    assert fields["Gift polling"] == "⚠️ Stopped"
    assert embed.color == EmbedColors.WARNING


@pytest.mark.asyncio
async def test_members_get_one_sentence_in_their_language():
    def handler(*, database=(True, "Reachable"), connected=True, running=True, health=None):
        worker = FakeWorker(running)
        worker.is_daily_post_running = lambda: running
        worker.scheduler_health = lambda: health
        return StatusHandler(
            FakeBot(), make_config(), FakeDatabaseHealth(database),
            event_handler=worker, gift_code_handler=worker, calendar_handler=worker,
            kingshot_data_service=FakeDataHealth({"success": True, "data": {"status": "ok", "connected": connected}}),
            started_at=datetime.now(UTC),
        )

    uk = discord.Locale.ukrainian
    assert await member_status(handler()) == "Everything works."
    assert await member_status(handler(), uk) == "Усе працює."
    assert await member_status(handler(connected=False)) == (
        "Not working right now: player profiles and rankings. The bot owners can see the details."
    )
    assert await member_status(handler(connected=False, running=False), uk) == (
        "Зараз не працює: нагадування й сповіщення про події, подарункові коди, щоденний календар, "
        "профілі гравців і рейтинги. Подробиці бачать власники бота."
    )
    # Without the database hardly any command works: that is the whole answer.
    assert await member_status(handler(database=(False, "x"), running=False)) == (
        "The bot is having trouble, and most commands will not work right now."
    )
    # A scheduler that runs but gets nothing done delivers no reminders either.
    stuck = SimpleNamespace(last_success_at=datetime.now(UTC) - timedelta(minutes=6), summary=lambda: "")
    assert "reminders and event pings" in await member_status(handler(health=stuck))
    fields = field_values(await render_status(handler(health=stuck)))
    assert "No successful run for over 5 minutes" in fields["Scheduler"]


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
            return {"success": True, "data": {"status": "ok", "connected": True}}

    handler = StatusHandler(
        FakeBot(),
        make_config(),
        CoordinatedDatabaseHealth(),
        kingshot_data_service=CoordinatedDataHealth(),
        started_at=datetime.now(UTC),
    )

    await render_status(handler)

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


@pytest.mark.asyncio
async def test_status_shows_which_ai_provider_answers_and_what_it_used():
    import anthropic
    import httpx2

    from services.llm_client import LLMUsage, LLMUsageTracker, ProviderHealth

    now = [0.0]
    health = ProviderHealth("Claude", clock=lambda: now[0])
    usage = LLMUsageTracker()
    usage.record("claude", "claude-sonnet-5-5", LLMUsage(40_000, 10_000, 100_000, 10_000))
    usage.record("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b", LLMUsage(1_200, 300))
    handler = StatusHandler(
        FakeBot(),
        make_config(),
        FakeDatabaseHealth(),
        started_at=datetime.now(UTC),
        llm_usage=usage,
        claude_health=health,
    )

    healthy = field_values(await render_status(handler))["AI models"]
    assert healthy.splitlines() == [
        "**Claude** · answering",
        "`claude-sonnet-5-5` chat · `claude-haiku-5-5` translation",
        "**NVIDIA** · fallback",
        "`nvidia/nemotron-3.5-super-vl-120b-a12b`",
        "Since the bot started:",
        # $0.08 input + $0.10 output + $0.01 cache read + $0.025 cache write
        "`claude-sonnet-5-5`: 1 requests, 150,000 tokens in (100,000 from cache), 10,000 out, about $0.21",
        "`nvidia/nemotron-3.5-super-vl-120b-a12b`: 1 requests, 1,200 tokens in, 300 out",
    ]

    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    health.record_failure(
        anthropic.PaymentRequiredError("no credit", response=httpx2.Response(402, request=request), body=None)
    )
    now[0] += 30 * 60 + 5

    paused = field_values(await render_status(handler))["AI models"]
    assert paused.splitlines()[0] == "**Claude** · paused for 30m (credit balance or spend limit reached)"


@pytest.mark.asyncio
async def test_a_data_api_that_hangs_does_not_hold_the_status(monkeypatch):
    monkeypatch.setattr("handlers.status_handler.DATA_API_SECONDS", 0.01)

    class Hanging:
        async def get_health(self):
            await asyncio.sleep(60)

    handler = StatusHandler(
        FakeBot(), make_config(), object(), kingshot_data_service=Hanging(), started_at=datetime.now(UTC)
    )

    assert await asyncio.wait_for(handler._check_data_api(), 1) == (False, "Unavailable")
