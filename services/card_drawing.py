"""Shared drawing for the picture cards the bot attaches to embeds.

A card is a dark panel styled after kingshot.net: a header with a colored dot, rows of
text set in Space Grotesk, thin separators and rounded bars. Layout sizes are in
points; the image is ``SCALE`` times larger, so cards stay sharp on high-density
screens and when opened full size. Rounded shapes are drawn larger still and scaled
down: Pillow's own have jagged edges.

The colors below are names, not values: each is looked up in the theme of the moment
(``card_theme``), so a card drawn on 8 January is no longer a Christmas one. A festive theme
also decorates a card: a string of lights along the top edge, a little snow in the header
band, a bauble in place of the header dot, a ribbon on a won castle. Nothing is ever drawn
behind a row of text or over a value, and diagonal stripes mean one thing: an estimated date.
Decoration never changes the size of a card or where its content sits, apart from the first
header, which moves down a little to hang clear of the lights.

Everything here is CPU-bound and synchronous: callers on the event loop must go
through ``asyncio.to_thread``. Renderers hold ``RENDER_LOCK`` while drawing, because
FreeType font objects are shared between calls and are not safe to use from several
threads at once.
"""

from __future__ import annotations

import functools
import io
import logging
import random
import threading
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from services.card_theme import Color, ThemeColor, active_theme

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parents[1]
FONT_PATH = ROOT_DIR / "assets" / "fonts" / "SpaceGrotesk.ttf"
# The card font covers Latin only. Names of players and alliances come in any script,
# so characters it lacks are drawn with the first of these that has them:
# Latin/Cyrillic/Greek, Chinese/Japanese/Korean, Thai, symbols. Scripts that need
# shaping (Arabic, Indic) are not drawn: this Pillow build has no shaping engine.
FALLBACK_FONT_PATHS = tuple(
    ROOT_DIR / "assets" / "fonts" / "fallback" / name
    for name in (
        "NotoSans-Medium.ttf",
        "NotoSansCJKsc-Regular.otf",
        "NotoSansThai-Medium.ttf",
        "NotoSansSymbols2-Regular.ttf",
    )
)

# Layout sizes are in points; the image is SCALE times larger.
SCALE = 2.5
CARD_WIDTH = 440
PADDING = 12
HEADER_HEIGHT = 34
# The smallest text of a row a reader reads, in points. Discord on a phone shows an embed
# image about 340 dp wide, so a 440-point card comes out at roughly 0.77: 10 points is
# then about 8 dp. A text that does not fit is cut or left out rather than drawn smaller.
MIN_TEXT_SIZE = 10.0
# Two exceptions. The words around a value (the note of a header, "power" after a number,
# the level under a piece of gear), and short capitals in a frame together with the place
# numbers of a versus card, whose rows are half as wide.
NOTE_TEXT_SIZE = 9.5
BADGE_TEXT_SIZE = 9.0

BACKGROUND = ThemeColor("background")
LINE = ThemeColor("line")
TRACK = ThemeColor("track")
PILL = ThemeColor("pill")
TODAY_TINT = ThemeColor("today_tint")
TEXT = ThemeColor("text")
MUTED = ThemeColor("muted")
INK = ThemeColor("ink")
GOOD = ThemeColor("good")
AMBER = ThemeColor("amber")
RED = ThemeColor("red")
RED_TEXT = ThemeColor("red_text")
BLUE = ThemeColor("blue")
LILAC = ThemeColor("lilac")
SPECIAL = ThemeColor("special")
LEVEL_PLATE = ThemeColor("level_plate")
PODIUM: dict[int, ThemeColor] = {1: ThemeColor("gold"), 2: ThemeColor("silver"), 3: ThemeColor("bronze")}

# A color of the palette, or a fixed one.
Paint = Color | ThemeColor

