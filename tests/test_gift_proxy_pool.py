import logging
from types import SimpleNamespace

import pytest

from services import gift_code_service as gift_module
from services.gift_code_service import (
    PROXY_MAX_CONSECUTIVE_FAILURES,
    GiftCodeService,
    parse_proxy_list,
    proxy_host,
)
from services.kingshot_api import rate_limit_seconds
from services.gift_redemption_service import (
    GiftRedemptionService,
    is_retryable_result,
)


class FakeClient:
    def __init__(self, proxy_url=None, response=None):
        self.proxy_url = proxy_url
        self.response = response or {"code": 0, "msg": "SUCCESS"}
        self.closed = False
        self.calls = 0

    async def redeem_code(self, player_id, kingdom_id, gift_code):
        self.calls += 1
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    async def close(self):
        self.closed = True


def pool_service(*clients):
    service = GiftCodeService()
    service._clients = list(clients)
    service._client = clients[0]
    return service


def test_proxy_list_keeps_colons_and_encodes_credentials(caplog):
    text = "\n".join(
        [
            "# comment",
            "1.2.3.4:8080:user:pa:ss",
            "5.6.7.8:3128:us@er:p/w#1",
            "9.9.9.9:80",
            "broken:line:secretpass",
            "host:notaport:user:pw",
        ]
    )
    with caplog.at_level(logging.WARNING):
        urls = parse_proxy_list(text)

    assert urls == [
        "http://user:pa%3Ass@1.2.3.4:8080",
        "http://us%40er:p%2Fw%231@5.6.7.8:3128",
        "http://9.9.9.9:80",
    ]
    assert "secretpass" not in caplog.text
    assert "line 5" in caplog.text and "line 6" in caplog.text
    assert proxy_host(urls[1]) == "5.6.7.8:3128"


@pytest.mark.asyncio
async def test_failed_list_download_logs_no_url(caplog, monkeypatch):
    class BrokenSession:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("cannot open https://proxy.example/TOKEN123")

    monkeypatch.setattr(gift_module.aiohttp, "ClientSession", BrokenSession)
    with caplog.at_level(logging.ERROR):
        assert await gift_module.fetch_proxy_list("https://proxy.example/TOKEN123") is None
    assert "TOKEN123" not in caplog.text


@pytest.mark.asyncio
async def test_blocked_proxy_answer_is_retryable_and_proxy_is_left_out():
    direct = FakeClient()
    blocked = FakeClient(
        "http://u:p@1.1.1.1:80",
        {"code": 1, "msg": "HTTP Error 403", "err_code": 403, "http_error": True},
    )
    service = pool_service(direct, blocked)

    results = [
        await service.redeem_gift_code_remote(1, "CODE", kingdom_id=1)
        for _ in range(PROXY_MAX_CONSECUTIVE_FAILURES * 2)
    ]

    failures = [r for r in results if not r["success"]]
    assert len(failures) == PROXY_MAX_CONSECUTIVE_FAILURES
    assert all(r["error_code"] == "PROXY_ERROR" for r in failures)
    assert all(is_retryable_result(r) for r in failures)
    assert blocked.calls == PROXY_MAX_CONSECUTIVE_FAILURES
    assert service.pool_size == 1

    # Back in the rotation once the time is over.
    service._benched_until[blocked] = 0
    assert service.pool_size == 2


@pytest.mark.asyncio
async def test_direct_client_http_error_is_not_counted_as_proxy_failure():
    direct = FakeClient(
        response={"code": 1, "msg": "HTTP Error 403", "err_code": 403, "http_error": True}
    )
    service = pool_service(direct)
    for _ in range(PROXY_MAX_CONSECUTIVE_FAILURES + 1):
        result = await service.redeem_gift_code_remote(1, "CODE", kingdom_id=1)
    assert result["error_code"] == "403"
    assert is_retryable_result(result)  # a blocked address says nothing about the code
    assert service._benched_until == {}


@pytest.mark.asyncio
async def test_proxy_transport_error_counts_as_failure():
    direct = FakeClient()
    dead = FakeClient("http://u:p@2.2.2.2:80", ValueError("HTTP request failed"))
    service = pool_service(direct, dead)
    for _ in range(PROXY_MAX_CONSECUTIVE_FAILURES * 2):
        await service.redeem_gift_code_remote(1, "CODE", kingdom_id=1)
    assert dead in service._benched_until


@pytest.mark.asyncio
async def test_set_proxy_urls_keeps_listed_clients_and_closes_removed_ones():
    service = GiftCodeService(proxy_urls=["http://a:1@1.1.1.1:80", "http://b:2@2.2.2.2:80"])
    await service._ensure_pool()
    direct, kept, removed = service._clients

    await service.set_proxy_urls(["http://a:1@1.1.1.1:80", "http://c:3@3.3.3.3:80"])

    assert service._clients[0] is direct
    assert service._clients[1] is kept
    assert service._clients[2].proxy_url == "http://c:3@3.3.3.3:80"
    assert removed._session is None
    await service.close()


