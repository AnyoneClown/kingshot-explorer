"""KvK details from the KingShot Data API: parsing, what is kept, and when the worker asks.

The API is a fake that records every call; the database is SQLite."""

import json
import asyncio
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace

import pytest

from db.models import Base, GuildConfiguration, KvkSeason
from services.kingshot_calendar_service import CalendarStatus
from services.kingshot_data_service import DataUnavailable
from services.kvk_tracker import (
    KvkDetails,
    KvkRecord,
    KvkSeasonStore,
    KvkTracker,
    Matchup,
    add_prep_points,
    details_payload,
    fill_result,
    parse_board,
    parse_matchup,
    parse_prep,
)
from tests.sqlite_helpers import SqliteDb

KINGDOM, OPPONENT, SEASON = 217, 1, 24
# Season 24 as the API sent it: preparation from 30 Nov, the battle on 5 Dec at 10:00 UTC.
STAGES = [1795737600, 1795824000, 1795910400, 1795996800, 1796464800, 1796508000, 1796688000]
DAY_ENDS = [1796083200, 1796169600, 1796256000, 1796342400, 1796464800]


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def ledger_matchup(*, winner=None, prep_observed=1796461218, observed=1796464822, with_prep=True):
    prep = {
        "leader_kid": 217,
        "margin": 1123759189,
        "per_stage": [
            {"leader_kid": 217, "points": {"1": 1551286056, "217": 1630889619}, "stage": 1},
            {"leader_kid": 1, "points": {"1": 1369023561, "217": 1320492367}, "stage": 2},
        ],
        "sub_stage_idx": 5,
        "sub_stage_ts": DAY_ENDS,
        "totals": {"1": 8658226782, "217": 9781985971},
    }
    return {
        "season": SEASON,
        "stage": 5,
        "stage_ts": STAGES,
        "group_id": 13,
        "state": 1,
        "kids": [1, 217],
        "attack_side_kid": 217,
        "winner_kid": winner,
        "prep": prep if with_prep else None,
        "observed_at": observed,
        "observed_from": [1, 217],
        "prep_observed_at": prep_observed,
    }


def board(rtype, entries):
    return {"rtype": rtype, "kid": KINGDOM, "opponent_kid": OPPONENT, "count": len(entries), "entries": entries}


def make_db():
    db = SqliteDb()
    Base.metadata.create_all(db.engine, tables=[GuildConfiguration.__table__, KvkSeason.__table__])
    return db


async def set_kingdom(db, guild_id, kingdom):
    async with db.session() as session:
        session.add(GuildConfiguration(guild_id=guild_id, kingdom_id=kingdom))


class FakeApi:
    """The KingShot Data API: answers from ``answers``, every call kept in ``calls``."""

    def __init__(self, **answers):
        self.answers = answers
        self.calls = []

    def _answer(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))
        value = self.answers.get(name)
        if callable(value):
            value = value(*args, **kwargs)
        if value is None:
            return {"success": False, "error_code": "HTTP_ERROR"}
        return {"success": True, "data": value}

    async def get_kvk_matchups(self, **kwargs):
        return self._answer("matchups", **kwargs)

    async def get_kingdom_kvk(self, kid, *, refresh=False):
        return self._answer("kvk", kid, refresh=refresh)

    async def get_kingdom_kvk_prep(self, kid, *, refresh=False):
        return self._answer("prep", kid, refresh=refresh)

    async def get_kvk_leaderboard(self, kid, *, rtype, limit=100):
        return self._answer("board", kid, rtype=rtype, limit=limit)

    async def resolve_players(self, uids):
        self.calls.append(("players", tuple(uids), {}))
        player = self.answers.get("player")
        if player is None:
            raise DataUnavailable("no answer")
        return {str(uid): profile for uid in uids if (profile := player(uid) if callable(player) else player)}

    def names(self, *wanted):
        return [call for call in self.calls if call[0] in wanted]


