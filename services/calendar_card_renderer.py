"""Renders the event calendar as PNG cards for Discord embeds.

Two kinds of cards:

* **Today** — ``render_today_cards``: one list, a row per event, under headings that say
  what the date on the right is: when an event ends (today, or its last day) or starts.
  Packs come last. The daily post is drawn once in the morning and read all day, so a row
  has the end itself and never the time left.
* **Week** — ``render_week_cards``: a timeline (one row per event, one column per game
  day) for events, and another for packs.

Discord shows an embed image in a small box (roughly 400 x 300 points on a computer, 340
wide on a phone): a taller picture is scaled down until the text is unreadable. No card
is taller than ``MAX_CARD_HEIGHT``; what does not fit goes into another picture, which the
message shows in an embed of its own.

Everything here is CPU-bound and synchronous: callers on the event loop must go
through ``asyncio.to_thread``. A lock serializes rendering, because FreeType font
objects are shared between calls and are not safe to use from several threads at once.

Event artwork is read from ``images/events/<event key>.png`` (the key is the API's
``event`` id, which is also the file name on kingshot.net). Artwork for events that
are not bundled can be passed as raw PNG bytes in ``extra_icons``; an event without
any artwork gets a lettered tile in its category color.
"""

from __future__ import annotations

import functools
import io
import logging
import math
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from collections.abc import Iterable, Mapping, Sequence

from PIL import Image, ImageDraw

from services.card_drawing import (
    AMBER,
    BACKGROUND,
    BLUE,
    CARD_WIDTH,
    GOOD,
    HEADER_HEIGHT,
    MIN_TEXT_SIZE,
    MUTED,
    NOTE_SIZE,
    PADDING,
    RED,
    RENDER_LOCK as _RENDER_LOCK,
    ROOT_DIR,
    SCALE,
    SPECIAL,
    TEXT,
    TITLE_SIZE,
    TODAY_TINT,
    Card as _Card,
    Color,
    ellipsize as _ellipsize,
    get_font as _font,
    mix as _mix,
    px as _px,
    text_width as _width,
)
from services.kingshot_calendar_service import (
    CATEGORY_ALLIANCE,
    CATEGORY_DEALS,
    CATEGORY_GROWTH,
    CATEGORY_PACK,
    CATEGORY_SPECIAL,
    CATEGORY_WAR,
    CalendarDigest,
    CalendarEvent,
    CalendarWeek,
    start_of_day,
)

logger = logging.getLogger(__name__)

EVENT_ICONS_DIR = ROOT_DIR / "images" / "events"

# Discord on a computer scales a picture down when it is taller than about this.
MAX_CARD_HEIGHT = 332
CARD_BOTTOM = 4
TODAY_ROW_HEIGHT = 26
MORE_HEIGHT = 20
_ROW_TEXT_LEFT = PADDING + 29.0
# Longer lists would take more pictures than anybody scrolls through.
MAX_RUNNING = 14
MAX_UPCOMING = 6
MAX_PACKS = 6
MAX_TIMELINE_ROWS = 20

TIMELINE_LABEL_WIDTH = 174
TIMELINE_DAYS_HEIGHT = 34
TIMELINE_ROW_HEIGHT = 24
TIMELINE_LEGEND_HEIGHT = 18
TIMELINE_BOTTOM = 6
BAR_HEIGHT = 11
ROWS_PER_TIMELINE = int(
    (MAX_CARD_HEIGHT - HEADER_HEIGHT - TIMELINE_DAYS_HEIGHT - TIMELINE_LEGEND_HEIGHT - TIMELINE_BOTTOM)
    // TIMELINE_ROW_HEIGHT
)

# A dimmed bar is an event that is over, so no category is gray. Deals and packs are both
# things to buy; they are never on one card and share a color.
CATEGORY_COLORS: dict[str, Color] = {
    CATEGORY_WAR: RED,
    CATEGORY_ALLIANCE: BLUE,
    CATEGORY_GROWTH: GOOD,
    CATEGORY_DEALS: AMBER,
    CATEGORY_SPECIAL: SPECIAL,
    CATEGORY_PACK: AMBER,
}
# As the site's calendar names them. In the order of the legend.
CATEGORY_NAMES: dict[str, str] = {
    CATEGORY_WAR: "War",
    CATEGORY_ALLIANCE: "Alliance",
    CATEGORY_GROWTH: "Growth",
    CATEGORY_DEALS: "Deals",
    CATEGORY_SPECIAL: "Other",
}

