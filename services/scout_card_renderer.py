"""PNG cards for ``/scout``: a kingdom's top Mystic Trial players with their five heroes.

Each player is one block: a line with rank, alliance tag and name, Town Center level, power
and trial stages, and under it the five heroes as they were last stored. A hero is a
portrait with its stars, the exclusive weapon with its level and up to four pieces of hero
gear with theirs (``card_heroes``). A hero's own level and the mastery of its gear are on
``/player``: here they would only make everything smaller.

A report is cut into pictures of at most ``PLAYERS_PER_CARD`` players, so that the numbers
read on a phone. They stand under each other in one message, so only the first has the
header and the lights.

Governor gear is not drawn: only some profiles have it, and hardly any item of it has a
picture (``player_card_renderer``).

CPU-bound and synchronous: callers on the event loop go through ``asyncio.to_thread``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any
from collections.abc import Sequence

from services.card_drawing import (
    BACKGROUND,
    BLUE,
    CARD_WIDTH,
    HEADER_HEIGHT,
    MUTED,
    NOTE_TEXT_SIZE,
    PADDING,
    RENDER_LOCK,
    TEXT,
    Card,
    Paint,
    can_draw,
    ellipsize,
    get_font,
    mix,
    px,
)
from services.card_heroes import (
    GOLD,
    MAX_HERO_GEAR,
    PORTRAIT_RATIO,
    AssetDirs,
    Hero,
    draw_artwork,
    draw_empty_slot,
    draw_gear,
    draw_stars,
    gear_level_color,
    read_heroes,
)

MAX_SCOUT_PLAYERS = 10
DEFAULT_SCOUT_PLAYERS = 5
PLAYERS_PER_CARD = 3
MAX_HEROES = 5
UNSUPPORTED_NAME = "name in an unsupported script"

HEAD_HEIGHT = 24.0
NOTE_HEIGHT = 14.0
BLOCK_BOTTOM = 9.0
EDGE = 4.0

# A hero cell: portrait, stars and weapon beside it, four pieces of gear under them.
HERO_GAP = 5.0
HERO_WIDTH = (CARD_WIDTH - 2 * PADDING - (MAX_HEROES - 1) * HERO_GAP) / MAX_HEROES
HERO_HEIGHT = 76.0
PORTRAIT_HEIGHT = 41.0
WEAPON_SIZE = 22.0
GEAR_SIZE = 18.0
GEAR_CELL = (HERO_WIDTH - 4) / MAX_HERO_GEAR


@dataclass(frozen=True)
class ScoutPlayer:
    """One player of a scout report. What is not known (an empty text) is left out.

    ``heroes`` is None when the profile could not be loaded and empty when the player's
    heroes have not been collected yet.
    """

    name: str
    rank: int | None = None
    tag: str = ""
    town_center: str = ""
    power: str = ""
    score: str = ""
    heroes: tuple[Hero, ...] | None = None

    @property
    def label(self) -> str:
        return f"[{self.tag}] {self.name}" if self.tag else self.name


def lineup_from_heroes(heroes: Any) -> tuple[Hero, ...] | None:
    """The first five ``heroes`` of a profile's ``hero_gear``; None when it is not a list."""
    lineup = read_heroes(heroes)
    return None if lineup is None else lineup[:MAX_HEROES]


def split_players(players: Sequence[ScoutPlayer]) -> list[list[ScoutPlayer]]:
    """Cut a report into pictures of even size: five players are 3 + 2, ten are 3 + 3 + 2 + 2."""
    shown = list(players[:MAX_SCOUT_PLAYERS])
    if not shown:
        return []
    cards = math.ceil(len(shown) / PLAYERS_PER_CARD)
    size, longer = divmod(len(shown), cards)
    chunks, start = [], 0
    for index in range(cards):
        end = start + size + (index < longer)
        chunks.append(shown[start:end])
        start = end
    return chunks


def card_filename(index: int) -> str:
    return f"scout_{index + 1}.png"


# ------------------------------------------------------------------- drawing


def _block_height(player: ScoutPlayer) -> float:
    return HEAD_HEIGHT + (HERO_HEIGHT if player.heroes else NOTE_HEIGHT) + BLOCK_BOTTOM


