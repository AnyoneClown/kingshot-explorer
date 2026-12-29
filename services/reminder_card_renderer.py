"""A dashboard card for a channel's reminders.

One picture answers what is coming and when: a strip of the next seven days with a mark
for every reminder, and the list of upcoming reminders, the chosen one in amber. Times are
game time (UTC); the embed next to the card keeps the exact time as a Discord timestamp in
the reader's own zone. The panel stays in a channel, so the picture has no countdown.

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
    PADDING,
    RED_TEXT,
    RENDER_LOCK,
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
WEEK_HEIGHT = 44
ROW_HEIGHT = 27
# The line that counts what the list leaves out, before it or after it.
COUNT_HEIGHT = 22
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
    targets: str = "@everyone"
    has_problem: bool = False

    @property
    def title(self) -> str:
        """The first line of the message that has any text (the card never needs more than a line)."""
        return next((line.strip()[:160] for line in self.message.splitlines() if line.strip()), "Reminder")

    @property
    def repeat_label(self) -> str:
        if not self.repeat_every_days:
            return ""
        return "every day" if self.repeat_every_days == 1 else f"every {self.repeat_every_days} days"


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def moment_label(when: datetime, now: datetime) -> str:
    """A date and time, as short as it can be without being ambiguous."""
    when, now = _utc(when), _utc(now)
    days_away = (when.date() - now.date()).days
    if days_away == 0:
        day = "Today"
    elif days_away == 1:
        day = "Tomorrow"
    elif 1 < days_away < 7:
        day = f"{when:%a} {when.day}"
    else:
        day = f"{when:%b} {when.day}"
    return f"{day}, {when:%H:%M}"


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
    for offset in range(WEEK_DAYS):
        day = start + timedelta(days=offset)
        center = left + (offset + 0.5) * width / WEEK_DAYS
        label = f"{day:%a} {day.day}" if offset else "Today"
        card.text(
            center, top + 12, label, get_font(10.5, 400 if offset else 700), MUTED if offset else TEXT, anchor="mm"
        )
    card.bar(left, top + 27, width, 4, TRACK)
    marks = [(index, _utc(row.when)) for index, row in enumerate(rows) if start <= _utc(row.when) < end]
    # The chosen mark is drawn last, on top of its neighbours.
    for index, when in sorted(marks, key=lambda mark: mark[0] == selected):
        x = left + width * ((when - start) / (end - start))
        card.box(x - 4, top + 25, 8, 8, AMBER if index == selected else BLUE, radius=4)
    card.line(0, top + 42, CARD_WIDTH, top + 42)


def _list_row(card: Card, top: float, row: ReminderRow, now: datetime, when_left: float, *, chosen: bool) -> None:
    middle = top + ROW_HEIGHT / 2
    if chosen:
        card.box(0, top, CARD_WIDTH, ROW_HEIGHT, mix(AMBER, BACKGROUND, 0.14))
        card.box(0, top, 2.5, ROW_HEIGHT, AMBER)
    card.text(PADDING, middle, _identifier(row), get_font(10.5, 500), MUTED, anchor="lm")
    card.text(when_left, middle, moment_label(row.when, now), get_font(11, 700), TEXT, anchor="lm")
    right = CARD_WIDTH - PADDING
    if row.has_problem:
        right -= card.text(right, middle, "problem", get_font(10.5, 600), RED_TEXT, anchor="rm") + 10
    elif row.repeat_label:
        right -= card.text(right, middle, row.repeat_label, get_font(10.5, 400), MUTED, anchor="rm") + 10
    title_left, title_font = when_left + 98, get_font(12, 500)
    # A title of emoji alone, or in a script the fonts do not have, would leave an empty row.
    title, color = (row.title, TEXT) if can_draw(row.title, title_font) else ("Reminder", MUTED)
    card.text(title_left, middle, ellipsize(title, title_font, px(right - title_left)), title_font, color, anchor="lm")


def _identifier(row: ReminderRow) -> str:
    return "–" if row.number is None else f"#{row.number}"


def render_reminders_card(rows: Sequence[ReminderRow], now: datetime, *, selected: int = 0) -> bytes:
    """Draw the dashboard for ``rows`` (soonest first), highlighting ``rows[selected]``."""
    if not rows:
        raise ValueError("a reminders card needs at least one reminder")
    selected = min(max(0, selected), len(rows) - 1)
    now = _utc(now)
    shown = visible_rows(len(rows), selected)
    earlier, later = shown.start, len(rows) - shown.stop
    list_top = HEADER_HEIGHT + WEEK_HEIGHT + (COUNT_HEIGHT if earlier else 0)
    list_end = list_top + len(shown) * ROW_HEIGHT
    with RENDER_LOCK:
        card = Card(list_end + (COUNT_HEIGHT if later else 6))
        card.header(0, "Reminders", AMBER, note="times in UTC")
        _week(card, HEADER_HEIGHT, rows, selected, now)
        number_width = max(text_width(_identifier(rows[index]), get_font(10.5, 500)) for index in shown) / SCALE
        when_left = PADDING + max(26, number_width + 8)
        for position, index in enumerate(shown):
            _list_row(card, list_top + position * ROW_HEIGHT, rows[index], now, when_left, chosen=index == selected)
        for count, text, top in (
            (earlier, f"{earlier} earlier", list_top - COUNT_HEIGHT),
            (later, f"and {later} more", list_end),
        ):
            if count:
                card.text(CARD_WIDTH / 2, top + COUNT_HEIGHT / 2, text, get_font(10.5, 400), MUTED, anchor="mm")
        return card.png()
