"""The picture on ``/player``: a player's five heroes and, when it can be drawn, the
governor gear.

Each hero is a column: portrait, stars, the exclusive weapon with its level in gold, and
the four pieces of hero gear with the enhancement level under each and the mastery level
under that, when there is one. Governor gear is a row of six items, each with its three
charms and their levels. The message around the picture has the player's name, so the
picture has no header.

Id -> file mapping (verified against the files in ``images/`` and live profiles):

- heroes:            ``images/heroes/{hero id}.png`` (e.g. 50009)
- exclusive weapons
  and hero gear:     ``images/exclusive_weapons/{id}.png`` (e.g. 1050024, 1011501)
- governor gear:     ``images/gear/{equipid}.png``; ids are ``slot * 1000 + level``.
                     There are pictures of 1001-1008 (hats) to 6001-6008 (staves) only,
                     while live profiles have levels of 16 to 39, and nothing says which
                     picture a level has: gear without its own picture is not drawn.
                     ``images/gear/0{slot}.png`` are the empty-slot silhouettes.
- charms:            ``images/charms/{charm id}.png``; ids are
                     ``troop type * 100 + level`` (1xx infantry/shield,
                     2xx cavalry/horse, 3xx archer/bow; levels 1-22), so charm 201
                     is a level-1 cavalry charm. The level is inferred from the
                     artwork progression, not from an official table.

CPU-bound and synchronous: callers on the event loop go through ``asyncio.to_thread``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from collections.abc import Iterable, Sequence

from services.card_drawing import (
    CARD_WIDTH,
    LINE,
    MUTED,
    NOTE_SIZE,
    PADDING,
    RENDER_LOCK,
    TEXT,
    TITLE_SIZE,
    Card,
    get_font,
    px,
)
from services.hero_lineup import (
    GEAR_SLOTS as HERO_GEAR_SLOTS,
    GOLD,
    HERO_GAP,
    HERO_WIDTH,
    MAX_HEROES,
    STARS,
    AssetDirs,
    Hero,
    draw_portrait,
    draw_stars,
    gear_level,
    item_art,
    item_tile,
    lineup_from_heroes,
)
from services.text_utils import positive_int

PORTRAIT_HEIGHT = 70.0
STAR_SIDE = 11.0
WEAPON_SIZE = 25.0
HERO_GEAR_SIZE = 26.0
# Under a piece of hero gear: its enhancement level, and its mastery level when any has one.
LEVEL_HEIGHT = 13.0
SECTION_GAP = 9.0

GEAR_SLOTS = 6
GEAR_SIZE = 38.0
CHARM_SLOTS = 3
CHARM_SIZE = 16.0
GEAR_SECTION_HEIGHT = GEAR_SIZE + 4 + CHARM_SIZE + LEVEL_HEIGHT


@dataclass(frozen=True)
class PlayerCard:
    """Rendered card plus what made it in, so callers can label missing parts."""

    png: bytes | None
    heroes_drawn: int = 0
    gear_drawn: int = 0


@dataclass(frozen=True)
class GovernorItem:
    """One slot of governor gear: the artwork id, None when nothing is worn, and its charms."""

    item_id: int | None
    charms: tuple[int | None, ...]


def charm_level(charm_id: Any) -> int | None:
    """Charm level inferred from its id (``type * 100 + level``)."""
    value = positive_int(charm_id)
    if value is None or value < 100:
        return None
    level = value % 100
    return level or None


def worn_gear(extras: Any) -> list[dict[str, Any]]:
    """The governor gear in the ``extras`` of a profile's ``hero_gear``, as ``governor_items``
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
    """The six equipment slots, or an empty list when nothing is worn or a worn item has no
    picture: an empty slot in its place would say that the player wears nothing there.
    """
    by_slot: dict[int, dict[str, Any]] = {}
    for item in gear:
        slot = positive_int(item.get("slot")) if isinstance(item, dict) else None
        if slot is not None and slot <= GEAR_SLOTS:
            by_slot.setdefault(slot, item)
    items = []
    for slot in range(1, GEAR_SLOTS + 1):
        worn = by_slot.get(slot, {})
        item_id = positive_int(worn.get("equipid"))
        if item_id and item_art(str(assets.governor_gear / f"{item_id}.png"), px(GEAR_SIZE)) is None:
            return []
        charms = worn.get("charms") if isinstance(worn.get("charms"), list) else []
        ids = [positive_int(charm) for charm in charms[:CHARM_SLOTS]]
        items.append(GovernorItem(item_id, tuple(ids + [None] * (CHARM_SLOTS - len(ids)))))
    return items if any(item.item_id for item in items) else []


# ------------------------------------------------------------------- drawing


def _lineup_rows(heroes: Sequence[Hero]) -> tuple[float, float, float]:
    """Heights of the stars, the weapon row and one row of hero gear; 0 when nobody has any."""
    pieces = [piece for hero in heroes for piece in hero.gear if piece]
    levels = LEVEL_HEIGHT * (2 if any(piece.mastery for piece in pieces) else 1)
    return (
        STAR_SIDE + 5 if any(hero.stars for hero in heroes) else 0.0,
        WEAPON_SIZE + 7 if any(hero.weapon_id for hero in heroes) else 0.0,
        HERO_GEAR_SIZE + levels + 5 if pieces else 0.0,
    )


