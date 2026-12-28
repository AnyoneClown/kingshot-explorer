"""Heroes on the picture cards: reading them from a profile and drawing their parts.

``/player`` and ``/scout`` show a hero with the same marks, so that both read alike:

- The frame of a piece of gear has the color of its quality, the fifth digit of its item id:
  1 grey, 2 green, 3 blue, 4 purple, 5 gold.
- Gold gear past level 100 is in its red stage and starts from zero again, as in the game:
  a stored level of 159 is a red 59.
- Stars are counted in parts, six to a star.

Pictures are read from ``images/``, scaled once per size and kept. One that is missing or
broken becomes a tile with a question mark, never an error.
"""

from __future__ import annotations

import functools
import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from services.card_drawing import BACKGROUND, MUTED, RED_TEXT, TEXT, TRACK, Card, Paint, get_font, mix, px
from services.card_theme import Color
from services.text_utils import positive_int

logger = logging.getLogger(__name__)

IMAGES_DIR = Path(__file__).resolve().parents[1] / "images"
PORTRAIT_RATIO = 137 / 241
MAX_HERO_GEAR = 4
STARS = 5
STAR_PARTS = 6
# Enhancement levels before the red stage.
RED_STAGE = 100

# The game's own colors, the same under every theme.
GOLD: Color = (255, 214, 102)
_DARK_STAR: Color = (70, 78, 84)
RED_QUALITY: Color = (236, 72, 78)
UNKNOWN_QUALITY: Color = (150, 160, 170)
QUALITY_COLORS: dict[int, Color] = {
    1: (150, 160, 170),
    2: (94, 190, 110),
    3: (92, 160, 240),
    4: (178, 120, 240),
    5: (240, 184, 64),
}


@dataclass(frozen=True)
class AssetDirs:
    """Where the static artwork lives. Override in tests."""

    heroes: Path = IMAGES_DIR / "heroes"
    hero_gear: Path = IMAGES_DIR / "exclusive_weapons"
    governor_gear: Path = IMAGES_DIR / "gear"
    charms: Path = IMAGES_DIR / "charms"


@dataclass(frozen=True)
class HeroGear:
    """One piece of hero gear: its item id, enhancement level and mastery level."""

    item_id: int
    level: int = 0
    mastery: int = 0

    @property
    def is_red(self) -> bool:
        return self.level > RED_STAGE

    @property
    def shown_level(self) -> int:
        return self.level - RED_STAGE if self.is_red else self.level

    @property
    def quality_color(self) -> Color:
        if self.is_red:
            return RED_QUALITY
        digits = str(self.item_id)
        return QUALITY_COLORS.get(int(digits[4]), UNKNOWN_QUALITY) if len(digits) == 7 else UNKNOWN_QUALITY


@dataclass(frozen=True)
class Hero:
    """One hero of a lineup. ``stars`` counts star parts: six to a star, 30 at most."""

    hero_id: int
    level: int = 0
    stars: int = 0
    weapon_id: int | None = None
    weapon_level: int = 0
    gear: tuple[HeroGear, ...] = ()


# ------------------------------------------------------------------- reading


