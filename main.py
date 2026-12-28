"""
Discord Translation Bot - Main Entry Point
Follows SOLID principles for maintainability and extensibility.
"""

import asyncio
import logging
import os
import signal
import sys
from datetime import datetime, UTC
from collections.abc import Awaitable, Callable

import discord
from anthropic import AsyncAnthropic
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv
from openai import AsyncOpenAI

from config import BotConfig
from config.logging_config import describe_error, setup_logging
from db import init_db
from handlers.alliance_notices import OriginalNoticeButton
from handlers.calendar_handler import CalendarHandler
from handlers.event_handler import EventHandler
from handlers.gift_code_handler import GiftCodeHandler
from handlers.guild_config_handler import GuildConfigHandler
from handlers.help_handler import HelpHandler
from handlers.kvk_handler import KVKHandler
from handlers.leaderboard_handler import LeaderboardHandler
from handlers.owner_alerts import CHECK_MINUTES, OwnerAlerts, OwnerChecks
from handlers.player_info_handler import PlayerInfoHandler
from handlers.status_handler import StatusHandler
from handlers.translation_handler import TranslationHandler
from handlers.update_news_handler import UpdateNewsHandler
from handlers.chat_actions import register_chat_actions
from handlers.game_site_jobs import GameSiteJobs
from handlers.i18n import BotTranslator, tr
from handlers.gift_runs import RemoteGiftRuns
from handlers.permissions import AccessPolicy, build_denied_embed
from handlers.setup_prompts import bot_can_post
from handlers.site_jobs import SiteJobs
from handlers.ui import EmbedColors, site_view
from handlers.worker_status import WorkerStatus
from services.chatbot_service import ChatbotService
from services.database_health_service import DatabaseHealthService
from services.event_scheduler_service import EventSchedulerService
from services.gift_code_service import GiftCodeService
from services.guild_configuration_service import GuildConfigurationService
from services.interaction_tracking_service import InteractionTrackingService
from services.jeabslist_service import JeabslistService
from services.kingshot_calendar_service import KingshotCalendarService
from services.kingshot_rag_service import KingshotRAGService
from services.kvk_service import KVKService
from services.player_history_service import PlayerHistoryService
from services.player_info_service import PlayerInfoService
from services.player_registry_service import PlayerRegistryService
from services.translation_service import TranslationService, usable_translation
from services.calendar_ping_service import CalendarPingService
from services.chat_images import ChatImageLoader
from services.chat_tools import build_chat_tool_registry
from services.chatbot_service import FallbackChatbotService, IChatbotService
from services.claude_chatbot_service import ClaudeChatbotService
from services.discord_directory_service import DiscordDirectoryService
from services.game_snapshots import SnapshotStore
from services.kvk_dossier_service import KvKDossierService
from services.event_boards_service import EventBoardsService
from services.kvk_forecast_service import KvkForecastService
from services.kvk_tracker import KvkDetails
from services.leaderboard_service import LeaderboardService
from services.leases import connect as connect_redis
from services.llm_client import (
    ClaudeLLM,
    FallbackLLM,
    LLMClient,
    LLMUsageTracker,
    NvidiaLLM,
    ProviderHealth,
)
from services.picture_store import PictureStore
from services.player_avatar_service import PlayerAvatarService
from services.site_jobs import SiteJobQueue, SiteJobRunner
from services.transfer_service import TransferService
from services.usage_stats_service import UsageStatsService

logger = logging.getLogger(__name__)

# Never let user- or model-controlled text ping @everyone, @here or roles. Messages
# that should ping (event reminders, job completion) opt in explicitly.
DEFAULT_ALLOWED_MENTIONS = discord.AllowedMentions(
    everyone=False, roles=False, users=True, replied_user=False
)


