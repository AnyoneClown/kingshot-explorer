"""Gift code redemption service."""

from __future__ import annotations

import logging
import time
import urllib.parse
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, UTC
from typing import Any
from collections.abc import Callable

import aiohttp
from sqlalchemy.ext.asyncio import AsyncSession

from db.session import DatabaseManager, get_db
from repositories.discord_repositories import (
    GiftCodeAnnouncementRepository,
    GiftCodeRedemptionRepository,
    GiftCodeRepository,
    GiftCodeRerunRepository,
)
from services.kingshot_api import RATE_LIMIT_WINDOW_SECONDS, KingshotAPIClient
from services.transactions import run_db_operation
from config.logging_config import describe_error

logger = logging.getLogger(__name__)


# A proxy that fails this many requests in a row is left out of the rotation for
# PROXY_BENCH_SECONDS. The direct client is never left out.
PROXY_MAX_CONSECUTIVE_FAILURES = 3
PROXY_BENCH_SECONDS = 600.0


def proxy_host(proxy_url: str | None) -> str:
    """``host:port`` of a proxy URL, for logs: never its user name or password."""
    if not proxy_url:
        return "direct"
    parts = urllib.parse.urlsplit(proxy_url)
    return f"{parts.hostname}:{parts.port}"


def parse_proxy_list(text: str) -> list[str]:
    """Parse a Webshare-style proxy list (``ip:port:user:pass`` per line) into proxy URLs.

    The password may itself contain ``:``; user name and password are percent-encoded
    so characters such as ``@`` or ``/`` do not break the URL.
    """
    urls: list[str] = []
    for number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(":", 3)
        if len(parts) >= 2 and parts[0] and parts[1].isdigit():
            host, port = parts[0], parts[1]
            if len(parts) == 4 and parts[2] and parts[3]:
                user = urllib.parse.quote(parts[2], safe="")
                password = urllib.parse.quote(parts[3], safe="")
                urls.append(f"http://{user}:{password}@{host}:{port}")
                continue
            if len(parts) == 2:
                urls.append(f"http://{host}:{port}")
                continue
        # The line may hold a password: log only where it is.
        logger.warning("Skipping unrecognised line %s of the proxy list", number)
    return urls


async def fetch_proxy_list(url: str, *, timeout: float = 15) -> list[str] | None:
    """Download a proxy list URL and parse it into proxy URLs.

    None when the list could not be read, so the caller keeps the proxies it has.
    """
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                url, timeout=aiohttp.ClientTimeout(total=timeout)
            ) as resp:
                if resp.status != 200:
                    logger.error("Proxy list URL returned HTTP %s", resp.status)
                    return None
                text = await resp.text()
    except Exception as exc:
        # The message of some errors holds the URL, and the URL holds the list's token.
        logger.error("Failed to fetch proxy list: %s", type(exc).__name__)
        return None
    urls = parse_proxy_list(text)
    logger.info("Fetched %s proxies from the proxy list URL", len(urls))
    return urls


# How often a server's managers may run a finished code again for that server (bot
# operators: any time). Kept by the bot; the web site shows when the next run is allowed
# from the same number.
MANAGER_RERUN_INTERVAL_SECONDS = 3600


class IGiftCodeService(ABC):
    """Interface for gift code service - Interface Segregation Principle."""

    @abstractmethod
    async def redeem_gift_code_remote(
        self,
        player_id: int,
        gift_code: str,
        kingdom_id: str | int | None = None,
    ) -> dict[str, Any]:
        """Redeem a gift code for a player through the remote API only (one attempt)."""

    @abstractmethod
    async def get_redeemed_players(
        self, session: AsyncSession | None, gift_code: str
    ) -> set[str]:
        """Get set of player IDs who have already redeemed this gift code."""

    @abstractmethod
    async def get_available_gift_codes(self) -> dict[str, Any]:
        """Get available gift codes from the API."""