# How far the first header moves down to hang clear of the string of lights.
GARLAND_SHIFT = 3.0
# Decoration colors are deliberately not palette colors: a card must show GOOD, RED,
# AMBER or BLUE only where its data does.
_WHITE: Color = (255, 255, 255)
_WIRE: Color = (64, 98, 84)
_BULB_CAP: Color = (120, 146, 134)
_BULBS: tuple[Color, ...] = ((255, 96, 104), (255, 214, 110), (112, 232, 156), (132, 206, 255), (255, 244, 214))
_BAUBLE_CAP: Color = (232, 204, 136)
_RIBBON: Color = (255, 232, 168)

RENDER_LOCK = threading.Lock()


def px(points: float) -> int:
    return round(points * SCALE)


def rgb(color: Paint) -> Color:
    """The color as the plain tuple Pillow takes."""
    return tuple(color)  # type: ignore[return-value]


def mix(color: Paint, background: Paint, amount: float) -> Color:
    """``color`` at ``amount`` opacity over ``background``."""
    return tuple(round(c * amount + b * (1 - amount)) for c, b in zip(color, background))  # type: ignore[return-value]


@functools.lru_cache(maxsize=64)
def get_font(size: float, weight: int) -> ImageFont.FreeTypeFont:
    loaded = ImageFont.truetype(str(FONT_PATH), px(size))
    try:
        loaded.set_variation_by_axes([weight])
    except (OSError, AttributeError):
        # A FreeType build without variable-font support: the default weight still reads fine.
        logger.debug("Variable font weights are unavailable", exc_info=True)
    return loaded


@functools.cache
def _probe(path: str):
    """A small instance of a font file and how it draws a character it does not have."""
    font = ImageFont.truetype(path, 24)
    missing = font.getmask("\uffff")
    return font, missing.size, bytes(missing)


@functools.lru_cache(maxsize=16384)
def _covers(path: str, char: str) -> bool:
    try:
        font, missing_size, missing_bytes = _probe(path)
        mask = font.getmask(char)
    except Exception:
        return False
    return not (mask.size == missing_size and bytes(mask) == missing_bytes)


@functools.lru_cache(maxsize=64)
def _fallback_fonts(pixel_size: int) -> tuple[tuple[str, ImageFont.FreeTypeFont], ...]:
    fonts = []
    for path in FALLBACK_FONT_PATHS:
        try:
            fonts.append((str(path), ImageFont.truetype(str(path), pixel_size)))
        except OSError:
            logger.warning("Fallback font %s is missing; some names will lose characters", path)
    return tuple(fonts)


def text_runs(text: str, font: ImageFont.FreeTypeFont) -> list[tuple[ImageFont.FreeTypeFont, str]]:
    """Split text into runs, each with a font that can draw it.

    Characters no bundled font has (emoji, scripts that need shaping) and invisible
    marks are left out rather than drawn as empty boxes.
    """
    if text.isascii():
        return [(font, text)] if text else []
    primary_path = str(getattr(font, "path", FONT_PATH))
    fallbacks = _fallback_fonts(int(font.size))
    runs: list[tuple[ImageFont.FreeTypeFont, str]] = []
    for char in text:
        if char.isspace():
            # Collapse spaces: a dropped emoji must not leave a double gap.
            if not runs or runs[-1][1].endswith(" "):
                continue
            chosen = runs[-1][0]
            char = " "
        elif unicodedata.category(char) in {"Cf", "Cc", "Cs", "Co"} or "\ufe00" <= char <= "\ufe0f":
            # Invisible controls, joiners and variation selectors.
            continue
        elif char.isascii() or _covers(primary_path, char):
            chosen = font
        else:
            chosen = next((fallback for path, fallback in fallbacks if _covers(path, char)), None)
            if chosen is None:
                continue
        if runs and runs[-1][0] is chosen:
            runs[-1] = (chosen, runs[-1][1] + char)
        else:
            runs.append((chosen, char))
    return runs


def text_width(text: str, font: ImageFont.FreeTypeFont) -> float:
    return sum(run_font.getlength(run) for run_font, run in text_runs(text, font))


