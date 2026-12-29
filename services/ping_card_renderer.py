"""The picture on a calendar ping (``handlers/calendar_ping_post.py``).

One card for the events that start together: the day and the hour in the header (game time,
UTC), and one row per event with its artwork on a tile in its category color, its name, when
it ends and how long it runs. A single event gets a larger row. The post stays in the channel
after the event began, so the picture has no countdown: the text of the post has one that
Discord keeps right.

Artwork comes from ``images/events/<id>.png`` like the calendar's cards
(``calendar_card_renderer``). The Bear Traps use ``images/events/bear-trap.png`` when it
is bundled and a drawn paw otherwise. For any other event the caller may pass downloaded
artwork (``extra_icons``, for the keys of ``missing_artwork``); without it the event's tile has
its first letter.

CPU-bound and synchronous: call it through ``asyncio.to_thread``. It holds
``RENDER_LOCK`` while drawing, like every card.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from collections.abc import Mapping, Sequence

from PIL import Image, ImageDraw

from services.calendar_card_renderer import (
    CATEGORY_COLORS,
    _bundled_icon,
    _date_label,
    _ends_at_reset,
    _icon,
    has_bundled_icon,
    last_day,
)
from services.card_drawing import (
    AMBER,
    BACKGROUND,
    CARD_WIDTH,
    HEADER_HEIGHT,
    MUTED,
    PADDING,
    RENDER_LOCK,
    SPECIAL,
    TEXT,
    Card,
    Paint,
    badge_width,
    ellipsize,
    get_font,
    mix,
    px,
)
from services.card_theme import Color
from services.calendar_ping_service import PingItem
from services.kingshot_calendar_service import CATEGORY_SPECIAL, CalendarEvent

# More would make the card too tall to read inside an embed.
MAX_ROWS = 8
LARGE_ROW_HEIGHT = 72
ROW_HEIGHT = 44
BEAR_ART = "bear-trap"
_PAW: Color = (214, 160, 96)


def category_color(category: str) -> Paint:
    return CATEGORY_COLORS.get(category, CATEGORY_COLORS[CATEGORY_SPECIAL])


def _paw(size: int, color: Color) -> Image.Image:
    """A bear's paw print, for the Bear Traps when no artwork is bundled."""
    big = size * 4
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    unit = big / 100
    draw.ellipse((24 * unit, 44 * unit, 76 * unit, 90 * unit), fill=color)
    for left, top in ((8, 30), (28, 12), (52, 12), (72, 30)):
        draw.ellipse((left * unit, top * unit, (left + 21) * unit, (top + 26) * unit), fill=color)
    return image.resize((size, size), Image.LANCZOS)


def _as_event(item: PingItem) -> CalendarEvent:
    return CalendarEvent(
        item.art, item.title, item.category, item.start, item.end or item.start, day_precision=item.day_precision
    )


def artwork(item: PingItem, size: int, extra_icons: Mapping[str, bytes] | None = None) -> Image.Image:
    """The event's picture, ``size`` pixels on its longer side."""
    if item.art == BEAR_ART and _bundled_icon(item.art, size) is None:
        return _paw(size, _PAW)
    icon = _icon(_as_event(item), size, extra_icons, letter_box=False)
    # The bundled pictures are small (about 70 px): a large tile scales them up.
    if max(icon.size) < size:
        ratio = size / max(icon.size)
        icon = icon.resize((round(icon.width * ratio), round(icon.height * ratio)), Image.LANCZOS)
    return icon


def missing_artwork(items: Sequence[PingItem]) -> list[str]:
    """The keys of the events on the card whose artwork is not bundled with the bot."""
    keys = dict.fromkeys(item.art for item in items[:MAX_ROWS])
    return [key for key in keys if key != BEAR_ART and not has_bundled_icon(key)]


def runs_to_a_reset(item: PingItem) -> bool:
    """Whether the card says only the last day of the event, and no hour: it runs over days
    and is over at a reset (00:00 UTC), which for the reader is already the next day."""
    return item.end is not None and item.end - item.start >= timedelta(days=1) and _ends_at_reset(_as_event(item))


def starts_in(start: datetime, now: datetime) -> str:
    """``in 10 min``, ``in 1h 05m``; ``now`` once the moment came."""
    seconds = (start - now).total_seconds()
    if seconds < 60:
        return "now"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"in {minutes} min"
    return f"in {short_duration(timedelta(minutes=minutes))}"


