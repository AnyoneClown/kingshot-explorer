"""A card with all reminders of a channel.

The strip on top is the next seven days with a mark for every reminder; the list below
has their dates, texts and repeats. The embed next to the card is about the selected
reminder: the card highlights it and does not repeat its details. Times are game time
(UTC); the embed keeps the exact time as a Discord timestamp in the reader's own zone.

CPU-bound and synchronous: callers on the event loop go through ``asyncio.to_thread``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
from collections.abc import Sequence

from services.card_drawing import (
    AMBER,
    BACKGROUND,
    BLUE,
    CARD_WIDTH,
    HEADER_HEIGHT,
    MUTED,
    NOTE_SIZE,
    PADDING,
    RED,
    RENDER_LOCK,
    ROW_SIZE,
    SCALE,
    TEXT,
    TRACK,
    Card,
    can_draw,
    ellipsize,
    get_font,
    mix,
    px,
    text_width,
)

CARD_FILENAME = "reminders.png"
WEEK_HEIGHT = 50
ROW_HEIGHT = 25
MAX_ROWS = 8
WEEK_DAYS = 7


@dataclass(frozen=True)
class ReminderRow:
    """One reminder as the card shows it. ``when`` is its trigger time."""

    # Its place in the list, counted from 1 (a row's id in the database has 19 digits).
    number: int | None
    when: datetime
    message: str
    repeat_every_days: int | None = None
    has_problem: bool = False

    @property
    def title(self) -> str:
        """The first line of the message that has any text (the card never needs more than a line)."""
        return next((line.strip()[:160] for line in self.message.splitlines() if line.strip()), "Reminder")

    @property
    def repeat_label(self) -> str:
        """``daily``, ``weekly`` or ``every 2 days``; empty for a reminder that comes once."""
        if not self.repeat_every_days:
            return ""
        return {1: "daily", 7: "weekly"}.get(self.repeat_every_days, f"every {self.repeat_every_days} days")


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def day_label(when: datetime, now: datetime) -> str:
    """The day of a reminder, as the strip of the week calls it; a date once it is further away."""
    when, now = _utc(when), _utc(now)
    days_away = (when.date() - now.date()).days
    if days_away == 0:
        return "Today"
    return f"{when:%a} {when.day}" if 0 < days_away < WEEK_DAYS else f"{when:%b} {when.day}"


def visible_rows(count: int, selected: int, limit: int = MAX_ROWS) -> range:
    """Which rows the list shows: a window that always contains the selected one."""
    if count <= limit:
        return range(count)
    start = min(max(0, selected - limit // 2), count - limit)
    return range(start, start + limit)


def _week(card: Card, top: float, rows: Sequence[ReminderRow], selected: int, now: datetime) -> None:
    """The next seven days, with a mark at the time of every reminder."""
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=WEEK_DAYS)
    left, width = PADDING, CARD_WIDTH - PADDING * 2
    day_width = width / WEEK_DAYS
    track_y = top + 33
    card.bar(left, track_y - 1.5, width, 3, TRACK)
    for offset in range(WEEK_DAYS):
        day = start + timedelta(days=offset)
        x = left + offset * day_width
        if offset:
            card.line(x, top + 24, x, top + 42)
        today = offset == 0
        font = get_font(NOTE_SIZE, 600 if today else 400)
        card.text(x + day_width / 2, top + 14, day_label(day, now), font, TEXT if today else MUTED, anchor="mm")
    # The time already passed today is dimmed, so "now" is visible on the strip.
    passed = width * ((now - start) / (end - start))
    card.bar(left, track_y - 1.5, passed, 3, mix(TEXT, BACKGROUND, 0.35))
    marks = [(index, _utc(row.when)) for index, row in enumerate(rows) if start <= _utc(row.when) < end]
    # The selected mark is drawn last, on top of its neighbours.
    for index, when in sorted(marks, key=lambda mark: mark[0] == selected):
        x = left + width * ((when - start) / (end - start))
        chosen = index == selected
        radius = 4.4 if chosen else 3.0
        # A ring of the ground keeps marks that touch apart.
        card.dot(x, track_y, radius + 0.8, BACKGROUND)
        card.dot(x, track_y, radius, AMBER if chosen else BLUE)
    card.line(0, top + WEEK_HEIGHT, CARD_WIDTH, top + WEEK_HEIGHT)


def _list(card: Card, top: float, rows: Sequence[ReminderRow], chosen: int, now: datetime) -> None:
    """One line per reminder: its number, day and time, text, and how often it comes."""
    small, day_font = get_font(NOTE_SIZE, 500), get_font(ROW_SIZE, 500)
    numbers = [f"#{row.number}" if row.number is not None else "–" for row in rows]
    days = [day_label(row.when, now) for row in rows]
    # Columns are as wide as what is in them, so the texts get all the room there is.
    day_left = PADDING + max(text_width(number, small) for number in numbers) / SCALE + 9
    time_right = day_left + max(text_width(day, day_font) for day in days) / SCALE + 7 + text_width("00:00", day_font) / SCALE
    title_left = time_right + 12
    for index, row in enumerate(rows):
        row_top = top + index * ROW_HEIGHT
        middle = row_top + ROW_HEIGHT / 2
        selected = index == chosen
        if selected:
            card.draw.rectangle((0, px(row_top), px(CARD_WIDTH), px(row_top + ROW_HEIGHT)), fill=mix(AMBER, BACKGROUND, 0.13))
        card.text(PADDING, middle, numbers[index], small, AMBER if selected else MUTED, anchor="lm")
        card.text(day_left, middle, days[index], day_font, TEXT, anchor="lm")
        card.text(time_right, middle, f"{_utc(row.when):%H:%M}", day_font, TEXT, anchor="rm")
        right = float(CARD_WIDTH - PADDING)
        # A reminder that was not delivered says so here; how often it comes is in its embed.
        note, color = ("problem", RED) if row.has_problem else (row.repeat_label, MUTED)
        if note:
            right -= card.text(right, middle, note, small, color, anchor="rm") + 8
        title_font = get_font(ROW_SIZE, 600 if selected else 500)
        drawable = can_draw(row.title, title_font)
        title = ellipsize(row.title if drawable else "Reminder", title_font, px(right - title_left))
        card.text(title_left, middle, title, title_font, TEXT if drawable else MUTED, anchor="lm")


def render_reminders_card(rows: Sequence[ReminderRow], now: datetime, *, selected: int = 0) -> bytes:
    """Draw the reminders in ``rows`` (soonest first), highlighting ``rows[selected]``."""
    if not rows:
        raise ValueError("a reminders card needs at least one reminder")
    selected = min(max(0, selected), len(rows) - 1)
    now = _utc(now)
    shown = visible_rows(len(rows), selected)
    count = str(len(rows))
    if len(shown) < len(rows):
        count = f"{shown[0] + 1}–{shown[-1] + 1} of {count}"
    with RENDER_LOCK:
        card = Card(HEADER_HEIGHT + WEEK_HEIGHT + len(shown) * ROW_HEIGHT)
        card.header(0, "Reminders in this channel", count=count, note="times in UTC")
        _week(card, HEADER_HEIGHT, rows, selected, now)
        _list(card, HEADER_HEIGHT + WEEK_HEIGHT, [rows[index] for index in shown], selected - shown[0], now)
        return card.png()
