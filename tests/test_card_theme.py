import re

import discord

from services import card_drawing, card_theme
from services.card_theme import CHRISTMAS, CLASSIC, resolve_theme


def colors(card):
    return {color for _, color in card.image.getcolors(maxcolors=1 << 24)}


def test_the_theme_is_picked_by_name_and_falls_back_to_the_default():
    default = card_theme.THEMES[card_theme.DEFAULT_THEME]

    assert resolve_theme(None) is default and resolve_theme("  ") is default
    assert resolve_theme(" Classic ") is CLASSIC and resolve_theme("christmas") is CHRISTMAS
    assert resolve_theme("halloween") is default


def test_the_classic_theme_keeps_discords_own_embed_colors():
    assert CLASSIC.embed_success == discord.Color.green().value
    assert CLASSIC.embed_warning == discord.Color.orange().value
    assert CLASSIC.embed_error == discord.Color.red().value
    assert CLASSIC.embed_info == discord.Color.blue().value
    assert CLASSIC.embed_neutral == discord.Color.blurple().value


def test_every_theme_tells_its_status_colors_apart():
    for theme in card_theme.THEMES.values():
        assert len({theme.good, theme.amber, theme.red, theme.blue, theme.muted, theme.text}) == 6
        assert len({theme.embed_success, theme.embed_warning, theme.embed_error, theme.embed_info}) == 4


def test_the_everyday_cards_wear_the_night_colors_of_the_site():
    css = (card_drawing.ROOT_DIR / "web" / "src" / "styles.css").read_text(encoding="utf-8")
    night = {
        name: tuple(bytes.fromhex(dark))
        for name, dark in re.findall(r"--([a-z-]+): light-dark\(#[0-9a-f]{6}, #([0-9a-f]{6})\)", css)
    }
    pairs = {
        "background": "bg", "today_tint": "surface", "track": "raised", "line": "line", "text": "text",
        "muted": "muted", "good": "good", "amber": "warn", "red": "bad", "blue": "ice",
    }  # fmt: skip

    assert {field: getattr(CLASSIC, field) for field in pairs} == {field: night[name] for field, name in pairs.items()}


def test_every_theme_is_readable():
    """WCAG's 4.5:1 for every color that text is drawn in, on the card and on a raised tile."""

    def luminance(color):
        parts = [(part / 255 + 0.055) / 1.055 for part in color]
        return sum(weight * part**2.4 for weight, part in zip((0.2126, 0.7152, 0.0722), parts, strict=True))

    for theme in card_theme.THEMES.values():
        for under in (theme.background, theme.today_tint, theme.pill):
            for field in ("text", "muted", "good", "amber", "red", "blue", "special"):
                light, dark = luminance(getattr(theme, field)), luminance(under)
                assert (light + 0.05) / (dark + 0.05) >= 4.5, (theme.name, field, under)


def test_decoration_never_paints_a_status_color():
    # Cards are read by color: an empty card, whatever its size, must not show any.
    status = {card_drawing.GOOD, card_drawing.AMBER, card_drawing.RED, card_drawing.BLUE}
    for height in (34, 60, 190, 380):
        card = card_drawing.Card(height)
        card.header(0, "Title", count=3, note="note")

        assert card.image.size == (card_drawing.px(card_drawing.CARD_WIDTH), card_drawing.px(height))
        assert not status & colors(card)


def test_decoration_stays_in_the_header(monkeypatch):
    """Anything scattered behind text reads as punctuation."""
    monkeypatch.setattr(card_drawing, "FESTIVE", True)
    decorated, plain, headless = card_drawing.Card(120), card_drawing.Card(120, lights=False), card_drawing.Card(120)
    decorated.header(0, "Title")
    plain.header(0, "Title")

    under_header = (0, card_drawing.px(card_drawing.HEADER_HEIGHT) + 2, *decorated.image.size)
    assert {color for _, color in decorated.image.crop(under_header).getcolors()} == {card_drawing.BACKGROUND}
    assert colors(headless) == {card_drawing.BACKGROUND}
    # The second picture of a message has a header without the lights.
    assert len(colors(plain)) < len(colors(decorated))


def test_bars_keep_their_color_and_have_smooth_corners():
    card = card_drawing.Card(80)
    card.bar(12, 40, 200, 6, card_drawing.GOOD)
    card.bar(12, 50, 1, 6, card_drawing.RED)
    card.dot(20, 65, 4, card_drawing.BLUE)

    assert {card_drawing.GOOD, card_drawing.RED, card_drawing.BLUE} <= colors(card)
    corner = card.image.crop((card_drawing.px(12), card_drawing.px(40), card_drawing.px(15), card_drawing.px(43)))
    steps = {color for _, color in corner.getcolors()} - {card_drawing.GOOD, card_drawing.BACKGROUND}
    assert len(steps) >= 4


def test_a_header_never_draws_its_parts_over_each_other(monkeypatch):
    drawn = []
    text = card_drawing.Card.text

    def recording(self, x, y, value, font, fill, *, anchor="ls"):
        width = text(self, x, y, value, font, fill, anchor=anchor)
        drawn.append((x - {"l": 0, "m": width / 2, "r": width}[anchor[0]], width, value))
        return width

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    for title, note in (
        ("This week", "Dec 21 – Dec 27, game time (UTC)"),
        ("Alliance Championship Points, all kingdoms", "championship points"),
        ("Alliance Championship Points of all kingdoms of this season", "points"),
    ):
        drawn.clear()
        card_drawing.Card(60).header(0, title, card_drawing.GOOD, count="78 accounts", note=note)
        drawn.sort()
        assert drawn[0][0] >= card_drawing.PADDING
        for (left, width, _), (following, _, _) in zip(drawn, drawn[1:]):
            assert left + width + 4 <= following
        assert drawn[-1][0] + drawn[-1][1] <= card_drawing.CARD_WIDTH - card_drawing.PADDING


def _luminance(color: int) -> float:
    def channel(value: int) -> float:
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    red, green, blue = (channel(color >> shift & 0xFF) for shift in (16, 8, 0))
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(first: int, second: int) -> float:
    lighter, darker = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def test_every_embed_color_shows_in_both_discord_themes():
    # The accent bar of an embed sits on Discord's light (0xF2F3F5) or dark (0x2B2D31)
    # embed background; a color too close to either one makes the bar vanish.
    for theme in card_theme.THEMES.values():
        for name in ("success", "warning", "error", "info", "neutral", "highlight"):
            color = getattr(theme, f"embed_{name}")
            for background in (0xF2F3F5, 0x2B2D31):
                assert _contrast(color, background) >= 1.4, (theme.name, name, hex(background))
