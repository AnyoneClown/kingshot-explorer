"""``/status``: does the bot work, and does everything of this server reach its channel.

The answer is a few sentences in the reader's Discord language. Everyone reads what does not
work now. A server manager also reads which of the server's channels the bot cannot post in: a
post that failed is otherwise only in the log. The bot owners also read why something is down,
what the AI cost and what people use; everything that can be counted is on the site.
"""

import asyncio
import logging
from collections.abc import Iterable
from datetime import datetime, UTC
from typing import Any, NamedTuple, Protocol

import discord
from discord.ext import commands

from config.bot_config import BotConfig
from handlers.command_mentions import mention
from handlers.i18n import plural, plural_uk, tr
from handlers.permissions import AccessPolicy
from handlers.setup_prompts import channel_problem
from handlers.ui import open_on_site, site_view
from services.database_health_service import DatabaseHealthService
from services.llm_client import CLAUDE

DATA_API_SECONDS = 5
SERVER_CHECK_SECONDS = 5
TOP_COMMANDS = 3
MESSAGE_CHARS = 2000
# How much of an error text from the log the owners read.
ERROR_CHARS = 300
# Why the game data API is no use, by its error code (services/jeabslist_service.py).
_DATA_API_FAILURES = {
    "RATE_LIMITED": ("the game data API is asked too often", "забагато запитів до сервісу даних гри"),
    "DAILY_LIMIT": ("today's requests for game data are used up", "вичерпано денний ліміт запитів до даних гри"),
    "MISSING_API_KEY": ("the token of the game data API is not set", "не вказано токен сервісу даних гри"),
    "AUTH_ERROR": ("the game data API refuses the token", "сервіс даних гри не приймає токен"),
    "PREMIUM_REQUIRED": ("the plan of the game data API is not Premium", "тариф сервісу даних гри не Premium"),
    "FORBIDDEN": ("the game data API refuses the request", "сервіс даних гри відхиляє запит"),
}
_DATA_API_AWAY = ("the game data API does not answer", "сервіс даних гри не відповідає")
# Why Claude is paused, by the beginning of the reason (services/llm_client.py).
_CLAUDE_REASONS = (
    ("credit balance", "the credit or the spend limit is used up", "вичерпано кредит або ліміт витрат"),
    ("API key or model", "the key or the model is refused", "ключ або модель відхилено"),
    ("rate limited", "too many requests", "забагато запитів"),
    ("request rejected", "the requests are refused", "запити відхилено"),
)
# How many of a server's places are broken: it has six (``_server_faults``).
_COUNTS = ("no", "one", "two", "three", "four", "five", "six")

logger = logging.getLogger(__name__)


class _KingshotDataHealthService(Protocol):
    async def get_health(self) -> dict[str, Any]: ...


class Fault(NamedTuple):
    """Something that does not work, and why, in the reader's language."""

    what: str
    why: str


def _listed(faults: Iterable[Fault]) -> str:
    """A line for each reason, with everything it stops: "- gift codes, bot news: …"."""
    by_reason: dict[str, list[str]] = {}
    for what, why in faults:
        by_reason.setdefault(why, []).append(what)
    return "\n".join(f"- {', '.join(names)}: {why.removesuffix('.')}." for why, names in by_reason.items())


def _duration(locale, minutes: int) -> str:
    """The largest whole unit: "3 days", «3 дні»; for «вже …» and «ще …»."""
    if minutes >= 1440:
        count, english, ukrainian = minutes // 1440, "day", ("день", "дні", "днів")
    elif minutes >= 60:
        count, english, ukrainian = minutes // 60, "hour", ("годину", "години", "годин")
    else:
        count, english, ukrainian = max(1, minutes), "minute", ("хвилину", "хвилини", "хвилин")
    return tr(locale, plural(count, english), plural_uk(count, *ukrainian))


