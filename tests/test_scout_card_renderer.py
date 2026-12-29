import io
from pathlib import Path

import pytest
from PIL import Image

from services import card_drawing, card_heroes
from services import scout_card_renderer as renderer
from services.card_heroes import AssetDirs, Hero, HeroGear
from services.scout_card_renderer import ScoutPlayer


@pytest.fixture(autouse=True)
def fresh_cache():
    card_heroes.clear_caches()
    yield
    card_heroes.clear_caches()


def opened(png):
    image = Image.open(io.BytesIO(png))
    image.load()
    return image


def pixels(points):
    return round(points * card_drawing.SCALE)


def card_height(with_lineup, without_lineup=0, *, header=True):
    blocks = with_lineup * (renderer.HEAD_HEIGHT + renderer.HERO_HEIGHT + renderer.BLOCK_BOTTOM)
    blocks += without_lineup * (renderer.HEAD_HEIGHT + renderer.NOTE_HEIGHT + renderer.BLOCK_BOTTOM)
    return pixels((card_drawing.HEADER_HEIGHT if header else 0) + renderer.EDGE + blocks)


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


def player(index, heroes):
    return ScoutPlayer(name=f"Player {index}", rank=index + 1, tag="KOR", town_center="TG8", power="773.16M",
                       score="3,024", heroes=heroes)


