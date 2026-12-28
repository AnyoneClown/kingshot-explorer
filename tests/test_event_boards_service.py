"""Rankings of special events: whose rows are kept, when results are final, and how often the API is asked."""

import asyncio
from datetime import datetime, timedelta, UTC

import pytest

from services.event_boards_service import EventBoards, EventBoardsService, parse_events
from services.game_snapshots import event_boards_key, event_boards_payload, key_for, request_for, ttl_of

NOW = datetime(2026, 12, 23, 20, 0, tzinfo=UTC)
CAPTURED = 1798039105  # 23 December, 15:18


def day(number, hour=0, minute=0):
    return int(datetime(2026, 12, number, hour, minute, tzinfo=UTC).timestamp())


def row(rank, score, *, kingdom=830, **more):
    """A row as the live API sends it. A None among ``more`` leaves the field out, as the API does."""
    full = {
        "rank": rank, "player_id": str(120479316 + rank), "uid": 29857196 + rank, "name": f"Gov {rank}", "alliance": "KOR",
        "kingdom_id": kingdom, "score": score, "updated_at": 1798033373, **more,
    }
    return {name: value for name, value in full.items() if value is not None}


def event(event_id, name, first, end, rows, *, captured=CAPTURED, final=False, cutoff=(), **board):
    raw = {
        "id": event_id, "name": name, "start_ts": day(first), "end_ts": day(end),
        "status": "running" if day(end) > NOW.timestamp() else "ended",
        "board": {"day": day(first), "captured_at": captured, "final": final, "count": len(rows), "entries": rows,
                  "cutoff": list(cutoff), **board},
    }
    return {field: value for field, value in raw.items() if value is not None}


# The events of kingdom 830 on 2026-12-23 in the order they came, with a few rows of each.
OFFICER = event(2400013, "Officer Project", 23, 25, [row(1, 2752800), row(2, 2545200, kingdom=None)],
                cutoff=[{"rank": 200, "score": 94671}])
FISHING = event(
    2418001, "Fishing Tournament", 22, 25,
    [row(1, 28834), row(2, 26936, kingdom=650), row(3, 21065, kingdom=1352), row(4, 19000, player_id=None),
     row(5, 12850, name=None, alliance=None)],
    source="fishing", scope="group",
)
WINTER = event(2303105, "Governor of the Winter", 22, 29, [row(1, 20851388, kingdom=None)], source="most_lords",
               scope="kingdom", cutoff=[{"rank": 200, "score": 1059576}])
ARMAMENT = event(2400011, "Armament Competition", 21, 23, [row(1, 69024)], captured=day(21, 0, 26), final=True)
STRONGEST = event(
    2304001, "Strongest Governor", 14, 21, [row(1, 37842522, kingdom=None), row(2, 34545986, kingdom=None)],
    captured=day(21, 0, 26), final=True, source="cross_most_lords", scope="group", kids=[892, 830, 865, 894, 763, 919],
    cutoff=[{"rank": 200, "score": 3248345}],
)
BEASTS = event(2400016, "Defeat nearby beasts", 15, 17, [row(1, 659)], captured=day(16, 21, 49), final=True)
LIVE = [OFFICER, FISHING, WINTER, ARMAMENT, STRONGEST, BEASTS]


def answer(*events, **more):
    data = {"kid": 830, "captured_at": CAPTURED, "events": list(events or LIVE), "upcoming": [
        {"id": 2305001, "name": "Kingdom of Power", "begin_ts": day(26), "end_ts": day(28)}], **more}
    return {"success": True, "status_code": 200, "data": data}


def failure(status, code):
    return {"success": False, "status_code": status, "error_code": code, "error_message": "x"}


def one(raw, kingdom=830):
    [board] = parse_events(kingdom, [raw], NOW)
    return board


def places(board):
    return [(entry.rank, entry.name) for entry in board.entries]


