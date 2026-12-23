"""The next KvK before its draw: what is read, how long it is kept, and when there is nothing to show."""

import asyncio
from datetime import datetime, timedelta, UTC

import pytest

from services.kvk_forecast_service import KvkForecastService, parse_forecast

# Between two KvKs, as on 2026-12-23: the draw on the 27th, the battle on 2 January at 10:00.
NOW = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)
DRAW, BATTLE = 1798329600, 1798884000


def candidate(kid, likelihood=0.01):
    return {"kid": kid, "likelihood": likelihood, "in_bracket": True, "mystic_rank": 189, "muscle_ratio": 0.98,
            "battle_expected": 0.63, "prep_expected": 0.61, "rated": True, "mystic_top5": 14542}


def answer(**changes):
    """``/kingdoms/830/kvk/forecast`` as it was live, with the first seven of its 25 candidates."""
    data = {
        "ready": True, "reason": "", "kid": 830, "calendar": "pairings", "season": 25,
        "next_battle_at": BATTLE, "draw_expected_at": DRAW, "days_until_draw": 4, "built_at": 1798057434,
        "group": {"id": 12, "min": 588, "max": 1086, "kingdoms": 499, "confidence": 1},
        "bracket": {"min": 588, "max": 927, "kingdoms": 340, "confidence": 0.97, "kind": "fine"},
        "excluded": [{"kid": 914, "cycle_ts": 1796464800, "outcome": "defended"}],
        "self": {"kid": 830, "mystic_rank": 175, "ranked": 340, "rated": True},
        "candidates": [candidate(kid) for kid in (621, 699, 835, 673, 751, 842, 916)],
        "bye_chance": 0, "candidates_total": 495, "shown": 25, "model": {"top10_hit_rate": 0.4},
    }
    data.update(changes)
    return {"success": True, "status_code": 200, "data": data}


# After the draw the API names the opponent; the dates are then those of the drawn season.
DRAWN = answer(ready=False, reason="drawn", opponent_kid=699, candidates=[])


def failure(status, code):
    return {"success": False, "status_code": status, "error_code": code, "error_message": "x"}


class Api:
    def __init__(self, result=None):
        self.result, self.calls = result or answer(), []

    async def get_kvk_forecast(self, kid):
        self.calls.append(kid)
        await asyncio.sleep(0)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def service(result=None):
    api, clock = Api(result), Clock()
    return KvkForecastService(api, clock=clock), api, clock


@pytest.mark.asyncio
async def test_the_dates_the_range_and_the_five_closest_kingdoms():
    forecasts, _, _ = service()
    forecast = await forecasts.next_kvk(830)
    assert forecast.draw_at == datetime(2026, 12, 27, tzinfo=UTC)
    # The preparation is not in the answer: it is five days and ten hours before the battle.
    assert forecast.prep_start == datetime(2026, 12, 28, tzinfo=UTC)
    assert forecast.battle_at == datetime(2027, 1, 2, 10, tzinfo=UTC)
    assert (forecast.lowest, forecast.highest) == (588, 927)
    assert forecast.closest == (621, 699, 835, 673, 751)


def test_without_a_bracket_the_range_is_the_whole_group_and_names_only_kingdoms_inside_it():
    candidates = [candidate(1200), {"likelihood": 0.02}, "x", candidate(830), candidate(1000), candidate(1000)]
    forecast = parse_forecast(830, answer(bracket=None, candidates=candidates)["data"])
    assert (forecast.lowest, forecast.highest) == (588, 1086) and forecast.closest == (1000,)
    # The candidates are an extra, the range and the dates are not.
    assert parse_forecast(830, answer(candidates=None)["data"]).closest == ()
    for broken in ({"bracket": None, "group": None}, {"draw_expected_at": 0}, {"next_battle_at": None},
                   {"draw_expected_at": BATTLE + 1}):
        assert parse_forecast(830, answer(**broken)["data"]) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [
    DRAWN,
    answer(ready=False, reason="settling", settling="results"),
    failure(404, "NOT_FOUND"),
])
async def test_no_forecast_is_an_answer_too_and_is_kept_as_long(result):
    forecasts, api, clock = service(result)
    assert await forecasts.next_kvk(830) is None
    clock.now += timedelta(hours=5, minutes=59)
    assert await forecasts.next_kvk(830) is None and api.calls == [830]
    clock.now += timedelta(minutes=2)
    await forecasts.next_kvk(830)
    assert api.calls == [830, 830]


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [
    failure(429, "DAILY_LIMIT"), failure(402, "PREMIUM_REQUIRED"), failure(None, "NETWORK_ERROR"),
    failure(200, "BAD_ANSWER"), {"success": True, "status_code": 200, "data": []}, RuntimeError("boom"),
])
async def test_a_failure_shows_nothing_and_is_tried_again_after_five_minutes(result):
    forecasts, api, clock = service(result)
    assert await forecasts.next_kvk(830) is None
    clock.now += timedelta(minutes=4)
    await forecasts.next_kvk(830)
    assert len(api.calls) == 1
    api.result = answer()
    clock.now += timedelta(minutes=2)
    assert (await forecasts.next_kvk(830)).closest[0] == 621


@pytest.mark.asyncio
async def test_a_kept_forecast_ends_with_the_draw():
    forecasts, api, clock = service()
    clock.now = datetime(2026, 12, 26, 22, 0, tzinfo=UTC)
    assert await forecasts.next_kvk(830) is not None
    clock.now += timedelta(hours=2)
    assert await forecasts.next_kvk(830) is None and len(api.calls) == 1


@pytest.mark.asyncio
async def test_everybody_asking_at_once_shares_one_read():
    forecasts, api, _ = service()
    answers = await asyncio.gather(*(forecasts.next_kvk(830) for _ in range(5)))
    assert api.calls == [830] and len(set(answers)) == 1


@pytest.mark.asyncio
async def test_a_slow_read_is_not_waited_for_and_serves_the_next_one():
    forecasts, api, _ = service()
    go_on = asyncio.Event()

    async def slow(kid):
        api.calls.append(kid)
        await go_on.wait()
        return answer()

    api.get_kvk_forecast = slow
    assert await forecasts.next_kvk(830, wait=0.01) is None
    go_on.set()
    assert await forecasts.next_kvk(830) is not None
    assert api.calls == [830]


@pytest.mark.asyncio
async def test_only_so_many_kingdoms_are_kept():
    forecasts, api, _ = service()
    forecasts.CACHE_SIZE = 3
    for kingdom in (1, 2, 3, 4):
        await forecasts.next_kvk(kingdom)
    assert list(forecasts._kept) == [2, 3, 4]
    await forecasts.next_kvk(1)
    assert api.calls == [1, 2, 3, 4, 1] and KvkForecastService.CACHE_SIZE == 256


@pytest.mark.asyncio
async def test_without_a_data_service_there_is_no_forecast():
    assert await KvkForecastService(None).next_kvk(830) is None
