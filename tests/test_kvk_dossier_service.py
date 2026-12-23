import asyncio
from types import SimpleNamespace

import pytest

from services.kvk_dossier_service import KvKDossierService

# Kingdom 830 as Jeabslist answered on 2026-12-23, shortened.
KINGDOM_830 = {
    "kid": 830, "tracked_players": 2084, "grade": "C", "grade_score": 49.4,
    "top_players": [
        {"id": "125276803", "name": "Chii", "power": 821099488, "town_hall_level": 70, "alliance_abbr": "KOR"},
        {"id": "117248174", "name": "어신짱", "power": 802722734, "town_hall_level": 70, "alliance_abbr": "KOR"},
    ],
    "alliances": [
        {"id": 83900004, "abbr": "KOR", "name": "Serendipity", "power": 38997933893, "member_count": 92, "member_ids": []},
        {"id": 83900064, "abbr": "kor", "name": "kor", "power": 12100296648, "member_count": 55, "member_ids": []},
        {"id": 83900575, "abbr": "", "name": "", "power": 259903843, "member_count": 0, "member_ids": []},
        *({"id": 83900100 + rank, "abbr": f"A{rank}", "name": f"Alliance {rank}", "power": 1000 - rank} for rank in range(20)),
    ],
    "stats": [{"key": "kills", "label": "Total Kills", "board_type": 4, "rank": 513, "out_of": 2687, "total": 4961275765}],
}


def board_row(rank, player_id, name, alliance, score):
    row = {"kingdom_id": 830, "rank": rank, "player_id": player_id, "uid": 30712051, "name": name,
           "alliance": alliance, "power": 802722734, "score": score, "fetched_at": "2026-12-23T20:05:52Z"}
    return row | ({"alliance_name": "Serendipity"} if alliance else {})


KILLS_830 = {
    "kingdom_id": 830, "board_type": 4, "label": "Kill Count", "fetched_at": "2026-12-23T20:05:52Z", "refreshed": True,
    "count": 100,
    "entries": [
        board_row(2, "117248174", "어신짱", "", 150_000_000),
        board_row(1, "125276803", "Chii", "KOR", 157_383_615),
        # Not linked to a player yet, and a value nobody has collected.
        board_row(3, "", "", "", 0),
        *(board_row(rank, "1", "x", "KOR", 5) for rank in range(4, 101)),
    ],
}


def match(date, opponent, outcome, **more):
    return {"ts": 1, "date": date, "opponent_kingdom_id": opponent, "decided": True, "outcome": outcome, **more}


def king(name):
    return {"player_id": "121737694", "name": name, "uid": 30701378}


RECORD_830 = {
    "kingdom_id": 830, "mode": "KvK", "sovereign": True,
    "record": {"engagements": 15, "battle_wins": 11, "battle_losses": 4, "castles_taken": 8, "castles_lost": 3,
               "opponents": 15, "pending": 0},
    "count": 15,
    "matches": [
        match("2026-12-05T10:00:00Z", 914, "defended", source="community"),
        match("2026-06-20T18:45:33Z", 921, "lost", castle_taken_from=830, conquering_king=king("RubyRaptor"), source="gateway"),
        match("2026-10-10T17:00:34Z", 669, "conquered", castle_taken_from=669, conquering_king=king("북 곰"), source="gateway"),
    ],
}


def failure(status, code):
    return {"success": False, "status_code": status, "error_code": code, "error_message": "x"}


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FakeData:
    """The three reads of ``JeabslistService``; a failure or another answer goes in ``answers``."""

    def __init__(self, **answers):
        self.calls = []
        self.answers = answers

    def _answer(self, name, payload):
        found = self.answers.get(name)
        if isinstance(found, Exception):
            raise found
        if isinstance(found, dict) and "success" in found:
            return found
        return {"success": True, "status_code": 200, "data": payload if found is None else found}

    async def get_kingdom(self, kid):
        self.calls.append(("kingdom", kid))
        return self._answer("kingdom", KINGDOM_830)

    async def get_kingdom_board(self, board_type, kid):
        self.calls.append(("board", board_type, kid))
        return self._answer("board", KILLS_830)

    async def get_kvk_record(self, kid):
        self.calls.append(("record", kid))
        return self._answer("record", RECORD_830)