class Calendar:
    def __init__(self, status):
        self.status = status

    async def get_calendar(self, kingdom):
        return SimpleNamespace(kvk=self.status)


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


# --- parsing ------------------------------------------------------------------------------


def test_a_ledger_pairing_is_read_from_the_kingdoms_side():
    matchup = parse_matchup(KINGDOM, ledger_matchup())

    assert (matchup.season, matchup.opponent, matchup.attack_side, matchup.winner) == (24, 1, 217, None)
    assert matchup.prep["points"] == 9781985971 and matchup.prep["opponentPoints"] == 8658226782
    assert matchup.prep["margin"] == 9781985971 - 8658226782
    assert matchup.prep["days"][1] == {"day": 2, "points": 1320492367, "opponentPoints": 1369023561, "leader": 1}
    assert matchup.prep["dayEnds"] == DAY_ENDS
    # The other side sees the same numbers the other way round.
    assert parse_matchup(OPPONENT, ledger_matchup()).prep["points"] == 8658226782
    assert parse_matchup(999, ledger_matchup()) is None


def test_the_flat_prep_answer_gives_the_same_shape():
    prep = parse_prep(KINGDOM, OPPONENT, {
        "points": 30, "opponent_points": 50, "leader_kid": 1,
        "per_stage": [{"stage": 1, "points": 30, "opponent_points": 50, "leader_kid": 1}],
    })

    assert prep["points"] == 30 and prep["opponentPoints"] == 50 and prep["margin"] == 20
    assert prep["days"] == [{"day": 1, "points": 30, "opponentPoints": 50, "leader": 1}]
    assert parse_prep(KINGDOM, OPPONENT, {"kid": 217, "stage_ts": STAGES}) is None


def test_a_board_of_another_pairing_or_without_entries_is_not_kept():
    entries = [{"rank": 2, "uid": 5, "kid": 1, "score": 9}, {"rank": 1, "uid": 4, "kid": 217, "score": 10}]

    assert [entry["uid"] for entry in parse_board(KINGDOM, OPPONENT, board(1, entries))] == [4, 5]
    assert parse_board(KINGDOM, 831, board(1, entries)) is None
    assert parse_board(KINGDOM, OPPONENT, board(1, [])) is None


def test_the_phase_and_the_preparation_day_follow_the_stage_times():
    record = KvkRecord.from_matchup(parse_matchup(KINGDOM, ledger_matchup()))

    assert record.phase(at("2026-11-29T12:00")) == "matchmaking"
    assert (record.phase(at("2026-12-01T05:00")), record.prep_day(at("2026-12-01T05:00"))) == ("preparation", 2)
    assert record.prep_day(at("2026-12-05T09:59")) == 5
    assert record.phase(at("2026-12-05T12:00")) == "battle"
    assert record.phase(at("2026-12-07T00:00")) == "after"
    assert record.phase(at("2026-12-09T00:00")) == "ended"


# --- what is kept -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_older_report_fills_gaps_but_never_overwrites_or_wipes():
    store = KvkSeasonStore(make_db())
    await store.save_matchup(parse_matchup(KINGDOM, ledger_matchup(winner=217, observed=1796500000)))
    # An older observation, without the winner and with older points.
    older = ledger_matchup(winner=None, observed=1796400000, prep_observed=1796300000)
    older["attack_side_kid"] = 1
    older["prep"]["totals"] = {"1": 1, "217": 2}
    await store.save_matchup(parse_matchup(KINGDOM, older))

    [kept] = await store.seasons(KINGDOM)
    assert (kept.winner, kept.attack_side, kept.opponent) == (217, 217, 1)
    assert kept.prep["points"] == 9781985971
    assert kept.observed_at == at("2026-12-05T10:00") + timedelta(seconds=1796500000 - 1796464800)
    assert kept.battle_at == at("2026-12-05T10:00")

    # A newer report without points keeps the ones on record.
    await store.save_matchup(parse_matchup(KINGDOM, ledger_matchup(winner=217, observed=1796600000, with_prep=False)))
    [kept] = await store.seasons(KINGDOM)
    assert kept.prep["points"] == 9781985971


