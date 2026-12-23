"""A player's power and kills over time and their KvK preparations, from Jeabslist's answers."""

import asyncio
import json
from datetime import date, datetime, timedelta, UTC

import pytest

from services.game_snapshots import key_for, player_history_key, player_history_payload, request_for, ttl_of
from services.player_history_service import (
    EMPTY,
    UNAVAILABLE,
    Change,
    PlayerHistoryService,
    Preparation,
    change,
)

NOW = datetime(2026, 12, 23, 20, 5, tzinfo=UTC)
CHII = "125276803"
NOT_FOUND = {"success": False, "status_code": 404, "error_code": "NOT_FOUND", "error_message": "not_found"}
DOWN = {"success": False, "status_code": 502, "error_code": "GATEWAY_ERROR", "error_message": "HTTP 502"}


def ok(data):
    return {"success": True, "status_code": 200, "data": data}


def row(days_ago, **numbers):
    """A stored reading as ``/players/{id}/history`` gives it; what it did not record is left out."""
    at = NOW - timedelta(days=days_ago)
    return {
        "recorded_at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "name": "Chii", "avatar_url": "", "kingdom": 830,
        "town_hall_level": 70, "alliance": {"id": 83900004, "abbr": "KOR", "name": "Serendipity"}, **numbers,
    }


def history(*rows):
    return ok({"player_id": CHII, "limit": 250, "offset": 0, "total": len(rows), "has_more": False, "history": [*rows]})


def season(number, **more):
    """A season of ``/players/{id}/prep``, with what it says about the person."""
    return {
        "season": number, "final": True, "kid": 830, "opp_kid": 782, "perf": 97.9, "tier": "diamond", "impact": 1,
        "saver": 0.978, "weight": 0.894, "showed": 1, "missed": False, "share": 0.562, "days": 5, "days_captured": 5,
        "side": [{"event_id": 2400014, "name": "Officer Project", "rank": 61, "deduction": 0.45}],
        "side_penalty": 0.45, "kingdom_rows": 100, **more,
    }


def score(number, updated_at, *, day=0, points=1):
    return {"season": number, "kid": 830, "opponent_kid": 782, "rtype": day or 11, "day": day, "rank": 4,
            "score": points, "updated_at": updated_at, "fetched_at": updated_at + 60}


def prep(seasons=(), scores=()):
    return ok({
        "player_id": CHII, "rating": {"rating": 88.7, "tier": "diamond", "badges": ["above_weight"], "missed": 0},
        "seasons": [*seasons], "side_rules": [{"event_id": 2400014, "name": "Officer Project", "materials": ["x"]}],
        "scores": [*scores],
    })


class Data:
    """``JeabslistService``: two answers, and what it was asked."""

    def __init__(self, stored=NOT_FOUND, preparations=NOT_FOUND, *, spare=True):
        self.stored, self.preparations, self.spare = stored, preparations, spare
        self.asked = []

    def has_spare_budget(self):
        return self.spare

    async def get_player_history(self, player_id, *, limit=100):
        self.asked.append(("history", player_id))
        await asyncio.sleep(0)
        if isinstance(self.stored, Exception):
            raise self.stored
        return self.stored

    async def get_player_prep(self, player_id):
        self.asked.append(("prep", player_id))
        return self.preparations


def service(data, **more):
    return PlayerHistoryService(data, clock=lambda: NOW, **more)


@pytest.mark.asyncio
async def test_readings_keep_their_own_times_and_what_is_missing_is_unknown():
    data = Data(history(
        row(0.5, power=821_099_488, kills=157_383_615, transfer_score=2_815_509),
        row(6, power=816_000_000, kills=0),
        row(58, power=790_000_000),
        row(70),  # neither number: nothing to draw
        row(91, power=700_000_000, kills=120_000_000),
    ))
    found = await service(data).get_history(CHII)

    assert data.asked == [("history", CHII), ("prep", CHII)]
    assert (found.since, found.until, found.error) == (NOW - timedelta(days=90), NOW, "")
    assert [((NOW - reading.at).total_seconds() / 86400, reading.power, reading.kills) for reading in found.readings] == [
        (58, 790_000_000, None), (6, 816_000_000, None), (0.5, 821_099_488, 157_383_615),
    ]
    assert found.power_change is None and found.kills_change is None and found.preparations == []


def values(*pairs):
    return [(NOW - timedelta(days=days), value) for days, value in pairs]


def test_a_change_is_told_with_the_days_it_took():
    assert change(values((61, 700), (33, 780), (26, 790), (1, 800))) == Change(by=20, days=32)
    assert change(values((30, 800), (0, 800))) == Change(by=0, days=30)
    assert change(values((31, 800), (0, 770))) == Change(by=-30, days=31)
    # A day, a week or two months are not a month, and one reading is no change.
    assert change(values((7, 700), (1, 800))) is None
    assert change(values((62, 700), (1, 800))) is None
    assert change(values((1, 800))) is None and change([]) is None


def test_a_day_of_low_power_is_neither_the_start_nor_the_end_of_a_change():
    # The live player: 819.2M, then 649.9M for one day, then 791.7M.
    dip = values((32, 819), (30, 650), (29, 792), (1, 821), (0, 822))
    assert change(dip) == Change(by=822 - 792, days=29)
    assert change(values((30, 790), (2, 819), (1, 820), (0, 650))) is None
    # Troops that stayed lost are a change.
    assert change(values((30, 790), (3, 819), (2, 650), (1, 651), (0, 652))) == Change(by=652 - 790, days=30)


