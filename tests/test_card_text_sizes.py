"""The text of every picture card, on ordinary and on awkward data, under both themes.

It stays readable on a phone (no text below ``MIN_TEXT_SIZE`` but the two exceptions), lies
inside the card and never on another text.
"""

from datetime import UTC, datetime, timedelta

import pytest

from services import calendar_card_renderer as calendar
from services import card_drawing, card_theme
from services import gift_card_renderer as gift
from services import kvk_card_renderer as kvk
from services import ping_card_renderer as ping
from services import player_card_renderer as player
from services import ranking_card_renderer as ranking
from services import reminder_card_renderer as reminders
from services import scout_card_renderer as scout
from services.calendar_ping_service import PingItem
from services.card_heroes import Hero, HeroGear
from services.kingshot_calendar_service import CalendarEvent, build_digest, build_week

NOW = datetime(2026, 11, 11, 8, tzinfo=UTC)


def utc(day, hour=0, month=11):
    return datetime(2026, month, day, hour, tzinfo=UTC)


LONG = "The Extremely Long Name Of An Event That Never Ends"
# 24 characters is the longest name the game takes.
NAMES = ["W" * 24, "龍傲天霸主天下無敵大將軍王者歸來一二三四五六七八", "Козацький Отаман Богдан", "🔥🔥", "Mila"]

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
    CalendarEvent("long", LONG, "SPECIAL", utc(8), utc(11, 23), estimated=True),
    CalendarEvent("long", LONG, "SPECIAL", utc(12, 6), utc(13, 9), estimated=True),
    CalendarEvent("long-pack", LONG, "PACK", utc(11, 3), utc(12, 6), estimated=True),
    *(CalendarEvent("bear-trap", "Bear Trap", "ALLIANCE", utc(day, 19), utc(day, 20)) for day in (9, 11, 13, 15)),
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
        ranking.RankedRow(name=NAMES[i % len(NAMES)], value=None if i == 3 else 10 ** (11 - i % 6), rank=i + 1, tag="AQM")
        for i in range(count)
    ]


def _lineup() -> tuple[Hero, ...]:
    gear = tuple(HeroGear(1001501 + slot * 10000, level, 20) for slot, level in ((1, 200), (2, 100), (3, 159), (4, 80)))
    return tuple(
        Hero(hero_id=50020 + slot, level=80, stars=30, weapon_id=1050024, weapon_level=10, gear=gear) for slot in range(5)
    )


def _scout_players() -> list[scout.ScoutPlayer]:
    lineups = [_lineup(), (), None, (Hero(1), Hero(2, gear=(HeroGear(7, 100),))), _lineup()]
    return [
        scout.ScoutPlayer(name=name, rank=98 + i, tag="WWW", town_center=level, power="1.24B", score="3,024", heroes=heroes)
        for i, (name, level, heroes) in enumerate(zip(NAMES, ("TG10", "30-4", "28", "TG3-4", "30-4"), lineups))
    ]


def _player_heroes(count: int) -> list[dict]:
    equipment = [{"sid": slot, "eid": 1001501 + slot * 10000, "slv": 200, "rlv": 20} for slot in range(1, 5)]
    return [
        {"slot": i + 1, "id": 50020 + i, "lv": 80, "star": 30, "exclusive_equip": 1050024, "exclusive_equip_lv": 10,
         "equipment": equipment}
        for i in range(count)
    ]  # fmt: skip


def _reminders(count: int) -> list[reminders.ReminderRow]:
    return [
        reminders.ReminderRow(1200 + i, NOW + timedelta(hours=11 * i), NAMES[i % len(NAMES)] * 4, 365, has_problem=i % 3 == 0)
        for i in range(count)
    ]


def _pings(count: int) -> list[PingItem]:
    ends = [NOW + timedelta(days=9, hours=5), None, NOW + timedelta(days=2, hours=22)]
    return [
        PingItem("a", LONG, "DEALS", "mystic-divination", NOW, ends[i % len(ends)], estimated=True) for i in range(count)
    ]


def _redemptions(kingdoms: int) -> gift.RedemptionStats:
    results = [
        {"player_id": f"{kingdom}-{status}-{i}", "status_category": status, "kingdom": f"{kingdom + 1000}"}
        for kingdom in range(kingdoms)
        for status in gift.STATUS_ORDER
        for i in range(250)
    ]
    return gift.build_redemption_stats("X" * 60, results, total_players=len(results) + 1200)


