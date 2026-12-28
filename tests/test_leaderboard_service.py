import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.leaderboard_service import (
    BOARDS,
    BOARDS_BY_TYPE,
    COULD_NOT_LOAD,
    NOT_COLLECTED,
    UNKNOWN_KINGDOM,
    LeaderboardService,
    town_center_label,
    town_center_name,
)

READ_AT = "2026-12-23T20:05:52Z"


def ok(entries, *, fetched_at=READ_AT, **extra):
    """A board as the API answers it (docs/jeabslist/api-v1.md, seen live for kingdom 830)."""
    return {
        "success": True,
        "status_code": 200,
        "data": {
            "kingdom_id": 830, "board_type": 20, "label": "Mystic Trial", "fetched_at": fetched_at, "refreshed": True,
            "count": len(entries), "entries": entries, **extra,
        },
    }


def failed(status, code, message):
    return {"success": False, "status_code": status, "error_code": code, "error_message": message}


def player(rank, player_id, score, name="", alliance="", uid=28584855):
    row = {
        "kingdom_id": 830, "rank": rank, "player_id": player_id, "uid": uid, "name": name, "alliance": alliance,
        "power": 802722734, "score": score, "fetched_at": READ_AT,
    }
    # The key is left out for a player without an alliance.
    return {**row, "alliance_name": "Serendipity"} if alliance else row


def data_service(**methods):
    """Only what the service may ask for: there is no ranking of all kingdoms and no lookup by uid."""
    defaults = {
        "get_kingdom_board": AsyncMock(return_value=ok([])),
        "get_ranked_alliances": AsyncMock(return_value={"success": True, "status_code": 200, "data": {"alliances": []}}),
    }
    return SimpleNamespace(**{**defaults, **methods})


def test_catalog_has_unique_boards_and_leaves_room_in_a_discord_menu():
    assert len({board.type for board in BOARDS}) == len(BOARDS) <= 25 - 2
    assert len({board.name for board in BOARDS}) == len(BOARDS)
    assert [board.type for board in BOARDS if board.alliance] == [1]
    assert {9, 13, 14, 15, 19} <= set(BOARDS_BY_TYPE)
    # The source refuses Alliance Kills.
    assert 2 not in BOARDS_BY_TYPE


@pytest.mark.parametrize(
    ("level", "label"),
    [(1, "1"), (30, "30"), (31, "30-1"), (34, "30-4"), (35, "TG1"), (38, "TG1-3"), (65, "TG7"), (70, "TG8")],
)
def test_town_center_levels_use_truegold_names(level, label):
    assert town_center_label(level) == label


def test_scores_are_read_the_way_the_game_shows_them():
    spire, coliseum, trial, power, town = (BOARDS_BY_TYPE[key] for key in (26, 21, 20, 3, 5))

    # Tower boards carry their tower in the score.
    assert spire.value(60865) == 865 and spire.text(865) == "865"
    assert coliseum.value(10800) == 800
    assert trial.value(3019) == 3019 and trial.text(3019) == "3,019"
    assert power.text(power.value(772_548_633)) == "772.55M"
    assert BOARDS_BY_TYPE[19].text(BOARDS_BY_TYPE[19].value(2_820_656)) == "2.82M"
    assert town.text(town.value(70)) == "TG8"
    assert power.value(None) is None and power.value("n/a") is None and power.text(None) == "–"


@pytest.mark.asyncio
async def test_a_players_board_is_read_once_in_half_an_hour():
    now = [1000.0]
    data = data_service(
        get_kingdom_board=AsyncMock(
            return_value=ok(
                [
                    player(1, "125276803", 3019, "Mila", "KOR", uid=30712051),
                    player(2, "117248174", "2986", "  Chii  "),
                    "not an entry",
                    # An entry the source has not linked to a player yet, without a rank.
                    {"kingdom_id": 830, "player_id": "", "uid": 13, "name": "", "alliance": "", "score": None},
                ]
            )
        )
    )
    service = LeaderboardService(data, clock=lambda: now[0])

    snapshot = await service.get_board(BOARDS_BY_TYPE[20], 830)

    data.get_kingdom_board.assert_awaited_once_with(20, 830)
    assert snapshot.title == "Kingdom 830 · Mystic Trial" and not snapshot.error and not snapshot.empty
    assert snapshot.fetched_at == datetime(2026, 12, 23, 20, 5, 52, tzinfo=UTC)
    assert [(entry.rank, entry.name, entry.tag, entry.text) for entry in snapshot.entries] == [
        (1, "Mila", "KOR", "3,019"),
        (2, "Chii", "", "2,986"),
        # A missing rank falls back to the entry's position.
        (4, "", "", "–"),
    ]
    # The Governor ID only: the internal uid of a row is never taken for one.
    assert [entry.player_id for entry in snapshot.entries] == ["125276803", "117248174", ""]
    assert all(entry.alliance_id is None for entry in snapshot.entries)

    now[0] += 29 * 60
    assert await service.get_board(BOARDS_BY_TYPE[20], 830) is snapshot
    now[0] += 2 * 60
    assert await service.get_board(BOARDS_BY_TYPE[20], 830) is not snapshot
    assert data.get_kingdom_board.await_count == 2


