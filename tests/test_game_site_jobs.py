"""The bot's side of the site's game pages and event pings: what a member may have fetched,
and a manager's pings checked against Discord as in /calendar."""

import asyncio
import json
from datetime import datetime, timedelta, UTC

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import GameDataSnapshot, RegisteredPlayer, ScheduledReminder
from handlers.game_site_jobs import GameSiteJobs
from services import game_snapshots
from services.calendar_ping_service import CalendarPingService
from services.event_boards_service import EventBoard, EventBoards, EventEntry
from services.kvk_forecast_service import KvkForecast
from services.kingshot_calendar_service import CalendarEvent, KingdomCalendar, KingdomNotTrackedError
from services.leaderboard_service import BOARDS_BY_TYPE, BoardEntry, BoardSnapshot
from services.player_history_service import PlayerHistory, Reading
from services.site_jobs import DONE, FAILED, GAME_REFRESH, MANAGER_KINDS, SAVE_CALENDAR_PINGS
from services.transfer_service import NextTransfer
from tests.test_site_manager_jobs import (
    ADMIN,
    BANNED,
    GIFTS,
    GUILD,
    KINGDOM,
    LOCKED,
    MEMBER,
    OTHER_GUILD,
    QUIET,
    STEWARD,
    STEWARD_ROLE,
    STRANGER,
    World,
)

NOW = datetime.now(UTC).replace(microsecond=0)
START = NOW + timedelta(hours=3)


class Calendar:
    def __init__(self):
        self.calls, self.untracked = 0, False

    async def get_calendar(self, kingdom):
        self.calls += 1
        if self.untracked:
            raise KingdomNotTrackedError(kingdom)
        event = CalendarEvent(key="castle-battle", title="Castle Battle", category="WAR", start=START,
                              end=START + timedelta(hours=6))
        return KingdomCalendar(kingdom=kingdom, fetched_at=NOW, current_week=2, events=(event,))


class Kvk:
    async def get_kingdom_stats(self, kingdom):
        history = [{"season_id": 7, "title": "KvK 7", "opponent": 795, "side": "attacker", "result": "win",
                    "prepResult": "win", "castleResult": "win", "castle_captured": True, "raw": "dropped"}]
        return {"success": True, "data": {"kingdom": kingdom, "wins": 1, "losses": 0, "winRate": 100.0,
                                          "history": history, "pagination": {"x": 1}}}

    async def compare_kingdoms(self, a, b):
        return {"success": False, "message": "down"}


class Forecast:
    """``KvkForecastService``: what it knows about the next KvK, or None."""

    def __init__(self):
        self.next = None

    async def next_kvk(self, kingdom, *, wait=None):
        return self.next


class Boards:
    """Rankings with one row; ``answer`` replaces it (an error, an empty board)."""

    def __init__(self):
        self.answer = {}

    async def get_board(self, board, kingdom):
        if self.answer:
            return BoardSnapshot(board=board, kingdom=kingdom, **self.answer)
        entry = BoardEntry(rank=1, value=772_550_000.0, text="772.55M", name="Top", tag="FKN")
        if board.alliance:
            entry.alliance_id = 83900004
            return BoardSnapshot(board=board, kingdom=kingdom, entries=[entry])
        entry.player_id = "125276803"
        return BoardSnapshot(board=board, kingdom=kingdom, entries=[entry], fetched_at=NOW)


@pytest_asyncio.fixture
async def world():
    world = World()
    await world.settings.update_for_guild(
        GUILD, kingdom_id=KINGDOM, time_zone="Europe/Kyiv", manager_role_id=STEWARD_ROLE
    )
    world.game_calendar = Calendar()
    world.boards = Boards()
    world.forecast = Forecast()
    world.pings = CalendarPingService(world.db, world.game_calendar)
    world.store = game_snapshots.SnapshotStore(world.db)
    GameSiteJobs(
        world.jobs, store=world.store, calendar_service=world.game_calendar, kvk_service=Kvk(),
        kvk_forecast=world.forecast,
        leaderboard_service=world.boards, ping_service=world.pings, guild_configuration_service=world.settings,
    ).register(world.runner)
    return world


def snapshot(world, key):
    with Session(world.db.engine) as session:
        row = session.get(GameDataSnapshot, key)
        return None if row is None else (json.loads(row.payload) if row.payload else None, row.error)


def test_any_member_may_refresh_game_data_and_only_managers_set_pings():
    assert GAME_REFRESH not in MANAGER_KINDS and SAVE_CALENDAR_PINGS in MANAGER_KINDS


