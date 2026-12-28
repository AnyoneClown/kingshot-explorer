"""PNG card for ``/player``: the player's heroes, and the governor gear when it has pictures.

A hero is a column: portrait with the level, stars, the exclusive weapon and its level, and
up to four pieces of hero gear, each with its enhancement level (red past 100, see
``card_heroes``) and, in blue, its mastery. More than five heroes go on in a second row.

Under them stand the six pieces of governor gear, each with up to three charms and their
levels. That row is drawn only when a worn piece has a picture: the bundled ones end at
level 8, while the profiles have pieces of level 16 and up.

Where the pictures are (``images/``):

- heroes: ``heroes/{hero id}.png`` (50009);
- exclusive weapons and hero gear: ``exclusive_weapons/{id}.png`` (1050024, 1011501);
- governor gear: ``gear/{equipid}.png``. An id is ``slot * 1000 + level``: 1001 to 1008 are
  hats, 6001 to 6008 staves. ``gear/0{slot}.png`` are the silhouettes of empty slots;
- charms: ``charms/{charm id}.png``. An id is ``troop type * 100 + level``: 1xx infantry, 2xx
  cavalry, 3xx archers. The level is read off the artwork, not from an official table.

CPU-bound and synchronous: callers on the event loop go through ``asyncio.to_thread``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from collections.abc import Iterable, Sequence

from services.card_drawing import (
    BACKGROUND,
    BLUE,
    CARD_WIDTH,
    LEVEL_PLATE,
    PADDING,
    RENDER_LOCK,
    SCALE,
    TEXT,
    TRACK,
    Card,
    get_font,
    mix,
    px,
    text_width,
)
from services.card_heroes import (
    GOLD,
    MAX_HERO_GEAR,
    PORTRAIT_RATIO,
    AssetDirs,
    Hero,
    artwork,
    clear_caches,
    draw_artwork,
    draw_empty_slot,
    draw_gear,
    draw_stars,
    gear_level_color,
    read_heroes,
)
from services.card_theme import active_theme
from services.text_utils import positive_int

__all__ = ["AssetDirs", "PlayerCard", "charm_level", "clear_caches", "render_player_card", "worn_gear"]

logger = logging.getLogger(__name__)

HEROES_PER_ROW = 5
# A guard against a broken answer, not a limit anyone reaches: a lineup has five.
MAX_HEROES = 40
# Room for the string of lights: this card has no header. See ``top_margin``.
LIGHTS_TOP = 22.0
BOTTOM = 12.0
HERO_GAP = 6.0
HERO_WIDTH = (CARD_WIDTH - 2 * PADDING - (HEROES_PER_ROW - 1) * HERO_GAP) / HEROES_PER_ROW
PORTRAIT_HEIGHT = 92.0
PORTRAIT_WIDTH = PORTRAIT_HEIGHT * PORTRAIT_RATIO
STARS_WIDTH = 60.0
WEAPON_SIZE = 25.0
WEAPON_ROW = 31.0
GEAR_SIZE = 24.0
GEAR_ROW = 27.0
HERO_HEIGHT = PORTRAIT_HEIGHT + 16 + 30 + MAX_HERO_GEAR * GEAR_ROW + 4

GOVERNOR_SLOTS = 6
GOVERNOR_ICON = 38.0
CHARM_SLOTS = 3
CHARM_ICON = 17.0
CHARM_STEP = 20.0
GOVERNOR_HEIGHT = 74.0
GOVERNOR_GAP = 12.0


@dataclass(frozen=True)
class PlayerCard:
    """Rendered card plus what made it in, so callers can label missing parts."""

    png: bytes | None
    heroes_drawn: int = 0
    gear_drawn: int = 0


@dataclass(frozen=True)
class GovernorItem:
    """One slot of governor gear: the picture's name and the charm ids under it (0: none)."""

    picture: str
    charms: tuple[int, ...]
    worn: bool


def charm_level(charm_id: Any) -> int | None:
    """Charm level inferred from its id (``type * 100 + level``)."""
    value = positive_int(charm_id)
    if value is None or value < 100:
        return None
    level = value % 100
    return level or None


def worn_gear(extras: Any) -> list[dict[str, Any]]:
    """The governor gear in the ``extras`` of a profile's ``hero_gear``, as ``render_player_card``
    takes it: ``{slot, equipid, charms}``. Empty when the profile has none or it is hidden."""
    listed = extras.get("lord_equipment") if isinstance(extras, dict) else None
    if not isinstance(listed, list) or extras.get("lords_equip_show") is False:
        return []
    gear = []
    for item in listed:
        worn = item.get("lords_equipment") if isinstance(item, dict) else None
        if not isinstance(worn, dict):
            continue
        gems = [gem for gem in worn.get("gems") or [] if isinstance(gem, dict)]
        gems.sort(key=lambda gem: positive_int(gem.get("k")) or 0)
        gear.append(
            {"slot": item.get("e_pid"), "equipid": worn.get("equipid"), "charms": [gem.get("v") for gem in gems]}
        )
    return gear


def governor_items(gear: Iterable[Any], assets: AssetDirs) -> list[GovernorItem]:
    """The six slots of governor gear, or nothing when no worn piece has a picture."""
    by_slot: dict[int, dict[str, Any]] = {}
    for item in gear:
        slot = positive_int(item.get("slot")) if isinstance(item, dict) else None
        if slot is not None and slot <= GOVERNOR_SLOTS:
            by_slot.setdefault(slot, item)
    items = []
    for slot in range(1, GOVERNOR_SLOTS + 1):
        item = by_slot.get(slot, {})
        equip_id = positive_int(item.get("equipid"))
        worn = equip_id is not None and (assets.governor_gear / f"{equip_id}.png").is_file()
        if equip_id is not None and not worn:
            logger.debug("Governor gear image missing for equipid %s", equip_id)
        listed = item.get("charms") if isinstance(item.get("charms"), list) else []
        charms = [positive_int(charm) or 0 for charm in listed[:CHARM_SLOTS]]
        charms += [0] * (CHARM_SLOTS - len(charms))
        items.append(GovernorItem(f"{equip_id}.png" if worn else f"0{slot}.png", tuple(charms), worn))
    return items if any(item.worn for item in items) else []