def short_duration(length: timedelta) -> str:
    """``30m``, ``6h``, ``1h 30m``, ``3d``, ``2d 12h``: how long an event runs."""
    minutes = max(1, round(length.total_seconds() / 60))
    days, rest = divmod(minutes, 24 * 60)
    hours, minutes = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h" if hours else f"{days}d"
    if hours:
        return f"{hours}h {minutes:02d}m" if minutes else f"{hours}h"
    return f"{minutes}m"


def _length_in_words(length: timedelta) -> str:
    """``12 hours``, ``1 hour 30 minutes``, ``2 days 12 hours``: the two largest units."""
    minutes = max(1, round(length.total_seconds() / 60))
    days, rest = divmod(minutes, 24 * 60)
    hours, minutes = divmod(rest, 60)
    parts = [f"{count} {unit}{'' if count == 1 else 's'}" for count, unit in ((days, "day"), (hours, "hour"), (minutes, "minute")) if count]
    return " ".join(parts[:2])


def _run(item: PingItem, now: datetime) -> str:
    """When an event ends, and how long it runs: ``until 22:00 UTC, 12 hours``."""
    if item.day_precision:
        return "the hour is not announced yet"
    if item.end is None:
        return "the end is not announced yet"
    length = item.end - item.start
    event = _as_event(item)
    if length < timedelta(days=1):
        until = f"{item.end:%H:%M} UTC"
    elif runs_to_a_reset(item):
        # The last full day, as the game says it.
        until = _date_label(last_day(event), now.date())
    else:
        until = f"{_date_label(item.end.date(), now.date())}, {item.end:%H:%M} UTC"
    return f"until {until}, {_length_in_words(length)}"


def _row(card: Card, item: PingItem, top: float, now: datetime, extra_icons, *, large: bool) -> None:
    color = category_color(item.category)
    tile = 56 if large else 36
    y = top + (8 if large else (ROW_HEIGHT - tile) / 2)
    card.box(PADDING, y, tile, tile, mix(color, BACKGROUND, 0.16), radius=tile / 4, outline=mix(color, BACKGROUND, 0.55))
    inset = 4 if large else 3
    size = tile - 2 * inset
    card.paste(artwork(item, px(size), extra_icons), PADDING + inset, y + inset, size)

    left, right = PADDING + tile + (14 if large else 12), CARD_WIDTH - PADDING
    title_font, detail_font = get_font(19 if large else 13.5, 600), get_font(12.5 if large else 11, 400)
    title_line, detail_line = (top + 33, top + 53) if large else (top + 19, top + 35)
    badge_room = badge_width("EST.") + 8 if item.estimated else 0
    title = ellipsize(item.title, title_font, px(right - left - badge_room))
    end = left + card.text(left, title_line, title, title_font, TEXT)
    if item.estimated:
        card.badge(end + 8, title_line - (1.5 if large else 0), "EST.", MUTED)
    card.text(left, detail_line, ellipsize(_run(item, now), detail_font, px(right - left)), detail_font, MUTED)


def render_ping_card(
    items: Sequence[PingItem], now: datetime, extra_icons: Mapping[str, bytes] | None = None
) -> bytes:
    """The PNG for the events of one ping (they share their start).

    ``extra_icons`` is downloaded artwork by event key, as ``render_today_cards`` takes it.
    """
    shown = list(items[:MAX_ROWS])
    hidden = len(items) - len(shown)
    large = len(shown) == 1
    row_height = LARGE_ROW_HEIGHT if large else ROW_HEIGHT
    start = shown[0].start
    with RENDER_LOCK:
        card = Card(HEADER_HEIGHT + row_height * len(shown) + (20 if hidden else 0 if large else 4))
        accent = category_color(shown[0].category) if len({item.category for item in shown}) == 1 else AMBER
        day = f"{start:%a}, {start:%b} {start.day}"
        heading = day if shown[0].day_precision else f"{day} · {start:%H:%M} UTC"
        card.header(0, heading, accent if accent != SPECIAL else AMBER)
        for index, item in enumerate(shown):
            top = HEADER_HEIGHT + index * row_height
            _row(card, item, top, now, extra_icons, large=large)
            if index:
                card.line(PADDING, top, CARD_WIDTH - PADDING, top)
        if hidden:
            middle = HEADER_HEIGHT + row_height * len(shown) + 10
            card.text(CARD_WIDTH / 2, middle, f"and {hidden} more", get_font(10.5, 400), MUTED, anchor="mm")
        return card.png()