# --- the worker's passes ------------------------------------------------------------------


def preparation_api():
    stale = ledger_matchup(prep_observed=int(at("2026-12-01T02:00").timestamp()))
    return FakeApi(
        matchups=lambda **kwargs: {"season": SEASON, "seasons": [SEASON], "matchups": [stale]},
        prep={"kid": KINGDOM, "opponent_kid": OPPONENT, "season": SEASON, "points": 7, "opponent_points": 5,
              "leader_kid": KINGDOM, "per_stage": [{"stage": 1, "points": 7, "opponent_points": 5, "leader_kid": KINGDOM}]},
        board=lambda kid, rtype, limit: board(rtype, [
            {"rank": 1, "uid": 100 + rtype, "kid": KINGDOM, "score": 50},
            {"rank": 2, "uid": 200 + rtype, "kid": OPPONENT, "score": 40},
        ]),
        player=lambda uid: {"name": f"P{uid}", "alliance": {"abbr": "ABC"}},
    )


@pytest.mark.asyncio
async def test_during_preparation_the_points_and_the_days_top_are_kept_without_asking_twice():
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    await set_kingdom(db, 2, KINGDOM)  # two servers of one kingdom: followed once
    api = preparation_api()
    clock = Clock(at("2026-12-01T05:00"))  # day 2; the ledger's points are three hours old
    tracker = KvkTracker(db, api, Calendar(None), clock=clock)

    await tracker.run_once()

    assert api.names("prep") == [("prep", (KINGDOM,), {"refresh": True})]
    boards = [(call[2]["rtype"]) for call in api.names("board")]
    assert sorted(boards) == [1, 2]  # the running day, and day 1 which is over
    [kept] = await tracker.store.seasons(KINGDOM)
    assert kept.prep["points"] == 7 and kept.prep_observed_at == clock.now
    assert kept.boards["2"]["final"] is False and kept.boards["1"]["final"] is True
    assert kept.boards["1"]["entries"][0] == {"rank": 1, "uid": 101, "kingdom": KINGDOM, "score": 50, "name": "P101", "tag": "ABC"}

    # Fifteen minutes later only the ledger is read again.
    clock.now += timedelta(minutes=15)
    live_before = len(api.names("prep", "board", "kvk"))
    await tracker.run_once()
    assert len(api.names("prep", "board", "kvk")) == live_before
    assert len(api.names("matchups")) == 2


@pytest.mark.asyncio
async def test_off_season_a_new_pairing_is_looked_for_only_when_the_calendar_says_kvk_is_near():
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    clock = Clock(at("2026-12-20T00:00"))
    api = FakeApi(matchups={"season": SEASON, "seasons": [SEASON], "matchups": []}, kvk=None)
    far = CalendarStatus(kind="kvk", phase="countdown", phase_name="", target=clock.now + timedelta(days=10))

    await KvkTracker(db, api, Calendar(far), clock=clock).run_once()
    assert api.names("kvk") == []

    near = CalendarStatus(kind="kvk", phase="countdown", phase_name="", target=clock.now + timedelta(days=2))
    tracker = KvkTracker(db, api, Calendar(near), clock=clock)
    await tracker.run_once()
    await tracker.run_once()
    assert api.names("kvk") == [("kvk", (KINGDOM,), {"refresh": False})]