def test_batch_size_follows_the_pool_up_to_the_cap():
    def concurrency(pool_size):
        return GiftRedemptionService(
            SimpleNamespace(pool_size=pool_size), None
        ).effective_concurrency

    assert concurrency(1) == GiftRedemptionService.REDEEM_CONCURRENCY
    assert concurrency(5) == 5
    assert concurrency(200) == GiftRedemptionService.MAX_REDEEM_CONCURRENCY


def test_a_run_is_estimated_by_the_clients_that_share_it():
    def minutes(pool_size, players=1362):
        service = GiftRedemptionService(SimpleNamespace(pool_size=pool_size), None)
        return round(service.estimate_seconds(players) / 60)

    # The direct client alone: 30 requests a minute.
    assert minutes(1) == 57
    # Ten proxies: the players in flight set the pace, and more proxies change nothing.
    assert minutes(11) == 7
    assert minutes(200) == 7
    assert minutes(11, players=0) == 0


def test_the_pool_counts_its_proxies_before_the_first_request():
    # The clients are built on the first request; an estimate may be asked for earlier.
    assert GiftCodeService().pool_size == 1
    assert GiftCodeService(proxy_urls=["http://a:1@1.1.1.1:80", "http://b:2@2.2.2.2:80"]).pool_size == 3


@pytest.mark.asyncio
async def test_rate_limit_log_names_the_proxy_without_credentials(caplog):
    limited = {
        "code": 1,
        "msg": "API rate limit exceeded (429 Too Many Requests).",
        "err_code": 429,
    }
    direct = FakeClient(response=limited)
    proxied = FakeClient("http://user:secret@3.3.3.3:8080", limited)
    service = pool_service(direct, proxied)

    with caplog.at_level(logging.INFO, logger=gift_module.logger.name):
        await service.redeem_gift_code_remote(1, "CODE", kingdom_id=1)

    assert "via direct" in caplog.text
    assert "via 3.3.3.3:8080" in caplog.text
    assert "secret" not in caplog.text
    # A 429 says nothing about the proxy itself: it does not count as a failure.
    assert service._benched_until == {}


LIMITED = {"code": 1, "msg": "API rate limit exceeded (429 Too Many Requests).", "err_code": 429, "retry_after": 40.0}


@pytest.mark.asyncio
async def test_a_limited_client_passes_the_request_on_and_rests():
    direct = FakeClient()
    limited = FakeClient("http://u:p@1.1.1.1:80", LIMITED)
    service = pool_service(limited, direct)

    results = [await service.redeem_gift_code_remote(player, "CODE", kingdom_id=1) for player in range(6)]

    # Nobody waits for the limited address, and it is not asked again while it rests.
    assert all(result["success"] for result in results)
    assert (limited.calls, direct.calls) == (1, 6)
    # Its window is over: back in the rotation.
    limited.response = {"code": 0, "msg": "SUCCESS"}
    service._limited_until[limited] = 0
    for player in range(2):
        await service.redeem_gift_code_remote(player, "CODE", kingdom_id=1)
    assert limited.calls == 2


@pytest.mark.asyncio
async def test_when_every_client_is_limited_the_wait_is_for_the_first_one_back():
    first = FakeClient(response=LIMITED)
    second = FakeClient("http://u:p@1.1.1.1:80", {**LIMITED, "retry_after": 15.0})
    service = pool_service(first, second)

    for _ in range(3):
        result = await service.redeem_gift_code_remote(1, "CODE", kingdom_id=1)
        assert result["error_code"] == "429" and is_retryable_result(result)
        assert 14.0 < result["retry_after"] <= 15.0
    # Asked once each: further players learn it without another request.
    assert (first.calls, second.calls) == (1, 1)

    waits = []

    async def wait(player_id, delay):
        waits.append(delay)
        if delay:
            first.response = second.response = {"code": 0, "msg": "SUCCESS"}
            service._limited_until.clear()

    redemption = GiftRedemptionService(service, None)
    redemption.REDEEM_RATE_LIMIT_MAX_DELAY_SECONDS = 0.01
    result = await redemption.redeem_with_retries(1, "1", "CODE", "1", rate_limit_wait=wait)
    assert result["success"] and len(waits) == 2


def test_the_wait_after_a_429_is_the_servers_word_within_one_window():
    assert [rate_limit_seconds(value) for value in ("12", "0", "900", None, "soon")] == [12.0, 1.0, 60.0, 60.0, 60.0]
