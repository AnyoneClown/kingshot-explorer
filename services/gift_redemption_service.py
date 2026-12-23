"""Bulk gift-code redemption behind the automatic runs and the check of an entered code.

Retry policy (the only retry layer)
    ``KingshotAPIClient`` makes exactly one paced HTTP attempt per call (global
    pacing: one request start every 2.1 s, under the advertised 30/minute limit).
    ``GiftRedemptionService.redeem_with_retries`` decides retries from the mapped
    result: transient errors get ``REDEEM_MAX_RETRIES`` retries with exponential
    backoff, explicit rate limits get ``REDEEM_RATE_LIMIT_MAX_RETRIES`` retries with
    ~60 s waits. Final answers (success, already redeemed, invalid ID, requirement
    not met, code expired/unknown/exhausted) are never retried.

Persistence
    Each player's result is written as soon as it is known, so a restart or a
    cancelled job keeps every finished result. Automatic runs skip players whose
    outcome for the code is already recorded (success, already redeemed or a final
    failure), which is what lets a pending code resume where it stopped.

One job per code
    ``CodeJobGuard`` holds at most one running job per gift code, shared by the
    automatic run and the check of an entered code, so the same code is never
    redeemed twice in parallel.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from datetime import UTC, datetime
from dataclasses import dataclass, field
from typing import Any
from collections.abc import Awaitable, Callable, Iterable, Sequence

from services.kingshot_api import MIN_REQUEST_INTERVAL_SECONDS
from services.player_info_service import uploaded_photo
from services.text_utils import positive_int

logger = logging.getLogger(__name__)

STATUS_SUCCESS = "success"
STATUS_ALREADY_REDEEMED = "already_redeemed"
STATUS_API_REJECTED = "api_rejected"
STATUS_INVALID_ID = "invalid_id"
STATUS_SKIPPED = "skipped"

STATUS_ORDER = (
    STATUS_SUCCESS,
    STATUS_ALREADY_REDEEMED,
    STATUS_API_REJECTED,
    STATUS_INVALID_ID,
    STATUS_SKIPPED,
)

# What the text of a code's post calls each result; its picture uses the same words
# (``gift_card_renderer.STATUS_STYLE``).
STATUS_LABELS: dict[str, str] = {
    STATUS_SUCCESS: "Received",
    STATUS_ALREADY_REDEEMED: "Already had it",
    STATUS_API_REJECTED: "Rejected",
    STATUS_INVALID_ID: "Invalid ID",
    STATUS_SKIPPED: "Skipped",
}

ALREADY_REDEEMED_ERROR_CODES = frozenset(
    {"ALREADY_REDEEMED", "ALREADY_REDEEMED_BY_API"}
)
INVALID_ID_ERROR_CODES = frozenset(
    {
        "INVALID_ID",
        "INVALID_USER_ID",
        "INVALID_PLAYER_ID",
        "KINGDOM_MISMATCH",
        "MISSING_KINGDOM",
        "PLAYER_LOOKUP_FAILED",
    }
)
GLOBAL_CODE_ERROR_CODES = frozenset(
    {"GIFT_CODE_EXPIRED", "GIFT_CODE_NOT_FOUND", "GIFT_CODE_CLAIM_LIMIT_REACHED"}
)
# Logged failures that will not change if the same player retries the same code.
FINAL_PLAYER_ERROR_CODES = frozenset(
    {
        "INVALID_PLAYER_ID",
        "KINGDOM_MISMATCH",
        "CASTLE_LEVEL_TOO_LOW",
        "SPEND_REQUIREMENT_NOT_MET",
        "VIP_REQUIREMENT_NOT_MET",
    }
)
# Failures that mean the in-game account itself is unusable (roster health report).
BROKEN_ACCOUNT_ERROR_CODES = frozenset(
    {"INVALID_PLAYER_ID", "INVALID_USER_ID", "KINGDOM_MISMATCH"}
)

_RETRYABLE_ERROR_CODES = frozenset(
    {
        "API_ERROR",
        # A proxy (or a firewall that blocks its address) answered instead of the API;
        # the next attempt goes through another client.
        "PROXY_ERROR",
        "UNEXPECTED_ERROR",
        "UNKNOWN_ERROR",
        # "NOT LOGIN": the next attempt opens a session of its own.
        "SESSION_REJECTED",
        "TIMEOUT_RETRY",
        "RATE_LIMITED",
        # The player lookup could not be answered: says nothing about the account.
        "PLAYER_LOOKUP_UNAVAILABLE",
        "KINGDOM_REFRESH_UNAVAILABLE",
        "40019",
        "429",
        "500",
        "502",
        "503",
        "504",
    }
)
_RETRYABLE_PHRASES = (
    "rate limit",
    "too frequent",
    "too many requests",
    "timeout",
    "timed out",
    "temporar",
    "network",
    "not login",
    # Not an answer of the gift-code API, whatever the status: a gateway's, or a firewall's
    # that blocks this address.
    "http error",
    "max retries",
)

# The only failed player lookups that say something about the account itself.
_FINAL_LOOKUP_ERROR_CODES = frozenset({"NOT_FOUND", "BAD_REQUEST"})
# Results of accounts whose player lookup could not be answered. They are tried again, but say
# nothing about the code or the gift-code server, so they never end a pass for everyone: a
# refused token can last for days.
_LOOKUP_UNAVAILABLE_ERROR_CODES = frozenset(
    {"PLAYER_LOOKUP_UNAVAILABLE", "KINGDOM_REFRESH_UNAVAILABLE"}
)

JOB_AUTO = "auto"
STOP_CANCELLED = "cancelled"
STOP_SHUTDOWN = "shutdown"

ProgressCallback = Callable[[list[dict], str], Awaitable[None]]


def count_statuses(results: Iterable[dict]) -> dict[str, int]:
    counts = dict.fromkeys(STATUS_ORDER, 0)
    for result in results:
        status = result.get("status_category")
        counts[status if status in counts else STATUS_API_REJECTED] += 1
    return counts


def format_status_counts(results: Iterable[dict]) -> str:
    """The results that occurred, one per line; a line with a zero says nothing."""
    counts = count_statuses(results)
    return "\n".join(f"{STATUS_LABELS[status]}: {counts[status]}" for status in STATUS_ORDER if counts[status])


def has_success(results: Iterable[dict]) -> bool:
    return any(result.get("status_category") == STATUS_SUCCESS for result in results)


def _error_code(result: dict) -> str:
    raw_code = result.get("error_code")
    if raw_code is None and isinstance(result.get("error_details"), dict):
        raw_code = result["error_details"].get("err_code")
    return str(raw_code or "").upper()


def categorize_result(result: dict) -> str:
    """Map an API/database redemption result into one status category."""
    if result.get("skipped", False):
        return STATUS_SKIPPED
    if result.get("success", False):
        return STATUS_SUCCESS
    if (
        result.get("already_redeemed", False)
        or result.get("already_redeemed_by_api", False)
        or result.get("error_code") in ALREADY_REDEEMED_ERROR_CODES
    ):
        return STATUS_ALREADY_REDEEMED
    if result.get("error_code") in INVALID_ID_ERROR_CODES:
        return STATUS_INVALID_ID
    return STATUS_API_REJECTED


def _changed_since_failure(player: Any, row: Any) -> bool:
    """Whether the account's own row was written after ``row``, its stored failure."""
    changed_at, failed_at = getattr(player, "updated_at", None), getattr(row, "created_at", None)
    if not isinstance(changed_at, datetime) or not isinstance(failed_at, datetime):
        return False
    if changed_at.tzinfo is None:
        changed_at = changed_at.replace(tzinfo=UTC)
    if failed_at.tzinfo is None:
        failed_at = failed_at.replace(tzinfo=UTC)
    return changed_at > failed_at