def can_draw(text: str, font: ImageFont.FreeTypeFont) -> bool:
    """Whether anything of ``text`` survives: False for a name made only of unsupported characters."""
    return any(run.strip() for _, run in text_runs(text, font))


def ellipsize(text: str, font: ImageFont.FreeTypeFont, max_width: float) -> str:
    """Cut ``text`` to ``max_width`` pixels, marking the cut with an ellipsis.

    The longest prefix that fits is found by bisection, so a reminder with a
    2,000-character message costs a dozen measurements, not two thousand.
    """
    if text_width(text, font) <= max_width:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if text_width(text[:middle].rstrip() + "…", font) <= max_width:
            low = middle
        else:
            high = middle - 1
    return text[:low].rstrip() + "…" if low else ""


def badge_width(text: str) -> float:
    """Width in points of ``Card.badge`` with ``text``, to make room for it beside a title."""
    return text_width(text, get_font(BADGE_TEXT_SIZE, 600)) / SCALE + 8


# ------------------------------------------------------------------- shapes

# Rounded shapes are drawn this many times larger and scaled down, for smooth edges.
_SMOOTH = 4


@functools.lru_cache(maxsize=512)
def _rounded_mask(width: int, height: int, radius: int) -> Image.Image:
    """The shape of a rounded rectangle, in pixels."""
    big = Image.new("L", (width * _SMOOTH, height * _SMOOTH), 0)
    ImageDraw.Draw(big).rounded_rectangle(
        (0, 0, width * _SMOOTH - 1, height * _SMOOTH - 1), radius=radius * _SMOOTH, fill=255
    )
    return big.resize((width, height), Image.LANCZOS)


def rounded_tile(size: int, radius: int, color: Color) -> Image.Image:
    """A square of ``size`` pixels with smooth rounded corners, to draw an icon on."""
    tile = Image.new("RGBA", (size, size), color + (255,))
    tile.putalpha(_rounded_mask(size, size, radius))
    return tile


@functools.lru_cache(maxsize=128)
def _frame_mask(width: int, height: int, radius: int, thickness: int) -> Image.Image:
    """The outline of a rounded rectangle, in pixels."""
    big = Image.new("L", (width * _SMOOTH, height * _SMOOTH), 0)
    draw = ImageDraw.Draw(big)
    draw.rounded_rectangle(
        (0, 0, width * _SMOOTH - 1, height * _SMOOTH - 1),
        radius=radius * _SMOOTH,
        outline=255,
        width=thickness * _SMOOTH,
    )
    return big.resize((width, height), Image.LANCZOS)


@functools.lru_cache(maxsize=128)
def _hatch(width: int, height: int, color: Color, background: Color, radius: int) -> Image.Image:
    """A hatched bar in ``color``, in pixels."""
    big_width, big_height = width * _SMOOTH, height * _SMOOTH
    big = Image.new("RGB", (big_width, big_height), mix(color, background, 0.28))
    draw = ImageDraw.Draw(big)
    for offset in range(-big_height, big_width + big_height, px(4) * _SMOOTH):
        draw.line((offset, big_height, offset + big_height, 0), fill=color, width=px(1.4) * _SMOOTH)
    image = big.resize((width, height), Image.LANCZOS).convert("RGBA")
    image.putalpha(_rounded_mask(width, height, radius))
    return image


# Marks, as lines through shares of a square.
_CROSS = (((0.32, 0.32), (0.68, 0.68)), ((0.68, 0.32), (0.32, 0.68)))
_CHECK = (((0.29, 0.52), (0.44, 0.67), (0.72, 0.35)),)


@functools.lru_cache(maxsize=32)
def _mark(size: int, strokes: tuple[tuple[tuple[float, float], ...], ...]) -> Image.Image:
    """The shape of a cross or a check in a square of ``size`` pixels, its lines round at the ends."""
    side = size * _SMOOTH
    thickness = side * 1.5 / 22
    big = Image.new("L", (side, side), 0)
    draw = ImageDraw.Draw(big)
    for stroke in strokes:
        points = [(x * side, y * side) for x, y in stroke]
        draw.line(points, fill=255, width=round(thickness), joint="curve")
        for x, y in points:
            draw.ellipse(
                (x - thickness / 2, y - thickness / 2, x + thickness / 2, y + thickness / 2), fill=255
            )
    return big.resize((size, size), Image.LANCZOS)