def test_stored_heroes_become_a_lineup_in_formation_order():
    lineup = renderer.lineup_from_heroes([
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

    assert renderer.lineup_from_heroes([]) == ()
    assert renderer.lineup_from_heroes(None) is None and renderer.lineup_from_heroes({"heroes": []}) is None
    # An older snapshot of a hero in the training camp has the 1 alone: its level is not known.
    assert renderer.lineup_from_heroes([{"id": 50032, "lv": 1}])[0].level == 0
    many = renderer.lineup_from_heroes([{"slot": slot, "id": 50000 + slot} for slot in range(1, 9)])
    assert [item.hero_id for item in many] == [50001, 50002, 50003, 50004, 50005]


@pytest.mark.parametrize(
    "count, sizes",
    [(0, []), (1, [1]), (3, [3]), (4, [2, 2]), (5, [3, 2]), (7, [3, 2, 2]), (9, [3, 3, 3]), (10, [3, 3, 2, 2]), (14, [3, 3, 2, 2])],
)
def test_a_report_is_cut_into_even_pictures_of_three_players_at_most(count, sizes):
    players = [player(index, None) for index in range(count)]
    chunks = renderer.split_players(players)
    assert [len(chunk) for chunk in chunks] == sizes
    assert [item.rank for chunk in chunks for item in chunk] == list(range(1, min(count, 10) + 1))
    assert renderer.card_filename(0) == "scout_1.png" and renderer.card_filename(1) == "scout_2.png"


def test_card_has_a_block_per_player_with_the_lineup_under_the_name():
    lineup = tuple(hero(hero_id) for hero_id in (50032, 50015, 50031, 50024, 50019))
    players = [player(index, lineup) for index in range(8)]
    card = opened(renderer.render_scout_card("Kingdom 830 · Scout report", players, note="Mystic Trial top 5"))
    assert card.width == pixels(card_drawing.CARD_WIDTH)
    # Three players to a picture, whatever is passed in.
    assert card.height == card_height(renderer.PLAYERS_PER_CARD)
    assert set(card_drawing.PODIUM.values()) <= {color for _, color in card.convert("RGB").getcolors(maxcolors=1 << 24)}

    # The lineup is drawn from the shipped artwork: without it the same card is a different picture.
    plain = opened(renderer.render_scout_card("Kingdom 830 · Scout report", [player(0, None)]))
    drawn = opened(renderer.render_scout_card("Kingdom 830 · Scout report", [player(0, lineup)]))
    assert (plain.height, drawn.height) == (card_height(0, 1), card_height(1))
    assert opened(renderer.render_scout_card("Top", [])).height == card_height(0)


def test_only_the_first_picture_of_a_report_has_the_header_and_the_lights(monkeypatch):
    drawn, lights = [], []

    class Recording(card_drawing.Card):
        def __init__(self, height, *, decorated=True):
            lights.append(decorated)
            super().__init__(height, decorated=decorated)

        def text(self, x, baseline, value, font, fill, **kwargs):
            drawn.append(value)
            return super().text(x, baseline, value, font, fill, **kwargs)

    monkeypatch.setattr(renderer, "Card", Recording)
    players = [ScoutPlayer(name=f"Player {index}", heroes=(hero(),)) for index in range(5)]

    first, second = renderer.render_scout_cards("Kingdom 830 · Scout report", players, note="Mystic Trial top 5")

    assert lights == [True, False]
    assert drawn.count("Kingdom 830 · Scout report") == drawn.count("Mystic Trial top 5") == 1
    assert (opened(first).height, opened(second).height) == (card_height(3), card_height(2, header=False))
    # Players without a rank of their own are counted through the whole report.
    assert [drawn[drawn.index(f"Player {index}") - 1] for index in range(5)] == ["1", "2", "3", "4", "5"]
    assert renderer.render_scout_cards("Top", []) == []


def test_gear_is_marked_by_its_level_and_the_mastery_is_left_to_player(monkeypatch):
    drawn = []
    text = card_drawing.Card.text

    def recording(self, x, baseline, value, font, fill, **kwargs):
        drawn.append((value, tuple(fill)))
        return text(self, x, baseline, value, font, fill, **kwargs)

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    gear = (HeroGear(1011501, 159, 12), HeroGear(1021501, 100, 10), HeroGear(1031401, 80, 0))
    card = opened(renderer.render_scout_card("Top", [player(0, (hero(gear=gear),))]))

    assert drawn[-3:] == [("59", card_drawing.RED_TEXT), ("100", card_drawing.TEXT), ("80", card_drawing.TEXT)]
    assert not {"12", "159"} & {value for value, _ in drawn}
    colors = {color for _, color in card.convert("RGB").getcolors(maxcolors=1 << 24)}
    assert {card_heroes.RED_QUALITY, card_heroes.QUALITY_COLORS[5], card_heroes.QUALITY_COLORS[4]} <= colors


def drawn_texts(monkeypatch):
    """Every text a card draws: its words, color, left and right edge."""
    drawn = []
    text = card_drawing.Card.text

    def recording(self, x, baseline, value, font, fill, **kwargs):
        width = text(self, x, baseline, value, font, fill, **kwargs)
        left = x - width if kwargs.get("anchor", "ls")[0] == "r" else x
        drawn.append((value, tuple(fill), left, left + width))
        return width

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    return drawn


@pytest.mark.parametrize("level, named", [("30", True), ("30-3", True), ("1", True), ("TG5", False), ("TG3-4", False)])
def test_a_town_center_without_truegold_is_named(monkeypatch, level, named):
    drawn = drawn_texts(monkeypatch)
    renderer.render_scout_card("Top", [ScoutPlayer(name="Mila", town_center=level, power="998M", score="2,667", heroes=())])

    by_text = {value: rest for value, *rest in drawn}
    assert by_text[level][0] == card_drawing.TEXT
    assert ("Town Center" in by_text) is named
    if named:
        color, left, right = by_text["Town Center"]
        # The muted words stand between the level and the power, as "power" does after its number.
        assert color == card_drawing.MUTED
        assert by_text[level][2] < left and right < by_text["998M"][1]


def test_an_unknown_town_center_leaves_no_words_behind(monkeypatch):
    drawn = drawn_texts(monkeypatch)
    renderer.render_scout_card("Top", [ScoutPlayer(name="Mila", power="998M", heroes=())])
    assert "Town Center" not in {value for value, *_ in drawn}


@pytest.mark.parametrize("name", ["W" * 24, "Козак_Іван_з_Полтави_1709", "عبد الله"])
def test_a_long_name_is_cut_before_the_town_center(monkeypatch, name):
    drawn = drawn_texts(monkeypatch)
    renderer.render_scout_card(
        "Top", [ScoutPlayer(name=name, tag="WAR", town_center="30-4", power="99.9M", score="12,667", heroes=())]
    )
    label = next(entry for entry in drawn if entry[0].startswith("[WAR]"))
    level = next(entry for entry in drawn if entry[0] == "30-4")
    assert label[0].endswith("…") and len(label[0]) > len("[WAR] …") + 3
    assert label[3] < level[2]


def test_players_without_a_lineup_get_a_short_block():
    players = [
        ScoutPlayer(name="Nobody"),
        ScoutPlayer(name="مرحبا", tag="ARB", score="12", heroes=()),
        player(2, (hero(),)),
    ]
    card = opened(renderer.render_scout_card("Top", players, count="6–8"))
    assert card.height == card_height(1, 2)
    assert ScoutPlayer(name="Mila", tag="AQM").label == "[AQM] Mila" and ScoutPlayer(name="Mila").label == "Mila"


def test_unknown_heroes_and_items_are_drawn_as_placeholders(tmp_path):
    assets = _assets(tmp_path)
    Image.new("RGBA", (137, 241), (200, 40, 40, 255)).save(assets.heroes / "50024.png")
    (assets.heroes / "50001.png").write_bytes(b"not a png")
    Image.new("RGBA", (128, 128), (40, 40, 200, 255)).save(assets.hero_gear / "1011501.png")
    lineup = (
        hero(50024, gear=(HeroGear(1011501, 100, 20), HeroGear(1999999, 45, 0))),
        hero(50001, weapon_id=None, weapon_level=0, stars=0, level=0, gear=()),
        hero(59999, weapon_id=1059999),
    )
    card = opened(renderer.render_scout_card("Top", [player(0, lineup)], assets=assets))
    assert card.height == card_height(1)
    colors = {color for _, color in card.convert("RGB").getcolors(maxcolors=1 << 24)}
    assert (200, 40, 40) in colors and (40, 40, 200) in colors

    # Artwork is decoded once and reused by the next card.
    before = card_heroes.artwork.cache_info().misses
    renderer.render_scout_card("Top", [player(0, lineup), player(1, lineup)], assets=assets)
    assert card_heroes.artwork.cache_info().misses == before
