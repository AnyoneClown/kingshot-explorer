"""Shared drawing for the picture cards the bot attaches to embeds.

A card looks like a page of the site at night: a flat dark blue ground, text in Ysabeau
Office, thin lines between rows, one amber for what matters. The palette comes from
``card_theme``.

Discord on a phone shows a card about 340 points wide whatever its size in pixels, so a
card is laid out ``CARD_WIDTH`` (360) points wide and its text reads there at nearly its
nominal size. Layout sizes are in points; the image is ``SCALE`` times larger, so cards
stay sharp on high-density screens and when opened full size. Text has four sizes, which
are roles: ``NOTE_SIZE``, ``ROW_SIZE``, ``TITLE_SIZE`` and ``FIGURE_SIZE``.

Two marks have one meaning each: diagonal stripes are a date that is only estimated, and
a dimmed bar is over. The ground behind text stays empty. The Christmas theme hangs a
string of lights over the header of a card and changes nothing else on it.

Everything here is CPU-bound and synchronous: callers on the event loop must go
through ``asyncio.to_thread``. Renderers hold ``RENDER_LOCK`` while drawing, because
FreeType font objects are shared between calls and are not safe to use from several
threads at once.
"""

from __future__ import annotations

import functools
import io
import logging
import threading
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from services.card_theme import THEME

logger = logging.getLogger(__name__)

ROOT_DIR = Path(__file__).resolve().parents[1]
# Ysabeau Office, the typeface of the site, at any weight. The file is the site's own
# per-script files (web/node_modules/@fontsource-variable/ysabeau-office) merged into one,
# without their layout tables: Latin, Cyrillic, Greek, Vietnamese and a few symbols.
FONT_PATH = ROOT_DIR / "assets" / "fonts" / "YsabeauOffice.ttf"
# Names of players and alliances come in any script, so characters the card font lacks are
# drawn with the first of these that has them: Latin/Cyrillic/Greek, Chinese/Japanese/Korean,
# Thai, symbols. Scripts that need shaping (Arabic, Indic) are not drawn: this Pillow build
# has no shaping engine.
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
SCALE = 3
CARD_WIDTH = 360
PADDING = 12
HEADER_HEIGHT = 34
# The smallest text a card may draw, in points, however it is drawn: about 11 on a phone,
# where a 360-point card is shown 340 wide. A line that does not fit at this size is cut
# or left out, never drawn smaller.
MIN_TEXT_SIZE = 11.5
# What text is, not how large it should look: notes, units and labels; the rows of a list;
# a heading; the one number a card is about.
NOTE_SIZE = MIN_TEXT_SIZE
ROW_SIZE = 13.0
TITLE_SIZE = 15.0
FIGURE_SIZE = 24.0

Color = tuple[int, int, int]

BACKGROUND: Color = THEME.background
LINE: Color = THEME.line
TRACK: Color = THEME.track
PILL: Color = THEME.pill
TODAY_TINT: Color = THEME.today_tint
TEXT: Color = THEME.text
MUTED: Color = THEME.muted
INK: Color = THEME.ink
GOOD: Color = THEME.good
AMBER: Color = THEME.amber
RED: Color = THEME.red
BLUE: Color = THEME.blue
SPECIAL: Color = THEME.special
PODIUM: dict[int, Color] = dict(enumerate(THEME.podium, start=1))

FESTIVE = THEME.festive
# How far a header moves down to hang clear of the string of lights.
_LIGHTS_SHIFT = 3.0
# The lights are the warm window of the site's keep. They are deliberately not palette
# colors: a card must show GOOD, RED, AMBER or BLUE only where its data does.
_WIRE: Color = (58, 88, 128)
_BULB_CAP: Color = (95, 127, 166)
_BULBS: tuple[Color, ...] = ((255, 206, 128), (255, 236, 200))

RENDER_LOCK = threading.Lock()


def px(points: float) -> int:
    return round(points * SCALE)


