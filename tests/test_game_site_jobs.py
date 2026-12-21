"""The bot's side of the site's game pages and event pings: what a member may have fetched,
and a manager's pings checked against Discord as in /calendar."""

import asyncio
import json
from datetime import datetime, timedelta, UTC

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import GameDataSnapshot, ScheduledReminder
from handlers.game_site_jobs import GameSiteJobs
from services import game_snapshots
from services.calendar_ping_service import CalendarPingService
from services.kingshot_calendar_service import CalendarEvent, KingdomCalendar, KingdomNotTrackedError
from services.leaderboard_service import BOARDS_BY_TYPE, BoardEntry, BoardSnapshot
from services.site_jobs import DONE, FAILED, GAME_REFRESH, MANAGER_KINDS, SAVE_CALENDAR_PINGS
from tests.test_site_manager_jobs import (
    ADMIN,
    BANNED,
    GIFTS,
    GUILD,
    KINGDOM,
    LOCKED,
    MEMBER,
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


class Boards:
    def __init__(self):
        self.named = 0

    async def get_board(self, board, kingdom):
        entries = [BoardEntry(rank=1, id=5, value=772_550_000.0, text="772.55M", name="Top", tag="FKN")]
        return BoardSnapshot(board=board, kingdom=kingdom, entries=entries)

    async def name_alliances(self, snapshot, entries):
        self.named += 1


@pytest_asyncio.fixture
async def world():
    world = World()
    await world.settings.update_for_guild(
        GUILD, kingdom_id=KINGDOM, time_zone="Europe/Kyiv", manager_role_id=STEWARD_ROLE
    )
    world.game_calendar = Calendar()
    world.boards = Boards()
    world.pings = CalendarPingService(world.db, world.game_calendar)
    world.store = game_snapshots.SnapshotStore(world.db)
    GameSiteJobs(
        world.jobs, store=world.store, calendar_service=world.game_calendar, kvk_service=Kvk(),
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
async def test_the_servers_own_kingdom_only_and_only_for_its_members(world):
    other = await world.ask(GAME_REFRESH, MEMBER, {"what": "kvk", "kingdom": KINGDOM + 1})
    assert (other.status, other.error) == (FAILED, "other_kingdom")
    stranger = await world.ask(GAME_REFRESH, STRANGER, {"what": "kvk", "kingdom": KINGDOM})
    assert (stranger.status, stranger.error) == (FAILED, "not_member")
    banned = await world.ask(GAME_REFRESH, BANNED, {"what": "kvk", "kingdom": KINGDOM})
    assert banned.error == "forbidden"
    nonsense = await world.ask(GAME_REFRESH, MEMBER, {"what": "kvk", "kingdom": "830; drop"})
    assert nonsense.error == "invalid"
    board = await world.ask(GAME_REFRESH, MEMBER, {"what": "leaderboard", "board": 999, "kingdom": None})
    assert board.error == "invalid"


@pytest.mark.asyncio
async def test_kvk_rankings_and_failures_are_saved(world):
    await world.ask(GAME_REFRESH, MEMBER, {"what": "kvk", "kingdom": KINGDOM})
    payload, _ = snapshot(world, f"kvk:{KINGDOM}")
    assert payload["wins"] == 1 and payload["history"] == [
        {"season": 7, "title": "KvK 7", "date": None, "opponent": 795, "side": "attacker", "prep": "win",
         "castle": "win", "castleCaptured": True, "prepPoints": None, "opponentPrepPoints": None}
    ]
    assert payload["details"] is None

    failed = await world.ask(GAME_REFRESH, MEMBER, {"what": "kvk-compare", "kingdom": KINGDOM, "opponent": 795})
    assert failed.status == DONE and failed.result["ok"] is False
    assert snapshot(world, f"kvk-compare:{KINGDOM}:795") == (None, "unavailable")

    alliances = await world.ask(GAME_REFRESH, MEMBER, {"what": "leaderboard", "board": 1, "kingdom": None})
    assert alliances.result == {"key": "leaderboard:1:all", "ok": True}
    payload, _ = snapshot(world, "leaderboard:1:all")
    assert payload["name"] == BOARDS_BY_TYPE[1].name and payload["entries"][0]["tag"] == "FKN"
    assert world.boards.named == 1

    world.game_calendar.untracked = True
    world.settings.invalidate()
    await world.settings.update_for_guild(GUILD, kingdom_id=KINGDOM + 5)
    await world.ask(GAME_REFRESH, MEMBER, {"what": "calendar", "kingdom": KINGDOM + 5})
    assert snapshot(world, f"calendar:{KINGDOM + 5}") == (None, "not_tracked")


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