def test_running_events_come_first_and_then_the_last_ended():
    boards = parse_events(830, LIVE, NOW)
    assert [(board.name, board.is_running(NOW)) for board in boards] == [
        ("Officer Project", True), ("Fishing Tournament", True), ("Governor of the Winter", True),
        ("Armament Competition", False), ("Strongest Governor", False), ("Defeat nearby beasts", False),
    ]
    assert [board.top_200 for board in boards] == [94671, None, 1059576, None, 3248345, None]


def test_results_are_final_only_when_they_were_read_after_the_end():
    # The API says ``final`` of all three. The first was read 26 minutes after its event began.
    assert [one(raw).is_final for raw in (ARMAMENT, BEASTS, STRONGEST)] == [False, False, True]
    assert one(ARMAMENT).captured_at == datetime(2026, 12, 21, 0, 26, tzinfo=UTC)
    assert not one(OFFICER).is_final
    at_the_end = event(1, "Any", 14, 21, [row(1, 5)], captured=day(21))
    assert one(at_the_end).is_final
    unknown = one(event(1, "Any", 14, 21, [row(1, 5)], captured=None, final=True))
    assert unknown.captured_at is None and not unknown.is_final


def test_a_ranking_of_several_kingdoms_keeps_our_players_with_their_own_places():
    board = one(FISHING)
    # The game's ranks are 1, 4 and 5: with the other kingdoms' rows gone they would read as holes.
    assert places(board) == [(1, "Gov 1"), (2, "Gov 4"), (3, "")]
    assert board.own_players_only
    # Another kingdom of the same list sees its own, and one without a player in it no ranking.
    assert places(one(FISHING, 650)) == [(1, "Gov 2")]
    assert parse_events(999, [FISHING], NOW) == ()


def test_the_ranking_of_a_kvk_is_split_by_its_two_kingdoms():
    rows = [row(1, 900, kingdom=914), row(2, 800), row(3, 700, kingdom=None), row(200, 5)]
    kvk = event(2305001, None, 26, 28, rows, scope="match", kids=[830, 914], cutoff=[{"rank": 200, "score": 5}])
    board = one(kvk)
    # A row that names no kingdom among rows that do could be anybody's.
    assert places(board) == [(1, "Gov 2"), (2, "Gov 200")]
    # The 200th of both kingdoms is no place in our list.
    assert board.top_200 is None
    # The API documents this event without a name.
    assert board.name == "Kingdom of Power"
    assert one({**kvk, "id": 77}).name == "Special event"
    # Several kingdoms are enough, whatever the scope is called.
    assert one(event(1, "Any", 23, 25, rows, kids=[830, 914])).own_players_only


def test_a_group_whose_rows_name_no_kingdom_is_the_kingdoms_own_top():
    board = one(STRONGEST)
    assert places(board) == [(1, "Gov 1"), (2, "Gov 2")]
    assert not board.own_players_only and board.top_200 == 3248345


def test_a_ranking_of_one_kingdom_keeps_every_row_and_the_games_ranks():
    # One live row lacked its kingdom, and a player may have moved since.
    raw = event(2400013, "Officer Project", 23, 25, [row(1, 9), row(3, 8, kingdom=None), row(4, 7, kingdom=650)])
    assert [rank for rank, _ in places(one(raw))] == [1, 3, 4]
    # A shared ranking in which all rows are ours is the game's own list too.
    ours = event(2418001, "Fishing Tournament", 22, 25, [row(1, 9), row(2, 8)], scope="group", cutoff=[{"rank": 200, "score": 3}])
    assert not one(ours).own_players_only and one(ours).top_200 == 3