def is_global_code_rejection(result: dict) -> bool:
    """Return whether one response proves the code is unusable for every player."""
    return (
        result.get("global_code_error") is True
        or result.get("error_code") in GLOBAL_CODE_ERROR_CODES
    )


def is_rate_limited_result(result: dict) -> bool:
    """Return whether the upstream explicitly rate-limited this redemption."""
    if _error_code(result) in {"RATE_LIMITED", "40019", "429"}:
        return True
    message = str(result.get("message") or "").lower()
    return (
        "429" in message
        or "rate limit" in message
        or "too frequent" in message
        or "too many requests" in message
    )


def is_retryable_result(result: dict) -> bool:
    """Return whether a failed redemption looks transient enough to retry."""
    if categorize_result(result) != STATUS_API_REJECTED:
        return False
    code = _error_code(result)
    if code in _RETRYABLE_ERROR_CODES:
        return True
    try:
        numeric_code = int(code)
        # Only HTTP-style statuses: the API's own business codes (40021, ...) are five
        # digits and say something about the player or the code, not about an outage.
        if numeric_code == 429 or 500 <= numeric_code < 600:
            return True
    except ValueError:
        pass
    message = str(result.get("message") or "").lower()
    return any(phrase in message for phrase in _RETRYABLE_PHRASES)


def is_lookup_unavailable(result: dict) -> bool:
    """Whether the account's own lookup failed: nothing was learned about the code or its server."""
    return result.get("error_code") in _LOOKUP_UNAVAILABLE_ERROR_CODES


def is_kingdom_mismatch_result(result: dict) -> bool:
    """Return whether CenturyGame rejected the supplied player/kingdom pair."""
    upstream_code = (
        result["error_details"].get("err_code")
        if isinstance(result.get("error_details"), dict)
        else None
    )
    api_status = " ".join(
        str(result.get("api_status") or "").strip().rstrip(".").upper().split()
    )
    return (
        str(result.get("error_code") or "").upper() == "KINGDOM_MISMATCH"
        or str(upstream_code or "") == "40020"
        or api_status == "USER INFO ERROR"
    )


