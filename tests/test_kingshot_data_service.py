from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from services.kingshot_data_service import DataUnavailable, KingshotDataService


@pytest.mark.asyncio
async def test_health_check_does_not_require_api_key():
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"status": "ok", "connected": True})

    service = KingshotDataService(api_key=None, base_url="https://ks.example")
    service._client = httpx.AsyncClient(
        base_url="https://ks.example",
        headers=service._build_headers(),
        transport=httpx.MockTransport(handle),
    )

    try:
        result = await service.get_health()
    finally:
        await service.close()

    assert result == {
        "success": True,
        "status_code": 200,
        "data": {"status": "ok", "connected": True},
    }
    # The full answer lists every account behind the API: megabytes nobody reads.
    assert requests[0].url.path == "/healthz" and requests[0].url.params["summary"] == "1"
    assert "X-API-Key" not in requests[0].headers
    assert requests[0].content == b""


@pytest.mark.asyncio
async def test_get_ranked_alliances_orders_by_power_and_resolves_tags():
    requests: list[httpx.Request] = []
    board = {
        "type": 1,
        "kid": 830,
        "entries": [
            {"rank": 2, "uid": 2002, "score": 400},
            {"rank": 1, "aid": "1001", "uid": 9999, "score": 500},
            {"rank": 3, "uid": 3003, "score": 300},
            {"rank": 4, "uid": 4004, "score": 200},
            {"rank": 5, "uid": 5005, "score": 100},
            {"rank": 6, "uid": 6006, "score": 50},
            {"rank": 9, "uid": 1001, "score": 10},
            {"rank": 10, "uid": 0, "score": 1},
        ],
    }

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/v1/leaderboards/kingdom/1":
            return httpx.Response(200, json=board)
        if request.url.path == "/v1/alliances/1001":
            return httpx.Response(
                200,
                json={
                    "aid": 1001,
                    "abbr": "TOP",
                    "name": " Top Alliance ",
                    "members": [{"uid": 10, "rank": 2}, {"uid": 11, "rank": 3}],
                },
            )
        if request.url.path == "/v1/alliances/2002":
            return httpx.Response(
                200,
                json={
                    "aid": None,
                    "abbr": None,
                    "members": [{"uid": 20, "rank": 2}, {"uid": 25, "rank": 5}],
                },
            )
        if request.url.path == "/v1/alliances/3003":
            return httpx.Response(
                200,
                json={"aid": 3003, "abbr": "A-3", "members": [{"uid": 30, "rank": 2}]},
            )
        if request.url.path == "/v1/alliances/4004":
            return httpx.Response(503, json={"error": "gateway unavailable"})
        if request.url.path == "/v1/alliances/5005":
            return httpx.Response(
                200,
                json={
                    "aid": 9999,
                    "abbr": "BAD",
                    "members": [{"uid": 56, "rank": 2}, {"uid": 55, "rank": 5}],
                },
            )
        if request.url.path == "/v1/alliances/6006":
            return httpx.Response(
                200,
                json={
                    "aid": 6006,
                    "abbr": "LONG",
                    "members": [
                        {"uid": 61, "rank": 2},
                        {"uid": 62, "rank": 2},
                        {"uid": 63, "rank": 2},
                        {"uid": 65, "rank": 5},
                    ],
                },
            )
        if request.url.path == "/v1/players/25":
            return httpx.Response(
                200,
                json={"alliance": {"aid": "2002", "abbr": "SEC", "name": "Second"}},
            )
        if request.url.path == "/v1/players/30":
            return httpx.Response(
                200,
                json={"alliance": {"aid": 3003, "abbr": "3RD", "name": "Third"}},
            )
        if request.url.path == "/v1/players/55":
            return httpx.Response(
                200,
                json={"alliance": {"aid": 9999, "abbr": "BAD", "name": "Wrong"}},
            )
        if request.url.path == "/v1/players/56":
            return httpx.Response(
                200,
                json={"alliance": {"aid": 5005, "abbr": "FIF", "name": "Fifth"}},
            )
        if request.url.path in {"/v1/players/61", "/v1/players/62", "/v1/players/65"}:
            return httpx.Response(200, json={"alliance": None})
        raise AssertionError(f"Unexpected request: {request.url}")

    service = KingshotDataService(
        api_key="secret",
        base_url="https://ks.example",
        max_retries=1,
    )
    service._client = httpx.AsyncClient(
        base_url="https://ks.example",
        headers=service._build_headers(),
        transport=httpx.MockTransport(handle),
    )

    try:
        result = await service.get_ranked_alliances("830", limit=10)
        exhaustive_result = await service.get_ranked_alliances(
            "830",
            limit=10,
            exhaustive=True,
        )
    finally:
        await service.close()

    expected_full = {
        "success": True,
        "status_code": 200,
        "data": [
            {
                "aid": 1001,
                "power": 500,
                "rank": 1,
                "abbr": "TOP",
                "name": "Top Alliance",
                "member_count": 2,
            },
            {
                "aid": 2002,
                "power": 400,
                "rank": 2,
                "abbr": "SEC",
                "name": "Second",
                "member_count": 2,
            },
            {
                "aid": 3003,
                "power": 300,
                "rank": 3,
                "abbr": "3RD",
                "name": "Third",
                "member_count": 1,
            },
            {
                "aid": 4004,
                "power": 200,
                "rank": 4,
                "abbr": None,
                "name": None,
                "member_count": None,
            },
            {
                "aid": 5005,
                "power": 100,
                "rank": 5,
                "abbr": "FIF",
                "name": "Fifth",
                "member_count": 2,
            },
            {
                "aid": 6006,
                "power": 50,
                "rank": 6,
                "abbr": None,
                "name": None,
                "member_count": 4,
            },
        ],
        "partial": True,
        "resolution_complete": True,
        "candidate_count": 6,
        "resolved_count": 5,
    }
    assert result == {
        **expected_full,
        "data": [
            {
                "aid": row["aid"],
                "power": row["power"],
                "rank": row["rank"],
                "abbr": None,
                "name": None,
                "member_count": None,
            }
            for row in expected_full["data"]
        ],
        "resolution_complete": False,
        "resolved_count": 0,
    }
    assert exhaustive_result == expected_full
    board_request = next(
        request for request in requests if request.url.path == "/v1/leaderboards/kingdom/1"
    )
    assert dict(board_request.url.params) == {
        "kid": "830",
        "limit": "10",
        "resolve": "false",
    }
    assert sum(request.url.path == "/v1/alliances/1001" for request in requests) == 1
    assert {request.url.path for request in requests if request.url.path.startswith("/v1/players/")} == {
        "/v1/players/25",
        "/v1/players/30",
        "/v1/players/55",
        "/v1/players/56",
        "/v1/players/61",
        "/v1/players/62",
        "/v1/players/65",
    }