@pytest.mark.asyncio
async def test_preparations_are_facts_and_a_season_not_all_captured_is_a_lower_bound():
    data = Data(history(), prep(
        [
            season(24, opp_kid=914, points=6_243_680, partial=True, weight=None, saver=None),
            season(23, points=74_268_594, kingdom_rank=1),
            season(22, missed=True, points=None),
            season(21, kid=650, opp_kid=748, points=46_813_560, kingdom_rank=4, limited=True),
        ],
        [
            score(24, 1796200000, day=2),
            score(23, 1793700000, day=1), score(23, 1794044163),  # Saturday 7 November, 09:36
            score(21, 1789120790),  # Friday 11 September
        ],
    ))
    found = await service(data).get_history(CHII)

    assert found.error == "" and found.readings == []
    assert found.preparations == [
        Preparation(24, 6_243_680, at_least=True, kingdom=830, opponent=914, battle_day=date(2026, 12, 5)),
        Preparation(23, 74_268_594, kingdom=830, rank=1, opponent=782, battle_day=date(2026, 11, 7)),
        Preparation(21, 46_813_560, at_least=True, kingdom=650, rank=4, opponent=748, battle_day=date(2026, 9, 12)),
    ]


@pytest.mark.asyncio
async def test_a_preparation_still_running_has_no_place_yet():
    data = Data(history(), prep([season(25, final=False, points=9_000_000, kingdom_rank=3)]))
    [running] = (await service(data).get_history(CHII)).preparations
    assert (running.at_least, running.rank, running.battle_day) == (True, None, None)


@pytest.mark.asyncio
async def test_the_copy_for_the_site_judges_nobody():
    data = Data(
        history(row(31, power=800_000_000, kills=150_000_000), row(1, power=821_000_000, kills=157_000_000)),
        prep([season(23, points=74_268_594, kingdom_rank=1)], [score(23, 1794044163)]),
    )
    payload = player_history_payload(await service(data).get_history(CHII))
    assert payload == {
        "since": "2026-09-24T20:05:00+00:00", "until": "2026-12-23T20:05:00+00:00",
        "readings": [
            {"at": "2026-11-22T20:05:00+00:00", "power": 800_000_000, "kills": 150_000_000},
            {"at": "2026-12-22T20:05:00+00:00", "power": 821_000_000, "kills": 157_000_000},
        ],
        "powerChange": {"by": 21_000_000, "days": 30}, "killsChange": {"by": 7_000_000, "days": 30},
        "preparations": [
            {"season": 23, "battleDay": "2026-11-07", "kingdom": 830, "opponent": 782, "points": 74_268_594,
             "atLeast": False, "rank": 1},
        ],
    }
    json.dumps(payload)


@pytest.mark.asyncio
async def test_nothing_stored_is_an_answer_and_is_not_asked_for_again():
    now = [0.0]
    for data in (Data(), Data(history(), prep()), Data(history(row(120, power=5)), NOT_FOUND)):
        reader = service(data, monotonic=lambda: now[0])
        assert (await reader.get_history(CHII)).error == EMPTY
        assert (await reader.get_history(CHII)).error == EMPTY
        assert len(data.asked) == 2
        now[0] += 3601
        await reader.get_history(CHII)
        assert len(data.asked) == 4


@pytest.mark.parametrize(
    "stored, preparations",
    [
        (DOWN, NOT_FOUND),
        (history(row(1, power=5)), DOWN),
        (ok({"history": None}), prep()),
        (ok([]), prep()),
        (RuntimeError("closed"), prep()),
    ],
)
@pytest.mark.asyncio
async def test_a_part_that_could_not_be_read_is_not_taken_for_nothing_stored(stored, preparations):
    data = Data(stored, preparations)
    reader = service(data)
    assert (await reader.get_history(CHII)).error == UNAVAILABLE
    # The next try asks again.
    data.stored, data.preparations = history(row(1, power=5)), NOT_FOUND
    found = await reader.get_history(CHII)
    assert found.error == "" and [reading.power for reading in found.readings] == [5]


@pytest.mark.asyncio
async def test_people_who_ask_at_once_share_one_fetch_and_the_last_requests_of_a_day_are_kept():
    data = Data(history(row(1, power=5)))
    reader = service(data)
    first, second = await asyncio.gather(reader.get_history(CHII), reader.get_history(CHII))
    assert first is second and len(data.asked) == 2

    spent = Data(history(row(1, power=5)), spare=False)
    assert (await service(spent).get_history(CHII)).error == UNAVAILABLE
    assert spent.asked == []


def test_the_copy_is_one_per_governor_id_and_lasts_a_day():
    key = player_history_key(CHII)
    assert key == "player-history:125276803" and ttl_of(key) == timedelta(hours=24)
    assert request_for(key) == {"what": "player-history", "player": CHII}
    assert key_for(request_for(key)) == key
    for wrong in (125276803, "", "12a", "\u0662\u0663", "1" * 21, None, "1:2"):
        assert key_for({"what": "player-history", "player": wrong}) is None, wrong
