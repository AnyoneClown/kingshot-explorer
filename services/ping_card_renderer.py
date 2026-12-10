"""The picture on a calendar ping (``handlers/calendar_ping_post.py``).

One card for the events that start together: a header with how soon they start and
when (game time, UTC), and one row per event with its artwork on a tile in its category
color, its name, its run and how long it lasts. A single event gets a larger row.

Artwork comes from ``images/events/<id>.png`` like the calendar's cards
(``calendar_card_renderer``). The Bear Traps use ``images/events/bear-trap.png`` when it
is bundled and a drawn paw otherwise; any other event without artwork gets a lettered tile.

CPU-bound and synchronous: call it through ``asyncio.to_thread``. It holds
``RENDER_LOCK`` while drawing, like every card.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional, Sequence

from PIL import Image, ImageDraw

from services.calendar_card_renderer import (
    CATEGORY_COLORS,
    _bundled_icon,
    _fit,
    _placeholder_icon,
)
from services.card_drawing import (
    AMBER,
    BACKGROUND,
    CARD_WIDTH,
    HEADER_HEIGHT,
    MUTED,
    PADDING,
    RENDER_LOCK,
    SCALE,
    SPECIAL,
    TEXT,
    Card,
    Color,
    ellipsize,
    get_font,
    mix,
    px,
    text_width,
)
from services.kingshot_calendar_service import CATEGORY_SPECIAL, CalendarEvent

# More would make the card too tall to read inside an embed.
MAX_ROWS = 8
CATEGORY_NAMES = {
    "WAR": "War",
    "ALLIANCE": "Alliance",
    "GROWTH": "Growth",
    "DEALS": "Deals",
    "SPECIAL": "Event",
    "PACK": "Pack",
}
BEAR_ART = "bear-trap"
_PAW: Color = (214, 160, 96)


@dataclass(frozen=True)
class PingItem:
    """One event of a ping, as ``calendar_ping_service.ping_details`` stored it."""

    slot: str
    title: str
    category: str
    art: str
    start: datetime
    end: Optional[datetime] = None
    estimated: bool = False
    day_precision: bool = False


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


def _run(item: PingItem) -> str:
    """``War · 12:00 – 18:00 UTC`` (dates when it runs over days)."""
    name = CATEGORY_NAMES.get(item.category, "Event")
    if item.day_precision:
        return f"{name} · {item.start:%a %b} {item.start.day} · hour not announced"
    if item.end is None:
        return f"{name} · from {item.start:%H:%M} UTC"
    if item.end - item.start < timedelta(days=1):
        return f"{name} · {item.start:%H:%M} – {item.end:%H:%M} UTC"
    return f"{name} · until {item.end:%a %b} {item.end.day}, {item.end:%H:%M} UTC"


def _row(card: Card, item: PingItem, top: float, *, large: bool) -> None:
    color = category_color(item.category)
    tile = 56.0 if large else 40.0
    height = tile + 18
    card.bar(0, top + 9, 3, height - 18, color, radius=1.5)
    tile_x, tile_y = PADDING + 2, top + 9
    card.draw.rounded_rectangle(
        (px(tile_x), px(tile_y), px(tile_x + tile), px(tile_y + tile)),
        radius=px(tile / 4),
        fill=mix(color, BACKGROUND, 0.16),
        outline=mix(color, BACKGROUND, 0.55),
        width=max(1, px(0.8)),
    )
    card.paste(artwork(item, px(tile - 8)), tile_x + 4, tile_y + 4, tile - 8)

    text_x = tile_x + tile + 12
    length = (item.end - item.start) if item.end is not None and not item.day_precision else None
    pill = short_duration(length) if length is not None else ""
    pill_font = get_font(10 if large else 9.5, 600)
    pill_width = text_width(pill, pill_font) / SCALE + 14 if pill else 0
    right = CARD_WIDTH - PADDING - (pill_width + 8 if pill else 0)

    title_font = get_font(17 if large else 13.5, 600)
    badges = [("EST.", MUTED)] if item.estimated else []
    badge_room = sum(text_width(text, get_font(7.5, 600)) / SCALE + 13 for text, _ in badges)
    middle = tile_y + tile / 2
    title = ellipsize(item.title, title_font, px(max(40.0, right - text_x - badge_room)))
    cursor = text_x + card.text(text_x, middle - (2 if large else 1.5), title, title_font, TEXT) + 6
    for text, badge_color in badges:
        cursor += card.badge(cursor, middle - 2, text, badge_color) + 5
    detail_font = get_font(11 if large else 10, 400)
    card.text(
        text_x, middle + (15 if large else 12.5), ellipsize(_run(item), detail_font, px(right - text_x)), detail_font, MUTED
    )
    if pill:
        pill_x = CARD_WIDTH - PADDING - pill_width
        card.bar(pill_x, middle - 9, pill_width, 18, mix(color, BACKGROUND, 0.2))
        card.text(pill_x + pill_width / 2, middle, pill, pill_font, color, anchor="mm")


def render_ping_card(items: Sequence[PingItem], now: datetime) -> bytes:
    """The PNG for the events of one ping (they share their start)."""
    shown = list(items[:MAX_ROWS])
    hidden = len(items) - len(shown)
    large = len(shown) == 1
    row_height = (56.0 if large else 40.0) + 18
    start = shown[0].start
    with RENDER_LOCK:
        card = Card(HEADER_HEIGHT + row_height * len(shown) + (20 if hidden else 4))
        lead = starts_in(start, now)
        if len(items) == 1:
            heading = "Starting now" if lead == "now" else f"Starts {lead}"
        else:
            heading = f"{len(items)} events start " + ("now" if lead == "now" else lead)
        accent = category_color(shown[0].category) if len({item.category for item in shown}) == 1 else AMBER
        when = "time not announced" if shown[0].day_precision else f"{start:%H:%M} UTC"
        card.header(
            0,
            heading,
            accent if accent != SPECIAL else AMBER,
            note=f"{start:%a}, {start:%b} {start.day} · {when}",
        )
        for index, item in enumerate(shown):
            top = HEADER_HEIGHT + index * row_height
            _row(card, item, top, large=large)
            if index:
                card.line(PADDING, top, CARD_WIDTH - PADDING, top)
        if hidden:
            card.text(
                CARD_WIDTH / 2,
                HEADER_HEIGHT + row_height * len(shown) + 9,
                f"and {hidden} more",
                get_font(9.5, 400),
                MUTED,
                anchor="mm",
            )
        return card.png()
