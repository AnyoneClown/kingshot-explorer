"""Renders the event calendar as PNG cards for Discord embeds.

Two kinds of cards, styled after the calendar on kingshot.net (dark panel, event
artwork, a progress bar in the category color):

* **Today** — ``render_today_cards``: "Running now" as a two-column grid, and a second
  card with "Up next" and "Packs".
* **Week** — ``render_week_cards``: a timeline (one row per event, one column per game
  day) for events, and a second one for packs.

A card is posted once and read for hours, so it never says how much time is left: it names
the last day of an event, as the game does. An event that ends at the reset (00:00 UTC)
ends on the day before; an hour is given only for one that ends at another time.

Each card is its own image because Discord shows an embed image in a small box
(roughly 400 x 300 points): one tall picture with everything on it would be scaled
down until the text is unreadable. Cards are drawn at ``SCALE`` times their layout
size, so they stay sharp on high-density screens and when opened full size.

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
from datetime import date, datetime, time, timedelta
from collections.abc import Iterable, Mapping, Sequence

from PIL import Image, ImageDraw

from services.card_drawing import (
    AMBER,
    BACKGROUND,
    BLUE,
    CARD_WIDTH,
    GOOD,
    HEADER_HEIGHT,
    LILAC,
    MUTED,
    PADDING,
    RED,
    RENDER_LOCK as _RENDER_LOCK,
    ROOT_DIR,
    SCALE,
    SPECIAL,
    TEXT,
    TODAY_TINT,
    TRACK,
    Card as _Card,
    Color,
    Paint,
    badge_width as _badge_width,
    ellipsize as _ellipsize,
    get_font as _font,
    mix as _mix,
    px as _px,
    rgb as _rgb,
    rounded_tile,
    text_runs,
    text_width as _width,
)
from services.card_theme import active_theme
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

COLUMNS = 2
CELL_HEIGHT = 54
COMPACT_CELL_HEIGHT = 42
MORE_NOTE_HEIGHT = 20
# Longer lists would make a card too tall to read inside an embed.
MAX_RUNNING = 14
MAX_UPCOMING = 6
MAX_PACKS = 6
MAX_TIMELINE_ROWS = 20

TIMELINE_LABEL_WIDTH = 170
TIMELINE_DAYS_HEIGHT = 30
TIMELINE_ROW_HEIGHT = 22
LEGEND_LINE_HEIGHT = 16

CATEGORY_COLORS: dict[str, Paint] = {
    CATEGORY_WAR: RED,
    CATEGORY_ALLIANCE: BLUE,
    CATEGORY_GROWTH: GOOD,
    CATEGORY_DEALS: LILAC,
    CATEGORY_SPECIAL: SPECIAL,
    CATEGORY_PACK: AMBER,
}
# What the legend of the timeline calls them, in this order.
LEGEND_LABELS = {
    CATEGORY_WAR: "War",
    CATEGORY_ALLIANCE: "Alliance",
    CATEGORY_GROWTH: "Growth",
    CATEGORY_DEALS: "Deals",
    CATEGORY_SPECIAL: "Other",
}

_MIDNIGHT = time(0, 0)


def category_color(event: CalendarEvent) -> Paint:
    return CATEGORY_COLORS.get(event.category, CATEGORY_COLORS[CATEGORY_SPECIAL])


# ----------------------------------------------------------------------- text


def _date_label(day: date, today: date) -> str:
    """``Tue 29``, or ``Jan 14`` when a week or more away: then the weekday would mislead."""
    return f"{day:%a} {day.day}" if 0 <= (day - today).days < 7 else f"{day:%b} {day.day}"


def _ends_at_reset(event: CalendarEvent) -> bool:
    return event.end.time() == _MIDNIGHT


def last_day(event: CalendarEvent) -> date:
    """The last game day of an event: one that ends at the reset is over the day before."""
    return (event.end - timedelta(days=1)).date() if _ends_at_reset(event) else event.end.date()


def _end_label(event: CalendarEvent, now: datetime) -> tuple[str, str, str]:
    """When an event ends, in three parts: ``until``, ``Tue 29``, ``1 more day``."""
    day, today = last_day(event), now.date()
    shows_hour = not _ends_at_reset(event) and not event.day_precision
    if day <= today:
        hour = f"{event.end:%H:%M} UTC" if shows_hour else "" if event.day_precision else "at the reset"
        return "ends", "today", hour
    if shows_hour:
        return "until", _date_label(day, today), f"{event.end:%H:%M} UTC"
    more = (day - today).days
    return "until", _date_label(day, today), f"{more} more day{'' if more == 1 else 's'}"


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


def _icon(
    event: CalendarEvent, size: int, extra_icons: Mapping[str, bytes] | None, *, letter_box: bool = True
) -> Image.Image:
    """The event's artwork, or its letter; ``letter_box=False`` where the letter gets a tile anyway."""
    icon = _bundled_icon(event.key, size)
    if icon is None and extra_icons and extra_icons.get(event.key):
        try:
            with Image.open(io.BytesIO(extra_icons[event.key])) as source:
                icon = _fit(source.convert("RGBA"), size)
        except Exception:
            logger.debug("Could not decode downloaded artwork for %s", event.key, exc_info=True)
    return icon if icon is not None else _placeholder_icon(event, size, letter_box)


