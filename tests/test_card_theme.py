import io
from datetime import UTC, date, datetime

import discord
import pytest
from PIL import Image

from handlers.ui import EmbedColors, build_status_embed
from services import card_drawing, card_theme
from services.card_theme import CHRISTMAS, CLASSIC, named_theme, seasonal_theme

BOTH = pytest.mark.parametrize("theme", [CHRISTMAS, CLASSIC], ids=lambda theme: theme.name)


@pytest.fixture
def wear(monkeypatch):
    """Fix the theme, as ``BOT_THEME`` does; None leaves it to the date."""

    def choose(theme):
        monkeypatch.setattr(card_theme, "CHOSEN_THEME", theme)

    return choose


@pytest.fixture
def clock(monkeypatch):
    """Set the time the theme is decided by."""

    def set_to(moment):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return moment.astimezone(tz)

        monkeypatch.setattr(card_theme, "datetime", Clock)

    return set_to


def colors(card):
    return {color for _, color in card.image.getcolors(maxcolors=1 << 24)}


def test_the_theme_is_picked_by_name_and_an_unknown_one_leaves_it_to_the_date(caplog):
    assert named_theme(None) is None and named_theme("  ") is None
    assert named_theme(" Classic ") is CLASSIC and named_theme("christmas") is CHRISTMAS
    assert not caplog.records
    assert named_theme("halloween") is None
    assert "halloween" in caplog.text


@pytest.mark.parametrize(
    "day, theme",
    [
        (date(2026, 11, 30), CLASSIC),
        (date(2026, 12, 1), CHRISTMAS),
        (date(2026, 12, 31), CHRISTMAS),
        (date(2027, 1, 1), CHRISTMAS),
        (date(2027, 1, 7), CHRISTMAS),
        (date(2027, 1, 8), CLASSIC),
        (date(2027, 7, 1), CLASSIC),
    ],
)
def test_christmas_lasts_from_the_first_of_december_to_the_seventh_of_january(day, theme):
    assert seasonal_theme(day) is theme


def test_a_running_bot_changes_its_look_at_midnight_utc(wear, clock):
    wear(None)
    clock(datetime(2027, 1, 7, 23, 59, tzinfo=UTC))
    assert tuple(card_drawing.GOOD) == CHRISTMAS.good
    assert card_drawing.Card(60).decorated
    assert EmbedColors.INFO.value == CHRISTMAS.embed_info
    assert build_status_embed(title="t", description="d").color.value == CHRISTMAS.embed_info

    clock(datetime(2027, 1, 8, tzinfo=UTC))
    assert tuple(card_drawing.GOOD) == CLASSIC.good
    card = card_drawing.Card(60)
    assert not card.decorated and colors(card) == {CLASSIC.background}
    assert EmbedColors.INFO.value == CLASSIC.embed_info
    assert build_status_embed(title="t", description="d").color.value == CLASSIC.embed_info


def test_a_chosen_theme_wins_over_the_date(wear, clock):
    clock(datetime(2026, 12, 25, tzinfo=UTC))
    wear(CLASSIC)
    assert card_theme.active_theme() is CLASSIC
    clock(datetime(2027, 7, 1, tzinfo=UTC))
    wear(CHRISTMAS)
    assert card_theme.active_theme() is CHRISTMAS


def test_a_theme_color_behaves_like_the_tuple_it_stands_for(wear):
    wear(CLASSIC)
    good = card_theme.ThemeColor("good")
    assert good == CLASSIC.good and good == card_drawing.GOOD and good != card_drawing.RED
    assert good in {CLASSIC.good} and CLASSIC.good in {good}
    assert (*good, 255) == (*CLASSIC.good, 255) and good[0] == CLASSIC.good[0] and len(good) == 3
    assert card_drawing.rgb(good) is not good and card_drawing.rgb(good) == CLASSIC.good


def test_the_classic_theme_keeps_discords_own_embed_colors():
    assert CLASSIC.embed_success == discord.Color.green().value
    assert CLASSIC.embed_warning == discord.Color.orange().value
    assert CLASSIC.embed_error == discord.Color.red().value
    assert CLASSIC.embed_info == discord.Color.blue().value
    assert CLASSIC.embed_neutral == discord.Color.blurple().value


def test_every_theme_tells_its_status_colors_apart():
    for theme in card_theme.THEMES.values():
        assert len({theme.good, theme.amber, theme.red, theme.blue, theme.lilac, theme.muted, theme.text}) == 7
        assert len({theme.embed_success, theme.embed_warning, theme.embed_error, theme.embed_info}) == 4


@BOTH
def test_decoration_never_paints_a_status_color(wear, theme):
    # Cards are read by color: an empty card, whatever its size, must not show any.
    wear(theme)
    status = {theme.good, theme.amber, theme.red, theme.blue}
    for height in (34, 60, 190, 380):
        card = card_drawing.Card(height)
        card.header(0, "Title", card_drawing.MUTED, count=3, note="note")

        assert card.image.size == (card_drawing.px(card_drawing.CARD_WIDTH), card_drawing.px(height))
        assert not status & colors(card)