def top_margin() -> float:
    """The space over the heroes: the lights hang there; a look without them has an even margin."""
    return LIGHTS_TOP if active_theme().festive else PADDING


def _draw_hero(card: Card, hero: Hero, left: float, top: float, assets: AssetDirs) -> None:
    right = left + HERO_WIDTH
    card.box(left, top, HERO_WIDTH, HERO_HEIGHT, mix(TEXT, BACKGROUND, 0.07), radius=5)
    draw_artwork(
        card,
        assets.heroes / f"{hero.hero_id}.png",
        left + (HERO_WIDTH - PORTRAIT_WIDTH) / 2,
        top,
        PORTRAIT_WIDTH,
        PORTRAIT_HEIGHT,
    )
    if hero.level:
        font, label = get_font(10.5, 700), str(hero.level)
        width = max(20.0, text_width(label, font) / SCALE + 6)
        card.box(left + 4, top + 4, width, 14, LEVEL_PLATE, radius=3)
        card.text(left + 4 + width / 2, top + 11, label, font, TEXT, anchor="mm")
    draw_stars(card, hero.stars, left + (HERO_WIDTH - STARS_WIDTH) / 2, top + PORTRAIT_HEIGHT + 3, STARS_WIDTH)
    y = top + PORTRAIT_HEIGHT + 18
    if hero.weapon_id:
        draw_artwork(card, assets.hero_gear / f"{hero.weapon_id}.png", left + 8, y, WEAPON_SIZE, WEAPON_SIZE)
        if hero.weapon_level:
            card.text(right - 10, y + 13, str(hero.weapon_level), get_font(14, 700), GOLD, anchor="rm")
    else:
        draw_empty_slot(card, left + 8, y, WEAPON_SIZE)
    card.line(left + 6, y + 28.5, right - 6, y + 28.5)
    y += WEAPON_ROW
    for index in range(MAX_HERO_GEAR):
        if index < len(hero.gear):
            item = hero.gear[index]
            draw_gear(card, item, left + 5, y, GEAR_SIZE, assets)
            level = str(item.shown_level)
            card.text(left + 34, y + 12.5, level, get_font(12, 700), gear_level_color(item), anchor="lm")
            if item.mastery:
                card.text(right - 5, y + 12.5, str(item.mastery), get_font(10.5, 500), BLUE, anchor="rm")
        else:
            draw_empty_slot(card, left + 5, y, GEAR_SIZE)
        y += GEAR_ROW


def _draw_governor_gear(card: Card, items: Sequence[GovernorItem], top: float, assets: AssetDirs) -> None:
    cell = (CARD_WIDTH - 2 * PADDING) / GOVERNOR_SLOTS
    font = get_font(10, 600)
    for slot, item in enumerate(items):
        middle = PADDING + (slot + 0.5) * cell
        picture = artwork(str(assets.governor_gear / item.picture), px(GOVERNOR_ICON), px(GOVERNOR_ICON))
        if picture is not None:
            card.image.paste(picture, (px(middle - GOVERNOR_ICON / 2), px(top)), picture)
        for index, charm in enumerate(item.charms):
            center = middle + (index - (CHARM_SLOTS - 1) / 2) * CHARM_STEP
            if not charm:
                card.box(center - 4, top + 46.5, 8, 8, TRACK, radius=4)
                continue
            draw_artwork(
                card, assets.charms / f"{charm}.png", center - CHARM_ICON / 2, top + 42, CHARM_ICON, CHARM_ICON
            )
            level = charm_level(charm)
            if level:
                card.text(center, top + 66, str(level), font, TEXT, anchor="mm")


def render_player_card(
    heroes: Sequence[Any] | None,
    gear: Sequence[Any] | None,
    assets: AssetDirs | None = None,
) -> PlayerCard:
    """Render a player's heroes and governor gear into one PNG.

    ``heroes`` is the ``heroes`` list of a profile's ``hero_gear`` and ``gear`` what
    ``worn_gear`` made of its ``extras``. Returns ``PlayerCard(None)`` when there is
    nothing to draw.
    """
    assets = assets or AssetDirs()
    lineup = (read_heroes(list(heroes or [])) or ())[:MAX_HEROES]
    governor = governor_items(gear or [], assets)
    if not lineup and not governor:
        return PlayerCard(None)
    rows = [lineup[start : start + HEROES_PER_ROW] for start in range(0, len(lineup), HEROES_PER_ROW)]
    heroes_height = len(rows) * (HERO_HEIGHT + HERO_GAP) - HERO_GAP if rows else 0
    governor_height = (GOVERNOR_GAP if rows else 0) + GOVERNOR_HEIGHT if governor else 0
    margin = top_margin()
    with RENDER_LOCK:
        card = Card(margin + heroes_height + governor_height + BOTTOM)
        for row_index, row in enumerate(rows):
            top = margin + row_index * (HERO_HEIGHT + HERO_GAP)
            for column, hero in enumerate(row):
                _draw_hero(card, hero, PADDING + column * (HERO_WIDTH + HERO_GAP), top, assets)
        if governor:
            _draw_governor_gear(card, governor, margin + heroes_height + governor_height - GOVERNOR_HEIGHT, assets)
        return PlayerCard(card.png(), heroes_drawn=len(lineup), gear_drawn=sum(item.worn for item in governor))
