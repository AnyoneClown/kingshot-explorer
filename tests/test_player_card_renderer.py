import io
from pathlib import Path

import pytest
from PIL import Image

from services import card_drawing, hero_lineup
from services import player_card_renderer as renderer

IMAGES = Path(__file__).resolve().parents[1] / "images"


@pytest.fixture(autouse=True)
def fresh_cache():
    hero_lineup.clear_caches()
    yield
    hero_lineup.clear_caches()


@pytest.fixture
def drawn(monkeypatch):
    """Every text put on a card, with its color."""
    texts = []
    text = card_drawing.Card.text

    def recording(self, x, y, value, font, fill, **kwargs):
        texts.append((value, fill))
        return text(self, x, y, value, font, fill, **kwargs)

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    return texts


def _png(path: Path, color=(255, 0, 0, 255), size=(4, 4)) -> None:
    Image.new("RGBA", size, color).save(path)


def _assets(tmp_path: Path) -> renderer.AssetDirs:
    dirs = {name: tmp_path / name for name in ("heroes", "hero_gear", "governor_gear", "charms")}
    for directory in dirs.values():
        directory.mkdir()
    return renderer.AssetDirs(**dirs)


def opened(card):
    image = Image.open(io.BytesIO(card.png))
    image.load()
    return image


def colors(image):
    return {color for _, color in image.convert("RGB").getcolors(maxcolors=1 << 24)}


def equipment(*pieces):
    return [
        {"sid": slot, "eid": 1001501 + slot * 10000, "slv": level, "rlv": mastery}
        for slot, (level, mastery) in enumerate(pieces, 1)
    ]


def hero(hero_id=50024, slot=1, **changes):
    values = {
        "slot": slot, "id": hero_id, "lv": 80, "star": 30, "exclusive_equip": 1050024, "exclusive_equip_lv": 10,
        "equipment": equipment((200, 20), (179, 0), (100, 0), (45, 0)),
    }  # fmt: skip
    return {**values, **changes}


GEAR = [{"slot": slot, "equipid": slot * 1000 + 8, "charms": [201, 201, 212]} for slot in range(1, 7)]


def test_documented_gear_and_charm_ids_map_to_shipped_artwork():
    assert (IMAGES / "gear" / "1005.png").is_file()
    assert (IMAGES / "charms" / "201.png").is_file()
    for slot in range(1, 7):
        assert (IMAGES / "gear" / f"0{slot}.png").is_file()  # empty-slot silhouettes
        assert all((IMAGES / "gear" / f"{slot}00{tier}.png").is_file() for tier in range(1, 9))
    for troop in (1, 2, 3):
        assert all((IMAGES / "charms" / f"{troop}{level:02d}.png").is_file() for level in range(1, 23))

    card = renderer.render_player_card([], [{"slot": 1, "equipid": 1005, "charms": [201, 201, 201]}])

    assert card.gear_drawn == 1 and card.heroes_drawn == 0


def test_charm_level_is_inferred_from_id():
    assert renderer.charm_level(201) == 1
    assert renderer.charm_level("322") == 22
    assert renderer.charm_level(300) is None
    assert renderer.charm_level(5) is None
    assert renderer.charm_level(None) is None


def test_the_card_is_as_wide_as_the_others_and_no_taller_than_discord_shows_whole():
    lineup = [hero(hero_id, slot) for slot, hero_id in enumerate((50032, 50015, 50031, 50024, 50019), 1)]
    heroes, gear, both = (
        opened(renderer.render_player_card(*parts)) for parts in ((lineup, None), (None, GEAR), (lineup, GEAR))
    )

    assert {heroes.width, gear.width, both.width} == {card_drawing.px(card_drawing.CARD_WIDTH)}
    assert heroes.height <= card_drawing.px(300) and both.height <= card_drawing.px(345)
    assert gear.height < heroes.height < both.height


def test_levels_are_written_the_way_the_game_shows_them(drawn):
    renderer.render_player_card([hero()], GEAR)

    # +179 is +79 of the red stage; a weapon's level is gold; mastery only where there is one.
    assert drawn[:6] == [
        ("10", hero_lineup.GOLD),
        ("+100", card_drawing.RED),
        ("Lv 20", card_drawing.MUTED),
        ("+79", card_drawing.RED),
        ("+100", card_drawing.TEXT),
        ("+45", card_drawing.TEXT),
    ]
    assert [text for text, _ in drawn[6:9]] == ["1", "1", "12"]


def test_a_hero_level_is_told_only_when_it_is_not_the_maximum(drawn):
    def levels(**changes):
        drawn.clear()
        renderer.render_player_card([{"id": 50024, **changes}], None)
        return [text for text, _ in drawn]

    assert levels(lv=80) == [] and levels() == []
    assert levels(lv=64) == ["Lv 64"]
    # A hero in the training camp reports lv 1 and its real level in training_lev.
    assert levels(lv=1, training_lev=80) == []
    # An older snapshot has the 1 without it: the level is not known, and is not "1".
    assert levels(lv=1) == [] and levels(lv=1, training_lev=1) == ["Lv 1"]


