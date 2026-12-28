import io
from pathlib import Path

import pytest
from PIL import Image, ImageChops

from services import card_drawing, card_heroes, card_theme
from services import player_card_renderer as card_renderer

IMAGES = Path(__file__).resolve().parents[1] / "images"


@pytest.fixture(autouse=True)
def fresh_cache():
    card_renderer.clear_caches()
    yield
    card_renderer.clear_caches()


def _png(path: Path, color=(255, 0, 0, 255), size=(4, 4)) -> None:
    Image.new("RGBA", size, color).save(path)


def _assets(tmp_path: Path) -> card_renderer.AssetDirs:
    dirs = {name: tmp_path / name for name in ("heroes", "hero_gear", "governor_gear", "charms")}
    for directory in dirs.values():
        directory.mkdir()
    return card_renderer.AssetDirs(**dirs)


def _opened(png):
    image = Image.open(io.BytesIO(png))
    image.load()
    return image


def _colors(png):
    return {color for _, color in _opened(png).convert("RGB").getcolors(maxcolors=1 << 24)}


def _size(height):
    return card_drawing.px(card_drawing.CARD_WIDTH), card_drawing.px(height)


@pytest.fixture
def texts(monkeypatch):
    """Every text a card draws, with its color and place."""
    drawn = []
    text = card_drawing.Card.text

    def recording(self, x, baseline, value, font, fill, **kwargs):
        width = text(self, x, baseline, value, font, fill, **kwargs)
        left = x - width if kwargs.get("anchor", "ls")[0] == "r" else x
        drawn.append((value, tuple(fill), left, left + width))
        return width

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    return drawn


def _hero(index=0, **changes):
    return {"slot": index + 1, "id": 50001 + index, "lv": 80, "star": 30, **changes}


def test_documented_gear_and_charm_ids_map_to_shipped_artwork():
    # docs/SCHEMAS.md example: { "slot": 1, "equipid": 1005, "charms": [201, 201, 201] }
    assert (IMAGES / "gear" / "1005.png").is_file()
    assert (IMAGES / "charms" / "201.png").is_file()
    for slot in range(1, 7):
        assert (IMAGES / "gear" / f"0{slot}.png").is_file()  # empty-slot silhouettes
        assert all((IMAGES / "gear" / f"{slot}00{tier}.png").is_file() for tier in range(1, 9))
    for troop in (1, 2, 3):
        assert all((IMAGES / "charms" / f"{troop}{level:02d}.png").is_file() for level in range(1, 23))

    card = card_renderer.render_player_card([], [{"slot": 1, "equipid": 1005, "charms": [201, 201, 201]}])

    assert card.gear_drawn == 1 and card.heroes_drawn == 0
    assert _opened(card.png).size == _size(card_renderer.top_margin() + card_renderer.GOVERNOR_HEIGHT + card_renderer.BOTTOM)


def test_charm_level_is_inferred_from_id():
    assert card_renderer.charm_level(201) == 1
    assert card_renderer.charm_level("322") == 22
    assert card_renderer.charm_level(300) is None
    assert card_renderer.charm_level(5) is None
    assert card_renderer.charm_level(None) is None


def test_nothing_to_draw_is_no_card(tmp_path):
    assets = _assets(tmp_path)

    assert card_renderer.render_player_card([], [], assets) == card_renderer.PlayerCard(None)
    assert card_renderer.render_player_card(None, None, assets).png is None
    assert card_renderer.render_player_card([], [{"slot": 0, "equipid": 0, "charms": []}], assets).png is None