_MIDNIGHT = time(0, 0)


def category_color(event: CalendarEvent) -> Color:
    return CATEGORY_COLORS.get(event.category, CATEGORY_COLORS[CATEGORY_SPECIAL])


# ----------------------------------------------------------------------- text


def _day_label(day: datetime, now: datetime) -> str:
    """``Thu 24``, or ``Dec 30`` from a week away, when a weekday could be either of two."""
    return f"{day:%a} {day.day}" if (day.date() - now.date()).days < 7 else f"{day:%b} {day.day}"


def _ends_label(event: CalendarEvent, now: datetime) -> str:
    """When an event ends, in game time: the hour today, or its last full day.

    An event that ends at Friday's reset is shown as ``Thu 24``, the way the game and the
    site's calendar count it.
    """
    at_reset = event.end.time() == _MIDNIGHT or event.day_precision
    if event.end <= start_of_day(now) + timedelta(days=1):
        return "at reset" if at_reset else f"{event.end:%H:%M}"
    label = _day_label(event.end - timedelta(seconds=1), now)
    return label if at_reset else f"{label}, {event.end:%H:%M}"


def _starts_label(event: CalendarEvent, now: datetime) -> str:
    """When an event starts, in game time; the hour is left out when it is the reset or unknown."""
    label = "today" if event.start.date() == now.date() else _day_label(event.start, now)
    if event.start.time() == _MIDNIGHT or event.day_precision:
        return label
    return f"{label}, {event.start:%H:%M}"


# ---------------------------------------------------------------------- icons


@functools.lru_cache(maxsize=512)
def _bundled_icon(key: str, size: int) -> Image.Image | None:
    # Keys come from a third-party API: never let one walk out of the artwork folder.
    if not key or not all(char.isalnum() or char in "-_" for char in key):
        return None
    path = EVENT_ICONS_DIR / f"{key}.png"
    try:
        with Image.open(path) as source:
            return _fit(source.convert("RGBA"), size)
    except FileNotFoundError:
        return None
    except Exception:
        logger.warning("Could not read event artwork %s", path, exc_info=True)
        return None


def has_bundled_icon(key: str) -> bool:
    return _bundled_icon(key, _px(32)) is not None


def _fit(image: Image.Image, size: int) -> Image.Image:
    image.thumbnail((size, size), Image.LANCZOS)
    return image


def _icon(event: CalendarEvent, size: int, extra_icons: Mapping[str, bytes] | None) -> Image.Image:
    icon = _bundled_icon(event.key, size)
    if icon is None and extra_icons and extra_icons.get(event.key):
        try:
            with Image.open(io.BytesIO(extra_icons[event.key])) as source:
                icon = _fit(source.convert("RGBA"), size)
        except Exception:
            logger.debug("Could not decode downloaded artwork for %s", event.key, exc_info=True)
    return icon if icon is not None else _placeholder_icon(event, size)


def _placeholder_icon(event: CalendarEvent, size: int) -> Image.Image:
    """A lettered tile in the category color for events without artwork."""
    color = category_color(event)
    # Drawn larger and scaled down, which smooths the corners.
    tile = Image.new("RGBA", (size * 4, size * 4), (0, 0, 0, 0))
    ImageDraw.Draw(tile).rounded_rectangle(
        (0, 0, tile.width - 1, tile.height - 1), radius=size, fill=_mix(color, BACKGROUND, 0.22) + (255,)
    )
    tile = tile.resize((size, size), Image.LANCZOS)
    letter = next((char for char in event.title if char.isalnum()), "?").upper()
    font = _font(max(MIN_TEXT_SIZE, size * 0.56 / SCALE), 600)
    ImageDraw.Draw(tile).text((size / 2, size / 2), letter, font=font, fill=color, anchor="mm")
    return tile


