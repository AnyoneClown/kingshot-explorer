"""KvK details from Jeabslist: parsing, what is kept, and when the worker asks.

The API is a fake that records every call and answers in the shapes seen live on 2026-12-23
(kingdom 830, season 24); the database is SQLite."""

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta, UTC

import pytest
from sqlalchemy import update

from db.models import Base, GuildConfiguration, KvkSeason
from services.kvk_tracker import (
    PREP_DAYS,
    KvkDetails,
    KvkRecord,
    KvkSeasonStore,
    KvkTracker,
    Matchup,
    day_is_decided,
    add_prep_points,
    details_payload,
    fill_result,
    latest_played,
    parse_board,
    parse_matchup,
    parse_older_seasons,
    parse_prep,
    parse_result,
)
from tests.sqlite_helpers import SqliteDb

KINGDOM, OPPONENT, SEASON = 830, 914, 24
# Season 24: the draw on 29 Nov, preparation from 30 Nov, the battle on 5 Dec at 10:00 UTC.
STAGES = [1795737600, 1795824000, 1795910400, 1795996800, 1796464800, 1796508000, 1796688000]
DAY_ENDS = [1796083200, 1796169600, 1796256000, 1796342400, 1796464800]
DAY_POINTS = [
    (591834990, 1636498993),
    (559867012, 1426921848),
    (443150344, 1051646739),
    (529112081, 1821274036),
    (547852614, 1195394473),
]
TOTALS = (2693784027, 7622554674)
READ_AFTER_PREP = 1796465154
FOUR_WEEKS = 28 * 86400


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def stamp(text: str) -> int:
    return int(at(text).timestamp())


def pair(kingdoms=(KINGDOM, OPPONENT), *, points=TOTALS, observed=READ_AFTER_PREP, shift=0, **changes):
    """One row of ``/kvk/matchups``."""
    row = {
        "kingdoms": list(kingdoms),
        "group_id": 12,
        "stage": 5,
        "stage_ts": [stage + shift for stage in STAGES],
        "battle_ts": STAGES[4] + shift,
        "observed_at": observed,
    }
    if points is not None:
        row["prep"] = {
            "points": dict(zip(map(str, kingdoms), points, strict=False)),
            "leader": OPPONENT,
            "days_total": 5,
            "complete": True,
            "measured": True,
            "start": STAGES[3] + shift,
            "end": STAGES[4] + shift,
            "observed_at": observed,
        }
    return row | changes


def pairs(*rows, season=SEASON, seasons=(SEASON,), **changes):
    """An answer of ``/kvk/matchups``: the season is said once, above the rows."""
    return {
        "season": season,
        "seasons": list(seasons),
        "count": len(rows),
        "window": {"start": STAGES[0], "end": STAGES[6], "open": False},
        "matchups": list(rows),
        "results_published": False,
    } | changes


def player(rank, kingdom, score, **changes):
    """One row of a preparation top."""
    row = {
        "rank": rank,
        "player_id": str(100_000_000 + rank),
        "uid": 30_000_000 + rank,
        "name": f"P{rank}",
        "alliance": "KOR",
        "kingdom_id": kingdom,
        "score": score,
        "updated_at": 1796054950,
    }
    return {name: value for name, value in (row | changes).items() if value is not None}


def top(day, entries=None, *, captured, final=True, kids=(KINGDOM, OPPONENT)):
    entries = [player(1, OPPONENT, 50), player(2, KINGDOM, 40)] if entries is None else entries
    return {
        "rtype": day, "day": day, "source": "kvk_leaderboard", "scope": "match", "kids": list(kids),
        "captured_at": captured, "final": final, "count": len(entries), "entries": entries, "cutoff": [],
    }


def prep_answer(*, observed=READ_AFTER_PREP, season=SEASON, shift=0, board=None, **changes):
    """An answer of ``/kingdoms/{kid}/kvk/prep`` as it was at ``observed``."""
    opens = [STAGES[3] + shift, *(end + shift for end in DAY_ENDS[:-1])]
    days = []
    for index, (start, end) in enumerate(zip(opens, (end + shift for end in DAY_ENDS), strict=True)):
        ours, theirs = DAY_POINTS[index]
        day = {"stage": index + 1, "opens_at": start, "closes_at": end, "state": "done" if end <= observed else "open"}
        if start < observed:
            day |= {"points": {"kid": ours, "opponent": theirs}, "leader_kid": OPPONENT}
        days.append(day)
    over = observed >= STAGES[4] + shift
    return {
        "kid": KINGDOM, "opponent_kid": OPPONENT, "season": season,
        "phase": "done" if over else "prep", "active": not over, "day": 0, "days_total": 5,
        "prep_start": STAGES[3] + shift, "prep_end": STAGES[4] + shift, "battle_ts": STAGES[4] + shift,
        "totals": {"kid": TOTALS[0], "opponent": TOTALS[1]}, "leader_kid": OPPONENT, "margin": TOTALS[1] - TOTALS[0],
        "days": days,
        "prep_winner_kid": OPPONENT if over else None, "winner_source": "attack_side",
        "battle_host_kid": KINGDOM if over else None,
        "observed_at": observed, "measured": over, "refresh_pending": False, "board_locked": False,
        "boards": [
            {"rtype": 1, "day": 1, "fetched_at": 1796084546, "rows": 200},
            {"rtype": 11, "fetched_at": 1796467518, "rows": 200},
        ],
        "seasons": [
            {"season": season, "opponent_kid": OPPONENT, "points": TOTALS[0], "opponent_points": TOTALS[1],
             "battle_ts": STAGES[4] + shift, "prep_winner_kid": OPPONENT},
            {"season": 23, "opponent_kid": 782, "points": 3581146221, "opponent_points": 3734567461,
             "battle_ts": 1794045600, "prep_winner_kid": 782},
        ],
        "board": board,
    } | changes


# Rows of ``/kingdoms/830/kvk``. The second was fought on 10 October: ``ts`` is when the castle fell.
FOUGHT = [
    {"ts": 1796464800, "date": "2026-12-05T10:00:00Z", "opponent_kingdom_id": 914, "decided": True,
     "outcome": "defended", "prep_winner": 914, "prep_loser": 830, "battle_winner": 830, "battle_loser": 914,
     "source": "community"},
    {"ts": 1791651634, "date": "2026-10-10T17:00:34Z", "opponent_kingdom_id": 669, "decided": True,
     "outcome": "conquered", "prep_winner": 830, "prep_loser": 669, "battle_winner": 830, "battle_loser": 669,
     "castle_taken_from": 669, "conquering_king": {"player_id": "121737694", "name": "북 곰", "uid": 30701378},
     "source": "gateway"},
]