def test_a_row_shows_what_is_known_and_never_the_internal_number():
    board = one(FISHING)
    first, no_id, no_name = board.entries
    assert (first.player_id, first.name, first.tag, first.score) == ("120479317", "Gov 1", "KOR", 28834)
    assert (no_id.player_id, no_id.name) == ("", "Gov 4")
    assert (no_name.player_id, no_name.name, no_name.tag) == ("120479321", "", "")
    payload = event_boards_payload(EventBoards(830, (board,)))
    assert "2985" not in str(payload["events"][0]["entries"])
    # Two alliances of one kingdom: tags differ by case alone.
    tags = event(1, "Any", 23, 25, [row(1, 3, alliance="KOR"), row(2, 2, alliance="kor"), row(3, 1, alliance="Kor")])
    assert [entry.tag for entry in one(tags).entries] == ["KOR", "kor", "Kor"]


def test_the_top_100_only_counted_after_the_other_kingdoms_are_gone():
    rows = [row(rank, 1000 - rank, kingdom=830 if rank % 2 else 650) for rank in range(1, 501)]
    board = one(event(2418001, "Fishing Tournament", 22, 25, rows, scope="group"))
    assert len(board.entries) == 100
    assert places(board)[-1] == (100, "Gov 199")


def test_events_without_a_ranking_and_unreadable_ones_are_left_out():
    broken = [
        event(1, "Just begun", 23, 25, []), {**OFFICER, "board": None}, {**OFFICER, "id": None},
        {**OFFICER, "end_ts": OFFICER["start_ts"]}, {**OFFICER, "start_ts": "soon"}, None, "x",
    ]
    assert parse_events(830, broken, NOW) == ()
    odd = event(1, "Any", 23, 25, ["x", {**row(1, "many"), "rank": None}, row(2, 0)], cutoff=["x", {"rank": 100, "score": 7}])
    assert [(entry.rank, entry.score) for entry in one(odd).entries] == [(1, None), (2, 0)] and one(odd).top_200 is None


def test_two_runs_of_an_event_are_told_apart_and_one_run_is_there_once():
    # The days of a two-day event alternate between two numbers; the number itself comes back too.
    earlier = event(2400014, "Officer Project", 19, 21, [row(1, 5)])
    again = event(2400013, "Officer Project", 17, 19, [row(1, 4)])
    boards = parse_events(830, [OFFICER, earlier, again, OFFICER], NOW)
    assert [board.key for board in boards] == [
        f"2400013-{day(23)}", f"2400014-{day(19)}", f"2400013-{day(17)}",
    ]


def test_scores_are_whole_until_they_are_long():
    assert [entry.text for entry in one(FISHING).snapshot(830).entries] == ["28,834", "19,000", "12,850"]
    officer = one(OFFICER).snapshot(830)
    assert [entry.text for entry in officer.entries] == ["2.75M", "2.55M"]
    assert officer.title == "Kingdom 830 · Officer Project" and officer.board.unit == "points"


def test_the_sites_copy_has_every_event_and_lives_three_hours():
    key = event_boards_key(830)
    assert key == "event-boards:830" and ttl_of(key) == timedelta(hours=3)
    assert request_for(key) == {"what": "event-boards", "kingdom": 830} and key_for(request_for(key)) == key
    assert request_for("event-boards:all") is None and key_for({"what": "event-boards", "kingdom": "830"}) is None

    payload = event_boards_payload(EventBoards(830, parse_events(830, [FISHING, STRONGEST], NOW)))
    assert payload["kingdom"] == 830
    fishing, strongest = payload["events"]
    assert {name: value for name, value in fishing.items() if name != "entries"} == {
        "key": f"2418001-{day(22)}", "name": "Fishing Tournament", "start": "2026-12-22T00:00:00+00:00",
        "end": "2026-12-25T00:00:00+00:00", "capturedAt": "2026-12-23T15:18:25+00:00", "final": False, "top200": None,
        "ownPlayersOnly": True,
    }
    assert fishing["entries"][1] == {
        "rank": 2, "name": "Gov 4", "tag": "KOR", "text": "19,000", "value": 19000, "playerId": "",
    }
    assert (strongest["final"], strongest["top200"], strongest["ownPlayersOnly"]) == (True, 3248345, False)
    # No event is no failure: the page is then the rankings alone.
    assert event_boards_payload(EventBoards(830)) == {"kingdom": 830, "events": []}


