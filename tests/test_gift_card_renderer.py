import io
from datetime import datetime, timedelta, UTC

import pytest
from PIL import Image

from services import card_drawing
from services import gift_card_renderer as renderer
from services.gift_card_renderer import build_redemption_stats, kingdom_rows, render_redemption_card

NOW = datetime(2026, 11, 11, 8, tzinfo=UTC)


@pytest.fixture
def texts(monkeypatch):
    """Every text the card draws, in order."""
    drawn = []
    text = card_drawing.Card.text

    def recording(self, x, baseline, value, font, fill, **kwargs):
        drawn.append(value)
        return text(self, x, baseline, value, font, fill, **kwargs)

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    return drawn


def results(*groups):
    """``(kingdom, status, count)`` groups as redemption results."""
    rows = []
    for kingdom, status, count in groups:
        for _ in range(count):
            rows.append({"player_id": str(len(rows) + 1), "status_category": status, "kingdom": kingdom})
    return rows


def opened(png):
    image = Image.open(io.BytesIO(png))
    image.load()
    return image


def colors(image):
    return {color for _, color in image.convert("RGB").getcolors(maxcolors=1 << 24)}


def height(points):
    return round(points * card_drawing.SCALE)


def test_stats_count_statuses_overall_and_per_kingdom():
    stats = build_redemption_stats(
        "CODE",
        results(
            ("795", "success", 5),
            ("795", "already_redeemed", 2),
            ("795", "invalid_id", 1),
            ("830", "success", 3),
            ("830", "api_rejected", 1),
        ),
    )

    assert stats.total == 12 and stats.received == 8 and stats.rewarded == 10
    assert stats.counts == {
        "success": 8, "already_redeemed": 2, "api_rejected": 1, "invalid_id": 1, "skipped": 0, "unanswered": 0,
    }  # fmt: skip
    first, second = stats.kingdoms
    assert (first.kingdom, first.total, first.rewarded, first.label) == ("795", 8, 7, "Kingdom 795")
    assert (second.kingdom, second.total, second.rewarded) == ("830", 4, 3)


def test_stats_prefer_the_kingdom_resolved_while_redeeming():
    rows = [
        {"player_id": "1", "status_category": "success", "kingdom": "830"},  # transferred since it was stored
        {"player_id": "2", "status_category": "success"},
        {"player_id": "3", "status_category": "success", "kingdom": None},
        {"player_id": "4", "status_category": "made up"},
    ]

    stats = build_redemption_stats("CODE", rows, {"1": "795", "2": "795", "3": " ", "4": "unknown"})

    assert {row.kingdom: row.total for row in stats.kingdoms} == {"830": 1, "795": 1, None: 2}
    # An unrecognized status counts as a rejection instead of disappearing.
    assert stats.counts["api_rejected"] == 1
    assert stats.kingdoms[-1].label == "Unknown kingdom"


def test_an_account_without_an_answer_is_not_a_refused_one():
    rows = [
        {"player_id": "1", "status_category": "success", "kingdom": "795"},
        {"player_id": "2", "status_category": "api_rejected", "kingdom": "795", "error_code": 429},
        {"player_id": "3", "status_category": "api_rejected", "kingdom": "795", "error_code": 503},
        {"player_id": "4", "status_category": "api_rejected", "kingdom": "795", "error_code": 40021},
    ]

    stats = build_redemption_stats("CODE", rows)
    assert (stats.counts["unanswered"], stats.counts["api_rejected"], stats.total) == (2, 1, 4)

    # Accounts the run has not reached are not answered either.
    stats = build_redemption_stats("CODE", rows, total_players=10)
    assert (stats.counts["unanswered"], stats.counts["api_rejected"], stats.total) == (8, 1, 10)
    assert build_redemption_stats("CODE", rows, total_players=2).total == 4


def test_empty_stats_do_not_divide_by_zero(texts):
    stats = build_redemption_stats("CODE", [])

    assert (stats.total, stats.rewarded, stats.kingdoms) == (0, 0, ())
    assert opened(render_redemption_card(stats, now=NOW)).height == height(
        card_drawing.HEADER_HEIGHT + renderer.SUMMARY_HEIGHT
    )
    assert "of 0 accounts have the reward" in texts


