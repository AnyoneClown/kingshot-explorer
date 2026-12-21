import asyncio
from unittest.mock import AsyncMock

import pytest

from services.kvk_service import KVKService


RAW_MATCHES = [
    {
        "kvk_id": 5075,
        "season_id": 13,
        "kingdom_a": 892,
        "kingdom_b": 830,
        "prep_winner": 892,
        "castle_winner": 830,
        "attacker": 892,
        "defender": 830,
        "castle_captured": False,
        "season_date": "2026-04-25",
        "kvk_title": "KvK #13 (Latest)",
    },
    {
        "kvk_id": 4055,
        "season_id": 12,
        "kingdom_a": 830,
        "kingdom_b": 840,
        "prep_winner": 830,
        "castle_winner": 830,
        "attacker": 830,
        "defender": 840,
        "castle_captured": True,
        "season_date": "2026-03-28",
        "kvk_title": "KvK #12",
    },
    {
        "kvk_id": 3735,
        "season_id": 11,
        "kingdom_a": 739,
        "kingdom_b": 830,
        "prep_winner": 739,
        "castle_winner": 739,
        "attacker": 739,
        "defender": 830,
        "castle_captured": True,
        "season_date": "2026-02-28",
        "kvk_title": "KvK #11",
    },
]


def test_normalize_matches_centers_history_on_requested_kingdom():
    matches = KVKService._normalize_matches(830, RAW_MATCHES)

    assert matches[0]["season_id"] == 13
    assert matches[0]["opponent"] == 892
    assert matches[0]["side"] == "defender"
    assert matches[0]["prepResult"] == "loss"
    assert matches[0]["castleResult"] == "win"

    assert matches[1]["opponent"] == 840
    assert matches[1]["side"] == "attacker"
    assert matches[1]["prepResult"] == "win"
    assert matches[1]["castleResult"] == "win"


def test_build_kingdom_summary_counts_kvk_match_outcomes():
    matches = KVKService._normalize_matches(830, RAW_MATCHES)

    summary = KVKService._build_kingdom_summary(830, matches)

    assert summary["matchCount"] == 3
    assert summary["wins"] == 2
    assert summary["losses"] == 1
    assert summary["winRate"] == 2 / 3 * 100
    assert summary["prepWins"] == 1
    assert summary["prepLosses"] == 2
    assert summary["attacks"] == 1
    assert summary["defenses"] == 2
    assert summary["castleCaptures"] == 1
    assert summary["defensesHeld"] == 1
    assert summary["currentStreak"] == "W2"
    assert summary["latestMatch"]["season_id"] == 13


def test_head_to_head_summarizes_direct_matches_from_both_sides():
    import asyncio
    from unittest.mock import AsyncMock

    service = KVKService()
    service._fetch_matches = AsyncMock(return_value={"success": True, "data": RAW_MATCHES[:1]})

    result = asyncio.run(service.get_head_to_head(830, 892))

    service._fetch_matches.assert_awaited_once_with(830, opponent_number=892, limit=100)
    data = result["data"]
    assert result["success"] and data["matches"][0]["opponent"] == 892
    assert (data["kingdom_a"]["wins"], data["kingdom_a"]["prepLosses"]) == (1, 1)
    assert (data["kingdom_b"]["losses"], data["kingdom_b"]["prepWins"]) == (1, 1)

    service._fetch_matches = AsyncMock(return_value={"success": False, "message": "down"})
    assert asyncio.run(service.get_head_to_head(830, 892)) == {"success": False, "message": "down"}


@pytest.mark.asyncio
async def test_a_history_kingshot_net_gave_is_kept_and_a_failure_is_not():
    service = KVKService()
    answers = [
        {"success": False, "message": "down"},
        {"success": True, "data": RAW_MATCHES[:1]},
    ]
    service._request_matches = AsyncMock(side_effect=answers)

    assert (await service._fetch_matches(830))["success"] is False
    first = await service._fetch_matches(830)
    again = await service._fetch_matches(830)

    assert first is again and first["success"] is True
    assert service._request_matches.await_count == 2


@pytest.mark.asyncio
async def test_a_comparison_and_kvk_at_the_same_moment_share_one_request():
    service = KVKService()
    gate = asyncio.Event()

    async def slow(kingdom, opponent, limit):
        await gate.wait()
        return {"success": True, "data": RAW_MATCHES[:1]}

    service._request_matches = AsyncMock(side_effect=slow)
    waiting = [asyncio.ensure_future(service._fetch_matches(830)) for _ in range(3)]
    await asyncio.sleep(0)
    gate.set()
    results = await asyncio.gather(*waiting)

    assert all(result["success"] for result in results)
    assert service._request_matches.await_count == 1


def test_a_match_without_a_result_yet_does_not_end_a_streak():
    results = [{"result": result} for result in ("unknown", "win", "win", "loss")]

    assert KVKService._current_streak(results) == "W2"
    assert KVKService._current_streak([{"result": "unknown"}]) == "N/A"


def test_a_kingdom_without_a_decided_match_has_no_win_rate_to_lose_by():
    undecided = {"winRate": 0, "wins": 0, "losses": 0}
    lost = {"winRate": 0, "wins": 0, "losses": 2}

    assert KVKService._rate(undecided, "winRate", "wins", "losses") is None
    assert KVKService._rate(lost, "winRate", "wins", "losses") == 0
