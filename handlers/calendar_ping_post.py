"""What a calendar ping looks like in Discord.

A ping (``services/calendar_ping_service.py``) stores what it shows in
``scheduled_reminders.calendar_details``. When it is due, the scheduler posts:

- **content**: the mention and one short line (``⏰ Castle Battle starts in 10 min``). This
  is what a phone notification shows, so it names the events and how soon.
- **an embed** in the category color: the start as Discord timestamps, so it counts down
  and reads in each member's own clock, the game time (UTC) and the server's clock;
- **a picture** (``services/ping_card_renderer.py``): the events' artwork, run and length.

Without **Attach Files** in the channel, or when the picture cannot be drawn, the embed lists
the events in text instead. A ping written before ``calendar_details`` existed has none and
is posted as its text, as before.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional, Sequence
from zoneinfo import ZoneInfo

import discord

from services.ping_card_renderer import (
    BEAR_ART,
    PingItem,
    category_color,
    render_ping_card,
    short_duration,
    starts_in,
)

logger = logging.getLogger(__name__)

IMAGE_NAME = "event-ping.png"
CATEGORY_EMOJI = {
    "WAR": "⚔️",
    "ALLIANCE": "🛡️",
    "GROWTH": "🌱",
    "DEALS": "🏷️",
    "SPECIAL": "✨",
    "PACK": "🎁",
}
BEAR_EMOJI = "🐻"
# Names written out in the notification line; the rest are counted.
NAMES_IN_LINE = 3


def emoji_for(category: str, art: str = "") -> str:
    return BEAR_EMOJI if art == BEAR_ART else CATEGORY_EMOJI.get(category, "✨")


@dataclass(frozen=True)
class PingDetails:
    time_zone: str
    items: tuple[PingItem, ...]

    @property
    def start(self) -> datetime:
        return self.items[0].start


def _moment(value) -> Optional[datetime]:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)


def parse_details(text: Optional[str]) -> Optional[PingDetails]:
    """The stored details, or None when there are none or they cannot be read."""
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("events"), list):
        return None
    items = []
    for raw in value["events"]:
        if not isinstance(raw, dict):
            continue
        start = _moment(raw.get("start"))
        title = str(raw.get("title") or "").strip()
        if start is None or not title:
            continue
        slot = str(raw.get("slot") or "")
        items.append(
            PingItem(
                slot=slot,
                title=title[:100],
                category=str(raw.get("category") or "SPECIAL"),
                art=str(raw.get("art") or slot.partition(":")[0]),
                start=start,
                end=_moment(raw.get("end")),
                estimated=bool(raw.get("est")),
                day_precision=bool(raw.get("day")),
            )
        )
    if not items:
        return None
    return PingDetails(str(value.get("tz") or "UTC"), tuple(items))


def _names(items: Sequence[PingItem]) -> str:
    shown = [f"**{item.title}**" for item in items[:NAMES_IN_LINE]]
    if len(items) > NAMES_IN_LINE:
        shown.append(f"{len(items) - NAMES_IN_LINE} more")
    if len(shown) == 1:
        return shown[0]
    return ", ".join(shown[:-1]) + " and " + shown[-1]


def notification_line(details: PingDetails, now: datetime) -> str:
    """``⏰ Castle Battle starts in 10 min``: the line a phone notification shows."""
    items = details.items
    lead = starts_in(details.start, now)
    verb = "starts" if len(items) == 1 else "start"
    emoji = emoji_for(items[0].category, items[0].art) if len(items) == 1 else "⏰"
    return f"{emoji} {_names(items)} {verb} {lead}"


def _server_clock(details: PingDetails) -> str:
    try:
        zone = ZoneInfo(details.time_zone)
    except Exception:
        return ""
    if details.time_zone.upper() == "UTC":
        return ""
    return f"{details.start.astimezone(zone):%H:%M} {details.time_zone}"


def _item_line(item: PingItem) -> str:
    parts = [f"{emoji_for(item.category, item.art)} **{item.title}**"]
    if item.estimated:
        parts.append("est.")
    if item.day_precision:
        parts.append("the hour is not announced")
    elif item.end is not None:
        parts.append(f"until <t:{int(item.end.timestamp())}:t> · {short_duration(item.end - item.start)}")
    return " · ".join(parts)


def build_embed(details: PingDetails, *, with_image: bool) -> discord.Embed:
    items = details.items
    first = items[0]
    stamp = int(details.start.timestamp())
    if len(items) == 1:
        title = f"{emoji_for(first.category, first.art)} {first.title}"
    else:
        title = f"⏰ {len(items)} events start together"
    colors = {item.category for item in items}
    color = category_color(first.category) if len(colors) == 1 else category_color("PACK")
    lines = []
    if first.day_precision:
        lines.append(f"Starts **<t:{stamp}:D>** · the hour is not announced")
    else:
        lines.append(f"Starts **<t:{stamp}:R>** · <t:{stamp}:t> your time")
        clock = _server_clock(details)
        game = f"{details.start:%H:%M} game time (UTC)"
        lines.append(f"{game} · {clock}" if clock else game)
    if not with_image:
        lines.append("")
        lines.extend(_item_line(item) for item in items[:15])
        if len(items) > 15:
            lines.append(f"and {len(items) - 15} more")
    elif len(items) == 1 and first.estimated:
        lines.append("The date is estimated: the game has not confirmed it.")
    embed = discord.Embed(title=title[:256], description="\n".join(lines)[:4000], color=discord.Color.from_rgb(*color))
    if with_image:
        embed.set_image(url=f"attachment://{IMAGE_NAME}")
    return embed


@dataclass
class PingPost:
    content: str
    embed: discord.Embed
    # The text-only embed, for a channel where the bot may not attach files.
    plain_embed: discord.Embed
    image: Optional[bytes] = None

    def file(self) -> Optional[discord.File]:
        return discord.File(io.BytesIO(self.image), filename=IMAGE_NAME) if self.image else None


async def build_post(details: PingDetails, mentions: str, now: Optional[datetime] = None) -> PingPost:
    """Everything a ping posts; the picture is drawn off the event loop."""
    now = now or datetime.now(timezone.utc)
    line = notification_line(details, now)
    content = f"{mentions}\n{line}" if mentions else line
    plain = build_embed(details, with_image=False)
    try:
        image = await asyncio.to_thread(render_ping_card, details.items, now)
    except Exception:
        logger.warning("Could not draw the picture of a calendar ping", exc_info=True)
        return PingPost(content, plain, plain)
    return PingPost(content, build_embed(details, with_image=True), plain, image)