def record_answer(*rows):
    return {"kingdom_id": KINGDOM, "mode": "KvK", "sovereign": True, "record": {"engagements": len(rows)},
            "count": len(rows), "matches": list(rows)}


def make_db():
    db = SqliteDb()
    Base.metadata.create_all(db.engine, tables=[GuildConfiguration.__table__, KvkSeason.__table__])
    return db


async def set_kingdom(db, guild_id, kingdom):
    async with db.session() as session:
        session.add(GuildConfiguration(guild_id=guild_id, kingdom_id=kingdom))


class FakeApi:
    """Jeabslist: answers from ``answers`` (None: not found), every call kept in ``calls``."""

    def __init__(self, **answers):
        self.answers = answers
        self.calls = []
        self.spare = True

    def has_spare_budget(self):
        return self.spare

    def _answer(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))
        value = self.answers.get(name)
        if callable(value):
            value = value(*args, **kwargs)
        if value is None:
            return {"success": False, "status_code": 404, "error_code": "NOT_FOUND", "error_message": "not_found"}
        if value == "down":
            return {"success": False, "status_code": None, "error_code": "NETWORK_ERROR", "error_message": "down"}
        return {"success": True, "status_code": 200, "data": value}

    async def get_kvk_matchups(self, *, season=None, kid=None):
        return self._answer("pairs", **{k: v for k, v in (("season", season), ("kid", kid)) if v is not None})

    async def get_kvk_prep(self, kid, *, season=None, day=None):
        return self._answer("prep", kid, season=season, day=day)

    async def get_kvk_record(self, kid):
        return self._answer("record", kid)

    def names(self, *wanted):
        return [call for call in self.calls if call[0] in wanted]

    def days(self):
        return [call[2]["day"] for call in self.names("prep")]


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


async def run_until(tracker, clock, end):
    """The worker's passes, one every quarter of an hour."""
    while clock.now < end:
        await tracker.run_once()
        clock.now += timedelta(minutes=15)


# --- parsing ------------------------------------------------------------------------------


def test_a_pair_is_read_from_the_kingdoms_side_with_the_season_above_the_rows():
    answer = pairs(pair((640, 777)), pair())
    matchup = parse_matchup(KINGDOM, answer)

    assert (matchup.season, matchup.opponent, matchup.group_id) == (24, 914, 12)
    assert matchup.stage_times == STAGES and matchup.observed_at == at("2026-12-05T10:05:54")
    assert matchup.prep == {
        "points": TOTALS[0], "opponentPoints": TOTALS[1], "leader": 914, "margin": 4928770647, "days": [], "dayEnds": [],
    }
    # The other side sees the same numbers the other way round.
    assert parse_matchup(OPPONENT, answer).opponent == 830
    assert parse_matchup(OPPONENT, answer).prep["points"] == TOTALS[1]
    # Neither names the attacker or a winner.
    assert matchup.attack_side is None and matchup.winner is None
    assert parse_matchup(999, answer) is None
    assert parse_matchup(KINGDOM, pairs(pair(), season=None)) is None
    assert parse_matchup(KINGDOM, None) is None


def test_a_kingdom_alone_in_its_row_sits_the_season_out():
    bye = parse_matchup(KINGDOM, pairs(pair((KINGDOM,), points=None)))

    assert bye.season == SEASON and bye.opponent is None and bye.prep is None


def test_a_winner_among_the_pairs_counts_only_once_results_are_published():
    row = pair(battle_winner=KINGDOM)

    assert parse_matchup(KINGDOM, pairs(row)).winner is None
    assert parse_matchup(KINGDOM, pairs(row, results_published=True)).winner == KINGDOM


def test_a_pair_without_all_seven_times_gets_them_from_the_battle():
    # The API's own documentation shows four of them.
    short = pair(stage_ts=[1795737600, 1796464800, 1796508000, 1796688000])

    assert parse_matchup(KINGDOM, pairs(short)).stage_times == STAGES
    assert parse_matchup(KINGDOM, pairs(pair(stage_ts=None, battle_ts=None))).stage_times == []


def test_preparation_points_come_in_total_and_by_day_with_the_attacker():
    season = parse_prep(KINGDOM, prep_answer())

    assert (season.season, season.opponent) == (24, 914)
    # Kingdom 830 hosts the battle, so the other one attacks.
    assert season.attack_side == 914
    assert (season.prep["points"], season.prep["opponentPoints"], season.prep["margin"]) == (*TOTALS, 4928770647)
    assert season.prep["days"][1] == {"day": 2, "points": 559867012, "opponentPoints": 1426921848, "leader": 914}
    assert season.prep["dayEnds"] == DAY_ENDS
    assert season.prep_observed_at == at("2026-12-05T10:05:54")
    assert season.stage_times == STAGES
    assert parse_prep(999, prep_answer()) is None and parse_prep(KINGDOM, None) is None


def test_during_preparation_nobody_attacks_yet_and_the_running_day_is_not_won():
    # A host named before the preparation is over can only be a guess: its winner attacks.
    season = parse_prep(KINGDOM, prep_answer(observed=stamp("2026-12-01T05:00"), battle_host_kid=KINGDOM))

    assert season.attack_side is None
    assert [(day["day"], day["leader"]) for day in season.prep["days"]] == [(1, 914), (2, None)]
    assert season.prep["days"][1]["points"] == 559867012
    assert season.prep["dayEnds"] == DAY_ENDS

    # A finished day whose last reading was made before its end says so.
    answer = prep_answer()
    answer["days"][3]["partial"] = True
    assert [day["leader"] for day in parse_prep(KINGDOM, answer).prep["days"]] == [914, 914, 914, None, 914]


def test_zeros_and_missing_points_are_not_a_score():
    answer = prep_answer(totals={"kid": 0, "opponent": 0})
    for day in answer["days"]:
        day["points"] = {"kid": 0, "opponent": 0}
    del answer["days"][0]["points"]

    assert parse_prep(KINGDOM, answer).prep is None
    assert parse_matchup(KINGDOM, pairs(pair(points=(0, 0)))).prep is None


def test_the_older_seasons_of_a_preparation_answer_have_their_totals():
    [older] = parse_older_seasons(KINGDOM, prep_answer())

    assert (older.season, older.opponent) == (23, 782)
    assert (older.prep["points"], older.prep["opponentPoints"], older.prep["leader"]) == (3581146221, 3734567461, 782)
    assert KvkRecord.from_matchup(older).battle_at == at("2026-11-07T10:00")


