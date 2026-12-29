"""What a calendar ping looks like in Discord.

A ping (``services/calendar_ping_service.py``) stores what it shows in
``scheduled_reminders.calendar_details``. When it is due, the scheduler posts a plain message
in the server's language:

- the mention and one short line (``Castle Battle starts in 10 min``): this is what a phone
  notification shows, so it comes first and names the events and how soon. An event whose hour
  the game has not announced gets its date instead (``Castle Battle is on Jan 2``);
- one line with the time in each reader's own clock, counting down;
- the events' picture (``services/ping_card_renderer.py``), which has the game time (UTC), the
  length and a row for each event. Artwork the bot does not have is downloaded for it.

Without **Attach Files** in the channel, or when the picture cannot be drawn, the message says
in text what the picture would. A ping written before ``calendar_details`` existed has none and
is posted as its text, as before. The scheduler removes the message when its events are over
(``calendar_ping_service.post_removal_time``).
"""

from __future__ import annotations

import asyncio
import io
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from typing import Any

import discord

from handlers.i18n import date_words, is_ukrainian, tr
from services.calendar_ping_service import PingDetails, PingItem, parse_details  # noqa: F401  (re-exported)
from services.ping_card_renderer import missing_artwork, render_ping_card, runs_to_a_reset, starts_in

logger = logging.getLogger(__name__)

IMAGE_NAME = "event-ping.png"
# Names written out in the notification line; the rest are counted.
NAMES_IN_LINE = 3
# Events the version without the picture lists at most; the rest are counted.
EVENTS_IN_TEXT = 15
MESSAGE_LIMIT = 2000
# How long a ping waits for artwork that is not bundled: it is better on time with a letter.
ARTWORK_WAIT_SECONDS = 3.0

ArtworkLoader = Callable[[Iterable[str]], Awaitable[Mapping[str, bytes]]]
# Downloads that go on after their ping: what they bring is remembered for the next one.
_downloads: set[asyncio.Future] = set()


def _names(items: Sequence[PingItem], locale: Any = None) -> str:
    shown = [f"**{item.title}**" for item in items[:NAMES_IN_LINE]]
    if len(items) > NAMES_IN_LINE:
        rest = len(items) - NAMES_IN_LINE
        shown.append(tr(locale, f"{rest} more", f"ще {rest}"))
    if len(shown) == 1:
        return shown[0]
    return ", ".join(shown[:-1]) + tr(locale, " and ", " і ") + shown[-1]


def _soon_uk(start: datetime, now: datetime) -> str:
    """``за 10 хв``, ``за 1 год 5 хв``: ``starts_in`` in Ukrainian; empty once the moment came."""
    seconds = (start - now).total_seconds()
    if seconds < 60:
        return ""
    hours, minutes = divmod(round(seconds / 60), 60)
    return "за " + " ".join(part for part in (hours and f"{hours} год", minutes and f"{minutes} хв") if part)


def notification_line(details: PingDetails, now: datetime, locale: Any = None) -> str:
    """``Castle Battle starts in 10 min``: the line a phone notification shows. An event whose
    hour is not announced has no moment to count down to: ``Castle Battle is on Jan 2``."""
    timed = [item for item in details.items if not item.day_precision]
    some_day = [item for item in details.items if item.day_precision]
    parts = [_countdown(timed, details.start, now, locale)] if timed else []
    if some_day:
        names, one, day = _names(some_day, locale), len(some_day) == 1, date_words(details.start, locale)
        parts.append(
            tr(
                locale,
                f"{names} {'is' if one else 'are'} on {day}",
                f"{names} {'відбудеться' if one else 'відбудуться'} {day}",
            )
        )
    return ". ".join(parts)


def _countdown(items: Sequence[PingItem], start: datetime, now: datetime, locale: Any) -> str:
    names, one = _names(items, locale), len(items) == 1
    if not is_ukrainian(locale):
        return f"{names} {'starts' if one else 'start'} {starts_in(start, now)}"
    soon = _soon_uk(start, now)
    if not soon:
        return f"{names} {'починається' if one else 'починаються'} зараз"
    return f"{names} {'почнеться' if one else 'почнуться'} {soon}"


def _end(item: PingItem) -> str:
    """The end on the reader's clock, with its date when the event runs over days."""
    style = "t" if item.end - item.start < timedelta(days=1) else "f"
    return f"<t:{int(item.end.timestamp())}:{style}>"