def test_missing_gear_leaves_its_place_and_rows_nobody_has_are_left_out(drawn):
    bare = opened(renderer.render_player_card([hero(star=0, exclusive_equip=None, equipment=[])], None))
    assert drawn == []
    armed = opened(renderer.render_player_card([hero(equipment=[])], None))
    boots_only = opened(renderer.render_player_card([hero(equipment=[{"sid": 4, "eid": 1041501, "slv": 45}])], None))

    assert bare.height < armed.height < boots_only.height
    assert [text for text, _ in drawn] == ["10", "10", "+45"]


def test_hidden_or_empty_gear_draws_nothing(tmp_path):
    assets = _assets(tmp_path)

    assert renderer.governor_items([], assets) == []
    assert renderer.governor_items([{"slot": 0, "equipid": 0, "charms": []}], assets) == []
    assert renderer.render_player_card([], [], assets) == renderer.PlayerCard(None)
    assert renderer.render_player_card(None, None, assets).png is None


def test_governor_gear_is_read_from_the_extras_of_a_profile():
    def item(slot, equipid, *gems):
        return {
            "decoded": {"slot": slot, "level": 16, "rarity": "gold", "tier": 0, "stars": 1},
            "e_pid": slot, "lords_equipment": {"equipid": equipid, "gems": list(gems)},
        }  # fmt: skip

    listed = [item(1, 1016, {"k": 3, "v": 204}, {"k": 1, "v": 205}, {"k": 2, "v": 206}), item(2, 2017), "junk", {}]
    gear = renderer.worn_gear({"lords_equip_show": True, "lord_equipment": listed})

    # The charms stand in the order of their sockets.
    assert gear == [
        {"slot": 1, "equipid": 1016, "charms": [205, 206, 204]}, {"slot": 2, "equipid": 2017, "charms": []},
    ]
    # There is no picture of level 16, so the row is left out instead of showing empty slots.
    assert renderer.governor_items(gear, renderer.AssetDirs()) == []
    # Hidden, not read, and no snapshot at all.
    assert renderer.worn_gear({"lords_equip_show": False, "lord_equipment": listed}) == []
    assert renderer.worn_gear({"gear_read": False}) == [] and renderer.worn_gear(None) == []


def test_unknown_gear_and_charm_ids_are_skipped_gracefully(tmp_path):
    assets = _assets(tmp_path)
    _png(assets.governor_gear / "1005.png", (10, 200, 10, 255))
    _png(assets.governor_gear / "03.png", (90, 90, 90, 255))
    _png(assets.charms / "201.png", (10, 10, 200, 255))
    gear = [
        {"slot": 1, "equipid": 1005, "charms": [201, 999, "bad"]},
        {"slot": 3, "equipid": 0, "charms": [201]},  # nothing worn -> silhouette, charm still shown
        {"slot": 7, "equipid": 1005},  # invalid slot
        {"slot": None, "equipid": 1005},
        "bad-row",
    ]

    items = renderer.governor_items(gear, assets)
    card = renderer.render_player_card(None, gear, assets)

    assert [item.item_id for item in items] == [1005, None, None, None, None, None]
    assert items[0].charms == (201, 999, None) and items[2].charms == (201, None, None)
    assert card.gear_drawn == 1
    assert {(10, 200, 10), (90, 90, 90), (10, 10, 200)} <= colors(opened(card))
    # One item without a picture leaves the row out: its empty slot would say that nothing is worn.
    assert renderer.governor_items([*gear, {"slot": 2, "equipid": 2999, "charms": [777]}], assets) == []


def test_render_is_pure_and_reuses_decoded_artwork(tmp_path, monkeypatch):
    assets = _assets(tmp_path)
    _png(assets.heroes / "50024.png", (200, 10, 10, 255), size=(137, 241))
    _png(assets.hero_gear / "1050024.png", (240, 180, 0, 255), size=(128, 128))
    _png(assets.governor_gear / "1005.png", (10, 200, 10, 255), size=(128, 128))
    _png(assets.charms / "201.png", (10, 10, 200, 255), size=(128, 128))
    heroes = [hero(equipment=[])]
    gear = [{"slot": 1, "equipid": 1005, "charms": [201, 201]}]
    reads = []
    original_open = hero_lineup.Image.open
    monkeypatch.setattr(hero_lineup.Image, "open", lambda path: reads.append(Path(path).name) or original_open(path))

    first = renderer.render_player_card(heroes, gear, assets)
    decoded_once = [name for name in sorted(reads) if not name.startswith("0")]
    count = len(reads)
    second = renderer.render_player_card(heroes, gear, assets)

    assert first == second
    assert first.heroes_drawn == 1 and first.gear_drawn == 1
    assert decoded_once == ["1005.png", "1050024.png", "201.png", "50024.png"]
    assert len(reads) == count  # second render decoded nothing


def test_a_hero_without_artwork_keeps_its_place_in_the_lineup(tmp_path, drawn):
    assets = _assets(tmp_path)
    (assets.heroes / "50001.png").write_bytes(b"not a png")
    _png(assets.heroes / "50002.png", (200, 40, 40, 255), size=(137, 241))

    card = renderer.render_player_card(
        [{"id": 50001}, {"id": 99999, "lv": 12}, {"id": 50002}, {"id": None}, "x"], None, assets
    )

    assert card.heroes_drawn == 3 and drawn == [("Lv 12", card_drawing.TEXT)]
    assert (200, 40, 40) in colors(opened(card))