def test_a_days_top_keeps_every_own_player_and_the_opponents_first_ten():
    # Day 1 of season 24: the tenth player of kingdom 830 was 88th of 200.
    ours = {6, 12, 20, 30, 46, 57, 68, 70, 85, 88, 92, 93}
    rows = [player(rank, KINGDOM if rank in ours else OPPONENT, 1000 - rank) for rank in range(1, 201)]
    board = parse_board(KINGDOM, OPPONENT, 1, top(1, rows, captured=1796084546))

    assert board["final"] is True and board["capturedAt"] == "2026-12-01T00:22:26+00:00"
    assert [entry["rank"] for entry in board["entries"] if entry["kingdom"] == KINGDOM] == sorted(ours)
    assert [entry["rank"] for entry in board["entries"] if entry["kingdom"] == OPPONENT] == [1, 2, 3, 4, 5, 7, 8, 9, 10, 11]
    # The Governor ID, never the game's internal number.
    assert board["entries"][5] == {
        "rank": 6, "kingdom": KINGDOM, "score": 994, "playerId": "100000006", "name": "P6", "tag": "KOR",
    }
    # A page gets ten of each side: the rest is for the sums by alliance.
    record = KvkRecord(kingdom=KINGDOM, season=SEASON, opponent=OPPONENT, boards={"1": board})
    shown = details_payload(record)["boards"]["1"]["entries"]
    assert [entry["rank"] for entry in shown if entry["kingdom"] == KINGDOM] == sorted(ours)[:10]
    assert len(shown) == 20


def test_a_player_the_api_has_not_linked_is_kept_without_an_id_or_a_name():
    rows = [player(1, KINGDOM, 9, player_id=None, name=None, alliance=None), player(2, OPPONENT, 8, alliance=None)]
    board = parse_board(KINGDOM, OPPONENT, 2, top(2, rows, captured=1796170193, final=False))

    assert board["final"] is False
    assert board["entries"] == [
        {"rank": 1, "kingdom": KINGDOM, "score": 9},
        {"rank": 2, "kingdom": OPPONENT, "score": 8, "playerId": "100000002", "name": "P2"},
    ]


def test_a_top_of_another_pair_or_day_or_without_rows_is_not_kept():
    assert parse_board(KINGDOM, OPPONENT, 1, top(1, captured=1796084546, kids=(748, 830))) is None
    assert parse_board(KINGDOM, OPPONENT, 2, top(1, captured=1796084546)) is None
    assert parse_board(KINGDOM, OPPONENT, 1, top(1, [], captured=1796084546)) is None
    assert parse_board(KINGDOM, OPPONENT, 1, None) is None


def test_the_castle_result_is_found_by_the_day_of_the_battle_and_only_when_decided():
    record = KvkRecord.from_matchup(parse_matchup(KINGDOM, pairs(pair())))
    result = parse_result(record, record_answer(*FOUGHT))

    assert (result.season, result.winner, result.attack_side) == (24, 830, 914)
    october = KvkRecord(KINGDOM, 22, opponent=669, stage_times=[stage - 2 * FOUR_WEEKS for stage in STAGES])
    assert parse_result(october, record_answer(*FOUGHT)).winner == 830  # the castle fell at 17:00
    # A row that is not decided yet may leave out the winner, or name the one of the moment.
    assert parse_result(record, record_answer(FOUGHT[0] | {"decided": False})) is None
    assert parse_result(record, record_answer(FOUGHT[1])) is None
    assert parse_result(record, None) is None


def test_the_phase_and_the_preparation_day_follow_the_stage_times():
    record = KvkRecord.from_matchup(parse_matchup(KINGDOM, pairs(pair())))

    assert record.phase(at("2026-11-29T12:00")) == "matchmaking"
    assert (record.phase(at("2026-12-01T05:00")), record.prep_day(at("2026-12-01T05:00"))) == ("preparation", 2)
    assert record.prep_day(at("2026-12-05T09:59")) == 5
    assert record.phase(at("2026-12-05T12:00")) == "battle"
    # The castle may fall hours before the battle's time is up.
    assert replace(record, winner=OPPONENT).phase(at("2026-12-05T12:00")) == "after"
    assert record.phase(at("2026-12-07T00:00")) == "after"
    assert record.phase(at("2026-12-09T00:00")) == "ended"
    assert record.next_draw == at("2026-12-27T00:00")


def test_a_season_without_stage_times_has_no_phase():
    record = KvkRecord.from_matchup(Matchup(kingdom=KINGDOM, season=SEASON))
    assert record.phase(at("2026-12-01T00:00")) == "unknown" and record.day_ends() == []


# --- what is kept -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_older_report_fills_gaps_but_never_overwrites_or_wipes():
    store = KvkSeasonStore(make_db())
    await store.save_matchup(parse_matchup(KINGDOM, pairs(pair(observed=1796500000))))
    await store.save_matchup(Matchup(KINGDOM, SEASON, winner=KINGDOM))

    # An older look at another pair and other points, but with the days the kept one lacks.
    older = parse_prep(KINGDOM, prep_answer(observed=1796400000, totals={"kid": 2, "opponent": 1}))
    older.observed_at, older.opponent, older.group_id = at("2026-12-04T00:00"), 999, 1
    await store.save_matchup(older)

    [kept] = await store.seasons(KINGDOM)
    assert (kept.winner, kept.opponent) == (KINGDOM, OPPONENT)
    assert kept.prep["points"] == TOTALS[0] and kept.prep["leader"] == OPPONENT
    assert [day["day"] for day in kept.prep["days"]] == [1, 2, 3, 4, 5]
    assert kept.observed_at == kept.prep_observed_at == datetime.fromtimestamp(1796500000, UTC)
    assert kept.battle_at == at("2026-12-05T10:00")

    # A newer report without points keeps the ones on record.
    await store.save_matchup(parse_matchup(KINGDOM, pairs(pair(points=None, observed=1796600000))))
    [kept] = await store.seasons(KINGDOM)
    assert kept.prep["points"] == TOTALS[0] and kept.winner == KINGDOM


@pytest.mark.asyncio
async def test_totals_of_the_pairs_never_take_away_the_kept_days():
    store = KvkSeasonStore(make_db())
    await store.save_matchup(parse_prep(KINGDOM, prep_answer(observed=stamp("2026-12-02T05:00"))))
    # The pairs were read later and know newer totals, without days.
    await store.save_matchup(parse_matchup(KINGDOM, pairs(pair(points=(30, 20), observed=stamp("2026-12-02T06:00")))))

    [kept] = await store.seasons(KINGDOM)
    assert (kept.prep["points"], kept.prep["opponentPoints"], kept.prep["leader"], kept.prep["margin"]) == (30, 20, 830, 10)
    assert [day["points"] for day in kept.prep["days"]] == [591834990, 559867012, 443150344]
    assert kept.prep["dayEnds"] == DAY_ENDS and kept.prep_observed_at == at("2026-12-02T06:00")


