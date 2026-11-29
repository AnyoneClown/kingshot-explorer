"""PNG cards for ``/scout``: a kingdom's top Mystic Trial players with their Arena lineups.

Each player is one block: a line with rank, alliance tag and name, Town Center level,
power and trial stages, and under it the five heroes of the Arena defense. A hero is a
portrait (level, stars), the exclusive weapon and up to four pieces of hero gear, each
with its levels. A report is cut into pictures of at most ``PLAYERS_PER_CARD`` players,
so every picture stays close to square and readable when opened in Discord.

Governor gear is not drawn: the Data API serves it only on a ``full`` profile read,
which its author marks as getting the serving game account banned.

CPU-bound and synchronous: callers on the event loop go through ``asyncio.to_thread``.
"""

from __future__ import annotations

import functools
import logging
import math
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from PIL import Image, ImageDraw

from services.card_drawing import (
    BACKGROUND,
    BLUE,
    CARD_WIDTH,
    HEADER_HEIGHT,
    INK,
    MUTED,
    PADDING,
    PODIUM,
    RENDER_LOCK,
    TEXT,
    TRACK,
    Card,
    Color,
    can_draw,
    ellipsize,
    get_font,
    mix,
    px,
)
from services.card_theme import THEME
from services.player_card_renderer import AssetDirs, format_general_gear_level
from services.text_utils import positive_int

logger = logging.getLogger(__name__)

MAX_SCOUT_PLAYERS = 10
DEFAULT_SCOUT_PLAYERS = 5
PLAYERS_PER_CARD = 5
MAX_HEROES = 5
MAX_HERO_GEAR = 4
MISSING = "–"
UNSUPPORTED_NAME = "name in an unsupported script"

COLUMNS_HEIGHT = 16
HEAD_HEIGHT = 22
LINEUP_HEIGHT = 38
NOTE_HEIGHT = 13
BLOCK_BOTTOM = 8

# A hero cell: portrait, exclusive weapon, a 2x2 grid of hero gear.
HERO_GAP = 5.0
PORTRAIT_HEIGHT = float(LINEUP_HEIGHT)
PORTRAIT_WIDTH = PORTRAIT_HEIGHT * 137 / 241
PART_GAP = 2.4
ICON_GAP = 1.2
HERO_WIDTH = (CARD_WIDTH - 2 * PADDING - (MAX_HEROES - 1) * HERO_GAP) / MAX_HEROES
ICON_SIZE = (HERO_WIDTH - PORTRAIT_WIDTH - 2 * PART_GAP - ICON_GAP) / 3
PANEL_BLEED = 1.6
PANEL: Color = mix(TEXT, BACKGROUND, 0.07)

STAR_PARTS = 6
STARS = 5
# Stars and the exclusive weapon's frame are gold in every theme: they are the game's
# own marks, not a value of the card's palette.
GOLD: Color = (255, 214, 102)
WEAPON_BADGE: tuple[tuple[int, int, int, int], tuple[int, int, int, int]] = ((88, 53, 15, 235), (255, 237, 176, 255))

Rgba = tuple[int, int, int, int]


@dataclass(frozen=True)
class ScoutGear:
    """One piece of hero gear: its artwork id, enhancement level and mastery level."""

    item_id: int
    level: int = 0
    mastery: int = 0


@dataclass(frozen=True)
class ScoutHero:
    """One hero of an Arena lineup. ``stars`` counts star parts: six to a star, 30 at most."""

    hero_id: int
    level: int = 0
    stars: int = 0
    weapon_id: Optional[int] = None
    weapon_level: int = 0
    gear: tuple[ScoutGear, ...] = ()


@dataclass(frozen=True)
class ScoutPlayer:
    """One player of a scout report. Columns without data are printed as ``–``.

    ``heroes`` is None when the lineup could not be loaded and empty when the player
    has no Arena defense.
    """

    name: str
    rank: Optional[int] = None
    tag: str = ""
    town_center: str = ""
    power: str = ""
    score: str = ""
    heroes: Optional[tuple[ScoutHero, ...]] = None

    @property
    def label(self) -> str:
        return f"[{self.tag}] {self.name}" if self.tag else self.name


# ------------------------------------------------------------------- parsing


