import io

import pytest
from PIL import Image

from services import card_drawing
from services import kvk_card_renderer as renderer


def opened(png):
    image = Image.open(io.BytesIO(png))
    image.load()
    return image


def colors(image):
    return {color for _, color in image.convert("RGB").getcolors(maxcolors=1 << 24)}


def height(points):
    return round(points * card_drawing.SCALE)


def match(season, opponent, prep, castle):
    return {"season_id": season, "opponent": opponent, "prepResult": prep, "castleResult": castle}


STATS = {
    "history": [match(20, 961, "loss", "loss"), match(19, 631, "win", "win"), match(18, 656, "unknown", "win")],
    "matchCount": 3,
    "wins": 2,
    "losses": 1,
    "winRate": 66.7,
    "prepWins": 1,
    "prepLosses": 1,
    "prepWinRate": 50.0,
    "attacks": 2,
    "defenses": 1,
    "castleCaptures": 1,
    "defensesHeld": 0,
    "currentStreak": "L1",
}


def test_history_card_has_a_fixed_landscape_layout():
    card = opened(renderer.render_kvk_history_card(795, STATS))

    assert card.format == "PNG" and card.width == height(card_drawing.CARD_WIDTH)
    assert card.height == height(
        card_drawing.HEADER_HEIGHT + renderer.TILES_HEIGHT + renderer.SEASONS_HEIGHT + renderer.TOTALS_HEIGHT
    )
    assert card.width > card.height
    # Wins and losses of the seasons are colored marks; an unknown result is neither.
    assert {card_drawing.GOOD, card_drawing.RED} <= colors(card)


def test_history_card_survives_missing_numbers_and_no_matches():
    empty = {"history": [], "matchCount": 0, "wins": 0, "losses": 0, "prepWins": None, "prepLosses": None}

    card = opened(renderer.render_kvk_history_card(830, empty))

    assert card.height == opened(renderer.render_kvk_history_card(795, STATS)).height
    # No marks: nothing is green (red is still the header's dot).
    assert card_drawing.GOOD not in colors(card)
    assert opened(renderer.render_kvk_history_card(1, {})).width


def test_history_helpers_keep_unknown_apart_from_zero():
    assert renderer._record(STATS, "wins", "losses") == "2–1"
    assert renderer._record({"wins": None, "losses": 3}, "wins", "losses") == "––3"
    assert renderer._record({}, "wins", "losses") == "–"
    assert renderer._rate(STATS, "wins", "losses", "winRate") == "67% won"
    assert renderer._rate({"wins": 0, "losses": 0, "winRate": 0}, "wins", "losses", "winRate") == "none decided yet"
    assert renderer._rate({}, "wins", "losses", "winRate") == "not known"
    assert renderer._streak(STATS) == ("1 loss", "in the last KvK", card_drawing.RED)
    assert renderer._streak({"currentStreak": "L2"}) == ("2 losses", "in a row", card_drawing.RED)
    assert renderer._streak({"currentStreak": "W3"}) == ("3 wins", "in a row", card_drawing.GOOD)
    assert renderer._streak({"currentStreak": "N/A"}) == ("–", "no streak", card_drawing.MUTED)
    assert renderer._of(STATS, "castleCaptures", "attacks") == "1 of 2"
    assert renderer._of({"castleCaptures": 0, "attacks": 0}, "castleCaptures", "attacks") == "0"
    assert renderer._of({"attacks": 3}, "castleCaptures", "attacks") == "–"


def test_comparison_has_four_rows_of_shares():
    stats_b = dict(STATS, wins=5, losses=0, prepWins=0, prepLosses=0, castleCaptures=None, defensesHeld=1)

    rows = renderer.comparison_metrics(STATS, stats_b)

    assert [(row.label, row.text_a, row.text_b) for row in rows] == [
        ("Castle battles", "2–1", "5–0"),
        ("Preparation", "1–1", "0–0"),
        ("Castles captured", "1 of 2", "–"),
        ("Castles defended", "0 of 1", "1 of 1"),
    ]
    # A share, not a count: more seasons alone do not put a kingdom ahead. Unknown is not zero.
    assert [(row.share_a, row.share_b) for row in rows] == [
        (pytest.approx(2 / 3), 1.0), (0.5, None), (0.5, None), (0.0, 1.0),
    ]  # fmt: skip


def test_the_side_that_is_behind_is_the_muted_one(monkeypatch):
    drawn = []
    text = card_drawing.Card.text

    def recording(self, x, baseline, value, font, fill, **kwargs):
        drawn.append((value, tuple(fill)))
        return text(self, x, baseline, value, font, fill, **kwargs)

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    renderer.render_kvk_compare_card(795, 830, STATS, dict(STATS, wins=5, losses=0, prepWins=None))

    assert ("2–1", card_drawing.MUTED) in drawn and ("5–0", card_drawing.TEXT) in drawn
    # Equal, or not known on one side: nobody is behind.
    assert drawn.count(("1 of 2", card_drawing.TEXT)) == 2 and ("1–1", card_drawing.TEXT) in drawn


def test_compare_card_has_one_size_whatever_is_known():
    direct = {"available": True, "kingdom_a": {"wins": 1}, "kingdom_b": {"wins": 0}}

    card = opened(renderer.render_kvk_compare_card(795, 830, STATS, STATS, direct))

    assert card.size == (
        height(card_drawing.CARD_WIDTH),
        height(card_drawing.HEADER_HEIGHT + renderer.NAMES_HEIGHT + 4 * renderer.METRIC_ROW_HEIGHT + 8),
    )
    assert {renderer.SIDE_A, renderer.SIDE_B} <= colors(card)
    assert opened(renderer.render_kvk_compare_card(1, 2, {}, {})).size == card.size