@pytest.mark.asyncio
async def test_ranked_alliances_keep_fifteen_aids_when_names_and_tags_are_null():
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/leaderboards/kingdom/1":
            return httpx.Response(200, json={"entries": [
                {"rank": index, "uid": 83900000 + index, "score": 1000 - index}
                for index in range(1, 16)
            ]})
        if request.url.path.startswith("/v1/alliances/"):
            return httpx.Response(200, json={
                "aid": None,
                "abbr": None,
                "name": None,
                "members": [{"uid": 30000000, "rank": 5}],
            })
        if request.url.path == "/v1/players/30000000":
            return httpx.Response(200, json={"uid": 30000000, "alliance": None})
        raise AssertionError(request.url.path)

    service = KingshotDataService(api_key="secret", base_url="https://ks.example")
    service._client = httpx.AsyncClient(
        base_url="https://ks.example",
        headers=service._build_headers(),
        transport=httpx.MockTransport(handle),
    )
    try:
        result = await service.get_ranked_alliances(830, limit=15, exhaustive=True)
    finally:
        await service.close()

    assert result["candidate_count"] == len(result["data"]) == 15
    assert [row["aid"] for row in result["data"]] == [83900000 + index for index in range(1, 16)]
    assert all(row["abbr"] is None and row["name"] is None for row in result["data"])
    assert all(row["member_count"] == 1 for row in result["data"])