def test_snow_and_lights_stay_in_the_header(wear):
    wear(CHRISTMAS)
    decorated, plain = card_drawing.Card(200), card_drawing.Card(200, decorated=False)
    width, height = decorated.image.size
    header, below = (0, 0, width, card_drawing.px(card_drawing.HEADER_HEIGHT)), card_drawing.px(card_drawing.HEADER_HEIGHT)

    assert decorated.image.crop(header).tobytes() != plain.image.crop(header).tobytes()
    assert (
        decorated.image.crop((0, below, width, height)).tobytes() == plain.image.crop((0, below, width, height)).tobytes()
    )
    # The empty panel is a fade and nothing else: every row has one color.
    assert all(len(plain.image.crop((0, y, width, y + 1)).getcolors()) == 1 for y in range(0, height, 25))


@BOTH
def test_value_bars_and_marks_keep_their_color(wear, theme):
    wear(theme)
    card = card_drawing.Card(80)
    card.bar(12, 40, 200, 6, card_drawing.GOOD)
    # However small, a value is visible.
    card.bar(12, 50, 0.2, 6, card_drawing.AMBER)
    card.won(12, 60, 16, card_drawing.BLUE, radius=4)
    card.lost(40, 60, 16, card_drawing.RED, radius=4)

    assert {theme.good, theme.amber, theme.blue, theme.red} <= colors(card)


@BOTH
def test_a_win_and_a_loss_differ_by_shape_too(wear, theme):
    wear(theme)
    card = card_drawing.Card(60)
    card.won(12, 36, 22, card_drawing.GOOD, radius=5)
    card.lost(52, 36, 22, card_drawing.GOOD, radius=5)
    px = card_drawing.px

    def filled(left):
        area = card.image.crop((px(left), px(36), px(left + 22), px(58)))
        counts = {color: count for count, color in area.getcolors(maxcolors=1 << 16)}
        return counts[theme.good] / (area.width * area.height)

    assert filled(12) > 0.5 and filled(52) < 0.3


@BOTH
def test_only_an_estimated_date_is_striped(wear, theme):
    wear(theme)
    card = card_drawing.Card(80, decorated=False)
    card.bar(12, 40, 100, 9, card_drawing.GOOD, radius=2.5)
    card.striped_bar(12, 60, 100, 9, card_drawing.GOOD, radius=2.5)

    def middle_row(y):
        row = card_drawing.px(y)
        area = card.image.crop((card_drawing.px(20), row, card_drawing.px(100), row + 1))
        return {color for _, color in area.getcolors()}

    assert middle_row(44.5) == {theme.good}
    assert len(middle_row(64.5)) > 3


def test_rounded_corners_are_smooth(wear):
    wear(CLASSIC)
    card = card_drawing.Card(60)
    card.box(12, 10, 40, 40, card_drawing.GOOD, radius=10)
    # Between the panel and the color there are steps, not a staircase.
    corner = card.image.crop((card_drawing.px(12), card_drawing.px(10), card_drawing.px(22), card_drawing.px(20)))
    assert len(corner.getcolors(maxcolors=1 << 16)) > 8


def test_a_card_is_a_png(wear):
    wear(CLASSIC)
    with Image.open(io.BytesIO(card_drawing.Card(40).png())) as image:
        assert image.format == "PNG" and image.size == (1100, 100)


def _luminance(color: tuple[int, int, int]) -> float:
    def channel(value: int) -> float:
        share = value / 255
        return share / 12.92 if share <= 0.03928 else ((share + 0.055) / 1.055) ** 2.4

    red, green, blue = (channel(value) for value in color)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(first: tuple[int, int, int], second: tuple[int, int, int]) -> float:
    lighter, darker = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


@BOTH
def test_the_colors_of_a_theme_can_be_read(theme):
    # Text, on the panel and on the column of today.
    for ink in (theme.text, theme.muted, theme.red_text):
        assert _contrast(ink, theme.background) >= 4.5
    assert _contrast(theme.muted, theme.today_tint) >= 4.5
    # Bars; that of an ended event is dimmer but still there.
    for color in (theme.good, theme.amber, theme.red, theme.blue, theme.lilac, theme.special):
        assert _contrast(color, theme.background) >= 3
        assert _contrast(card_drawing.mix(color, theme.background, theme.ended), theme.background) >= 1.25
    # Won and lost differ in brightness, for eyes that do not tell green from red.
    assert _contrast(theme.good, theme.red) >= 1.8


def test_every_embed_color_shows_in_both_discord_themes():
    # The accent bar of an embed sits on Discord's light (0xF2F3F5) or dark (0x2B2D31)
    # embed background; a color too close to either one makes the bar vanish.
    for theme in card_theme.THEMES.values():
        for name in ("success", "warning", "error", "info", "neutral", "highlight"):
            color = discord.Color(getattr(theme, f"embed_{name}")).to_rgb()
            for background in (0xF2F3F5, 0x2B2D31):
                assert _contrast(color, discord.Color(background).to_rgb()) >= 1.4, (theme.name, name, hex(background))