def _draw_hero(card: Card, left: float, top: float, hero: Hero, rows: tuple[float, float, float], assets: AssetDirs) -> None:
    stars_height, weapon_height, gear_height = rows
    middle = left + HERO_WIDTH / 2
    draw_portrait(card, left, top, PORTRAIT_HEIGHT, hero, assets)
    top += PORTRAIT_HEIGHT
    if hero.stars:
        draw_stars(card, middle - STAR_SIDE * STARS / 2, top + 5, STAR_SIDE, hero)
    top += stars_height
    # The two columns of gear; the weapon sits over the first, its level over the second.
    centers = (left + HERO_WIDTH / 4, left + HERO_WIDTH * 3 / 4)
    if hero.weapon_id:
        art = item_tile(str(assets.hero_gear / f"{hero.weapon_id}.png"), px(WEAPON_SIZE))
        card.paste(art, centers[0] - WEAPON_SIZE / 2, top + 7, WEAPON_SIZE)
        if hero.weapon_level:
            level_font = get_font(TITLE_SIZE, 700)
            card.text(centers[1], top + 7 + WEAPON_SIZE / 2, str(hero.weapon_level), level_font, GOLD, anchor="mm")
    top += weapon_height
    for index, piece in enumerate(hero.gear[:HERO_GEAR_SLOTS]):
        center, row_top = centers[index % 2], top + index // 2 * gear_height + 5
        if piece is None:
            card.frame(center - 9, row_top + HERO_GEAR_SIZE / 2 - 9, 18, 18, LINE, radius=2)
            continue
        art = item_tile(str(assets.hero_gear / f"{piece.item_id}.png"), px(HERO_GEAR_SIZE))
        card.paste(art, center - HERO_GEAR_SIZE / 2, row_top, HERO_GEAR_SIZE)
        level, color = gear_level(piece.level)
        baseline = row_top + HERO_GEAR_SIZE + LEVEL_HEIGHT - 2
        card.text(center, baseline, level, get_font(12.5, 600), color, anchor="ms")
        if piece.mastery:
            card.text(center, baseline + LEVEL_HEIGHT, f"Lv {piece.mastery}", get_font(NOTE_SIZE, 500), MUTED, anchor="ms")


def _draw_governor_gear(card: Card, top: float, items: Sequence[GovernorItem], assets: AssetDirs) -> None:
    width = (CARD_WIDTH - 2 * PADDING) / GEAR_SLOTS
    for index, item in enumerate(items):
        middle = PADDING + (index + 0.5) * width
        name = f"{item.item_id}.png" if item.item_id else f"0{index + 1}.png"
        art = item_art(str(assets.governor_gear / name), px(GEAR_SIZE))
        if art is not None:
            card.paste(art, middle - GEAR_SIZE / 2, top, GEAR_SIZE)
        for place, charm in enumerate(item.charms):
            center, charm_top = middle + (place - 1) * (CHARM_SIZE + 1.5), top + GEAR_SIZE + 4
            charm_art = item_art(str(assets.charms / f"{charm}.png"), px(CHARM_SIZE)) if charm else None
            if charm_art is None:
                card.dot(center, charm_top + CHARM_SIZE / 2, 2, LINE)
                continue
            card.paste(charm_art, center - CHARM_SIZE / 2, charm_top, CHARM_SIZE)
            level = charm_level(charm)
            if level:
                baseline = charm_top + CHARM_SIZE + LEVEL_HEIGHT - 2
                card.text(center, baseline, str(level), get_font(NOTE_SIZE, 600), TEXT, anchor="ms")


def render_player_card(
    heroes: Sequence[Any] | None,
    gear: Sequence[Any] | None,
    assets: AssetDirs | None = None,
) -> PlayerCard:
    """Heroes and governor gear as one PNG.

    ``heroes`` is the ``heroes`` list of a profile's ``hero_gear`` and ``gear`` what
    ``worn_gear`` made of its ``extras``. Returns ``PlayerCard(None)`` when there is
    nothing to draw.
    """
    assets = assets or AssetDirs()
    lineup = lineup_from_heroes(list(heroes or [])) or ()
    items = governor_items(gear or [], assets)
    if not lineup and not items:
        return PlayerCard(None)
    rows = _lineup_rows(lineup)
    lineup_height = PORTRAIT_HEIGHT + rows[0] + rows[1] + 2 * rows[2] if lineup else 0.0
    gap = SECTION_GAP * 2 if lineup and items else 0.0
    height = PADDING + lineup_height + gap + (GEAR_SECTION_HEIGHT if items else 0.0) + PADDING - 2
    with RENDER_LOCK:
        card = Card(height)
        # A short lineup stands in the middle of the card.
        indent = (MAX_HEROES - len(lineup)) * (HERO_WIDTH + HERO_GAP) / 2
        for index, hero in enumerate(lineup):
            _draw_hero(card, PADDING + indent + index * (HERO_WIDTH + HERO_GAP), PADDING, hero, rows, assets)
        if items:
            top = PADDING + lineup_height + gap
            if lineup:
                card.line(PADDING, top - SECTION_GAP, CARD_WIDTH - PADDING, top - SECTION_GAP)
            _draw_governor_gear(card, top, items, assets)
        png = card.png()
    return PlayerCard(png, heroes_drawn=len(lineup), gear_drawn=sum(1 for item in items if item.item_id))