@pytest.mark.asyncio
async def test_a_member_has_the_servers_calendar_fetched_once_while_it_is_fresh(world):
    job = await world.ask(GAME_REFRESH, MEMBER, {"what": "calendar", "kingdom": KINGDOM})
    assert job.status == DONE and job.result == {"key": f"calendar:{KINGDOM}", "ok": True}
    payload, error = snapshot(world, f"calendar:{KINGDOM}")
    assert error is None and payload["kingdom"] == KINGDOM and payload["currentWeek"] == 2
    [event] = payload["events"]
    assert event["slot"] == "castle-battle" and event["title"] == "Castle Battle" and event["category"] == "WAR"
    # Read back for the ping choices of the site.
    assert game_snapshots.calendar_from_payload(payload).events[0].start == START

    await world.ask(GAME_REFRESH, MEMBER, {"what": "calendar", "kingdom": KINGDOM})
    assert world.game_calendar.calls == 1


@pytest.mark.asyncio
async def test_the_calendar_copy_carries_the_kingdoms_group_in_the_next_transfer(world):
    class Transfers:
        found = NextTransfer(759, 927, power_limit=585_000_000, power_limit_expected=True, place=84, places=169)
        asked = []

        async def beside(self, kingdom, status, *, wait=None):
            self.asked.append((kingdom, status))
            return self.found

    GameSiteJobs(
        world.jobs, store=world.store, calendar_service=world.game_calendar, kvk_service=None,
        transfer_service=Transfers(), leaderboard_service=None, ping_service=world.pings,
        guild_configuration_service=world.settings,
    ).register(world.runner)

    await world.ask(GAME_REFRESH, MEMBER, {"what": "calendar", "kingdom": KINGDOM})
    payload, _ = snapshot(world, f"calendar:{KINGDOM}")
    assert payload["transferGroup"] == {
        "firstKingdom": 759, "lastKingdom": 927, "kingdomsExpected": False, "powerLimit": 585_000_000,
        "powerLimitExpected": True, "place": 84, "places": 169, "leadingChance": None,
    }
    assert Transfers.asked == [(KINGDOM, None)]
    # Without it the page has the calendar all the same.
    calendar = await world.game_calendar.get_calendar(KINGDOM)
    assert game_snapshots.calendar_payload(calendar)["transferGroup"] is None


@pytest.mark.asyncio
async def test_the_servers_own_kingdom_only_and_only_for_its_members(world):
    other = await world.ask(GAME_REFRESH, MEMBER, {"what": "kvk", "kingdom": KINGDOM + 1})
    assert (other.status, other.error) == (FAILED, "other_kingdom")
    stranger = await world.ask(GAME_REFRESH, STRANGER, {"what": "kvk", "kingdom": KINGDOM})
    assert (stranger.status, stranger.error) == (FAILED, "not_member")
    banned = await world.ask(GAME_REFRESH, BANNED, {"what": "kvk", "kingdom": KINGDOM})
    assert banned.error == "forbidden"
    nonsense = await world.ask(GAME_REFRESH, MEMBER, {"what": "kvk", "kingdom": "830; drop"})
    assert nonsense.error == "invalid"
    ranking = await world.ask(GAME_REFRESH, MEMBER, {"what": "leaderboard", "board": 3, "kingdom": KINGDOM + 1})
    assert ranking.error == "other_kingdom"