@pytest.mark.asyncio
async def test_a_day_the_api_no_longer_has_points_for_keeps_the_ones_on_record():
    store = KvkSeasonStore(make_db())
    await store.save_matchup(parse_prep(KINGDOM, prep_answer(observed=stamp("2026-12-02T05:00"))))
    later = prep_answer()
    del later["days"][0]["points"]
    await store.save_matchup(parse_prep(KINGDOM, later))

    [kept] = await store.seasons(KINGDOM)
    assert kept.prep["days"][0] == {"day": 1, "points": 591834990, "opponentPoints": 1636498993, "leader": 914}
    # The third day was running at the first look; its winner is known now.
    assert kept.prep["days"][2]["leader"] == 914 and len(kept.prep["days"]) == PREP_DAYS


@pytest.mark.asyncio
async def test_a_final_top_is_not_replaced_by_a_running_or_an_earlier_one():
    store = KvkSeasonStore(make_db())

    def seen(minute, final, name):
        rows = [player(1, KINGDOM, 5, name=name)]
        return parse_board(KINGDOM, OPPONENT, 1, top(1, rows, captured=stamp(f"2026-12-01T00:{minute}"), final=final))

    async def name():
        [kept] = await store.seasons(KINGDOM)
        return kept.boards["1"]["entries"][0]["name"]

    await store.save_board(KINGDOM, SEASON, 1, seen(30, False, "running"))
    await store.save_board(KINGDOM, SEASON, 1, seen(20, False, "earlier"))
    assert await name() == "running"
    await store.save_board(KINGDOM, SEASON, 1, seen(22, True, "final"))
    await store.save_board(KINGDOM, SEASON, 1, seen(50, False, "late"))
    assert await name() == "final"


# --- the worker's passes ------------------------------------------------------------------


def api_at(clock, *, shift=0, season=SEASON, final_after=timedelta(minutes=20)):
    """The API as it would answer at the clock's time: a day's top is final some time after its close."""

    def prep(kid, *, season, day):
        now = int(clock.now.timestamp())
        end = DAY_ENDS[(day or 5) - 1] + shift
        final = now >= end + final_after.total_seconds()
        board = top(day, captured=now if not final else end + 1200, final=final)
        return prep_answer(observed=now, season=season, shift=shift, board=board)

    return FakeApi(
        pairs=lambda **asked: pairs(pair(points=None, observed=int(clock.now.timestamp()), shift=shift), season=season),
        prep=prep,
        record=record_answer(FOUGHT[0] | {"ts": STAGES[4] + shift, "decided": False}),
    )


@pytest.mark.asyncio
async def test_one_request_an_hour_brings_the_points_the_days_and_the_days_top():
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    await set_kingdom(db, 2, KINGDOM)  # two servers of one kingdom: followed once
    clock = Clock(at("2026-12-01T05:00"))  # day 2
    api = api_at(clock)
    tracker = KvkTracker(db, api, clock=clock)

    await tracker.run_once()

    assert api.names("pairs") == [("pairs", (), {})]
    # The running day, and day 1 which is over.
    assert api.names("prep") == [
        ("prep", (KINGDOM,), {"season": SEASON, "day": 2}), ("prep", (KINGDOM,), {"season": SEASON, "day": 1}),
    ]
    [kept] = await tracker.store.seasons(KINGDOM)
    assert kept.prep["points"] == TOTALS[0] and [day["day"] for day in kept.prep["days"]] == [1, 2]
    assert kept.prep_observed_at == clock.now and kept.attack_side is None and kept.stage_times == STAGES
    assert kept.boards["2"]["final"] is False and kept.boards["1"]["final"] is True
    assert kept.boards["1"]["entries"][0] == {
        "rank": 1, "kingdom": OPPONENT, "score": 50, "playerId": "100000001", "name": "P1", "tag": "KOR",
    }

    # Nothing is asked again within the hour; then the pairs and the running day are.
    clock.now += timedelta(minutes=15)
    await run_until(tracker, clock, at("2026-12-01T06:00"))
    assert len(api.calls) == 3
    await tracker.run_once()
    assert [call[0] for call in api.calls[3:]] == ["pairs", "prep"] and api.days()[2:] == [2]


@pytest.mark.asyncio
async def test_a_whole_kvk_is_followed_from_the_draw_to_the_result_within_its_budget():
    """The next KvK: draw on 27 December, preparation from the 28th, the battle on 2 January at 10:00 UTC."""
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    clock = Clock(at("2026-12-26T12:00"))
    api = api_at(clock, shift=FOUR_WEEKS, season=25)
    drawn = api.answers["pairs"]
    old = pairs(pair())
    api.answers["pairs"] = lambda **asked: drawn(**asked) if clock.now >= at("2026-12-27T00:40") else old
    tracker = KvkTracker(db, api, clock=clock)
    await tracker.store.save_matchup(parse_prep(KINGDOM, prep_answer()))
    await tracker.store.save_matchup(Matchup(KINGDOM, SEASON, winner=KINGDOM))
    for day in range(1, 6):
        board = parse_board(KINGDOM, OPPONENT, day, top(day, captured=DAY_ENDS[day - 1] + 1200))
        await tracker.store.save_board(KINGDOM, SEASON, day, board)

    # Before the draw the pairs are read every six hours; the draw is found within the hour.
    await run_until(tracker, clock, at("2026-12-27T00:00"))
    assert len(api.calls) == 2
    await run_until(tracker, clock, at("2026-12-27T01:15"))
    [new, _] = await tracker.store.seasons(KINGDOM)
    assert (new.season, new.opponent, new.phase(clock.now)) == (25, OPPONENT, "matchmaking")
    assert (new.prep_start, new.battle_at) == (at("2026-12-28T00:00"), at("2027-01-02T10:00"))

    await run_until(tracker, clock, at("2026-12-28T00:00"))
    assert api.names("prep") == []
    # A preparation day: the running day every hour, and the day before it until it is final.
    before = len(api.calls)
    await run_until(tracker, clock, at("2026-12-30T00:00"))
    assert len(api.calls) - before <= 2 * (24 + 24 + 2)
    assert set(api.days()) == {1, 2}
    [new, _] = await tracker.store.seasons(KINGDOM)
    assert new.boards["1"]["final"] is True and new.boards["2"]["final"] is False and new.attack_side is None

    # After the preparation: its last day, the final points and the attacker; then no more of it.
    await run_until(tracker, clock, at("2027-01-02T12:00"))
    [new, _] = await tracker.store.seasons(KINGDOM)
    assert [new.boards[str(day)]["final"] for day in range(1, 6)] == [True] * 5
    assert new.attack_side == OPPONENT and [day["leader"] for day in new.prep["days"]] == [OPPONENT] * 5
    before = len(api.names("prep"))
    await run_until(tracker, clock, at("2027-01-02T22:00"))
    assert len(api.names("prep")) == before and api.names("record") == []

    # The result: hourly after the battle until it is decided, then never again.
    await run_until(tracker, clock, at("2027-01-03T01:00"))
    assert len(api.names("record")) == 3
    api.answers["record"] = record_answer(FOUGHT[0] | {"ts": STAGES[4] + FOUR_WEEKS})
    await run_until(tracker, clock, at("2027-01-03T06:00"))
    [new, _] = await tracker.store.seasons(KINGDOM)
    assert new.winner == KINGDOM and len(api.names("record")) == 4

    # With the event over the pairs are read every six hours again.
    await run_until(tracker, clock, at("2027-01-05T01:00"))
    before = len(api.calls)
    await run_until(tracker, clock, at("2027-01-06T01:00"))
    assert len(api.calls) - before == 4 and {call[0] for call in api.calls[before:]} == {"pairs"}


