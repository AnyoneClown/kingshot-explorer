"""Which look the bot wears: the Christmas one or the everyday one.

A theme is the palette of the picture cards, the colors of the embeds around them and
whether cards get their seasonal decoration (snow, a string of lights, baubles, ribbons).

``BOT_THEME`` (``christmas`` or ``classic``) fixes it for as long as the process runs.
Without it the look follows the calendar: Christmas from 1 December to 7 January, classic
for the rest of the year. ``active_theme()`` answers that at the moment it is asked, so the
bot changes its clothes without a restart. Nobody may keep a theme's color in a constant:
``ThemeColor`` is the constant that looks its color up each time.

``BOT_THEME`` is also looked up in ``.env`` here (without touching the environment of the
process), because this module is imported before ``main`` loads that file.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime

from dotenv import dotenv_values

logger = logging.getLogger(__name__)

Color = tuple[int, int, int]

# The first and the last day of the Christmas look, as (month, day) in UTC.
CHRISTMAS_STARTS = (12, 1)
CHRISTMAS_ENDS = (1, 7)


@dataclass(frozen=True)
class Theme:
    name: str
    # Snow, lights, baubles and ribbons on the picture cards.
    festive: bool

    # Picture cards.
    background: Color
    # The card fades to this color at its bottom edge (the same color: no fade).
    background_bottom: Color
    line: Color
    track: Color
    pill: Color
    today_tint: Color
    text: Color
    muted: Color
    # Text drawn on a bright fill, such as the number on a podium badge.
    ink: Color
    good: Color
    amber: Color
    red: Color
    # Red for text: lighter, because thin letters need more contrast than a bar.
    red_text: Color
    blue: Color
    lilac: Color
    special: Color
    # The first three places.
    gold: Color
    silver: Color
    bronze: Color
    # The plate under a hero's level on the /player card.
    level_plate: Color
    # How much of its color the bar of an ended event keeps.
    ended: float

    # Embeds (0xRRGGBB).
    embed_success: int
    embed_warning: int
    embed_error: int
    embed_info: int
    embed_neutral: int
    embed_highlight: int


# The dark theme of kingshot.net.
CLASSIC = Theme(
    name="classic",
    festive=False,
    background=(34, 31, 29),
    background_bottom=(34, 31, 29),
    line=(56, 53, 51),
    track=(64, 61, 58),
    pill=(52, 48, 46),
    today_tint=(54, 50, 47),
    text=(250, 250, 249),
    muted=(174, 168, 163),
    ink=(34, 31, 29),
    # Green and red differ in brightness too, for eyes that do not tell the hues apart.
    good=(124, 212, 128),
    amber=(240, 165, 50),
    red=(236, 78, 84),
    red_text=(255, 138, 142),
    blue=(70, 153, 254),
    lilac=(200, 152, 232),
    special=(84, 206, 200),
    gold=(240, 190, 70),
    silver=(196, 200, 208),
    bronze=(205, 135, 80),
    level_plate=(24, 46, 86),
    ended=0.45,
    embed_success=0x2ECC71,
    embed_warning=0xE67E22,
    embed_error=0xE74C3C,
    embed_info=0x3498DB,
    embed_neutral=0x5865F2,
    embed_highlight=0xE6A23C,
)

# A winter night under the tree: deep pine, snow white, holly green, berry red, gold.
CHRISTMAS = Theme(
    name="christmas",
    festive=True,
    background=(15, 35, 30),
    background_bottom=(10, 25, 24),
    line=(38, 64, 55),
    track=(41, 68, 59),
    pill=(29, 55, 47),
    today_tint=(24, 50, 42),
    text=(247, 250, 246),
    muted=(152, 178, 166),
    ink=(13, 31, 27),
    good=(96, 210, 134),
    amber=(246, 192, 82),
    red=(238, 82, 90),
    red_text=(255, 138, 142),
    blue=(124, 200, 242),
    lilac=(206, 160, 232),
    special=(176, 196, 255),
    gold=(250, 206, 96),
    silver=(208, 218, 224),
    bronze=(216, 144, 96),
    level_plate=(16, 74, 54),
    ended=0.3,
    embed_success=0x3FBF74,
    embed_warning=0xF2B84B,
    embed_error=0xD9414E,
    embed_info=0x7CC8F2,
    # Pine, not snow white: Discord's light theme draws embeds on near-white, where a
    # white accent bar (on /settings, the welcome message, reminders) disappears.
    embed_neutral=0x3E7D63,
    embed_highlight=0xF6C052,
)

THEMES: dict[str, Theme] = {theme.name: theme for theme in (CHRISTMAS, CLASSIC)}


def seasonal_theme(day: date) -> Theme:
    """The theme of a day: Christmas from 1 December to 7 January, both included."""
    today = (day.month, day.day)
    return CHRISTMAS if today >= CHRISTMAS_STARTS or today <= CHRISTMAS_ENDS else CLASSIC


def named_theme(name: str | None) -> Theme | None:
    """The theme called ``name``; None (the date decides) when it is empty or unknown."""
    key = (name or "").strip().lower()
    if key and key not in THEMES:
        logger.warning("Unknown BOT_THEME %r: the date decides (known: %s)", name, ", ".join(THEMES))
    return THEMES.get(key)


# The theme fixed by the setting. None: the date decides.
CHOSEN_THEME = named_theme(os.getenv("BOT_THEME") or dotenv_values().get("BOT_THEME"))


def active_theme() -> Theme:
    """The theme of this moment."""
    return CHOSEN_THEME or seasonal_theme(datetime.now(UTC).date())


class ThemeColor:
    """A palette color by its name in ``Theme``, looked up each time it is used.

    It stands in for the ``(r, g, b)`` tuple of the moment: it unpacks, compares and hashes
    like that tuple. Pillow takes real tuples only: ``rgb()`` in ``card_drawing`` makes one.
    """

    __slots__ = ("name",)

    def __init__(self, name: str):
        self.name = name

    def _rgb(self) -> Color:
        return getattr(active_theme(), self.name)

    def __iter__(self) -> Iterator[int]:
        return iter(self._rgb())

    def __len__(self) -> int:
        return 3

    def __getitem__(self, index):
        return self._rgb()[index]

    def __eq__(self, other: object) -> bool:
        if isinstance(other, ThemeColor):
            return self._rgb() == other._rgb()
        return self._rgb() == other

    def __hash__(self) -> int:
        return hash(self._rgb())

    def __repr__(self) -> str:
        return f"ThemeColor({self.name!r})"