def test_small_kingdoms_are_folded_into_one_row():
    stats = build_redemption_stats("CODE", results(*[(str(700 + index), "success", 10 - index) for index in range(8)]))

    rows = kingdom_rows(stats)

    assert [row.kingdom for row in rows[:-1]] == ["700", "701", "702", "703"]
    assert (rows[-1].label, rows[-1].total) == ("4 more kingdoms", 6 + 5 + 4 + 3)
    assert len(kingdom_rows(build_redemption_stats("CODE", results(("795", "success", 2), ("830", "success", 1))))) == 2


def test_a_single_kingdom_has_no_row_of_its_own(texts):
    for kingdom in (None, "795"):
        stats = build_redemption_stats("CODE", results((kingdom, "success", 3)))

        assert kingdom_rows(stats) == []
        card = opened(render_redemption_card(stats, now=NOW))
        assert card.height == height(card_drawing.HEADER_HEIGHT + renderer.SUMMARY_HEIGHT)
    assert not [text for text in texts if text.startswith("Kingdom")]


def test_card_says_how_many_have_the_reward_and_what_happened_to_the_rest(texts):
    stats = build_redemption_stats(
        "KINGSHOT2026",
        results(
            ("795", "success", 96),
            ("795", "already_redeemed", 21),
            ("795", "api_rejected", 1),
            ("830", "success", 31),
            ("830", "invalid_id", 1),
        ),
        total_players=155,
    )

    card = opened(render_redemption_card(stats, expires_at=NOW + timedelta(days=9), now=NOW))

    assert card.format == "PNG" and card.width == height(card_drawing.CARD_WIDTH)
    assert texts[:4] == ["Wed, Nov 11", "KINGSHOT2026", "148", "of 155 accounts have the reward"]
    details = " ".join(texts[4:7])
    assert details.startswith("127 got it now, 21 had it already, 5 not answered yet, 1 refused by the game, 1 wrong ID")
    assert ["Kingdom 795", "117 of 118", "Kingdom 830", "31 of 32"] == texts[-4:]
    assert card.width > card.height
    assert card_drawing.GOOD in colors(card)


def test_a_finished_run_does_not_say_that_an_answer_may_still_come(texts):
    stats = build_redemption_stats("CODE", results(("795", "success", 8)), total_players=9)

    running = opened(render_redemption_card(stats, now=NOW))
    assert texts[-1] == "8 got it now, 1 not answered yet"
    finished = opened(render_redemption_card(stats, final=True, now=NOW))
    assert texts[-1] == "8 got it now, 1 without an answer"
    # Nothing else of the picture differs.
    assert running.size == finished.size and texts[:4] == texts[5:9]


@pytest.mark.parametrize(
    "groups, headline",
    [
        ((("795", "success", 1),), "of 1 account has the reward"),
        ((("795", "success", 1), ("795", "skipped", 1)), "of 2 accounts has the reward"),
        ((("795", "skipped", 2),), "of 2 accounts have the reward"),
        ((("795", "success", 1200),), "of 1,200 accounts have the reward"),
    ],
)
def test_the_headline_counts_in_proper_english(texts, groups, headline):
    render_redemption_card(build_redemption_stats("CODE", results(*groups)), now=NOW)

    assert headline in texts


def test_card_grows_by_a_line_and_a_row_per_kingdom():
    everything = results(*[("795", status, 11) for status in renderer.STATUS_ORDER])
    one_line = opened(render_redemption_card(build_redemption_stats("CODE", results(("795", "success", 3))), now=NOW))
    two_lines = opened(render_redemption_card(build_redemption_stats("CODE", everything, total_players=60), now=NOW))
    kingdoms = results(*[(str(700 + index), "success", 2) for index in range(3)])
    three_kingdoms = opened(render_redemption_card(build_redemption_stats("CODE", kingdoms), now=NOW))

    assert two_lines.height > one_line.height
    assert three_kingdoms.height - one_line.height == height(3 * renderer.KINGDOM_ROW_HEIGHT + 12)


def test_card_accepts_a_naive_or_past_expiry_and_a_very_long_code():
    stats = build_redemption_stats("X" * 80, results(("795", "success", 1)))

    for expires_at in (None, datetime(2026, 11, 1), datetime(2026, 12, 1), NOW - timedelta(days=1)):
        assert opened(render_redemption_card(stats, title="Redeeming…", expires_at=expires_at, now=NOW)).width


def test_nobody_with_the_reward_is_not_drawn_in_green(texts):
    stats = build_redemption_stats("CODE", results(("795", "skipped", 3)))

    card = colors(opened(render_redemption_card(stats, title="No new rewards", accent=card_drawing.MUTED, now=NOW)))

    assert card_drawing.GOOD not in card
    assert "0" in texts and "3 not tried" in texts
