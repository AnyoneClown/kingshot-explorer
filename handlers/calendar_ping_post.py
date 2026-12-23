"""What a calendar ping looks like in Discord.

A ping (``services/calendar_ping_service.py``) stores what it shows in
``scheduled_reminders.calendar_details``. When it is due, the scheduler posts:

- **content**: the mention and one short line (``Castle Battle starts in 10 min``). This is
  what a phone notification shows, so it names the events and how soon. It is not said again
  below: the line is true at the moment of the ping, the embed counts on from there.
- **an embed** in the category color: the start as Discord timestamps, so it counts down
  and reads in each member's own clock. For one event also when it ends and the game time
  (UTC), with the event's artwork beside them.
- **a picture** (``services/ping_card_renderer.py``) when several events start together: a
  row for each, with its artwork, run and length.

Without **Attach Files** in the channel, or when a picture cannot be drawn, the embed says it
all in text instead. A ping written before ``calendar_details`` existed has none and is
posted as its text, as before.
"""

from __future__ import annotations

import asyncio
import io
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
from collections.abc import Sequence

import discord

from services.calendar_ping_service import PingDetails, PingItem, parse_details  # noqa: F401  (re-exported)
from services.card_drawing import RENDER_LOCK
from services.ping_card_renderer import (
    artwork,
    category_color,
    render_ping_card,
    short_duration,
    starts_in,
)

logger = logging.getLogger(__name__)

IMAGE_NAME = "event-ping.png"
# Discord shows an embed's thumbnail at 80 points; twice that is sharp on a phone.
THUMBNAIL_SIZE = 160
# Names written out in the notification line; the rest are counted.
NAMES_IN_LINE = 3
# Events the text-only embed lists; the rest are counted.
EVENTS_IN_TEXT = 15


def _names(items: Sequence[PingItem]) -> str:
    shown = [f"**{item.title}**" for item in items[:NAMES_IN_LINE]]
    if len(items) > NAMES_IN_LINE:
        shown.append(f"{len(items) - NAMES_IN_LINE} more")
    if len(shown) == 1:
        return shown[0]
    return ", ".join(shown[:-1]) + " and " + shown[-1]


def notification_line(details: PingDetails, now: datetime) -> str:
    """``Castle Battle starts in 10 min``: the line a phone notification shows."""
    verb = "starts" if len(details.items) == 1 else "start"
    return f"{_names(details.items)} {verb} {starts_in(details.start, now)}"


def _until(item: PingItem) -> str:
    """``until 20:00 (6h)`` in the reader's own clock, with the date when it runs over days."""
    length = item.end - item.start
    style = "t" if length < timedelta(days=1) else "f"
    return f"until <t:{int(item.end.timestamp())}:{style}> ({short_duration(length)})"


def _item_line(item: PingItem) -> str:
    line = f"**{item.title}**"
    if item.day_precision:
        line += ", the hour is not announced"
    elif item.end is not None:
        line += f" {_until(item)}"
    return f"{line}, date estimated" if item.estimated else line


def build_embed(details: PingDetails, *, with_image: bool) -> discord.Embed:
    items = details.items
    first = items[0]
    stamp = int(details.start.timestamp())
    lines = []
    if all(item.day_precision for item in items):
        lines.append(f"<t:{stamp}:D>, the hour is not announced")
        game_time = None
    else:
        lines.append(f"<t:{stamp}:R> · <t:{stamp}:t>")
        game_time = f"{details.start:%H:%M} UTC in the game"
    if len(items) == 1:
        if first.end is not None and not first.day_precision:
            until = _until(first)
            lines.append(until[0].upper() + until[1:])
        if game_time:
            lines.append(game_time)
        if first.estimated:
            lines.append("The date is estimated: the game has not confirmed it.")
    elif not with_image:
        # The picture has the game time and a row for each event.
        if game_time:
            lines.append(game_time)
        lines.append("")
        lines.extend(_item_line(item) for item in items[:EVENTS_IN_TEXT])
        if len(items) > EVENTS_IN_TEXT:
            lines.append(f"and {len(items) - EVENTS_IN_TEXT} more")
    one_category = len({item.category for item in items}) == 1
    color = category_color(first.category if one_category else "PACK")
    embed = discord.Embed(description="\n".join(lines)[:4000], color=discord.Color.from_rgb(*color))
    if with_image and len(items) == 1:
        embed.set_thumbnail(url=f"attachment://{IMAGE_NAME}")
    elif with_image:
        embed.set_image(url=f"attachment://{IMAGE_NAME}")
    return embed


def _draw(details: PingDetails) -> bytes:
    """The PNG of a ping: the artwork of its one event, or a card with a row for each."""
    if len(details.items) > 1:
        return render_ping_card(details.items)
    output = io.BytesIO()
    with RENDER_LOCK:
        artwork(details.items[0], THUMBNAIL_SIZE).save(output, format="PNG", optimize=True)
    return output.getvalue()


@dataclass
class PingPost:
    content: str
    embed: discord.Embed
    # The text-only embed, for a channel where the bot may not attach files.
    plain_embed: discord.Embed
    image: bytes | None = None

    def file(self) -> discord.File | None:
        # The line above the picture says what it shows; it is what a screen reader reads out.
        if not self.image:
            return None
        return discord.File(io.BytesIO(self.image), filename=IMAGE_NAME, description=self.content.splitlines()[-1])


async def build_post(details: PingDetails, mentions: str, now: datetime | None = None) -> PingPost:
    """Everything a ping posts; the picture is drawn off the event loop."""
    now = now or datetime.now(UTC)
    line = notification_line(details, now)
    content = f"{mentions}\n{line}" if mentions else line
    plain = build_embed(details, with_image=False)
    try:
        image = await asyncio.to_thread(_draw, details)
    except Exception:
        logger.warning("Could not draw the picture of a calendar ping", exc_info=True)
        return PingPost(content, plain, plain)
    return PingPost(content, build_embed(details, with_image=True), plain, image)