def mix(color: Color, background: Color, amount: float) -> Color:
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


def _font_for(char: str, font: ImageFont.FreeTypeFont) -> ImageFont.FreeTypeFont | None:
    """The font that draws ``char``: the card font when it can, else a fallback, else None."""
    if char.isascii() or _covers(str(getattr(font, "path", FONT_PATH)), char):
        return font
    return next((fallback for path, fallback in _fallback_fonts(int(font.size)) if _covers(path, char)), None)


def text_runs(text: str, font: ImageFont.FreeTypeFont) -> list[tuple[ImageFont.FreeTypeFont, str]]:
    """Split text into runs, each with a font that can draw it.

    Decorated letters no font has are drawn as the plain ones they stand for (a name in
    mathematical bold or script letters reads the same). What is left (emoji, scripts that
    need shaping) and invisible marks are left out rather than drawn as empty boxes.
    """
    if text.isascii():
        return [(font, text)] if text else []
    runs: list[tuple[ImageFont.FreeTypeFont, str]] = []
    for original in text:
        plain = original
        if _font_for(original, font) is None:
            plain = unicodedata.normalize("NFKC", original)
        for char in plain:
            if char.isspace():
                # Collapse spaces: a dropped emoji must not leave a double gap.
                if not runs or runs[-1][1].endswith(" "):
                    continue
                chosen = runs[-1][0]
                char = " "
            elif unicodedata.category(char) in {"Cf", "Cc", "Cs", "Co"} or "\ufe00" <= char <= "\ufe0f":
                # Invisible controls, joiners and variation selectors.
                continue
            else:
                chosen = _font_for(char, font)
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
    """Whether ``text`` can be recognized once the characters no font has are gone.

    False for a name in an unsupported script, also when a few digits of it survive.
    """
    drawn = "".join(run for _, run in text_runs(text, font))
    return bool(drawn.strip()) and 2 * sum(map(str.isalnum, drawn)) >= sum(map(str.isalnum, text))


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


# --------------------------------------------------------------------- shapes

# Shapes are drawn this many times larger and scaled down: Pillow does not smooth edges.
_SUPERSAMPLE = 4


@functools.lru_cache(maxsize=512)
def _rounded_mask(width: int, height: int, radius: int, outline: int = 0) -> Image.Image:
    """A rounded rectangle with smooth corners, in pixels: filled, or only its ``outline``."""
    big = Image.new("L", (width * _SUPERSAMPLE, height * _SUPERSAMPLE), 0)
    ImageDraw.Draw(big).rounded_rectangle(
        (0, 0, big.width - 1, big.height - 1),
        radius=min(radius, width / 2, height / 2) * _SUPERSAMPLE,
        fill=None if outline else 255,
        outline=255 if outline else None,
        width=outline * _SUPERSAMPLE,
    )
    return big.reduce(_SUPERSAMPLE)


_LIGHTS_SPANS = 9
_LIGHTS_HEIGHT = 15.0


