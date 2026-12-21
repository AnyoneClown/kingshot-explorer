import asyncio
import hashlib
import time
import urllib.parse
from typing import Any

import aiohttp
from yarl import URL

SALT = "mN4!pQs6JrYwV9"
HOSTNAME = "https://kingshot-giftcode.centurygame.com"
# The endpoint advertises X-RateLimit-Limit: 30 per IP and answers the 31st request
# with 429. The window is fixed: 60 s from the first request of the window, so
# requests exactly 2 s apart put the 31st on the window's edge, where network
# jitter can land it inside. The margin keeps it out.
MAX_REQUESTS_PER_MINUTE = 30
REQUEST_INTERVAL_MARGIN_SECONDS = 0.1
MIN_REQUEST_INTERVAL_SECONDS = (
    60.0 / MAX_REQUESTS_PER_MINUTE + REQUEST_INTERVAL_MARGIN_SECONDS
)


# The limit's window: an address that got a 429 is served again at the latest after this.
RATE_LIMIT_WINDOW_SECONDS = 60.0


def rate_limit_seconds(retry_after: str | None) -> float:
    """How long a limited address has to wait: the server's word, within one window."""
    try:
        seconds = float(retry_after or "")
    except ValueError:
        return RATE_LIMIT_WINDOW_SECONDS
    return min(max(seconds, 1.0), RATE_LIMIT_WINDOW_SECONDS)


class KingshotAPIClient:
    """Client for original Kingshot gift code and player API."""

    def __init__(self, *, proxy_url: str | None = None):
        self._session: aiohttp.ClientSession | None = None
        self._proxy_url = proxy_url
        # Apart from the address: when a proxy refuses a connection, aiohttp's error and its
        # traceback name the address, and both go to the log.
        self._proxy: dict[str, Any] = {}
        if proxy_url:
            address = URL(proxy_url)
            self._proxy["proxy"] = address.with_user(None)
            if address.user is not None:
                self._proxy["proxy_headers"] = {
                    "Proxy-Authorization": aiohttp.encode_basic_auth(address.user, address.password or "")
                }
        self._request_slot_lock = asyncio.Lock()
        self._last_request_started_at: float | None = None

    @property
    def proxy_url(self) -> str | None:
        """The HTTP proxy this client sends its requests through (None: direct)."""
        return self._proxy_url

    async def __aenter__(self):
        self._session = aiohttp.ClientSession()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def ensure_session(self) -> aiohttp.ClientSession:
        """Ensure session is initialized."""
        if self._session is None:
            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self) -> None:
        """Manually close the session."""
        if self._session is not None:
            await self._session.close()
            self._session = None

    def _sign(self, params: dict[str, str]) -> str:
        """Sign parameters using MD5 and SALT."""
        sorted_keys = sorted(params.keys())
        query_string = "&".join(f"{k}={params[k]}" for k in sorted_keys)
        string_to_sign = query_string + SALT
        return hashlib.md5(string_to_sign.encode("utf-8")).hexdigest()

    async def _wait_for_request_slot(self) -> None:
        """Pace CenturyGame HTTP request starts to the advertised minute limit."""
        async with self._request_slot_lock:
            now = time.monotonic()
            if self._last_request_started_at is not None:
                wait_seconds = MIN_REQUEST_INTERVAL_SECONDS - (
                    now - self._last_request_started_at
                )
                if wait_seconds > 0:
                    await asyncio.sleep(wait_seconds)
                    now = time.monotonic()

            self._last_request_started_at = now

    async def _request(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        """Make a signed POST request to the API."""
        params_with_sign = params.copy()
        params_with_sign["sign"] = self._sign(params)

        body = urllib.parse.urlencode(params_with_sign)
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/x-www-form-urlencoded",
            "Content-Length": str(len(body)),
            "Origin": HOSTNAME,
            "Referer": f"{HOSTNAME}/",
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/135.0.0.0 Safari/537.36"
            ),
        }

        url = f"{HOSTNAME}/api{path}"
        session = await self.ensure_session()

        # Exactly one HTTP attempt per call. The single retry layer lives in
        # GiftRedemptionService.redeem_with_retries, which knows which results are
        # transient and reports rate-limit waits; retrying here as well multiplied
        # the request count (3 transport retries x 3-4 result retries per player).
        try:
            await self._wait_for_request_slot()
            async with session.post(
                url,
                data=body,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=10),
                **self._proxy,
            ) as response:
                if response.status == 429:
                    return {
                        "code": 1,
                        "msg": "API rate limit exceeded (429 Too Many Requests).",
                        "err_code": 429,
                        "retry_after": rate_limit_seconds(response.headers.get("Retry-After")),
                    }

                # Not an answer of the gift-code API: a gateway, a firewall in front of
                # it, or the proxy itself. It may be JSON too ({"message": "Server
                # Error"}), so the status decides, and the fields the API always sends.
                http_error = {
                    "code": 1,
                    "msg": f"HTTP Error {response.status}",
                    "err_code": response.status,
                    "http_error": True,
                }
                if response.status >= 500:
                    return http_error
                try:
                    # E.g. {'code': 1, 'msg': 'role not exist.', 'data': [], 'err_code': 40004}
                    answer = await response.json()
                    if response.status != 200 and not (isinstance(answer, dict) and "msg" in answer):
                        return http_error
                    return answer
                except Exception as e:
                    if response.status != 200:
                        return http_error
                    text = await response.text()
                    raise ValueError(
                        f"Failed to parse JSON response: {text[:200]}"
                    ) from e
        except ValueError:
            raise
        except (TimeoutError, aiohttp.ClientError) as e:
            raise ValueError(f"HTTP request failed: {e or type(e).__name__}") from e
        except Exception as e:
            raise ValueError(f"Unexpected request error: {e}") from e

    async def redeem_code(
        self, player_id: str, kingdom_id: str, gift_code: str
    ) -> dict[str, Any]:
        """Redeem a gift code using the current kingdom-aware API payload."""
        timestamp = str(int(time.time()))
        params = {
            "fid": str(player_id),
            "cdk": gift_code,
            "kid": str(kingdom_id),
            "time": timestamp,
        }
        return await self._request("/gift_code", params)