@pytest.mark.asyncio
async def test_alliance_power_is_the_kingdoms_list_of_alliances_in_one_request():
    # As JeabslistService.get_ranked_alliances gives them; the second has not been read yet.
    alliances = [
        {"aid": 83900004, "abbr": "KOR", "name": "Serendipity", "power": 35_780_820_564, "rank": 1, "member_count": 99},
        {"aid": 83900155, "abbr": None, "name": None, "power": 9_000_000, "rank": 2, "member_count": None},
        {"aid": 83900212, "abbr": "kor", "name": "Small", "power": None, "rank": 3, "member_count": 3},
    ]
    data = data_service(
        get_ranked_alliances=AsyncMock(return_value={"success": True, "status_code": 200, "data": {"alliances": alliances}})
    )
    service = LeaderboardService(data)

    snapshot = await service.get_board(BOARDS_BY_TYPE[1], 830)

    data.get_ranked_alliances.assert_awaited_once_with(830)
    data.get_kingdom_board.assert_not_awaited()
    assert [(entry.rank, entry.tag, entry.name, entry.text, entry.alliance_id) for entry in snapshot.entries] == [
        (1, "KOR", "Serendipity", "35.78B", 83900004),
        (2, "", "", "9M", 83900155),
        # A power that is not known is not a power of zero, and the tag keeps its letter case.
        (3, "kor", "Small", "–", 83900212),
    ]
    assert {entry.player_id for entry in snapshot.entries} == {""}
    # This list does not say when it was read in the game.
    assert snapshot.fetched_at is None and not snapshot.error


@pytest.mark.parametrize(
    "answer",
    [
        failed(401, "AUTH_ERROR", "unauthorized"),
        failed(402, "PREMIUM_REQUIRED", "premium_required"),
        failed(429, "DAILY_LIMIT", "Today's Jeabslist requests are used up."),
        failed(502, "GATEWAY_ERROR", "HTTP 502"),
        failed(None, "NETWORK_ERROR", "timed out"),
        # A board the source dropped says nothing about the kingdom.
        failed(404, "NOT_FOUND", "unknown_board_type"),
        # Accepted, but without the rows.
        {"success": True, "status_code": 202, "data": {"status": "queued"}},
        {"success": True, "status_code": 200, "data": None},
        RuntimeError("boom"),
    ],
)
@pytest.mark.asyncio
async def test_a_board_that_could_not_be_read_is_no_empty_board_and_is_asked_for_again(answer):
    data = data_service(get_kingdom_board=AsyncMock(side_effect=[answer, ok([player(1, "5", 10, "Top")])]))
    service = LeaderboardService(data)

    snapshot = await service.get_board(BOARDS_BY_TYPE[3], 830)

    assert snapshot.error == COULD_NOT_LOAD
    assert not snapshot.empty and not snapshot.unknown_kingdom and not snapshot.entries
    assert (await service.get_board(BOARDS_BY_TYPE[3], 830)).entries[0].name == "Top"


@pytest.mark.parametrize("board_type", [1, 3])
@pytest.mark.asyncio
async def test_a_kingdom_that_does_not_exist_is_said_and_not_asked_for_twice(board_type):
    unknown = AsyncMock(return_value=failed(404, "NOT_FOUND", "not_found"))
    service = LeaderboardService(data_service(get_kingdom_board=unknown, get_ranked_alliances=unknown))

    snapshot = await service.get_board(BOARDS_BY_TYPE[board_type], 99999)

    assert snapshot.unknown_kingdom and not snapshot.empty
    assert snapshot.error == UNKNOWN_KINGDOM
    assert await service.get_board(BOARDS_BY_TYPE[board_type], 99999) is snapshot
    unknown.assert_awaited_once()


