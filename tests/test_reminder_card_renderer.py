import io
from datetime import datetime, timedelta, UTC

import pytest
from PIL import Image

from services import card_drawing
from services import reminder_card_renderer as renderer
from services.reminder_card_renderer import ReminderRow, moment_label, render_reminders_card, visible_rows

NOW = datetime(2026, 11, 11, 21, 20, tzinfo=UTC)


def row(index, **kwargs):
    return ReminderRow(index, NOW + timedelta(days=index, hours=3), f"Reminder {index}", **kwargs)


def opened(png):
    image = Image.open(io.BytesIO(png))
    image.load()
    return image


def colors(image):
    return {color for _, color in image.convert("RGB").getcolors(maxcolors=1 << 24)}


def height(points):
    return round(points * card_drawing.SCALE)


def fixed_height():
    return card_drawing.HEADER_HEIGHT + renderer.WEEK_HEIGHT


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


def test_card_has_a_week_strip_and_a_row_per_reminder():
    card = opened(render_reminders_card([row(0), row(1, repeat_every_days=7), row(2, has_problem=True)], NOW))

    assert card.format == "PNG" and card.width == height(card_drawing.CARD_WIDTH)
    assert card.height == height(fixed_height() + 3 * renderer.ROW_HEIGHT + 6)
    assert card.width > card.height
    # The chosen reminder, the other marks, the word about a problem.
    assert {card_drawing.AMBER, card_drawing.BLUE, card_drawing.RED_TEXT} <= colors(card)


def test_a_row_says_when_what_and_how_often(texts):
    rows = [row(0), row(1, repeat_every_days=1), row(2, repeat_every_days=7), row(3, repeat_every_days=7, has_problem=True)]

    render_reminders_card(rows, NOW)

    # The week strip starts with today; a one-time reminder says nothing about repeating.
    assert texts[:3] == ["times in UTC", "Reminders", "Today"]
    listed = texts[texts.index("Tue 17") + 1 :]
    assert listed == [
        "#0", "Tomorrow, 00:20", "Reminder 0",
        "#1", "Fri 13, 00:20", "every day", "Reminder 1",
        "#2", "Sat 14, 00:20", "every 7 days", "Reminder 2",
        # A problem matters more than the rhythm.
        "#3", "Sun 15, 00:20", "problem", "Reminder 3",
    ]  # fmt: skip


def test_the_picture_stays_true_while_it_stands_in_the_channel(texts):
    render_reminders_card([row(0), row(1)], NOW)

    assert not [text for text in texts if text.startswith("in ") or "due" in text]


def test_a_title_no_font_can_draw_is_named(texts):
    render_reminders_card([ReminderRow(1, NOW, "🔥🔥"), ReminderRow(None, NOW, "Bear 🔥 hunt")], NOW)

    assert "Reminder" in texts and "–" in texts and "Bear 🔥 hunt" in texts


def test_long_lists_show_a_window_around_the_selected_reminder():
    rows = [row(index) for index in range(20)]

    card = opened(render_reminders_card(rows, NOW, selected=19))

    assert card.height == height(fixed_height() + renderer.MAX_ROWS * renderer.ROW_HEIGHT + 22 + 6)
    assert list(visible_rows(20, 0)) == list(range(8))
    assert list(visible_rows(20, 15)) == list(range(11, 19))
    assert list(visible_rows(20, 19)) == list(range(12, 20))
    assert list(visible_rows(3, 2)) == [0, 1, 2]
    # A selection outside the list is clamped instead of failing.
    assert opened(render_reminders_card(rows, NOW, selected=99)).height == card.height
    assert opened(render_reminders_card(rows[:1], NOW, selected=-5)).height == height(fixed_height() + renderer.ROW_HEIGHT + 6)


@pytest.mark.parametrize(
    ("selected", "counts", "extra"),
    [
        (0, ["and 12 more"], 22),
        (15, ["11 earlier", "and 1 more"], 22 + 22),
        (19, ["12 earlier"], 22 + 6),
    ],
)
def test_what_a_long_list_leaves_out_is_counted_before_it_and_after_it(texts, selected, counts, extra):
    card = opened(render_reminders_card([row(index) for index in range(20)], NOW, selected=selected))

    assert [text for text in texts if text.endswith((" earlier", " more"))] == counts
    assert card.height == height(fixed_height() + renderer.MAX_ROWS * renderer.ROW_HEIGHT + extra)


def test_a_card_needs_a_reminder():
    with pytest.raises(ValueError):
        render_reminders_card([], NOW)


def test_dates_are_short_and_unambiguous():
    assert moment_label(NOW + timedelta(hours=1), NOW) == "Today, 22:20"
    assert moment_label(NOW + timedelta(days=1), NOW) == "Tomorrow, 21:20"
    assert moment_label(NOW + timedelta(days=3), NOW) == "Sat 14, 21:20"
    assert moment_label(NOW + timedelta(days=20), NOW) == "Dec 1, 21:20"
    # Stored times without a zone are UTC.
    assert moment_label(datetime(2026, 11, 12, 21, 20), NOW) == "Tomorrow, 21:20"


def test_rows_describe_themselves():
    multi = ReminderRow(1, NOW, "\n  \nBear Trap — bring heroes\nsecond line")

    assert multi.title == "Bear Trap — bring heroes"
    assert ReminderRow(1, NOW, "   ").title == "Reminder"
    assert len(ReminderRow(1, NOW, "x" * 5000).title) == 160
    assert [ReminderRow(1, NOW, "m", days).repeat_label for days in (None, 1, 7)] == ["", "every day", "every 7 days"]


def test_a_very_long_message_does_not_slow_the_card_down():
    import time

    rows = [ReminderRow(index, NOW + timedelta(hours=index), "Castle Battle — збір 12:00 " * 200) for index in range(8)]

    started = time.perf_counter()
    card = opened(render_reminders_card(rows, NOW))

    assert card.width and time.perf_counter() - started < 3.0