@pytest.mark.asyncio
async def test_get_ranked_alliances_propagates_leaderboard_failure():
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(401, json={"error": "bad API key"})

    service = KingshotDataService(api_key="secret", base_url="https://ks.example")
    service._client = httpx.AsyncClient(
        base_url="https://ks.example",
        headers=service._build_headers(),
        transport=httpx.MockTransport(handle),
    )

    try:
        result = await service.get_ranked_alliances(830)
    finally:
        await service.close()

    assert result == {
        "success": False,
        "status_code": 401,
        "error_code": "AUTH_ERROR",
        "error_message": "bad API key",
    }
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_get_ranked_alliances_returns_completed_rows_when_one_resolution_blocks():
    class BlockingResolutionService(KingshotDataService):
        _ALLIANCE_RESOLUTION_DEADLINE_SECONDS = 0.01
        _ALLIANCE_BATCH_RETENTION_SECONDS = 0.01

        def __init__(self):
            super().__init__(api_key="secret", base_url="https://ks.example")
            self.board_calls = 0
            self.blocked = asyncio.Event()
            self.blocked_cancelled = asyncio.Event()
            self.release = asyncio.Event()

        async def get_kingdom_board(self, board_type, kid, limit=100, resolve=False):
            assert (board_type, kid, limit, resolve) == (1, 830, 3, False)
            self.board_calls += 1
            return {
                "success": True,
                "status_code": 200,
                "data": {
                    "entries": [
                        {"rank": 3, "uid": 3003, "score": 300},
                        {"rank": 1, "uid": 1001, "score": 500},
                        {"rank": 2, "uid": 2002, "score": 400},
                    ]
                },
            }

        async def _resolve_ranked_alliance(self, candidate, kid):
            if candidate["aid"] == 1001:
                self.blocked.set()
                try:
                    await self.release.wait()
                except asyncio.CancelledError:
                    self.blocked_cancelled.set()
                    raise
            return self._ranked_alliance(
                candidate,
                f"A{candidate['rank']:02d}",
                "Resolved",
                candidate["rank"],
            )

    service = BlockingResolutionService()

    try:
        result = await asyncio.wait_for(service.get_ranked_alliances(830, limit=3), timeout=0.2)

        assert service.blocked.is_set()
        assert not service.blocked_cancelled.is_set()
        assert result == {
            "success": True,
            "status_code": 200,
            "data": [
                {
                    "aid": 1001,
                    "power": 500,
                    "rank": 1,
                    "abbr": None,
                    "name": None,
                    "member_count": None,
                },
                {
                    "aid": 2002,
                    "power": 400,
                    "rank": 2,
                    "abbr": "A02",
                    "name": "Resolved",
                    "member_count": 2,
                },
                {
                    "aid": 3003,
                    "power": 300,
                    "rank": 3,
                    "abbr": "A03",
                    "name": "Resolved",
                    "member_count": 3,
                },
            ],
            "partial": True,
            "resolution_complete": False,
            "candidate_count": 3,
            "resolved_count": 2,
        }

        exhaustive = asyncio.create_task(
            service.get_ranked_alliances(830, limit=3, exhaustive=True)
        )
        await asyncio.sleep(0)
        service.release.set()
        full_result = await asyncio.wait_for(exhaustive, timeout=0.2)
        assert full_result == {
            "success": True,
            "status_code": 200,
            "data": [
                {
                    "aid": 1001,
                    "power": 500,
                    "rank": 1,
                    "abbr": "A01",
                    "name": "Resolved",
                    "member_count": 1,
                },
                *result["data"][1:],
            ],
            "partial": False,
            "resolution_complete": True,
            "candidate_count": 3,
            "resolved_count": 3,
        }
        assert service.board_calls == 1
        assert not service.blocked_cancelled.is_set()
        assert service._ranked_alliance_batches
        await asyncio.sleep(0.03)
        assert service._ranked_alliance_batches == {}
    finally:
        service.release.set()
        await service.close()