def _time_line(details: PingDetails, locale: Any, *, picture: bool) -> str | None:
    """When, in the reader's own time: ``14:00 to 20:00 your time (in 10 minutes)``. With the
    ``picture`` under it, nothing the picture says in other words."""
    first = details.items[0]
    stamp = int(details.start.timestamp())
    if all(item.day_precision for item in details.items):
        return None if picture else tr(locale, "The hour is not announced yet.", "Годину ще не оголошено.")
    # The picture has the last game day; the same end on the reader's clock is a day later.
    if len(details.items) == 1 and first.end is not None and not (picture and runs_to_a_reset(first)):
        when = tr(locale, f"<t:{stamp}:t> to {_end(first)}", f"з <t:{stamp}:t> до {_end(first)}")
    else:
        when = f"<t:{stamp}:t>"
    return when + tr(locale, " your time", " за вашим часом") + f" (<t:{stamp}:R>)"


def _estimated_line(items: Sequence[PingItem], locale: Any) -> str | None:
    unsure = [item for item in items if item.estimated]
    if not unsure:
        return None
    if len(unsure) == len(items):
        return tr(locale, "The game has not confirmed this date.", "Гра ще не підтвердила цієї дати.")
    names = _names(unsure, locale)
    return tr(locale, f"The game has not confirmed the date of {names}.", f"Гра ще не підтвердила дату: {names}.")


def _without_picture(details: PingDetails, lines: Sequence[str], locale: Any) -> str:
    """The message with what the picture would show: the game time and every event."""
    items = details.items
    lines = list(lines)
    timed = not all(item.day_precision for item in items)
    if timed:
        lines.append(tr(locale, f"{details.start:%H:%M} UTC in the game", f"{details.start:%H:%M} UTC у грі"))
    if len(items) == 1:
        return "\n".join(lines)
    rows = []
    for item in items:
        run = ""
        if item.day_precision:
            # Said once above when it is so for all of them.
            run = tr(locale, ", the hour is not announced yet", ", годину ще не оголошено") if timed else ""
        elif item.end is not None:
            run = tr(locale, f", until {_end(item)}", f", до {_end(item)}")
        rows.append(f"- **{item.title}**{run}")
    for count in range(min(len(rows), EVENTS_IN_TEXT), -1, -1):
        rest = len(rows) - count
        more = [tr(locale, f"and {rest} more", f"і ще {rest}")] if rest and count else []
        text = "\n".join([*lines, *rows[:count], *more])
        if len(text) <= MESSAGE_LIMIT:
            break
    return text


@dataclass
class PingPost:
    content: str
    # For a channel where the bot may not attach files.
    plain_content: str
    image: bytes | None = None
    # What a screen reader says instead of the picture.
    alt: str = ""

    def file(self) -> discord.File | None:
        if not self.image:
            return None
        return discord.File(io.BytesIO(self.image), filename=IMAGE_NAME, description=self.alt)


async def _downloaded_artwork(items: Sequence[PingItem], load_artwork: ArtworkLoader) -> Mapping[str, bytes] | None:
    missing = await asyncio.to_thread(missing_artwork, items)
    if not missing:
        return None
    download = asyncio.ensure_future(load_artwork(missing))
    _downloads.add(download)
    download.add_done_callback(_downloads.discard)
    done, _ = await asyncio.wait({download}, timeout=ARTWORK_WAIT_SECONDS)
    return download.result() if done else None


async def build_post(
    details: PingDetails,
    mentions: str,
    now: datetime | None = None,
    locale: Any = None,
    load_artwork: ArtworkLoader | None = None,
) -> PingPost:
    """Everything a ping posts, in ``locale``; the picture (in English) is drawn off the event
    loop, with the artwork the bot does not have from ``load_artwork``."""
    now = now or datetime.now(UTC)
    first_line = notification_line(details, now, locale)

    def lines(picture: bool) -> list[str]:
        time_line = _time_line(details, locale, picture=picture)
        return [line for line in (mentions, first_line, time_line, _estimated_line(details.items, locale)) if line]

    plain = _without_picture(details, lines(picture=False), locale)
    extra_icons = None
    if load_artwork is not None:
        try:
            extra_icons = await _downloaded_artwork(details.items, load_artwork)
        except Exception:
            logger.warning("Could not load the artwork of a calendar ping", exc_info=True)
    try:
        image = await asyncio.to_thread(render_ping_card, details.items, now, extra_icons)
    except Exception:
        logger.warning("Could not draw the picture of a calendar ping", exc_info=True)
        return PingPost(plain, plain)
    return PingPost("\n".join(lines(picture=True)), plain, image, first_line.replace("**", ""))
