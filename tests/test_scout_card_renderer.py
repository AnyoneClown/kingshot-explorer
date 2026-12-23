import io
from pathlib import Path

import pytest
from PIL import Image

from services import card_drawing, hero_lineup
from services import scout_card_renderer as renderer
from services.hero_lineup import AssetDirs, Hero, HeroGear, lineup_from_heroes
from services.scout_card_renderer import ScoutPlayer


@pytest.fixture(autouse=True)
def fresh_cache():
    hero_lineup.clear_caches()
    yield
    hero_lineup.clear_caches()


@pytest.fixture
def drawn(monkeypatch):
    """Every text put on a card, with where it starts and ends."""
    texts = []
    text = card_drawing.Card.text

    def recording(self, x, y, value, font, fill, *, anchor="ls"):
        width = text(self, x, y, value, font, fill, anchor=anchor)
        left = x - {"l": 0, "m": width / 2, "r": width}[anchor[0]]
        texts.append((value, left, left + width, y))
        return width

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    return texts


def opened(png):
    image = Image.open(io.BytesIO(png))
    image.load()
    return image


def colors(image):
    return {color for _, color in image.convert("RGB").getcolors(maxcolors=1 << 24)}


def pixels(points):
    return round(points * card_drawing.SCALE)


def card_height(with_lineup, without_lineup=0):
    blocks = with_lineup * (renderer.HEAD_HEIGHT + renderer.LINEUP_HEIGHT + renderer.BLOCK_BOTTOM)
    blocks += without_lineup * (renderer.HEAD_HEIGHT + renderer.NOTE_HEIGHT + renderer.BLOCK_BOTTOM)
    return pixels(blocks)


def _assets(tmp_path: Path) -> AssetDirs:
    dirs = {name: tmp_path / name for name in ("heroes", "hero_gear", "governor_gear", "charms")}
    for directory in dirs.values():
        directory.mkdir()
    return AssetDirs(**dirs)


def hero(hero_id=50024, **changes):
    values = dict(
        hero_id=hero_id, level=80, stars=30, weapon_id=1050024, weapon_level=10,
        gear=tuple(HeroGear(item_id, 200, 20) for item_id in (1011501, 1021501, 1031501, 1041501)),
    )
    return Hero(**{**values, **changes})


LINEUP = tuple(hero(hero_id) for hero_id in (50032, 50015, 50031, 50024, 50019))


def player(index, heroes):
    return ScoutPlayer(name=f"Player {index}", rank=index + 1, tag="KOR", town_center="TG8", power="773.16M",
                       score="3,024", heroes=heroes)


def test_stored_heroes_become_a_lineup_in_formation_order():
    lineup = lineup_from_heroes([
        {"slot": 2, "id": 50019, "lv": 80, "star": 36, "exclusive_equip": None, "exclusive_equip_lv": None,
         "equipment": []},
        "junk",
        {"slot": 3, "id": None},
        # A hero in the training camp: lv 1, the real level in training_lev.
        {"slot": 1, "id": "50032", "lv": 1, "training_lev": 80, "star": 23, "exclusive_equip": 1050032,
         "exclusive_equip_lv": 6, "equipment": [
             {"sid": 4, "eid": 1041501, "slv": 200, "rlv": 15},
             {"sid": 1, "eid": 1011501, "slv": 179},
             {"sid": 2, "eid": 0, "slv": 5},
             "junk",
             {"sid": 3, "eid": 1031501, "slv": "x", "rlv": 20},
             {"sid": 2, "eid": 1021501, "slv": 100, "rlv": 20},
             {"sid": 9, "eid": 1099999, "slv": 1, "rlv": 1},
         ]},
    ])

    first, second = lineup
    assert (first.hero_id, first.level, first.stars, first.weapon_id, first.weapon_level) == (50032, 80, 23, 1050032, 6)
    # Gear in slot order, four pieces at most; a level that is missing or not a number is 0.
    assert [(item.item_id, item.level, item.mastery) for item in first.gear] == [
        (1011501, 179, 0), (1021501, 100, 20), (1031501, 0, 20), (1041501, 200, 15),
    ]
    # Stars stop at five full ones; no exclusive weapon is None, not 0.
    assert (second.hero_id, second.stars, second.weapon_id, second.weapon_level, second.gear) == (50019, 30, None, 0, ())

    assert lineup_from_heroes([]) == ()
    assert lineup_from_heroes(None) is None and lineup_from_heroes({"heroes": []}) is None
    many = lineup_from_heroes([{"slot": slot, "id": 50000 + slot} for slot in range(1, 9)])
    assert [item.hero_id for item in many] == [50001, 50002, 50003, 50004, 50005]