@pytest.mark.asyncio
async def test_exhaustive_resolution_finishes_after_per_alliance_lifetime():
    class TimedResolutionService(KingshotDataService):
        _ALLIANCE_RESOLUTION_DEADLINE_SECONDS = 0.005
        _ALLIANCE_RESOLVER_MAX_LIFETIME_SECONDS = 0.02

        def __init__(self):
            super().__init__(api_key="secret", base_url="https://ks.example")
            self.started = asyncio.Event()
            self.cancelled = asyncio.Event()
            self.release = asyncio.Event()

        async def get_kingdom_board(self, board_type, kid, limit=100, resolve=False):
            return {
                "success": True,
                "status_code": 200,
                "data": {"entries": [{"rank": 1, "uid": 1001, "score": 500}]},
            }

        async def _resolve_ranked_alliance(self, candidate, kid):
            self.started.set()
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled.set()
                raise

    service = TimedResolutionService()

    try:
        partial = await service.get_ranked_alliances(830, limit=1)
        assert partial["resolution_complete"] is False

        exhaustive = await asyncio.wait_for(
            service.get_ranked_alliances(830, limit=1, exhaustive=True),
            timeout=0.2,
        )
        assert service.started.is_set()
        assert service.cancelled.is_set()
        assert exhaustive == {
            "success": True,
            "status_code": 200,
            "data": [{
                "aid": 1001,
                "power": 500,
                "rank": 1,
                "abbr": None,
                "name": None,
                "member_count": None,
            }],
            "partial": True,
            "resolution_complete": True,
            "candidate_count": 1,
            "resolved_count": 0,
        }
    finally:
        service.release.set()
        await service.close()


@pytest.mark.asyncio
async def test_close_cancels_and_drains_retained_alliance_resolutions():
    class NeverResolvingService(KingshotDataService):
        _ALLIANCE_RESOLUTION_DEADLINE_SECONDS = 0.01

        def __init__(self):
            super().__init__(api_key="secret", base_url="https://ks.example")
            self.started = asyncio.Event()
            self.cancelled = asyncio.Event()
            self.release = asyncio.Event()

        async def get_kingdom_board(self, board_type, kid, limit=100, resolve=False):
            return {
                "success": True,
                "status_code": 200,
                "data": {"entries": [{"rank": 1, "uid": 1001, "score": 500}]},
            }

        async def _resolve_ranked_alliance(self, candidate, kid):
            self.started.set()
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled.set()
                raise

    service = NeverResolvingService()

    result = await service.get_ranked_alliances(830, limit=1)
    assert service.started.is_set()
    assert result["partial"] is True
    assert result["resolution_complete"] is False

    await asyncio.wait_for(service.close(), timeout=0.2)

    assert service.cancelled.is_set()
    assert service._ranked_alliance_batches == {}


def _castle_service(handle) -> KingshotDataService:
    service = KingshotDataService(api_key="secret", base_url="https://ks.example", max_retries=1)
    service._client = httpx.AsyncClient(
        base_url="https://ks.example",
        headers=service._build_headers(),
        transport=httpx.MockTransport(handle),
    )
    return service


@pytest.mark.asyncio
async def test_castle_kings_and_reigns_use_documented_paths_and_params():
    requests: list[httpx.Request] = []
    castle = {"kid": 555, "owner_kid": 555, "foreign_owner": False, "king": {"uid": 1, "name": "King"}}

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/castle"):
            return httpx.Response(200, json=castle)
        return httpx.Response(200, json={"count": 0, "history": [], "kings": []})

    service = _castle_service(handle)
    try:
        castle_result = await service.get_kingdom_castle(555, kvk=True, resolve=True)
        snapshot = await service.get_kingdom_castle("556", history=False, aid=56400075)
        kings = await service.get_kingdom_kings(555, resolve=True)
        home_reigns = await service.get_player_reigns(21473081)
        hall_reigns = await service.get_player_reigns(21473081, kid=555)
    finally:
        await service.close()

    assert castle_result == {"success": True, "status_code": 200, "data": castle}
    assert all(result["success"] for result in (snapshot, kings, home_reigns, hall_reigns))
    calls = [(request.url.path, dict(request.url.params)) for request in requests]
    assert calls == [
        ("/v1/kingdoms/555/castle", {"history": "true", "kvk": "true", "resolve": "true"}),
        ("/v1/kingdoms/556/castle", {"history": "false", "kvk": "false", "resolve": "false", "aid": "56400075"}),
        ("/v1/kingdoms/555/kings", {"resolve": "true"}),
        ("/v1/players/21473081/reigns", {"resolve": "false"}),
        ("/v1/players/21473081/reigns", {"resolve": "false", "kid": "555"}),
    ]
    assert all(request.headers["X-API-Key"] == "secret" for request in requests)


@pytest.mark.asyncio
async def test_castle_errors_use_standard_envelope_and_require_key():
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, json={"detail": "gateway error"})

    service = _castle_service(handle)
    try:
        failed = await service.get_kingdom_castle(555)
    finally:
        await service.close()

    assert failed["success"] is False
    assert failed["status_code"] == 502 and failed["error_code"] == "GATEWAY_ERROR"

    keyless = KingshotDataService(api_key=None, base_url="https://ks.example")
    assert (await keyless.get_kingdom_kings(555))["error_code"] == "MISSING_API_KEY"
    assert (await keyless.get_player_reigns(1))["error_code"] == "MISSING_API_KEY"
    await keyless.close()