@pytest.mark.asyncio
async def test_the_attacker_is_asked_for_after_the_last_day_until_the_api_names_it():
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    clock = Clock(at("2026-12-05T10:30"))
    api = api_at(clock)
    # This time the event lasts an hour longer than usual: the pairs know, the points do not.
    longer = [*STAGES[:-1], STAGES[-1] + 3600]
    api.answers["pairs"] = pairs(pair(points=None, stage_ts=longer))
    answer = api.answers["prep"]
    api.answers["prep"] = lambda kid, **asked: answer(kid, **asked) | (
        {"battle_host_kid": None} if clock.now < at("2026-12-05T12:00") else {}
    )
    tracker = KvkTracker(db, api, clock=clock)

    await tracker.run_once()
    [kept] = await tracker.store.seasons(KINGDOM)
    assert all(board["final"] for board in kept.boards.values()) and kept.attack_side is None
    await run_until(tracker, clock, at("2026-12-05T16:00"))

    [kept] = await tracker.store.seasons(KINGDOM)
    assert kept.attack_side == OPPONENT and api.days() == [1, 2, 3, 4, 5, 5, 5]
    assert kept.stage_times == longer


@pytest.mark.asyncio
async def test_tops_of_the_last_kvk_kept_with_internal_numbers_are_read_once_more():
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    clock = Clock(at("2026-12-24T12:00"))  # the event ended sixteen days ago
    api = api_at(clock)
    api.answers["pairs"] = pairs(pair())
    api.answers["record"] = record_answer(*FOUGHT)
    tracker = KvkTracker(db, api, clock=clock)
    await tracker.store.save_matchup(parse_matchup(KINGDOM, pairs(pair())))
    # Kept from the old API: final by the bot's own clock, one name of the two; day 4 was missed.
    old = {"capturedAt": "2026-12-06T00:10:00.5+00:00", "final": True, "entries": [
        {"rank": 1, "uid": 29975150, "kingdom": OPPONENT, "score": 50, "name": "Old", "tag": "HwK"},
        {"rank": 2, "uid": 26848096, "kingdom": KINGDOM, "score": 40},
    ]}
    for day in (1, 2, 3, 5):
        await tracker.store.save_board(KINGDOM, SEASON, day, old)

    await run_until(tracker, clock, at("2026-12-25T12:00"))

    assert sorted(api.days()) == [1, 2, 3, 4, 5]
    assert api.names("record") == [("record", (KINGDOM,), {})]
    [kept] = await tracker.store.seasons(KINGDOM)
    assert kept.winner == KINGDOM and kept.attack_side == OPPONENT
    for board in kept.boards.values():
        assert board["final"] and all(entry["playerId"] and entry["name"] and "uid" not in entry for entry in board["entries"])


@pytest.mark.asyncio
async def test_what_the_api_never_had_is_asked_for_once_long_after_the_event():
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    clock = Clock(at("2026-12-20T00:00"))
    api = FakeApi(pairs=pairs(pair()), prep=prep_answer(board=None), record=record_answer())
    tracker = KvkTracker(db, api, clock=clock)

    await run_until(tracker, clock, at("2026-12-23T00:00"))
    assert sorted(api.days()) == [1, 2, 3, 4, 5] and len(api.names("record")) == 1

    # A failure is no answer: it is asked again the next day.
    api = FakeApi(pairs=pairs(pair()), prep="down", record="down")
    clock.now = at("2026-12-20T00:00")
    await run_until(KvkTracker(db, api, clock=clock), clock, at("2026-12-22T00:00"))
    assert sorted(api.days()) == [1, 1, 2, 2, 3, 3, 4, 4, 5, 5] and len(api.names("record")) == 2


@pytest.mark.asyncio
async def test_background_reads_stop_while_few_requests_are_left_for_the_day():
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    clock = Clock(at("2026-12-01T05:00"))
    api = api_at(clock)
    tracker = KvkTracker(db, api, clock=clock)

    api.spare = False
    await tracker.run_once()
    assert api.calls == []
    # They go on with the next pass that may, not an hour later.
    api.spare = True
    clock.now += timedelta(minutes=15)
    await tracker.run_once()
    assert len(api.names("pairs")) == 1 and api.days() == [2, 1]


@pytest.mark.asyncio
async def test_failed_pairs_are_asked_for_again_by_the_next_pass():
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    clock = Clock(at("2026-12-20T00:00"))
    api = FakeApi(pairs="down")
    tracker = KvkTracker(db, api, clock=clock)

    await tracker.run_once()
    api.answers["pairs"] = pairs(pair())
    clock.now += timedelta(minutes=15)
    await tracker.run_once()

    assert [record.season for record in await tracker.store.seasons(KINGDOM)] == [SEASON]


@pytest.mark.asyncio
async def test_all_kingdoms_share_the_pairs_and_one_that_fails_does_not_stop_the_others():
    db = make_db()
    for guild_id, kingdom in enumerate((640, 777, KINGDOM), 1):
        await set_kingdom(db, guild_id, kingdom)
    clock = Clock(at("2026-12-01T05:00"))
    api = api_at(clock)
    answer = api.answers["prep"]

    def prep(kid, **asked):
        if kid == 640:
            raise RuntimeError("unexpected")
        return "down" if kid == 777 else answer(kid, **asked)

    api.answers["prep"] = prep
    api.answers["pairs"] = pairs(pair((640, 777), points=None), pair(points=None))
    tracker = KvkTracker(db, api, clock=clock)
    await tracker.run_once()

    assert len(api.names("pairs")) == 1
    assert [(await tracker.store.seasons(kingdom))[0].opponent for kingdom in (640, 777, KINGDOM)] == [777, 640, OPPONENT]
    assert (await tracker.store.seasons(KINGDOM))[0].prep["points"] == TOTALS[0]


