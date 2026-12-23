import asyncio
import logging
from datetime import datetime, UTC
from typing import Any, Protocol

import discord
from discord.ext import commands

from config.bot_config import BotConfig
from handlers.i18n import tr
from handlers.ui import EmbedColors, build_status_embed, status_value
from services.database_health_service import DatabaseHealthService

DATA_API_SECONDS = 5
# What the owners read when it is not simply away (services/jeabslist_service.py).
_DATA_API_FAILURES = {
    "RATE_LIMITED": "Busy",
    "DAILY_LIMIT": "Daily limit used up",
    "MISSING_API_KEY": "No token",
    "AUTH_ERROR": "Token refused",
    "PREMIUM_REQUIRED": "Plan does not cover it",
    "FORBIDDEN": "Refused",
}

logger = logging.getLogger(__name__)


class _KingshotDataHealthService(Protocol):
    async def get_health(self) -> dict[str, Any]: ...


class StatusHandler:
    """Handles operational status commands."""

    def __init__(
        self,
        bot: commands.Bot,
        config: BotConfig,
        database_health_service: DatabaseHealthService | None = None,
        *,
        event_handler=None,
        gift_code_handler=None,
        calendar_handler=None,
        kingshot_data_service: _KingshotDataHealthService | None = None,
        started_at: datetime,
        scheduler_enabled: bool | None = None,
        gift_polling_enabled: bool | None = None,
        access_policy=None,
        usage_stats_service=None,
        llm_usage=None,
        claude_health=None,
    ):
        self._bot = bot
        self._config = config
        self._event_handler = event_handler
        self._gift_code_handler = gift_code_handler
        self._calendar_handler = calendar_handler
        self._kingshot_data_service = kingshot_data_service
        self._started_at = started_at
        self._access = access_policy
        self._usage_stats_service = usage_stats_service
        self._llm_usage = llm_usage
        self._claude_health = claude_health
        self._database_health_service = database_health_service or DatabaseHealthService()
        self._scheduler_enabled = True if scheduler_enabled is None else scheduler_enabled
        self._gift_polling_enabled = True if gift_polling_enabled is None else gift_polling_enabled
        logger.info("StatusHandler initialized")

    def register_commands(self):
        """Register ``/status``: a sentence for everyone, the technical details for the bot owners."""

        @self._bot.tree.command(name="status", description="Is the bot working")
        async def status(interaction: discord.Interaction):
            await self._handle_status(interaction)

    async def _handle_status(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True, ephemeral=True)

        (db_ok, db_detail), data_api_health, _ = await asyncio.gather(
            self._check_database(),
            self._check_data_api(),
            self._refresh_components(),
        )
        scheduler_state = self._get_worker_state(
            enabled=self._scheduler_enabled,
            handler=self._event_handler,
            status_method="is_scheduler_running",
            component="event scheduler",
        )
        gift_polling_state = self._get_worker_state(
            enabled=self._gift_polling_enabled,
            handler=self._gift_code_handler,
            status_method="is_polling_running",
            component="gift-code polling",
        )
        calendar_state = self._get_worker_state(
            enabled=self._calendar_handler is not None,
            handler=self._calendar_handler,
            status_method="is_daily_post_running",
            component="daily calendar posts",
        )

        scheduler_health = self._scheduler_health()

        if not self._is_operator(interaction):
            broken = [
                name
                for name, stopped in (
                    (
                        tr(interaction, "reminders and event pings", "нагадування й сповіщення про події"),
                        scheduler_state == "stopped"
                        or (scheduler_state == "running" and self._is_stuck(scheduler_health)),
                    ),
                    (tr(interaction, "gift codes", "подарункові коди"), gift_polling_state == "stopped"),
                    (tr(interaction, "the daily calendar", "щоденний календар"), calendar_state == "stopped"),
                    (
                        tr(interaction, "player profiles and rankings", "профілі гравців і рейтинги"),
                        data_api_health is not None and not data_api_health[0],
                    ),
                )
                if stopped
            ]
            await interaction.followup.send(self._answer(interaction, db_ok, broken), ephemeral=True)
            return

        now = datetime.now(UTC)
        started_at = self._started_at
        if started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=UTC)
        uptime_seconds = max(0, int((now - started_at).total_seconds()))

        required_checks = [not self._bot.is_closed(), db_ok]
        if data_api_health is not None:
            required_checks.append(data_api_health[0])
        if self._scheduler_enabled:
            required_checks.append(scheduler_state == "running")
        if self._gift_polling_enabled:
            required_checks.append(gift_polling_state == "running")
        if self._calendar_handler is not None:
            required_checks.append(calendar_state == "running")

        embed = build_status_embed(
            title=tr(interaction, "Bot status", "Стан бота"),
            description=(
                tr(interaction, "Everything works.", "Усе працює.")
                if all(required_checks)
                else tr(
                    interaction,
                    "Some features are unavailable. Check the affected services below.",
                    "Частина функцій недоступна. Уражені служби нижче.",
                )
            ),
            color=EmbedColors.SUCCESS if all(required_checks) else EmbedColors.WARNING,
        )
        embed.timestamp = now
        embed.add_field(name="Discord", value=status_value(not self._bot.is_closed()), inline=True)
        embed.add_field(name="Latency", value=f"{self._bot.latency * 1000:.0f} ms", inline=True)
        embed.add_field(name="Uptime", value=self._format_duration(uptime_seconds), inline=True)
        embed.add_field(name="Database", value=status_value(db_ok, "Reachable", db_detail), inline=True)
        if data_api_health is None:
            data_api_value = self._component_value("disabled")
        else:
            data_api_value = status_value(data_api_health[0], "Reachable", data_api_health[1])
        embed.add_field(name="Game data API", value=data_api_value, inline=True)
        scheduler_value = self._component_value(scheduler_state)
        summary = self._scheduler_summary(scheduler_health)
        if summary and scheduler_state == "running":
            scheduler_value = f"{scheduler_value}\n{summary}"[:1024]
        embed.add_field(name="Scheduler", value=scheduler_value, inline=True)
        embed.add_field(name="Gift polling", value=self._component_value(gift_polling_state), inline=True)
        if self._calendar_handler is not None:
            embed.add_field(name="Calendar posts", value=self._component_value(calendar_state), inline=True)
        embed.add_field(name="Guilds", value=str(len(self._bot.guilds)), inline=True)
        embed.add_field(name="AI models", value=self._ai_models_value(), inline=False)
        embed.add_field(name="Chat context", value=f"{self._config.chat_history_limit} messages", inline=True)
        embed.add_field(name="Random replies", value=f"{self._config.random_reply_chance:.0%}", inline=True)
        embed.add_field(
            name="Auto-redeem channels",
            value=str(len(self._config.auto_redeem_channels)),
            inline=True,
        )
        usage = await self._usage_summary()
        if usage:
            embed.add_field(name="Most used commands in 30 days, all servers", value=usage, inline=False)

        await interaction.followup.send(embed=embed, ephemeral=True)

    @staticmethod
    def _answer(interaction: discord.Interaction, db_ok: bool, broken: list[str]) -> str:
        """One sentence for everyone but the bot owners: does it work, and what does not."""
        if not db_ok:
            return tr(
                interaction,
                "The bot is having trouble, and most commands will not work right now.",
                "У бота збій, більшість команд зараз не працює.",
            )
        if not broken:
            return tr(interaction, "Everything works.", "Усе працює.")
        names = ", ".join(broken)
        return tr(
            interaction,
            f"Not working right now: {names}. The bot owners can see the details.",
            f"Зараз не працює: {names}. Подробиці бачать власники бота.",
        )

    def _ai_models_value(self) -> str:
        """Which provider answers right now, and what the models used since the bot started."""
        config = self._config
        health = self._claude_health
        lines = []
        if health is not None:
            if health.available():
                state = "answering" if health.reason is None else f"answering, last failure: {health.reason}"
            else:
                # Rounded up, so a pause of a few seconds does not read as "0m".
                remaining = self._format_duration(int(health.paused_for_seconds) + 59)
                state = f"paused for {remaining} ({health.reason})"
            lines.append(
                f"**Claude** · {state}\n"
                f"`{config.anthropic_chat_model}` chat · `{config.anthropic_model}` translation"
            )
        nvidia_models = " · ".join(
            f"`{model}`" for model in dict.fromkeys((config.nvidia_chat_model, config.nvidia_model))
        )
        lines.append(f"**NVIDIA** · {'fallback' if health is not None else 'answering'}\n{nvidia_models}")

        used = self._llm_usage.snapshot() if self._llm_usage is not None else []
        if used:
            lines.append("Since the bot started:")
        for usage in used:
            cost = usage.estimated_cost_usd
            tokens_in = usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens
            lines.append(
                f"`{usage.model}`: {usage.requests:,} requests, {tokens_in:,} tokens in"
                + (f" ({usage.cache_read_tokens:,} from cache)" if usage.cache_read_tokens else "")
                + f", {usage.output_tokens:,} out"
                + (f", about ${cost:.2f}" if cost is not None else "")
            )
        return "\n".join(lines)[:1024]

    async def _usage_summary(self) -> str:
        """The most used commands of every server."""
        if self._usage_stats_service is None:
            return ""
        try:
            top = await self._usage_stats_service.top_commands(30, guild_id=None, limit=8)
        except Exception:
            logger.warning("Could not load command usage", exc_info=True)
            return ""
        return " · ".join(f"`/{name}` {uses}" for name, uses in top)[:1024]

    def _is_operator(self, interaction: discord.Interaction) -> bool:
        user = getattr(interaction, "user", None)
        user_id = getattr(user, "id", None)
        if self._access is not None:
            return self._access.is_super_admin(user_id)
        return user_id is not None and int(user_id) in (self._config.admin_user_ids or set())

    async def _refresh_components(self) -> None:
        """The loops run in the worker: read its last report first (``handlers/worker_status.py``)."""
        seen: set[int] = set()
        for component in (self._event_handler, self._gift_code_handler, self._calendar_handler):
            refresh = getattr(component, "refresh_status", None)
            if not callable(refresh) or id(component) in seen:
                continue
            seen.add(id(component))
            try:
                await refresh()
            except Exception:
                logger.exception("Could not read the worker's status")

    def _scheduler_health(self) -> Any:
        reader = getattr(self._event_handler, "scheduler_health", None)
        if reader is None:
            return None
        try:
            return reader()
        except Exception:
            logger.exception("Could not read scheduler health")
            return None

    @staticmethod
    def _is_stuck(health: Any) -> bool:
        """A scheduler that runs but has not finished a pass for five minutes delivers nothing."""
        last_success = getattr(health, "last_success_at", None)
        if last_success is None:
            return False
        if last_success.tzinfo is None:
            last_success = last_success.replace(tzinfo=UTC)
        return (datetime.now(UTC) - last_success).total_seconds() > 300

    @classmethod
    def _scheduler_summary(cls, health: Any) -> str:
        """Short delivery stats, with the last error; warns when the loop looks stuck."""
        summary = getattr(health, "summary", None)
        text = summary() if callable(summary) else ""
        return f"⚠️ No successful run for over 5 minutes\n{text}" if cls._is_stuck(health) else text

    async def _check_database(self) -> tuple[bool, str]:
        try:
            ok, _detail = await self._database_health_service.check_database()
        except Exception:
            logger.exception("Database health service failed")
            return False, "Unavailable"
        return (True, "Reachable") if ok else (False, "Unavailable")

    async def _check_data_api(self) -> tuple[bool, str] | None:
        if self._kingshot_data_service is None:
            return None

        try:
            result = await asyncio.wait_for(self._kingshot_data_service.get_health(), DATA_API_SECONDS)
        except TimeoutError:
            logger.warning("Game data API health check took longer than %s s", DATA_API_SECONDS)
            return False, "Unavailable"
        except Exception:
            logger.exception("Game data API health check failed")
            return False, "Unavailable"

        if not isinstance(result, dict) or result.get("success") is not True:
            code = result.get("error_code") if isinstance(result, dict) else None
            return False, _DATA_API_FAILURES.get(code, "Unavailable")
        return True, "Reachable"

    @staticmethod
    def _get_worker_state(
        *,
        enabled: bool,
        handler: Any,
        status_method: str,
        component: str,
    ) -> str:
        if not enabled:
            return "disabled"
        if handler is None:
            return "stopped"
        try:
            return "running" if bool(getattr(handler, status_method)()) else "stopped"
        except Exception:
            logger.exception("Could not inspect %s status", component)
            return "stopped"

    @staticmethod
    def _component_value(state: str) -> str:
        if state == "running":
            return "✅ Running"
        if state == "disabled":
            return "⏸️ Disabled"
        return "⚠️ Stopped"

    @staticmethod
    def _format_duration(total_seconds: int) -> str:
        days, remainder = divmod(total_seconds, 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, _ = divmod(remainder, 60)
        if days:
            return f"{days}d {hours}h {minutes}m"
        if hours:
            return f"{hours}h {minutes}m"
        return f"{minutes}m"