async def _pause(delay: float, stop_event: asyncio.Event | None) -> bool:
    """Sleep ``delay`` seconds; return True if ``stop_event`` fired first."""
    if stop_event is None:
        await asyncio.sleep(delay)
        return False
    if stop_event.is_set():
        return True
    sleeper = asyncio.ensure_future(asyncio.sleep(delay))
    waiter = asyncio.ensure_future(stop_event.wait())
    try:
        await asyncio.wait({sleeper, waiter}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (sleeper, waiter):
            if not task.done():
                task.cancel()
    return stop_event.is_set()


# ---------------------------------------------------------------------- jobs


@dataclass(eq=False)
class RedemptionJob:
    """One running job on one code: an automatic run, or the check of an entered code."""

    gift_code: str
    kind: str
    guild_id: int | None = None
    requester_id: int | None = None
    total: int = 0
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    stop_reason: str | None = None
    stopped_by: int | None = None
    task: asyncio.Task | None = None
    started_at: float = field(default_factory=time.time)

    @property
    def key(self) -> str:
        return CodeJobGuard.key(self.gift_code)

    @property
    def stop_requested(self) -> bool:
        return self.stop_event.is_set()

    def request_stop(
        self, *, reason: str = STOP_CANCELLED, user_id: int | None = None
    ) -> bool:
        """Ask the job to stop after the players in flight; False if already stopping."""
        if self.stop_event.is_set():
            return False
        self.stop_reason = reason
        self.stopped_by = user_id
        self.stop_event.set()
        return True


class CodeJobGuard:
    """At most one running job per gift code."""

    def __init__(self) -> None:
        self._jobs: dict[str, RedemptionJob] = {}

    @staticmethod
    def key(gift_code: str) -> str:
        return str(gift_code).strip().casefold()

    def get(self, gift_code: str) -> RedemptionJob | None:
        return self._jobs.get(self.key(gift_code))

    def claim(self, job: RedemptionJob) -> RedemptionJob | None:
        """Register ``job``; return the job already holding the code instead, if any."""
        existing = self._jobs.get(job.key)
        if existing is not None:
            return existing
        self._jobs[job.key] = job
        return None

    def release(self, job: RedemptionJob) -> None:
        if self._jobs.get(job.key) is job:
            del self._jobs[job.key]

    def attach(self, job: RedemptionJob, task: asyncio.Task) -> None:
        """Bind the job's task; the code is released when the task finishes."""
        job.task = task
        task.add_done_callback(lambda _task: self.release(job))

    def active_jobs(self) -> list[RedemptionJob]:
        return list(self._jobs.values())

    async def shutdown(
        self, *, grace_seconds: float = 8.0, cancel_wait_seconds: float = 2.0
    ) -> None:
        """Stop every job: let in-flight players finish (results are saved), then cancel."""
        jobs = self.active_jobs()
        for job in jobs:
            job.request_stop(reason=STOP_SHUTDOWN)
        tasks = [
            job.task for job in jobs if job.task is not None and not job.task.done()
        ]
        if not tasks:
            return
        logger.info("Stopping %s gift-code redemption job(s) for shutdown", len(tasks))
        _, pending = await asyncio.wait(tasks, timeout=grace_seconds)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.wait(pending, timeout=cancel_wait_seconds)


# ------------------------------------------------------------- roster health


@dataclass
class CodeReach:
    gift_code: str
    reached: int
    failed: int
    pending: bool = False


@dataclass
class FailingPlayer:
    player_id: str
    player_name: str | None
    failed_codes: int
    error_code: str


@dataclass
class RosterHealthReport:
    enabled_players: int
    codes: list[CodeReach]
    failing_players: list[FailingPlayer]


def summarize_roster_health(
    codes: Sequence[tuple[str, bool]],
    roster: Sequence[Any],
    rows: Iterable[Any],
    *,
    min_failures: int = 2,
) -> RosterHealthReport:
    """Summarize recent redemptions for one roster.

    ``codes`` is ``(gift_code, still_pending)`` newest first, ``roster`` the server's
    entries (``player_id``, ``player_name``, ``enabled``) and ``rows`` the attempt
    rows (``gift_code``, ``player_id``, ``success``, ``error_code``). A player is
    flagged when its account failed as invalid on at least ``min_failures`` of
    those codes and none of them reached it.
    """
    enabled_ids = {str(entry.player_id) for entry in roster if entry.enabled}
    names = {str(entry.player_id): entry.player_name for entry in roster}
    reached: set[tuple[str, str]] = set()
    failed: set[tuple[str, str]] = set()
    broken: dict[tuple[str, str], str] = {}
    code_names = {code for code, _ in codes}
    for row in rows:
        key = (str(row.gift_code), str(row.player_id))
        if key[0] not in code_names or key[1] not in names:
            continue
        if row.success or row.error_code in ALREADY_REDEEMED_ERROR_CODES:
            reached.add(key)
        else:
            failed.add(key)
            if row.error_code in BROKEN_ACCOUNT_ERROR_CODES:
                broken[key] = str(row.error_code)

    code_reach = [
        CodeReach(
            gift_code=code,
            reached=sum((code, player_id) in reached for player_id in enabled_ids),
            failed=sum(
                (code, player_id) in failed and (code, player_id) not in reached
                for player_id in enabled_ids
            ),
            pending=pending,
        )
        for code, pending in codes
    ]
    failing: list[FailingPlayer] = []
    for player_id in sorted(enabled_ids):
        if any((code, player_id) in reached for code, _ in codes):
            continue
        errors = [
            broken[(code, player_id)]
            for code, _ in codes
            if (code, player_id) in broken
        ]
        if len(errors) >= min_failures:
            failing.append(
                FailingPlayer(player_id, names.get(player_id), len(errors), errors[0])
            )
    return RosterHealthReport(
        enabled_players=len(enabled_ids), codes=code_reach, failing_players=failing
    )


def find_broken_players(
    codes: Sequence[str],
    players: Sequence[Any],
    rows: Iterable[Any],
    *,
    current_code: str | None = None,
    min_failures: int = 3,
) -> list[FailingPlayer]:
    """Players whose account keeps failing as invalid across recent codes.

    A player is returned when ``current_code`` (default: the first of ``codes``)
    failed as an invalid account (wrong Governor ID, kingdom mismatch), at least
    ``min_failures`` of the codes failed that way, and none of them reached the
    player. One bad code or a temporary outage therefore never disables anyone.
    """
    if not codes:
        return []
    current = current_code or codes[0]
    names = {
        str(player.player_id): getattr(player, "player_name", None)
        for player in players
    }
    code_names = set(codes)
    reached: set[str] = set()
    broken: dict[tuple[str, str], str] = {}
    for row in rows:
        code, player_id = str(row.gift_code), str(row.player_id)
        if code not in code_names or player_id not in names:
            continue
        if row.success or row.error_code in ALREADY_REDEEMED_ERROR_CODES:
            reached.add(player_id)
        elif row.error_code in BROKEN_ACCOUNT_ERROR_CODES:
            broken[(code, player_id)] = str(row.error_code)
    failing: list[FailingPlayer] = []
    for player_id in sorted(names):
        if player_id in reached or (current, player_id) not in broken:
            continue
        errors = [
            broken[(code, player_id)] for code in codes if (code, player_id) in broken
        ]
        if len(errors) >= min_failures:
            failing.append(
                FailingPlayer(player_id, names[player_id], len(errors), errors[0])
            )
    return failing


# ------------------------------------------------------------------- service


class GiftRedemptionService:
    """Redeems one code for many players with bounded concurrency and one retry layer."""

    REDEEM_MAX_RETRIES = 2
    REDEEM_RATE_LIMIT_MAX_RETRIES = 3
    REDEEM_RETRY_DELAY_SECONDS = 1.0
    REDEEM_RETRY_MAX_DELAY_SECONDS = 30.0
    REDEEM_RATE_LIMIT_DELAY_SECONDS = 60.0
    REDEEM_RATE_LIMIT_MAX_DELAY_SECONDS = 60.0
    REDEEM_CONCURRENCY = 3
    # Upper bound of players in flight however many proxies there are: every one also
    # takes a player lookup when no kingdom is stored (not proxied) and a database
    # connection to save its result (the pool has 15, shared with everything else).
    MAX_REDEEM_CONCURRENCY = 8
    # For the estimate of a run's length. About one request in five is answered with "retry
    # later" (the Pi's log, December 2026).
    REQUESTS_PER_PLAYER = 1.2
    # How long a player keeps its place among those in flight: the request, its retries and
    # waits, and saving the result. Two full runs through 10 proxies in which the API limited
    # few addresses (19 December 2026) took 1.8 and 2.5 s per place.
    PLAYER_SLOT_SECONDS = 2.5
    # Automatic passes end after this many temporary failures in a row.
    TRANSIENT_ABORT_AFTER = 6

    @property
    def effective_concurrency(self) -> int:
        """Concurrency scaled to the API clients in the proxy pool, within a cap."""
        pool_size = getattr(self._gift_code_service, "pool_size", 1)
        return min(
            max(self.REDEEM_CONCURRENCY, pool_size),
            max(self.REDEEM_CONCURRENCY, self.MAX_REDEEM_CONCURRENCY),
        )

    def estimate_seconds(self, players: int) -> float:
        """About how long a run of ``players`` takes with the clients in the pool now.

        Without proxies the API's request limit sets the pace. With them every client has
        that limit to itself, and the number of players in flight sets it.
        """
        pool_size = max(1, getattr(self._gift_code_service, "pool_size", 1))
        per_player = max(
            self.REQUESTS_PER_PLAYER * MIN_REQUEST_INTERVAL_SECONDS / pool_size,
            self.PLAYER_SLOT_SECONDS / self.effective_concurrency,
        )
        return max(0, players) * per_player

    def __init__(
        self,
        gift_code_service: Any,
        tracking_service: Any,
        kingshot_data_service: Any = None,
    ):
        self._gift_code_service = gift_code_service
        self._tracking_service = tracking_service
        self._kingshot_data_service = kingshot_data_service

    # ---------------------------------------------------------- result builders

    @staticmethod
    def already_redeemed_result(player: Any, gift_code: str) -> dict[str, Any]:
        return {
            "player_id": str(player.player_id),
            "player_name": getattr(player, "player_name", None),
            "success": False,
            "message": f"Gift code `{gift_code}` was already redeemed for this player.",
            "error_code": "ALREADY_REDEEMED",
            "already_redeemed": True,
            "status_category": STATUS_ALREADY_REDEEMED,
            "should_log": False,
        }

    @staticmethod
    def invalid_player_id_result(player: Any) -> dict[str, Any]:
        return {
            "player_id": str(player.player_id),
            "player_name": getattr(player, "player_name", None),
            "success": False,
            "message": "Invalid player ID format",
            "error_code": "INVALID_ID",
            "status_category": STATUS_INVALID_ID,
            "should_log": False,
        }

    @staticmethod
    def player_lookup_failure_result(
        player: Any, message: str, *, unavailable: bool = False
    ) -> dict[str, Any]:
        """A failed profile lookup.

        ``unavailable`` means the lookup could not be answered (outage, limit, refused
        token): that is temporary and retried, unlike a player the service does not know.
        """
        return {
            "player_id": str(player.player_id),
            "player_name": getattr(player, "player_name", None),
            "success": False,
            "message": message,
            "error_code": "PLAYER_LOOKUP_UNAVAILABLE"
            if unavailable
            else "PLAYER_LOOKUP_FAILED",
            "status_category": STATUS_API_REJECTED
            if unavailable
            else STATUS_INVALID_ID,
            "lookup_unavailable": unavailable,
            "should_log": False,
        }

    @staticmethod
    def skipped_after_global_error_result(
        player: Any, global_error: dict[str, Any]
    ) -> dict[str, Any]:
        reason = str(global_error.get("message") or "The gift code was rejected.")
        return {
            "player_id": str(player.player_id),
            "player_name": getattr(player, "player_name", None),
            "success": False,
            "message": f"Skipped without an API request: {reason}",
            "error_code": "SKIPPED_GLOBAL_CODE_ERROR",
            "status_category": STATUS_SKIPPED,
            "skipped": True,
            "should_log": False,
        }

    @staticmethod
    def recorded_outcome_result(
        player: Any, row: Any, actor_user_id: int
    ) -> dict[str, Any]:
        """Result for a player whose outcome for this code is already stored.

        A success recorded by the same actor (the automatic run before a restart)
        still counts as a success in the summary; anyone else's counts as already
        redeemed.
        """
        if row.success:
            status = (
                STATUS_SUCCESS
                if row.user_id == actor_user_id
                else STATUS_ALREADY_REDEEMED
            )
        elif row.error_code in ALREADY_REDEEMED_ERROR_CODES:
            status = STATUS_ALREADY_REDEEMED
        else:
            status = categorize_result({"error_code": row.error_code})
        return {
            "player_id": str(player.player_id),
            "player_name": getattr(player, "player_name", None),
            "success": status == STATUS_SUCCESS,
            "message": row.response_message or "Result recorded by an earlier run.",
            "error_code": row.error_code,
            "status_category": status,
            "recorded": True,
            "should_log": False,
        }

    # -------------------------------------------------------- player resolution

    @staticmethod
    def cached_redemption_player(player: Any) -> dict[str, Any] | None:
        """Build a redemption profile from the registered player's database values."""
        cached_kingdom = getattr(player, "kingdom", None)
        if cached_kingdom in (None, "", 0, "0"):
            return None
        return {
            "playerId": str(player.player_id),
            "playerUid": getattr(player, "player_uid", None),
            "name": getattr(player, "player_name", None),
            "kingdom": str(cached_kingdom),
            "level": getattr(player, "castle_level", None),
        }

    async def fetch_redemption_player(
        self, player: Any
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Fetch the current player profile, its kingdom above all, from the Jeabslist API.

        It is read in the game now: the stored profile of an account nobody plays is days old
        and may be from before a transfer.
        """
        player_id = str(player.player_id)
        if self._kingshot_data_service is None:
            # There is no lookup to wait for, so trying again would bring nothing.
            return None, self.player_lookup_failure_result(
                player, "Player lookup is not set up."
            )

        try:
            response = await self._kingshot_data_service.get_player(player_id, refresh=True)
        except Exception as exc:
            logger.warning(
                "Player lookup crashed for player %s: %s", player_id, exc, exc_info=True
            )
            return None, self.player_lookup_failure_result(
                player, f"Player lookup failed: {exc}", unavailable=True
            )

        if not response.get("success"):
            return None, self.player_lookup_failure_result(
                player,
                str(response.get("error_message") or "Player lookup failed."),
                unavailable=self._lookup_is_temporary(response),
            )
        profile = response.get("data")
        kingdom = positive_int(profile.get("kingdom")) if isinstance(profile, dict) else None
        if kingdom is None:
            # 0 is a kingdom that was not collected yet: the player exists.
            return None, self.player_lookup_failure_result(
                player, "The kingdom of this player is not known yet.", unavailable=True
            )
        level = positive_int(profile.get("town_hall_level"))
        return {
            "playerId": str(profile.get("id") or player_id),
            "playerUid": None,
            "name": profile.get("name") or getattr(player, "player_name", None),
            "kingdom": str(kingdom),
            "level": level,
            "avatarUrl": uploaded_photo(profile),
        }, None

    @staticmethod
    def _lookup_is_temporary(response: dict[str, Any]) -> bool:
        """Whether a failed lookup says nothing about the account, so it is tried again.

        That is every failure (no token, a refused one, a limit, an outage, an unreadable
        answer) but two: "no such player" and an ID the API refuses. Those will not get
        better, and taking them for temporary would let one bad account hold up the code
        for everyone.
        """
        return (
            response.get("error_code") not in _FINAL_LOOKUP_ERROR_CODES
            and response.get("status_code") != 404
        )

    async def resolve_redemption_player(
        self, player: Any
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Use the database kingdom, looking the player up only when it is missing."""
        cached_profile = self.cached_redemption_player(player)
        if cached_profile is not None:
            return cached_profile, None
        return await self.fetch_redemption_player(player)

    # -------------------------------------------------------------- persistence

    @staticmethod
    def build_metadata_rows(
        player_id: str, result: dict[str, Any], added_by_user_id: int
    ) -> list[dict[str, Any]]:
        player_profile = result.get("player_profile")
        if not isinstance(player_profile, dict) or result.get("profile_from_database"):
            # A profile read from the player's own row would only be written back as it
            # was (or over a newer change made while the run went on).
            return []

        resolved_player_id = str(player_profile.get("playerId") or player_id)
        raw_uid = player_profile.get("playerUid") or player_profile.get("uid")
        resolved_name = player_profile.get("name")
        resolved_kingdom = (
            str(player_profile["kingdom"])
            if player_profile.get("kingdom") is not None
            else None
        )
        resolved_level = (
            str(player_profile["level"])
            if player_profile.get("level") is not None
            else None
        )
        rows = [
            {
                "player_id": resolved_player_id,
                "player_uid": str(raw_uid) if raw_uid is not None else None,
                "player_name": resolved_name,
                "kingdom": resolved_kingdom,
                "castle_level": resolved_level,
                "avatar_url": player_profile.get("avatarUrl"),
                # No owner: redemption only refreshes existing profiles. A profile
                # removed while the run was going must not be recreated.
            }
        ]
        if resolved_player_id != str(player_id):
            rows.append(
                {
                    "player_id": str(player_id),
                    "player_name": resolved_name,
                    "kingdom": resolved_kingdom,
                    "castle_level": resolved_level,
                }
            )
        return rows

    async def persist_results(
        self,
        *,
        gift_code: str,
        results: Sequence[dict[str, Any]],
        actor_user_id: int,
        guild_id: int | None,
        channel_id: int | None,
    ) -> None:
        """Write attempt logs first (they drive resume), then refresh player metadata."""
        log_rows: list[dict[str, Any]] = []
        metadata_rows: list[dict[str, Any]] = []
        for result in results:
            player_id = str(result["player_id"])
            metadata_rows.extend(
                self.build_metadata_rows(player_id, result, actor_user_id)
            )
            if result.get("should_log", True):
                log_rows.append(
                    {
                        "user_id": actor_user_id,
                        "player_id": player_id,
                        "gift_code": gift_code,
                        "success": result.get("success", False),
                        "response_message": result.get("message"),
                        "error_code": result.get("error_code"),
                        "guild_id": guild_id,
                        "channel_id": channel_id,
                    }
                )
        if log_rows:
            await self._tracking_service.log_gift_code_redemptions_many(log_rows)
        if metadata_rows:
            await self._tracking_service.sync_player_metadata_many(metadata_rows)

    async def load_recorded_outcomes(self, gift_code: str) -> dict[str, Any]:
        """Best stored outcome per player for ``gift_code`` (success > already > final failure)."""
        rows = await self._gift_code_service.get_recorded_outcomes(
            gift_code, ALREADY_REDEEMED_ERROR_CODES | FINAL_PLAYER_ERROR_CODES
        )

        def rank(row: Any) -> int:
            if row.success:
                return 2
            return 1 if row.error_code in ALREADY_REDEEMED_ERROR_CODES else 0

        outcomes: dict[str, Any] = {}
        for row in rows:
            player_id = str(row.player_id)
            current = outcomes.get(player_id)
            if current is None or rank(row) >= rank(current):
                outcomes[player_id] = row
        return outcomes

    # ---------------------------------------------------------------- redemption

    async def redeem_with_retries(
        self,
        player_id_int: int,
        kingdom_id: str,
        gift_code: str,
        player_id_for_logs: str,
        rate_limit_wait: Callable[[str, float], Awaitable[None]] | None = None,
        stop_event: asyncio.Event | None = None,
    ) -> dict[str, Any]:
        """Redeem a code, retrying transient/API failures only (the single retry layer)."""
        standard_max_attempts = self.REDEEM_MAX_RETRIES + 1
        attempt = 0
        while True:
            attempt += 1
            try:
                last_result = await self._gift_code_service.redeem_gift_code_remote(
                    player_id_int,
                    gift_code,
                    kingdom_id=kingdom_id,
                )
            except Exception as exc:
                logger.error(
                    "Redeem attempt %s crashed for player %s and code '%s': %s",
                    attempt,
                    player_id_for_logs,
                    gift_code,
                    exc,
                    exc_info=True,
                )
                last_result = {
                    "success": False,
                    "message": "Unexpected error occurred",
                    "error_code": "UNEXPECTED_ERROR",
                }

            rate_limited = is_rate_limited_result(last_result)
            max_attempts = (
                self.REDEEM_RATE_LIMIT_MAX_RETRIES + 1
                if rate_limited
                else standard_max_attempts
            )
            if (
                not is_retryable_result(last_result)
                or attempt >= max_attempts
                or (stop_event is not None and stop_event.is_set())
            ):
                normalized_result = dict(last_result)
                normalized_result.setdefault("attempts", attempt)
                normalized_result.setdefault("retries", max(0, attempt - 1))
                return normalized_result

            if rate_limited:
                retry_delay = min(
                    self.REDEEM_RATE_LIMIT_MAX_DELAY_SECONDS,
                    # Every client is limited: the seconds until the first is served again.
                    last_result.get("retry_after")
                    or self.REDEEM_RATE_LIMIT_DELAY_SECONDS * attempt,
                )
                jitter = (1.0, 4.0)
            else:
                retry_delay = min(
                    self.REDEEM_RETRY_MAX_DELAY_SECONDS,
                    self.REDEEM_RETRY_DELAY_SECONDS * (2 ** (attempt - 1)),
                )
                jitter = (0.0, 0.5)
            # Jitter spreads the retries of players that failed together; a delay set to
            # zero (tests) means retry at once.
            if retry_delay > 0:
                retry_delay += random.uniform(*jitter)

            # Expected while the API paces requests; a player still failing after the last
            # attempt is reported by the pass.
            logger.info(
                "Redeem attempt %s/%s failed for player %s and code '%s' with retryable status. "
                "Retrying in %.1fs (error_code=%s, message=%s)",
                attempt,
                max_attempts,
                player_id_for_logs,
                gift_code,
                retry_delay,
                last_result.get("error_code"),
                last_result.get("message"),
            )
            if rate_limited and rate_limit_wait is not None:
                await rate_limit_wait(player_id_for_logs, retry_delay)
            try:
                stopped = await _pause(retry_delay, stop_event)
            finally:
                if rate_limited and rate_limit_wait is not None:
                    await rate_limit_wait(player_id_for_logs, 0)
            if stopped:
                normalized_result = dict(last_result)
                normalized_result.setdefault("attempts", attempt)
                normalized_result.setdefault("retries", max(0, attempt - 1))
                return normalized_result

    async def _redeem_player(
        self,
        player: Any,
        player_id_int: int,
        gift_code: str,
        *,
        rate_limit_wait: Callable[[str, float], Awaitable[None]],
        stop_event: asyncio.Event | None,
    ) -> dict[str, Any]:
        cached_profile = self.cached_redemption_player(player)
        player_profile, lookup_failure = await self.resolve_redemption_player(player)
        if lookup_failure is not None:
            return lookup_failure
        assert player_profile is not None

        result = await self.redeem_with_retries(
            player_id_int=player_id_int,
            kingdom_id=str(player_profile["kingdom"]),
            gift_code=gift_code,
            player_id_for_logs=str(player.player_id),
            rate_limit_wait=rate_limit_wait,
            stop_event=stop_event,
        )

        # A transfer makes the database kingdom stale. The player is looked up only after
        # CenturyGame rejects a cached player/kingdom pair, then the code is tried once
        # more with the newly reported kingdom.
        if cached_profile is not None and is_kingdom_mismatch_result(result):
            (
                refreshed_profile,
                refresh_failure,
            ) = await self.fetch_redemption_player(player)
            if refreshed_profile is not None:
                cached_kingdom = str(player_profile["kingdom"])
                refreshed_kingdom = str(refreshed_profile["kingdom"])
                player_profile = refreshed_profile
                if refreshed_kingdom != cached_kingdom:
                    logger.info(
                        "Player %s moved from kingdom %s to %s; retrying gift code '%s' once",
                        player.player_id,
                        cached_kingdom,
                        refreshed_kingdom,
                        gift_code,
                    )
                    first_attempts = int(result.get("attempts") or 1)
                    result = await self.redeem_with_retries(
                        player_id_int=player_id_int,
                        kingdom_id=refreshed_kingdom,
                        gift_code=gift_code,
                        player_id_for_logs=str(player.player_id),
                        rate_limit_wait=rate_limit_wait,
                        stop_event=stop_event,
                    )
                    total_attempts = first_attempts + int(result.get("attempts") or 1)
                    result = {
                        **result,
                        "attempts": total_attempts,
                        "retries": max(0, total_attempts - 1),
                        "kingdom_refreshed": True,
                        "previous_kingdom": cached_kingdom,
                        "refreshed_kingdom": refreshed_kingdom,
                    }
                else:
                    logger.warning(
                        "CenturyGame rejected kingdom %s for player %s, but the player lookup returned the same kingdom",
                        cached_kingdom,
                        player.player_id,
                    )
            else:
                logger.warning(
                    "CenturyGame rejected cached kingdom %s for player %s and the player lookup failed: %s",
                    player_profile["kingdom"],
                    player.player_id,
                    refresh_failure.get("message")
                    if refresh_failure
                    else "unknown error",
                )
                if refresh_failure and refresh_failure.get("lookup_unavailable"):
                    # The new kingdom could not be looked up, so this is not final:
                    # a later pass refreshes the kingdom and tries again.
                    result = {
                        **result,
                        "error_code": "KINGDOM_REFRESH_UNAVAILABLE",
                        "message": "The kingdom did not match and could not be refreshed right now.",
                    }

        return {
            "player_id": str(player.player_id),
            "player_name": player_profile.get("name")
            or getattr(player, "player_name", None),
            "success": result.get("success", False),
            "message": result.get("message", "Unknown error"),
            "error_code": result.get("error_code"),
            "api_status": result.get("api_status"),
            "global_code_error": result.get("global_code_error", False),
            "already_redeemed": result.get("already_redeemed", False),
            "already_redeemed_by_api": result.get("already_redeemed_by_api", False),
            "status_category": categorize_result(result),
            "player_profile": player_profile,
            "profile_from_database": player_profile == cached_profile,
            "attempts": result.get("attempts"),
            "retries": result.get("retries", 0),
            "redemption_attempted": True,
            "should_log": True,
        }

    async def run_bulk(
        self,
        *,
        gift_code: str,
        players: Sequence[Any],
        actor_user_id: int,
        guild_id: int | None,
        channel_id: int | None,
        progress: ProgressCallback | None = None,
        stop_event: asyncio.Event | None = None,
        use_recorded_outcomes: bool = False,
        retry_failed_for: Iterable[str] = (),
        stop_on_transient_probe: bool = False,
    ) -> list[dict[str, Any]]:
        """Redeem one code for ``players`` (each once) and return their results in order.

        With ``stop_on_transient_probe`` (automatic runs), a probe that fails with a
        temporary error (outage, rate limit, 5xx) ends the pass right away instead of
        sending the whole roster into a failing API; the caller retries later.

        One usable player is probed first, so an expired/unknown/exhausted code costs
        one request; then up to ``effective_concurrency`` players run at once (scales
        with the proxy pool size, up to ``MAX_REDEEM_CONCURRENCY``), the next one
        starting as soon as one finishes. Every
        result is saved as soon as it is known. When ``stop_event`` is set, no new
        players start; in-flight ones finish (retry waits are cut short) and the
        players never started are left out of the results.

        ``use_recorded_outcomes`` (automatic runs) skips players whose outcome for this
        code is already stored, including final failures. The players in
        ``retry_failed_for`` (the accounts of a server whose manager ran the code again)
        are skipped only when they already have the code, and so is an account whose row
        changed after it failed (its codes were switched on again, its kingdom or ID
        corrected); without ``use_recorded_outcomes`` (an operator's re-run) that goes
        for everyone.
        """
        seen_ids: set[str] = set()
        unique_players: list[Any] = []
        for player in players:
            if str(player.player_id) not in seen_ids:
                seen_ids.add(str(player.player_id))
                unique_players.append(player)
        if use_recorded_outcomes:
            recorded = await self.load_recorded_outcomes(gift_code)
            retry = {str(player_id) for player_id in retry_failed_for}
            retry.update(
                str(player.player_id)
                for player in unique_players
                if _changed_since_failure(player, recorded.get(str(player.player_id)))
            )
            if retry:
                recorded = {
                    player_id: row
                    for player_id, row in recorded.items()
                    if player_id not in retry
                    or row.success
                    or row.error_code in ALREADY_REDEEMED_ERROR_CODES
                }
            already_redeemed: set[str] = set()
        else:
            recorded = {}
            already_redeemed = await self._gift_code_service.get_redeemed_players(
                None, gift_code
            )

        indexed_results: list[tuple[int, dict[str, Any]]] = []
        pending: list[tuple[int, Any, int]] = []
        for index, player in enumerate(unique_players):
            player_id = str(player.player_id)
            if player_id in recorded:
                indexed_results.append(
                    (
                        index,
                        self.recorded_outcome_result(
                            player, recorded[player_id], actor_user_id
                        ),
                    )
                )
                continue
            if player_id in already_redeemed:
                indexed_results.append(
                    (index, self.already_redeemed_result(player, gift_code))
                )
                continue
            try:
                player_id_int = int(player_id)
            except ValueError:
                logger.error(
                    "Invalid player ID format during bulk redeem: %s", player_id
                )
                indexed_results.append((index, self.invalid_player_id_result(player)))
                continue
            pending.append((index, player, player_id_int))

        waiting: dict[str, float] = {}

        async def report(phase: str = "Redeeming players") -> None:
            if progress is None:
                return
            if waiting:
                phase = f"Rate limited · retry <t:{int(max(waiting.values()))}:R> · {len(waiting)} waiting"
            await progress([result for _, result in indexed_results], phase)

        async def rate_limit_wait(player_id: str, delay: float) -> None:
            if delay:
                waiting[player_id] = time.time() + delay
            else:
                waiting.pop(player_id, None)
            await report()

        async def redeem_and_report(
            item: tuple[int, Any, int],
        ) -> tuple[int, dict[str, Any]]:
            index, player, player_id_int = item
            result = await self._redeem_player(
                player,
                player_id_int,
                gift_code,
                rate_limit_wait=rate_limit_wait,
                stop_event=stop_event,
            )
            try:
                await self.persist_results(
                    gift_code=gift_code,
                    results=[result],
                    actor_user_id=actor_user_id,
                    guild_id=guild_id,
                    channel_id=channel_id,
                )
            except Exception:
                logger.exception(
                    "Could not save the redemption result of player %s for '%s'",
                    player.player_id,
                    gift_code,
                )
            indexed_results.append((index, result))
            await report()
            return index, result

        def stopped() -> bool:
            return stop_event is not None and stop_event.is_set()

        await report()
        next_pending_index = 0
        global_error: dict[str, Any] | None = None

        # Probe one usable player before scheduling bulk work. A bad, expired, or
        # exhausted code therefore costs one redemption request, not 500+.
        while next_pending_index < len(pending) and not stopped():
            _, probe_result = await redeem_and_report(pending[next_pending_index])
            next_pending_index += 1
            if is_global_code_rejection(probe_result):
                global_error = probe_result
                break
            if (
                probe_result.get("redemption_attempted")
                and probe_result.get("error_code") not in _LOOKUP_UNAVAILABLE_ERROR_CODES
            ):
                break

        transient_probe = (
            stop_on_transient_probe
            and global_error is None
            and bool(indexed_results)
            and is_retryable_result(indexed_results[-1][1])
        )
        if transient_probe:
            logger.warning(
                "Probe for code '%s' failed temporarily; ending this pass, %s players stay unattempted",
                gift_code,
                len(pending) - next_pending_index,
            )

        if global_error is None and not transient_probe:
            consecutive_transient = 0
            # A sliding window: a new player starts as soon as one finishes, so a player
            # stuck in timeouts or a rate-limit wait holds up only its own slot.
            in_flight: set[asyncio.Task[tuple[int, dict[str, Any]]]] = set()
            ending = False
            try:
                while True:
                    while (
                        not ending
                        and not stopped()
                        and next_pending_index < len(pending)
                        and len(in_flight) < self.effective_concurrency
                    ):
                        in_flight.add(
                            asyncio.create_task(
                                redeem_and_report(pending[next_pending_index])
                            )
                        )
                        next_pending_index += 1
                    if not in_flight:
                        break
                    done, in_flight = await asyncio.wait(
                        in_flight, return_when=asyncio.FIRST_COMPLETED
                    )
                    for task in done:
                        _, result = task.result()
                        if global_error is None and is_global_code_rejection(result):
                            global_error = result
                            ending = True
                        if result.get("error_code") in _LOOKUP_UNAVAILABLE_ERROR_CODES:
                            continue
                        if is_retryable_result(result):
                            consecutive_transient += 1
                        else:
                            consecutive_transient = 0
                    if (
                        not ending
                        and stop_on_transient_probe
                        and consecutive_transient >= self.TRANSIENT_ABORT_AFTER
                    ):
                        # An outage or rate-limit storm began mid-run. Each further
                        # player would wait through every retry (about a minute each),
                        # so end the pass once the players in flight finish; the caller
                        # retries the unreached players later.
                        ending = True
                        logger.warning(
                            "Ending the pass for code '%s' after %s temporary failures in a row; %s players stay "
                            "unattempted",
                            gift_code,
                            consecutive_transient,
                            len(pending) - next_pending_index,
                        )
            finally:
                # Cancelled (shutdown) or a crash: do not leave players running alone.
                for task in in_flight:
                    task.cancel()
                if in_flight:
                    await asyncio.gather(*in_flight, return_exceptions=True)

        if global_error is not None:
            await self._remember_rejection(gift_code, global_error)
        if global_error is not None and next_pending_index < len(pending):
            logger.warning(
                "Stopping bulk redemption for code '%s' after global rejection %s; skipping %s queued players",
                gift_code,
                global_error.get("error_code"),
                len(pending) - next_pending_index,
            )
            indexed_results.extend(
                (index, self.skipped_after_global_error_result(player, global_error))
                for index, player, _ in pending[next_pending_index:]
            )
        elif stopped() and next_pending_index < len(pending):
            logger.info(
                "Redemption of '%s' stopped on request; %s players were not started",
                gift_code,
                len(pending) - next_pending_index,
            )

        await report("Finishing")
        return [
            result for _, result in sorted(indexed_results, key=lambda item: item[0])
        ]

    async def probe_code(
        self,
        *,
        gift_code: str,
        player: Any,
        actor_user_id: int,
        guild_id: int | None,
        channel_id: int | None,
    ) -> dict[str, Any]:
        """Redeem ``gift_code`` for one player and save the result (code validation)."""
        try:
            player_id_int = int(str(player.player_id))
        except ValueError:
            return self.invalid_player_id_result(player)

        async def no_wait(_player_id: str, _delay: float) -> None:
            return None

        result = await self._redeem_player(
            player, player_id_int, gift_code, rate_limit_wait=no_wait, stop_event=None
        )
        try:
            await self.persist_results(
                gift_code=gift_code,
                results=[result],
                actor_user_id=actor_user_id,
                guild_id=guild_id,
                channel_id=channel_id,
            )
        except Exception:
            logger.exception(
                "Could not save the probe result of player %s for '%s'",
                player.player_id,
                gift_code,
            )
        if is_global_code_rejection(result):
            await self._remember_rejection(gift_code, result)
        return result

    async def _remember_rejection(self, gift_code: str, result: dict[str, Any]) -> None:
        """Mark a code the game refused for everyone, so the site stops calling it valid.

        A code without an expiry date would otherwise look valid forever. Never raises:
        the run's results matter more than the mark.
        """
        mark = getattr(self._gift_code_service, "mark_gift_code_rejected", None)
        if not callable(mark):
            return
        try:
            if await mark(gift_code):
                logger.info(
                    "Gift code '%s' no longer works for anyone (%s); marked as rejected",
                    gift_code,
                    result.get("error_code"),
                )
        except Exception:
            logger.exception("Could not mark gift code '%s' as rejected", gift_code)

    async def find_broken_players(
        self,
        players: Sequence[Any],
        *,
        current_code: str | None = None,
        code_limit: int = 5,
        min_failures: int = 3,
    ) -> list[FailingPlayer]:
        """Accounts among ``players`` that failed as invalid on the latest codes."""
        if not players:
            return []
        codes = [
            str(code.code)
            for code in await self._gift_code_service.get_recent_gift_codes(code_limit)
        ]
        if current_code is not None and current_code not in codes:
            # "The last ``code_limit`` codes, including the current one": the current
            # code takes the place of the oldest, it does not widen the window.
            codes = [current_code, *codes][: max(1, code_limit)]
        rows = await self._gift_code_service.get_redemption_rows(
            codes, [str(player.player_id) for player in players]
        )
        return find_broken_players(
            codes, players, rows, current_code=current_code, min_failures=min_failures
        )

    # ----------------------------------------------------------- roster health

    async def build_roster_health(
        self, roster: Sequence[Any], *, code_limit: int = 5
    ) -> RosterHealthReport:
        codes = await self._gift_code_service.get_recent_gift_codes(code_limit)
        code_rows = [
            (str(code.code), getattr(code, "auto_redeem_status", None) == "pending")
            for code in codes
        ]
        rows = await self._gift_code_service.get_redemption_rows(
            [code for code, _ in code_rows],
            [str(entry.player_id) for entry in roster],
        )
        return summarize_roster_health(code_rows, roster, rows)