@pytest.mark.asyncio
async def test_a_kingdom_missing_from_the_list_is_asked_for_by_number_once_a_day():
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    clock = Clock(at("2026-12-01T05:00"))
    api = FakeApi(pairs=lambda **asked: pairs(pair() if asked.get("kid") else pair((640, 777))))
    tracker = KvkTracker(db, api, clock=clock)

    await run_until(tracker, clock, at("2026-12-01T09:00"))

    assert [call[2] for call in api.names("pairs")] == [{}, {"kid": KINGDOM}, {}, {}, {}]
    assert (await tracker.store.seasons(KINGDOM))[0].opponent == OPPONENT


@pytest.mark.asyncio
async def test_a_kingdom_that_sits_the_season_out_is_not_asked_for_points():
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    clock = Clock(at("2026-12-01T05:00"))
    api = FakeApi(pairs=pairs(pair((KINGDOM,), points=None)))

    await KvkTracker(db, api, clock=clock).run_once()

    assert [call[0] for call in api.calls] == ["pairs"]


@pytest.mark.asyncio
async def test_points_of_another_kvk_are_not_kept():
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    clock = Clock(at("2026-12-01T05:00"))
    api = FakeApi(pairs=pairs(pair(points=None)), prep=prep_answer(season=23, board=top(2, captured=1796170193)))
    tracker = KvkTracker(db, api, clock=clock)

    await tracker.run_once()
    api.answers["prep"] = prep_answer(opponent_kid=999, board=top(2, captured=1796170193))
    clock.now += timedelta(hours=1)
    await tracker.run_once()

    [kept] = await tracker.store.seasons(KINGDOM)
    assert kept.prep is None and kept.boards == {} and kept.opponent == OPPONENT


@pytest.mark.asyncio
async def test_older_seasons_are_read_once_for_all_kingdoms_and_again_when_that_failed():
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    await set_kingdom(db, 2, OPPONENT)
    down = [True]

    def answer(season=None, **_):
        if season == 21 and down[0]:
            return "down"
        return pairs(pair(), season=season or SEASON, seasons=(21, 22, SEASON)) if season != 22 else None

    api = FakeApi(pairs=answer)
    clock = Clock(at("2026-12-20T00:00"))
    tracker = KvkTracker(db, api, clock=clock)

    await tracker.run_once()
    assert [record.season for record in await tracker.store.seasons(KINGDOM)] == [24]
    down[0] = False
    clock.now += timedelta(hours=7)
    await tracker.run_once()
    for kingdom in (KINGDOM, OPPONENT):
        assert [record.season for record in await tracker.store.seasons(kingdom)] == [24, 21]
    clock.now += timedelta(hours=7)
    before = len(api.calls)
    await tracker.run_once()
    assert api.calls[before:] == [("pairs", (), {})]


# --- reading it back ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_kingdom_nobody_follows_is_asked_for_once_in_a_while():
    api = FakeApi(prep=prep_answer(), pairs=pairs(pair()))
    clock = Clock(at("2026-12-09T00:00"))
    details = KvkDetails(make_db(), api, clock=clock)

    first = await details.seasons(KINGDOM)
    again = await details.seasons(KINGDOM)

    # One answer has the newest season with its days, and the totals of the older ones.
    assert api.calls == [("prep", (KINGDOM,), {"season": None, "day": None})] and again == first
    assert [(record.season, record.opponent) for record in first] == [(24, OPPONENT), (23, 782)]
    assert first[0].attack_side == OPPONENT and len(first[0].prep["days"]) == PREP_DAYS
    assert first[0].stage_times == STAGES and first[1].prep["points"] == 3581146221


@pytest.mark.asyncio
async def test_after_the_next_draw_the_pairs_are_asked_for_the_new_opponent():
    new = pairs(pair((KINGDOM, 621), points=None, shift=FOUR_WEEKS), season=25)
    api = FakeApi(prep=prep_answer(), pairs=new)
    clock = Clock(at("2026-12-27T02:00"))
    details = KvkDetails(make_db(), api, clock=clock)

    records = await details.seasons(KINGDOM)

    assert [(record.season, record.opponent) for record in records] == [(25, 621), (24, OPPONENT), (23, 782)]
    assert records[0].phase(clock.now) == "matchmaking"
    # Without any preparation on record the pairs are what there is.
    assert [record.season for record in await KvkDetails(None, FakeApi(pairs=new), clock=clock).seasons(KINGDOM)] == [25]


def test_kingshot_net_history_gets_the_prep_points_of_the_same_kvk():
    record = KvkRecord.from_matchup(parse_matchup(KINGDOM, pairs(pair())))
    history = [
        {"season_date": "2026-12-05", "opponent": OPPONENT},
        {"season_date": "2026-11-07", "opponent": 67},
        {"season_date": "2026-12-05", "opponent": 999},
    ]

    add_prep_points(history, [record])

    assert history[0]["prepPoints"] == TOTALS[0] and history[0]["opponentPrepPoints"] == TOTALS[1]
    assert "prepPoints" not in history[1] and "prepPoints" not in history[2]


def test_the_castle_result_comes_from_kingshot_net_when_the_api_has_none():
    record = KvkRecord.from_matchup(parse_matchup(KINGDOM, pairs(pair())))
    history = [
        {"season_date": "2026-12-05", "opponent": 999, "castle_winner": 999},
        {"season_date": "2026-12-05", "opponent": OPPONENT, "castle_winner": KINGDOM},
    ]

    fill_result(record, history)
    assert record.winner == KINGDOM

    # A winner the API gave is kept.
    record.winner = OPPONENT
    fill_result(record, history)
    assert record.winner == OPPONENT
    fill_result(None, history)