@functools.lru_cache(maxsize=1)
def _lights() -> Image.Image:
    """The string of lights for the top edge of a card."""
    unit = SCALE * _SUPERSAMPLE
    size = (px(CARD_WIDTH) * _SUPERSAMPLE, round(_LIGHTS_HEIGHT * unit))
    glow = Image.new("RGBA", size, (0, 0, 0, 0))
    lights = Image.new("RGBA", size, (0, 0, 0, 0))
    halo, draw = ImageDraw.Draw(glow), ImageDraw.Draw(lights)
    span = CARD_WIDTH / _LIGHTS_SPANS

    def wire(x: float) -> float:
        """How low the wire hangs at ``x``: pinned at the ends of a span, sagging between."""
        along = (x % span) / span
        return 0.8 + 13.6 * along * (1 - along)

    def box(left: float, top: float, right: float, bottom: float) -> tuple[float, float, float, float]:
        return (left * unit, top * unit, right * unit, bottom * unit)

    draw.line(
        [(step / 2 * unit, wire(step / 2) * unit) for step in range(CARD_WIDTH * 2 + 1)],
        fill=_WIRE + (255,),
        width=round(0.5 * unit),
        joint="curve",
    )
    for index in range(_LIGHTS_SPANS * 2):
        x = (index // 2 + (0.73 if index % 2 else 0.27)) * span
        y = wire(x)
        color = _BULBS[index % len(_BULBS)]
        halo.ellipse(box(x - 4.6, y - 1.6, x + 4.6, y + 7.6), fill=color + (110,))
        draw.rectangle(box(x - 0.7, y - 0.1, x + 0.7, y + 1.2), fill=_BULB_CAP + (255,))
        draw.ellipse(box(x - 1.3, y + 1.0, x + 1.3, y + 4.6), fill=color + (255,))
    strip = Image.alpha_composite(glow.filter(ImageFilter.GaussianBlur(2.2 * unit)), lights)
    return strip.reduce(_SUPERSAMPLE)


@functools.lru_cache(maxsize=64)
def _cap_height(font: ImageFont.FreeTypeFont) -> float:
    """Height of a capital letter in pixels: what looks centered is centered on it."""
    return -font.getbbox("H", anchor="ls")[1]


class Card:
    """A card being drawn. Coordinates are layout points, converted on the way in.

    ``lights=False`` leaves the Christmas lights out: the second picture of one message
    has none.
    """

    def __init__(self, height: float, *, lights: bool = True):
        self.height = height
        self.lights = lights and FESTIVE
        self.image = Image.new("RGB", (px(CARD_WIDTH), px(height)), BACKGROUND)
        self.draw = ImageDraw.Draw(self.image)

    # -------------------------------------------------------------------- text

    def text(self, x: float, y: float, text: str, font, fill: Color, *, anchor: str = "ls") -> float:
        """Draw text; returns its width in points.

        ``anchor`` is ``l``/``m``/``r`` for where ``x`` is, then ``s`` when ``y`` is the
        baseline or ``m`` when it is the middle of the capital letters. Text that needs
        fallback fonts is drawn run by run on one baseline.
        """
        runs = [(run_font, run, run_font.getlength(run)) for run_font, run in text_runs(text, font)]
        total = sum(length for _, _, length in runs)
        left = px(x) - {"l": 0.0, "m": total / 2, "r": total}[anchor[0]]
        baseline = px(y) + (round(_cap_height(font) / 2) if anchor[1] == "m" else 0)
        for run_font, run, length in runs:
            self.draw.text((left, baseline), run, font=run_font, fill=fill, anchor="ls")
            left += length
        return total / SCALE

    def name(
        self,
        x: float,
        y: float,
        name: str,
        font,
        max_width: float,
        *,
        tag: str = "",
        stand_in: str = "",
        anchor: str = "ls",
    ) -> float:
        """Draw ``[TAG] name`` of a player or an alliance, cut to ``max_width`` points.

        A name no font can draw gives way to ``stand_in``, such as ``ID 123456789``, so the
        row still says who it is. Returns the width in points.
        """
        drawable = can_draw(name, font)
        parts = [f"[{tag}]" if tag else "", name if drawable else stand_in]
        label = " ".join(part for part in parts if part) or "–"
        return self.text(x, y, ellipsize(label, font, px(max_width)), font, TEXT if drawable else MUTED, anchor=anchor)

    def header(
        self, top: float, title: str, color: Color | None = None, *, count: int | str | None = None, note: str = ""
    ) -> None:
        """A heading ``HEADER_HEIGHT`` tall over a line: the title, a note and a count on the right.

        ``color`` puts a dot before the title; leave it out unless the color says something
        (what happened, which category). A note that does not fit beside the title is cut.
        """
        middle = top + HEADER_HEIGHT / 2
        if self.lights and top == 0:
            lights = _lights()
            self.image.paste(lights, (0, 0), lights)
            middle += _LIGHTS_SHIFT
        left, right = float(PADDING), float(CARD_WIDTH - PADDING)
        if color is not None:
            self.dot(left + 3.5, middle, 3.5, color)
            left += 14
        note_font = get_font(NOTE_SIZE, 400)
        if count is not None:
            label, count_font = str(count), get_font(NOTE_SIZE, 500)
            width = max(20.0, text_width(label, count_font) / SCALE + 13)
            self.bar(right - width, middle - 8.5, width, 17, PILL)
            self.text(right - width / 2, middle, label, count_font, MUTED, anchor="mm")
            right -= width + 8
        title_font = get_font(TITLE_SIZE, 600)
        title = ellipsize(title, title_font, px(right - left))
        left += self.text(left, middle, title, title_font, TEXT, anchor="lm") + 10
        # A few letters of a note say nothing: it is left out when there is no room for more.
        if note and right - left >= 48:
            self.text(right, middle, ellipsize(note, note_font, px(right - left)), note_font, MUTED, anchor="rm")
        self.line(0, top + HEADER_HEIGHT, CARD_WIDTH, top + HEADER_HEIGHT)

    # ------------------------------------------------------------------ shapes

    def line(self, x1: float, y1: float, x2: float, y2: float, fill: Color = LINE) -> None:
        self.draw.line((px(x1), px(y1), px(x2), px(y2)), fill=fill, width=max(1, px(0.5)))

    def _box(self, x: float, y: float, width: float, height: float) -> tuple[int, int, int, int]:
        """Left, top, width and height in pixels, at least one pixel each way."""
        left, top = px(x), px(y)
        return left, top, max(1, px(x + width) - left), max(1, px(y + height) - top)

    def bar(
        self, x: float, y: float, width: float, height: float, fill: Color, *, radius: float | None = None
    ) -> None:
        """A filled bar or tile; its ends are round unless ``radius`` says otherwise."""
        if width <= 0:
            return
        left, top, wide, high = self._box(x, y, width, height)
        self.image.paste(fill, (left, top), _rounded_mask(wide, high, px(height / 2 if radius is None else radius)))

    def frame(
        self, x: float, y: float, width: float, height: float, color: Color, *, radius: float, thickness: float = 0.7
    ) -> None:
        """The outline of a rounded rectangle."""
        left, top, wide, high = self._box(x, y, width, height)
        self.image.paste(color, (left, top), _rounded_mask(wide, high, px(radius), max(1, px(thickness))))

    def dot(self, x: float, y: float, radius: float, color: Color) -> None:
        """A round mark centered on a point."""
        self.bar(x - radius, y - radius, radius * 2, radius * 2, color, radius=radius)

    def striped_bar(self, x: float, y: float, width: float, height: float, color: Color, *, radius: float) -> None:
        """A hatched bar: the mark for a date that is only estimated."""
        left, top, wide, high = self._box(x, y, width, height)
        big = Image.new("L", (wide * _SUPERSAMPLE, high * _SUPERSAMPLE), 0)
        pen = ImageDraw.Draw(big)
        for offset in range(-big.height, big.width, px(4) * _SUPERSAMPLE):
            pen.line((offset, big.height, offset + big.height, 0), fill=255, width=px(1.2) * _SUPERSAMPLE)
        layer = Image.new("RGB", (wide, high), mix(color, BACKGROUND, 0.28))
        layer.paste(color, (0, 0), big.reduce(_SUPERSAMPLE))
        self.image.paste(layer, (left, top), _rounded_mask(wide, high, px(radius)))

    def paste(self, icon: Image.Image, x: float, y: float, box: float) -> None:
        """Paste ``icon`` centered in a square of ``box`` points."""
        size = px(box)
        left = px(x) + (size - icon.width) // 2
        top = px(y) + (size - icon.height) // 2
        self.image.paste(icon, (left, top), icon)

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


def as_number(value) -> float | None:
    """A number from an API value, or None when it is missing or not numeric."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None