class StatusHandler:
    """Answers ``/status``."""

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
        access_policy: AccessPolicy | None = None,
        usage_stats_service=None,
        llm_usage=None,
        claude_health=None,
        guild_configuration_service=None,
        ping_service=None,
    ):
        self._bot = bot
        self._event_handler = event_handler
        self._gift_code_handler = gift_code_handler
        self._calendar_handler = calendar_handler
        self._kingshot_data_service = kingshot_data_service
        self._started_at = started_at if started_at.tzinfo is not None else started_at.replace(tzinfo=UTC)
        self._access = access_policy or AccessPolicy(getattr(config, "admin_user_ids", None))
        self._usage_stats_service = usage_stats_service
        self._llm_usage = llm_usage
        self._claude_health = claude_health
        self._guild_config_service = guild_configuration_service
        self._ping_service = ping_service
        self._database_health_service = database_health_service or DatabaseHealthService()
        self._scheduler_enabled = True if scheduler_enabled is None else scheduler_enabled
        self._gift_polling_enabled = True if gift_polling_enabled is None else gift_polling_enabled
        logger.info("StatusHandler initialized")

    def register_commands(self):
        @self._bot.tree.command(name="status", description="Is the bot working")
        async def status(interaction: discord.Interaction):
            await self._handle_status(interaction)

    async def _handle_status(self, interaction: discord.Interaction):
        await interaction.response.defer(thinking=True, ephemeral=True)
        database_works, data_api_failure, _ = await asyncio.gather(
            self._check_database(),
            self._check_data_api(),
            self._refresh_components(),
        )
        faults = self._faults(interaction, data_api_failure)
        server_faults = await self._server_faults(interaction) if database_works else []
        if self._access.is_super_admin(interaction.user.id):
            await interaction.followup.send(
                await self._owner_answer(interaction, database_works, faults, server_faults),
                view=site_view(open_on_site(interaction)),
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            self._answer(interaction, database_works, faults, server_faults), ephemeral=True
        )

    # --------------------------------------------------------------- the answers

    def _answer(self, locale, database_works: bool, faults: list[Fault], server_faults: list[Fault]) -> str:
        """For everyone but the bot owners; ``server_faults`` only a manager has."""
        if not database_works:
            return tr(
                locale,
                "The bot is having trouble, and most commands will not work right now.",
                "У бота збій, більшість команд зараз не працює.",
            )
        if faults:
            names = ", ".join(fault.what for fault in faults)
            text = tr(locale, f"Not working right now: {names}.", f"Зараз не працює: {names}.")
            return f"{text}\n{self._server_lines(locale, server_faults)}" if server_faults else text
        if not server_faults:
            return tr(locale, "Everything works.", "Усе працює.")
        return self._server_lines(locale, server_faults, start=True)

    async def _owner_answer(
        self, locale, database_works: bool, faults: list[Fault], server_faults: list[Fault]
    ) -> str:
        if not database_works:
            broken = Fault(
                tr(locale, "the database", "база даних"),
                tr(locale, "it does not answer, so most commands do not work", "не відповідає, тож більшість команд не працює"),
            )
            faults = [broken, *faults]
        uptime = _duration(locale, int((datetime.now(UTC) - self._started_at).total_seconds()) // 60)
        if faults:
            lines = [
                tr(locale, "Not working right now:", "Зараз не працює:"),
                _listed(faults),
                tr(locale, f"Running for {uptime}.", f"Бот запущено, вже {uptime} без перезапуску."),
            ]
        else:
            works = (
                tr(locale, "The bot works.", "Бот працює")
                if server_faults
                else tr(locale, "Everything works.", "Усе працює")
            )
            lines = [works + tr(locale, f" Running for {uptime}.", f", вже {uptime} без перезапуску.")]
        if server_faults:
            lines.append(self._server_lines(locale, server_faults))
        lines += [self._ai_line(locale), self._cost_line(locale), await self._usage_line(locale)]
        return "\n".join(filter(None, lines))[:MESSAGE_CHARS]

    @staticmethod
    def _server_lines(locale, faults: list[Fault], *, start: bool = False) -> str:
        """What does not reach its channel in this server; ``start``: nothing was said before."""
        one = len(faults) == 1
        do_not = f"thing{'' if one else 's'} in this server {'does' if one else 'do'} not"
        count = _COUNTS[len(faults)]
        if start:
            lead = tr(locale, f"The bot works, but {count} {do_not}:", "Бот працює, але на цьому сервері не все гаразд:")
        else:
            lead = tr(locale, f"{count.capitalize()} {do_not} work:", "На цьому сервері не все гаразд:")
        settings = mention("settings")
        fix = tr(locale, f"Fix {'it' if one else 'them'} in {settings}.", f"Виправити можна в {settings}.")
        return f"{lead}\n{_listed(faults)}\n{fix}"

    def _ai_line(self, locale) -> str:
        """Which provider answers right now."""
        health = self._claude_health
        if health is None:
            return tr(locale, "NVIDIA answers and translates.", "Відповідає й перекладає NVIDIA.")
        if health.available():
            return tr(
                locale,
                "Claude answers and translates, NVIDIA is the backup.",
                "Відповідає й перекладає Claude, NVIDIA в запасі.",
            )
        reason = str(health.reason or "")
        why = next(
            (tr(locale, english, ukrainian) for begins, english, ukrainian in _CLAUDE_REASONS if reason.startswith(begins)),
            tr(locale, f"it does not answer ({reason})", f"не відповідає ({reason})"),
        )
        # Rounded up: a pause of a few seconds is not over yet.
        pause = _duration(locale, int(health.paused_for_seconds + 59) // 60)
        return tr(
            locale,
            f"Claude is paused for {pause}: {why}. NVIDIA answers and translates meanwhile.",
            f"Claude на паузі ще {pause}: {why}. Поки що відповідає й перекладає NVIDIA.",
        )

    def _cost_line(self, locale) -> str:
        """What the models were asked since the bot started, and the estimated price of it."""
        used = self._llm_usage.snapshot() if self._llm_usage is not None else []
        total = sum(usage.requests for usage in used)
        if not total:
            return ""
        shown = f"{total:,}"
        requests_uk = plural_uk(total, "запит", "запити", "запитів").replace(
            str(total), shown.replace(",", "\N{NO-BREAK SPACE}") if total >= 10_000 else str(total)
        )
        requests = tr(locale, f"{shown} request{'' if total == 1 else 's'}", requests_uk)
        # NVIDIA is free; the price of a Claude model may not be known.
        costs = [usage.estimated_cost_usd for usage in used if usage.provider == CLAUDE]
        if costs and None not in costs:
            cost = sum(costs)
            requests += (
                tr(locale, f", about ${cost:.2f}", f", приблизно ${cost:.2f}")
                if cost >= 0.01
                else tr(locale, ", less than $0.01", ", менше ніж $0.01")
            )
        return tr(locale, f"Since the start: {requests}.", f"Від запуску: {requests}.")

    async def _usage_line(self, locale) -> str:
        """The most used commands of every server."""
        if self._usage_stats_service is None:
            return ""
        try:
            top = await self._usage_stats_service.top_commands(30, guild_id=None, limit=TOP_COMMANDS)
        except Exception:
            logger.warning("Could not load command usage", exc_info=True)
            return ""
        if not top:
            return ""
        # Names, not links: a command that no longer exists is counted too, and the right-click
        # command (the only one with a capital letter) has no slash.
        names = ", ".join(f"{'/' if name.islower() else ''}{name} {uses}" for name, uses in top)
        return tr(locale, f"Most used in 30 days: {names}.", f"Найчастіше за 30 днів: {names}.")

    # --------------------------------------------------------------- the server

    async def _server_faults(self, interaction: discord.Interaction) -> list[Fault]:
        """What the bot cannot post in this server, for someone who can put it right."""
        guild = getattr(interaction, "guild", None)
        if guild is None or self._guild_config_service is None or not await self._access.can_manage(interaction):
            return []
        try:
            settings, pings = await asyncio.wait_for(
                asyncio.gather(self._guild_config_service.get_settings(guild.id), self._pings(guild.id)),
                SERVER_CHECK_SECONDS,
            )
        except Exception:
            logger.warning("Could not check the channels of guild %s", guild.id, exc_info=True)
            return []

        def place(what: str, channel_id: int | None, *, pictures: bool = False, kingdom: bool = False) -> Fault | None:
            why = channel_problem(guild, channel_id, pictures=pictures, locale=interaction)
            if why is None:
                if not channel_id or not kingdom or settings.kingdom_id:
                    return None
                why = tr(interaction, "the kingdom is not set.", "не вказано королівство.")
            # It follows a colon.
            return Fault(what, why if why.startswith("I ") else why[0].lower() + why[1:])

        places = (
            place(tr(interaction, "gift codes", "подарункові коди"), settings.gift_code_channel_id),
            place(
                tr(interaction, "the daily calendar", "щоденний календар"),
                settings.calendar_channel_id,
                pictures=True,
                kingdom=True,
            ),
            place(
                tr(interaction, "KvK news", "новини KvK"), settings.kvk_post_channel_id, pictures=True, kingdom=True
            ),
            place(
                tr(interaction, "alliance notices", "оголошення альянсу"),
                settings.alliance_notice_channel_id if settings.alliance_notice_aid else None,
            ),
            place(
                tr(interaction, "bot news", "новини бота"),
                settings.update_news_channel_id if settings.update_news_enabled else None,
            ),
            place(
                tr(interaction, "event pings", "сповіщення про події"),
                pings.channel_id if pings is not None and pings.enabled else None,
            ),
        )
        return [fault for fault in places if fault is not None]

    async def _pings(self, guild_id: int) -> Any:
        return await self._ping_service.get(guild_id) if self._ping_service is not None else None

    # ------------------------------------------------------------- the bot's parts

    def _faults(self, locale, data_api_failure: str | None) -> list[Fault]:
        """The parts of the bot that do not work; one that is switched off is not a fault."""
        reminders = tr(locale, "reminders and event pings", "нагадування й сповіщення про події")
        loops = (
            (reminders, self._scheduler_enabled, self._event_handler, "is_scheduler_running"),
            (
                tr(locale, "gift codes", "подарункові коди"),
                self._gift_polling_enabled,
                self._gift_code_handler,
                "is_polling_running",
            ),
            (
                tr(locale, "the daily calendar", "щоденний календар"),
                self._calendar_handler is not None,
                self._calendar_handler,
                "is_daily_post_running",
            ),
        )
        faults = []
        for name, enabled, handler, is_running in loops:
            if enabled and not self._is_running(handler, is_running):
                faults.append(Fault(name, self._why_stopped(locale, handler)))
            elif enabled and name == reminders and (why := self._why_stuck(locale)):
                faults.append(Fault(name, why))
        if data_api_failure is not None:
            faults.append(
                Fault(
                    tr(locale, "player profiles and rankings", "профілі гравців і рейтинги"),
                    tr(locale, *_DATA_API_FAILURES.get(data_api_failure, _DATA_API_AWAY)),
                )
            )
        return faults

    @staticmethod
    def _is_running(handler: Any, method: str) -> bool:
        try:
            return handler is not None and bool(getattr(handler, method)())
        except Exception:
            logger.exception("Could not ask %s", method)
            return False

    @staticmethod
    def _why_stopped(locale, handler: Any) -> str:
        """The worker runs the loops; what is known of them is its report (``WorkerStatus``)."""
        if not getattr(handler, "reachable", True):
            return tr(locale, "Redis does not answer, so the worker cannot be asked", "Redis не відповідає, стан воркера невідомий")
        if not getattr(handler, "reported", True):
            return tr(locale, "the worker is not running", "воркер не запущено")
        return tr(locale, "stopped in the worker", "зупинено у воркері")

    def _why_stuck(self, locale) -> str | None:
        """A scheduler that runs but has not finished a pass for five minutes delivers nothing."""
        reader = getattr(self._event_handler, "scheduler_health", None)
        try:
            health = reader() if reader is not None else None
        except Exception:
            logger.exception("Could not read scheduler health")
            return None
        last_success = getattr(health, "last_success_at", None)
        if last_success is None:
            return None
        if last_success.tzinfo is None:
            last_success = last_success.replace(tzinfo=UTC)
        if (datetime.now(UTC) - last_success).total_seconds() <= 300:
            return None
        why = tr(locale, "no successful pass for over 5 minutes", "понад 5 хвилин без успішного проходу")
        error = getattr(health, "last_error", None)
        if not error:
            return why
        # The text comes from the log and stays as it is there.
        error = discord.utils.escape_markdown(str(error)[:ERROR_CHARS])
        return why + tr(locale, f". Last error: {error}", f". Остання помилка: {error}")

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

    async def _check_database(self) -> bool:
        try:
            works, _ = await self._database_health_service.check_database()
            return works
        except Exception:
            logger.exception("Database health service failed")
            return False

    async def _check_data_api(self) -> str | None:
        """The error code of the game data API; None when it answers, or the bot does without it."""
        if self._kingshot_data_service is None:
            return None
        try:
            result = await asyncio.wait_for(self._kingshot_data_service.get_health(), DATA_API_SECONDS)
        except TimeoutError:
            logger.warning("Game data API health check took longer than %s s", DATA_API_SECONDS)
            return "TIMEOUT"
        except Exception:
            logger.exception("Game data API health check failed")
            return "ERROR"
        if isinstance(result, dict) and result.get("success") is True:
            return None
        return str(result.get("error_code") if isinstance(result, dict) else "ERROR")
