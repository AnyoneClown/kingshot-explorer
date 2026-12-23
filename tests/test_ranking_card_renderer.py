import io

import pytest
from PIL import Image

from services import card_drawing
from services import ranking_card_renderer as renderer
from services.ranking_card_renderer import RankedRow, VersusSection


def opened(png):
    image = Image.open(io.BytesIO(png))
    image.load()
    return image


def colors(image):
    return {color for _, color in image.convert("RGB").getcolors(maxcolors=1 << 24)}


def height(points):
    return round(points * card_drawing.SCALE)


def rows(count, tag=""):
    return [RankedRow(name=f"Player {index}", value=1000 - index * 10, rank=index + 1, tag=tag) for index in range(count)]


@pytest.fixture
def drawn(monkeypatch):
    """Every text put on a card, with its color and where it starts and ends."""
    texts = []
    text = card_drawing.Card.text

    def recording(self, x, y, value, font, fill, *, anchor="ls"):
        width = text(self, x, y, value, font, fill, anchor=anchor)
        left = x - {"l": 0, "m": width / 2, "r": width}[anchor[0]]
        texts.append((value, fill, left, left + width))
        return width

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    return texts


def leaderboard_height(count, *, unit=False):
    top = renderer.LEADERBOARD_MARGIN + (renderer.LEADERBOARD_UNIT_HEIGHT if unit else 0)
    return height(top + count * renderer.LEADERBOARD_ROW_HEIGHT + renderer.LEADERBOARD_MARGIN)


def test_leaderboard_has_a_row_per_player_and_podium_colors():
    card = opened(renderer.render_leaderboard_card("Kingdom 795 · Personal Power", rows(5), note="power"))

    assert card.width == height(card_drawing.CARD_WIDTH)
    assert card.height == leaderboard_height(5)
    assert set(renderer.PODIUM.values()) <= colors(card)


def test_a_page_of_the_leaderboard_is_no_taller_than_discord_shows_whole():
    many = opened(renderer.render_leaderboard_card("Mystic Trial", rows(40), note="total stages"))
    blank = opened(renderer.render_leaderboard_card("Top", [RankedRow(name="Nobody")]))

    assert many.height == leaderboard_height(renderer.MAX_LEADERBOARD_ROWS, unit=True) <= height(332)
    assert blank.height == leaderboard_height(1)
    assert opened(renderer.render_leaderboard_card("Top", [])).width


def test_the_unit_is_told_once(drawn):
    renderer.render_leaderboard_card("Kingdom 795 · Personal Power", rows(1), note="power")
    assert [value for value, *_ in drawn] == ["1", "1K", "Player 0"]

    drawn.clear()
    renderer.render_leaderboard_card("Kingdom 795 · Mystic Trial", rows(1), note="total stages")
    assert [value for value, *_ in drawn] == ["total stages", "1", "1K", "Player 0"]


def test_long_names_stop_before_the_value_and_ranks_line_up(drawn):
    page = [
        RankedRow(name="TheLongestGovernorNameInTheWholeKingdomOfAll", value=1, text="12,345,678", rank=rank, tag="LONG")
        for rank in (99, 100)
    ]
    renderer.render_leaderboard_card("Top", page)

    (rank, _, _, rank_end), (_, _, value_start, _), (name, _, name_start, name_end) = drawn[:3]
    assert rank == "99" and rank_end == drawn[3][3]
    assert name.endswith("…") and rank_end < name_start and name_end < value_start


def test_ranked_row_values():
    assert RankedRow(name="Mila", value=48_200_000_000).shown_value == "48.2B"
    assert RankedRow(name="Mila", value=5, text="5 pts").shown_value == "5 pts"
    assert RankedRow(name="Mila").shown_value == "–"


def test_versus_card_has_a_block_per_section_and_marks_missing_sides():
    sections = [
        VersusSection("Top players by power", rows_a=rows(5, "AQM"), rows_b=rows(3, "BSN")),
        VersusSection("Top players by kills", rows_a=rows(9), rows_b=None),
        VersusSection("Empty", rows_a=[], rows_b=[]),
    ]

    card = opened(renderer.render_versus_card("Kingdom 795", "Kingdom 830", sections))

    assert [section.row_count for section in sections] == [5, renderer.MAX_VERSUS_ROWS, 1]
    assert card.height == height(renderer.VERSUS_NAMES_HEIGHT + sum(section.height for section in sections))
    assert card.width == height(card_drawing.CARD_WIDTH)
    assert {renderer.SIDE_A, renderer.SIDE_B} <= colors(card)


