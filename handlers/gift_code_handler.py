"""Gift codes: the member panel (``/gift``), the managers' ``/giftadmin`` commands, the
gift-code list with its server rosters, code polling and the automatic redemption runs.

Every redemption is an automatic run: a new code, a code a member or manager entered,
and a finished code that is run again for accounts added later all go through the
same resumable pipeline and report in the same summary.

Orchestration that is not Discord UI (bulk redemption, the retry policy, result
persistence, the per-code job guard) lives in ``services.gift_redemption_service``.
"""

import asyncio
import logging
import time
from datetime import datetime, timedelta, UTC
from typing import Any
from collections.abc import Iterable, Sequence

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config.bot_config import BotConfig
from handlers.command_mentions import mention
from handlers.gift_panel import PANEL_MINE_ID, GiftPanelView, panel_buttons
from handlers.permissions import AccessPolicy
from handlers.i18n import plural, plural_uk, tr
from handlers.ui import EmbedColors, build_status_embed, site_view
from services.gift_code_service import IGiftCodeService
from services.gift_redemption_service import (
    JOB_AUTO,
    CodeJobGuard,
    GiftRedemptionService,
    RedemptionJob,
    count_statuses,
    has_success,
    is_global_code_rejection,
    is_lookup_unavailable,
    is_retryable_result,
)
from services.interaction_tracking_service import InteractionTrackingService
from services.jeabslist_service import JeabslistService
from services.player_info_service import IPlayerInfoService
from services.player_registry_service import PlayerRegistryService
from services.translation_languages import post_locale
from handlers.gift_common import (
    AUTO_REDEEM_PENDING,
    AUTO_REDEEM_REJECTED,
    _player_label,
    bounded_join,
)
from handlers.gift_alliances import GiftAlliancesMixin
from handlers.gift_announcements import GiftAnnouncementsMixin
from handlers.gift_members import GiftMembersMixin
from handlers.gift_roster import GiftRosterMixin

logger = logging.getLogger(__name__)

# Discord allows this many suggestions in a command's field, and 2000 characters in a message.
MAX_SUGGESTIONS = 25
MAX_MESSAGE_CHARS = 2000