# ---------------------------------------------------------------- today cards


@dataclass(frozen=True)
class _Section:
    """Rows under one heading, which says what the date on the right of each row is."""

    title: str
    rows: tuple[tuple[CalendarEvent, str], ...]
    # How many more there are than are listed.
    hidden: int = 0

    @property
    def height(self) -> float:
        return HEADER_HEIGHT + len(self.rows) * TODAY_ROW_HEIGHT + (MORE_HEIGHT if self.hidden else 0)


def _today_sections(digest: CalendarDigest, now: datetime) -> list[_Section]:
    def section(title: str, events: Sequence[CalendarEvent], limit: int, label) -> _Section:
        shown = tuple((event, label(event)) for event in events[:limit])
        return _Section(title, shown, len(events) - len(shown))

    def by_end(event: CalendarEvent):
        return event.end, event.title

    running = sorted(
        (
            event
            for event in (*digest.starting_today, *digest.ending_today, *digest.running)
            if event.is_active(now)
        ),
        key=by_end,
    )
    tomorrow = start_of_day(now) + timedelta(days=1)
    ending = [event for event in running if event.end <= tomorrow]
    # Events that start later today belong with what is coming.
    upcoming = [event for event in digest.starting_today if event.start > now]
    upcoming.extend(event for _, day_events in digest.upcoming for event in day_events)
    packs = sorted((*digest.packs_starting, *digest.packs_ending, *digest.packs_running), key=by_end)

    def pack_label(event: CalendarEvent) -> str:
        return _ends_label(event, now) if event.is_active(now) else f"from {event.start:%H:%M}"

    sections = (
        section("Ends today", ending, MAX_RUNNING, lambda event: _ends_label(event, now)),
        section("Running until", running[len(ending):], max(1, MAX_RUNNING - len(ending)), lambda event: _ends_label(event, now)),
        section("Starts soon", upcoming, MAX_UPCOMING, lambda event: _starts_label(event, now)),
        section("Packs on sale until", packs, MAX_PACKS, pack_label),
    )
    return [item for item in sections if item.rows]