class Api:
    def __init__(self, result=None):
        self.result, self.calls, self.gate = result or answer(), [], None

    async def get_kingdom_events(self, kid):
        self.calls.append(kid)
        await (self.gate.wait() if self.gate else asyncio.sleep(0))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


@pytest.mark.asyncio
async def test_one_read_serves_everybody_for_an_hour():
    api, clock = Api(), Clock()
    service = EventBoardsService(api, clock=clock)
    first, second = await asyncio.gather(service.get_boards(830), service.get_boards(830))
    assert first is second and len(first.boards) == 6 and api.calls == [830]
    clock.now += timedelta(minutes=59)
    assert await service.get_boards(830) is first
    clock.now += timedelta(minutes=2)
    await service.get_boards(830)
    assert api.calls == [830, 830]


@pytest.mark.parametrize(
    ("result", "error", "kept"),
    [
        (failure(502, "GATEWAY_ERROR"), "unavailable", timedelta(minutes=5)),
        (failure(429, "DAILY_LIMIT"), "unavailable", timedelta(minutes=5)),
        (RuntimeError("no"), "unavailable", timedelta(minutes=5)),
        ({"success": True, "status_code": 200, "data": {"kid": 830}}, "unavailable", timedelta(minutes=5)),
        (failure(404, "NOT_FOUND"), "not_tracked", timedelta(hours=1)),
        ({"success": True, "status_code": 200, "data": {"kid": 830, "events": []}}, "", timedelta(hours=1)),
    ],
)
@pytest.mark.asyncio
async def test_a_failure_is_told_and_tried_again_after_some_minutes(result, error, kept):
    api, clock = Api(result), Clock()
    service = EventBoardsService(api, clock=clock)
    assert await service.get_boards(830) == EventBoards(830, error=error)
    clock.now += kept - timedelta(seconds=1)
    await service.get_boards(830)
    assert len(api.calls) == 1
    clock.now += timedelta(seconds=2)
    await service.get_boards(830)
    assert len(api.calls) == 2


@pytest.mark.asyncio
async def test_whoever_stops_waiting_leaves_the_read_to_the_others():
    api = Api()
    api.gate = asyncio.Event()
    service = EventBoardsService(api, clock=Clock())
    patient = asyncio.create_task(service.get_boards(830))
    assert await service.get_boards(830, wait=0) == EventBoards(830, error="unavailable")
    patient.cancel()
    await asyncio.gather(patient, return_exceptions=True)
    api.gate.set()
    found = await service.get_boards(830)
    assert len(found.boards) == 6 and api.calls == [830]
    # Kept: nobody waits for it now.
    assert await service.get_boards(830, wait=0) is found


@pytest.mark.asyncio
async def test_what_is_in_memory_is_given_without_asking_the_api():
    api, clock = Api(), Clock()
    service = EventBoardsService(api, clock=clock)
    assert service.kept_boards(830) == () and api.calls == []
    found = await service.get_boards(830)
    clock.now += timedelta(hours=5)
    assert service.kept_boards(830) == found.boards and api.calls == [830]


@pytest.mark.asyncio
async def test_a_read_that_hangs_ends_as_a_failure():
    api = Api()
    api.gate = asyncio.Event()
    service = EventBoardsService(api, clock=Clock())
    service.READ_SECONDS = 0.01
    assert (await service.get_boards(830)).error == "unavailable"


@pytest.mark.asyncio
async def test_the_oldest_of_too_many_kingdoms_is_forgotten():
    api = Api()
    service = EventBoardsService(api, clock=Clock())
    for kingdom in range(1, service.CACHE_SIZE + 2):
        await service.get_boards(kingdom)
    await service.get_boards(2)
    assert len(api.calls) == service.CACHE_SIZE + 1
    await service.get_boards(1)
    assert api.calls[-1] == 1 and len(api.calls) == service.CACHE_SIZE + 2
