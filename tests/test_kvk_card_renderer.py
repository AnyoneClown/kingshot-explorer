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


@pytest.fixture
def drawn(monkeypatch):
    """Every text a card draws, in order."""
    texts = []
    text = card_drawing.Card.text

    def recording(self, x, y, value, *args, **kwargs):
        texts.append(value)
        return text(self, x, y, value, *args, **kwargs)

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    return texts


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
    assert card.height == height(renderer.TILES_HEIGHT + renderer.SEASONS_HEIGHT + renderer.SIDES_HEIGHT)
    assert card.width > card.height
    # A win is a filled square and a loss an outlined one, each with its letter.
    assert {card_drawing.GOOD, card_drawing.RED} <= colors(card)


def test_history_card_tells_a_result_by_its_letter_not_only_by_its_color(drawn):
    renderer.render_kvk_history_card(795, STATS)

    # Oldest season on the left, castle above preparation; an unknown result has no letter.
    assert [text for text in drawn if text in {"W", "L"}] == ["W", "W", "W", "L", "L"]
    assert [text for text in drawn if text.startswith("#")] == ["#18", "#19", "#20"]


def test_history_card_shows_the_latest_seasons_and_says_how_many_there_are(drawn):
    history = [match(40 - index, 700 + index, "win", "loss") for index in range(12)]

    renderer.render_kvk_history_card(795, dict(STATS, history=history))

    assert [text for text in drawn if text.startswith("#")] == [f"#{season}" for season in range(33, 41)]
    assert "last 8 of 12" in drawn
    drawn.clear()
    renderer.render_kvk_history_card(795, STATS)
    assert not any(text.startswith("last ") for text in drawn)


def test_history_card_names_the_kingdom_once_and_repeats_no_heading_of_the_embed(drawn):
    renderer.render_kvk_history_card(795, STATS)

    assert [text for text in drawn if "795" in text] == ["Matches of K795"]
    assert not any("history" in text for text in drawn)


def test_history_card_survives_missing_numbers_and_no_matches(drawn):
    empty = {"history": [], "matchCount": 0, "wins": 0, "losses": 0, "prepWins": None, "prepLosses": None, "attacks": 0}

    card = opened(renderer.render_kvk_history_card(830, empty))

    assert card.height == opened(renderer.render_kvk_history_card(795, STATS)).height
    # No result squares: nothing is green or red.
    assert not {card_drawing.GOOD, card_drawing.RED} & colors(card)
    # Nothing recorded, unknown and zero are three different things.
    assert drawn.count("no results yet") >= 1 and "None on record yet" in drawn
    assert "not known" in drawn and "not yet" in drawn
    assert opened(renderer.render_kvk_history_card(1, {})).width


def test_history_helpers_keep_unknown_apart_from_zero():
    assert renderer._record(STATS, "wins", "losses") == "2–1"
    # Half a record would read as a broken line ("––3").
    assert renderer._record({"wins": None, "losses": 3}, "wins", "losses") == "–"
    assert renderer._rate(STATS, "wins", "losses", "winRate") == 66.7
    assert renderer._rate({"wins": 0, "losses": 0, "winRate": 0}, "wins", "losses", "winRate") is None
    assert renderer._rate({}, "wins", "losses", "winRate") is None
    assert renderer._streak(STATS) == ("L1", "lost the last one", card_drawing.RED)
    assert renderer._streak({"currentStreak": "W1"})[1] == "won the last one"
    assert renderer._streak({"currentStreak": "W3"}) == ("W3", "3 wins in a row", card_drawing.GOOD)
    assert renderer._streak({"currentStreak": "L2"})[1] == "2 losses in a row"
    assert renderer._streak({"currentStreak": "N/A"})[0] == "–"


def test_comparison_has_each_record_once_and_picks_the_better_side():
    stats_b = dict(STATS, wins=5, losses=0, winRate=100.0, prepWins=0, prepLosses=0, prepWinRate=0, castleCaptures=None)

    metrics = {metric.label: metric for metric in renderer.comparison_metrics(STATS, stats_b)}

    assert list(metrics) == ["Castle battles", "Preparation", "Castles taken", "Castles held"]
    assert metrics["Castle battles"].texts == ("2–1", "5–0") and metrics["Castle battles"].leader == 1
    # No decided prep match: the rate is unknown, not 0%, and nobody is ahead.
    assert metrics["Preparation"].texts == ("1–1", "0–0") and metrics["Preparation"].values == (50.0, None)
    assert metrics["Preparation"].leader is None
    assert metrics["Castles taken"].texts == ("1", "–") and metrics["Castles taken"].leader is None
    assert metrics["Castles held"].leader is None  # level
    # A record is judged by its rate: more wins over more matches can still be worse.
    worse = dict(STATS, wins=6, losses=6, winRate=50.0)
    assert renderer.comparison_metrics(STATS, worse)[0].leader == 0


def test_compare_card_starts_with_the_two_kingdoms(drawn):
    card = opened(renderer.render_kvk_compare_card(795, 830, STATS, STATS))

    assert drawn[:2] == ["Kingdom 795", "Kingdom 830"]
    assert card.width == height(card_drawing.CARD_WIDTH) and card.width > card.height
    assert {renderer.SIDE_A, renderer.SIDE_B} <= colors(card)
    assert opened(renderer.render_kvk_compare_card(1, 2, {}, {})).width


@pytest.mark.parametrize(
    ("rate_a", "rate_b", "better", "worse"),
    [(80.0, 20.0, "SIDE_A", "SIDE_B"), (20.0, 80.0, "SIDE_B", "SIDE_A")],
)
def test_only_the_better_side_of_a_comparison_wears_its_color(rate_a, rate_b, better, worse):
    card = card_drawing.Card(renderer.RECORD_ROW_HEIGHT)

    renderer._metric_row(card, 0, renderer.Metric("Castle battles", ("8–2", "2–8"), (rate_a, rate_b), is_record=True))

    assert getattr(renderer, better) in colors(card.image)
    assert getattr(renderer, worse) not in colors(card.image)