def test_gear_keeps_its_slot_when_another_piece_is_missing():
    def worn(*slots):
        equipment = [{"sid": sid, "eid": 1001501 + index, "slv": index} for index, sid in enumerate(slots, 1)]
        (wearer,) = lineup_from_heroes([{"id": 50024, "equipment": equipment}])
        return [piece.level if piece else None for piece in wearer.gear]

    assert worn(2, 4) == [None, 1, None, 2]
    # A slot number the bot does not know, or the same one twice, takes the first free place.
    assert worn(None, 1, 1) == [2, 3, 1, None]
    assert worn() == []


@pytest.mark.parametrize(
    "count, sizes",
    [(0, []), (1, [1]), (3, [3]), (4, [2, 2]), (5, [3, 2]), (7, [3, 2, 2]), (9, [3, 3, 3]), (10, [3, 3, 2, 2]),
     (14, [3, 3, 2, 2])],
)
def test_a_report_is_cut_into_even_pictures_of_three_players_at_most(count, sizes):
    players = [player(index, None) for index in range(count)]
    chunks = renderer.split_players(players)
    assert [len(chunk) for chunk in chunks] == sizes
    assert [item.rank for chunk in chunks for item in chunk] == list(range(1, min(count, 10) + 1))
    assert renderer.card_filename(0) == "scout_1.png" and renderer.card_filename(1) == "scout_2.png"


def test_card_has_a_block_per_player_with_the_lineup_under_the_name():
    players = [player(index, LINEUP) for index in range(8)]
    card = opened(renderer.render_scout_card(players))
    assert card.width == pixels(card_drawing.CARD_WIDTH)
    # Three players to a picture, whatever is passed in; the picture is one Discord shows whole.
    assert card.height == card_height(renderer.PLAYERS_PER_CARD) <= pixels(332)
    assert set(card_drawing.PODIUM.values()) <= colors(card)

    # The lineup is drawn from the shipped artwork: without it the same card is a different picture.
    plain = opened(renderer.render_scout_card([player(0, None)]))
    drawn = opened(renderer.render_scout_card([player(0, LINEUP)]))
    assert (plain.height, drawn.height) == (card_height(0, 1), card_height(1))
    assert opened(renderer.render_scout_card([])).width


def test_a_hero_is_its_stars_weapon_and_four_enhancements_in_fixed_places(drawn):
    gear = (HeroGear(1011501, 200, 20), None, HeroGear(1031501, 45), None)
    renderer.render_scout_card([player(0, (hero(gear=gear), hero(weapon_id=None, weapon_level=0, gear=())))])

    texts = [value for value, *_ in drawn]
    # The message above says which kingdom it is: neither a title nor mastery is on the picture.
    assert texts[:4] == ["1", "773.16M", "TG8 · 3,024 stages", "[KOR] Player 0"]
    assert texts[4:] == ["10", "+100", "–", "+45", "–", "–", "–", "–", "–"]


def test_the_parts_of_a_players_line_never_touch(drawn):
    long = ScoutPlayer(name="TheLongestGovernorNameInTheKingdom", rank=10, tag="LONG", town_center="30-4",
                       power="1,773.16M", score="13,024", heroes=())
    renderer.render_scout_card([long])

    line = sorted((left, right, value) for value, left, right, y in drawn if y == drawn[0][3])
    assert [value for *_, value in line][::2] == ["10", "TC 30-4 · 13,024 stages"]
    for (_, right, _), (left, _, _) in zip(line, line[1:]):
        assert right + 4 <= left
    assert line[-1][1] <= card_drawing.CARD_WIDTH - card_drawing.PADDING


def test_what_is_not_known_about_a_player_is_left_out(drawn):
    players = [
        ScoutPlayer(name="Nobody"),
        ScoutPlayer(name="مرحبا", tag="ARB", score="12", heroes=(), stand_in="ID 7"),
        player(2, (hero(),)),
    ]
    card = opened(renderer.render_scout_card(players))
    assert card.height == card_height(1, 2)
    assert [value for value, *_ in drawn[:6]] == [
        "1", "Nobody", "The heroes could not be loaded", "2", "12 stages", "[ARB] ID 7",
    ]
    assert drawn[6][0] == "Heroes not collected yet"


def test_unknown_heroes_are_drawn_as_placeholders(tmp_path):
    assets = _assets(tmp_path)
    Image.new("RGBA", (137, 241), (200, 40, 40, 255)).save(assets.heroes / "50024.png")
    (assets.heroes / "50001.png").write_bytes(b"not a png")
    lineup = (hero(50024), hero(50001, weapon_id=None, weapon_level=0, stars=0, level=0, gear=()), hero(59999))
    card = opened(renderer.render_scout_card([player(0, lineup)], assets=assets))
    assert card.height == card_height(1)
    assert {(200, 40, 40), hero_lineup.TILE} <= colors(card)

    # Artwork is decoded once and reused by the next card.
    before = hero_lineup._source.cache_info().misses
    renderer.render_scout_card([player(0, lineup), player(1, lineup)], assets=assets)
    assert hero_lineup._source.cache_info().misses == before