class GiftCodeHandler(GiftAnnouncementsMixin, GiftMembersMixin, GiftAlliancesMixin, GiftRosterMixin):
    """Handles gift code redemption Discord commands."""

    SHUTDOWN_GRACE_SECONDS = 8.0
    AUTO_RETRY_AFTER_CRASH_SECONDS = 10 * 60
    # Passes that end with temporary failures (outage, rate limit) keep the code pending
    # and retry the unsettled players later, up to MAX_AUTO_TRANSIENT_PASSES passes per
    # code. The wait grows with each pass: a few players the server asked to retry get
    # another go within minutes, while a server that stays down is asked every 15 minutes.
    # A pass that settled nobody or could not reach everyone waits the longest.
    AUTO_RETRY_DELAYS_AFTER_TRANSIENT_SECONDS = (2 * 60, 5 * 60, 10 * 60, 15 * 60)
    MAX_AUTO_TRANSIENT_PASSES = 6
    # A few accounts may fail "temporarily" on every pass while the server answers others:
    # when passes that reached every account settle nobody for this long, the code is done.
    MAX_AUTO_STUCK_SECONDS = 24 * 3600.0
    # A code without an expiry date is abandoned after this long if the gift-code
    # server never lets a pass through.
    MAX_AUTO_PENDING_HOURS = 72
    # A running automatic redemption keeps one announcement per channel up to date.
    # It is posted only while enough of the run is left for the news to matter.
    LIVE_ANNOUNCE_INTERVAL_SECONDS = 60.0
    LIVE_ANNOUNCE_MIN_REMAINING_SECONDS = 60.0
    # Accounts that failed as invalid on this many of the latest codes are paused.
    AUTO_DISABLE_CODES = 5
    AUTO_DISABLE_MIN_FAILURES = 3
    # The active codes of the last poll are trusted this long before asking again.
    ACTIVE_CODES_MAX_AGE_SECONDS = 10 * 60.0
    # New accounts also get the codes members handed in, among this many of the latest codes.
    SUBMITTED_CODES_SEARCHED = 5
    # The field of /giftadmin redeem suggests codes from this many of the latest ones, or none
    # when the database does not answer in time (Discord waits three seconds).
    SUGGESTED_CODES_SEARCHED = 50
    SUGGEST_CODES_SECONDS = 1.5

    def __init__(
        self,
        gift_code_service: IGiftCodeService,
        player_info_service: IPlayerInfoService,
        bot: commands.Bot,
        config: BotConfig,
        interaction_tracking_service: InteractionTrackingService | None = None,
        player_registry_service: PlayerRegistryService | None = None,
        kingshot_data_service: JeabslistService | None = None,
        guild_configuration_service=None,
        access_policy: AccessPolicy | None = None,
    ):
        self._gift_code_service = gift_code_service
        self._player_info_service = player_info_service
        self._bot = bot
        self._config = config
        self._tracking_service = interaction_tracking_service or InteractionTrackingService()
        self._player_registry_service = player_registry_service or PlayerRegistryService()
        self._kingshot_data_service = kingshot_data_service
        self._guild_configuration_service = guild_configuration_service
        self._access = access_policy or AccessPolicy(
            getattr(config, "admin_user_ids", None) or set(),
            guild_configuration_service=guild_configuration_service,
        )
        self._redemption = GiftRedemptionService(
            gift_code_service,
            self._tracking_service,
            kingshot_data_service,
        )
        # One running job per gift code: an automatic run, or the check of an entered code.
        self._jobs = CodeJobGuard()
        self._closing = False
        self._tracked_bot_user_id: int | None = None
        self._auto_retry_after: dict[str, float] = {}
        self._auto_transient_passes: dict[str, int] = {}
        # Since when (monotonic) passes reach everyone left and settle nobody, by code key.
        self._auto_stuck_since: dict[str, float] = {}
        # Codes the upstream list offered at the last successful poll, and when.
        self._active_codes: list[str] = []
        self._active_codes_at: float | None = None
        # Each listed code as last stored, by its text: a poll writes only the codes that
        # are new or changed since (it runs every minute; the list rarely changes).
        self._stored_codes: dict[str, tuple[Any, Any, Any]] = {}
        # Codes to run once more when their current run ends: accounts were added
        # after that run had taken its list of accounts.
        self._reopen_after_run: set[str] = set()
        # A manager's "run it again": the servers that get a fresh summary, by code key.
        self._rerun_guilds: dict[str, set[int]] = {}
        # ... which also retries the accounts of those servers whose earlier failure looked
        # final (None among them: an operator asked, so every account).
        self._retry_failed: dict[str, set[int | None]] = {}
        # What a re-run has asked the game about in its passes so far: these are not asked
        # again by its next pass, and only these can be paused when it ends.
        self._rerun_attempted: dict[str, set[str]] = {}
        # Codes whose automatic run is going, posting its summaries included.
        self._running_codes: set[str] = set()
        # When each server's manager last ran a finished code again (monotonic seconds,
        # by job key and server).
        self._last_manager_rerun: dict[tuple[str, int], float] = {}
        # Summaries already posted for a code that is still retrying, by channel ID, so
        # later passes edit them instead of posting a second summary.
        self._auto_announcements: dict[str, dict[int, Any]] = {}
        # Summaries a re-run left at "retrying", by code key and server (None: the global one).
        self._open_summaries: set[tuple[str, int | None]] = set()
        # Codes whose stored announcement messages were already loaded from the database.
        self._announcements_loaded: set[str] = set()
        # Runs pending codes, so the one-minute discovery loop never waits for a run.
        self._pending_worker: asyncio.Task | None = None
        # Set in the bot: the runs live in the worker, which is asked through Redis
        # (``handlers/gift_runs.py``). None: this process runs the codes itself.
        self._remote_runs = None
        self._submit_cooldowns: dict[int, float] = {}
        self._submit_times: list[tuple[float, int, int | None]] = []
        self._persistent_views_registered = False
        self._polling_loop = None
        # Whether kingshot.net gave the list of codes the last time (None: not asked yet).
        self.code_list_readable: bool | None = None
        # Each kingdom's alliances and when they were read (``GiftAlliancesMixin``), the last read
        # of each, and until when a kingdom whose read failed is not asked about again.
        self._alliance_cache: dict[int, tuple[float, list[dict[str, Any]]]] = {}
        self._alliance_refresh_tasks: dict[int, asyncio.Task[list[dict[str, Any]] | None]] = {}
        self._alliance_retry_at: dict[int, float] = {}
        self._alliance_prewarm_tasks: dict[
            int,
            tuple[int, asyncio.Task[None]],
        ] = {}
        self._register_cleanup()
        logger.info("GiftCodeHandler initialized")

    # ------------------------------------------------------------ lifecycle

    def _register_cleanup(self) -> None:
        add_cleanup = getattr(self._bot, "add_cleanup", None)
        if not callable(add_cleanup):
            return
        close_client = getattr(self._gift_code_service, "close", None)
        if callable(close_client):
            add_cleanup("gift-code API client", close_client)
        # Registered last, so it runs first: stop jobs before their clients close.
        add_cleanup("gift-code redemption jobs", self.shutdown)

    async def shutdown(self) -> None:
        """Stop polling and redemption jobs; finished results are already saved.

        Running jobs get ``SHUTDOWN_GRACE_SECONDS`` to finish the players in flight,
        then they are cancelled. Runs stay ``pending`` and resume after the restart.
        """
        self._closing = True
        deadline = time.monotonic() + self.SHUTDOWN_GRACE_SECONDS
        await self._jobs.shutdown(grace_seconds=self.SHUTDOWN_GRACE_SECONDS)
        # The run itself has ended; it may still be posting its summaries. Cut off in the
        # middle of one, it would post that one again after the restart.
        runners = {self._pending_worker}
        if self._polling_loop is not None and self._polling_loop.is_running():
            self._polling_loop.stop()
            runners.add(self._polling_loop.get_task())
        runners = {task for task in runners if task is not None and not task.done()}
        if runners and self._running_codes:
            await asyncio.wait(runners, timeout=max(1.0, deadline - time.monotonic()))
        for task in runners:
            task.cancel()
        if runners:
            await asyncio.wait(runners, timeout=2.0)
        for _, task in list(self._alliance_prewarm_tasks.values()):
            task.cancel()

    @property
    def _max_self_registered(self) -> int:
        value = getattr(self._config, "max_self_registered_players", None)
        return 3 if value is None else int(value)

    def use_remote_runs(self, runs) -> None:
        """Leave the redemption runs to another process (the worker) and ask it instead.

        What touches a run (the codes for accounts added just now, checking an entered
        code, running a code again) goes to ``runs`` (``RemoteGiftRuns``); this handler
        keeps the Discord side and does not poll.
        """
        self._remote_runs = runs

    def register_commands(self):
        """Register ``/gift`` (everyone: the gift-code panel) and ``/giftadmin ...`` (managers).

        Discord hides a command from members per top-level command, not per subcommand,
        so the manager actions live in a group of their own.
        """

        @self._bot.tree.command(
            name="gift",
            description="Gift codes: add your Governor ID, see your accounts and the active codes",
        )
        @app_commands.guild_only()
        async def gift(interaction: discord.Interaction):
            """Open the gift-code panel privately."""
            await self._handle_gift(interaction)

        admin = app_commands.Group(
            name="giftadmin",
            description="Managers: redeem a code, import an alliance, manage this server's accounts",
            guild_only=True,
            default_permissions=discord.Permissions(manage_guild=True),
        )

        @admin.command(name="redeem", description="Redeem a gift code for every account with codes on")
        @app_commands.describe(gift_code="The gift code, exactly as published (e.g., KINGSHOTXMAS)")
        async def redeem_gift_code(interaction: discord.Interaction, gift_code: str):
            """Check a new code and queue it, or run a known one again for accounts without it."""
            await self._handle_enter_code(interaction, gift_code)

        @redeem_gift_code.autocomplete("gift_code")
        async def gift_code_autocomplete(
            interaction: discord.Interaction,
            current: str,
        ) -> list[app_commands.Choice[str]]:
            """Offer the codes the bot has; any other text is taken as a new code."""
            return await self._suggest_codes(current)

        @admin.command(name="import", description="Import an alliance into the gift-code list")
        @app_commands.describe(
            alliance="Pick an alliance, or type its name, tag or ID to find it (may take a moment to load)",
            kingdom="Kingdom number. Leave empty to use this server's kingdom",
        )
        async def add_alliance(
            interaction: discord.Interaction,
            alliance: str,
            kingdom: app_commands.Range[int, 1, 99999] | None = None,
        ):
            """Add an alliance selected from the kingdom's autocomplete results."""
            await self._handle_add_alliance_choice_slash(interaction, kingdom, alliance)

        @add_alliance.autocomplete("alliance")
        async def alliance_autocomplete(
            interaction: discord.Interaction,
            current: str,
        ) -> list[app_commands.Choice[str]]:
            """Offer the alliances of the typed kingdom, or of the server's, without exposing their IDs."""
            return await self._suggest_alliances(interaction, getattr(interaction.namespace, "kingdom", None), current)

        @add_alliance.autocomplete("kingdom")
        async def kingdom_autocomplete(
            interaction: discord.Interaction,
            current: int,
        ) -> list[app_commands.Choice[int]]:
            """Accept a positive kingdom number while warming its alliance cache."""
            return await self._get_kid_autocomplete_choices(interaction, current)

        @admin.command(name="roster", description="Manage the accounts added to the gift-code list in this server")
        @app_commands.describe(kingdom="Bot owners only: every account of a kingdom, from any server")
        async def list_players(
            interaction: discord.Interaction,
            kingdom: app_commands.Range[int, 1, 99999] | None = None,
        ):
            """List the accounts added in this server."""
            await self._handle_list_players_slash(interaction, kingdom)

        self._bot.tree.add_command(admin)

    async def _suggest_codes(self, current: str) -> list[app_commands.Choice[str]]:
        """The bot's codes that still work and contain ``current``, newest first.

        From the database: the runs and the poll are in the worker, so this process has no
        list of its own. Never raises, since the field takes any text without them.
        """
        try:
            async with asyncio.timeout(self.SUGGEST_CODES_SECONDS):
                rows = await self._gift_code_service.get_recent_gift_codes(self.SUGGESTED_CODES_SEARCHED)
        except Exception:
            logger.warning("Could not load the gift codes to suggest", exc_info=True)
            return []
        typed = (current or "").strip().casefold()
        codes = [
            str(row.code)
            for row in rows
            if getattr(row, "auto_redeem_status", None) != AUTO_REDEEM_REJECTED and not self._has_expired(row)
        ]
        # A suggestion can have 100 characters.
        return [
            app_commands.Choice(name=code, value=code) for code in codes if typed in code.casefold() and len(code) <= 100
        ][:MAX_SUGGESTIONS]

    def register_persistent_views(self) -> None:
        """Make the buttons of gift-code panels posted earlier work again (call once, on ready)."""
        add_view = getattr(self._bot, "add_view", None)
        if self._persistent_views_registered or not callable(add_view):
            return
        add_view(GiftPanelView(self))
        self._persistent_views_registered = True

    # -------------------------------------------------------------- polling

    def start_polling_task(self):
        """Start the background task that checks for new gift codes."""
        if self._polling_loop and self._polling_loop.is_running():
            logger.info("Gift code polling task already running; skipping duplicate start")
            return

        @tasks.loop(minutes=1)
        async def poll_gift_codes():
            """Discover new codes every minute; redemption runs in its own task.

            A run takes two seconds per player, so awaiting it here would stop
            discovery (and the start of the next code) for the whole run.
            """
            await self._discover_gift_codes()
            self._ensure_pending_worker()

        # Wait until bot is fully ready before running the loop
        @poll_gift_codes.before_loop
        async def before_polling():
            logger.info("Waiting for bot to be ready before starting gift code polling...")
            await self._bot.wait_until_ready()

        self._polling_loop = poll_gift_codes
        poll_gift_codes.start()

    def is_polling_running(self) -> bool:
        """Return whether the gift-code polling loop is currently active."""
        return bool(self._polling_loop and self._polling_loop.is_running())

    async def _poll_gift_codes_once(self) -> None:
        """Discover codes, then run every pending one to completion (one full cycle)."""
        if self._closing:
            return
        await self._discover_gift_codes()
        # Pending codes are in the database, so they resume even when the
        # upstream list is temporarily unavailable.
        try:
            await self._process_pending_codes()
        except Exception:
            logger.exception("Error while processing pending gift codes")

    async def _discover_gift_codes(self) -> None:
        """Record codes from the upstream list; never raises (it runs inside the loop)."""
        if self._closing:
            return
        try:
            response = await self._gift_code_service.get_available_gift_codes()
            if response.get("success"):
                if self.code_list_readable is False:
                    logger.info("The list of gift codes can be read again")
                self.code_list_readable = True
                self._remember_active_codes(response.get("data") or [])
                new_codes = await self._record_discovered_codes(response.get("data") or [])
                if new_codes:
                    logger.info("Found %s new gift codes: %s", len(new_codes), ", ".join(new_codes))
            else:
                # The service logs every failed try; the next one is in a minute.
                self.code_list_readable = False
        except Exception:
            logger.exception("Error in poll_gift_codes background task")

    def _ensure_pending_worker(self) -> None:
        """Start the task that redeems pending codes unless it is already running."""
        if self._closing or self._remote_runs is not None:
            # The bot (remote runs): the worker redeems, never this process.
            return
        worker = self._pending_worker
        if worker is not None and not worker.done():
            return
        self._pending_worker = asyncio.create_task(self._run_pending_worker(), name="gift-code-pending-worker")

    async def _run_pending_worker(self) -> None:
        try:
            await self._process_pending_codes()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Error while processing pending gift codes")

    async def _record_discovered_codes(self, rows: Iterable[Any]) -> list[str]:
        """Store codes from the upstream list; new ones start as pending auto-redemption.

        A code stored by an earlier poll with the same ID and dates is not written again.
        """
        new_codes: list[str] = []
        listed: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            code_id = row.get("id")
            code_str = row.get("code")
            if not code_id or not code_str:
                continue
            code_key = str(code_str)
            listed.add(code_key)
            fingerprint = (code_id, row.get("createdAt"), row.get("expiresAt"))
            if self._stored_codes.get(code_key) == fingerprint:
                continue
            try:
                created_at_api = row.get("createdAt")
                expires_at = row.get("expiresAt")
                dt_created = (
                    datetime.fromisoformat(created_at_api.replace("Z", "+00:00"))
                    if created_at_api
                    else datetime.now(UTC)
                )
                dt_expires = datetime.fromisoformat(expires_at.replace("Z", "+00:00")) if expires_at else None
                is_new, _ = await self._gift_code_service.add_or_update_gift_code(
                    code_id=code_id,
                    code=code_str,
                    created_at_api=dt_created,
                    expires_at=dt_expires,
                )
            except (ValueError, AttributeError) as e:
                logger.error("Error parsing dates for gift code %s: %s", code_str, e)
                continue
            except Exception:
                logger.exception("Could not store gift code %s", code_str)
                continue
            self._stored_codes[code_key] = fingerprint
            if is_new:
                new_codes.append(code_key)
        # Forget codes that left the list, so a code listed again is stored again.
        for code_key in self._stored_codes.keys() - listed:
            del self._stored_codes[code_key]
        return new_codes

    def _remember_active_codes(self, rows: Iterable[Any]) -> None:
        self._active_codes = [str(row["code"]) for row in rows if isinstance(row, dict) and row.get("code")]
        self._active_codes_at = time.monotonic()

    async def _active_gift_codes(self) -> list[str]:
        """Codes that work right now: the last poll's list, or a fresh one when that is old."""
        fetched_at = self._active_codes_at
        if fetched_at is None or time.monotonic() - fetched_at >= self.ACTIVE_CODES_MAX_AGE_SECONDS:
            response = await self._gift_code_service.get_available_gift_codes()
            if response.get("success"):
                self._remember_active_codes(response.get("data") or [])
        return list(self._active_codes)

    async def _submitted_codes(self, listed: Sequence[str]) -> list[str]:
        """Codes that members handed in and the upstream list does not have (yet).

        A post about such a code also says that a new account gets it, so it must. One that
        stopped working costs one request: the game's answer marks it as rejected. Never
        raises: the listed codes do not depend on it.
        """
        known = {CodeJobGuard.key(code) for code in listed}
        try:
            rows = await self._gift_code_service.get_recent_gift_codes(self.SUBMITTED_CODES_SEARCHED)
        except Exception:
            logger.warning("Could not look up the submitted gift codes for new accounts", exc_info=True)
            return []
        return [
            str(row.code)
            for row in rows
            # A negative ID: not from the list (``GiftCodeRepository.add_submitted``).
            if row.id < 0
            and row.expires_at is None
            and row.auto_redeem_status != AUTO_REDEEM_REJECTED
            and CodeJobGuard.key(row.code) not in known
        ]

    async def _reopen_code(self, code_row: Any) -> bool:
        """Queue a finished code for another automatic pass; False when it was not queued."""
        reopen = getattr(self._gift_code_service, "reopen_gift_code", None)
        if not callable(reopen):
            return False
        return bool(await reopen(code_row.id))

    async def catch_up_new_accounts(self) -> int:
        """For callers outside the handler (jobs from the web site)."""
        return await self._catch_up_new_accounts()

    async def _catch_up_new_accounts(self) -> int:
        """Queue the active codes again so accounts added just now get them too.

        A re-run skips every account whose result is stored, so it costs one request
        per new account and code. Returns how many codes were queued; never raises
        (the accounts are added either way).
        """
        if self._remote_runs is not None:
            return await self._remote_runs.catch_up()
        if self._closing:
            return 0
        queued = 0
        try:
            active = await self._active_gift_codes()
            for code in [*active, *await self._submitted_codes(active)]:
                key = CodeJobGuard.key(code)
                if key in self._running_codes:
                    # The run took its list of accounts before these were added.
                    self._reopen_after_run.add(key)
                    queued += 1
                    continue
                code_row = await self._gift_code_service.get_gift_code(code)
                if code_row is None:
                    # Not recorded yet: the next poll starts it as a new code.
                    continue
                if getattr(code_row, "auto_redeem_status", None) == AUTO_REDEEM_PENDING:
                    # Waiting for its turn: it reads the list when it starts.
                    queued += 1
                elif await self._reopen_code(code_row):
                    queued += 1
        except Exception:
            logger.exception("Could not queue the active gift codes for newly added accounts")
        if queued:
            self._ensure_pending_worker()
        return queued

    async def _process_pending_codes(self) -> None:
        """Run or resume the automatic redemption of every pending, unexpired code."""
        pending_codes = await self._gift_code_service.list_pending_gift_codes()
        for code_row in pending_codes:
            if self._closing:
                return
            code = str(code_row.code)
            expires_at = getattr(code_row, "expires_at", None)
            if expires_at is not None:
                if expires_at.tzinfo is None:
                    expires_at = expires_at.replace(tzinfo=UTC)
                if expires_at <= datetime.now(UTC):
                    logger.info("Gift code '%s' expired before auto-redemption finished; marking it completed", code)
                    await self._gift_code_service.mark_gift_code_completed(code_row.id)
                    await self._finish_expired_code(code_row)
                    continue
            retry_after = self._auto_retry_after.get(CodeJobGuard.key(code))
            if retry_after is not None and time.monotonic() < retry_after:
                continue
            if self._jobs.get(code) is not None:
                logger.info("Gift code '%s' is being redeemed by another job; auto-redemption resumes later", code)
                continue
            await self._run_auto_redemption(code_row)

    def _auto_pending_too_old(self, code_row: Any) -> bool:
        """Whether a still-pending code was discovered more than MAX_AUTO_PENDING_HOURS ago."""
        discovered_at = getattr(code_row, "discovered_at", None)
        if not isinstance(discovered_at, datetime):
            return False
        if discovered_at.tzinfo is None:
            discovered_at = discovered_at.replace(tzinfo=UTC)
        return datetime.now(UTC) - discovered_at > timedelta(hours=self.MAX_AUTO_PENDING_HOURS)

    async def _finish_expired_code(self, code_row: Any) -> None:
        """Turn the announcements of a code that expired mid-retry into a final summary.

        Without this they would say "retried automatically" (or "redeeming") forever.
        """
        code = str(code_row.code)
        key = CodeJobGuard.key(code)
        # A re-run of a finished code never changed its summaries to "redeeming": they
        # are final already.
        rerun = getattr(code_row, "auto_redeem_completed_at", None) is not None
        try:
            if not rerun and await self._load_announcements(code):
                targets = await self._player_registry_service.get_auto_redeem_targets()
                recorded = await self._redemption.load_recorded_outcomes(code)
                actor_user_id = await self._ensure_bot_user()
                results = [
                    self._redemption.recorded_outcome_result(player, recorded[str(player.player_id)], actor_user_id)
                    for player in targets
                    if str(player.player_id) in recorded
                ]
                await self._announce_auto_redemption(code, results, final=True, players=targets, expired=True)
        except Exception:
            logger.exception("Could not finalize the announcements of expired code '%s'", code)
        finally:
            self._auto_announcements.pop(key, None)
            self._announcements_loaded.discard(key)
            self._auto_retry_after.pop(key, None)
            self._auto_transient_passes.pop(key, None)
            self._auto_stuck_since.pop(key, None)
            self._rerun_guilds.pop(key, None)
            self._retry_failed.pop(key, None)
            self._rerun_attempted.pop(key, None)
            self._reopen_after_run.discard(key)

    async def _ensure_bot_user(self) -> int:
        """The bot logs automatic attempts as itself (``users`` foreign key)."""
        bot_user = getattr(self._bot, "user", None)
        bot_user_id = int(bot_user.id) if bot_user else 0
        if self._tracked_bot_user_id != bot_user_id:
            await self._tracking_service.track_user(
                session=None,
                user_id=bot_user_id,
                username=bot_user.name if bot_user else "System Bot",
                discriminator=getattr(bot_user, "discriminator", "0000") if bot_user else "0000",
                display_name=getattr(bot_user, "display_name", "System Bot") if bot_user else "System Bot",
            )
            self._tracked_bot_user_id = bot_user_id
        return bot_user_id

    @classmethod
    def _transient_retry_delay(cls, passes: int, outage_pass: bool) -> int:
        """Seconds to wait before the next pass of a code whose pass had temporary failures."""
        delays = cls.AUTO_RETRY_DELAYS_AFTER_TRANSIENT_SECONDS
        if outage_pass:
            return delays[-1]
        return delays[min(max(passes, 1), len(delays)) - 1]

    async def _run_auto_redemption(self, code_row: Any) -> bool:
        """Redeem one pending code for every auto-redeem target; True when completed."""
        code = str(code_row.code)
        job = RedemptionJob(gift_code=code, kind=JOB_AUTO)
        if self._jobs.claim(job) is not None:
            return False
        attached = False
        # A code that finished once before is a re-run (for accounts added later, or a
        # manager's "run it again"): it updates the summaries that exist instead of
        # announcing the code as new.
        rerun = getattr(code_row, "auto_redeem_completed_at", None) is not None
        retry_servers = self._retry_failed.pop(job.key, None) or set()
        attempted = self._rerun_attempted.setdefault(job.key, set())
        completed = False
        # This run reads the list of accounts now, so it covers everyone added so far.
        self._reopen_after_run.discard(job.key)
        self._running_codes.add(job.key)
        try:
            actor_user_id = await self._ensure_bot_user()
            targets = await self._player_registry_service.get_auto_redeem_targets(
                self_registered_max=self._max_self_registered
            )
            job.total = len(targets)
            expires_at = getattr(code_row, "expires_at", None)
            if not targets:
                logger.info("No enabled players to auto-redeem '%s' for; marking it completed", code)
                if not rerun:
                    await self._invite_every_server(code, expires_at=expires_at)
                await self._gift_code_service.mark_gift_code_completed(code_row.id)
                completed = True
                return True
            if job.stop_requested:
                return False

            logger.info("Auto-redeeming code '%s' for %s players", code, len(targets))
            task = asyncio.create_task(
                self._redemption.run_bulk(
                    gift_code=code,
                    players=targets,
                    actor_user_id=actor_user_id,
                    guild_id=None,
                    channel_id=None,
                    progress=self._auto_progress(code, targets, expires_at, job, live=not rerun),
                    stop_event=job.stop_event,
                    use_recorded_outcomes=None not in retry_servers or bool(attempted),
                    retry_failed_for={
                        str(player.player_id)
                        for player in targets
                        if (None in retry_servers or getattr(player, "added_in_guild_id", None) in retry_servers)
                        and str(player.player_id) not in attempted
                    },
                    stop_on_transient_probe=True,
                ),
                name=f"auto-gift-code-{code}",
            )
            self._jobs.attach(job, task)
            attached = True
            await asyncio.wait({task})
            if task.cancelled() or job.stop_requested:
                logger.warning(
                    "Auto-redemption of '%s' stopped before finishing; it stays pending and resumes on the next poll",
                    code,
                )
                return False
            error = task.exception()
            if error is not None:
                self._auto_retry_after[job.key] = time.monotonic() + self.AUTO_RETRY_AFTER_CRASH_SECONDS
                logger.error(
                    "Auto-redemption of '%s' crashed; it stays pending and is retried in %s s",
                    code,
                    self.AUTO_RETRY_AFTER_CRASH_SECONDS,
                    exc_info=(type(error), error, error.__traceback__),
                )
                return False

            results = task.result()
            attempted.update(
                str(result.get("player_id"))
                for result in results
                if result.get("redemption_attempted") and not is_retryable_result(result)
            )
            transient = [result for result in results if is_retryable_result(result)]
            globally_rejected = any(is_global_code_rejection(result) for result in results)
            # A pass that ended early (the gift-code server was down or rate limiting)
            # leaves players without any result. Such a pass says nothing about them, so
            # it does not count toward the pass limit: the code stays pending until it
            # expires (or, without an expiry, for MAX_AUTO_PENDING_HOURS).
            unreached = max(0, len(targets) - len(results))
            # The same goes for a pass in which nobody was settled at all (for example
            # a single remaining player during an outage): it proves nothing.
            settled_any = any(
                result.get("redemption_attempted") and not is_retryable_result(result) for result in results
            )
            unsettled = bool(transient) and not settled_any
            # But accounts that only could not be looked up have a limit: a refused token, or an
            # account whose kingdom nobody knows, would hold the code (and everybody waiting for
            # it) for a day. The code's next run asks about them again.
            only_lookups = unsettled and all(is_lookup_unavailable(result) for result in transient)
            outage_pass = unreached > 0 or (unsettled and not only_lookups)
            passes = self._auto_transient_passes.get(job.key, 0) + (0 if outage_pass else 1)
            if outage_pass:
                # A code with an expiry date is ended by its expiry (see
                # _process_pending_codes); only codes without one need a time limit.
                keep_pending = expires_at is not None or not self._auto_pending_too_old(code_row)
                if unreached:
                    self._auto_stuck_since.pop(job.key, None)
                else:
                    stuck_since = self._auto_stuck_since.setdefault(job.key, time.monotonic())
                    keep_pending = keep_pending and time.monotonic() - stuck_since < self.MAX_AUTO_STUCK_SECONDS
            else:
                self._auto_stuck_since.pop(job.key, None)
                keep_pending = bool(transient) and passes < self.MAX_AUTO_TRANSIENT_PASSES
            keep_pending = keep_pending and not globally_rejected
            if keep_pending:
                # Temporary failures are not "settled", so the next pass retries exactly
                # those players (and anyone not reached); don't complete the code yet.
                self._auto_transient_passes[job.key] = passes
                retry_delay = self._transient_retry_delay(passes, outage_pass or only_lookups)
                self._auto_retry_after[job.key] = time.monotonic() + retry_delay
                logger.warning(
                    "Auto-redemption of '%s' pass %s/%s ended with %s temporary failures and %s players "
                    "not reached; it stays pending and retries in %s s",
                    code,
                    passes,
                    self.MAX_AUTO_TRANSIENT_PASSES,
                    len(transient),
                    unreached,
                    retry_delay,
                )
                await self._announce_auto_redemption(
                    code, results, final=False, expires_at=expires_at, players=targets, rerun=rerun
                )
                return False
            if outage_pass and not globally_rejected:
                logger.error(
                    "Giving up on gift code '%s' after hours of temporary failures: %s players never reached, "
                    "%s failed every time",
                    code,
                    unreached,
                    len(transient),
                )
            counts = count_statuses(results)
            logger.info(
                "Auto-redemption of '%s' completed: %s",
                code,
                ", ".join(f"{status}={count}" for status, count in counts.items()),
            )
            # Announce before marking the code completed: if the bot stops in between,
            # the code is still pending, so the next start (which skips every recorded
            # player) writes the final summary instead of leaving "Redeeming…" forever.
            # A quiet re-run that found the code used up or expired leaves the summaries
            # of the original run alone.
            try:
                if not (rerun and globally_rejected and not self._rerun_guilds.get(job.key)):
                    await self._announce_auto_redemption(
                        code, results, final=True, expires_at=expires_at, players=targets, rerun=rerun
                    )
            finally:
                self._rerun_guilds.pop(job.key, None)
            await self._gift_code_service.mark_gift_code_completed(code_row.id)
            completed = True
            self._auto_retry_after.pop(job.key, None)
            self._auto_transient_passes.pop(job.key, None)
            self._auto_stuck_since.pop(job.key, None)
            # A re-run asked the game only about some accounts: the stored failures of the
            # others say nothing new, and pausing by them would undo a "Switch codes on".
            checked = [player for player in targets if str(player.player_id) in attempted] if rerun else targets
            await self._disable_broken_accounts(code, checked)
            if job.key in self._reopen_after_run:
                # Accounts were added while this run was going: the next pass is theirs.
                self._reopen_after_run.discard(job.key)
                await self._reopen_code(code_row)
            return True
        finally:
            self._running_codes.discard(job.key)
            if completed:
                self._rerun_attempted.pop(job.key, None)
            elif retry_servers:
                # The code stays pending: its next pass still owes these servers a retry.
                self._retry_failed.setdefault(job.key, set()).update(retry_servers)
            if not attached:
                self._jobs.release(job)

    def _auto_progress(
        self, gift_code: str, targets: Sequence[Any], expires_at: Any, job: RedemptionJob, *, live: bool = True
    ):
        """Progress callback of an automatic run: logs, and keeps a live announcement current.

        The announcement appears as soon as the code has worked for someone (so it is
        a real code) and enough of the run is left; it is then edited about once a
        minute and finally replaced by the summary. A re-run (``live=False``) only logs.
        """
        total = len(targets)
        state: dict[str, Any] = {"logged": 0, "announced_at": None}
        settled: set[int] = set()

        async def progress(results: list[dict], phase: str) -> None:
            processed = len(results)
            if processed - state["logged"] >= 50 or (processed == total and state["logged"] != total):
                state["logged"] = processed
                logger.info("Auto-redemption '%s': %s/%s players processed (%s)", gift_code, processed, total, phase)
            if not live:
                return
            remaining_seconds = self._redemption.estimate_seconds(total - processed)
            if remaining_seconds < self.LIVE_ANNOUNCE_MIN_REMAINING_SECONDS or not has_success(results):
                return
            now = time.monotonic()
            announced_at = state["announced_at"]
            if announced_at is not None and now - announced_at < self.LIVE_ANNOUNCE_INTERVAL_SECONDS:
                return
            state["announced_at"] = now
            try:
                await self._announce_auto_progress(
                    gift_code, targets, list(results), expires_at=expires_at, started_at=job.started_at,
                    settled=settled,
                )
            except Exception:
                logger.exception("Could not update the live announcement for '%s'", gift_code)

        return progress

    async def _disable_broken_accounts(self, gift_code: str, targets: Sequence[Any]) -> list[Any]:
        """Pause accounts that failed as invalid on the latest codes and tell their servers."""
        if not callable(getattr(self._gift_code_service, "get_recent_gift_codes", None)):
            return []
        try:
            failing = await self._redemption.find_broken_players(
                targets,
                current_code=gift_code,
                code_limit=self.AUTO_DISABLE_CODES,
                min_failures=self.AUTO_DISABLE_MIN_FAILURES,
            )
            if not failing:
                return []
            player_ids = [player.player_id for player in failing]
            disabled = await self._player_registry_service.disable_broken_players(player_ids)
            logger.warning(
                "Paused %s account(s) after repeated invalid-account failures (%s switched off): %s",
                len(failing),
                disabled,
                ", ".join(player_ids),
            )
        except Exception:
            logger.exception("Could not check for repeatedly failing accounts after '%s'", gift_code)
            return []
        try:
            await self._notify_disabled_accounts(failing, self._servers_of(targets), self._owners_of(targets))
        except Exception:
            logger.exception("Could not report the paused accounts after '%s'", gift_code)
        return failing

    @staticmethod
    def _build_disabled_accounts_embed(
        failing: Sequence[Any],
        *,
        fix: str,
        owners: dict[str, Any] | None = None,
        locale: Any = None,
    ) -> discord.Embed:
        """The paused accounts and what to do (``fix``); with ``owners``, each line names who
        added the account."""

        def line(player: Any) -> str:
            # The only two reasons an account is paused for (``BROKEN_ACCOUNT_ERROR_CODES``).
            reason = (
                tr(locale, "other kingdom", "інше королівство")
                if player.error_code == "KINGDOM_MISMATCH"
                else tr(locale, "ID not found", "ID не знайдено")
            )
            text = f"{_player_label(player.player_id, player.player_name)}: {reason}"
            owner = (owners or {}).get(str(player.player_id))
            return f"{text}, <@{owner}>" if owner else text

        count = len(failing)
        them, them_uk = ("it", "йому") if count == 1 else ("them", "їм")
        why = tr(
            locale,
            f"The game refused {them} on the latest codes: the Governor ID is wrong or the player changed kingdom.",
            f"На останніх кодах гра {them_uk} відмовила: ID правителя хибний або гравець змінив королівство.",
        )
        stopped = plural_uk(
            count, "акаунт більше не отримує", "акаунти більше не отримують", "акаунтів більше не отримують"
        )
        return discord.Embed(
            title=tr(locale, f"{plural(count, 'account')} stopped getting gift codes", f"{stopped} подарункові коди"),
            description=f"{why}\n\n{bounded_join([line(p) for p in failing], limit=3000, locale=locale)}\n\n{fix}",
            color=EmbedColors.WARNING,
        )

    @staticmethod
    def _paused_fix(locale: Any = None) -> str:
        """What whoever added a paused account does about it."""
        return tr(
            locale,
            "In **My accounts**, remove a wrong ID and add the right one, or switch the codes on again.",
            "У розділі **Мої акаунти** приберіть хибний ID і додайте правильний або знову увімкніть коди.",
        )

    async def _notify_disabled_accounts(
        self, failing: Sequence[Any], servers: dict[str, Any], owners: dict[str, Any] | None = None
    ) -> None:
        """Tell the people who can fix the paused accounts.

        Each server's gift-code channel hears about its own accounts and mentions who
        added each one, since the fix (correct the ID, switch its codes back on) is theirs; the
        panel's **My accounts** button under the notice opens it. Whoever
        added an account that no channel was told about (an account with no server, or
        a server without a gift-code channel) gets a DM with a link to their accounts on
        the web site. The operators get a DM about all of them. ``servers`` is the
        server and ``owners`` the adder of each account, by Governor ID.
        """
        owners = {key: value for key, value in (owners or {}).items() if value}
        told: set[str] = set()
        all_settings: Sequence[Any] = ()
        roster = mention("giftadmin roster")
        if self._guild_configuration_service is not None:
            try:
                all_settings = await self._guild_configuration_service.list_all()
            except Exception:
                # The accounts are paused already: the operators must still hear about it.
                logger.exception("Could not load server settings to report paused accounts")
        for settings in all_settings or ():
            channel = self._guild_gift_channel(settings)
            mine = [player for player in failing if servers.get(str(player.player_id)) == settings.guild_id]
            if channel is None or not mine:
                continue
            mentioned = list(dict.fromkeys(owners[pid] for p in mine if (pid := str(p.player_id)) in owners))
            locale = post_locale(settings)
            view = discord.ui.View(timeout=None)
            for button in panel_buttons(locale, (PANEL_MINE_ID,)):
                view.add_item(button)
            # Not everybody listed has an adder who is still around: a manager can do it too.
            fix = self._paused_fix(locale) + tr(
                locale, f" A manager can do it in {roster}.", f" Менеджер може зробити це в {roster}."
            )
            try:
                await channel.send(
                    content=bounded_join(
                        [f"<@{owner}>" for owner in mentioned], separator=" ", limit=MAX_MESSAGE_CHARS, empty="",
                        locale=locale,
                    )
                    or None,
                    embed=self._build_disabled_accounts_embed(mine, fix=fix, owners=owners, locale=locale),
                    view=view,
                    allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
                )
                told.update(str(player.player_id) for player in mine)
            except discord.HTTPException:
                logger.warning("Could not report paused accounts to guild %s", settings.guild_id, exc_info=True)

        operators = self._access.super_admin_ids
        by_guild = {settings.guild_id: settings for settings in all_settings or ()}
        untold: dict[Any, list[Any]] = {}
        for player in failing:
            owner = owners.get(str(player.player_id))
            # The operators hear about every account below anyway.
            if owner and str(player.player_id) not in told and int(owner) not in operators:
                untold.setdefault(owner, []).append(player)
        for owner, theirs in untold.items():
            # Discord does not say a member's language here: their server's is the best guess.
            locale = post_locale(by_guild.get(servers.get(str(theirs[0].player_id))))
            embed = self._build_disabled_accounts_embed(theirs, fix=self._paused_fix(locale), locale=locale)
            view = site_view(tr(locale, "My accounts", "Мої акаунти"), "/me/players")
            if not await self._send_dm(owner, embed=embed, view=view):
                logger.info("Could not DM user %s about their paused accounts", owner)

        embed = self._build_disabled_accounts_embed(
            failing,
            fix=(
                "These are the accounts of every server. Whoever added an account fixes it in **My accounts**, "
                f"a manager in {roster}."
            ),
            owners=owners,
        )
        for admin_id in sorted(self._access.super_admin_ids):
            if not await self._send_dm(admin_id, embed=embed):
                logger.info("Could not DM operator %s about paused accounts", admin_id)

    async def _send_dm(self, user_id: Any, **message: Any) -> bool:
        """DM ``user_id``; False when the user cannot be found or does not take DMs."""
        try:
            get_user = getattr(self._bot, "get_user", None)
            user = get_user(int(user_id)) if callable(get_user) else None
            if user is None:
                fetch_user = getattr(self._bot, "fetch_user", None)
                if not callable(fetch_user):
                    return False
                user = await fetch_user(int(user_id))
            await user.send(**message)
            return True
        except (discord.HTTPException, ValueError, TypeError):
            return False

    @staticmethod
    def _build_status_embed(title: str, description: str, color: discord.Color) -> discord.Embed:
        """Build a consistent status embed for command responses."""
        return build_status_embed(title=title, description=description, color=color)
