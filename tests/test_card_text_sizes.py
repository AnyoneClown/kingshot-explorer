"""Every picture card stays readable on a phone: no text below ``MIN_TEXT_SIZE``."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from services import calendar_card_renderer as calendar
from services import card_drawing
from services import gift_card_renderer as gift
from services import kvk_card_renderer as kvk
from services import ping_card_renderer as ping
from services import ranking_card_renderer as ranking
from services import reminder_card_renderer as reminders
from services import scout_card_renderer as scout
from services.calendar_ping_service import PingItem
from services.kingshot_calendar_service import CalendarEvent, build_digest, build_week
from services.player_card_renderer import AssetDirs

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
        ranking.RankedRow(name=f"Player {i}", value=1000 - i, rank=i + 1, tag="AQM")
        for i in range(count)
    ]


def _scout(tmp_path: Path) -> bytes:
    dirs = {
        name: tmp_path / name
        for name in ("heroes", "hero_gear", "governor_gear", "charms")
    }
    for directory in dirs.values():
        directory.mkdir()
    hero = scout.ScoutHero(
        hero_id=50024, level=80, stars=30, weapon_id=1050024, weapon_level=10, gear=()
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
    return scout.render_scout_card(
        "Arena", players, note="top 3", assets=AssetDirs(**dirs)
    )


def _all_cards(tmp_path: Path) -> None:
    calendar.render_today_cards(build_digest(EVENTS, NOW), NOW)
    calendar.render_week_cards(build_week(EVENTS, NOW), NOW)
    kvk.render_kvk_history_card(795, KVK_STATS)
    kvk.render_kvk_compare_card(
        795,
        830,
        KVK_STATS,
        KVK_STATS,
        {"available": True, "kingdom_a": {}, "kingdom_b": {}},
    )
    _scout(tmp_path)
    reminders.render_reminders_card(
        [
            reminders.ReminderRow(
                1, NOW + timedelta(hours=2), "Bear hunt", 1, has_problem=True
            ),
            reminders.ReminderRow(2, NOW + timedelta(days=2), "Shop reset"),
        ],
        NOW,
    )
    item = PingItem(
        "a",
        "Mystic Divination",
        "DEALS",
        "mystic-divination",
        NOW,
        NOW + timedelta(days=2),
        estimated=True,
    )
    ping.render_ping_card([item], NOW)
    ping.render_ping_card([item, item], NOW)
    ranking.render_leaderboard_card("Top power", _ranked(12), note="K795")
    ranking.render_versus_card(
        "K795", "K830", [ranking.VersusSection("Top power", "power", _ranked(5), None)]
    )
    stats = gift.build_redemption_stats(
        "CODE",
        [
            {"player_id": "1", "status_category": "success", "kingdom": "795"},
            {"player_id": "2", "status_category": "already_redeemed", "kingdom": "830"},
        ],
    )
    gift.render_redemption_card(stats, expires_at=NOW + timedelta(days=3), now=NOW)


def test_no_card_draws_text_too_small_to_read_on_a_phone(monkeypatch, tmp_path):
    sizes: list[float] = []
    text = card_drawing.Card.text

    def recording(self, x, baseline, value, font, fill, **kwargs):
        sizes.append(font.size)
        return text(self, x, baseline, value, font, fill, **kwargs)

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    _all_cards(tmp_path)

    # Badges go through Card.text too, so they are counted.
    assert sizes and min(sizes) >= card_drawing.px(card_drawing.MIN_TEXT_SIZE)


@pytest.mark.parametrize("label", ["EST.", "LAST DAY", "#12345"])
def test_badge_width_is_what_a_badge_takes(label):
    card = card_drawing.Card(40)

    assert card.badge(10, 25, label, card_drawing.MUTED) == pytest.approx(
        card_drawing.badge_width(label)
    )