@pytest.mark.asyncio
async def test_kvk_rankings_and_failures_are_saved(world):
    await world.ask(GAME_REFRESH, MEMBER, {"what": "kvk", "kingdom": KINGDOM})
    payload, _ = snapshot(world, f"kvk:{KINGDOM}")
    assert payload["wins"] == 1 and payload["history"] == [
        {"season": 7, "title": "KvK 7", "date": None, "opponent": 795, "side": "attacker", "prep": "win",
         "castle": "win", "castleCaptured": True, "prepPoints": None, "opponentPrepPoints": None}
    ]
    assert payload["details"] is None and payload["forecast"] is None

    failed = await world.ask(GAME_REFRESH, MEMBER, {"what": "kvk-compare", "kingdom": KINGDOM, "opponent": 795})
    assert failed.status == DONE and failed.result["ok"] is False
    assert snapshot(world, f"kvk-compare:{KINGDOM}:795") == (None, "unavailable")

    players = await world.ask(GAME_REFRESH, MEMBER, {"what": "leaderboard", "board": 3, "kingdom": KINGDOM})
    assert players.result == {"key": f"leaderboard:3:{KINGDOM}", "ok": True}
    payload, _ = snapshot(world, f"leaderboard:3:{KINGDOM}")
    row = {"rank": 1, "name": "Top", "tag": "FKN", "text": "772.55M", "value": 772_550_000.0}
    # The Governor ID is what the page finds the visitor's own accounts by, and the time is the
    # source's: the copy may be new and the ranking a day old.
    assert payload == {
        "board": 3, "name": "Personal Power", "unit": "power", "alliance": False, "kingdom": KINGDOM,
        "fetchedAt": NOW.isoformat(), "entries": [{**row, "playerId": "125276803"}],
    }
    await world.ask(GAME_REFRESH, MEMBER, {"what": "leaderboard", "board": 1, "kingdom": KINGDOM})
    payload, _ = snapshot(world, f"leaderboard:1:{KINGDOM}")
    assert payload["name"] == BOARDS_BY_TYPE[1].name and payload["fetchedAt"] is None and payload["entries"] == [row]

    world.game_calendar.untracked = True
    world.settings.invalidate()
    await world.settings.update_for_guild(GUILD, kingdom_id=KINGDOM + 5)
    await world.ask(GAME_REFRESH, MEMBER, {"what": "calendar", "kingdom": KINGDOM + 5})
    assert snapshot(world, f"calendar:{KINGDOM + 5}") == (None, "not_tracked")


@pytest.mark.asyncio
async def test_the_kvk_copy_carries_the_next_kvk_until_its_draw(world):
    world.forecast.next = KvkForecast(
        kingdom=KINGDOM, draw_at=datetime(2026, 12, 27, tzinfo=UTC), battle_at=datetime(2027, 1, 2, 10, tzinfo=UTC),
        lowest=588, highest=927, closest=(621, 699),
    )
    job = await world.ask(GAME_REFRESH, MEMBER, {"what": "kvk", "kingdom": KINGDOM})
    assert job.status == DONE and job.result["ok"] is True
    payload, _ = snapshot(world, f"kvk:{KINGDOM}")
    assert payload["forecast"] == {
        "drawAt": "2026-12-27T00:00:00+00:00", "prepStart": "2026-12-28T00:00:00+00:00",
        "battleAt": "2027-01-02T10:00:00+00:00", "lowest": 588, "highest": 927, "closest": [621, 699],
    }


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ({"empty": True, "fetched_at": NOW}, "empty"),
        # The words are for people in Discord; the page is told by the flags alone.
        ({"error": "There are no entries, no ranking and no luck."}, "unavailable"),
        ({"error": "No such kingdom.", "unknown_kingdom": True}, "not_tracked"),
    ],
)
@pytest.mark.asyncio
async def test_why_there_is_no_ranking_is_saved_for_the_page(world, answer, reason):
    world.boards.answer = answer
    job = await world.ask(GAME_REFRESH, MEMBER, {"what": "leaderboard", "board": 21, "kingdom": KINGDOM})
    assert job.status == DONE and job.result["ok"] is False
    assert snapshot(world, f"leaderboard:21:{KINGDOM}") == (None, reason)


@pytest.mark.parametrize("board, kingdom", [(3, None), (2, KINGDOM), (999, KINGDOM), (True, KINGDOM), (3, "all")])
@pytest.mark.asyncio
async def test_rankings_that_are_gone_are_not_fetched_nor_read_from_an_old_copy(world, board, kingdom):
    # All kingdoms together and Alliance Kills (2) were served until December 2026.
    request = {"what": "leaderboard", "board": board, "kingdom": kingdom}
    assert (await world.ask(GAME_REFRESH, MEMBER, request)).error == "invalid"
    assert game_snapshots.key_for(request) is None
    assert game_snapshots.request_for(f"leaderboard:{board}:{'all' if kingdom is None else kingdom}") is None


class Events:
    """``EventBoardsService`` with one event, or the reason there is none."""

    def __init__(self):
        self.asked, self.error = [], ""

    async def get_boards(self, kingdom, *, wait=None):
        self.asked.append(kingdom)
        if self.error:
            return EventBoards(kingdom, error=self.error)
        start = datetime(2026, 12, 23, tzinfo=UTC)
        board = EventBoard(2400013, "Officer Project", start, start + timedelta(days=2), start + timedelta(hours=15),
                           (EventEntry(1, 2752800, "Top", "kor", "125276803"),), top_200=94671)
        return EventBoards(kingdom, (board,))