class BotCommandTree(app_commands.CommandTree):
    """Command tree with a global ban check and a safety-net error handler."""

    access_policy: AccessPolicy | None = None
    usage_stats = None

    def _count_usage(self, interaction: discord.Interaction) -> None:
        """Count and log slash and context-menu commands (not autocomplete or buttons)."""
        stats = self.usage_stats
        command = interaction.command
        if command is None or interaction.type is not discord.InteractionType.application_command:
            return
        # Says what a user did just before an error; the arguments are left out.
        logger.info(
            "Command /%s by user %s in guild %s",
            command.qualified_name,
            interaction.user.id,
            interaction.guild_id,
        )
        if stats is None:
            return
        try:
            stats.record(command.qualified_name, interaction.guild_id)
        except Exception:
            logger.debug("Could not count command usage", exc_info=True)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        policy = self.access_policy
        if policy is not None and policy.is_banned(interaction.user.id):
            logger.info("Ignored interaction from banned user %s", interaction.user.id)
            # Autocomplete interactions cannot receive a message response.
            if interaction.type is discord.InteractionType.autocomplete:
                return False
            embed = build_denied_embed(
                tr(interaction, "You can't use this bot.", "Ви не можете користуватися цим ботом."),
                interaction,
            )
            if not interaction.response.is_done():
                try:
                    await interaction.response.send_message(embed=embed, ephemeral=True)
                except discord.HTTPException:
                    logger.debug("Could not notify banned user", exc_info=True)
            return False
        self._count_usage(interaction)
        return True

    async def on_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        command_name = (
            interaction.command.qualified_name if interaction.command else "unknown"
        )
        # CommandOnCooldown subclasses CheckFailure, so it must be tested first.
        if isinstance(error, app_commands.CommandOnCooldown):
            seconds = f"{error.retry_after:.0f}"
            message = tr(
                interaction,
                f"Slow down — try again in {seconds} s.",
                f"Не так швидко — спробуйте ще раз за {seconds} с.",
            )
        elif isinstance(error, app_commands.CheckFailure):
            logger.info(
                "Check failed for /%s by %s: %s",
                command_name,
                interaction.user.id,
                error,
            )
            message = tr(
                interaction,
                "You can't use this command here.",
                "Тут цією командою користуватися не можна.",
            )
        else:
            original = getattr(error, "original", error)
            logger.error(
                "Unhandled error in /%s (user=%s guild=%s)",
                command_name,
                interaction.user.id,
                interaction.guild_id,
                exc_info=(type(original), original, original.__traceback__),
            )
            message = tr(
                interaction,
                "Something went wrong while running this command. Try again in a moment.",
                "Під час виконання команди щось пішло не так. Спробуйте ще раз за хвилину.",
            )
        try:
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
        except discord.HTTPException:
            logger.debug("Could not report command error to the user", exc_info=True)


# The bot never joins voice: no "PyNaCl is not installed" warning on every start.
discord.VoiceClient.warn_nacl = False