# Each draws one kind of card, some of them several pictures.
CARDS = {
    "today": lambda: calendar.render_today_cards(build_digest(EVENTS, NOW), NOW),
    "week": lambda: calendar.render_week_cards(build_week(EVENTS, NOW), NOW),
    "kvk history": lambda: kvk.render_kvk_history_card(1795, KVK_STATS),
    "kvk history, ten seasons": lambda: kvk.render_kvk_history_card(
        1795, KVK_STATS | {"history": [_match(140 - i, "win", "loss") | {"opponent": 1700 + i} for i in range(10)]}
    ),
    "kvk history, empty": lambda: kvk.render_kvk_history_card(1, {}),
    "kvk comparison": lambda: kvk.render_kvk_compare_card(1795, 1830, KVK_STATS, {}),
    "scout": lambda: scout.render_scout_cards("Kingdom 1795 · Scout report", _scout_players(), note="Mystic Trial top 5"),
    "player": lambda: player.render_player_card(
        _player_heroes(7), [{"slot": slot, "equipid": slot * 1000 + 8, "charms": [122, 222, 322]} for slot in range(1, 7)]
    ),
    "reminders": lambda: reminders.render_reminders_card(_reminders(20), NOW, selected=11),
    "one reminder": lambda: reminders.render_reminders_card(_reminders(1), NOW),
    "ping": lambda: ping.render_ping_card(_pings(1), NOW),
    "ping of many": lambda: ping.render_ping_card(_pings(10), NOW),
    "leaderboard": lambda: ranking.render_leaderboard_card(f"Kingdom 1795 · {LONG}", _ranked(15), count=100),
    "versus": lambda: ranking.render_versus_card(
        "Kingdom 1795",
        "Kingdom 1830",
        [ranking.VersusSection("Top power", "power", _ranked(5), None), ranking.VersusSection("Kills", "", [], _ranked(5))],
    ),
    "gift code": lambda: gift.render_redemption_card(_redemptions(1), now=NOW),
    "gift code, kingdoms": lambda: gift.render_redemption_card(_redemptions(8), now=NOW),
}


@pytest.fixture(params=["christmas", "classic"])
def theme(request, monkeypatch):
    monkeypatch.setattr(card_theme, "CHOSEN_THEME", card_theme.THEMES[request.param])


@pytest.fixture
def texts(monkeypatch):
    """Every text drawn: the card, its value, its font size (pixels), and its box (points)."""
    drawn = []
    text = card_drawing.Card.text

    def recording(self, x, baseline, value, font, fill, **kwargs):
        width = text(self, x, baseline, value, font, fill, **kwargs)
        if width:
            size = font.size / card_drawing.SCALE
            across, along = kwargs.get("anchor", "ls")
            left = x - {"l": 0, "m": width / 2, "r": width}[across]
            # The height of capitals: 0.7 of the size.
            top = baseline - (0.7 if along == "s" else 0.35) * size
            drawn.append((self, value, font.size, (left, top, left + width, top + 0.7 * size)))
        return width

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    return drawn


@pytest.mark.parametrize("draw", CARDS.values(), ids=CARDS.keys())
def test_text_stays_in_the_card_and_off_other_text(theme, texts, draw):
    draw()

    assert texts
    for index, (card, value, _, (left, top, right, bottom)) in enumerate(texts):
        assert left >= 0 and top >= 0 and right <= card_drawing.CARD_WIDTH and bottom <= card.height, value
        for other_card, other, _, box in texts[:index]:
            apart = right <= box[0] or box[2] <= left or bottom <= box[1] or box[3] <= top
            assert other_card is not card or apart, (value, other)


def test_no_card_draws_text_too_small_to_read_on_a_phone(texts):
    for draw in CARDS.values():
        draw()

    note, badge = card_drawing.px(card_drawing.NOTE_TEXT_SIZE), card_drawing.px(card_drawing.BADGE_TEXT_SIZE)
    small = {(size, value) for _, value, size, _ in texts if size < card_drawing.px(card_drawing.MIN_TEXT_SIZE)}
    assert {size for size, _ in small} == {badge, note}
    # Numbers: a place on the versus card, a level under a small piece of gear.
    words = {(size, value) for size, value in small if not value.isdigit()}
    assert {value for size, value in words if size == badge} == {"NEW", "LAST DAY", "EST."}
    assert {value for size, value in words if size == note} == {
        "power", "stages", "Town Center", "times in UTC", "all recorded seasons", "Mystic Trial top 5", "2 matches", "10 matches",
        "0 matches", "1–15 of 100", "Wed, Nov 11", "Unavailable", "No ranking returned",
    }  # fmt: skip


@pytest.mark.parametrize("label", ["EST.", "LAST DAY", "#12345"])
def test_badge_width_is_what_a_badge_takes(label):
    card = card_drawing.Card(40)

    assert card.badge(10, 25, label, card_drawing.MUTED) == pytest.approx(
        card_drawing.badge_width(label)
    )