@pytest.mark.asyncio
async def test_the_rankings_of_events_are_saved_in_one_copy(world):
    events = Events()
    GameSiteJobs(
        world.jobs, store=world.store, calendar_service=None, kvk_service=None, leaderboard_service=None,
        event_boards=events, ping_service=world.pings, guild_configuration_service=world.settings,
    ).register(world.runner)
    request = {"what": "event-boards", "kingdom": KINGDOM}

    other = await world.ask(GAME_REFRESH, MEMBER, {**request, "kingdom": KINGDOM + 1})
    assert (other.status, other.error) == (FAILED, "other_kingdom")
    stranger = await world.ask(GAME_REFRESH, STRANGER, request)
    assert stranger.error == "not_member" and events.asked == []

    job = await world.ask(GAME_REFRESH, MEMBER, request)
    assert job.status == DONE and job.result == {"key": f"event-boards:{KINGDOM}", "ok": True}
    payload, error = snapshot(world, f"event-boards:{KINGDOM}")
    assert error is None and payload == {
        "kingdom": KINGDOM,
        "events": [{
            "key": "2400013-1797984000", "name": "Officer Project", "start": "2026-12-23T00:00:00+00:00",
            "end": "2026-12-25T00:00:00+00:00", "capturedAt": "2026-12-23T15:00:00+00:00", "final": False,
            "top200": 94671, "ownPlayersOnly": False,
            "entries": [{"rank": 1, "name": "Top", "tag": "kor", "text": "2.75M", "value": 2752800, "playerId": "125276803"}],
        }],
    }
    await world.ask(GAME_REFRESH, MEMBER, request)
    assert events.asked == [KINGDOM]


@pytest.mark.parametrize("reason", ["unavailable", "not_tracked"])
@pytest.mark.asyncio
async def test_why_there_are_no_event_rankings_is_saved_for_the_page(world, reason):
    events = Events()
    events.error = reason
    GameSiteJobs(
        world.jobs, store=world.store, calendar_service=None, kvk_service=None, leaderboard_service=None,
        event_boards=events, ping_service=world.pings, guild_configuration_service=world.settings,
    ).register(world.runner)
    job = await world.ask(GAME_REFRESH, MEMBER, {"what": "event-boards", "kingdom": KINGDOM})
    assert job.status == DONE and job.result["ok"] is False
    assert snapshot(world, f"event-boards:{KINGDOM}") == (None, reason)


def test_every_ranking_has_one_address_and_is_kept_an_hour():
    for board in BOARDS_BY_TYPE:
        key = game_snapshots.board_key(board, KINGDOM)
        request = game_snapshots.request_for(key)
        assert request == {"what": "leaderboard", "board": board, "kingdom": KINGDOM}
        assert game_snapshots.key_for(request) == key and game_snapshots.ttl_of(key) == timedelta(hours=1)


@pytest.mark.asyncio
async def test_a_manager_sets_pings_from_the_site_as_in_discord(world):
    member = await world.ask(SAVE_CALENDAR_PINGS, MEMBER, {"channelId": GIFTS, "leadMinutes": 10, "events": ["castle-battle"]})
    assert (member.status, member.error) == (FAILED, "not_manager")

    saved = await world.ask(
        SAVE_CALENDAR_PINGS, ADMIN, {"channelId": str(GIFTS), "leadMinutes": 15, "roleId": None, "events": ["castle-battle"]}
    )
    assert saved.status == DONE, saved.message
    assert saved.result == {
        "saved": True, "events": ["castle-battle"], "channelId": str(GIFTS), "leadMinutes": 15, "roleId": None,
        "pings": ["@everyone"], "warnings": [],
    }
    with Session(world.db.engine) as session:
        [row] = session.scalars(select(ScheduledReminder)).all()
    assert row.channel_id == GIFTS and json.loads(row.role_names_json) == ["everyone"]
    assert row.reminder_time.replace(tzinfo=UTC) == START - timedelta(minutes=15)

    # Nobody is a choice, not a warning.
    silent = await world.ask(
        SAVE_CALENDAR_PINGS, ADMIN,
        {"channelId": str(GIFTS), "leadMinutes": 15, "roleId": None, "nobody": True, "events": ["castle-battle"]},
    )
    assert (silent.result["roleId"], silent.result["pings"], silent.result["warnings"]) == (None, [], [])
    with Session(world.db.engine) as session:
        [row] = session.scalars(select(ScheduledReminder)).all()
    assert json.loads(row.role_names_json) == ["nobody"]

    # The steward may not write in the locked channel, nor ping @everyone in the quiet one.
    locked = await world.ask(SAVE_CALENDAR_PINGS, STEWARD, {"channelId": LOCKED, "leadMinutes": 10, "events": ["castle-battle"]})
    assert (locked.status, locked.error) == (FAILED, "cannot_post")
    quiet = await world.ask(SAVE_CALENDAR_PINGS, STEWARD, {"channelId": QUIET, "leadMinutes": 10, "events": ["castle-battle"]})
    assert quiet.status == DONE and quiet.result["pings"] == []
    assert [warning["code"] for warning in quiet.result["warnings"]] == ["ping_dropped"]

    bad = await world.ask(SAVE_CALENDAR_PINGS, ADMIN, {"channelId": GIFTS, "leadMinutes": 11, "events": ["castle-battle"]})
    assert bad.error == "invalid_lead"
    gone = await world.ask(SAVE_CALENDAR_PINGS, ADMIN, {"channelId": 123, "leadMinutes": 10, "events": ["castle-battle"]})
    assert gone.error == "channel_gone"

    # Turning off posts nothing: it needs no usable channel, and keeps the rest for next time.
    off = await world.ask(SAVE_CALENDAR_PINGS, ADMIN, {"channelId": 123, "leadMinutes": 10, "events": []})
    assert off.status == DONE, off.message
    assert off.result["events"] == [] and off.result["channelId"] == str(QUIET)
    with Session(world.db.engine) as session:
        assert [row for row in session.scalars(select(ScheduledReminder)) if row.is_active] == []