def test_the_page_gets_the_stage_times_points_and_boards():
    record = KvkRecord.from_matchup(parse_prep(KINGDOM, prep_answer()))
    record.boards = {
        "2": {"capturedAt": "x", "final": False, "entries": [
            {"rank": 1, "kingdom": 830, "score": 5, "playerId": "4", "name": "A"},
        ]},
        # Kept before December 2026: the internal number is not a Governor ID and is not sent.
        "1": {"capturedAt": "x", "final": True, "entries": [{"rank": 1, "uid": 4, "kingdom": 830, "score": 5}]},
    }

    payload = details_payload(record, at("2026-12-01T05:00"))

    assert payload["phase"] == "preparation" and payload["prepDay"] == 2
    assert payload["battleAt"] == "2026-12-05T10:00:00+00:00"
    assert payload["attackSide"] == OPPONENT and payload["prep"]["days"][0]["points"] == 591834990
    assert list(payload["boards"]) == ["1", "2"]
    assert payload["boards"]["1"]["entries"] == [{"rank": 1, "kingdom": 830, "score": 5}]
    assert payload["boards"]["2"]["entries"][0]["playerId"] == "4"
    json.dumps(payload)
    assert details_payload(None) is None


@pytest.mark.asyncio
async def test_a_failed_answer_is_forgotten_soon_and_a_slow_one_is_not_waited_for(monkeypatch):
    answers = FakeApi(prep="down", pairs="down")
    clock = Clock(at("2026-12-09T00:00"))
    details = KvkDetails(make_db(), answers, clock=clock)
    assert await details.seasons(KINGDOM) == [] and await details.seasons(KINGDOM) == []
    assert len(answers.calls) == 2  # the points, then the pairs

    answers.answers["prep"] = prep_answer()
    clock.now += timedelta(seconds=61)
    assert [record.season for record in await details.seasons(KINGDOM)] == [24, 23]

    monkeypatch.setattr("services.kvk_tracker.ANSWER_WAIT_SECONDS", 0.01)
    go, calls = asyncio.Event(), []

    class SlowApi:
        async def get_kvk_prep(self, kid):
            calls.append(kid)
            await go.wait()
            return {"success": True, "status_code": 200, "data": prep_answer()}

    slow = KvkDetails(make_db(), SlowApi(), clock=clock)
    patient = asyncio.create_task(slow.seasons(KINGDOM, wait=5))  # The site's job.
    assert await asyncio.gather(slow.seasons(KINGDOM), slow.seasons(KINGDOM)) == [[], []]
    go.set()
    assert [record.season for record in await patient] == [24, 23]
    # One request for all who asked, and its late answer serves the next.
    assert [record.season for record in await slow.seasons(KINGDOM)] == [24, 23] and calls == [KINGDOM]


@pytest.mark.asyncio
async def test_a_kingdom_no_longer_followed_still_shows_its_new_kvk():
    db = make_db()
    api = FakeApi(prep=prep_answer(season=25, observed=stamp("2026-12-29T05:00"), shift=FOUR_WEEKS))
    clock = Clock(at("2026-12-26T23:00"))
    details = KvkDetails(db, api, clock=clock)
    await details.store.save_matchup(parse_matchup(KINGDOM, pairs(pair())))

    # Until the next draw the kept season is the newest there can be.
    assert [record.season for record in await details.seasons(KINGDOM)] == [24] and api.calls == []
    clock.now = at("2026-12-29T05:00")
    records = await details.seasons(KINGDOM)
    assert [record.season for record in records] == [25, 24, 23] and len(api.calls) == 1
    assert records[0].prep_day(clock.now) == 2


@pytest.mark.asyncio
async def test_a_kingdom_left_in_the_middle_of_a_kvk_is_brought_up_to_date():
    """Its last server changed the kingdom or removed the bot: the worker writes it no more."""
    api = FakeApi(prep=prep_answer(), pairs=pairs(pair()))
    clock = Clock(at("2026-12-01T06:00"))
    details = KvkDetails(make_db(), api, clock=clock)
    await details.store.save_matchup(parse_prep(KINGDOM, prep_answer(observed=stamp("2026-12-01T05:00"))))
    await details.store.save_board(KINGDOM, SEASON, 1, parse_board(KINGDOM, OPPONENT, 1, top(1, captured=DAY_ENDS[0] + 60)))

    async def written(text):
        async with details.store._db.session() as session:
            await session.execute(update(KvkSeason).values(updated_at=at(text)))

    # Written within the last hours, by the worker that follows it: nothing is asked.
    await written("2026-12-01T05:30")
    assert (await details.seasons(KINGDOM))[0].attack_side is None and api.calls == []

    clock.now = at("2026-12-06T12:00")
    latest = (await details.seasons(KINGDOM))[0]
    assert len(api.calls) == 1 and latest.attack_side == OPPONENT
    assert [day["points"] is not None for day in latest.prep["days"]] == [True] * PREP_DAYS
    # The days' tops are only in what was kept.
    assert list(latest.boards) == ["1"]

    # After the event the kept row is as good as the API's.
    await written("2026-12-20T00:00")
    clock.now = at("2026-12-21T00:00")
    await details.seasons(KINGDOM)
    assert len(api.calls) == 1


@pytest.mark.asyncio
async def test_the_last_days_points_are_read_again_when_only_the_totals_became_final():
    """The pairs bring the totals before the days are read: they must not pass for the days."""
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    clock = Clock(at("2026-12-05T10:30"))
    early, late = stamp("2026-12-05T09:45"), at("2026-12-05T20:00")

    def reading():
        return early if clock.now < late else int(late.timestamp())

    def prep(kid, *, season, day):
        answer = prep_answer(observed=reading(), season=season, board=top(day, captured=DAY_ENDS[day - 1] + 60))
        # The attacker is known at once: the side that does not host the battle.
        return answer | {"prep_winner_kid": OPPONENT, "battle_host_kid": KINGDOM}

    api = FakeApi(
        pairs=lambda **asked: pairs(pair(observed=reading())), prep=prep,
        record=record_answer(FOUGHT[0] | {"decided": False}),
    )
    tracker = KvkTracker(db, api, clock=clock)
    await run_until(tracker, clock, at("2026-12-05T19:45"))
    [kept] = await tracker.store.seasons(KINGDOM)
    assert kept.attack_side == OPPONENT and kept.boards["5"]["final"] and kept.prep["days"][4]["leader"] is None

    await run_until(tracker, clock, at("2026-12-06T00:00"))
    [kept] = await tracker.store.seasons(KINGDOM)
    assert kept.prep["days"][4]["leader"] is not None
    asked = len(api.days())
    await run_until(tracker, clock, at("2026-12-06T03:00"))
    assert len(api.days()) == asked