def _level(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _order(value: Any, fallback: int = 999) -> int:
    return positive_int(value) or fallback


def lineup_from_arena(heroes: Any) -> Optional[tuple[ScoutHero, ...]]:
    """The Arena ``heroes[]`` list of the Data API as a lineup; None when it is not a list.

    A hero that sits in the training camp reports ``lv`` 1 and its real level in
    ``training_lev``, so the higher of the two is the hero's level.
    """
    if not isinstance(heroes, list):
        return None
    lineup = []
    ordered = sorted(
        (hero for hero in heroes if isinstance(hero, dict)),
        key=lambda hero: (_order(hero.get("slot") or hero.get("pos")), _order(hero.get("id"), 0)),
    )
    for hero in ordered:
        hero_id = positive_int(hero.get("id"))
        if hero_id is None:
            continue
        equipment = hero.get("equipment") if isinstance(hero.get("equipment"), list) else []
        gear = tuple(
            ScoutGear(positive_int(item.get("eid")) or 0, _level(item.get("slv")), _level(item.get("rlv")))
            for item in sorted(
                (item for item in equipment if isinstance(item, dict) and positive_int(item.get("eid"))),
                key=lambda item: (_order(item.get("sid")), _order(item.get("eid"), 0)),
            )
        )
        lineup.append(
            ScoutHero(
                hero_id=hero_id,
                level=max(_level(hero.get("lv")), _level(hero.get("training_lev"))),
                stars=min(STARS * STAR_PARTS, _level(hero.get("star"))),
                weapon_id=positive_int(hero.get("exclusive_equip")),
                weapon_level=_level(hero.get("exclusive_equip_lv")),
                gear=gear[:MAX_HERO_GEAR],
            )
        )
    return tuple(lineup[:MAX_HEROES])


def split_players(players: Sequence[ScoutPlayer]) -> list[list[ScoutPlayer]]:
    """Cut a report into pictures of even size: ten players are 5 + 5, seven are 4 + 3."""
    shown = list(players[:MAX_SCOUT_PLAYERS])
    if not shown:
        return []
    cards = math.ceil(len(shown) / PLAYERS_PER_CARD)
    size = math.ceil(len(shown) / cards)
    return [shown[start : start + size] for start in range(0, len(shown), size)]


def card_filename(index: int) -> str:
    return f"scout_{index + 1}.png"


# ------------------------------------------------------------------- artwork


@functools.lru_cache(maxsize=512)
def _artwork(path: str, width: int, height: int) -> Optional[Image.Image]:
    """A bundled picture scaled to exactly ``width`` x ``height``; None when it is missing."""
    try:
        with Image.open(path) as source:
            return source.convert("RGBA").resize((width, height), Image.LANCZOS)
    except FileNotFoundError:
        logger.debug("Scout card artwork missing: %s", path)
        return None
    except Exception:
        logger.warning("Scout card artwork unreadable: %s", path, exc_info=True)
        return None


def _placeholder(width: int, height: int) -> Image.Image:
    """A dim tile with a question mark: a hero or an item the bot has no artwork for."""
    tile = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(tile)
    draw.rounded_rectangle((0, 0, width - 1, height - 1), radius=px(2), fill=TRACK + (255,))
    draw.text((width / 2, height / 2), "?", font=get_font(9, 600), fill=MUTED + (255,), anchor="mm")
    return tile


def _badge(tile: Image.Image, text: str, colors: tuple[Rgba, Rgba], *, corner: str, size: float = 5.6) -> None:
    """A small label in a corner of ``tile``: ``tl``, ``bl`` or ``br``."""
    background, foreground = colors
    font = get_font(size, 700)
    pad_x, pad_y = px(1.1), px(0.5)
    width = round(font.getlength(text)) + 2 * pad_x
    height = round(px(size) * 0.78) + 2 * pad_y
    left = tile.width - width if corner[1] == "r" else 0
    top = tile.height - height if corner[0] == "b" else 0
    label = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(label)
    draw.rounded_rectangle((0, 0, width - 1, height - 1), radius=px(1.2), fill=background)
    draw.text((width / 2, height / 2), text, font=font, fill=foreground, anchor="mm")
    tile.alpha_composite(label, (max(0, left), max(0, top)))


@functools.lru_cache(maxsize=64)
def _stars(parts: int, width: int) -> Optional[Image.Image]:
    """Five stars with ``parts`` of their 30 parts lit, ``width`` pixels wide."""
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
        star = Image.new("RGBA", (side, side), (70, 78, 84, 255))
        if lit:
            star.paste(GOLD + (255,), (0, 0, round(side * lit), side))
        star.putalpha(shape)
        row.alpha_composite(star, (index * side, 0))
    return row


@functools.lru_cache(maxsize=256)
def _portrait(path: str, level: int, stars: int) -> Image.Image:
    width, height = px(PORTRAIT_WIDTH), px(PORTRAIT_HEIGHT)
    art = _artwork(path, width, height)
    tile = art.copy() if art is not None else _placeholder(width, height)
    star_row = _stars(stars, width - px(1.2))
    if star_row is not None:
        band_height = star_row.height + px(1.2)
        band = Image.new("RGBA", (width, band_height), (8, 12, 14, 205))
        tile.alpha_composite(band, (0, height - band_height))
        tile.alpha_composite(star_row, ((width - star_row.width) // 2, height - band_height + px(0.6)))
    if level > 0:
        _badge(tile, str(level), THEME.hero_level_badge, corner="tl", size=6.2)
    return tile


@functools.lru_cache(maxsize=256)
def _weapon(path: str, level: int) -> Image.Image:
    size = px(ICON_SIZE)
    art = _artwork(path, size, size)
    tile = art.copy() if art is not None else _placeholder(size, size)
    ImageDraw.Draw(tile).rounded_rectangle(
        (0, 0, size - 1, size - 1), radius=px(1.6), outline=GOLD + (235,), width=max(1, px(0.7))
    )
    if level > 0:
        _badge(tile, str(level), WEAPON_BADGE, corner="br")
    return tile


@functools.lru_cache(maxsize=1024)
def _gear(path: str, level: int, mastery: int) -> Image.Image:
    size = px(ICON_SIZE)
    art = _artwork(path, size, size)
    tile = art.copy() if art is not None else _placeholder(size, size)
    text, background, foreground = format_general_gear_level(level)
    _badge(tile, text, (background, foreground), corner="tl")
    if mastery > 0:
        _badge(tile, str(mastery), THEME.mystery_level_badge, corner="br")
    return tile


def _empty_slot() -> Image.Image:
    size = px(ICON_SIZE)
    tile = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(tile).rounded_rectangle(
        (0, 0, size - 1, size - 1), radius=px(1.6), outline=mix(MUTED, BACKGROUND, 0.35) + (255,), width=max(1, px(0.4))
    )
    return tile


def clear_caches() -> None:
    """Drop every cached picture (tests, or after replacing artwork)."""
    for cached in (_artwork, _stars, _portrait, _weapon, _gear):
        cached.cache_clear()


# ------------------------------------------------------------------- drawing


def _block_height(player: ScoutPlayer) -> float:
    return HEAD_HEIGHT + (LINEUP_HEIGHT if player.heroes else NOTE_HEIGHT) + BLOCK_BOTTOM


def _draw_hero(card: Card, left: float, top: float, hero: ScoutHero, assets: AssetDirs) -> None:
    def paste(tile: Image.Image, x: float, y: float) -> None:
        card.image.paste(tile, (px(x), px(y)), tile)

    # A faint panel holds a hero and its items together.
    card.bar(left - PANEL_BLEED, top - PANEL_BLEED, HERO_WIDTH + 2 * PANEL_BLEED, LINEUP_HEIGHT + 2 * PANEL_BLEED, PANEL, radius=3)
    paste(_portrait(str(assets.heroes / f"{hero.hero_id}.png"), hero.level, hero.stars), left, top)
    rows_height = 2 * ICON_SIZE + ICON_GAP
    rows_top = top + (LINEUP_HEIGHT - rows_height) / 2
    weapon_left = left + PORTRAIT_WIDTH + PART_GAP
    weapon_top = top + (LINEUP_HEIGHT - ICON_SIZE) / 2
    if hero.weapon_id:
        paste(_weapon(str(assets.hero_gear / f"{hero.weapon_id}.png"), hero.weapon_level), weapon_left, weapon_top)
    else:
        paste(_empty_slot(), weapon_left, weapon_top)
    gear_left = weapon_left + ICON_SIZE + PART_GAP
    for index in range(MAX_HERO_GEAR):
        x = gear_left + (index % 2) * (ICON_SIZE + ICON_GAP)
        y = rows_top + (index // 2) * (ICON_SIZE + ICON_GAP)
        if index < len(hero.gear):
            item = hero.gear[index]
            paste(_gear(str(assets.hero_gear / f"{item.item_id}.png"), item.level, item.mastery), x, y)
        else:
            paste(_empty_slot(), x, y)


def render_scout_card(
    title: str,
    players: Sequence[ScoutPlayer],
    *,
    note: str = "",
    count: Optional[int | str] = None,
    accent: Color = BLUE,
    assets: Optional[AssetDirs] = None,
) -> bytes:
    """One picture of a scout report: a block per player, at most ``PLAYERS_PER_CARD``.

    ``count`` is what the header pill shows, such as ``6–10`` on the second picture.
    """
    assets = assets or AssetDirs()
    shown = list(players[:PLAYERS_PER_CARD])
    # Right edges of the three number columns.
    town_center_right = PADDING + 262
    power_right = PADDING + 340
    score_right = CARD_WIDTH - PADDING
    with RENDER_LOCK:
        card = Card(HEADER_HEIGHT + COLUMNS_HEIGHT + sum(_block_height(player) for player in shown) + 2)
        card.header(0, title, accent, count=len(shown) if count is None else count, note=note)
        column_font = get_font(8.5, 500)
        columns_middle = HEADER_HEIGHT + COLUMNS_HEIGHT / 2 + 2
        name_left = PADDING + 26
        card.text(name_left, columns_middle, "Player · Arena defense", column_font, MUTED, anchor="lm")
        card.text(town_center_right, columns_middle, "Town Center", column_font, MUTED, anchor="rm")
        card.text(power_right, columns_middle, "Power", column_font, MUTED, anchor="rm")
        card.text(score_right, columns_middle, "Trial stages", column_font, MUTED, anchor="rm")
        name_font, value_font, rank_font = get_font(11, 500), get_font(11, 600), get_font(9.5, 700)
        note_font = get_font(8.5, 400)
        top = float(HEADER_HEIGHT + COLUMNS_HEIGHT)
        for index, player in enumerate(shown):
            if index:
                card.line(PADDING, top, CARD_WIDTH - PADDING, top)
            middle = top + HEAD_HEIGHT / 2 + 1
            rank = player.rank if player.rank is not None else index + 1
            color = PODIUM.get(rank)
            if color is not None:
                card.bar(PADDING, middle - 8, 18, 16, color, radius=4)
                card.text(PADDING + 9, middle, str(rank), rank_font, INK, anchor="mm")
            else:
                card.text(PADDING + 9, middle, str(rank), rank_font, MUTED, anchor="mm")
            name_width = town_center_right - 62 - name_left
            if can_draw(player.name, name_font):
                card.text(name_left, middle, ellipsize(player.label, name_font, px(name_width)), name_font, TEXT, anchor="lm")
            else:
                unnamed = f"[{player.tag}] {UNSUPPORTED_NAME}" if player.tag else UNSUPPORTED_NAME
                card.text(name_left, middle, ellipsize(unnamed, name_font, px(name_width)), name_font, MUTED, anchor="lm")
            for right, value in (
                (town_center_right, player.town_center),
                (power_right, player.power),
                (score_right, player.score),
            ):
                card.text(right, middle, value or MISSING, value_font, TEXT if value else MUTED, anchor="rm")
            body_top = top + HEAD_HEIGHT
            if player.heroes:
                for slot, hero in enumerate(player.heroes[:MAX_HEROES]):
                    _draw_hero(card, PADDING + slot * (HERO_WIDTH + HERO_GAP), body_top, hero, assets)
            else:
                message = "Arena lineup could not be loaded" if player.heroes is None else "No Arena defense set"
                card.text(name_left, body_top + NOTE_HEIGHT / 2 - 1, message, note_font, MUTED, anchor="lm")
            top += _block_height(player)
        return card.png()

