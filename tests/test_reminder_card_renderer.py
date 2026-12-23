import io
from datetime import datetime, timedelta, UTC

import pytest
from PIL import Image

from services import card_drawing
from services import reminder_card_renderer as renderer
from services.reminder_card_renderer import ReminderRow, day_label, render_reminders_card, visible_rows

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
def drawn(monkeypatch):
    """Every text a card draws, in order."""
    texts = []
    text = card_drawing.Card.text

    def recording(self, x, y, value, *args, **kwargs):
        texts.append(value)
        return text(self, x, y, value, *args, **kwargs)

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    return texts


def test_card_has_a_week_strip_and_a_row_per_reminder():
    card = opened(render_reminders_card([row(0), row(1, repeat_every_days=7), row(2, has_problem=True)], NOW))

    assert card.format == "PNG" and card.width == height(card_drawing.CARD_WIDTH)
    assert card.height == height(fixed_height() + 3 * renderer.ROW_HEIGHT)
    assert card.width > card.height
    # The selected mark, the other marks, the reminder with a problem.
    assert {card_drawing.AMBER, card_drawing.BLUE, card_drawing.RED} <= colors(card)


def test_the_selected_reminder_is_on_the_card_once(drawn):
    # The embed is about it: the card only highlights its row.
    rows = [row(0), row(1, repeat_every_days=2), row(2, has_problem=True, repeat_every_days=7)]

    render_reminders_card(rows, NOW, selected=1)

    assert drawn.count("Reminder 1") == 1
    # A reminder that was not delivered says so in words, not only with a color.
    assert drawn[-10:] == ["#1", "Fri 13", "00:20", "every 2 days", "Reminder 1", "#2", "Sat 14", "00:20", "problem", "Reminder 2"]


def test_a_text_no_font_can_draw_is_called_a_reminder(drawn):
    render_reminders_card([ReminderRow(1, NOW, "تذكير"), ReminderRow(2, NOW, "🔥 Trap")], NOW)

    assert "Reminder" in drawn and "🔥 Trap" in drawn


def test_long_lists_show_a_window_around_the_selected_reminder(drawn):
    rows = [row(index) for index in range(20)]

    card = opened(render_reminders_card(rows, NOW, selected=15))

    assert card.height == height(fixed_height() + renderer.MAX_ROWS * renderer.ROW_HEIGHT)
    # Discord on a computer fits a picture into about 400 by 300.
    assert card.height <= height(300)
    assert "12–19 of 20" in drawn
    assert list(visible_rows(20, 0)) == list(range(8))
    assert list(visible_rows(20, 15)) == list(range(11, 19))
    assert list(visible_rows(20, 19)) == list(range(12, 20))
    assert list(visible_rows(3, 2)) == [0, 1, 2]
    # A selection outside the list is clamped instead of failing.
    assert opened(render_reminders_card(rows, NOW, selected=99)).height == card.height
    assert opened(render_reminders_card(rows[:1], NOW, selected=-5)).height == height(fixed_height() + renderer.ROW_HEIGHT)


def test_a_card_needs_a_reminder():
    with pytest.raises(ValueError):
        render_reminders_card([], NOW)


def test_days_are_short_and_unambiguous():
    assert day_label(NOW + timedelta(hours=1), NOW) == "Today"
    assert day_label(NOW + timedelta(days=1), NOW) == "Thu 12"
    assert day_label(NOW + timedelta(days=6), NOW) == "Tue 17"
    # From a week on a weekday would name the wrong week.
    assert day_label(NOW + timedelta(days=7), NOW) == "Nov 18"
    assert day_label(NOW - timedelta(days=1), NOW) == "Nov 10"
    # Stored times without a zone are UTC.
    assert day_label(datetime(2026, 11, 11, 23, 59), NOW) == "Today"


def test_rows_describe_themselves():
    multi = ReminderRow(1, NOW, "\n  \nBear Trap — bring heroes\nsecond line")

    assert multi.title == "Bear Trap — bring heroes"
    assert ReminderRow(1, NOW, "   ").title == "Reminder"
    assert len(ReminderRow(1, NOW, "x" * 5000).title) == 160
    labels = [ReminderRow(1, NOW, "m", days).repeat_label for days in (None, 1, 7, 28)]
    assert labels == ["", "daily", "weekly", "every 28 days"]


def test_a_very_long_message_does_not_slow_the_card_down():
    import time

    rows = [ReminderRow(index, NOW + timedelta(hours=index), "Castle Battle — збір 12:00 " * 200) for index in range(8)]

    started = time.perf_counter()
    card = opened(render_reminders_card(rows, NOW))

    assert card.width and time.perf_counter() - started < 3.0
