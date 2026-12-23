"""Which look the bot wears: the Christmas one or the everyday one.

``BOT_THEME`` picks it when the process starts: ``christmas`` (the default) or
``classic``. A theme is the palette of the picture cards, the colors of the embeds around
them and whether a card gets a string of lights along its top. The everyday palette is the
night colors of the site (``web/src/styles.css``), so a card and the page about the same
thing look like one product; the Christmas one is pine, berry red and gold.

The palette is read at import time, by modules that are imported before ``main``
loads ``.env``, so the setting is also looked up in that file here (without touching
the environment of the process).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass

from dotenv import dotenv_values

logger = logging.getLogger(__name__)

Color = tuple[int, int, int]

DEFAULT_THEME = "christmas"


@dataclass(frozen=True)
class Theme:
    name: str
    # A string of lights along the top of a card.
    festive: bool

    # Embeds (0xRRGGBB).
    embed_success: int
    embed_warning: int
    embed_error: int
    embed_info: int
    embed_neutral: int
    embed_highlight: int

    # Picture cards: the everyday look. The names after the values are those of
    # web/src/styles.css, dark side.
    background: Color = (13, 24, 40)  # --bg
    line: Color = (36, 57, 90)  # --line
    track: Color = (27, 47, 75)  # --raised
    pill: Color = (27, 47, 75)  # --raised
    today_tint: Color = (19, 34, 56)  # --surface
    text: Color = (234, 242, 250)  # --text
    muted: Color = (157, 178, 201)  # --muted
    # Text drawn on a bright fill, such as the number on a podium badge.
    ink: Color = (13, 24, 40)
    good: Color = (111, 211, 160)  # --good
    amber: Color = (255, 179, 71)  # --warn, --accent
    red: Color = (255, 138, 128)  # --bad
    blue: Color = (140, 203, 242)  # --ice
    # A pale tone: a second blue beside ``blue`` reads as the same one, all the more to a
    # color-blind reader.
    special: Color = (206, 218, 231)
    podium: tuple[Color, Color, Color] = ((250, 206, 96), (208, 218, 224), (216, 144, 96))


# The embeds wear Discord's own colors.
CLASSIC = Theme(
    name="classic",
    festive=False,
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
    line=(38, 64, 55),
    track=(41, 68, 59),
    pill=(29, 55, 47),
    today_tint=(24, 50, 42),
    text=(247, 250, 246),
    muted=(152, 178, 166),
    ink=(13, 31, 27),
    good=(96, 210, 134),
    amber=(246, 192, 82),
    red=(255, 122, 122),
    blue=(124, 200, 242),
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


def resolve_theme(name: str | None) -> Theme:
    """The theme called ``name``; the default one when it is empty or unknown."""
    key = (name or "").strip().lower()
    if not key:
        return THEMES[DEFAULT_THEME]
    if key not in THEMES:
        logger.warning("Unknown BOT_THEME %r: using %r (known: %s)", name, DEFAULT_THEME, ", ".join(THEMES))
        return THEMES[DEFAULT_THEME]
    return THEMES[key]


THEME = resolve_theme(os.getenv("BOT_THEME") or dotenv_values().get("BOT_THEME"))