def _kvk(history_ok=True):
    summary = {"matchCount": 3, "wins": 2, "losses": 1, "prepWins": 1, "prepLosses": 2, "currentStreak": "W2",
               "history": [{"season_id": 13, "opponent": 892, "castleResult": "win", "prepResult": "loss"}]}
    calls = []

    async def get_kingdom_stats(kid):
        calls.append(("stats", kid))
        return {"success": history_ok, "data": summary, "message": "down"}

    async def get_head_to_head(kingdom_a, kingdom_b):
        calls.append(("h2h", kingdom_a, kingdom_b))
        return {"success": True, "data": {
            "matches": [{"season_id": 9, "opponent": kingdom_b, "castleResult": "loss", "prepResult": "win"}],
            "kingdom_a": {"matchCount": 1, "wins": 0, "losses": 1, "prepWins": 1, "prepLosses": 0},
            "kingdom_b": {"matchCount": 1, "wins": 1, "losses": 0, "prepWins": 0, "prepLosses": 1},
        }}

    return SimpleNamespace(get_kingdom_stats=get_kingdom_stats, get_head_to_head=get_head_to_head, calls=calls)


def intel_of(kid=830, **answers):
    return asyncio.run(KvKDossierService(FakeData(**answers), _kvk(), clock=FakeClock()).get_kingdom_intel(kid))


def test_dossier_assembles_both_kingdoms_and_head_to_head():
    data, kvk = FakeData(), _kvk()
    service = KvKDossierService(data, kvk, clock=FakeClock())

    dossier = asyncio.run(service.build_dossier(830, 831))

    a = dossier["kingdom_a"]
    assert (a["kid"], dossier["kingdom_b"]["kid"], a["grade"]) == (830, 831, "C")
    assert a["top_power"]["data"][0] == {
        "rank": 1, "name": "Chii", "abbr": "KOR", "player_id": "125276803", "score": 821099488,
    }
    assert [(row["rank"], row["name"], row["abbr"]) for row in a["top_kills"]["data"][:2]] == [
        (1, "Chii", "KOR"), (2, "어신짱", None),
    ]
    assert a["kvk_history"]["data"]["wins"] == 2 and len(a["kvk_history"]["data"]["recent"]) == 1
    assert dossier["head_to_head"]["data"]["match_count"] == 1 and ("h2h", 830, 831) in kvk.calls


def test_a_kingdom_costs_three_requests():
    data = FakeData()
    asyncio.run(KvKDossierService(data, _kvk(), clock=FakeClock()).get_kingdom_intel(830))
    assert sorted(data.calls) == [("board", 4, 830), ("kingdom", 830), ("record", 830)]


def test_rankings_are_the_first_five_and_a_value_not_collected_is_unknown():
    intel = intel_of()
    alliances, kills = intel["alliances"]["data"], intel["top_kills"]["data"]
    assert len(alliances) == len(kills) == 5
    # Tags differ by case alone, and an alliance may have neither a tag nor a name.
    assert [row["abbr"] for row in alliances[:3]] == ["KOR", "kor", None] and alliances[2]["name"] is None
    assert kills[2] == {"rank": 3, "name": None, "abbr": None, "player_id": None, "score": None}
    # The internal uid of a row is not carried on: people would read it as a Governor ID.
    assert "uid" not in kills[0]


def test_the_castle_part_is_the_last_time_one_changed_hands():
    castle = intel_of()["castle"]["data"]
    assert castle == {"taken": 8, "lost": 3, "last": {
        "taken": True, "opponent": 669, "date": "2026-10-10", "king": "북 곰", "latest_kvk": False,
    }}
    lost = {**RECORD_830, "matches": [RECORD_830["matches"][1]]}
    assert intel_of(record=lost)["castle"]["data"]["last"] == {
        "taken": False, "opponent": 921, "date": "2026-06-20", "king": "RubyRaptor", "latest_kvk": True,
    }
    # A defended castle never changed hands.
    held = {**RECORD_830, "record": {"castles_taken": 0, "castles_lost": 0}, "matches": RECORD_830["matches"][:1]}
    assert intel_of(record=held)["castle"]["data"] == {"taken": 0, "lost": 0, "last": None}


def test_full_dossier_is_cached_for_ten_minutes():
    clock, data, kvk = FakeClock(), FakeData(), _kvk()
    service = KvKDossierService(data, kvk, clock=clock)

    asyncio.run(service.build_dossier(830, 831))
    assert (len(data.calls), len(kvk.calls)) == (6, 3)  # 3 reads per kingdom; 2 stats + 1 h2h
    clock.now += 599
    asyncio.run(service.build_dossier(830, 831))
    assert (len(data.calls), len(kvk.calls)) == (6, 3)
    asyncio.run(service.build_dossier(831, 830))  # kingdoms cached; only the new ordered pair is fetched
    assert (len(data.calls), len(kvk.calls)) == (6, 4)
    clock.now += 2
    asyncio.run(service.build_dossier(830, 831))
    assert (len(data.calls), len(kvk.calls)) == (12, 7)