@pytest.mark.asyncio
async def test_after_the_event_each_days_top_is_kept_once_and_the_result_asked_for():
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    api = preparation_api()
    api.answers["matchups"] = lambda **kwargs: {"season": SEASON, "seasons": [21, SEASON], "matchups": [
        ledger_matchup() if kwargs.get("season") in (None, SEASON) else dict(ledger_matchup(), season=21)
    ]}
    api.answers["kvk"] = dict(ledger_matchup(winner=KINGDOM, with_prep=False), kid=KINGDOM, opponent_kid=OPPONENT)
    clock = Clock(at("2026-12-08T12:00"))  # the event ended twelve hours ago
    next_kvk = CalendarStatus(kind="kvk", phase="countdown", phase_name="", target=clock.now + timedelta(days=20))
    tracker = KvkTracker(db, api, Calendar(next_kvk), clock=clock)

    await tracker.run_once()
    await tracker.run_once()

    assert sorted(call[2]["rtype"] for call in api.names("board")) == [1, 2, 3, 4, 5]
    assert api.names("kvk") == [("kvk", (KINGDOM,), {"refresh": True})]
    seasons = await tracker.store.seasons(KINGDOM)
    assert [record.season for record in seasons] == [24, 21]  # the older season the ledger still has
    assert seasons[0].winner == KINGDOM
    assert all(board["final"] for board in seasons[0].boards.values())


# --- reading it back ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_kingdom_nobody_follows_is_read_from_the_ledger_once_in_a_while():
    api = FakeApi(matchups={"season": SEASON, "seasons": [SEASON], "matchups": [ledger_matchup()]})
    clock = Clock(at("2026-12-09T00:00"))
    details = KvkDetails(make_db(), api, clock=clock)

    first = await details.seasons(KINGDOM)
    again = await details.seasons(KINGDOM)

    assert [record.opponent for record in first] == [OPPONENT] and again == first
    assert len(api.names("matchups")) == 1


def test_kingshot_net_history_gets_the_prep_points_of_the_same_kvk():
    record = KvkRecord.from_matchup(parse_matchup(KINGDOM, ledger_matchup()))
    history = [
        {"season_date": "2026-12-05", "opponent": OPPONENT},
        {"season_date": "2026-11-07", "opponent": 67},
        {"season_date": "2026-12-05", "opponent": 999},
    ]

    add_prep_points(history, [record])

    assert history[0]["prepPoints"] == 9781985971 and history[0]["opponentPrepPoints"] == 8658226782
    assert "prepPoints" not in history[1] and "prepPoints" not in history[2]


def test_the_castle_result_comes_from_kingshot_net_when_the_api_has_none():
    record = KvkRecord.from_matchup(parse_matchup(KINGDOM, ledger_matchup()))
    record.winner = None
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
    record = KvkRecord.from_matchup(parse_matchup(KINGDOM, ledger_matchup()))
    record.boards = {"1": {"capturedAt": "x", "final": True, "entries": [{"rank": 1, "uid": 4}]}}

    payload = details_payload(record, at("2026-12-01T05:00"))

    assert payload["phase"] == "preparation" and payload["prepDay"] == 2
    assert payload["battleAt"] == "2026-12-05T10:00:00+00:00"
    assert payload["boards"]["1"]["entries"] == [{"rank": 1, "uid": 4}]
    json.dumps(payload)
    assert details_payload(None) is None


def test_a_matchup_without_stage_times_has_no_phase():
    record = KvkRecord.from_matchup(Matchup(kingdom=KINGDOM, season=SEASON))
    assert record.phase(at("2026-12-01T00:00")) == "unknown" and record.day_ends() == []