def test_unknown_gear_and_charm_ids_are_skipped_gracefully(tmp_path):
    assets = _assets(tmp_path)
    _png(assets.governor_gear / "1005.png", (10, 200, 10, 255))
    _png(assets.governor_gear / "03.png", (90, 90, 90, 255))
    _png(assets.charms / "201.png", (10, 10, 200, 255))

    card = card_renderer.render_player_card(
        [],
        [
            {"slot": 1, "equipid": 1005, "charms": [201, 999, "bad"]},
            {"slot": 3, "equipid": 3999, "charms": [201]},  # unknown item -> silhouette, charm still shown
            {"slot": 7, "equipid": 1005},  # invalid slot
            {"slot": None, "equipid": 1005},
            "bad-row",
        ],
        assets,
    )

    assert card.gear_drawn == 1
    assert {(10, 200, 10), (90, 90, 90), (10, 10, 200)} <= _colors(card.png)
    # Not one piece with a picture: no row of silhouettes.
    assert card_renderer.render_player_card([], [{"slot": 2, "equipid": 2999, "charms": [777]}], assets).png is None


def test_render_is_pure_and_reuses_the_scaled_artwork(tmp_path):
    assets = _assets(tmp_path)
    _png(assets.heroes / "50024.png", (200, 10, 10, 255), size=(137, 241))
    _png(assets.hero_gear / "1050024.png", (240, 180, 0, 255), size=(128, 128))
    _png(assets.governor_gear / "1005.png", (10, 200, 10, 255), size=(128, 128))
    _png(assets.charms / "201.png", (10, 10, 200, 255), size=(128, 128))
    heroes = [{"slot": 1, "id": 50024, "lv": 80, "star": 12, "exclusive_equip": 1050024, "exclusive_equip_lv": 5}]
    gear = [{"slot": 1, "equipid": 1005, "charms": [201, 201]}]

    first = card_renderer.render_player_card(heroes, gear, assets)
    read = card_heroes.artwork.cache_info().misses
    second = card_renderer.render_player_card(heroes, gear, assets)

    assert first == second
    assert first.heroes_drawn == 1 and first.gear_drawn == 1
    assert card_heroes.artwork.cache_info().misses == read
    assert {(200, 10, 10), (240, 180, 0), (10, 200, 10), (10, 10, 200)} <= _colors(first.png)
    # The governor gear stands under the heroes.
    assert _opened(first.png).size == _size(
        card_renderer.top_margin()
        + card_renderer.HERO_HEIGHT
        + card_renderer.GOVERNOR_GAP
        + card_renderer.GOVERNOR_HEIGHT
        + card_renderer.BOTTOM
    )


@pytest.mark.parametrize("count, rows", [(1, 1), (5, 1), (6, 2), (11, 3)])
def test_every_hero_of_the_player_is_drawn_five_in_a_row(count, rows):
    card = card_renderer.render_player_card([_hero(index) for index in range(count)], None)

    assert card.heroes_drawn == count
    heroes = rows * (card_renderer.HERO_HEIGHT + card_renderer.HERO_GAP) - card_renderer.HERO_GAP
    assert _opened(card.png).size == _size(card_renderer.top_margin() + heroes + card_renderer.BOTTOM)


def test_a_look_without_lights_has_the_same_margin_on_every_side(monkeypatch):
    heroes = [_hero(index) for index in range(5)]
    gear = [{"slot": 1, "equipid": 1005, "charms": [201, 201, 201]}]
    heights = {}
    for theme in card_theme.THEMES.values():
        monkeypatch.setattr(card_theme, "CHOSEN_THEME", theme)
        heights[theme] = [
            _opened(card_renderer.render_player_card(*shown).png).height for shown in ((heroes, []), (heroes, gear), ([], gear))
        ]

    # Only the room for the lights is gone, whatever stands under it.
    strip = card_drawing.px(card_renderer.LIGHTS_TOP - card_drawing.PADDING)
    assert [festive - plain for festive, plain in zip(heights[card_theme.CHRISTMAS], heights[card_theme.CLASSIC])] == [strip] * 3

    monkeypatch.setattr(card_theme, "CHOSEN_THEME", card_theme.CLASSIC)
    card = _opened(card_renderer.render_player_card(heroes, []).png).convert("RGB")
    empty = Image.new("RGB", card.size, card_theme.CLASSIC.background)
    margin = card_drawing.px(card_drawing.PADDING)
    left, top, right, bottom = ImageChops.difference(card, empty).getbbox()
    assert [left, top, card.width - right, card.height - bottom] == pytest.approx([margin] * 4, abs=1)