def _placeholder_icon(event: CalendarEvent, size: int, letter_box: bool = True) -> Image.Image:
    """A lettered tile in the category color for events without artwork."""
    color = category_color(event)
    letter = next((char for char in event.title if char.isalnum()), "?").upper()
    return _lettered_tile(letter, _rgb(color), _mix(color, BACKGROUND, 0.22) if letter_box else None, size)


@functools.lru_cache(maxsize=128)
def _lettered_tile(letter: str, color: Color, background: Color | None, size: int) -> Image.Image:
    # A little smaller than the box: artwork has empty edges too.
    side = round(size * 0.88)
    # Transparent in the letter's color, or its edges would be drawn towards black.
    tile = Image.new("RGBA", (size, size), (*color, 0))
    if background is not None:
        tile.paste(rounded_tile(side, side // 4, background), ((size - side) // 2, (size - side) // 2))
    font = _font(round(side / SCALE * 0.56, 1), 600)
    for run_font, run in text_runs(letter, font) or [(font, "?")]:
        ImageDraw.Draw(tile).text((size / 2, size / 2), run, font=run_font, fill=color, anchor="mm")
    return tile


# ----------------------------------------------------------------------- grid


def _rows(count: int) -> int:
    return (count + COLUMNS - 1) // COLUMNS


def _cell_origin(index: int, top: float, cell_height: float) -> tuple[float, float, float]:
    """Left, top and width of grid cell ``index``."""
    cell_width = CARD_WIDTH / COLUMNS
    return (index % COLUMNS) * cell_width, top + (index // COLUMNS) * cell_height, cell_width


def _grid_lines(card: _Card, top: float, count: int, cell_height: float, *, last: bool) -> None:
    rows = _rows(count)
    for row in range(1, rows + (0 if last else 1)):
        card.line(0, top + row * cell_height, CARD_WIDTH, top + row * cell_height)
    card.line(CARD_WIDTH / COLUMNS, top, CARD_WIDTH / COLUMNS, top + rows * cell_height)


def _event_badges(event: CalendarEvent, now: datetime, *, with_timing: bool = True) -> list[tuple[str, Paint]]:
    badges: list[tuple[str, Paint]] = []
    if with_timing and event.is_active(now):
        day_start = start_of_day(now)
        if event.start >= day_start:
            badges.append(("NEW", GOOD))
        elif event.end <= day_start + timedelta(days=1):
            badges.append(("LAST DAY", AMBER))
    if event.estimated:
        badges.append(("EST.", MUTED))
    return badges


def _title_with_badges(
    card: _Card, x: float, baseline: float, max_width: float, event: CalendarEvent, badges, font
) -> None:
    badges_width = sum(_badge_width(text) + 4 for text, _ in badges) + (2 if badges else 0)
    title = _ellipsize(event.display_title, font, _px(max(40.0, max_width - badges_width)))
    cursor = x + card.text(x, baseline, title, font, TEXT) + 6
    for text, color in badges:
        cursor += card.badge(cursor, baseline, text, color) + 4


# ---------------------------------------------------------------- today cards


def _running_cell(card: _Card, event: CalendarEvent, index: int, top: float, now: datetime, extra_icons) -> None:
    left, cell_top, width = _cell_origin(index, top, CELL_HEIGHT)
    text_x = left + PADDING + 38
    text_width = width - (text_x - left) - 8
    card.paste(_icon(event, _px(34), extra_icons), left + PADDING - 2, cell_top + 6, 34)
    _title_with_badges(card, text_x, cell_top + 19, text_width, event, _event_badges(event, now), _font(12, 600))

    word, day, detail = _end_label(event, now)
    baseline, detail_font = cell_top + 35, _font(10.5, 400)
    cursor = text_x + card.text(text_x, baseline, f"{word} ", detail_font, MUTED)
    cursor += card.text(cursor, baseline, day, _font(12, 700), TEXT)
    card.text(cursor + 6, baseline, detail, detail_font, MUTED)

    bar_width = width - PADDING * 2
    progress = (now - event.start) / (event.end - event.start)
    card.bar(left + PADDING, cell_top + 45, bar_width, 3, TRACK)
    card.bar(left + PADDING, cell_top + 45, bar_width * min(1.0, max(0.02, progress)), 3, category_color(event))


def _compact_cell(
    card: _Card, event: CalendarEvent, index: int, top: float, detail: str, badges, extra_icons
) -> None:
    left, cell_top, width = _cell_origin(index, top, COMPACT_CELL_HEIGHT)
    text_x = left + PADDING + 34
    text_width = width - (text_x - left) - 8
    card.paste(_icon(event, _px(28), extra_icons), left + PADDING - 1, cell_top + 7, 28)
    _title_with_badges(card, text_x, cell_top + 18, text_width, event, badges, _font(12, 600))
    detail_font = _font(10.5, 400)
    card.text(text_x, cell_top + 33, _ellipsize(detail, detail_font, _px(text_width)), detail_font, MUTED)


def _more_note(card: _Card, top: float, hidden: int) -> None:
    card.text(CARD_WIDTH / 2, top + MORE_NOTE_HEIGHT / 2, f"and {hidden} more", _font(10.5, 400), MUTED, anchor="mm")


def _running_card(events: Sequence[CalendarEvent], now: datetime, extra_icons) -> bytes:
    shown = list(events[:MAX_RUNNING])
    hidden = len(events) - len(shown)
    grid_height = _rows(len(shown)) * CELL_HEIGHT
    card = _Card(HEADER_HEIGHT + grid_height + (MORE_NOTE_HEIGHT if hidden else 4))
    card.header(0, "Running now", GOOD, note=f"{now:%a}, {now:%b} {now.day}")
    for index, event in enumerate(shown):
        _running_cell(card, event, index, HEADER_HEIGHT, now, extra_icons)
    _grid_lines(card, HEADER_HEIGHT, len(shown), CELL_HEIGHT, last=False)
    if hidden:
        _more_note(card, HEADER_HEIGHT + grid_height, hidden)
    return card.png()


def _start_label(event: CalendarEvent, now: datetime) -> str:
    today = event.start.date() == now.date()
    day = "Today" if today else _date_label(event.start.date(), now.date())
    if event.day_precision:
        return f"{day}, time not announced"
    # Everything new comes at the reset: only another hour is worth its place.
    return day if event.start.time() == _MIDNIGHT else f"{day}, {event.start:%H:%M}"


def _pack_detail(event: CalendarEvent, now: datetime) -> str:
    if event.start > now:
        return f"from {event.start:%H:%M} UTC"
    word, day, detail = _end_label(event, now)
    return f"{word} {day}" if _ends_at_reset(event) or not detail else f"{word} {day}, {detail}"


def _more_card(
    upcoming: Sequence[CalendarEvent], packs: Sequence[CalendarEvent], now: datetime, extra_icons, *, first: bool
) -> bytes:
    sections = [
        (title, color, list(events[:limit]), len(events), detail, timing)
        for title, color, events, limit, detail, timing in (
            ("Up next", CATEGORY_COLORS[CATEGORY_SPECIAL], upcoming, MAX_UPCOMING, _start_label, False),
            ("Packs", AMBER, packs, MAX_PACKS, _pack_detail, True),
        )
        if events
    ]
    height = sum(
        HEADER_HEIGHT + _rows(len(shown)) * COMPACT_CELL_HEIGHT + (MORE_NOTE_HEIGHT if total > len(shown) else 0)
        for _, _, shown, total, _, _ in sections
    )
    card = _Card(height, decorated=first)
    top = 0.0
    for position, (title, color, shown, total, detail, timing) in enumerate(sections):
        if position:
            card.line(0, top, CARD_WIDTH, top)
        card.header(top, title, color, note="times in UTC" if title == "Up next" else "")
        top += HEADER_HEIGHT
        for index, event in enumerate(shown):
            badges = _event_badges(event, now, with_timing=timing)
            _compact_cell(card, event, index, top, detail(event, now), badges, extra_icons)
        hidden = total - len(shown)
        _grid_lines(card, top, len(shown), COMPACT_CELL_HEIGHT, last=not hidden)
        top += _rows(len(shown)) * COMPACT_CELL_HEIGHT
        if hidden:
            _more_note(card, top, hidden)
            top += MORE_NOTE_HEIGHT
    return card.png()


def render_today_cards(
    digest: CalendarDigest,
    now: datetime,
    extra_icons: Mapping[str, bytes] | None = None,
) -> list[bytes]:
    """PNG cards for one game day: "Running now", then "Up next" and "Packs".

    A card is left out when it would be empty, so the result has zero to two images.
    """
    running = sorted(
        (
            event
            for event in (*digest.starting_today, *digest.ending_today, *digest.running)
            if event.is_active(now)
        ),
        key=lambda event: (event.end, event.title),
    )
    # Events that start later today belong with what is coming.
    upcoming = [event for event in digest.starting_today if event.start > now]
    upcoming.extend(event for _, day_events in digest.upcoming for event in day_events)
    packs = [
        *(event for event in digest.packs_starting),
        *digest.packs_ending,
        *digest.packs_running,
    ]
    packs.sort(key=lambda event: (not event.is_active(now), event.end, event.title))

    with _RENDER_LOCK:
        cards: list[bytes] = []
        if running:
            cards.append(_running_card(running, now, extra_icons))
        if upcoming or packs:
            cards.append(_more_card(upcoming, packs, now, extra_icons, first=not cards))
        return cards


# ----------------------------------------------------------------- week cards


def _span_note(event: CalendarEvent, week_start: datetime, week_end: datetime) -> str:
    """Hours worth showing next to a bar: those of an end that is on the chart and not at the reset."""
    if event.day_precision:
        return ""
    starts = f"{event.start:%H:%M}" if event.start >= week_start and event.start.time() != _MIDNIGHT else ""
    ends = f"{event.end:%H:%M}" if event.end <= week_end and not _ends_at_reset(event) else ""
    if starts and ends:
        return f"{starts}–{ends}"
    return f"from {starts}" if starts else f"until {ends}" if ends else ""


def _timeline_rows(events: Iterable[CalendarEvent], week_start: datetime) -> list[list[CalendarEvent]]:
    """One row per event: an event that runs twice in a week gets two bars on its row."""
    rows: dict[tuple[str, str], list[CalendarEvent]] = {}
    for event in sorted(events, key=lambda event: (max(event.start, week_start), event.end, event.title)):
        rows.setdefault((event.key, event.phase), []).append(event)
    return list(rows.values())


def _legend(rows: Sequence[Sequence[CalendarEvent]], now: datetime) -> list[tuple[str, Paint | None]]:
    """What the bars on the card mean. An estimated date is a hatch, not a color: None."""
    categories = {event.category if event.category in CATEGORY_COLORS else CATEGORY_SPECIAL for row in rows for event in row}
    # On the card of packs every bar is a pack.
    entries: list[tuple[str, Paint | None]] = [
        (label, CATEGORY_COLORS[category]) for category, label in LEGEND_LABELS.items() if category in categories
    ]
    if any(event.estimated and not event.has_ended(now) for row in rows for event in row):
        entries.append(("estimated date", None))
    return entries


def _legend_places(entries: Sequence[tuple[str, Paint | None]], more: str) -> tuple[list[tuple[float, int]], int]:
    """Where each entry starts (left edge, line), and how many lines there are with ``more`` at the right."""
    font = _font(10.5, 400)
    places: list[tuple[float, int]] = []
    left, line, right = float(PADDING), 0, CARD_WIDTH - PADDING
    for label, color in entries:
        width = (15 if color is not None else 21) + _width(label, font) / SCALE
        if left + width > right:
            left, line = float(PADDING), line + 1
        places.append((left, line))
        left += width + 14
    if more and entries and left + _width(more, font) / SCALE > right:
        line += 1
    return places, line + 1 if entries or more else 0


def _draw_legend(
    card: _Card, top: float, entries: Sequence[tuple[str, Paint | None]], places: Sequence[tuple[float, int]]
) -> None:
    font = _font(10.5, 400)
    for (label, color), (left, line) in zip(entries, places):
        y = top + line * LEGEND_LINE_HEIGHT
        if color is None:
            card.striped_bar(left, y, 16, 10, MUTED, radius=3)
        else:
            card.box(left, y, 10, 10, color, radius=3)
        card.text(left + (15 if color is not None else 21), y + 5, label, font, MUTED, anchor="lm")


def _timeline_card(
    title: str,
    color: Paint,
    rows: Sequence[Sequence[CalendarEvent]],
    week_start: datetime,
    now: datetime,
    extra_icons,
    *,
    first: bool,
) -> bytes:
    shown = list(rows[:MAX_TIMELINE_ROWS])
    more = f"and {len(rows) - len(shown)} more" if len(rows) > len(shown) else ""
    entries = _legend(shown, now)
    places, legend_lines = _legend_places(entries, more)
    week_end = week_start + timedelta(days=7)
    rows_top = HEADER_HEIGHT + TIMELINE_DAYS_HEIGHT
    bottom = rows_top + len(shown) * TIMELINE_ROW_HEIGHT
    card = _Card(bottom + 14 + legend_lines * LEGEND_LINE_HEIGHT if legend_lines else bottom + 8, decorated=first)
    card.header(0, title, color, note="times in UTC")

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
        ink = TEXT if is_today else MUTED
        if is_today:
            card.draw.rectangle(
                (_px(left), _px(HEADER_HEIGHT) + 1, _px(left + day_width), _px(bottom + 2)), fill=_rgb(TODAY_TINT)
            )
        center = left + day_width / 2
        card.text(center, HEADER_HEIGHT + 10, f"{day:%a}", _font(10.5, 700 if is_today else 400), ink, anchor="mm")
        card.text(center, HEADER_HEIGHT + 22, str(day.day), _font(10.5, 700 if is_today else 500), ink, anchor="mm")
    for offset in range(8):
        x = chart_left + offset * day_width
        card.line(x, rows_top - 1, x, bottom + 2)

    label_font = _font(10.5, 500)
    for index, row in enumerate(shown):
        top = rows_top + index * TIMELINE_ROW_HEIGHT
        middle = top + TIMELINE_ROW_HEIGHT / 2
        name = row[0]
        card.paste(_icon(name, _px(17), extra_icons), PADDING - 2, top + 2.5, 17)
        label = _ellipsize(name.display_title, label_font, _px(chart_left - PADDING - 22))
        all_ended = all(event.has_ended(now) for event in row)
        card.text(PADDING + 19, middle, label, label_font, MUTED if all_ended else TEXT, anchor="lm")
        _timeline_bars(card, row, middle, x_at, week_start, week_end, now)

    if week_start <= now < week_end:
        x = x_at(now)
        card.line(x, rows_top - 1, x, bottom + 2, TEXT, width=0.9)
    _draw_legend(card, bottom + 12, entries, places)
    if more:
        y = bottom + 17 + (legend_lines - 1) * LEGEND_LINE_HEIGHT
        card.text(CARD_WIDTH - PADDING, y, more, _font(10.5, 400), MUTED, anchor="rm")
    return card.png()


def _timeline_bars(
    card: _Card, events: Sequence[CalendarEvent], middle: float, x_at, week_start: datetime, week_end: datetime, now
) -> None:
    """The bars of one row, then their hours where the row has room for them."""
    top = middle - 4.5
    taken: list[tuple[float, float]] = []
    for event in events:
        ended = event.has_ended(now)
        base = category_color(event)
        left = x_at(max(event.start, week_start)) + 0.5
        width = max(3.0, x_at(min(event.end, week_end)) - left - 0.5)
        taken.append((left, left + width))
        if event.estimated and not ended:
            card.striped_bar(left, top, width, 9, base, radius=2.5)
            continue
        fill = _mix(base, BACKGROUND, active_theme().ended) if ended else base
        card.bar(left, top, width, 9, fill, radius=2.5)
        # Square off the side that continues outside this week.
        edge = min(4.0, width)
        if event.start < week_start:
            card.box(left, top, edge, 9, fill)
        if event.end > week_end:
            card.box(left + width - edge, top, edge, 9, fill)

    font = _font(10, 500)
    for event, (left, right) in zip(events, list(taken)):
        note = _span_note(event, week_start, week_end)
        if not note:
            continue
        width = _width(note, font) / SCALE
        color: Paint = MUTED
        if _is_free(right + 4, width, taken):
            start = right + 4
        elif right - left >= width + 8 and not event.estimated and not event.has_ended(now):
            # No room beside the bar: the hours go on it.
            start, color = right - 4 - width, BACKGROUND
        elif _is_free(left - 4 - width, width, taken):
            start = left - 4 - width
        else:
            continue
        card.text(start, middle, note, font, color, anchor="lm")
        taken.append((start, start + width))


def _is_free(start: float, width: float, taken: Sequence[tuple[float, float]]) -> bool:
    """Whether a note fits there on the chart without touching a bar or another note."""
    return (
        start >= TIMELINE_LABEL_WIDTH
        and start + width <= CARD_WIDTH - PADDING
        and all(start + width + 3 <= left or right + 3 <= start for left, right in taken)
    )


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
        cards: list[bytes] = []
        if regular:
            cards.append(_timeline_card(title, GOOD, regular, week.start, now, extra_icons, first=True))
        if packs:
            cards.append(_timeline_card("Packs", AMBER, packs, week.start, now, extra_icons, first=not cards))
        return cards


def missing_icon_keys(events: Iterable[CalendarEvent]) -> list[str]:
    """Event keys without bundled artwork, in first-seen order."""
    return list(dict.fromkeys(event.key for event in events if not has_bundled_icon(event.key)))