def _pages(sections: Iterable[_Section]) -> list[list[_Section]]:
    """Sections cut into pictures. One that does not fit goes on in the next picture, under
    its heading again; a heading is never left with a single row of several."""
    pages: list[list[_Section]] = []
    room = 0.0
    for section in sections:
        while True:
            fits = int((room - HEADER_HEIGHT) // TODAY_ROW_HEIGHT)
            if section.height <= room:
                pages[-1].append(section)
                room -= section.height
                break
            if fits >= 2 and len(section.rows) > 2:
                # At least one row is left to stand above "and N more" in the next picture.
                fits = min(fits, len(section.rows) - 1)
                pages[-1].append(_Section(section.title, section.rows[:fits]))
                section = _Section(section.title, section.rows[fits:], section.hidden)
            pages.append([])
            room = float(MAX_CARD_HEIGHT - CARD_BOTTOM)
    return pages


def _marks(event: CalendarEvent, now: datetime) -> list[tuple[str, Color]]:
    """Words after a title: what the date alone does not say."""
    marks: list[tuple[str, Color]] = []
    if event.is_active(now) and event.start >= start_of_day(now):
        marks.append(("new", GOOD))
    if event.estimated:
        marks.append(("estimated", MUTED))
    # A day alone means the reset; here nobody knows the hour.
    if event.day_precision and event.start > now:
        marks.append(("hour unknown", MUTED))
    return marks


def _today_row(card: _Card, event: CalendarEvent, when: str, top: float, now: datetime, extra_icons) -> None:
    middle = top + TODAY_ROW_HEIGHT / 2
    card.paste(_icon(event, _px(21), extra_icons), PADDING, middle - 10.5, 21)
    when_color = MUTED if when == "at reset" else TEXT
    right = CARD_WIDTH - PADDING
    right -= card.text(right, middle, when, _font(TITLE_SIZE, 600), when_color, anchor="rm") + 8
    title_font, mark_font = _font(TITLE_SIZE, 600), _font(NOTE_SIZE, 500)
    marks = _marks(event, now)

    def room() -> float:
        """What is left for the title, in points."""
        return right - _ROW_TEXT_LEFT - sum(_width(text, mark_font) / SCALE + 6 for text, _ in marks)

    # The name matters more than the last of several words after it.
    while len(marks) > 1 and _width(event.display_title, title_font) / SCALE > room():
        marks.pop()
    title = _ellipsize(event.display_title, title_font, _px(room()))
    cursor = _ROW_TEXT_LEFT + card.text(_ROW_TEXT_LEFT, middle, title, title_font, TEXT, anchor="lm")
    # On the baseline of the title, not in the middle of the row: the words are smaller.
    baseline = middle + TITLE_SIZE * 0.33
    for text, color in marks:
        cursor += card.text(cursor + 6, baseline, text, mark_font, color) + 6


def _today_card(sections: Sequence[_Section], now: datetime, extra_icons, *, lights: bool) -> bytes:
    card = _Card(sum(section.height for section in sections) + CARD_BOTTOM, lights=lights)
    top = 0.0
    for index, section in enumerate(sections):
        if index:
            card.line(0, top, CARD_WIDTH, top)
        card.header(top, section.title, note="" if index else "game time (UTC)")
        top += HEADER_HEIGHT
        for row, (event, when) in enumerate(section.rows):
            if row:
                card.line(_ROW_TEXT_LEFT, top, CARD_WIDTH - PADDING, top)
            _today_row(card, event, when, top, now, extra_icons)
            top += TODAY_ROW_HEIGHT
        if section.hidden:
            more = f"and {section.hidden} more"
            card.text(_ROW_TEXT_LEFT, top + MORE_HEIGHT / 2 - 1, more, _font(NOTE_SIZE, 400), MUTED, anchor="lm")
            top += MORE_HEIGHT
    return card.png()


def render_today_cards(
    digest: CalendarDigest,
    now: datetime,
    extra_icons: Mapping[str, bytes] | None = None,
) -> list[bytes]:
    """PNG cards for one game day: what is on, what starts soon and the packs on sale.

    No image at all when there is nothing to show.
    """
    pages = _pages(_today_sections(digest, now))
    with _RENDER_LOCK:
        return [_today_card(page, now, extra_icons, lights=not index) for index, page in enumerate(pages)]


# ----------------------------------------------------------------- week cards


def _span_note(event: CalendarEvent, now: datetime) -> str:
    """Hours worth showing next to a bar: only when the event does not run reset to reset."""
    if event.day_precision:
        return ""
    starts_at_reset = event.start.time() == _MIDNIGHT
    ends_at_reset = event.end.time() == _MIDNIGHT
    if starts_at_reset and ends_at_reset:
        return ""
    if not starts_at_reset and not ends_at_reset:
        if event.end - event.start < timedelta(days=1):
            return f"{event.start:%H:%M}–{event.end:%H:%M}"
        # Two hours of different days read as one short span: only the next one is told.
        starts_at_reset = event.start <= now
    return f"until {event.end:%H:%M}" if starts_at_reset else f"from {event.start:%H:%M}"


def _timeline_rows(events: Iterable[CalendarEvent], week_start: datetime) -> list[list[CalendarEvent]]:
    """One row per event: an event that runs twice in a week gets two bars on its row."""
    rows: dict[tuple[str, str], list[CalendarEvent]] = {}
    for event in sorted(events, key=lambda event: (max(event.start, week_start), event.end, event.title)):
        rows.setdefault((event.key, event.phase), []).append(event)
    return list(rows.values())


def _legend(rows: Sequence[Sequence[CalendarEvent]], now: datetime) -> tuple[list[str], bool]:
    """What a card has to explain: the categories on it, and whether it has a striped bar."""
    events = [event for row in rows for event in row]
    present = {event.category if event.category in CATEGORY_COLORS else CATEGORY_SPECIAL for event in events}
    # One color needs no name: the card is one category, or the packs.
    categories = [category for category in CATEGORY_NAMES if category in present] if len(present) > 1 else []
    return categories, any(event.estimated and not event.has_ended(now) for event in events)


def _draw_legend(card: _Card, middle: float, categories: Iterable[str], estimated: bool) -> None:
    font = _font(NOTE_SIZE, 400)
    left = float(PADDING)
    for category in categories:
        card.bar(left, middle - 3.5, 7, 7, CATEGORY_COLORS[category], radius=2)
        left += 20.5 + card.text(left + 10.5, middle, CATEGORY_NAMES[category], font, MUTED, anchor="lm")
    if estimated:
        card.striped_bar(left, middle - 3.5, 15, 7, MUTED, radius=2)
        card.text(left + 18.5, middle, "estimated", font, MUTED, anchor="lm")


def _timeline_card(
    title: str,
    rows: Sequence[Sequence[CalendarEvent]],
    week_start: datetime,
    now: datetime,
    extra_icons,
    *,
    hidden: int = 0,
    lights: bool = True,
) -> bytes:
    """One picture of a timeline; ``title`` is empty on a picture that goes on from another."""
    week_end = week_start + timedelta(days=7)
    header_height = HEADER_HEIGHT if title else 0
    rows_top = header_height + TIMELINE_DAYS_HEIGHT
    rows_height = len(rows) * TIMELINE_ROW_HEIGHT
    bottom = rows_top + rows_height
    categories, estimated = _legend(rows, now)
    legend_height = TIMELINE_LEGEND_HEIGHT if categories or estimated else 0
    card = _Card(bottom + (MORE_HEIGHT if hidden else 0) + legend_height + TIMELINE_BOTTOM, lights=lights)
    if title:
        card.header(0, title, note="game time (UTC)")

    chart_left = TIMELINE_LABEL_WIDTH
    chart_width = CARD_WIDTH - PADDING - chart_left
    day_width = chart_width / 7
    today = start_of_day(now)

    def x_at(moment: datetime) -> float:
        return chart_left + chart_width * ((moment - week_start) / (week_end - week_start))

    for offset in range(7):
        day = week_start + timedelta(days=offset)
        left = chart_left + offset * day_width
        is_today = day == today
        if is_today:
            # Under the line of the header, when there is one.
            tint_top = _px(header_height) + (1 if title else 0)
            card.draw.rectangle((_px(left), tint_top, _px(left + day_width), _px(bottom + 3)), fill=TODAY_TINT)
        # A day is narrower than its name and number side by side.
        for line, text in enumerate((f"{day:%a}", str(day.day))):
            card.text(
                left + day_width / 2,
                header_height + 9 + line * 12.5,
                text,
                _font(NOTE_SIZE, 600 if is_today else 400),
                TEXT if is_today else MUTED,
                anchor="mm",
            )
    for offset in range(8):
        x = chart_left + offset * day_width
        card.line(x, rows_top - 4, x, bottom + 3)

    label_font = _font(12, 500)
    # Hours beside a bar. At a readable size they often do not fit a short bar's
    # neighbourhood; _timeline_bar then leaves them out (the bar still shows the span).
    note_font = _font(NOTE_SIZE, 500)
    for index, row in enumerate(rows):
        top = rows_top + index * TIMELINE_ROW_HEIGHT
        middle = top + TIMELINE_ROW_HEIGHT / 2
        first = row[0]
        card.paste(_icon(first, _px(17), extra_icons), PADDING, middle - 8.5, 17)
        label = _ellipsize(first.display_title, label_font, _px(chart_left - PADDING - 23))
        all_ended = all(event.has_ended(now) for event in row)
        card.text(PADDING + 20, middle, label, label_font, MUTED if all_ended else TEXT, anchor="lm")
        for event in row:
            _timeline_bar(card, event, middle, x_at, week_start, week_end, now, chart_left, note_font)

    if week_start <= now < week_end:
        x = x_at(now)
        card.draw.line((_px(x), _px(rows_top - 2), _px(x), _px(bottom + 3)), fill=TEXT, width=max(1, _px(0.8)))
        card.dot(x, rows_top - 2, 2, TEXT)
    if hidden:
        card.text(PADDING + 20, bottom + 12, f"and {hidden} more", _font(NOTE_SIZE, 400), MUTED, anchor="lm")
    if legend_height:
        _draw_legend(card, card.height - 12, categories, estimated)
    return card.png()


def _timeline_bar(
    card: _Card,
    event: CalendarEvent,
    middle: float,
    x_at,
    week_start: datetime,
    week_end: datetime,
    now: datetime,
    chart_left: float,
    note_font,
) -> None:
    """Draw one event's bar on its row, with its hours when they are unusual."""
    ended = event.has_ended(now)
    base = category_color(event)
    bar_left = x_at(max(event.start, week_start)) + 0.5
    bar_width = max(3.0, x_at(min(event.end, week_end)) - bar_left - 0.5)
    top = middle - BAR_HEIGHT / 2
    striped = event.estimated and not ended
    if striped:
        card.striped_bar(bar_left, top, bar_width, BAR_HEIGHT, base, radius=2.5)
    else:
        fill = _mix(base, BACKGROUND, 0.3 if ended else 1.0)
        card.bar(bar_left, top, bar_width, BAR_HEIGHT, fill, radius=2.5)
        # Square off the side that continues outside this week.
        edge = min(4.0, bar_width)
        if event.start < week_start:
            card.bar(bar_left, top, edge, BAR_HEIGHT, fill, radius=0)
        if event.end > week_end:
            card.bar(bar_left + bar_width - edge, top, edge, BAR_HEIGHT, fill, radius=0)

    note = _span_note(event, now)
    if note:
        note_width = _width(note, note_font) / SCALE
        after = bar_left + bar_width + 4
        if after + note_width <= CARD_WIDTH - PADDING:
            card.text(after, middle, note, note_font, MUTED, anchor="lm")
        elif bar_width >= note_width + 8 and not striped:
            # No room beside the bar: write the hours on it.
            card.text(bar_left + bar_width - 4, middle, note, note_font, BACKGROUND, anchor="rm")
        elif bar_left - 4 - note_width >= chart_left:
            card.text(bar_left - 4, middle, note, note_font, MUTED, anchor="rm")


def _timeline_cards(
    title: str, rows: Sequence[Sequence[CalendarEvent]], week_start: datetime, now: datetime, extra_icons, *, lights: bool
) -> list[bytes]:
    """A timeline in as many pictures of even size as it needs."""
    shown = rows[:MAX_TIMELINE_ROWS]
    if not shown:
        return []
    size = math.ceil(len(shown) / math.ceil(len(shown) / ROWS_PER_TIMELINE))
    cards = []
    for start in range(0, len(shown), size):
        last = start + size >= len(shown)
        cards.append(
            _timeline_card(
                "" if start else title,
                shown[start : start + size],
                week_start,
                now,
                extra_icons,
                hidden=len(rows) - len(shown) if last else 0,
                lights=lights and not start,
            )
        )
    return cards


def render_week_cards(
    week: CalendarWeek,
    now: datetime,
    extra_icons: Mapping[str, bytes] | None = None,
    *,
    title: str = "This week",
) -> list[bytes]:
    """PNG timelines for one game week: events, then packs. Empty ones are left out."""
    events: list[CalendarEvent] = [event for event in week.carried_over if not event.has_ended(now)]
    for _, day_events in week.days:
        events.extend(day_events)

    regular = _timeline_rows((event for event in events if not event.is_pack), week.start)
    packs = _timeline_rows((event for event in events if event.is_pack), week.start)
    with _RENDER_LOCK:
        cards = _timeline_cards(title, regular, week.start, now, extra_icons, lights=True)
        return cards + _timeline_cards("Packs", packs, week.start, now, extra_icons, lights=not cards)


def missing_icon_keys(events: Iterable[CalendarEvent]) -> list[str]:
    """Event keys without bundled artwork, in first-seen order."""
    return list(dict.fromkeys(event.key for event in events if not has_bundled_icon(event.key)))