def _level(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _order(value: Any, fallback: int = 999) -> int:
    return positive_int(value) or fallback


def hero_level(hero: dict[str, Any]) -> int:
    """A hero that sits in the training camp has ``lv`` 1 and its real level in ``training_lev``.

    Snapshots of before the API read ``training_lev`` have the 1 alone: such a level is not
    known, which is 0 here.
    """
    level = max(_level(hero.get("lv")), _level(hero.get("training_lev")))
    return 0 if level == 1 and hero.get("training_lev") is None else level


def read_heroes(heroes: Any) -> tuple[Hero, ...] | None:
    """The ``heroes`` of a profile's ``hero_gear`` in the order of their slots; None when it is not a list."""
    if not isinstance(heroes, list):
        return None
    ordered = sorted(
        (hero for hero in heroes if isinstance(hero, dict) and positive_int(hero.get("id"))),
        key=lambda hero: (_order(hero.get("slot") or hero.get("pos")), _order(hero.get("id"), 0)),
    )
    return tuple(
        Hero(
            hero_id=positive_int(hero.get("id")) or 0,
            level=hero_level(hero),
            stars=min(STARS * STAR_PARTS, _level(hero.get("star"))),
            weapon_id=positive_int(hero.get("exclusive_equip")),
            weapon_level=_level(hero.get("exclusive_equip_lv")),
            gear=_read_gear(hero.get("equipment")),
        )
        for hero in ordered
    )


def _read_gear(equipment: Any) -> tuple[HeroGear, ...]:
    if not isinstance(equipment, list):
        return ()
    worn = sorted(
        (item for item in equipment if isinstance(item, dict) and positive_int(item.get("eid"))),
        key=lambda item: (_order(item.get("sid")), _order(item.get("eid"), 0)),
    )
    return tuple(
        HeroGear(positive_int(item.get("eid")) or 0, _level(item.get("slv")), _level(item.get("rlv")))
        for item in worn[:MAX_HERO_GEAR]
    )


# ------------------------------------------------------------------- pictures


@functools.lru_cache(maxsize=1024)
def artwork(path: str, width: int, height: int) -> Image.Image | None:
    """A bundled picture scaled to exactly ``width`` x ``height`` pixels; None when it is missing."""
    try:
        with Image.open(path) as source:
            return source.convert("RGBA").resize((width, height), Image.LANCZOS)
    except FileNotFoundError:
        logger.debug("Card artwork missing: %s", path)
        return None
    except Exception:
        logger.warning("Card artwork unreadable: %s", path, exc_info=True)
        return None


@functools.lru_cache(maxsize=64)
def star_row(parts: int, width: int) -> Image.Image | None:
    """Five stars with ``parts`` of their 30 parts lit, ``width`` pixels wide; None without any."""
    if parts <= 0:
        return None
    side = width // STARS
    big = side * 4
    shape = Image.new("L", (big, big), 0)
    center, outer, inner = big / 2, big * 0.5, big * 0.21
    points = []
    for index in range(10):
        radius = outer if index % 2 == 0 else inner
        angle = -math.pi / 2 + index * math.pi / 5
        points.append((center + radius * math.cos(angle), center + radius * math.sin(angle) + big * 0.04))
    ImageDraw.Draw(shape).polygon(points, fill=255)
    shape = shape.resize((side, side), Image.LANCZOS)
    row = Image.new("RGBA", (side * STARS, side), (0, 0, 0, 0))
    for index in range(STARS):
        lit = max(0, min(STAR_PARTS, parts - index * STAR_PARTS)) / STAR_PARTS
        star = Image.new("RGBA", (side, side), _DARK_STAR + (255,))
        if lit:
            star.paste(GOLD + (255,), (0, 0, round(side * lit), side))
        star.putalpha(shape)
        row.alpha_composite(star, (index * side, 0))
    return row


def clear_caches() -> None:
    """Drop every kept picture (tests, or after replacing artwork)."""
    artwork.cache_clear()
    star_row.cache_clear()


# ------------------------------------------------------------------- drawing


def draw_artwork(card: Card, path: Path, x: float, y: float, width: float, height: float) -> None:
    """A picture on the card, or a quiet tile with a question mark when there is none."""
    picture = artwork(str(path), px(width), px(height))
    if picture is not None:
        card.image.paste(picture, (px(x), px(y)), picture)
        return
    card.box(x, y, width, height, TRACK, radius=min(4, height / 5))
    size = 14 if height > 60 else 10
    card.text(x + width / 2, y + height / 2, "?", get_font(size, 600), MUTED, anchor="mm")


def draw_stars(card: Card, parts: int, x: float, y: float, width: float) -> None:
    row = star_row(parts, px(width))
    if row is not None:
        card.image.paste(row, (px(x), px(y)), row)


def draw_gear(card: Card, item: HeroGear, x: float, y: float, size: float, assets: AssetDirs) -> None:
    """A piece of hero gear in a frame of its quality's color."""
    color = item.quality_color
    card.box(x, y, size, size, mix(color, BACKGROUND, 0.42), radius=4, outline=color, outline_width=1)
    inner = size - 3
    picture = artwork(str(assets.hero_gear / f"{item.item_id}.png"), px(inner), px(inner))
    if picture is not None:
        card.image.paste(picture, (px(x + 1.5), px(y + 1.5)), picture)
    else:
        card.text(x + size / 2, y + size / 2, "?", get_font(10, 600), TEXT, anchor="mm")


def draw_empty_slot(card: Card, x: float, y: float, size: float) -> None:
    """The place of an item the hero does not wear."""
    card.frame(x, y, size, size, mix(MUTED, BACKGROUND, 0.3), radius=4, thickness=0.6)


def gear_level_color(item: HeroGear) -> Paint:
    return RED_TEXT if item.is_red else TEXT