def _draw_hero(card: Card, hero: Hero, left: float, top: float, assets: AssetDirs) -> None:
    right = left + HERO_WIDTH
    # A faint panel holds a hero and its items together.
    card.box(left, top, HERO_WIDTH, HERO_HEIGHT, mix(TEXT, BACKGROUND, 0.07), radius=3)
    draw_artwork(
        card, assets.heroes / f"{hero.hero_id}.png", left + 2, top + 1, PORTRAIT_HEIGHT * PORTRAIT_RATIO, PORTRAIT_HEIGHT
    )
    draw_stars(card, hero.stars, right - 46, top + 4, 42)
    if hero.weapon_id:
        draw_artwork(card, assets.hero_gear / f"{hero.weapon_id}.png", right - 48, top + 16, WEAPON_SIZE, WEAPON_SIZE)
        if hero.weapon_level:
            card.text(right - 5, top + 28, str(hero.weapon_level), get_font(13, 700), GOLD, anchor="rm")
    else:
        draw_empty_slot(card, right - 48, top + 16, WEAPON_SIZE)
    font = get_font(NOTE_TEXT_SIZE, 600)
    for index in range(MAX_HERO_GEAR):
        cell = left + 2 + index * GEAR_CELL
        if index >= len(hero.gear):
            draw_empty_slot(card, cell + (GEAR_CELL - GEAR_SIZE) / 2, top + 44, GEAR_SIZE)
            continue
        item = hero.gear[index]
        draw_gear(card, item, cell + (GEAR_CELL - GEAR_SIZE) / 2, top + 44, GEAR_SIZE, assets)
        card.text(cell + GEAR_CELL / 2, top + 69.5, str(item.shown_level), font, gear_level_color(item), anchor="mm")


def _draw_head(card: Card, player: ScoutPlayer, rank: int, top: float) -> None:
    """The line over the heroes: rank and name on the left, the numbers on the right."""
    middle = top + 13
    card.rank(PADDING, middle, rank, get_font(10, 700), height=16)
    right = float(CARD_WIDTH - PADDING)
    unit_font, value_font = get_font(NOTE_TEXT_SIZE, 400), get_font(11.5, 700)
    # A Truegold level ("TG5") says what it is, a plain one ("28", "30-2") is only a number.
    level_unit = "" if player.town_center.startswith("TG") else "Town Center"
    for value, unit in ((player.score, "stages"), (player.power, "power"), (player.town_center, level_unit)):
        if not value:
            continue
        if unit:
            right -= card.text(right, middle, unit, unit_font, MUTED, anchor="rm") + 4
        right -= card.text(right, middle, value, value_font, TEXT, anchor="rm") + 11
    left, font = PADDING + 26, get_font(12.5, 600)
    if can_draw(player.name, font):
        label, color = player.label, TEXT
    else:
        label, color = f"[{player.tag}] {UNSUPPORTED_NAME}" if player.tag else UNSUPPORTED_NAME, MUTED
    card.text(left, middle, ellipsize(label, font, px(right - left)), font, color, anchor="lm")


def _render(
    players: Sequence[ScoutPlayer], first_rank: int, header: tuple[str, Paint, str] | None, assets: AssetDirs
) -> bytes:
    """One picture. ``header`` is its title, color and note; None for one that follows another."""
    top = EDGE if header is None else HEADER_HEIGHT + EDGE
    with RENDER_LOCK:
        card = Card(top + sum(_block_height(player) for player in players), decorated=header is not None)
        if header is not None:
            title, accent, note = header
            card.header(0, title, accent, note=note)
        for index, player in enumerate(players):
            if index:
                card.line(PADDING, top, CARD_WIDTH - PADDING, top)
            _draw_head(card, player, first_rank + index if player.rank is None else player.rank, top)
            body = top + HEAD_HEIGHT + 1
            for slot, hero in enumerate((player.heroes or ())[:MAX_HEROES]):
                _draw_hero(card, hero, PADDING + slot * (HERO_WIDTH + HERO_GAP), body, assets)
            if not player.heroes:
                message = "The heroes could not be loaded" if player.heroes is None else "Heroes not collected yet"
                card.text(PADDING + 26, body + NOTE_HEIGHT / 2, message, get_font(11, 400), MUTED, anchor="lm")
            top += _block_height(player)
        return card.png()


def render_scout_cards(
    title: str,
    players: Sequence[ScoutPlayer],
    *,
    note: str = "",
    count: int | str | None = None,
    accent: Paint = BLUE,
    assets: AssetDirs | None = None,
) -> list[bytes]:
    """The pictures of a whole report, in order: at most ``MAX_SCOUT_PLAYERS`` players.

    ``count`` is accepted but not drawn: the ranks say which players a picture has.
    """
    pictures: list[bytes] = []
    first_rank = 1
    for chunk in split_players(players):
        header = None if pictures else (title, accent, note)
        pictures.append(_render(chunk, first_rank, header, assets or AssetDirs()))
        first_rank += len(chunk)
    return pictures


def render_scout_card(
    title: str,
    players: Sequence[ScoutPlayer],
    *,
    note: str = "",
    count: int | str | None = None,
    accent: Paint = BLUE,
    assets: AssetDirs | None = None,
) -> bytes:
    """One picture with a header of its own, of the first ``PLAYERS_PER_CARD`` players.

    For several pictures in one message use ``render_scout_cards``.
    """
    return _render(players[:PLAYERS_PER_CARD], 1, (title, accent, note), assets or AssetDirs())
