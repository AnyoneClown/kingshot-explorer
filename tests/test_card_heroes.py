"""Heroes as ``/player`` and ``/scout`` read and mark them."""

import pytest

from services import card_drawing, card_heroes
from services.card_heroes import QUALITY_COLORS, RED_QUALITY, UNKNOWN_QUALITY, HeroGear


@pytest.mark.parametrize("stored, shown, red", [(0, 0, False), (80, 80, False), (100, 100, False), (101, 1, True), (159, 59, True), (200, 100, True)])
def test_gear_past_level_100_is_red_and_counts_from_zero(stored, shown, red):
    item = HeroGear(1011501, stored, 12)

    assert (item.shown_level, item.is_red) == (shown, red)
    assert item.quality_color == (RED_QUALITY if red else QUALITY_COLORS[5])
    assert card_heroes.gear_level_color(item) == (card_drawing.RED_TEXT if red else card_drawing.TEXT)


def test_the_frame_has_the_color_of_the_quality_in_the_item_id():
    for quality, color in QUALITY_COLORS.items():
        assert HeroGear(1010001 + quality * 100, 40).quality_color == color
    assert len(set(QUALITY_COLORS.values())) == 5
    # An id of another form is no quality at all.
    for item_id in (0, 7, 101150, 10115010, 1010001, 1010901):
        assert HeroGear(item_id, 40).quality_color == UNKNOWN_QUALITY


def test_heroes_are_read_in_the_order_of_their_slots():
    heroes = card_heroes.read_heroes([
        {"slot": 2, "id": 50019, "lv": 80, "star": 36},
        "junk",
        {"slot": 1, "id": "50032", "lv": 1, "training_lev": 80, "star": 23, "equipment": [
            {"sid": 2, "eid": 1021501, "slv": 159, "rlv": 12}, {"sid": 1, "eid": 0}, {"sid": 1, "eid": 1011501, "slv": "x"},
        ]},
        {"slot": 3, "id": None},
    ])  # fmt: skip

    assert [hero.hero_id for hero in heroes] == [50032, 50019]
    assert (heroes[0].level, heroes[0].stars) == (80, 23)
    assert heroes[0].gear == (HeroGear(1011501, 0, 0), HeroGear(1021501, 159, 12))
    # Five full stars at most.
    assert heroes[1].stars == 30
    assert card_heroes.read_heroes([]) == () and card_heroes.read_heroes(None) is None


def test_the_level_of_a_hero_in_the_training_camp():
    assert card_heroes.hero_level({"lv": 1, "training_lev": 80}) == 80
    # An older snapshot has the 1 alone: the level is not known.
    assert card_heroes.hero_level({"lv": 1}) == 0
    assert card_heroes.hero_level({"lv": 1, "training_lev": 1}) == 1
    assert card_heroes.hero_level({"lv": 80}) == 80 and card_heroes.hero_level({}) == 0


def test_stars_are_lit_by_parts():
    def lit(parts):
        colors = card_heroes.star_row(parts, 200).getcolors(maxcolors=1 << 16)
        return sum(count for count, color in colors if color == (*card_heroes.GOLD, 255))

    assert card_heroes.star_row(0, 200) is None
    assert 0 < lit(3) < lit(6) < lit(27) < lit(30)