class DSBot(commands.Bot):
    """Bot with graceful shutdown on SIGTERM and ordered resource cleanup."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._cleanup_callbacks: list[tuple[str, Callable[[], Awaitable[object]]]] = []
        self._closing = False

    def add_cleanup(self, name: str, callback: Callable[[], Awaitable[object]]) -> None:
        """Register an async cleanup step that runs while the event loop is alive."""
        self._cleanup_callbacks.append((name, callback))

    async def setup_hook(self) -> None:
        # Ukrainian descriptions of the commands, sent with them when they are synced.
        await self.tree.set_translator(BotTranslator())
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(
                    sig, lambda s=sig: asyncio.create_task(self._shutdown(s))
                )
            except (NotImplementedError, RuntimeError):
                logger.debug("Signal handlers are not supported on this platform")

    async def _shutdown(self, sig: signal.Signals) -> None:
        logger.info("Received %s, shutting down gracefully", sig.name)
        await self.close()

    async def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        # Run in reverse registration order: stop background work before closing the
        # clients and the database pool it uses.
        for name, callback in reversed(self._cleanup_callbacks):
            try:
                await asyncio.wait_for(callback(), timeout=15)
                logger.info("Shutdown step completed: %s", name)
            except Exception:
                logger.exception("Shutdown step failed: %s", name)
        await super().close()


class TranslatorBot:
    """Main bot class - Dependency Injection and Single Responsibility."""

    def __init__(self, config: BotConfig, *, redis=None):
        """
        Initialize the bot with configuration and services.

        Args:
            config: Bot configuration object
            redis: Redis client for the jobs (tests); by default one for ``REDIS_URL``
        """
        self.config = config
        self.started_at = datetime.now(UTC)
        self._has_logged_ready = False
        self._has_synced_commands = False
        logger.info("Initializing TranslatorBot")

        # Initialize database
        logger.info("Initializing database...")
        # Its connections stay open between commands (start_keep_warm in on_ready).
        self.db_manager = init_db(config.database_url, keep_warm=True)
        logger.info("Database manager initialized")

        # Setup Discord bot
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        self.bot = DSBot(
            command_prefix=config.command_prefix,
            intents=intents,
            allowed_mentions=DEFAULT_ALLOWED_MENTIONS,
            tree_cls=BotCommandTree,
            # discord.py's own help lists only the prefix commands; the prefix "help" that
            # HelpHandler registers points to /help, which explains everything.
            help_command=None,
        )
        self.bot.add_cleanup("database pool", self.db_manager.close)
        # Jobs of the web site, questions to the worker and its status (services/site_jobs.py).
        self.redis = redis if redis is not None else connect_redis(config.redis_url)
        self.bot.add_cleanup("Redis connection", self.redis.aclose)
        logger.info(f"Discord bot created with prefix: {config.command_prefix}")

        # Initialize services
        logger.info("Initializing services...")
        self.nvidia_client = AsyncOpenAI(
            base_url=config.nvidia_base_url,
            api_key=config.nvidia_api_key,
            timeout=config.llm_timeout_seconds,
            max_retries=1,
        )
        self.bot.add_cleanup("NVIDIA client", self.nvidia_client.close)
        self.llm_usage = LLMUsageTracker()
        translation_llm: LLMClient = NvidiaLLM(
            self.nvidia_client, config.nvidia_model, usage=self.llm_usage
        )
        # With an Anthropic key, Claude answers first; NVIDIA takes over while Claude is
        # out of credit or failing (docs/ai-providers.md).
        self.claude_client: AsyncAnthropic | None = None
        self.claude_health: ProviderHealth | None = None
        if config.anthropic_api_key:
            # No retries in the SDK: it sleeps for as long as a rate limit asks, up to a
            # minute, while NVIDIA could answer at once.
            self.claude_client = AsyncAnthropic(
                api_key=config.anthropic_api_key,
                timeout=config.llm_timeout_seconds,
                max_retries=0,
            )
            self.bot.add_cleanup("Claude client", self.claude_client.close)
            self.claude_health = ProviderHealth("Claude")
            translation_llm = FallbackLLM(
                [
                    ClaudeLLM(
                        self.claude_client,
                        config.anthropic_model,
                        health=self.claude_health,
                        usage=self.llm_usage,
                    ),
                    translation_llm,
                ],
                timeout_seconds=config.llm_timeout_seconds,
                usable=usable_translation,
            )
        self.translation_service = TranslationService(translation_llm)
        self.event_scheduler_service = EventSchedulerService(self.db_manager)
        self.gift_code_service = GiftCodeService(
            self.db_manager, proxy_urls=config.gift_proxy_urls
        )
        self.bot.add_cleanup("gift-code API clients", self.gift_code_service.close)
        self.player_registry_service = PlayerRegistryService(
            self.db_manager,
            operator_ids=config.admin_user_ids,
            server_limit=config.max_players_per_server,
        )
        self.guild_configuration_service = GuildConfigurationService(
            default_use_random_replies=False,
            db_manager=self.db_manager,
        )
        self.access_policy = AccessPolicy(
            config.admin_user_ids,
            guild_configuration_service=self.guild_configuration_service,
            banned_user_ids=config.banned_players,
        )
        self.bot.tree.access_policy = self.access_policy
        self.interaction_tracking_service = InteractionTrackingService(self.db_manager)
        self.usage_stats_service = UsageStatsService(self.db_manager)
        self.bot.tree.usage_stats = self.usage_stats_service
        # Registered right after the pool, so the last counters are saved before it closes.
        self.bot.add_cleanup("command usage counters", self.usage_stats_service.flush)
        self.database_health_service = DatabaseHealthService(self.db_manager)
        self.kvk_service = KVKService()
        self.bot.add_cleanup("KVK history client", self.kvk_service.close)
        self.kingshot_calendar_service = KingshotCalendarService()
        self.bot.add_cleanup(
            "event calendar client", self.kingshot_calendar_service.close
        )
        self.kingshot_data_service = JeabslistService(
            api_token=config.jeabslist_api_token,
            base_url=config.jeabslist_base_url,
            timeout_seconds=config.jeabslist_timeout_seconds,
        )
        self.bot.add_cleanup("game data client", self.kingshot_data_service.close)
        self.player_info_service = PlayerInfoService(self.kingshot_data_service)
        self.kingshot_rag_service = KingshotRAGService(
            self.db_manager,
            self.nvidia_client,
            embedding_model=config.nvidia_embedding_model,
            chat_model=config.nvidia_model,
            max_distance=config.kingshot_rag_max_distance,
        )
        # Prep points and each prep day's top, kept by the worker (services/kvk_tracker.py).
        self.kvk_details = KvkDetails(self.db_manager, self.kingshot_data_service)
        self.kvk_forecast_service = KvkForecastService(self.kingshot_data_service)
        self.transfer_service = TransferService(self.kingshot_data_service)
        self.kvk_dossier_service = KvKDossierService(
            self.kingshot_data_service, self.kvk_service
        )
        self.leaderboard_service = LeaderboardService(self.kingshot_data_service)
        self.event_boards_service = EventBoardsService(self.kingshot_data_service)
        # Pings before calendar events. The bot saves a server's choice and writes its
        # reminders at once; the worker's reminder scheduler keeps them current (worker.py).
        self.calendar_ping_service = CalendarPingService(
            self.db_manager, self.kingshot_calendar_service
        )
        # Chat replies use the same OpenAI-compatible NIM client. Direct mentions may call
        # read-only, server-scoped tools through the tool-capable NVIDIA_MODEL.
        self.chat_tool_registry = build_chat_tool_registry(
            event_scheduler_service=self.event_scheduler_service,
            gift_code_service=self.gift_code_service,
            kingshot_data_service=self.kingshot_data_service,
            rag_service=self.kingshot_rag_service,
            calendar_service=self.kingshot_calendar_service,
            guild_configuration_service=self.guild_configuration_service,
        )
        self.chatbot_service: IChatbotService = ChatbotService(
            # It has its own attempts and backoff (docs/contextual-chat.md).
            self.nvidia_client.with_options(max_retries=0),
            model=config.nvidia_chat_model,
            seed=42,
            tool_model=config.nvidia_model,
            gate_model=config.nvidia_model,
            tools=self.chat_tool_registry,
            max_chat_response_chars=config.max_chat_response_chars,
            usage=self.llm_usage,
        )
        if self.claude_client is not None and self.claude_health is not None:
            self.chatbot_service = FallbackChatbotService(
                ClaudeChatbotService(
                    self.claude_client,
                    model=config.anthropic_chat_model,
                    gate_model=config.anthropic_model,
                    tools=self.chat_tool_registry,
                    max_chat_response_chars=config.max_chat_response_chars,
                    usage=self.llm_usage,
                ),
                self.chatbot_service,
                self.claude_health,
            )
        logger.info("All services initialized")

        # Initialize handlers
        logger.info("Initializing handlers...")
        self.chat_image_loader: ChatImageLoader | None = None
        if config.chat_max_images > 0:
            self.chat_image_loader = ChatImageLoader()
            self.bot.add_cleanup("chat image client", self.chat_image_loader.close)
        self.translation_handler = TranslationHandler(
            self.translation_service,
            self.chatbot_service,
            self.bot,
            config,
            interaction_tracking_service=self.interaction_tracking_service,
            guild_configuration_service=self.guild_configuration_service,
            access_policy=self.access_policy,
            image_loader=self.chat_image_loader,
        )
        self.update_news_handler = UpdateNewsHandler(
            self.bot,
            self.guild_configuration_service,
            self.translation_service,
        )
        self.event_handler = EventHandler(
            self.event_scheduler_service,
            self.bot,
            admin_user_ids=config.admin_user_ids,
            access_policy=self.access_policy,
            guild_configuration_service=self.guild_configuration_service,
        )
        # Pictures go to PICTURES_DIR, which the web service reads (compose.yaml).
        self.picture_store = PictureStore()
        self.discord_directory_service = DiscordDirectoryService(
            self.db_manager,
            self.picture_store,
            can_post=bot_can_post,
            find_guild=self.bot.get_guild,
        )
        self.bot.add_cleanup(
            "names for the web site", self.discord_directory_service.close
        )
        # Who manages a server depends on its manager role: the site's member list follows it.
        self.guild_configuration_service.add_listener(self._on_settings_changed)
        self.player_avatar_service = PlayerAvatarService(
            self.db_manager, self.kingshot_data_service, self.picture_store
        )
        self.player_info_handler = PlayerInfoHandler(
            self.player_info_service,
            self.bot,
            interaction_tracking_service=self.interaction_tracking_service,
            kingshot_data_service=self.kingshot_data_service,
            guild_configuration_service=self.guild_configuration_service,
            player_avatar_service=self.player_avatar_service,
            leaderboard_service=self.leaderboard_service,
        )
        self.kvk_handler = KVKHandler(
            self.kvk_service,
            self.bot,
            dossier_service=self.kvk_dossier_service,
            guild_configuration_service=self.guild_configuration_service,
            details_service=self.kvk_details,
            forecast_service=self.kvk_forecast_service,
        )
        self.leaderboard_handler = LeaderboardHandler(
            self.leaderboard_service,
            self.bot,
            guild_configuration_service=self.guild_configuration_service,
            event_boards_service=self.event_boards_service,
        )
        self.gift_code_handler = GiftCodeHandler(
            self.gift_code_service,
            self.player_info_service,
            self.bot,
            config,
            interaction_tracking_service=self.interaction_tracking_service,
            player_registry_service=self.player_registry_service,
            kingshot_data_service=self.kingshot_data_service,
            guild_configuration_service=self.guild_configuration_service,
            access_policy=self.access_policy,
        )
        self.calendar_handler = CalendarHandler(
            self.kingshot_calendar_service,
            self.bot,
            guild_configuration_service=self.guild_configuration_service,
            access_policy=self.access_policy,
            ping_service=self.calendar_ping_service,
            transfer_service=self.transfer_service,
        )
        # Event pings live with the reminders too: that is where managers look for them.
        if self.calendar_handler.ping_service is not None:
            self.event_handler.open_pings_panel = self.calendar_handler.open_pings
        # Chat tools that post what a command would: a /player card, a reminder preview,
        # the calendar (handlers/chat_actions.py). The chat services hold the same registry.
        register_chat_actions(
            self.chat_tool_registry,
            player_info_handler=self.player_info_handler,
            event_handler=self.event_handler,
            calendar_handler=self.calendar_handler,
            guild_configuration_service=self.guild_configuration_service,
        )
        self.guild_config_handler = GuildConfigHandler(
            self.bot,
            self.guild_configuration_service,
            admin_user_ids=config.admin_user_ids,
            access_policy=self.access_policy,
            calendar_handler=self.calendar_handler,
            gift_handler=self.gift_code_handler,
        )

        # What the web site asks the bot to do (services/site_jobs.py), from Redis.
        self.site_job_queue = SiteJobQueue(self.redis)
        # Most of their time jobs wait: for the game's API, or minutes for an alliance's Governor
        # IDs. A few such imports must not keep everyone else's requests from starting.
        self.site_job_runner = SiteJobRunner(self.site_job_queue, max_running=12)
        # The gift-code runs, the reminders, the daily calendar and the update news run in
        # the worker (worker.py). What touches a run is asked of it through Redis.
        self.gift_code_handler.use_remote_runs(RemoteGiftRuns(self.site_job_queue))
        self.worker_status = WorkerStatus(self.redis)
        # What /status shows, told to the owners when it stays broken.
        self.owner_alerts = OwnerAlerts(
            self.redis,
            self._dm_owner,
            config.admin_user_ids,
            # A report of its own: /status refreshes the one above at any moment.
            OwnerChecks(WorkerStatus(self.redis), self.kingshot_data_service, self.gift_code_service).all(),
        )
        site_jobs = SiteJobs(
            self.bot,
            access_policy=self.access_policy,
            player_registry_service=self.player_registry_service,
            player_info_service=self.player_info_service,
            interaction_tracking_service=self.interaction_tracking_service,
            gift_code_handler=self.gift_code_handler,
            max_self_registered=config.max_self_registered_players,
            guild_configuration_service=self.guild_configuration_service,
            calendar_handler=self.calendar_handler,
            scheduler_service=self.event_scheduler_service,
            queue=self.site_job_queue,
        )
        site_jobs.register(self.site_job_runner)
        GameSiteJobs(
            site_jobs,
            store=SnapshotStore(self.db_manager),
            calendar_service=self.kingshot_calendar_service,
            kvk_service=self.kvk_service,
            kvk_details=self.kvk_details,
            kvk_forecast=self.kvk_forecast_service,
            transfer_service=self.transfer_service,
            player_history=PlayerHistoryService(self.kingshot_data_service),
            event_boards=self.event_boards_service,
            leaderboard_service=self.leaderboard_service,
            ping_service=self.calendar_ping_service,
            guild_configuration_service=self.guild_configuration_service,
        ).register(self.site_job_runner)

        self.status_handler = StatusHandler(
            self.bot,
            config,
            # The loops are the worker's: /status reads its report (handlers/worker_status.py).
            event_handler=self.worker_status,
            gift_code_handler=self.worker_status,
            calendar_handler=self.worker_status,
            database_health_service=self.database_health_service,
            kingshot_data_service=self.kingshot_data_service,
            started_at=self.started_at,
            access_policy=self.access_policy,
            usage_stats_service=self.usage_stats_service,
            llm_usage=self.llm_usage,
            claude_health=self.claude_health,
            guild_configuration_service=self.guild_configuration_service,
            ping_service=self.calendar_ping_service,
        )
        self.help_handler = HelpHandler(
            self.bot,
            admin_user_ids=config.admin_user_ids,
            access_policy=self.access_policy,
            guild_configuration_service=self.guild_configuration_service,
            sees_pictures=self.chat_image_loader is not None,
        )

        # Shutdown runs in reverse registration order: these stop background work
        # before the API clients and the database pool above are closed.
        self.bot.add_cleanup("maintenance", self._stop_maintenance)
        self.bot.add_cleanup("web site jobs", self._stop_site_jobs)
        self._maintenance_loop = tasks.loop(hours=24)(self._run_maintenance)
        # Names and pictures for the web site (docs/web.md).
        self._directory_loop = tasks.loop(hours=6)(self._sync_directory)
        self._player_avatar_loop = tasks.loop(minutes=30)(
            self.player_avatar_service.run
        )
        # Players opened on the web site.
        self._wanted_photo_loop = tasks.loop(minutes=1)(
            self.player_avatar_service.run_wanted
        )
        self._usage_flush_loop = tasks.loop(minutes=5)(self.usage_stats_service.flush)
        self._owner_alert_loop = tasks.loop(minutes=CHECK_MINUTES)(self.owner_alerts.run_once)
        # A visitor waits for these, so the list is read every second (one Redis call).
        self._site_job_loop = tasks.loop(seconds=1)(self.site_job_runner.run_once)
        logger.info("All handlers initialized")

        # Setup bot
        self._setup_events()
        self._setup_handlers()
        logger.info("Bot setup complete")

    def _setup_events(self):
        """Register bot events."""

        @self.bot.event
        async def on_ready():
            # Once (again on a reconnect it does nothing): keep the database connections open.
            self.db_manager.start_keep_warm()
            guilds_summary = ", ".join(
                f"{guild.name}({guild.id})" for guild in self.bot.guilds
            )
            if not self._has_logged_ready:
                logger.info(
                    "Bot ready: user=%s id=%s prefix=%s guilds=%s [%s]",
                    self.bot.user,
                    self.bot.user.id,
                    self.config.command_prefix,
                    len(self.bot.guilds),
                    guilds_summary,
                )
                self._has_logged_ready = True
            else:
                logger.info(
                    "Bot reconnected: user=%s guilds=%s",
                    self.bot.user,
                    len(self.bot.guilds),
                )

            # Sync slash commands
            if not self._has_synced_commands:
                try:
                    logger.info("Syncing slash commands...")
                    synced = await self.bot.tree.sync()
                    # /help mentions commands by ID, so they are clickable.
                    self.help_handler.remember_commands(synced)
                    command_names = ", ".join(f"/{cmd.name}" for cmd in synced)
                    logger.info(
                        "Synced %s slash command(s): %s", len(synced), command_names
                    )
                    self._has_synced_commands = True
                except Exception as e:
                    logger.error(f"Failed to sync slash commands: {describe_error(e)}")

            # Servers that used the old Translator role keep their translation.
            await self.translation_handler.adopt_translator_roles(self.bot.guilds)

            # Buttons of gift-code panels posted before this start work again.
            self.gift_code_handler.register_persistent_views()
            self.calendar_handler.register_persistent_views()
            self.kvk_handler.refresh_pairs()

            # The reminders, the gift-code polling and runs, the daily calendar and the
            # update news run in the worker (worker.py), never here: one runner each.
            if not self._maintenance_loop.is_running():
                self._maintenance_loop.start()
            if not self._directory_loop.is_running():
                self._directory_loop.start()
            if not self._player_avatar_loop.is_running():
                self._player_avatar_loop.start()
            if not self._wanted_photo_loop.is_running():
                self._wanted_photo_loop.start()
            if not self._usage_flush_loop.is_running():
                self._usage_flush_loop.start()
            if not self._site_job_loop.is_running():
                self._site_job_loop.start()
            if not self._owner_alert_loop.is_running():
                self._owner_alert_loop.start()

        @self.bot.event
        async def on_command_error(ctx, error):
            """Handle command errors."""
            # Replacing Bot.on_command_error drops discord.py's own skip for commands with a
            # local error handler (!t, !en): without this check they would get two replies.
            if ctx.command is not None and ctx.command.has_error_handler():
                return
            if isinstance(error, commands.CommandNotFound):
                logger.warning(
                    f"Unknown command attempted by {ctx.author}: {ctx.message.content}"
                )
            elif isinstance(error, commands.MissingRequiredArgument):
                logger.warning(
                    f"Missing argument for command by {ctx.author}: {ctx.command}"
                )
                await ctx.send(
                    f"❌ Missing required argument: `{error.param.name}`. "
                    f"See {self.help_handler.mention('help')} for how to use it."
                )
            elif isinstance(error, commands.BadArgument):
                logger.warning(
                    f"Bad argument for command by {ctx.author}: {ctx.command} - {error}"
                )
                await ctx.send(
                    "❌ Invalid argument provided. "
                    f"See {self.help_handler.mention('help')} for how to use the command."
                )
            else:
                logger.error(
                    f"Command error in {ctx.command} by {ctx.author}: {error}",
                    exc_info=error,
                )
                await ctx.send(
                    "❌ An unexpected error occurred while processing the command."
                )

        @self.bot.event
        async def on_guild_join(guild):
            """Log the join and post a short setup hint for the server's managers."""
            logger.info(
                f"Bot joined new guild: {guild.name} (ID: {guild.id}) - {guild.member_count} members"
            )
            await self.translation_handler.adopt_translator_role(guild)
            # A new server reads the welcome message, not the news of before it joined.
            await self.update_news_handler.mark_seen(guild.id)
            await self._send_welcome(guild)
            await self._directory(
                "save server", self.discord_directory_service.sync_guild, guild
            )

        @self.bot.event
        async def on_guild_remove(guild):
            """Log when bot leaves a guild."""
            logger.info(f"Bot removed from guild: {guild.name} (ID: {guild.id})")
            await self._directory(
                "forget server", self.discord_directory_service.mark_left, guild.id
            )

        @self.bot.event
        async def on_guild_available(guild):
            # At start every server comes up before on_ready, which starts the directory
            # loop: its first pass (sync_all) saves them all, so they are not saved twice.
            if not self._directory_loop.is_running():
                return
            # After an outage on Discord's side the member list may have changed unseen.
            await self._directory(
                "save server", self.discord_directory_service.sync_guild, guild
            )

        @self.bot.event
        async def on_guild_update(before, after):
            if (before.name, before.icon) != (after.name, after.icon):
                await self._directory(
                    "rename server", self.discord_directory_service.save_guild, after
                )
            if before.owner_id != after.owner_id:
                # The server's owner has every permission, so who manages changed.
                await self._directory(
                    "save members", self.discord_directory_service.sync_members, after
                )

        # Who is in a server and who manages it: the web site's access rests on these.

        @self.bot.event
        async def on_member_join(member):
            await self._directory(
                "save member", self.discord_directory_service.save_member, member
            )

        @self.bot.event
        async def on_raw_member_remove(payload):
            # The raw event also comes for members the bot did not have cached.
            await self._directory(
                "drop member",
                self.discord_directory_service.drop_member,
                payload.guild_id,
                payload.user.id,
            )

        @self.bot.event
        async def on_member_update(before, after):
            if before.roles == after.roles:
                return
            if self.bot.user is not None and after.id == self.bot.user.id:
                # The bot's own roles decide where it may post.
                await self._directory(
                    "save server",
                    self.discord_directory_service.sync_guild,
                    after.guild,
                )
            else:
                await self._directory(
                    "save member", self.discord_directory_service.save_member, after
                )

        @self.bot.event
        async def on_guild_role_create(role):
            await self._directory(
                "save role", self.discord_directory_service.save_role, role
            )

        @self.bot.event
        async def on_guild_role_update(before, after):
            await self._directory(
                "save role", self.discord_directory_service.save_role, after
            )
            if before.permissions != after.permissions:
                # Every holder of the role may have become a manager or stopped being
                # one, and the bot may post in other channels than before.
                await self._directory(
                    "save server",
                    self.discord_directory_service.sync_guild,
                    after.guild,
                )

        @self.bot.event
        async def on_guild_role_delete(role):
            # Its holders may have been managers through it, and the bot may have posted through it.
            await self._directory(
                "save server", self.discord_directory_service.sync_guild, role.guild
            )

        @self.bot.event
        async def on_guild_channel_create(channel):
            await self._directory(
                "save channel", self.discord_directory_service.save_channel, channel
            )

        @self.bot.event
        async def on_guild_channel_update(before, after):
            await self._directory(
                "save channel", self.discord_directory_service.save_channel, after
            )

        @self.bot.event
        async def on_guild_channel_delete(channel):
            await self._directory(
                "drop channel",
                self.discord_directory_service.drop_channel,
                channel.id,
                channel.guild.id,
            )

        @self.bot.event
        async def on_user_update(before, after):
            if before.avatar != after.avatar:
                await self._directory(
                    "save avatar", self.discord_directory_service.save_avatar, after
                )

    async def _directory(self, what: str, action, *args) -> None:
        """Names and avatars are for the web site: a failure is logged, never raised into an
        event. The directory service saves the server again shortly after a failed write."""
        try:
            await action(*args)
        except Exception:
            logger.warning("Could not %s for the web site", what, exc_info=True)

    async def _on_settings_changed(self, guild_id: int, changed: set[str]) -> None:
        if "manager_role_id" not in changed:
            return
        guild = self.bot.get_guild(guild_id)
        if guild is not None:
            await self._directory(
                "save members", self.discord_directory_service.sync_members, guild
            )

    async def _stop_site_jobs(self) -> None:
        if self._site_job_loop.is_running():
            self._site_job_loop.cancel()
        await self.site_job_runner.stop()

    async def _sync_directory(self) -> None:
        await self._directory(
            "save names and avatars",
            self.discord_directory_service.sync_all,
            list(self.bot.guilds),
            self.bot.get_user,
        )

    async def _stop_maintenance(self) -> None:
        for loop in (
            self._maintenance_loop,
            self._directory_loop,
            self._player_avatar_loop,
            self._wanted_photo_loop,
            self._owner_alert_loop,
        ):
            if loop.is_running():
                loop.cancel()
        if self._usage_flush_loop.is_running():
            self._usage_flush_loop.cancel()

    async def _dm_owner(self, user_id: int, embed: discord.Embed) -> bool:
        """A private message to a bot owner; False when Discord does not deliver it."""
        try:
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            await user.send(embed=embed)
            return True
        except discord.HTTPException:
            return False

    async def _run_maintenance(self) -> None:
        """Daily housekeeping: drop stored data past its retention.

        Each step is independent: one failing purge must not skip the others or stop
        the daily loop.
        """
        for name, purge in (
            (
                "old gift-code announcement records",
                self.gift_code_service.purge_announcements,
            ),
            ("old gift-code re-run times", self.gift_code_service.purge_manager_reruns),
            ("old command usage counters", self.usage_stats_service.purge_old),
        ):
            try:
                deleted = await purge()
                if deleted:
                    logger.info("Purged %s %s", deleted, name)
            except Exception:
                logger.exception("Purge of %s failed", name)
        retention_days = self.config.translation_log_retention_days
        purge = getattr(
            self.interaction_tracking_service, "purge_old_translation_logs", None
        )
        if retention_days <= 0 or purge is None:
            return
        try:
            deleted = await purge(retention_days)
            logger.info(
                "Purged %s translation log rows older than %s days",
                deleted,
                retention_days,
            )
        except Exception:
            logger.exception("Translation log purge failed")

    async def _send_welcome(self, guild: discord.Guild) -> None:
        channel = guild.system_channel
        me = guild.me
        if (
            channel is None
            or me is None
            or not channel.permissions_for(me).send_messages
        ):
            channel = next(
                (
                    c
                    for c in guild.text_channels
                    if me is not None and c.permissions_for(me).send_messages
                ),
                None,
            )
        if channel is None:
            return
        # Clickable commands: a manager on a phone taps one instead of typing it.
        await self.help_handler.ensure_command_ids()
        mention = self.help_handler.mention
        # Two fields, so members can skip straight past the managers' part.
        embed = discord.Embed(
            title=f"Thanks for adding {getattr(self.bot.user, 'display_name', None) or 'the bot'}",
            color=EmbedColors.NEUTRAL,
        )
        embed.add_field(
            name="For server managers",
            value=(
                f"Run {mention('settings')}. Its three-step checklist sets the server's kingdom, the "
                "gift-code channel with the gift-code panel, and the daily event calendar. Pick the "
                "server's languages there too, and chat is translated between them automatically. The "
                "button below opens the same settings on the web site."
            ),
            inline=False,
        )
        embed.add_field(
            name="For everyone",
            value=(
                f"Run {mention('gift')} to get new gift codes redeemed for you automatically, and "
                f"{mention('help')} for everything else: player lookups, rankings, KvK, the event "
                "calendar, reminders and translation (right-click a message → Apps → Translate)."
            ),
            inline=False,
        )
        try:
            await channel.send(
                embed=embed,
                view=site_view("Set up on the web", f"/s/{guild.id}/settings"),
            )
        except discord.HTTPException:
            logger.debug(
                "Could not send welcome message in guild %s", guild.id, exc_info=True
            )

    def _setup_handlers(self):
        """Register all command and event handlers."""
        logger.info("Registering command handlers...")
        self.player_info_handler.register_commands()
        self.kvk_handler.register_commands()
        self.leaderboard_handler.register_commands()
        self.translation_handler.register_commands()
        self.translation_handler.register_events()
        self.event_handler.register_commands()
        self.gift_code_handler.register_commands()
        self.calendar_handler.register_commands()
        self.guild_config_handler.register_commands()
        self.status_handler.register_commands()
        self.help_handler.register_commands()
        # Under the alliance notices, which the worker posts; the bot answers the press.
        self.bot.add_dynamic_items(OriginalNoticeButton)
        logger.info("All command handlers registered")

    def run(self):
        """Start the bot. Cleanup runs inside ``DSBot.close`` on the live event loop."""
        logger.info("Starting Discord bot...")
        try:
            # log_handler=None keeps our own logging configuration.
            self.bot.run(self.config.discord_token, log_handler=None)
        except KeyboardInterrupt:
            logger.info("Bot shutdown requested by user")
        except Exception as e:
            logger.critical(f"Fatal error running bot: {e}", exc_info=True)
            raise


def main():
    """Main entry point for the application."""
    load_dotenv()

    # Setup logging first
    log_level = os.getenv("LOG_LEVEL", "INFO")
    setup_logging(log_level)

    logger.info("Starting Discord Translator Bot application")

    try:
        config = BotConfig.from_env()
        if not config.redis_url:
            raise ValueError("REDIS_URL not found in environment variables")
        bot = TranslatorBot(config)
        bot.run()
    except ValueError as e:
        logger.error(f"Configuration error: {e}")
        sys.exit(2)
    except Exception as e:
        logger.critical(f"Failed to start bot: {e}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
