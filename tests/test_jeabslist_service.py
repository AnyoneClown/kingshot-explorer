"""The client of the Jeabslist API: what it sends, how it reads answers, and how it saves requests.

The API is a fake transport; the clock is a number the tests move."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from services import jeabslist_service
from services.jeabslist_service import (
    BUDGET_KNOWN_SECONDS,
    HEALTH_FRESH_SECONDS,
    LONGEST_PAUSE_SECONDS,
    REFUSAL_KEPT_SECONDS,
    RESERVED_REQUESTS,
    JeabslistService,
    Pace,
)

TOKEN = "secret-token"


class Api:
    """Answers each request with the next of ``answers`` (the last one again and again)."""

    def __init__(self, *answers: httpx.Response | Exception):
        self.answers = list(answers) or [httpx.Response(200, json={})]
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        # A response object belongs to one request.
        return httpx.Response(answer.status_code, headers=answer.headers, content=answer.content)

    @property
    def paths(self) -> list[str]:
        return [str(request.url).removeprefix("https://api.example/api/v1") for request in self.requests]


@pytest.fixture
def clock():
    return SimpleNamespace(value=1000.0)


@pytest.fixture(autouse=True)
def pauses(monkeypatch, clock):
    """Every pause the client takes, without waiting for it."""
    taken: list[float] = []

    async def sleep(seconds):
        taken.append(round(seconds, 3))
        clock.value += seconds

    monkeypatch.setattr(jeabslist_service.asyncio, "sleep", sleep)
    return taken


def service(api: Api, clock, *, token: str | None = TOKEN) -> JeabslistService:
    now = lambda: clock.value  # noqa: E731
    return JeabslistService(
        api_token=token,
        base_url="https://api.example/",
        clock=now,
        pace=Pace(1000, 1000, clock=now),
        transport=httpx.MockTransport(api),
    )


def refusal(status: int, error: str = "no", **headers: str) -> httpx.Response:
    return httpx.Response(status, json={"error": error}, headers=headers)


@pytest.mark.asyncio
async def test_every_read_asks_its_documented_address(clock):
    api = Api()
    data = service(api, clock)
    await data.get_player(1001)
    await data.get_player("1001", cached=True)
    await data.get_hero_gear(1001)
    await data.get_player_history(1001, limit=90)
    await data.get_player_prep(1001)
    await data.get_alliance(77, 830)
    await data.get_kingdom(830)
    await data.get_kingdom_board(20, 830)
    await data.get_kingdom_events(830)
    await data.get_transfer_groups(event=10)
    await data.get_transfer_group(3, event=10)
    await data.get_kvk_matchups(season=24, kid=830)
    await data.get_kvk_record(830)
    await data.get_kvk_prep(830, season=24, day=0)
    await data.get_kvk_forecast(830)
    assert api.paths == [
        "/players/1001",
        "/players/1001?cached=1",
        "/players/1001/hero-gear",
        "/players/1001/history?limit=90",
        "/players/1001/prep",
        "/alliances/77?kid=830",
        "/kingdoms/830",
        "/kingdoms/830/leaderboards/20",
        "/kingdoms/830/events",
        "/transfers/groups?event=10",
        "/transfers/groups/3?event=10",
        "/kvk/matchups?season=24&kid=830",
        "/kingdoms/830/kvk",
        "/kingdoms/830/kvk/prep?season=24&board=0",  # Day 0 is the board of all days: it must be sent.
        "/kingdoms/830/kvk/forecast",
    ]
    sent = api.requests[0]
    assert sent.headers["Authorization"] == f"Bearer {TOKEN}"
    # The API refuses the names HTTP libraries give themselves.
    assert "httpx" not in sent.headers["User-Agent"] and sent.headers["User-Agent"].strip()


@pytest.mark.asyncio
async def test_what_a_person_typed_stays_one_part_of_the_address(clock):
    api = Api()
    await service(api, clock).get_player("1/../../me/trackers?x=1")
    assert api.requests[0].url.raw_path == b"/api/v1/players/1%2F..%2F..%2Fme%2Ftrackers%3Fx%3D1"


@pytest.mark.asyncio
async def test_without_a_token_nothing_is_asked(clock):
    api = Api()
    data = service(api, clock, token=None)
    result = await data.get_player(1)
    assert not data.configured and result["error_code"] == "MISSING_API_KEY" and api.requests == []
    assert (await data.get_health())["error_code"] == "MISSING_API_KEY"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (refusal(400), "BAD_REQUEST"),
        (refusal(401), "AUTH_ERROR"),
        (refusal(402, "premium_required"), "PREMIUM_REQUIRED"),
        (httpx.Response(403, text="error code: 1010"), "FORBIDDEN"),
        (refusal(404, "not_found"), "NOT_FOUND"),
        (httpx.Response(200, text="<html>"), "BAD_ANSWER"),
        (refusal(418), "HTTP_ERROR"),
    ],
)
async def test_a_refusal_is_told_at_once_with_its_own_code(clock, answer, code):
    api = Api(answer)
    result = await service(api, clock).get_player(1)
    assert (result["success"], result["error_code"], result["status_code"]) == (False, code, answer.status_code)
    assert result["error_message"] and TOKEN not in str(result)
    assert len(api.requests) == 1


@pytest.mark.asyncio
async def test_an_outage_is_tried_three_times(clock, pauses):
    api = Api(refusal(502), httpx.ConnectError("away"), httpx.Response(200, json={"id": "1"}))
    assert (await service(api, clock).get_player(1))["data"] == {"id": "1"}
    assert pauses == [0.8, 1.6]

    for answer, code in ((refusal(500), "GATEWAY_ERROR"), (httpx.ReadTimeout("slow"), "NETWORK_ERROR")):
        away = Api(answer)
        assert (await service(away, clock).get_player(1))["error_code"] == code
        assert len(away.requests) == 3


@pytest.mark.asyncio
async def test_a_short_pause_is_waited_out_and_a_long_one_stops_all_requests(clock, pauses):
    api = Api(refusal(429, **{"Retry-After": "2"}), httpx.Response(200, json={}))
    assert (await service(api, clock).get_player(1))["success"] and pauses == [2.0]

    api = Api(refusal(429, **{"Retry-After": "45"}), httpx.Response(200, json={}))
    data = service(api, clock)
    assert (await data.get_player(1))["error_code"] == "RATE_LIMITED"
    assert (await data.get_player(2))["error_code"] == "RATE_LIMITED" and len(api.requests) == 1
    assert not data.has_spare_budget()
    clock.value += 46
    assert (await data.get_player(2))["success"] and data.has_spare_budget()


@pytest.mark.asyncio
async def test_a_used_up_day_has_its_own_code_and_is_looked_at_again_every_half_hour(clock):
    used_up = refusal(429, **{"Retry-After": "40000", "X-RateLimit-Remaining-Day": "0"})
    api = Api(used_up, httpx.Response(200, json={}, headers={"X-RateLimit-Remaining-Day": "7999"}))
    data = service(api, clock)
    assert (await data.get_player(1))["error_code"] == "DAILY_LIMIT"
    assert (await data.get_health())["error_code"] == "DAILY_LIMIT" and len(api.requests) == 1
    clock.value += LONGEST_PAUSE_SECONDS + 1
    assert (await data.get_player(1))["success"] and data.has_spare_budget()


@pytest.mark.asyncio
async def test_a_used_up_day_is_said_at_once_even_when_the_last_answer_was_good(clock):
    used_up = refusal(429, **{"Retry-After": "40000", "X-RateLimit-Remaining-Day": "0"})
    data = service(Api(httpx.Response(200, json={}), used_up), clock)
    await data.get_player(1)
    await data.get_player(2)
    assert (await data.get_health())["error_code"] == "DAILY_LIMIT"

    # A pause of a minute is no news about the API.
    data = service(Api(httpx.Response(200, json={}), refusal(429, **{"Retry-After": "45"})), clock)
    await data.get_player(1)
    await data.get_player(2)
    assert (await data.get_health())["success"]


@pytest.mark.asyncio
async def test_callers_in_the_line_leave_when_the_api_asks_for_a_pause(clock):
    api = Api(refusal(429, **{"Retry-After": "40000", "X-RateLimit-Remaining-Day": "0"}))
    now = lambda: clock.value  # noqa: E731
    data = JeabslistService(
        api_token=TOKEN, clock=now, pace=Pace(1, 1000, clock=now), transport=httpx.MockTransport(api)
    )
    began = clock.value
    answers = await asyncio.gather(*(data.get_player(number) for number in range(60)))
    assert {answer["error_code"] for answer in answers} == {"DAILY_LIMIT"}
    assert len(api.requests) < 4 and clock.value - began < 4


@pytest.mark.asyncio
async def test_a_long_list_takes_its_own_slower_line_and_leaves_room_for_commands(clock):
    api = Api()
    now = lambda: clock.value  # noqa: E731
    data = JeabslistService(
        api_token=TOKEN, clock=now, transport=httpx.MockTransport(api),
        pace=Pace(5, 50, clock=now), bulk_pace=Pace(5, 25, clock=now),
    )
    began = clock.value
    for number in range(25):
        await data.get_player(number, bulk=True)
    for number in range(20):
        await data.get_player(number)
    assert clock.value - began < 10
    await data.get_player(26, bulk=True)
    assert clock.value - began >= 60


@pytest.mark.asyncio
async def test_a_404_page_of_a_proxy_is_an_outage_and_not_an_unknown_player(clock):
    data = service(Api(httpx.Response(404, text="<html>404 page not found</html>")), clock)
    answer = await data.get_player(1)
    assert (answer["error_code"], answer["status_code"]) == ("BAD_ANSWER", None)
    # It does not count as a sign that the API works.
    assert (await data.get_health())["error_code"] == "BAD_ANSWER"


@pytest.mark.asyncio
async def test_a_broken_body_is_an_outage_and_an_impossible_token_is_not_sent(clock, caplog):
    api = Api(httpx.DecodingError("incorrect header check"))
    assert (await service(api, clock).get_player(1))["error_code"] == "NETWORK_ERROR" and len(api.requests) == 3

    api = Api()
    data = service(api, clock, token="секрет")
    assert (await data.get_player(1))["error_code"] == "MISSING_API_KEY" and not data.configured
    assert not api.requests and "секрет" not in caplog.text


@pytest.mark.asyncio
async def test_background_work_leaves_the_last_requests_of_a_day_and_starts_again_by_itself(clock):
    api = Api(httpx.Response(200, json={}, headers={"X-RateLimit-Remaining-Day": str(RESERVED_REQUESTS)}))
    data = service(api, clock)
    assert data.has_spare_budget()  # Nothing is known yet.
    await data.get_player(1)
    assert not data.has_spare_budget()
    # A process that only does background work gets no newer count, so an old one is dropped.
    clock.value += BUDGET_KNOWN_SECONDS + 1
    assert data.has_spare_budget()


@pytest.mark.asyncio
async def test_health_spends_a_request_only_when_nothing_answered_lately(clock):
    api = Api(httpx.Response(200, json={}))
    data = service(api, clock)
    assert (await data.get_health())["success"] and len(api.requests) == 1
    clock.value += HEALTH_FRESH_SECONDS - 1
    assert (await data.get_health())["success"] and len(api.requests) == 1
    clock.value += 2
    assert (await data.get_health())["success"] and len(api.requests) == 2

    # An unknown player is an answer too; an outage makes the next check ask.
    api.answers = [refusal(404)]
    clock.value += HEALTH_FRESH_SECONDS
    await data.get_player(1)
    assert (await data.get_health())["success"] and len(api.requests) == 3
    api.answers = [refusal(503)]
    await data.get_player(1)
    assert (await data.get_health())["error_code"] == "GATEWAY_ERROR"


@pytest.mark.asyncio
async def test_a_lapsed_plan_is_not_hidden_by_the_addresses_it_still_covers(clock):
    def answer(request: httpx.Request) -> httpx.Response:
        premium = "leaderboards" in request.url.path and not paid.value
        return refusal(402, "premium_required") if premium else httpx.Response(200, json={})

    paid = SimpleNamespace(value=False)
    data = JeabslistService(
        api_token=TOKEN, clock=lambda: clock.value, pace=Pace(1000, 1000), transport=httpx.MockTransport(answer)
    )
    await data.get_kingdom_board(20, 830)
    assert (await data.get_player(1))["success"]
    assert (await data.get_health())["error_code"] == "PREMIUM_REQUIRED" and not data.has_spare_budget()
    # Lookups of players are still paid for: a ranking nobody may read does not stop them.
    assert data.has_spare_budget("/players") and not data.has_spare_budget("/kingdoms/1/leaderboards/3")

    paid.value = True
    await data.get_kingdom_board(4, 777)  # Another ranking of another kingdom is the same address.
    assert (await data.get_health())["success"] and data.has_spare_budget()

    paid.value = False
    await data.get_kingdom_board(20, 830)
    clock.value += REFUSAL_KEPT_SECONDS + 1
    assert (await data.get_health())["success"]


@pytest.mark.asyncio
async def test_a_refused_token_is_forgotten_after_any_answer(clock):
    api = Api(refusal(401), httpx.Response(200, json={}))
    data = service(api, clock)
    await data.get_player(1)
    assert (await data.get_health())["error_code"] == "AUTH_ERROR"
    await data.get_kingdom(830)
    assert (await data.get_health())["success"]


@pytest.mark.asyncio
async def test_ranked_alliances_come_in_order_and_an_unread_one_keeps_its_number(clock):
    listed = [
        {"id": 11, "abbr": "KOR", "name": "Serendipity", "power": 900, "member_count": 99},
        {"id": 12, "abbr": "", "name": " ", "power": 800, "member_count": 0},
        {"id": 0, "abbr": "BAD"},
        "junk",
        {"id": 13, "abbr": "kor", "name": "Other", "power": 700, "member_count": 5},
    ]
    result = await service(Api(httpx.Response(200, json={"alliances": listed})), clock).get_ranked_alliances(830)
    assert result["data"]["alliances"] == [
        {"aid": 11, "abbr": "KOR", "name": "Serendipity", "power": 900, "rank": 1, "member_count": 99},
        {"aid": 12, "abbr": None, "name": None, "power": 800, "rank": 2, "member_count": None},
        {"aid": 13, "abbr": "kor", "name": "Other", "power": 700, "rank": 3, "member_count": 5},
    ]
    broken = await service(Api(httpx.Response(200, json=[])), clock).get_ranked_alliances(830)
    assert broken["error_code"] == "BAD_ANSWER"
    missing = await service(Api(refusal(404)), clock).get_ranked_alliances(99999)
    assert missing["error_code"] == "NOT_FOUND"


@pytest.mark.asyncio
async def test_the_pace_holds_both_the_second_and_the_minute(clock, pauses):
    pace = Pace(2, 3, clock=lambda: clock.value)
    for _ in range(4):
        await pace.wait()
    # The third waits for the second to pass, the fourth for the minute.
    assert pauses == [1.0, 59.0]


@pytest.mark.asyncio
async def test_a_refused_token_stops_background_work_at_every_address(clock):
    data = service(Api(refusal(401, "unauthorized")), clock)
    await data.get_kingdom(830)
    assert not data.has_spare_budget("/players")


@pytest.mark.asyncio
async def test_a_profile_can_be_asked_for_as_it_is_in_the_game_now(clock):
    api = Api(httpx.Response(200, json={}), httpx.Response(200, json={}))
    data = service(api, clock)
    await data.get_player(1, refresh=True)
    await data.get_player(1)
    assert [dict(request.url.params) for request in api.requests] == [{"refresh": "1"}, {}]