def test_two_rankings_of_two_kingdoms_fit_one_picture_and_name_each_kingdom_once(drawn):
    full = [VersusSection(title, rows_a=rows(5), rows_b=rows(5)) for title in ("Top players by power", "By kills")]

    card = opened(renderer.render_versus_card("Kingdom 795", "Kingdom 830", full))

    assert card.height <= height(332)
    assert [value for value, color, *_ in drawn if color in (renderer.SIDE_A, renderer.SIDE_B)] == [
        "Kingdom 795", "Kingdom 830",
    ]


def test_the_second_picture_of_a_message_can_go_without_lights(monkeypatch):
    monkeypatch.setattr(card_drawing, "FESTIVE", True)
    sections = [VersusSection("Top alliances by power", rows_a=rows(1), rows_b=rows(1))]

    lit = renderer.render_versus_card("Kingdom 795", "Kingdom 830", sections)
    plain = renderer.render_versus_card("Kingdom 795", "Kingdom 830", sections, lights=False)

    assert opened(lit).size == opened(plain).size and lit != plain


def test_names_in_other_scripts_use_fallback_fonts():
    font = card_drawing.get_font(card_drawing.ROW_SIZE, 500)

    for name in ("Володар Ночі", "王者归来", "한국의전사", "カタナ侍", "Ωmega", "★ Queen ♛"):
        runs = card_drawing.text_runs(name, font)
        assert runs and card_drawing.can_draw(name, font), name
        assert card_drawing.text_width(name, font) > 0
    # Latin and Cyrillic text never leaves the card font.
    for name in ("Sir Lancelot", "Козак Мамай — Ґанок, Їжак"):
        assert card_drawing.text_runs(name, font) == [(font, name)]
    # Characters outside it come from another font.
    assert any(run_font is not font for run_font, _ in card_drawing.text_runs("Mila 王", font))


def test_decorated_letters_are_drawn_as_the_plain_ones():
    font = card_drawing.get_font(card_drawing.ROW_SIZE, 500)

    assert card_drawing.text_runs("𝕯𝖆𝖗𝖐 𝓛𝓸𝓻𝓭", font) == [(font, "Dark Lord")]


def test_a_name_no_font_can_draw_gives_way_to_its_id(monkeypatch):
    drawn = []
    text = card_drawing.Card.text
    monkeypatch.setattr(
        card_drawing.Card, "text", lambda self, x, y, value, *args, **kwargs: drawn.append(value) or text(self, x, y, value, *args, **kwargs)
    )
    font = card_drawing.get_font(card_drawing.ROW_SIZE, 500)
    card = card_drawing.Card(60)

    # A few digits left of a name do not tell who it is either.
    assert card_drawing.can_draw("محمد12", font) is False and card_drawing.can_draw("★ 7 ★", font)
    card.name(10, 20, "Mila", font, 200, tag="AQM", stand_in="ID 7")
    card.name(10, 20, "محمد12", font, 200, tag="ARB", stand_in="ID 7")
    card.name(10, 20, "राजा", font, 200, tag="HIN")
    card.name(10, 20, "🔥", font, 200)

    assert drawn == ["[AQM] Mila", "[ARB] ID 7", "[HIN]", "–"]


def test_characters_no_font_has_are_dropped_instead_of_drawn_as_boxes():
    font = card_drawing.get_font(card_drawing.ROW_SIZE, 500)

    assert "".join(run for _, run in card_drawing.text_runs("Ragnar 🔥 the Bold", font)) == "Ragnar the Bold"
    assert "".join(run for _, run in card_drawing.text_runs("A‍️B", font)) == "AB"
    assert card_drawing.can_draw("🔥🔥", font) is False
    assert card_drawing.text_runs("", font) == []
    # A row whose name cannot be drawn at all keeps its place.
    card = opened(renderer.render_leaderboard_card("Top", [RankedRow(name="🔥🔥", value=5, tag="AQM")]))
    assert card.height == leaderboard_height(1)


def test_compact_numbers_and_number_parsing():
    assert card_drawing.compact_number(48_200_000_000) == "48.2B"
    assert card_drawing.compact_number("532,000,000") == "532M"
    assert card_drawing.compact_number(18_250) == "18.25K"
    assert card_drawing.compact_number(950) == "950"
    assert card_drawing.compact_number(None) == "–"
    assert card_drawing.as_number("1,234") == 1234.0
    assert card_drawing.as_number(True) is None and card_drawing.as_number("n/a") is None

