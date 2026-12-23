"""A player's five heroes: read from a profile, and drawn the same way on both cards that show them.

``/player`` (``player_card_renderer``) and ``/scout`` (``scout_card_renderer``) print the
same five heroes, one large and one small, so what a hero is and how its portrait, stars
and levels look is decided here.

- A number is printed only when it says something: the hero's level is left out at the
  maximum, where nearly every hero of a strong player is, and when it is not known.
- Hero gear past +100 starts again from +1 in red, as the game shows it.
- Artwork is read from ``images/`` once per process. A hero or an item the bot has no
  picture for gets a tile with a question mark, so the lineup stays complete.
"""

from __future__ import annotations

import functools
import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from services.card_drawing import (
    BACKGROUND,
    CARD_WIDTH,
    MIN_TEXT_SIZE,
    MUTED,
    NOTE_SIZE,
    PADDING,
    RED,
    ROOT_DIR,
    SCALE,
    TEXT,
    Card,
    Color,
    get_font,
    mix,
    px,
)
from services.text_utils import positive_int

logger = logging.getLogger(__name__)

IMAGES_DIR = ROOT_DIR / "images"

MAX_HEROES = 5
GEAR_SLOTS = 4
MAX_HERO_LEVEL = 80
# Enhancement goes to +100 and then starts again, in red.
GEAR_STAGE = 100
STARS = 5
STAR_PARTS = 6

# Five columns across a card; the numbers of two heroes stay further apart than those of one.
HERO_GAP = 8.0
HERO_WIDTH = (CARD_WIDTH - 2 * PADDING - (MAX_HEROES - 1) * HERO_GAP) / MAX_HEROES
# Where the head starts and where the chin is in the artwork, which is 241 pixels tall. A
# portrait starts at the head; one too short to reach the chin from there starts lower,
# because the face is what a hero is known by.
_ART_HEIGHT = 241
_HEAD_TOP = 16
_CHIN = 115

# The game's own mark for stars and exclusive weapons, the same in every theme.
GOLD: Color = (255, 214, 102)
_UNLIT: Color = mix(MUTED, BACKGROUND, 0.35)
TILE: Color = mix(TEXT, BACKGROUND, 0.07)


@dataclass(frozen=True)
class AssetDirs:
    """Where the static artwork lives. Override in tests."""

    heroes: Path = IMAGES_DIR / "heroes"
    hero_gear: Path = IMAGES_DIR / "exclusive_weapons"
    governor_gear: Path = IMAGES_DIR / "gear"
    charms: Path = IMAGES_DIR / "charms"


@dataclass(frozen=True)
class HeroGear:
    """One piece of hero gear: its artwork id, enhancement level and mastery level."""

    item_id: int
    level: int = 0
    mastery: int = 0


@dataclass(frozen=True)
class Hero:
    """One hero of a lineup. ``stars`` counts star parts: six to a star, 30 at most.

    ``gear`` has a place for each of the four slots, None where nothing is worn, and is
    empty when the hero wears nothing at all.
    """

    hero_id: int
    level: int = 0
    stars: int = 0
    weapon_id: int | None = None
    weapon_level: int = 0
    gear: tuple[HeroGear | None, ...] = ()


# ------------------------------------------------------------------- parsing


