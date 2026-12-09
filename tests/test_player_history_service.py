"""A player's daily snapshot, taken from profiles the bot fetched anyway, and the growth it shows."""

from datetime import date, datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import PlayerSnapshot
from services import player_card_renderer as card_renderer
from services.kingshot_data_service import KingshotDataService
from services.player_history_service import Growth, PlayerHistoryService, Snapshot, growth_from, snapshot_values
from tests.sqlite_helpers import SqliteDb

NOW = datetime(2026, 12, 9, 15, 0, tzinfo=timezone.utc)
TODAY = NOW.date()
PROFILE = {"fid": 277720981, "uid": 85826384, "name": "Moonberry", "power": 940_162_000, "stove_lv": 42, "kid": 830}


class Clock:
    def __init__(self, value):
        self.value = value

    def now(self):
        return self.value


def rows(db):
    with Session(db.engine) as session:
        return [
            (row.player_id, row.day, row.power, row.town_center, row.kingdom)
            for row in session.scalars(select(PlayerSnapshot).order_by(PlayerSnapshot.day))
        ]


def test_a_profile_without_data_is_no_snapshot():
    assert snapshot_values(PROFILE) == ("277720981", 940_162_000, 42, 830)
    # The gateway sometimes answers with nulls: that is no data, not zero power.
    assert snapshot_values({"fid": None, "power": None, "name": None}) is None
    assert snapshot_values({"fid": 1, "power": 0}) is None
    assert snapshot_values({"error": "not found", "fid": 1, "power": 5}) is None
    assert snapshot_values(None) is None


@pytest.mark.asyncio
async def test_one_snapshot_a_day_and_a_year_kept():
    db, clock = SqliteDb(), Clock(NOW)
    history = PlayerHistoryService(db, clock=clock.now)
    with Session(db.engine) as session, session.begin():
        session.add(PlayerSnapshot(player_id="277720981", day=TODAY - timedelta(days=400), power=1, captured_at=NOW))
        session.add(PlayerSnapshot(player_id="other", day=TODAY - timedelta(days=400), power=1, captured_at=NOW))

    assert await history.record_profile(PROFILE)
    assert not await history.record_profile({**PROFILE, "power": 999_999_999_999})
    # Another process (the bot restarted) does not write a second row for the day either.
    assert not await PlayerHistoryService(db, clock=clock.now).record_profile({**PROFILE, "power": 5})
    assert [row for row in rows(db) if row[0] == "277720981"] == [("277720981", TODAY, 940_162_000, 42, 830)]
    # A player's rows older than a year go when the player's next row is written.
    assert [row[0] for row in rows(db)] == ["other", "277720981"]

    clock.value = NOW + timedelta(days=1)
    assert await history.record_profile({**PROFILE, "power": 950_000_000})
    assert [row[2] for row in rows(db) if row[0] == "277720981"] == [940_162_000, 950_000_000]


@pytest.mark.asyncio
async def test_the_data_service_hands_over_every_profile_it_fetches():
    db, clock = SqliteDb(), Clock(NOW)
    history = PlayerHistoryService(db, clock=clock.now)
    service = KingshotDataService(api_key="key", base_url="https://example.test")
    service._request = AsyncMock(
        side_effect=[
            {"success": True, "data": PROFILE},
            {"success": True, "data": {"fid": None, "power": None}},
            {"success": False, "error_code": "NOT_FOUND"},
        ]
    )
    service.add_profile_observer(history.observe)
    service.add_profile_observer(lambda profile: 1 / 0)  # a broken observer changes nothing

    assert (await service.get_player_by_fid("277720981"))["data"] == PROFILE
    await service.get_player("1")
    await service.get_player_by_fid("2")
    await history.wait()
    assert [row[0] for row in rows(db)] == ["277720981"]


def test_growth_is_measured_from_the_oldest_day_of_the_last_week():
    history = [
        Snapshot(TODAY - timedelta(days=9), 100, 30, 830),
        Snapshot(TODAY - timedelta(days=6), 800_000_000, 30, 830),
        Snapshot(TODAY - timedelta(days=2), 900_000_000, 30, 830),
        Snapshot(TODAY, 940_000_000, 30, 830),
    ]
    growth = growth_from(history, 1_000_000_000, TODAY)
    assert growth == Growth(200_000_000, 6) and growth.text == "+200M power in 6 days"
    assert growth_from(history[-1:], 1_000_000_000, TODAY) is None  # only today's
    assert growth_from(history, None, TODAY) is None
    assert Growth(-1_250_000, 1).text == "-1.25M power in 1 day"


@pytest.mark.asyncio
async def test_growth_reads_the_players_rows():
    db = SqliteDb()
    with Session(db.engine) as session, session.begin():
        session.add(PlayerSnapshot(player_id="7", day=date(2026, 12, 2), power=500, captured_at=NOW))
    history = PlayerHistoryService(db, clock=Clock(NOW).now)
    assert (await history.growth("7", 1_700)).text == "+1.2K power in 7 days"
    assert await history.growth("8", 1_700) is None


def test_the_player_card_shows_the_growth_line_above_the_gear():
    gear = [{"slot": 1, "equipid": 1005, "charms": [201, 201, 201]}]
    plain = card_renderer.render_player_card([], gear)
    grown = card_renderer.render_player_card([], gear, growth="+12.5M power in 7 days")
    fallen = card_renderer.render_player_card([], gear, growth="-3M power in 2 days", growth_up=False)
    size = card_renderer.decode_png(plain.png), card_renderer.decode_png(grown.png)
    assert size[1].height > size[0].height and size[1].width == size[0].width
    assert grown.gear_drawn == plain.gear_drawn and fallen.png != grown.png
    # Nothing to draw: no card, growth or not.
    assert card_renderer.render_player_card([], [], growth="+1M power in 7 days").png is None
