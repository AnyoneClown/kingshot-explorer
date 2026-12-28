"""The worker: the bot's scheduled work, in a process of its own (docs/web.md, "Background work").

    uv run python worker.py

What it runs: the gift-code polling and redemption runs, the reminders, the daily
calendar post, the alliances' notices, the KvK news and the update news after a deploy. It posts to
Discord over the REST API with the bot's token
(``services/discord_rest.py``) and never opens a gateway connection: the bot holds the
only one. It also takes the jobs that reach the gift-code runs (``handlers/gift_runs.py``)
from Redis: those the site queues and those the bot asks.

Only one worker runs these at a time: it holds the Redis lease ``worker``
(``services/leases.py``) while it does. A second worker waits for the lease; one that
loses it stops, and its container is started again. What a run has done is in the
database (pending codes, each account's result, when a reminder was last posted), so a
worker that starts continues where the last one stopped.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys

import discord
from anthropic import AsyncAnthropic
from dotenv import load_dotenv
from openai import AsyncOpenAI

from config import BotConfig
from config.logging_config import setup_logging
from db import init_db
from handlers import command_mentions
from handlers.alliance_notices import AllianceNoticeHandler
from handlers.calendar_handler import CalendarHandler
from handlers.event_handler import EventHandler
from handlers.gift_code_handler import GiftCodeHandler
from handlers.kvk_posts import KvkPostHandler
from handlers.update_news_handler import UpdateNewsHandler
from handlers.gift_runs import WorkerGiftJobs
from handlers.permissions import AccessPolicy
from handlers.worker_status import (
    BEAT_SECONDS,
    CALENDAR,
    GIFT_CODES,
    REMINDERS,
    WorkerHeartbeat,
)
from services.alliance_notice_source import AllianceNoticeSource
from services.event_scheduler_service import EventSchedulerService
from services.gift_code_service import GiftCodeService
from services.guild_configuration_service import GuildConfigurationService
from services.interaction_tracking_service import InteractionTrackingService
from services.jeabslist_service import JeabslistService
from services.kingshot_calendar_service import KingshotCalendarService
from services.player_info_service import PlayerInfoService
from services.player_registry_service import PlayerRegistryService
from services.translation_service import TranslationService, usable_translation
from services.calendar_ping_service import CalendarPingService
from services.discord_rest import RestDiscord
from services.kvk_dossier_service import KvKDossierService
from services.kvk_service import KVKService
from services.kvk_tracker import PASS_SECONDS as KVK_PASS_SECONDS
from services.kvk_tracker import KvkTracker
from services.gift_code_service import fetch_proxy_list
from services.leases import Lease, connect
from services.llm_client import (
    ClaudeLLM,
    FallbackLLM,
    LLMClient,
    LLMUsageTracker,
    NvidiaLLM,
    ProviderHealth,
)
from services.site_jobs import WORKER, SiteJobQueue, SiteJobRunner

logger = logging.getLogger("worker")

LEASE_NAME = "worker"
# The worker takes its jobs this often (a page or the bot waits for some of them).
JOB_POLL_SECONDS = 1.0
# Gift-code proxies (GIFT_PROXY_LIST_URL) are read again this often.
PROXY_LIST_SECONDS = 3600
# The worker's own server settings are read again this often: the bot changes them.
SETTINGS_CACHE_SECONDS = 30.0

# As the bot's (main.py): nothing pings @everyone, @here or a role unless the message asks
# for it (a reminder does).
DEFAULT_ALLOWED_MENTIONS = discord.AllowedMentions(everyone=False, roles=False, users=True, replied_user=False)


class Worker:
    """The services and handlers of the scheduled work, and their loops."""

    def __init__(self, config: BotConfig, *, redis=None, discord_client: RestDiscord | None = None, db=None):
        self.config = config
        self.redis = redis if redis is not None else connect(config.redis_url)
        self.discord = discord_client or RestDiscord(allowed_mentions=DEFAULT_ALLOWED_MENTIONS)
        self.db = db or init_db(config.database_url, keep_warm=True)
        self.jobs = SiteJobQueue(self.redis)
        self.runner = SiteJobRunner(self.jobs, consumer=WORKER)
        self.lease = Lease(self.redis, LEASE_NAME)
        self.exit_code = 0
        self._holding = False
        self._stopped = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self._clients: list[tuple[str, object]] = []
        self._build()

    # --- the parts ----------------------------------------------------------------------

    def _translation_llm(self) -> LLMClient:
        """As the bot's: Claude first when there is a key, NVIDIA otherwise and as the fallback."""
        config = self.config
        nvidia = AsyncOpenAI(
            base_url=config.nvidia_base_url,
            api_key=config.nvidia_api_key,
            timeout=config.llm_timeout_seconds,
            max_retries=1,
        )
        self._clients.append(("NVIDIA client", nvidia))
        usage = LLMUsageTracker()
        llm: LLMClient = NvidiaLLM(nvidia, config.nvidia_model, usage=usage)
        if config.anthropic_api_key:
            # No retries in the SDK, as in main.py: NVIDIA answers instead of a long wait.
            claude = AsyncAnthropic(api_key=config.anthropic_api_key, timeout=config.llm_timeout_seconds, max_retries=0)
            self._clients.append(("Claude client", claude))
            llm = FallbackLLM(
                [ClaudeLLM(claude, config.anthropic_model, health=ProviderHealth("Claude"), usage=usage), llm],
                timeout_seconds=config.llm_timeout_seconds,
                usable=usable_translation,
            )
        return llm

    def _build(self) -> None:
        config, db, discord_client = self.config, self.db, self.discord
        self.guild_configuration_service = GuildConfigurationService(
            default_use_random_replies=False, db_manager=db, cache_ttl_seconds=SETTINGS_CACHE_SECONDS
        )
        self.access_policy = AccessPolicy(
            config.admin_user_ids,
            guild_configuration_service=self.guild_configuration_service,
            banned_user_ids=config.banned_players,
        )
        self.translation_service = TranslationService(self._translation_llm())
        self.event_scheduler_service = EventSchedulerService(db)
        self.gift_code_service = GiftCodeService(db, proxy_urls=config.gift_proxy_urls)
        self.player_registry_service = PlayerRegistryService(
            db, operator_ids=config.admin_user_ids, server_limit=config.max_players_per_server
        )
        self.interaction_tracking_service = InteractionTrackingService(db)
        self.kingshot_data_service = JeabslistService(
            api_token=config.jeabslist_api_token,
            base_url=config.jeabslist_base_url,
            timeout_seconds=config.jeabslist_timeout_seconds,
        )
        self._clients.append(("game data client", self.kingshot_data_service))
        # Only the alliance notices still come from the old API.
        self.alliance_notice_source = AllianceNoticeSource(
            api_key=config.ks_data_api_key,
            base_url=config.ks_data_base_url,
            timeout_seconds=config.ks_data_timeout_seconds,
        )
        self._clients.append(("alliance notice client", self.alliance_notice_source))
        self.kingshot_calendar_service = KingshotCalendarService()
        self._clients.append(("event calendar client", self.kingshot_calendar_service))
        # Pings before calendar events: written as reminders at the start of each pass of
        # the reminder scheduler, which delivers them with the others.
        self.calendar_ping_service = CalendarPingService(db, self.kingshot_calendar_service)
        self.event_scheduler_service.add_feeder(self.calendar_ping_service.sync)
        # KvK pairs, prep points, each prep day's top and the castle winner, kept for the
        # kingdoms servers play in (services/kvk_tracker.py).
        self.kvk_tracker = KvkTracker(db, self.kingshot_data_service)
        self.kvk_service = KVKService()
        self._clients.append(("KvK history client", self.kvk_service))

        self.event_handler = EventHandler(
            self.event_scheduler_service,
            discord_client,
            admin_user_ids=config.admin_user_ids,
            access_policy=self.access_policy,
            guild_configuration_service=self.guild_configuration_service,
            load_artwork=self.calendar_ping_service.load_artwork,
        )
        # Registers its own shutdown steps on the client (``add_cleanup``).
        self.gift_code_handler = GiftCodeHandler(
            self.gift_code_service,
            PlayerInfoService(self.kingshot_data_service),
            discord_client,
            config,
            interaction_tracking_service=self.interaction_tracking_service,
            player_registry_service=self.player_registry_service,
            kingshot_data_service=self.kingshot_data_service,
            guild_configuration_service=self.guild_configuration_service,
            access_policy=self.access_policy,
        )
        self.calendar_handler = CalendarHandler(
            self.kingshot_calendar_service,
            discord_client,
            guild_configuration_service=self.guild_configuration_service,
            access_policy=self.access_policy,
        )
        self.update_news_handler = UpdateNewsHandler(
            discord_client, self.guild_configuration_service, self.translation_service
        )
        self.alliance_notice_handler = AllianceNoticeHandler(
            discord_client, self.guild_configuration_service, self.alliance_notice_source, self.translation_service
        )
        # Tells what the tracker found out; only the opponent's comparison asks the APIs.
        self.kvk_post_handler = KvkPostHandler(
            discord_client,
            self.guild_configuration_service,
            self.kvk_tracker.store,
            KvKDossierService(self.kingshot_data_service, self.kvk_service),
        )
        WorkerGiftJobs(self.gift_code_handler).register(self.runner)
        self.heartbeat = WorkerHeartbeat(
            self.redis,
            {
                REMINDERS: self.event_handler.is_scheduler_running,
                GIFT_CODES: self.gift_code_handler.is_polling_running,
                CALENDAR: self.calendar_handler.is_daily_post_running,
            },
            scheduler_health=self.event_handler.scheduler_health,
            code_list_readable=lambda: self.gift_code_handler.code_list_readable,
        )

    # --- running ------------------------------------------------------------------------

    def stop(self, exit_code: int = 0) -> None:
        """Ask the worker to stop (a signal, or the lease was lost)."""
        self.exit_code = max(self.exit_code, exit_code)
        self._stopped.set()

    def _every(self, seconds: float, step, name: str) -> asyncio.Task:
        async def loop() -> None:
            while True:
                await step()
                await asyncio.sleep(seconds)

        task = asyncio.create_task(loop(), name=name)
        self._tasks.append(task)
        return task

    async def _refresh_proxy_list(self) -> None:
        """Read GIFT_PROXY_LIST_URL again; on failure the current proxies stay."""
        try:
            fetched = await fetch_proxy_list(self.config.gift_proxy_list_url)
            if fetched is not None:
                await self.gift_code_service.set_proxy_urls([*self.config.gift_proxy_urls, *fetched])
        except Exception:
            logger.warning("Could not read the gift-code proxy list", exc_info=True)

    async def start(self) -> None:
        """Take the lease, log in to Discord over HTTP and start the loops."""
        await self.lease.wait()
        self._holding = True
        # Its connections stay open between the loops' turns (db/session.py).
        start_keep_warm = getattr(self.db, "start_keep_warm", None)
        if start_keep_warm is not None:
            start_keep_warm()
        self._tasks.append(
            asyncio.create_task(self.lease.keep(self._lost_lease), name="worker-lease")
        )
        await self.discord.start_rest(self.config.discord_token)
        # The posts name commands; with their IDs the names can be pressed.
        await command_mentions.load(self.discord)
        self._tasks.append(asyncio.create_task(self.discord.keep_fresh(), name="worker-servers"))

        self.event_handler.start_scheduler_task()
        self.gift_code_handler.start_polling_task()
        self.calendar_handler.start_daily_task()
        # What changed since the last deploy, told once to every server.
        self.update_news_handler.start()
        self.alliance_notice_handler.start()
        self.kvk_post_handler.start()
        self._every(JOB_POLL_SECONDS, self.runner.run_once, "worker-jobs")
        self._every(BEAT_SECONDS, self.heartbeat.beat, "worker-status")
        if self.config.gift_proxy_list_url:
            self._every(PROXY_LIST_SECONDS, self._refresh_proxy_list, "worker-proxies")
        self._every(KVK_PASS_SECONDS, self.kvk_tracker.run_once, "worker-kvk")
        logger.info(
            "Worker started: reminders, gift codes, daily calendar, update news, alliance notices, KvK news and details "
            "and their jobs"
        )

    async def _lost_lease(self) -> None:
        # Another worker may be running the same loops now: stop at once, and let the
        # container start again and wait for the lease.
        self.stop(exit_code=1)

    async def shutdown(self) -> None:
        """Stop the loops, letting what is half done finish or stay resumable, then close."""
        logger.info("Worker shutting down")
        for task in self._tasks:
            task.cancel()
        await self.runner.stop()
        # Together: each may wait for a message on its way, and `docker stop` gives 40 s in all.
        await asyncio.gather(
            self.event_handler.shutdown_scheduler(),
            self.calendar_handler.shutdown(),
            self.update_news_handler.stop(),
            self.alliance_notice_handler.stop(),
            self.kvk_post_handler.stop(),
        )
        await self.event_scheduler_service.close()
        # Registered on the client by the handlers: the gift-code runs, their API clients.
        await self.discord.run_cleanup()
        if self._holding:
            # A worker that only waited leaves the running one's report alone.
            await self.heartbeat.clear()
            await self.lease.release()
        for name, client in reversed(self._clients):
            try:
                await client.close()
            except Exception:
                logger.warning("Could not close the %s", name, exc_info=True)
        try:
            await self.discord.close()
        except Exception:
            logger.warning("Could not close the Discord client", exc_info=True)
        try:
            await self.db.close()
        except Exception:
            logger.warning("Could not close the database pool", exc_info=True)
        try:
            await self.redis.aclose()
        except Exception:
            logger.debug("Could not close the Redis client", exc_info=True)

    async def run(self) -> int:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, self.stop)
            except (NotImplementedError, RuntimeError):
                logger.debug("Signal handlers are not supported on this platform")
        starting = asyncio.create_task(self.start(), name="worker-start")
        stopped = asyncio.create_task(self._stopped.wait(), name="worker-stopped")
        try:
            done, _ = await asyncio.wait({starting, stopped}, return_when=asyncio.FIRST_COMPLETED)
            if starting in done and starting.exception() is not None:
                logger.critical("The worker could not start", exc_info=starting.exception())
                self.exit_code = 1
            else:
                await stopped
        finally:
            starting.cancel()
            stopped.cancel()
            await self.shutdown()
        return self.exit_code


def main() -> None:
    load_dotenv()
    # logs/worker.log: never the bot's file, which .env.local's BOT_INSTANCE names.
    setup_logging(os.getenv("LOG_LEVEL", "INFO"), instance="worker")
    try:
        config = BotConfig.from_env()
    except ValueError as error:
        logger.error("Configuration error: %s", error)
        sys.exit(2)
    if not config.redis_url:
        logger.error("Configuration error: REDIS_URL is not set")
        sys.exit(2)
    sys.exit(asyncio.run(Worker(config).run()))


if __name__ == "__main__":
    main()