def _level(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _order(value: Any, fallback: int = 999) -> int:
    return positive_int(value) or fallback


def _worn(equipment: Any) -> tuple[HeroGear | None, ...]:
    """The four slots of a hero's gear, by the slot number (``sid``) each piece came with."""
    if not isinstance(equipment, list):
        return ()
    pieces = sorted(
        (item for item in equipment if isinstance(item, dict) and positive_int(item.get("eid"))),
        key=lambda item: (_order(item.get("sid")), _order(item.get("eid"), 0)),
    )
    slots: list[HeroGear | None] = [None] * GEAR_SLOTS
    for item in pieces[:GEAR_SLOTS]:
        place = _order(item.get("sid")) - 1
        if place >= GEAR_SLOTS or slots[place] is not None:
            place = slots.index(None)
        slots[place] = HeroGear(positive_int(item.get("eid")) or 0, _level(item.get("slv")), _level(item.get("rlv")))
    return tuple(slots) if pieces else ()


def _hero_level(hero: dict[str, Any]) -> int:
    """A hero that sits in the training camp has ``lv`` 1 and its real level in ``training_lev``.

    Snapshots of before the API read ``training_lev`` have the 1 alone: such a level is not
    known, which is 0 here.
    """
    level = max(_level(hero.get("lv")), _level(hero.get("training_lev")))
    return 0 if level == 1 and hero.get("training_lev") is None else level


def lineup_from_heroes(heroes: Any) -> tuple[Hero, ...] | None:
    """The ``heroes`` list of a profile's ``hero_gear`` as a lineup; None when it is not a list."""
    if not isinstance(heroes, list):
        return None
    ordered = sorted(
        (hero for hero in heroes if isinstance(hero, dict) and positive_int(hero.get("id"))),
        key=lambda hero: (_order(hero.get("slot") or hero.get("pos")), _order(hero.get("id"), 0)),
    )
    return tuple(
        Hero(
            hero_id=positive_int(hero.get("id")) or 0,
            level=_hero_level(hero),
            stars=min(STARS * STAR_PARTS, _level(hero.get("star"))),
            weapon_id=positive_int(hero.get("exclusive_equip")),
            weapon_level=_level(hero.get("exclusive_equip_lv")),
            gear=_worn(hero.get("equipment")),
        )
        for hero in ordered[:MAX_HEROES]
    )


def gear_level(level: int) -> tuple[str, Color]:
    """An enhancement level and its color: ``+45``, and +179 as a red ``+79``."""
    return (f"+{level - GEAR_STAGE}", RED) if level > GEAR_STAGE else (f"+{level}", TEXT)


# ------------------------------------------------------------------- artwork


def _question_mark(width: int, height: int) -> Image.Image:
    """A dim tile for a hero or an item the bot has no artwork for."""
    tile = Image.new("RGBA", (width, height), TILE + (255,))
    font = get_font(max(MIN_TEXT_SIZE, 18), 600)
    ImageDraw.Draw(tile).text((width / 2, height / 2), "?", font=font, fill=MUTED + (255,), anchor="mm")
    return tile


@functools.lru_cache(maxsize=512)
def _source(path: str) -> Image.Image | None:
    """A bundled picture as it is on disk; None when it is missing or cannot be read."""
    try:
        with Image.open(path) as source:
            return source.convert("RGBA")
    except FileNotFoundError:
        logger.warning("Card artwork missing: %s", path)
    except Exception:
        logger.warning("Card artwork unreadable: %s", path, exc_info=True)
    return None


@functools.lru_cache(maxsize=1024)
def item_art(path: str, size: int) -> Image.Image | None:
    """An item's picture fitted into ``size`` pixels each way; None when there is none."""
    source = _source(path)
    if source is None:
        return None
    ratio = size / max(source.size)
    return source.resize((max(1, round(source.width * ratio)), max(1, round(source.height * ratio))), Image.LANCZOS)


def item_tile(path: str, size: int) -> Image.Image:
    """An item's picture, or the question mark."""
    return item_art(path, size) or _question_mark(size, size)


@functools.lru_cache(maxsize=256)
def _portrait(path: str, width: int, height: int) -> Image.Image:
    """The hero from the head down, cut to ``width`` x ``height`` pixels."""
    source = _source(path)
    if source is None:
        return _question_mark(width, height)
    rows = min(source.height, round(source.width * height / width))
    unit = source.height / _ART_HEIGHT
    top = min(max(round(_HEAD_TOP * unit), round(_CHIN * unit) - rows), source.height - rows)
    tile = Image.new("RGBA", (width, height), TILE + (255,))
    art = source.crop((0, top, source.width, top + rows)).resize((width, height), Image.LANCZOS)
    tile.alpha_composite(art)
    return tile


@functools.lru_cache(maxsize=64)
def _star_row(parts: int, side: int) -> Image.Image:
    """Five stars of ``side`` pixels with ``parts`` of their 30 parts lit, from the left."""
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
        star = Image.new("RGBA", (side, side), _UNLIT + (255,))
        if lit:
            star.paste(GOLD + (255,), (0, 0, round(side * lit), side))
        star.putalpha(shape)
        row.alpha_composite(star, (index * side, 0))
    return row


def clear_caches() -> None:
    """Drop every cached picture (tests, or after replacing artwork)."""
    for cached in (_source, item_art, _portrait, _star_row):
        cached.cache_clear()


# ------------------------------------------------------------------- drawing


def draw_portrait(card: Card, left: float, top: float, height: float, hero: Hero, assets: AssetDirs) -> None:
    """A hero's portrait in its column, with the level on it when it is not the maximum."""
    art = _portrait(str(assets.heroes / f"{hero.hero_id}.png"), px(HERO_WIDTH), px(height))
    card.image.paste(art, (px(left), px(top)))
    if hero.level > 0 and hero.level != MAX_HERO_LEVEL:
        font = get_font(NOTE_SIZE, 600)
        label = f"Lv {hero.level}"
        # In the corner over the hair: a short portrait is all face below it.
        card.bar(left, top, font.getlength(label) / SCALE + 6, 14, BACKGROUND, radius=0)
        card.text(left + 1, top + 6, label, font, TEXT, anchor="lm")


def draw_stars(card: Card, left: float, top: float, side: float, hero: Hero) -> None:
    row = _star_row(hero.stars, px(side))
    card.image.paste(row, (px(left), px(top)), row)