class GiftCodeService(IGiftCodeService):
    """Service responsible for redeeming gift codes via external API."""

    def __init__(
        self,
        db_manager: DatabaseManager | None = None,
        *,
        proxy_urls: list[str] | None = None,
    ):
        """
        Initialize gift code service.

        When *proxy_urls* is given, one ``KingshotAPIClient`` per proxy URL is
        created (plus one direct client without a proxy). Each client has its own
        rate limiter, so total throughput scales linearly with the pool size.
        """
        self._db_manager = db_manager
        self._proxy_urls = list(dict.fromkeys(proxy_urls or []))
        # Legacy single-client attribute kept for tests that poke _client directly.
        self._client: KingshotAPIClient | None = None
        self._clients: list[KingshotAPIClient] = []
        self._next_index = 0
        # Health of the proxied clients: failures in a row, and when a left-out one
        # comes back (time.monotonic()).
        self._proxy_failures: dict[KingshotAPIClient, int] = {}
        self._benched_until: dict[KingshotAPIClient, float] = {}
        # Clients whose address the API limits now (429), and until when.
        self._limited_until: dict[KingshotAPIClient, float] = {}
        logger.info(
            "GiftCodeService initialized using original Kingshot API (%s proxy/proxies + direct)",
            len(self._proxy_urls),
        )

    async def _get_db_manager(self):
        return self._db_manager or get_db()

    async def _with_session(
        self, session: AsyncSession | None, fn: Callable[[AsyncSession], Any]
    ) -> Any:
        if session is not None:
            return await fn(session)

        db = await self._get_db_manager()
        async with db.session() as db_session:
            return await fn(db_session)

    def _is_benched(self, client: KingshotAPIClient, now: float) -> bool:
        return self._benched_until.get(client, 0.0) > now

    def _usable_at(self, client: KingshotAPIClient) -> float:
        """When the client may be used again (``time.monotonic()``; in the past: now)."""
        return max(self._benched_until.get(client, 0.0), self._limited_until.get(client, 0.0))

    @property
    def pool_size(self) -> int:
        """API clients currently in the rotation (each has its own rate limiter)."""
        if not self._clients:
            # Built on the first request: one client per proxy, plus the direct one.
            return len(self._proxy_urls) + 1
        now = time.monotonic()
        usable = sum(1 for client in self._clients if not self._is_benched(client, now))
        return usable or 1

    async def __aenter__(self):
        """Enter async context manager - initialize the client pool."""
        await self._ensure_pool()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Exit async context manager - cleanup all clients."""
        await self.close()

    async def _ensure_pool(self) -> None:
        """Build the client pool if it has not been created yet.

        Clients open their HTTP session on their first request, so proxies that are
        never used cost nothing.
        """
        if self._clients:
            return
        # Always include a direct (no-proxy) client as fallback.
        direct = KingshotAPIClient()
        self._clients = [direct]
        self._clients.extend(
            KingshotAPIClient(proxy_url=proxy_url) for proxy_url in self._proxy_urls
        )
        self._next_index = 0
        # Keep _client pointing at the direct client for backward compatibility.
        self._client = direct

    def _next_client(self) -> KingshotAPIClient:
        """The next client of the round-robin pool that is neither left out nor limited.

        When there is none, the one that is usable first.
        """
        if not self._clients:
            # Pool not yet built -- fall back to the single lazy client.
            return self._client  # type: ignore[return-value]
        now = time.monotonic()
        for _ in range(len(self._clients)):
            client = self._clients[self._next_index % len(self._clients)]
            self._next_index += 1
            if self._usable_at(client) <= now:
                return client
        return min(self._clients, key=self._usable_at)

    async def ensure_client(self) -> KingshotAPIClient:
        """Ensure client pool is initialised; return the next client from the pool."""
        if not self._clients:
            if self._client is not None:
                # A client was injected directly (tests). Use it as the sole pool member.
                self._clients.append(self._client)
            else:
                await self._ensure_pool()
        return self._next_client()

    async def _send_redemption(
        self, player_id: str, kingdom_id: str, gift_code: str
    ) -> tuple[KingshotAPIClient, dict[str, Any]]:
        """One redemption request through a client the API serves now: the client and its answer.

        A 429 limits one address, and the request it answers did nothing. So it goes on
        through the next client, and the limited one rests until its window is over;
        otherwise every player in flight soon meets the limited client and waits a minute.
        Only when every client rests is the answer a 429, with the seconds until the first
        of them is back (``retry_after``).
        """
        while True:
            client = await self.ensure_client()
            wait = self._usable_at(client) - time.monotonic()
            if wait > 0:
                return client, {
                    "code": 1,
                    "msg": "API rate limit exceeded (429 Too Many Requests).",
                    "err_code": 429,
                    "retry_after": wait,
                }
            try:
                response = await client.redeem_code(player_id, kingdom_id, gift_code)
            except ValueError as exc:
                if getattr(client, "proxy_url", None) is not None:
                    self._record_proxy_failure(client, type(exc).__name__)
                raise
            if response.get("err_code") != 429:
                return client, response
            rest = float(response.get("retry_after") or RATE_LIMIT_WINDOW_SECONDS)
            self._limited_until[client] = time.monotonic() + rest
            # "via" names the proxy (or "direct"), so the log shows whether the API limits
            # one address or every request at once.
            logger.info(
                "Gift-code API limits requests via %s; it rests for %.0f s",
                proxy_host(getattr(client, "proxy_url", None)),
                rest,
            )

    def _record_proxy_failure(self, client: KingshotAPIClient, reason: str) -> None:
        """Count a failed request of a proxied client; leave the proxy out after a run."""
        if client not in self._clients:
            return  # Removed from the pool while the request ran.
        failures = self._proxy_failures.get(client, 0) + 1
        if failures < PROXY_MAX_CONSECUTIVE_FAILURES:
            self._proxy_failures[client] = failures
            return
        self._proxy_failures.pop(client, None)
        self._benched_until[client] = time.monotonic() + PROXY_BENCH_SECONDS
        logger.warning(
            "Proxy %s failed %s requests in a row (last: %s); left out for %.0f minutes",
            proxy_host(client.proxy_url),
            failures,
            reason,
            PROXY_BENCH_SECONDS / 60,
        )

    def _record_proxy_success(self, client: KingshotAPIClient) -> None:
        self._proxy_failures.pop(client, None)
        self._benched_until.pop(client, None)

    async def set_proxy_urls(self, proxy_urls: list[str]) -> None:
        """Replace the proxies: clients of proxies still listed are kept, the rest closed.

        A request still running on a removed client fails and is retried by the caller
        on another client.
        """
        self._proxy_urls = list(dict.fromkeys(proxy_urls))
        if not self._clients:
            return  # The pool is built from the new list when it is first needed.
        current = {
            client.proxy_url: client
            for client in self._clients
            if getattr(client, "proxy_url", None) is not None
        }
        direct = next(
            (c for c in self._clients if getattr(c, "proxy_url", None) is None), None
        )
        clients = [direct or KingshotAPIClient()]
        for proxy_url in self._proxy_urls:
            clients.append(
                current.pop(proxy_url, None) or KingshotAPIClient(proxy_url=proxy_url)
            )
        self._clients = clients
        for removed in current.values():
            self._proxy_failures.pop(removed, None)
            self._benched_until.pop(removed, None)
            self._limited_until.pop(removed, None)
            await removed.close()
        logger.info(
            "Gift-code proxy pool: %s proxies (%s removed)",
            len(self._proxy_urls),
            len(current),
        )

    async def close(self) -> None:
        """Manually close all clients."""
        for client in self._clients:
            await client.close()
        self._clients = []
        self._next_index = 0
        self._proxy_failures.clear()
        self._benched_until.clear()
        self._limited_until.clear()
        self._client = None

    async def get_redeemed_players(
        self, session: AsyncSession | None, gift_code: str
    ) -> set[str]:
        """
        Get set of player IDs who have already successfully redeemed this gift code.
        This includes both successful redemptions and failed attempts where the API
        indicated the code was already redeemed.
        This is more efficient than checking each player individually.
        """

        async def _inner(db_session: AsyncSession) -> set[str]:
            return await GiftCodeRedemptionRepository(db_session).redeemed_player_ids(
                gift_code
            )

        return await self._with_session(session, _inner)

    async def add_or_update_gift_code(
        self,
        code_id: int,
        code: str,
        created_at_api: Any,
        expires_at: Any | None = None,
        session: AsyncSession | None = None,
    ) -> tuple[bool, Any]:
        """Track a gift code from the external API and return whether it was newly discovered.

        New codes are stored with ``auto_redeem_status="pending"`` until the automatic
        run has handled every eligible player.
        """

        async def _inner(db_session: AsyncSession):
            return await GiftCodeRepository(db_session).add_or_update(
                code_id=code_id,
                code=code,
                created_at_api=created_at_api,
                expires_at=expires_at,
            )

        if session is not None:
            return await _inner(session)
        return await run_db_operation(
            await self._get_db_manager(), _inner, retry_on_integrity_error=True
        )

    async def add_submitted_gift_code(self, code: str) -> tuple[bool, Any]:
        """Track a member-submitted code as pending; returns (newly added, row)."""

        async def _inner(db_session: AsyncSession):
            return await GiftCodeRepository(db_session).add_submitted(code)

        return await run_db_operation(
            await self._get_db_manager(), _inner, retry_on_integrity_error=True
        )

    async def get_gift_code(self, code: str) -> Any:
        async def _inner(db_session: AsyncSession):
            return await GiftCodeRepository(db_session).get_by_code(code)

        return await self._with_session(None, _inner)

    async def get_announcements(self, gift_code: str) -> dict[int, int]:
        """Announcement message IDs already posted for ``gift_code``, by channel ID."""

        async def _inner(db_session: AsyncSession):
            return await GiftCodeAnnouncementRepository(db_session).for_code(gift_code)

        return await self._with_session(None, _inner)

    async def save_announcement(
        self, gift_code: str, channel_id: int, message_id: int
    ) -> None:
        async def _inner(db_session: AsyncSession):
            await GiftCodeAnnouncementRepository(db_session).save(
                gift_code, channel_id, message_id
            )

        await run_db_operation(
            await self._get_db_manager(), _inner, retry_on_integrity_error=True
        )

    async def purge_announcements(self, older_than_days: int = 14) -> int:
        """Forget announcement messages of codes that are long finished."""
        cutoff = datetime.now(UTC) - timedelta(days=older_than_days)

        async def _inner(db_session: AsyncSession):
            return await GiftCodeAnnouncementRepository(db_session).delete_older_than(
                cutoff
            )

        return await run_db_operation(await self._get_db_manager(), _inner)

    async def list_pending_gift_codes(self) -> list[Any]:
        """Codes whose automatic redemption has not finished (oldest first)."""

        async def _inner(db_session: AsyncSession):
            return await GiftCodeRepository(db_session).list_pending()

        return await self._with_session(None, _inner)

    async def mark_gift_code_completed(self, code_id: int) -> bool:
        async def _inner(db_session: AsyncSession):
            return await GiftCodeRepository(db_session).mark_completed(code_id)

        return await run_db_operation(await self._get_db_manager(), _inner)

    async def mark_gift_code_rejected(self, gift_code: str) -> bool:
        """Remember that the game refused ``gift_code`` for everyone (expired, unknown or
        used up), so the site shows it as no longer valid. True when it was not yet marked."""

        async def _inner(db_session: AsyncSession):
            return await GiftCodeRepository(db_session).mark_rejected(gift_code)

        return await run_db_operation(await self._get_db_manager(), _inner)

    async def reopen_gift_code(self, code_id: int) -> bool:
        """Queue a finished code for another automatic pass; True when it was reopened."""

        async def _inner(db_session: AsyncSession):
            return await GiftCodeRepository(db_session).mark_pending(code_id)

        return await run_db_operation(await self._get_db_manager(), _inner)

    async def mark_manager_rerun(self, gift_code: str, guild_id: int) -> None:
        """Remember when this server's manager ran a finished code again (one such run an hour)."""

        async def _inner(db_session: AsyncSession):
            await GiftCodeRerunRepository(db_session).mark(gift_code, guild_id)

        await run_db_operation(
            await self._get_db_manager(), _inner, retry_on_integrity_error=True
        )

    async def get_manager_rerun(self, gift_code: str, guild_id: int) -> datetime | None:
        """When this server's manager last ran the code again; None: never (or long ago)."""

        async def _inner(db_session: AsyncSession):
            return await GiftCodeRerunRepository(db_session).last(gift_code, guild_id)

        return await self._with_session(None, _inner)

    async def purge_manager_reruns(self, older_than_days: int = 14) -> int:
        """Forget re-run times that no longer limit anything."""
        cutoff = datetime.now(UTC) - timedelta(days=older_than_days)

        async def _inner(db_session: AsyncSession):
            return await GiftCodeRerunRepository(db_session).delete_older_than(cutoff)

        return await run_db_operation(await self._get_db_manager(), _inner)

    async def get_recent_gift_codes(self, limit: int = 5) -> list[Any]:
        async def _inner(db_session: AsyncSession):
            return await GiftCodeRepository(db_session).list_recent(limit)

        return await self._with_session(None, _inner)

    async def get_recorded_outcomes(
        self, gift_code: str, final_error_codes
    ) -> list[Any]:
        """Successes and final failures already stored for ``gift_code`` (oldest first)."""

        async def _inner(db_session: AsyncSession):
            return await GiftCodeRedemptionRepository(db_session).recorded_outcomes(
                gift_code, final_error_codes
            )

        return await self._with_session(None, _inner)

    async def get_redemption_rows(
        self, gift_codes: list[str], player_ids: list[str]
    ) -> list[Any]:
        async def _inner(db_session: AsyncSession):
            return await GiftCodeRedemptionRepository(db_session).rows_for_codes(
                gift_codes, player_ids
            )

        return await self._with_session(None, _inner)

    async def redeem_gift_code_remote(
        self,
        player_id: int,
        gift_code: str,
        kingdom_id: str | int | None = None,
    ) -> dict[str, Any]:
        """Redeem a gift code through the current kingdom-aware upstream API.

        Makes one paced HTTP attempt (a limited address passes the request on, see
        ``_send_redemption``). Retries are decided by
        ``GiftRedemptionService.redeem_with_retries`` only.
        """
        if kingdom_id in (None, "", 0, "0"):
            return {
                "success": False,
                "message": "Player kingdom is required for gift-code redemption.",
                "error_code": "MISSING_KINGDOM",
            }

        logger.info(
            "Redeeming gift code '%s' for player ID %s in kingdom %s",
            gift_code,
            player_id,
            kingdom_id,
        )

        try:
            api_client, response_data = await self._send_redemption(
                str(player_id), str(kingdom_id), gift_code
            )
            if response_data.get("err_code") == 429:
                return {
                    "success": False,
                    "message": str(response_data["msg"]),
                    "error_code": "429",
                    "error_details": {"err_code": "429"},
                    "retry_after": response_data["retry_after"],
                }
            if getattr(api_client, "proxy_url", None) is not None:
                if response_data.get("http_error"):
                    # The proxy, or a firewall that blocks its address, answered instead
                    # of the gift-code API: says nothing about the player or the code.
                    status = response_data.get("err_code")
                    self._record_proxy_failure(api_client, f"HTTP {status}")
                    logger.warning(
                        "Gift-code request for player %s through proxy %s got HTTP %s",
                        player_id,
                        proxy_host(api_client.proxy_url),
                        status,
                    )
                    return {
                        "success": False,
                        "message": f"The proxy request failed (HTTP {status}).",
                        "error_code": "PROXY_ERROR",
                        "error_details": {"err_code": str(status)},
                    }
                self._record_proxy_success(api_client)
            code = response_data.get("code")
            raw_message = str(response_data.get("msg", "Unknown error occurred"))
            api_status = " ".join(raw_message.strip().rstrip(".").upper().split())
            raw_error_code = str(response_data.get("err_code", ""))

            if code == 0 or api_status == "SUCCESS":
                logger.info(
                    "Successfully redeemed gift code '%s' for player %s",
                    gift_code,
                    player_id,
                )
                return {
                    "success": True,
                    "message": "Gift code redeemed successfully.",
                    "data": response_data.get("data"),
                    "api_status": api_status,
                }

            if api_status == "SAME TYPE EXCHANGE" or raw_error_code == "40011":
                logger.info(
                    "Successfully redeemed gift code '%s' for player %s via same-type exchange",
                    gift_code,
                    player_id,
                )
                return {
                    "success": True,
                    "message": "Gift code redeemed successfully (same-type exchange).",
                    "data": response_data.get("data"),
                    "api_status": api_status,
                    "error_details": {"err_code": raw_error_code},
                }

            if api_status == "RECEIVED" or raw_error_code == "40008":
                logger.info(
                    "Gift code '%s' was already redeemed for player %s",
                    gift_code,
                    player_id,
                )
                return {
                    "success": False,
                    "message": "Gift code was already redeemed for this player.",
                    "error_code": "ALREADY_REDEEMED_BY_API",
                    "error_details": {"err_code": raw_error_code},
                    "api_status": api_status,
                    "already_redeemed_by_api": True,
                }

            status_mapping = {
                "TIME ERROR": ("GIFT_CODE_EXPIRED", "Gift code has expired.", True),
                "CDK NOT FOUND": (
                    "GIFT_CODE_NOT_FOUND",
                    "Gift code was not found or is incorrect.",
                    True,
                ),
                "USED": (
                    "GIFT_CODE_CLAIM_LIMIT_REACHED",
                    "Gift code claim limit has been reached.",
                    True,
                ),
                "TIMEOUT RETRY": (
                    "TIMEOUT_RETRY",
                    "The gift-code server requested a retry.",
                    False,
                ),
                "TOO FREQUENT": (
                    "RATE_LIMITED",
                    "The player is temporarily rate limited.",
                    False,
                ),
                "USER INFO ERROR": (
                    "KINGDOM_MISMATCH",
                    "The kingdom does not match this player.",
                    False,
                ),
                "ROLE NOT EXIST": (
                    "INVALID_PLAYER_ID",
                    "Player ID does not exist.",
                    False,
                ),
                "STOVE_LV ERROR": (
                    "CASTLE_LEVEL_TOO_LOW",
                    "The player's Town Center level is too low for this code.",
                    False,
                ),
                "RECHARGE_MONEY ERROR": (
                    "SPEND_REQUIREMENT_NOT_MET",
                    "The player does not meet this code's spending requirement.",
                    False,
                ),
                "RECHARGE_MONEY_VIP ERROR": (
                    "VIP_REQUIREMENT_NOT_MET",
                    "The player does not meet this code's VIP requirement.",
                    False,
                ),
                "SIGN ERROR": (
                    "SIGN_ERROR",
                    "The gift-code API rejected the request signature.",
                    False,
                ),
                "NOT LOGIN": (
                    "SESSION_REJECTED",
                    "The gift-code API rejected the session.",
                    False,
                ),
            }
            mapped = status_mapping.get(api_status)
            if mapped is not None:
                error_code, message, global_code_error = mapped
                # An answer the API gives by design (used, expired, retry later): INFO, so
                # these lines do not bury real failures. The pass reports what stayed failed.
                logger.info(
                    "Gift-code API rejected code '%s' for player %s: %s (code: %s, via %s)",
                    gift_code,
                    player_id,
                    api_status,
                    raw_error_code,
                    proxy_host(getattr(api_client, "proxy_url", None)),
                )
                return {
                    "success": False,
                    "message": message,
                    "error_code": error_code,
                    "error_details": {"err_code": raw_error_code},
                    "api_status": api_status,
                    "global_code_error": global_code_error,
                }

            logger.warning(
                "Failed to redeem gift code '%s' for player %s: %s (code: %s, via %s)",
                gift_code,
                player_id,
                raw_message,
                raw_error_code,
                proxy_host(getattr(api_client, "proxy_url", None)),
            )
            return {
                "success": False,
                "message": raw_message,
                "error_code": raw_error_code or "API_REJECTED",
                "error_details": {"err_code": raw_error_code},
                "api_status": api_status,
            }

        except ValueError as e:
            logger.error(
                "Validation/Parse error redeeming gift code '%s' for player %s: %s",
                gift_code,
                player_id,
                e,
                exc_info=True,
            )
            return {
                "success": False,
                "message": "Error communicating with the API.",
                "error_code": "API_ERROR",
            }
        except Exception as e:
            logger.error(
                "Unexpected error redeeming gift code '%s' for player %s: %s",
                gift_code,
                player_id,
                e,
                exc_info=True,
            )
            return {
                "success": False,
                "message": "An unexpected error occurred.",
                "error_code": "UNEXPECTED_ERROR",
            }

    async def get_available_gift_codes(self) -> dict[str, Any]:
        """
        Get available gift codes from kingshot.net API.

        Returns:
            Dictionary containing the API response with status and giftcodes
        """
        url = "https://kingshot.net/api/gift-codes"

        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(
                    url, timeout=aiohttp.ClientTimeout(total=10)
                ) as response:
                    if response.status != 200:
                        logger.warning(
                            "Failed to fetch gift codes from kingshot.net, status: %s",
                            response.status,
                        )
                        return {
                            "success": False,
                            "message": f"HTTP Error {response.status}",
                        }

                    data = await response.json()

                    if not isinstance(data, dict) or data.get("status") != "success":
                        status = (
                            data.get("status")
                            if isinstance(data, dict)
                            else type(data).__name__
                        )
                        logger.error(
                            "kingshot.net API returned non-success status: %s", status
                        )
                        return {
                            "success": False,
                            "message": (
                                data.get("message") if isinstance(data, dict) else None
                            )
                            or "API Error",
                        }

                    payload = data.get("data")
                    codes = (
                        payload.get("giftCodes") if isinstance(payload, dict) else None
                    )
                    if not isinstance(codes, list):
                        codes = []
                    logger.debug(
                        "Successfully fetched %s gift codes from kingshot.net",
                        len(codes),
                    )

                    return {
                        "success": True,
                        "data": codes,
                    }
        except TimeoutError:
            # ClientTimeout(total=...) raises a bare TimeoutError, not an aiohttp.ClientError.
            # The polling loop retries every minute, so this is a warning, not a crash.
            logger.warning("Timed out fetching gift codes from kingshot.net")
            return {
                "success": False,
                "message": "Gift code API timed out",
            }
        except aiohttp.ClientError as e:
            logger.error("Failed to fetch gift codes from kingshot.net: %s", describe_error(e))
            return {
                "success": False,
                "message": f"Gift code API network error: {e}",
            }
        except ValueError as e:
            # Not JSON (for example an HTML error page served with status 200).
            logger.error("kingshot.net returned an unreadable gift code list: %s", e)
            return {
                "success": False,
                "message": "Gift code API returned an invalid response",
            }
        except Exception as e:
            logger.error(
                "Unexpected error fetching gift codes from kingshot.net: %s",
                describe_error(e),
                exc_info=True,
            )
            return {
                "success": False,
                "message": "An unexpected error occurred",
            }
