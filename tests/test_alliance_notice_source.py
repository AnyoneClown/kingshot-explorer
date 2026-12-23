"""What is left of the old game-data API: alliance notices and the names of their authors."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import httpx
import pytest

from services import alliance_notice_source
from services.alliance_notice_source import AllianceNoticeSource, DataUnavailable


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(alliance_notice_source.asyncio, "sleep", AsyncMock())


def source(handle, *, key: str | None = "key") -> AllianceNoticeSource:
    return AllianceNoticeSource(api_key=key, base_url="https://ks.example", transport=httpx.MockTransport(handle))


@pytest.mark.asyncio
async def test_a_notice_is_read_with_the_key_and_the_kingdom():
    asked: list[httpx.Request] = []

    def handle(request):
        asked.append(request)
        return httpx.Response(200, json={"aid": 7, "notice": "Rally at 20:00"})

    data = source(handle)
    assert (await data.get_alliance_notice(7, 830))["data"]["notice"] == "Rally at 20:00"
    assert str(asked[0].url) == "https://ks.example/v1/alliances/7/notice?kid=830"
    assert asked[0].headers["X-API-Key"] == "key"
    await data.close()


@pytest.mark.asyncio
async def test_without_a_key_nothing_is_asked():
    data = source(lambda request: pytest.fail("asked"), key=None)
    assert not data.configured
    assert (await data.get_alliance_notice(7, 830))["error_code"] == "MISSING_API_KEY"


@pytest.mark.asyncio
async def test_a_gateway_failure_is_tried_again_and_a_missing_alliance_is_not():
    answers = [httpx.Response(503), httpx.ConnectError("away"), httpx.Response(200, json={"aid": 7})]
    count = 0

    def handle(request):
        nonlocal count
        count += 1
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    assert (await source(handle).get_alliance_notice(7, 830))["success"] and count == 3
    answers = [httpx.Response(404, json={"detail": "alliance not found"})]
    missing = await source(handle).get_alliance_notice(8, 830)
    assert (missing["status_code"], missing["error_message"], count) == (404, "alliance not found", 4)


@pytest.mark.asyncio
async def test_authors_are_named_by_uid_and_an_outage_is_not_a_missing_name():
    def handle(request):
        assert json.loads(request.content) == {"uids": [5, 6]}
        return httpx.Response(200, json={"players": [{"uid": 5, "name": "Mila"}, None]})

    assert await source(handle).resolve_players([5, "6", 5, 0]) == {"5": {"uid": 5, "name": "Mila"}}
    assert await source(handle).resolve_players([]) == {}
    with pytest.raises(DataUnavailable, match="HTTP 500"):
        await source(lambda request: httpx.Response(500)).resolve_players([5])