@pytest.mark.asyncio
async def test_a_fetch_that_hangs_is_saved_as_unavailable_before_the_job_runs_out(world, monkeypatch):
    monkeypatch.setattr("handlers.game_site_jobs.FETCH_SECONDS", 0.01)

    async def hang(*_):
        await asyncio.sleep(60)

    world.boards.get_board = hang

    job = await world.ask(GAME_REFRESH, MEMBER, {"what": "leaderboard", "board": 3, "kingdom": KINGDOM})

    assert job.status == DONE and job.result["ok"] is False
    assert snapshot(world, f"leaderboard:3:{KINGDOM}") == (None, "unavailable")


class Histories:
    """``PlayerHistoryService``: whom it was asked about."""

    def __init__(self):
        self.asked, self.error = [], ""

    async def get_history(self, player_id):
        self.asked.append(player_id)
        return PlayerHistory(since=NOW - timedelta(days=90), until=NOW, readings=[Reading(NOW, 5, None)], error=self.error)


@pytest.mark.asyncio
async def test_a_players_history_is_fetched_only_for_an_account_on_the_servers_list(world):
    histories = Histories()
    GameSiteJobs(
        world.jobs, store=world.store, calendar_service=None, kvk_service=None, leaderboard_service=None,
        player_history=histories, ping_service=world.pings, guild_configuration_service=world.settings,
    ).register(world.runner)
    async with world.db.session() as session:
        for player_id, guild_id in (("1001", GUILD), ("1002", OTHER_GUILD), ("1003", None), ("1004", GUILD)):
            session.add(RegisteredPlayer(player_id=player_id, player_name="Gov", enabled=True, added_by_user_id=MEMBER,
                                         added_in_guild_id=guild_id))

    # Of another server, of none, and on nobody's list: the bot does not look them up for a member.
    for player_id in ("1002", "1003", "125276803"):
        refused = await world.ask(GAME_REFRESH, MEMBER, {"what": "player-history", "player": player_id})
        assert (refused.status, refused.error) == (FAILED, "not_on_list"), player_id
    stranger = await world.ask(GAME_REFRESH, STRANGER, {"what": "player-history", "player": "1001"})
    assert stranger.error == "not_member"
    nonsense = await world.ask(GAME_REFRESH, MEMBER, {"what": "player-history", "player": 1001})
    assert nonsense.error == "invalid"
    assert histories.asked == []

    done = await world.ask(GAME_REFRESH, MEMBER, {"what": "player-history", "player": "1001"})
    assert done.status == DONE and done.result == {"key": "player-history:1001", "ok": True}
    payload, error = snapshot(world, "player-history:1001")
    assert error is None and payload["readings"] == [{"at": NOW.isoformat(), "power": 5, "kills": None}]
    # The copy is good for a day.
    await world.ask(GAME_REFRESH, MEMBER, {"what": "player-history", "player": "1001"})
    assert histories.asked == ["1001"]

    histories.error = "empty"
    nothing = await world.ask(GAME_REFRESH, MEMBER, {"what": "player-history", "player": "1004"})
    assert nothing.status == DONE and nothing.result["ok"] is False
    assert snapshot(world, "player-history:1004") == (None, "empty")