@pytest.mark.parametrize("never", [None, "0001-01-01T00:00:00Z"])
@pytest.mark.asyncio
async def test_an_empty_board_is_an_answer_and_one_that_was_never_read_is_not(never):
    data = data_service(get_kingdom_board=AsyncMock(side_effect=[ok([]), ok([], fetched_at=never), ok([])]))
    service = LeaderboardService(data)

    between_seasons = await service.get_board(BOARDS_BY_TYPE[21], 830)
    assert between_seasons.empty and not between_seasons.error and between_seasons.fetched_at is not None
    assert await service.get_board(BOARDS_BY_TYPE[21], 830) is between_seasons

    never_read = await service.get_board(BOARDS_BY_TYPE[22], 830)
    assert not never_read.empty and never_read.error == NOT_COLLECTED
    assert (await service.get_board(BOARDS_BY_TYPE[22], 830)).empty

    # The list of alliances carries no time of reading: without rows it is empty.
    assert (await service.get_board(BOARDS_BY_TYPE[1], 830)).empty


@pytest.mark.parametrize(
    ("stored", "shown"), [("55", "TG5"), (28, "28"), ("TG3", "TG3"), ("30-2", "30-2"), (None, None), ("", None)]
)
def test_a_stored_town_center_level_is_shown_as_the_game_names_it(stored, shown):
    assert town_center_name(stored) == shown


@pytest.mark.asyncio
async def test_people_who_open_the_same_board_at_once_share_one_request():
    async def board(*_, **__):
        await asyncio.sleep(0.01)
        return ok([player(1, "5", 10, "Top")])

    data = data_service(get_kingdom_board=AsyncMock(side_effect=board))
    service = LeaderboardService(data)

    first = asyncio.create_task(service.get_board(BOARDS_BY_TYPE[3], 830))
    others = [asyncio.create_task(service.get_board(BOARDS_BY_TYPE[3], 830)) for _ in range(3)]
    await asyncio.sleep(0)
    first.cancel()  # one of them gives up: the others still get the answer

    assert [snapshot.entries[0].name for snapshot in await asyncio.gather(*others)] == ["Top"] * 3
    assert data.get_kingdom_board.await_count == 1


@pytest.mark.asyncio
async def test_a_board_that_does_not_come_is_reported_and_not_kept():
    async def hang(*_, **__):
        await asyncio.sleep(60)

    data = data_service(get_kingdom_board=AsyncMock(side_effect=hang))
    service = LeaderboardService(data)
    service.BOARD_SECONDS = 0.01

    snapshot = await service.get_board(BOARDS_BY_TYPE[3], 830)
    assert snapshot.error == COULD_NOT_LOAD
    data.get_kingdom_board = AsyncMock(return_value=ok([player(1, "5", 10, "Top")]))
    assert (await service.get_board(BOARDS_BY_TYPE[3], 830)).entries


@pytest.mark.asyncio
async def test_the_players_of_the_rankings_in_memory_are_known_by_name_without_a_request():
    now = [0.0]
    data = data_service(get_kingdom_board=AsyncMock(side_effect=[
        ok([player(1, "5", 10, "Old name", "KOR"), player(2, "6", 9, "Second"), player(3, "", 8, "No ID"), player(4, "7", 7)]),
        ok([player(3, "5", 4, "New name", "KOR"), player(4, "8", 3, "Мила")]),
        ok([player(1, "9", 1, "Elsewhere")]),
        failed(503, "GATEWAY_ERROR", "busy"),
    ]))  # fmt: skip
    service = LeaderboardService(data, clock=lambda: now[0])
    assert service.known_players(830) == []
    for board, kingdom in ((3, 830), (4, 830), (3, 795), (5, 830)):
        await service.get_board(BOARDS_BY_TYPE[board], kingdom)
    # A Governor ID stays right long after the ranking is too old to be shown.
    now[0] = service.CACHE_SECONDS * 5

    known = service.known_players(830)

    # Each once, under the newest name; a row without an ID or a name leads nowhere.
    assert [(entry.player_id, entry.name) for entry in known] == [("6", "Second"), ("5", "New name"), ("8", "Мила")]
    assert data.get_kingdom_board.await_count == 4


@pytest.mark.asyncio
async def test_the_oldest_board_makes_room_for_a_new_one():
    data = data_service(get_kingdom_board=AsyncMock(return_value=ok([player(1, "5", 10, "Top")])))
    service = LeaderboardService(data)
    service.CACHE_SIZE = 2

    for kingdom in (1, 2, 3, 2, 3, 1):
        await service.get_board(BOARDS_BY_TYPE[3], kingdom)

    assert [call.args[1] for call in data.get_kingdom_board.await_args_list] == [1, 2, 3, 1]
