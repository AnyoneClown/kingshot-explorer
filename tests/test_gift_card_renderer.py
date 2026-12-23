import io

import pytest
from PIL import Image

from services import card_drawing
from services import gift_card_renderer as renderer
from services.gift_card_renderer import build_redemption_stats, kingdom_rows, render_redemption_card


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

    assert stats.total == 12
    assert stats.counts == {"success": 8, "already_redeemed": 2, "api_rejected": 1, "invalid_id": 1, "skipped": 0}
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


def test_empty_stats_do_not_divide_by_zero():
    stats = build_redemption_stats("CODE", [])

    assert (stats.total, stats.kingdoms) == (0, ())
    assert opened(render_redemption_card(stats)).height == height(card_drawing.HEADER_HEIGHT + renderer.SUMMARY_HEIGHT)


def test_small_kingdoms_are_folded_into_one_row():
    stats = build_redemption_stats("CODE", results(*[(str(700 + index), "success", 10 - index) for index in range(8)]))

    rows = kingdom_rows(stats)

    assert [row.kingdom for row in rows[:-1]] == ["700", "701", "702", "703"]
    assert (rows[-1].label, rows[-1].total) == ("4 more kingdoms", 6 + 5 + 4 + 3)
    assert len(kingdom_rows(build_redemption_stats("CODE", results(("795", "success", 2), ("830", "success", 1))))) == 2


def test_one_more_kingdom_beside_unknown_accounts_is_not_called_unknown():
    kingdoms = [(str(700 + index), "success", 10 - index) for index in range(5)]
    rows = kingdom_rows(build_redemption_stats("CODE", results(*kingdoms, (None, "success", 1))))

    assert (rows[-1].label, rows[-1].total) == ("1 more kingdom", 6 + 1)


@pytest.mark.parametrize("kingdom", ["795", None])
def test_accounts_of_one_kingdom_get_no_kingdom_section(kingdom):
    # Its only row would repeat the totals above it.
    stats = build_redemption_stats("CODE", results((kingdom, "success", 3), (kingdom, "api_rejected", 1)))

    assert kingdom_rows(stats) == []
    card = opened(render_redemption_card(stats))
    assert card.height == height(card_drawing.HEADER_HEIGHT + renderer.SUMMARY_HEIGHT)


def test_card_shows_every_status_that_occurred_and_a_row_per_kingdom():
    stats = build_redemption_stats(
        "KINGSHOT2026",
        results(
            ("795", "success", 96),
            ("795", "already_redeemed", 21),
            ("795", "api_rejected", 1),
            ("830", "success", 31),
            ("830", "invalid_id", 1),
        ),
    )

    card = opened(render_redemption_card(stats))

    assert card.format == "PNG" and card.width == height(card_drawing.CARD_WIDTH)
    assert card.height == height(
        card_drawing.HEADER_HEIGHT + renderer.SUMMARY_HEIGHT + 2 * renderer.KINGDOM_ROW_HEIGHT + 10
    )
    assert card.width > card.height
    # One rejected and one invalid account among 150 still get their color on the bar.
    assert {card_drawing.GOOD, card_drawing.BLUE, card_drawing.RED, card_drawing.AMBER} <= colors(card)


def test_card_has_what_the_post_does_not_say(drawn):
    stats = build_redemption_stats("KINGSHOT2026", results(("795", "success", 3), ("830", "invalid_id", 1)))

    render_redemption_card(stats, title="Result so far")

    # The code is there for a saved picture; its expiry and the share of accounts with the
    # reward are in the text above the card.
    assert drawn == [
        "4 accounts", "Result so far", "KINGSHOT2026",
        "3", "Received", "1", "Invalid ID",
        "Kingdom 795", "3 of 3", "Kingdom 830", "0 of 1",
    ]


def test_a_very_long_code_is_cut_and_five_large_results_fit(monkeypatch):
    ends = []
    text = card_drawing.Card.text

    def recording(self, x, y, value, *args, anchor="ls", **kwargs):
        width = text(self, x, y, value, *args, anchor=anchor, **kwargs)
        ends.append(x + width if anchor[0] == "l" else x)
        return width

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    statuses = zip(("success", "already_redeemed", "api_rejected", "invalid_id", "skipped"), (2912, 1204, 35, 112, 240))
    render_redemption_card(build_redemption_stats("X" * 80, results(*[("795", *status) for status in statuses])))

    assert max(ends) <= card_drawing.CARD_WIDTH - card_drawing.PADDING + 0.5


def test_results_nobody_got_are_left_out_but_received_is_always_there(drawn):
    stats = build_redemption_stats("CODE", results(("795", "already_redeemed", 3)))

    card = colors(opened(render_redemption_card(stats, accent=card_drawing.MUTED)))

    assert drawn[-4:] == ["0", "Received", "3", "Already had it"]
    # A zero is not a success: it is not green.
    assert not {card_drawing.GOOD, card_drawing.RED, card_drawing.AMBER} & card