@pytest.mark.asyncio
async def test_the_last_days_points_are_asked_for_at_every_pass_while_the_battle_begins():
    """The post that the battle is on waits for them; the API may close the day some time later."""
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    clock = Clock(at("2026-12-05T10:05"))
    closed = at("2026-12-05T10:50")

    def prep(kid, *, season, day):
        observed = stamp("2026-12-05T09:45") if clock.now < closed else int(closed.timestamp())
        return prep_answer(observed=observed, season=season, board=top(day, captured=DAY_ENDS[day - 1] + 60))

    api = FakeApi(pairs=lambda **asked: pairs(pair(points=None)), prep=prep, record=record_answer())
    tracker = KvkTracker(db, api, clock=clock)
    await run_until(tracker, clock, at("2026-12-05T10:50"))
    [kept] = await tracker.store.seasons(KINGDOM)
    assert api.days().count(5) == 3 and not day_is_decided(kept.prep, 5)  # 10:05, 10:20, 10:35

    await tracker.run_once()
    [kept] = await tracker.store.seasons(KINGDOM)
    assert day_is_decided(kept.prep, 5) and kept.attack_side == OPPONENT
    # Known now: it is not asked for again.
    asked = len(api.days())
    clock.now += timedelta(minutes=15)
    await run_until(tracker, clock, at("2026-12-05T13:00"))
    assert len(api.days()) == asked

    # An API that never closes the day is asked hourly again after three hours.
    closed = at("2027-01-01")
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    clock.now = at("2026-12-05T13:05")
    api.calls.clear()
    await run_until(KvkTracker(db, api, clock=clock), clock, at("2026-12-05T15:05"))
    assert api.days().count(5) == 2


@pytest.mark.asyncio
async def test_the_drawn_pairs_are_read_without_points_until_the_event_ends():
    db = make_db()
    clock = Clock(at("2026-12-01"))
    details = KvkDetails(db, FakeApi(), clock=clock)
    store = details.store
    await store.save_matchup(parse_matchup(KINGDOM, pairs(pair())))
    await store.save_matchup(Matchup(555, SEASON, stage_times=STAGES))  # sits this one out
    [record] = await details.drawn()
    assert (record.kingdom, record.opponent, record.phase(clock.now)) == (KINGDOM, OPPONENT, "preparation")
    assert record.prep is None and record.boards == {}
    clock.now = at("2026-12-08")
    assert await details.drawn() == [] == await KvkDetails(None, FakeApi()).drawn()


@pytest.mark.asyncio
async def test_points_of_one_side_alone_do_not_replace_those_of_both():
    store = KvkSeasonStore(make_db())
    await store.save_matchup(parse_prep(KINGDOM, prep_answer(observed=stamp("2026-12-02T05:00"))))
    [before] = await store.seasons(KINGDOM)

    half = pairs(pair(points=(TOTALS[0] + 5, 0), observed=stamp("2026-12-02T06:00")))
    await store.save_matchup(parse_matchup(KINGDOM, half))

    [kept] = await store.seasons(KINGDOM)
    assert {**kept.prep} == before.prep


def test_the_kvk_to_show_is_the_newest_with_an_opponent():
    bye, played = KvkRecord(kingdom=830, season=25), KvkRecord(kingdom=830, season=24, opponent=914)
    assert latest_played([bye, played]) is played and latest_played([bye]) is None and latest_played([]) is None


@pytest.mark.asyncio
async def test_a_refused_total_does_not_make_the_kept_one_look_newer():
    """The page says "won" by the time of the total: it must be the time of the one shown."""
    store = KvkSeasonStore(make_db())
    early = at("2026-12-05T09:45")
    await store.save_matchup(parse_matchup(KINGDOM, pairs(pair(points=(500, 490), observed=int(early.timestamp())))))
    late = parse_matchup(KINGDOM, pairs(pair(points=(510, 0), observed=stamp("2026-12-05T10:05"))))
    await store.save_matchup(late)

    [kept] = await store.seasons(KINGDOM)
    assert (kept.prep["points"], kept.prep["opponentPoints"], kept.prep_observed_at) == (500, 490, early)

    full = parse_matchup(KINGDOM, pairs(pair(points=(510, 530), observed=stamp("2026-12-05T11:05"))))
    await store.save_matchup(full)
    [kept] = await store.seasons(KINGDOM)
    assert (kept.prep["opponentPoints"], kept.prep_observed_at) == (530, at("2026-12-05T11:05"))


@pytest.mark.parametrize(
    ("day", "decided"),
    [
        ({"points": 548, "opponentPoints": 1195, "leader": OPPONENT}, True),
        ({"points": 548, "opponentPoints": 548, "leader": None}, True),
        # Read before its end; and with the points of one side only, whoever that makes the leader.
        ({"points": 548, "opponentPoints": 1195, "leader": None}, False),
        ({"points": 548, "opponentPoints": 0, "leader": KINGDOM}, False),
        ({"points": 548, "opponentPoints": None, "leader": KINGDOM}, False),
    ],
)
def test_aday_is_decided_only_with_the_points_of_both_sides(day, decided):
    assert day_is_decided({"days": [{"day": 5} | day]}, 5) is decided


@pytest.mark.asyncio
async def test_a_kvk_that_was_left_half_way_is_completed_when_the_kingdom_comes_back():
    db = make_db()
    clock = Clock(at("2026-12-28T06:00"))
    four_weeks = dict(shift=FOUR_WEEKS, points=None)
    api = FakeApi(
        pairs=lambda season=None, **_: pairs(pair(), seasons=(SEASON, 25))
        if season == SEASON
        else pairs(pair((KINGDOM, 700), **four_weeks), season=25, seasons=(SEASON, 25))
    )
    tracker = KvkTracker(db, api, clock=clock)
    # The worker has followed it before, until day 2 of season 24.
    tracker._backfilled.add(KINGDOM)
    half = pairs(pair(points=(100, 90), observed=stamp("2026-12-01T06:00")))
    await tracker.store.save_matchup(parse_matchup(KINGDOM, half))
    async with db.session() as session:
        await session.execute(update(KvkSeason).values(updated_at=at("2026-12-01T06:00")))

    await set_kingdom(db, 2, OPPONENT)
    await tracker.run_once()  # Nobody follows it: another kingdom is read.
    await set_kingdom(db, 1, KINGDOM)
    clock.now += timedelta(hours=7)
    await tracker.run_once()

    newest, older = await tracker.store.seasons(KINGDOM)
    assert (newest.season, newest.opponent, older.season) == (25, 700, SEASON)
    assert (older.prep["points"], older.prep["opponentPoints"]) == TOTALS
    # Once: the row is newer than the event now.
    asked = len([call for call in api.names("pairs") if call[2].get("season") == SEASON])
    clock.now += timedelta(hours=7)
    await tracker.run_once()
    assert len([call for call in api.names("pairs") if call[2].get("season") == SEASON]) == asked