def test_alliance_full_uses_long_timeout_and_is_not_retried_on_timeout():
    import httpx

    from services.kingshot_data_service import KingshotDataService

    calls = []

    class TimeoutClient:
        is_closed = False

        async def request(self, **kwargs):
            calls.append(kwargs)
            raise httpx.ReadTimeout("slow")

        async def aclose(self):
            pass

    service = KingshotDataService(api_key="key", base_url="https://example.test")
    service._client = TimeoutClient()

    async def no_wait():
        return service._client

    service.ensure_client = no_wait
    result = asyncio.run(service.get_alliance_full(1, 2))

    assert result["success"] is False
    assert len(calls) == 1
    assert calls[0]["timeout"] == KingshotDataService.FULL_ROSTER_TIMEOUT_SECONDS


def client_with(handle) -> KingshotDataService:
    service = KingshotDataService(api_key="key", base_url="https://ks.example")
    service._client = httpx.AsyncClient(
        base_url="https://ks.example",
        headers=service._build_headers(),
        transport=httpx.MockTransport(handle),
    )
    return service


@pytest.mark.asyncio
async def test_get_alliance_identity_takes_one_request():
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.url.path}?{request.url.query.decode()}")
        aid = int(request.url.path.split("/")[3])
        if aid == 83900004:
            return httpx.Response(200, json={"aid": aid, "kid": 830, "abbr": "KOR", "name": " Serendipity ", "notice": ""})
        if aid == 83900005:
            return httpx.Response(200, json={"aid": aid, "abbr": None, "name": None})
        if aid == 83900006:
            return httpx.Response(401, json={"detail": "bad key"})
        return httpx.Response(404, json={"detail": f"no alliance {aid} in kingdom 830"})

    service = client_with(handle)
    try:
        found = await service.get_alliance_identity("83900004", 830)
        unnamed = await service.get_alliance_identity(83900005, 830)
        missing = await service.get_alliance_identity(83900999, 830)
        invalid = await service.get_alliance_identity("abc", 830)
        with pytest.raises(DataUnavailable):
            await service.get_alliance_identity(83900006, 830)
    finally:
        await service.close()

    assert found == {"aid": 83900004, "abbr": "KOR", "name": "Serendipity"}
    assert unnamed is None and missing is None and invalid is None
    assert seen[0] == "/v1/alliances/83900004/notice?kid=830" and len(seen) == 4


@pytest.mark.asyncio
async def test_resolve_players_asks_for_fifty_at_a_time_and_keeps_what_it_could_read():
    pages: list[list[int]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        assert (request.method, request.url.path) == ("POST", "/v1/players/resolve")
        uids = json.loads(request.content)["uids"]
        pages.append(uids)
        if 51 in uids:
            # A refusal of the game is an answer without players, not a verdict on them.
            return httpx.Response(200, json={"requested": len(uids), "players": [], "error": "refused", "code": 7})
        # The game does not know player 2.
        return httpx.Response(200, json={"players": [{"uid": uid, "name": f"P{uid}"} for uid in uids if uid != 2]})

    service = client_with(handle)
    try:
        found = await service.resolve_players([str(uid) for uid in range(1, 121)] + ["1", "abc", None])
        with pytest.raises(DataUnavailable, match="refused"):
            await service.resolve_players([51])
        nobody = await service.resolve_players(["abc"])
    finally:
        await service.close()

    assert [len(page) for page in pages] == [50, 50, 20, 1]
    assert len(found) == 69 and found["1"]["name"] == "P1" and "2" not in found and "60" not in found
    assert nobody == {}


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"error": "not found"}, "not found"),
        ({"detail": "version_freeze_active: version freeze active"}, "version_freeze_active: version freeze active"),
        ({"detail": [{"loc": ["query"], "msg": "bad"}]}, "HTTP 503"),
        ({"raw": "<html>"}, "HTTP 503"),
    ],
)
def test_the_reason_of_a_failure_is_the_apis_own_words(payload, message):
    assert KingshotDataService._extract_error(payload, 503) == message
