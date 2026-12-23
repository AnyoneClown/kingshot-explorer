"""PNG cards for ``/scout``: a kingdom's top Mystic Trial players with their Arena lineups.

Each player is one block: a line with the rank, the alliance tag and name, the Town Center
level, the Trial stages and the power, and under it the five heroes of the Arena defense.
A hero is its face, its stars with the level of its exclusive weapon in gold, and the
enhancement level of its four pieces of gear, always in the same places. What the items
are and their mastery levels are left to ``/player``: a phone shows this picture 340
points wide, and twenty-five heroes with pictures of everything they wear cannot be read
there. A report is cut into pictures of at most ``PLAYERS_PER_CARD`` players.

The message around the pictures names the kingdom and explains the numbers, so a picture
has no header.

Governor gear is not drawn: the Data API serves it only on a ``full`` profile read,
which its author marks as getting the serving game account banned.

CPU-bound and synchronous: callers on the event loop go through ``asyncio.to_thread``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from collections.abc import Sequence

from services.card_drawing import (
    CARD_WIDTH,
    MUTED,
    NOTE_SIZE,
    PADDING,
    PODIUM,
    RENDER_LOCK,
    ROW_SIZE,
    TEXT,
    TITLE_SIZE,
    Card,
    get_font,
)
from services.hero_lineup import (
    GEAR_SLOTS,
    GOLD,
    HERO_GAP,
    HERO_WIDTH,
    MAX_HEROES,
    AssetDirs,
    Hero,
    draw_portrait,
    draw_stars,
    gear_level,
)

MAX_SCOUT_PLAYERS = 10
DEFAULT_SCOUT_PLAYERS = 5
PLAYERS_PER_CARD = 3

# A block, from its top: the line about the player, then the lineup or a note without one.
HEAD_HEIGHT = 24.0
PORTRAIT_HEIGHT = 40.0
STAR_SIDE = 9.0
STARS_HEIGHT = 14.0
GEAR_ROW_HEIGHT = 13.0
LINEUP_HEIGHT = PORTRAIT_HEIGHT + STARS_HEIGHT + 2 * GEAR_ROW_HEIGHT
NOTE_HEIGHT = 14.0
BLOCK_BOTTOM = 6.0


@dataclass(frozen=True)
class ScoutPlayer:
    """One player of a scout report. What is not known (an empty string) is left out.

    ``heroes`` is None when the lineup could not be loaded and empty when the player
    has no Arena defense.
    """

    name: str
    rank: int | None = None
    tag: str = ""
    town_center: str = ""
    power: str = ""
    score: str = ""
    heroes: tuple[Hero, ...] | None = None
    # Printed in place of a name no font can draw, such as ``ID 123456789``.
    stand_in: str = ""


def split_players(players: Sequence[ScoutPlayer]) -> list[list[ScoutPlayer]]:
    """Cut a report into pictures of even size: five players are 3 + 2, ten are 3 + 3 + 2 + 2."""
    shown = list(players[:MAX_SCOUT_PLAYERS])
    if not shown:
        return []
    cards = math.ceil(len(shown) / PLAYERS_PER_CARD)
    size, larger = divmod(len(shown), cards)
    chunks, start = [], 0
    for index in range(cards):
        end = start + size + (index < larger)
        chunks.append(shown[start:end])
        start = end
    return chunks


def card_filename(index: int) -> str:
    return f"scout_{index + 1}.png"


# ------------------------------------------------------------------- drawing


def _block_height(player: ScoutPlayer) -> float:
    return HEAD_HEIGHT + (LINEUP_HEIGHT if player.heroes else NOTE_HEIGHT) + BLOCK_BOTTOM


def _facts(player: ScoutPlayer) -> str:
    """``TG8 · 3,024 stages``. A level below Truegold is a bare number, so it is named."""
    level = player.town_center
    if level[:1].isdigit():
        level = f"TC {level}"
    return " · ".join(part for part in (level, f"{player.score} stages" if player.score else "") if part)


def _draw_head(card: Card, top: float, rank: int, player: ScoutPlayer) -> None:
    baseline = top + 17
    card.text(PADDING, baseline, str(rank), get_font(TITLE_SIZE, 700), PODIUM.get(rank, MUTED))
    name_left = PADDING + (14 if rank < 10 else 21)
    right = float(CARD_WIDTH - PADDING)
    if player.power:
        right -= card.text(right, baseline, player.power, get_font(TITLE_SIZE, 700), TEXT, anchor="rs") + 8
    facts = _facts(player)
    if facts:
        right -= card.text(right, baseline, facts, get_font(NOTE_SIZE, 400), MUTED, anchor="rs") + 8
    card.name(
        name_left, baseline, player.name, get_font(TITLE_SIZE, 600), right - name_left, tag=player.tag, stand_in=player.stand_in
    )


def _draw_hero(card: Card, left: float, top: float, hero: Hero, assets: AssetDirs) -> None:
    draw_portrait(card, left, top, PORTRAIT_HEIGHT, hero, assets)
    right = left + HERO_WIDTH
    top += PORTRAIT_HEIGHT
    draw_stars(card, left, top + 4, STAR_SIDE, hero)
    if hero.weapon_id and hero.weapon_level:
        card.text(right, top + 12.5, str(hero.weapon_level), get_font(ROW_SIZE, 700), GOLD, anchor="rs")
    top += STARS_HEIGHT
    font = get_font(12.5, 600)
    for slot in range(GEAR_SLOTS):
        piece = hero.gear[slot] if slot < len(hero.gear) else None
        level, color = gear_level(piece.level) if piece else ("–", MUTED)
        x, anchor = (left, "ls") if slot % 2 == 0 else (right, "rs")
        card.text(x, top + 10.5 + slot // 2 * GEAR_ROW_HEIGHT, level, font, color, anchor=anchor)


def render_scout_card(
    players: Sequence[ScoutPlayer],
    *,
    assets: AssetDirs | None = None,
) -> bytes:
    """One picture of a scout report: a block per player, at most ``PLAYERS_PER_CARD``."""
    assets = assets or AssetDirs()
    shown = list(players[:PLAYERS_PER_CARD])
    with RENDER_LOCK:
        card = Card(max(HEAD_HEIGHT, sum(_block_height(player) for player in shown)))
        top = 0.0
        for index, player in enumerate(shown):
            if index:
                card.line(PADDING, top, CARD_WIDTH - PADDING, top)
            _draw_head(card, top, player.rank if player.rank is not None else index + 1, player)
            body_top = top + HEAD_HEIGHT
            if player.heroes:
                for slot, hero in enumerate(player.heroes[:MAX_HEROES]):
                    _draw_hero(card, PADDING + slot * (HERO_WIDTH + HERO_GAP), body_top, hero, assets)
            else:
                message = "The Arena lineup could not be loaded" if player.heroes is None else "No Arena defense set"
                card.text(PADDING + 14, body_top + 10, message, get_font(NOTE_SIZE, 400), MUTED)
            top += _block_height(player)
        return card.png()