# ----------------------------------------------------------------- decoration

# Decoration is drawn this many times larger and scaled down.
_SUPERSAMPLE = 3
SNOWFLAKES = 26
GARLAND_SPANS = 11
GARLAND_HEIGHT = 15.0
BAUBLE_BOX = 12.0
# Where the ball of a bauble sits inside its box.
_BAUBLE_CENTER = (6.0, 7.2)


@functools.lru_cache(maxsize=2)
def _snow(width: int) -> Image.Image:
    """Snow for the header band of a card ``width`` pixels wide: always the same flakes."""
    height = px(HEADER_HEIGHT)
    big = Image.new("L", (width * _SUPERSAMPLE, height * _SUPERSAMPLE), 0)
    draw = ImageDraw.Draw(big)
    rng = random.Random(width)
    for _ in range(SNOWFLAKES):
        x, y = rng.uniform(0, width) * _SUPERSAMPLE, rng.uniform(0, height) * _SUPERSAMPLE
        radius = SCALE * rng.uniform(0.35, 0.95) * _SUPERSAMPLE
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=int(255 * rng.uniform(0.08, 0.2)))
    return big.resize((width, height), Image.LANCZOS)


@functools.lru_cache(maxsize=2)
def _garland(width: int) -> Image.Image:
    """A string of lights for the top edge of a card ``width`` pixels wide."""
    unit = SCALE * _SUPERSAMPLE
    size = (width * _SUPERSAMPLE, round(GARLAND_HEIGHT * unit))
    glow = Image.new("RGBA", size, (0, 0, 0, 0))
    lights = Image.new("RGBA", size, (0, 0, 0, 0))
    halo, draw = ImageDraw.Draw(glow), ImageDraw.Draw(lights)
    span = CARD_WIDTH / GARLAND_SPANS

    def wire(x: float) -> float:
        """How low the wire hangs at ``x``: pinned at the ends of a span, sagging between."""
        along = (x % span) / span
        return 0.8 + 13.6 * along * (1 - along)

    def box(left: float, top: float, right: float, bottom: float) -> tuple[float, float, float, float]:
        return (left * unit, top * unit, right * unit, bottom * unit)

    steps = int(CARD_WIDTH * 2)
    draw.line(
        [(step / 2 * unit, wire(step / 2) * unit) for step in range(steps + 1)],
        fill=_WIRE + (255,),
        width=max(1, round(0.55 * unit)),
        joint="curve",
    )
    for index in range(GARLAND_SPANS * 2):
        x = (index // 2 + (0.73 if index % 2 else 0.27)) * span
        y = wire(x)
        color = _BULBS[index % len(_BULBS)]
        halo.ellipse(box(x - 5.6, y - 2.4, x + 5.6, y + 8.8), fill=color + (135,))
        draw.rectangle(box(x - 0.8, y - 0.1, x + 0.8, y + 1.3), fill=_BULB_CAP + (255,))
        draw.ellipse(box(x - 1.6, y + 1.0, x + 1.6, y + 5.2), fill=color + (255,))
        draw.ellipse(box(x - 0.95, y + 1.7, x - 0.2, y + 2.9), fill=_WHITE + (150,))
    strip = Image.alpha_composite(glow.filter(ImageFilter.GaussianBlur(2.2 * unit)), lights)
    return strip.resize((width, round(GARLAND_HEIGHT * SCALE)), Image.LANCZOS)


@functools.lru_cache(maxsize=32)
def _bauble(color: Color) -> Image.Image:
    """A tree ornament in ``color``: what a header wears instead of a plain dot."""
    unit = SCALE * _SUPERSAMPLE
    side = round(BAUBLE_BOX * unit)
    image = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    x, y = _BAUBLE_CENTER

    def box(left: float, top: float, right: float, bottom: float) -> tuple[float, float, float, float]:
        return (left * unit, top * unit, right * unit, bottom * unit)

    draw.arc(box(x - 0.95, y - 6.9, x + 0.95, y - 4.9), 0, 360, fill=_BAUBLE_CAP + (255,), width=max(1, round(0.45 * unit)))
    draw.rounded_rectangle(box(x - 1.3, y - 5.4, x + 1.3, y - 3.7), radius=0.4 * unit, fill=_BAUBLE_CAP + (255,))
    draw.ellipse(box(x - 4.1, y - 4.1, x + 4.1, y + 4.1), fill=color + (255,))
    draw.ellipse(box(x - 2.7, y - 2.9, x - 0.9, y - 1.2), fill=mix(_WHITE, color, 0.6) + (255,))
    return image.resize((px(BAUBLE_BOX), px(BAUBLE_BOX)), Image.LANCZOS)


@functools.lru_cache(maxsize=32)
def _present(size: int, color: Color, radius: int) -> Image.Image:
    """A present ``size`` pixels wide: a box, its ribbon, and a bow that stands above it."""
    side, rise = size * _SMOOTH, _bow_rise(size) * _SMOOTH
    unit = side / 22
    # The ribbon lies on whole pixels in the middle, for clean edges.
    wide = max(1, round(size * 1.5 / 22))
    wide += (size - wide) % 2
    start, end = (size - wide) // 2 * _SMOOTH, (size + wide) // 2 * _SMOOTH - 1
    ribbon = _RIBBON + (255,)
    big = Image.new("RGBA", (side, side + rise), color + (0,))
    draw = ImageDraw.Draw(big)
    draw.rounded_rectangle((0, rise, side - 1, rise + side - 1), radius=radius * _SMOOTH, fill=color + (255,))
    draw.rectangle((start, rise, end, rise + side - 1), fill=ribbon)
    draw.rectangle((0, rise + start, side - 1, rise + end), fill=ribbon)
    for turn in (-1, 1):
        loop = side / 2 + turn * 1.9 * unit
        draw.ellipse((loop - 1.9 * unit, rise - 1.9 * unit, loop + 1.9 * unit, rise + 1.3 * unit), fill=ribbon)
    return big.resize((size, size + _bow_rise(size)), Image.LANCZOS)


def _bow_rise(size: int) -> int:
    """How far the bow of a present stands above its box, in pixels."""
    return round(size * 2 / 22) + 1


def _backdrop(size: tuple[int, int], decorated: bool) -> Image.Image:
    """The empty card: a plain panel, or a winter night with lights and some snow at the top."""
    theme = active_theme()
    fade = Image.new("RGB", (1, 2), theme.background)
    fade.putpixel((0, 1), theme.background_bottom)
    image = fade.resize(size, Image.BILINEAR)
    if decorated:
        image.paste(_WHITE, (0, 0), _snow(size[0]))
        garland = _garland(size[0])
        image.paste(garland, (0, 0), garland)
    return image


class Card:
    """A card being drawn. Coordinates are layout points, converted on the way in.

    A message with several pictures hangs the lights on its first one only: the others
    are ``decorated=False``.
    """

    def __init__(self, height: float, *, decorated: bool = True):
        self.height = height
        self.festive = active_theme().festive
        self.decorated = decorated and self.festive
        self.image = _backdrop((px(CARD_WIDTH), px(height)), self.decorated)
        self.draw = ImageDraw.Draw(self.image)

    def text(self, x: float, baseline: float, text: str, font, fill: Paint, *, anchor: str = "ls") -> float:
        """Draw text on a baseline; returns its width in points.

        ``anchor`` is Pillow's: ``l``/``m``/``r`` then ``s`` (baseline) or ``m`` (middle).
        Text that needs fallback fonts is drawn run by run on one shared baseline.
        """
        runs = text_runs(text, font)
        if not runs:
            return 0.0
        fill = rgb(fill)
        if len(runs) == 1 and runs[0][0] is font:
            self.draw.text((px(x), px(baseline)), runs[0][1], font=font, fill=fill, anchor=anchor)
            return font.getlength(runs[0][1]) / SCALE
        total = sum(run_font.getlength(run) for run_font, run in runs)
        left = px(x) - {"l": 0.0, "m": total / 2, "r": total}[anchor[0]]
        y = px(baseline)
        if anchor[1] == "m":
            # Middle of the card font, so every run sits on the same baseline.
            ascent, descent = font.getmetrics()
            y += (ascent - descent) / 2
        for run_font, run in runs:
            self.draw.text((left, y), run, font=run_font, fill=fill, anchor="ls")
            left += run_font.getlength(run)
        return total / SCALE

    def line(self, x1: float, y1: float, x2: float, y2: float, fill: Paint = LINE, *, width: float = 0.5) -> None:
        self.draw.line((px(x1), px(y1), px(x2), px(y2)), fill=rgb(fill), width=max(1, px(width)))

    def box(
        self,
        x: float,
        y: float,
        width: float,
        height: float,
        fill: Paint,
        *,
        radius: float = 0,
        outline: Paint | None = None,
        outline_width: float = 0.8,
    ) -> None:
        """A rectangle with smooth rounded corners; an ``outline`` lies inside its edge."""
        left, top, right, bottom = px(x), px(y), px(x + width), px(y + height)
        if right <= left or bottom <= top:
            return
        color = rgb(fill if outline is None else outline)
        shape = _rounded_mask(right - left, bottom - top, px(radius)) if radius > 0 else None
        self.image.paste(color, (left, top, right, bottom), shape)
        if outline is not None:
            edge = outline_width
            self.box(x + edge, y + edge, width - 2 * edge, height - 2 * edge, fill, radius=max(0, radius - edge))

    def frame(
        self, x: float, y: float, width: float, height: float, color: Paint, *, radius: float, thickness: float
    ) -> None:
        """The outline of a rounded rectangle, over whatever is already there."""
        left, top, right, bottom = px(x), px(y), px(x + width), px(y + height)
        mask = _frame_mask(right - left, bottom - top, px(radius), max(1, px(thickness)))
        self.image.paste(rgb(color), (left, top, right, bottom), mask)

    def bar(self, x: float, y: float, width: float, height: float, fill: Paint, *, radius: float | None = None) -> None:
        """A bar, pill-shaped unless ``radius`` says otherwise. However small, it stays visible."""
        if width <= 0:
            return
        if radius is None:
            self.box(x, y, max(width, height), height, fill, radius=height / 2)
        else:
            self.box(x, y, max(width, 2), height, fill, radius=radius)

    def striped_bar(self, x: float, y: float, width: float, height: float, color: Paint, *, radius: float) -> None:
        """A hatched bar: the mark for a date that is only estimated."""
        image = _hatch(max(2, px(width)), max(2, px(height)), rgb(color), rgb(BACKGROUND), px(radius))
        self.image.paste(image, (px(x), px(y)), image)

    def won(self, x: float, y: float, size: float, fill: Paint, *, radius: float) -> None:
        """The mark of a win: a present under a festive theme, else a full square with a check."""
        if self.festive:
            side = px(size)
            image = _present(side, rgb(fill), px(radius))
            self.image.paste(image, (px(x), px(y) - _bow_rise(side)), image)
            return
        self.box(x, y, size, size, fill, radius=radius)
        self.image.paste(rgb(INK), (px(x), px(y)), _mark(px(size), _CHECK))

    def lost(self, x: float, y: float, size: float, color: Paint, *, radius: float) -> None:
        """The mark of a loss: an empty square with a cross, so that it is told from a win by its shape too."""
        self.frame(x, y, size, size, color, radius=radius, thickness=1.4)
        self.image.paste(rgb(color), (px(x), px(y)), _mark(px(size), _CROSS))

    def paste(self, icon: Image.Image, x: float, y: float, box: float) -> None:
        """Paste ``icon`` centered in a square of ``box`` points."""
        size = px(box)
        left = px(x) + (size - icon.width) // 2
        top = px(y) + (size - icon.height) // 2
        self.image.paste(icon, (left, top), icon)

    def badge(self, x: float, baseline: float, text: str, color: Paint) -> float:
        """A small outlined label; returns the width it took, in points."""
        width = badge_width(text)
        self.frame(x, baseline - 10.5, width, 14, mix(color, BACKGROUND, 0.75), radius=3, thickness=0.6)
        self.text(x + 4, baseline - 0.4, text, get_font(BADGE_TEXT_SIZE, 600), color)
        return width

    def rank(self, x: float, middle: float, rank: int, font, *, height: float) -> None:
        """A place in a column 18 points wide: on a plate in its podium color for the first three."""
        color = PODIUM.get(rank)
        if color is not None:
            self.box(x, middle - height / 2, 18, height, color, radius=4)
        self.text(x + 9, middle, str(rank), font, MUTED if color is None else INK, anchor="mm")

    def header(
        self, top: float, title: str, color: Paint, *, count: int | str | None = None, note: str = ""
    ) -> None:
        middle = top + HEADER_HEIGHT / 2
        if self.festive:
            if self.decorated and top == 0:
                middle += GARLAND_SHIFT
            bauble = _bauble(rgb(color))
            center_x, center_y = _BAUBLE_CENTER
            self.image.paste(bauble, (px(PADDING + 3.5 - center_x), px(middle - center_y)), bauble)
        else:
            self.box(PADDING, middle - 3.5, 7, 7, color, radius=3.5)
        right = CARD_WIDTH - PADDING
        if count is not None:
            font = get_font(NOTE_TEXT_SIZE, 500)
            label = str(count)
            width = max(20.0, text_width(label, font) / SCALE + 12)
            self.bar(right - width, middle - 8, width, 16, PILL)
            self.text(right - width / 2, middle, label, font, MUTED, anchor="mm")
            right -= width + 8
        if note:
            right -= self.text(right, middle, note, get_font(NOTE_TEXT_SIZE, 400), MUTED, anchor="rm") + 10
        left, font = PADDING + 14, get_font(13.5, 600)
        self.text(left, middle, ellipsize(title, font, px(right - left)), font, TEXT, anchor="lm")
        self.line(0, top + HEADER_HEIGHT, CARD_WIDTH, top + HEADER_HEIGHT)

    def png(self) -> bytes:
        buffer = io.BytesIO()
        # Not ``optimize=True``: it takes four times as long as the drawing for 5% fewer bytes.
        self.image.save(buffer, format="PNG", compress_level=6)
        return buffer.getvalue()


def compact_number(value) -> str:
    """``12.4B``, ``532M``, ``18.2K`` or a plain number; ``–`` when there is none."""
    try:
        number = float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return "–"
    for divisor, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        # From 999,995 on, thousands with two decimals would read "1000K": that is 1M.
        if abs(number) >= divisor * 0.999995:
            return f"{number / divisor:.2f}".rstrip("0").rstrip(".") + suffix
    return f"{int(number):,}"


def short_number(value) -> str:
    """Three figures at any size: ``1.24B``, ``985M``, ``98.5M``. For a column of numbers, where
    ``862.65M`` under ``1.2B`` looks like the larger one."""
    number = as_number(value)
    if number is None:
        return "–"
    for divisor, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        # What would round to "1000M" is 1.00B.
        if abs(number) >= divisor * 0.9995:
            scaled = abs(number) / divisor
            decimals = 2 if scaled < 9.995 else 1 if scaled < 99.95 else 0
            return f"{number / divisor:.{decimals}f}{suffix}"
    return f"{int(number):,}"


def as_number(value) -> float | None:
    """A number from an API value, or None when it is missing or not numeric."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None