@pytest.mark.asyncio
async def test_a_finished_days_top_saved_without_names_gets_them_later():
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    api = preparation_api()
    named = api.answers["player"]
    api.answers["player"] = lambda uid: {"uid": uid, "name": None}  # the gateway's empty answer
    clock = Clock(at("2026-12-01T05:00"))
    tracker = KvkTracker(db, api, Calendar(None), clock=clock)
    await tracker.run_once()
    [kept] = await tracker.store.seasons(KINGDOM)
    assert kept.boards["1"]["final"] and "name" not in kept.boards["1"]["entries"][0]

    api.answers["player"] = named
    clock.now += timedelta(hours=7)
    boards_before = len([call for call in api.names("board") if call[2]["rtype"] == 1])
    await tracker.run_once()
    await tracker.run_once()

    [kept] = await tracker.store.seasons(KINGDOM)
    assert kept.boards["1"]["final"] and kept.boards["1"]["entries"][0]["name"] == "P101"
    # The day itself is not read again: the game may no longer serve it.
    assert len([call for call in api.names("board") if call[2]["rtype"] == 1]) == boards_before


@pytest.mark.asyncio
async def test_older_seasons_that_could_not_be_read_are_asked_for_again():
    db = make_db()
    await set_kingdom(db, 1, KINGDOM)
    down = [True]

    def matchups(season=None, **_):
        if season == 21 and down[0]:
            return None
        return {"season": SEASON, "seasons": [21, SEASON], "matchups": [dict(ledger_matchup(), season=season or SEASON)]}

    api = FakeApi(matchups=matchups)
    clock = Clock(at("2026-12-20T00:00"))
    tracker = KvkTracker(db, api, Calendar(CalendarStatus(
        kind="kvk", phase="countdown", phase_name="", target=clock.now + timedelta(days=10)
    )), clock=clock)

    await tracker.run_once()
    assert [record.season for record in await tracker.store.seasons(KINGDOM)] == [24]
    down[0] = False
    clock.now += timedelta(hours=7)
    await tracker.run_once()
    assert [record.season for record in await tracker.store.seasons(KINGDOM)] == [24, 21]


@pytest.mark.asyncio
async def test_a_failed_ledger_is_forgotten_soon_and_a_slow_one_is_not_waited_for(monkeypatch):
    answers = FakeApi(matchups=None)
    clock = Clock(at("2026-12-09T00:00"))
    details = KvkDetails(make_db(), answers, clock=clock)
    assert await details.seasons(KINGDOM) == [] and await details.seasons(KINGDOM) == []
    assert len(answers.calls) == 1

    answers.answers["matchups"] = {"season": SEASON, "seasons": [SEASON], "matchups": [ledger_matchup()]}
    clock.now += timedelta(seconds=61)
    assert [record.season for record in await details.seasons(KINGDOM)] == [SEASON]

    monkeypatch.setattr("services.kvk_tracker.LEDGER_WAIT_SECONDS", 0.01)
    go, calls = asyncio.Event(), []

    class SlowApi:
        async def get_kvk_matchups(self, **kwargs):
            calls.append(kwargs)
            await go.wait()
            return {"success": True, "data": answers.answers["matchups"]}

    slow = KvkDetails(make_db(), SlowApi(), clock=clock)
    patient = asyncio.create_task(slow.seasons(KINGDOM, wait=5))  # The site's job.
    assert await asyncio.gather(slow.seasons(KINGDOM), slow.seasons(KINGDOM)) == [[], []]
    go.set()
    assert [record.season for record in await patient] == [SEASON]
    # One request for all who asked, and its late answer serves the next.
    assert [record.season for record in await slow.seasons(KINGDOM)] == [SEASON] and len(calls) == 1


@pytest.mark.asyncio
async def test_a_kingdom_no_longer_followed_still_shows_its_new_kvk():
    db = make_db()
    api = FakeApi(matchups={"season": 25, "seasons": [24, 25], "matchups": [dict(ledger_matchup(), season=25)]})
    clock = Clock(at("2026-12-10T00:00"))
    details = KvkDetails(db, api, clock=clock)
    await details.store.save_matchup(parse_matchup(KINGDOM, ledger_matchup()))

    assert [record.season for record in await details.seasons(KINGDOM)] == [24] and api.calls == []
    clock.now += timedelta(days=30)
    assert [record.season for record in await details.seasons(KINGDOM)] == [25, 24]
