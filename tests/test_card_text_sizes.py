"""Every picture card stays readable on a phone: no text below ``MIN_TEXT_SIZE``."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PIL import ImageDraw

from services import calendar_card_renderer as calendar
from services import card_drawing
from services import gift_card_renderer as gift
from services import kvk_card_renderer as kvk
from services import ping_card_renderer as ping
from services import player_card_renderer as player
from services import ranking_card_renderer as ranking
from services import reminder_card_renderer as reminders
from services import scout_card_renderer as scout
from services.calendar_ping_service import PingItem
from services.hero_lineup import AssetDirs, Hero, HeroGear
from services.kingshot_calendar_service import CalendarEvent, build_digest, build_week

NOW = datetime(2026, 11, 11, 8, tzinfo=UTC)


def utc(day, hour=0, month=11):
    return datetime(2026, month, day, hour, tzinfo=UTC)


# Every kind of row the calendar cards draw: running, new, last day, estimated, upcoming,
# packs, and bars with hours beside them.
EVENTS = [
    CalendarEvent(
        "swordland-summit-league",
        "Swordland Summit League",
        "WAR",
        utc(30, month=10),
        utc(15, month=12),
    ),
    CalendarEvent("alliance-brawl", "Alliance Brawl", "ALLIANCE", utc(9), utc(15, 12)),
    CalendarEvent("officer-project", "Officer Project", "GROWTH", utc(10), utc(12)),
    CalendarEvent("champions-way", "Champion's Way", "GROWTH", utc(11), utc(14)),
    CalendarEvent(
        "mystic-divination",
        "Mystic Divination",
        "DEALS",
        utc(13),
        utc(15),
        estimated=True,
    ),
    CalendarEvent(
        "lucky-wheel", "Lucky Wheel", "DEALS", utc(11, 3), utc(11, 23), estimated=True
    ),
    CalendarEvent("custom-selection", "Custom Selection", "PACK", utc(9), utc(12)),
    CalendarEvent("castle-battle", "Castle Battle", "WAR", utc(14, 12), utc(14, 17)),
]


def _match(season, prep, castle):
    return {
        "season_id": season,
        "opponent": 900 + season,
        "prepResult": prep,
        "castleResult": castle,
    }


KVK_STATS = {
    "history": [_match(20, "win", "loss"), _match(19, "loss", "win")],
    "wins": 1,
    "losses": 1,
    "winRate": 50.0,
    "prepWins": 1,
    "prepLosses": 1,
    "prepWinRate": 50.0,
    "attacks": 2,
    "defenses": 1,
    "castleCaptures": 1,
    "defensesHeld": 0,
    "currentStreak": "W1",
}


def _ranked(count):
    return [
        ranking.RankedRow(name=name, value=1000 - i, rank=i + 1, tag="AQM", stand_in="ID 7")
        for i, name in enumerate(["Mila", "Козак Мамай", "한국의전사", "محمد", *["Player"] * count][:count])
    ]


def _scout(tmp_path: Path) -> None:
    dirs = {
        name: tmp_path / name
        for name in ("heroes", "hero_gear", "governor_gear", "charms")
    }
    for directory in dirs.values():
        directory.mkdir()
    hero = Hero(
        hero_id=50024, level=64, stars=30, weapon_id=1050024, weapon_level=10, gear=(HeroGear(1011501, 179, 20), None)
    )
    players = [
        scout.ScoutPlayer(
            name="Mila",
            rank=1,
            tag="AQM",
            town_center="TG5",
            power="1M",
            score="10",
            heroes=(hero,),
        ),
        scout.ScoutPlayer(
            name="Bo", rank=2, tag="", town_center="", power="", score="", heroes=()
        ),
        scout.ScoutPlayer(
            name="Ann", rank=9, tag="", town_center="", power="", score="", heroes=None
        ),
    ]
    scout.render_scout_card(players, assets=AssetDirs(**dirs))


def _player(tmp_path: Path) -> None:
    gear = [{"sid": 1, "eid": 1011501, "slv": 179, "rlv": 20}]
    heroes = [{"id": 50024, "lv": 64, "star": 12, "exclusive_equip": 1050024, "exclusive_equip_lv": 7, "equipment": gear}]
    player.render_player_card([*heroes, {"id": 99999}], [{"slot": 1, "equipid": 1005, "charms": [201, 212]}])


def _calendar(tmp_path: Path) -> None:
    calendar.render_today_cards(build_digest(EVENTS, NOW), NOW)
    calendar.render_week_cards(build_week(EVENTS, NOW), NOW)


def _kvk(tmp_path: Path) -> None:
    kvk.render_kvk_history_card(795, KVK_STATS)
    kvk.render_kvk_compare_card(
        795,
        830,
        KVK_STATS,
        KVK_STATS,
    )


def _reminders(tmp_path: Path) -> None:
    reminders.render_reminders_card(
        [
            reminders.ReminderRow(1, NOW + timedelta(hours=2), "Bear hunt", 1, has_problem=True),
            reminders.ReminderRow(2, NOW + timedelta(days=2), "Shop reset"),
        ],
        NOW,
    )


def _ping(tmp_path: Path) -> None:
    item = PingItem(
        "a",
        "Mystic Divination",
        "DEALS",
        "mystic-divination",
        NOW,
        NOW + timedelta(days=2),
        estimated=True,
    )
    ping.render_ping_card([item])
    ping.render_ping_card([item, item])


def _rankings(tmp_path: Path) -> None:
    ranking.render_leaderboard_card("Top power", _ranked(12), note="K795")
    ranking.render_versus_card(
        "K795", "K830", [ranking.VersusSection("Top power", "power", _ranked(5), None)]
    )


def _gift(tmp_path: Path) -> None:
    stats = gift.build_redemption_stats(
        "CODE",
        [
            {"player_id": "1", "status_category": "success", "kingdom": "795"},
            {"player_id": "2", "status_category": "already_redeemed", "kingdom": "830"},
        ],
    )
    gift.render_redemption_card(stats)


@pytest.mark.parametrize(
    "draw",
    [
        _calendar,
        _kvk,
        _reminders,
        _ping,
        _rankings,
        _gift,
        _scout,
        _player,
    ],
)
def test_no_card_draws_text_too_small_to_read_on_a_phone(draw, monkeypatch, tmp_path):
    """Everything drawn with a font counts, also what a renderer draws on a tile of its own."""
    sizes: list[float] = []
    text = ImageDraw.ImageDraw.text

    def recording(self, xy, value, *args, font, **kwargs):
        sizes.append(font.size)
        return text(self, xy, value, *args, font=font, **kwargs)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", recording)
    draw(tmp_path)

    assert sizes and min(sizes) >= card_drawing.px(card_drawing.MIN_TEXT_SIZE)


def test_the_smallest_text_reads_on_a_phone_without_zooming():
    # Discord on a phone shows a card about 340 points wide.
    assert card_drawing.MIN_TEXT_SIZE * 340 / card_drawing.CARD_WIDTH >= 10.5
