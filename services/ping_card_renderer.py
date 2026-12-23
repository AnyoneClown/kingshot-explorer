"""The picture on a calendar ping (``handlers/calendar_ping_post.py``).

A ping about one event shows ``artwork`` beside its text. A ping about several has a card:
their start over a row for each, with its artwork, its name, when it ends and how long it
runs. The post stays in the channel, so the card has the start itself (game time, UTC) and
never how soon it is; the message counts down.

Artwork comes from ``images/events/<id>.png`` like the calendar's cards
(``calendar_card_renderer``). The Bear Traps use ``images/events/bear-trap.png`` when it
is bundled and a drawn paw otherwise; any other event without artwork gets a lettered tile.

CPU-bound and synchronous: call it through ``asyncio.to_thread``. It holds
``RENDER_LOCK`` while drawing, like every card.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from collections.abc import Sequence

from PIL import Image, ImageDraw

from services.calendar_card_renderer import (
    CATEGORY_COLORS,
    _bundled_icon,
    _fit,
    _placeholder_icon,
)
from services.card_drawing import (
    CARD_WIDTH,
    HEADER_HEIGHT,
    MUTED,
    NOTE_SIZE,
    PADDING,
    RENDER_LOCK,
    ROW_SIZE,
    TEXT,
    TITLE_SIZE,
    Card,
    Color,
    ellipsize,
    get_font,
    px,
)
from services.calendar_ping_service import PingItem
from services.kingshot_calendar_service import CATEGORY_SPECIAL, CalendarEvent

# More would make the card too tall to read inside an embed.
MAX_ROWS = 7
ROW_HEIGHT = 38
ART_SIZE = 28.0
BEAR_ART = "bear-trap"
_PAW: Color = (214, 160, 96)


def category_color(category: str) -> Color:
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


def artwork(item: PingItem, size: int) -> Image.Image:
    """The event's picture, ``size`` pixels at most on its longer side."""
    icon = _bundled_icon(item.art, size)
    if icon is not None:
        # The bundled pictures are small (about 70 px): a large tile scales them up.
        if max(icon.size) < size:
            ratio = size / max(icon.size)
            icon = icon.resize((round(icon.width * ratio), round(icon.height * ratio)), Image.LANCZOS)
        return icon
    if item.art == BEAR_ART:
        return _paw(size, _PAW)
    stand_in = CalendarEvent(item.art, item.title, item.category, item.start, item.end or item.start)
    return _fit(_placeholder_icon(stand_in, size), size)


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


def _until(item: PingItem) -> str:
    """``until 18:00``, or ``until Sat 26, 18:00`` when it runs over days; in game time."""
    if item.end is None or item.day_precision:
        return ""
    if item.end - item.start < timedelta(days=1):
        return f"until {item.end:%H:%M}"
    return f"until {item.end:%a} {item.end.day}, {item.end:%H:%M}"


def _details(item: PingItem, *, all_day: bool) -> str:
    """The line under a name. ``all_day`` is a ping whose heading says that no hour is known."""
    hour = "hour not announced" if item.day_precision and not all_day else _until(item)
    return ", ".join(part for part in (hour, "date estimated" if item.estimated else "") if part)


def _row(card: Card, item: PingItem, details: str, top: float) -> None:
    middle = top + ROW_HEIGHT / 2
    card.paste(artwork(item, px(ART_SIZE)), PADDING, middle - ART_SIZE / 2, ART_SIZE)
    left, right = PADDING + ART_SIZE + 9, float(CARD_WIDTH - PADDING)
    if _until(item):
        length = short_duration(item.end - item.start)
        right -= card.text(right, middle, length, get_font(ROW_SIZE, 600), TEXT, anchor="rm") + 10
    title_font = get_font(TITLE_SIZE, 600)
    title = ellipsize(item.title, title_font, px(right - left))
    if details:
        card.text(left, middle - 2.5, title, title_font, TEXT)
        card.text(left, middle + 11.5, details, get_font(NOTE_SIZE, 400), MUTED)
    else:
        card.text(left, middle, title, title_font, TEXT, anchor="lm")


def render_ping_card(items: Sequence[PingItem]) -> bytes:
    """The PNG for the events of one ping (they share their start)."""
    shown = list(items[:MAX_ROWS])
    hidden = len(items) - len(shown)
    start = items[0].start
    day = f"{start:%a}, {start:%b} {start.day}"
    with RENDER_LOCK:
        card = Card(HEADER_HEIGHT + ROW_HEIGHT * len(shown) + (20 if hidden else 0) + 2)
        all_day = all(item.day_precision for item in items)
        if all_day:
            card.header(0, day, note="hour not announced")
        else:
            card.header(0, f"{start:%H:%M} UTC", note=day)
        for index, item in enumerate(shown):
            top = HEADER_HEIGHT + index * ROW_HEIGHT
            if index:
                card.line(PADDING + ART_SIZE + 9, top, CARD_WIDTH - PADDING, top)
            _row(card, item, _details(item, all_day=all_day), top)
        if hidden:
            bottom = HEADER_HEIGHT + ROW_HEIGHT * len(shown)
            card.text(PADDING + ART_SIZE + 9, bottom + 9, f"and {hidden} more", get_font(NOTE_SIZE, 400), MUTED, anchor="lm")
        return card.png()