def test_partial_failures_become_unavailable_sections_and_retry_sooner():
    clock, kvk = FakeClock(), _kvk(history_ok=False)
    data = FakeData(kingdom=RuntimeError("boom"), record=failure(503, "GATEWAY_ERROR"))
    service = KvKDossierService(data, kvk, clock=clock)

    intel = asyncio.run(service.get_kingdom_intel(830))

    assert intel["castle"] == {"ok": False, "data": None, "error": "API error"}
    # One read gives both rankings and the grade.
    assert intel["alliances"] == intel["top_power"] == {"ok": False, "data": None, "error": "unexpected error"}
    assert intel["grade"] is None
    assert intel["kvk_history"]["ok"] is False
    assert intel["top_kills"]["ok"]
    clock.now += service.PARTIAL_CACHE_TTL_SECONDS - 1
    asyncio.run(service.get_kingdom_intel(830))
    assert data.calls.count(("record", 830)) == 1
    clock.now += 2
    asyncio.run(service.get_kingdom_intel(830))
    assert data.calls.count(("record", 830)) == 2


@pytest.mark.parametrize(("status", "code", "label"), [
    (401, "AUTH_ERROR", "API token rejected"),
    (402, "PREMIUM_REQUIRED", "not covered by the API plan"),
    (403, "FORBIDDEN", "access refused"),
    (429, "RATE_LIMITED", "too many requests"),
    (429, "DAILY_LIMIT", "today's requests are used up"),
    (200, "BAD_ANSWER", "unexpected response"),
    (None, "MISSING_API_KEY", "API not configured"),
])
def test_a_refused_request_is_a_failure_with_its_reason(status, code, label):
    intel = intel_of(board=failure(status, code))
    assert intel["top_kills"] == {"ok": False, "data": None, "error": label} and intel["castle"]["ok"]


def test_a_kingdom_the_api_does_not_know_is_empty_and_not_a_failure():
    unknown = failure(404, "NOT_FOUND")
    intel = intel_of(99999, kingdom=unknown, board=unknown, record=unknown)
    assert intel["alliances"]["data"] == intel["top_power"]["data"] == intel["top_kills"]["data"] == []
    assert intel["castle"]["data"] == {"taken": None, "lost": None, "last": None} and intel["grade"] is None


def test_a_ranking_never_read_is_not_an_empty_one():
    empty = {"kingdom_id": 830, "board_type": 4, "count": 0, "entries": []}
    assert intel_of(board={**empty, "fetched_at": None})["top_kills"]["error"] == "not collected yet"
    assert intel_of(board={**empty, "fetched_at": "2026-12-23T20:05:52Z"})["top_kills"]["data"] == []


def test_a_kingdom_without_a_grade_has_none():
    ungraded = {name: value for name, value in KINGDOM_830.items() if not name.startswith("grade")}
    assert intel_of(kingdom=ungraded)["grade"] is None


def test_without_an_api_the_kingshot_net_history_still_loads():
    intel = asyncio.run(KvKDossierService(None, _kvk(), clock=FakeClock()).get_kingdom_intel(830))
    assert intel["castle"]["error"] == intel["alliances"]["error"] == "API not configured"
    assert intel["kvk_history"]["ok"]


def test_concurrent_requests_share_one_load_and_slow_sources_time_out():
    data = FakeData()
    release = asyncio.Event()

    async def hanging_board(board_type, kid):
        data.calls.append(("board", board_type, kid))
        await release.wait()

    data.get_kingdom_board = hanging_board
    service = KvKDossierService(data, _kvk(), clock=FakeClock())
    service.SOURCE_TIMEOUT_SECONDS = 0.05

    async def check():
        first, second = await asyncio.gather(service.get_kingdom_intel(830), service.get_kingdom_intel(830))
        release.set()
        return first, second

    first, second = asyncio.run(check())

    assert first is second
    assert len(data.calls) == 3
    assert first["top_kills"] == {"ok": False, "data": None, "error": "timed out"}
    assert first["castle"]["ok"] and first["top_power"]["ok"]