def test_hero_level_is_the_training_level_when_that_is_higher(tmp_path, texts):
    assets = _assets(tmp_path)

    # A hero in the training camp reports lv 1 and its real level in training_lev.
    trained = card_renderer.render_player_card([_hero(lv=1, training_lev=80)], None, assets)
    leveled = card_renderer.render_player_card([_hero(training_lev=None)], None, assets)
    assert trained.png == leveled.png
    assert "80" in {value for value, *_ in texts}
    texts.clear()

    # The 1 alone is not a level: nothing is written.
    unknown = card_renderer.render_player_card([_hero(lv=1)], None, assets)
    assert unknown.png is not None and not any(value.isdigit() for value, *_ in texts)


def test_heroes_without_a_picture_keep_their_place(tmp_path, texts):
    assets = _assets(tmp_path)
    (assets.heroes / "50001.png").write_bytes(b"not a png")
    _png(assets.heroes / "50002.png")

    card = card_renderer.render_player_card(
        [{"id": 50001}, {"id": 99999}, {"id": 50002}, {"id": None}, "x"], None, assets
    )

    assert card.heroes_drawn == 3
    assert [value for value, *_ in texts] == ["?", "?"]


def test_gear_levels_are_red_past_100_and_the_mastery_stands_apart_in_blue(texts):
    def item(slot, level, mastery):
        return {"sid": slot, "eid": 1001501 + slot * 10000, "slv": level, "rlv": mastery}

    hero = _hero(equipment=[item(1, 200, 20), item(2, 159, 12), item(3, 100, 10), item(4, 80, 0)])
    card_renderer.render_player_card([hero], None)

    levels = [entry for entry in texts if entry[2] == pytest.approx(card_drawing.PADDING + 34)]
    assert [(value, color) for value, color, *_ in levels] == [
        ("100", card_drawing.RED_TEXT), ("59", card_drawing.RED_TEXT), ("100", card_drawing.TEXT), ("80", card_drawing.TEXT),
    ]  # fmt: skip
    masteries = [entry for entry in texts if entry[1] == card_drawing.BLUE]
    # A mastery of 0 is left out.
    assert [value for value, *_ in masteries] == ["20", "12", "10"]
    # The widest pair, 100 and 20, does not touch.
    assert levels[0][3] + 3 < masteries[0][2]


def test_governor_gear_is_read_from_the_extras_of_a_profile():
    def item(slot, equipid, *gems):
        return {
            "decoded": {"slot": slot, "level": 16, "rarity": "gold", "tier": 0, "stars": 1},
            "e_pid": slot, "lords_equipment": {"equipid": equipid, "gems": list(gems)},
        }  # fmt: skip

    listed = [item(1, 1016, {"k": 3, "v": 204}, {"k": 1, "v": 205}, {"k": 2, "v": 206}), item(2, 2017), "junk", {}]
    gear = card_renderer.worn_gear({"lords_equip_show": True, "lord_equipment": listed})

    # The charms stand in the order of their sockets.
    assert gear == [
        {"slot": 1, "equipid": 1016, "charms": [205, 206, 204]}, {"slot": 2, "equipid": 2017, "charms": []},
    ]
    # There is no picture of level 16, so the row is left out.
    assert card_renderer.governor_items(gear, card_renderer.AssetDirs()) == []
    # Hidden, not read, and no snapshot at all.
    assert card_renderer.worn_gear({"lords_equip_show": False, "lord_equipment": listed}) == []
    assert card_renderer.worn_gear({"gear_read": False}) == [] and card_renderer.worn_gear(None) == []
