import io
from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image

from services import card_drawing
from services import ping_card_renderer as renderer
from services.calendar_ping_service import PingItem

START = datetime(2026, 12, 28, 10, tzinfo=UTC)
NOW = START - timedelta(minutes=10)


def item(title="Castle Battle", hours=12, *, art="castle-battle", category="WAR", **changes):
    end = None if hours is None else START + timedelta(hours=hours)
    return PingItem("id", title, category, art, changes.pop("start", START), end, **changes)


def opened(png):
    image = Image.open(io.BytesIO(png))
    image.load()
    return image


@pytest.fixture
def texts(monkeypatch):
    """Every text the card draws, in order."""
    drawn = []
    text = card_drawing.Card.text

    def recording(self, x, baseline, value, font, fill, **kwargs):
        drawn.append(value)
        return text(self, x, baseline, value, font, fill, **kwargs)

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    return drawn


@pytest.mark.parametrize(
    "ping, run",
    [
        (item(hours=12), "until 22:00 UTC, 12 hours"),
        (item(hours=0.5), "until 10:30 UTC, 30 minutes"),
        (item(hours=1.5), "until 11:30 UTC, 1 hour 30 minutes"),
        # From a day on, the date; the last full day when it ends at the reset.
        (item(hours=62), "until Wed 30, 2 days 14 hours"),
        (item(hours=70), "until Thu 31, 08:00 UTC, 2 days 22 hours"),
        (item(hours=14 + 24 * 11), "until Jan 8, 11 days 14 hours"),
        (item(hours=None), "the end is not announced yet"),
        (item(hours=12, day_precision=True), "the hour is not announced yet"),
    ],
)
def test_a_row_says_when_the_event_ends_and_how_long_it_runs(ping, run):
    assert renderer._run(ping, NOW) == run


def test_one_event_gets_a_large_row_and_the_header_its_time(texts):
    card = opened(renderer.render_ping_card([item(estimated=True)], NOW))

    assert card.size == (
        card_drawing.px(card_drawing.CARD_WIDTH),
        card_drawing.px(card_drawing.HEADER_HEIGHT + renderer.LARGE_ROW_HEIGHT),
    )
    # No countdown: the post stays in the channel after the event began.
    assert texts == ["Mon, Dec 28 · 10:00 UTC", "Castle Battle", "EST.", "until 22:00 UTC, 12 hours"]
    texts.clear()

    renderer.render_ping_card([item(day_precision=True)], NOW)
    assert texts[0] == "Mon, Dec 28"


def test_events_of_one_ping_share_a_card_up_to_a_limit(texts):
    six = opened(renderer.render_ping_card([item(f"Event {index}") for index in range(6)], NOW))
    assert six.height == card_drawing.px(card_drawing.HEADER_HEIGHT + 6 * renderer.ROW_HEIGHT + 4)
    assert [text for text in texts if text.startswith("Event")] == [f"Event {index}" for index in range(6)]
    texts.clear()

    renderer.render_ping_card([item(f"Event {index}") for index in range(10)], NOW)
    assert sum(text.startswith("Event") for text in texts) == renderer.MAX_ROWS and texts[-1] == "and 2 more"


def test_downloaded_artwork_is_used_for_an_event_without_a_bundled_picture():
    buffer = io.BytesIO()
    Image.new("RGBA", (60, 40), (255, 0, 255, 255)).save(buffer, format="PNG")
    unknown = item("Brand New Festival", art="brand-new-festival", category="SPECIAL")

    def shows_it(png):
        return (255, 0, 255) in {color for _, color in opened(png).getcolors(maxcolors=1 << 24)}

    assert shows_it(renderer.render_ping_card([unknown], NOW, {"brand-new-festival": buffer.getvalue()}))
    assert shows_it(renderer.render_ping_card([unknown, item()], NOW, extra_icons={"brand-new-festival": buffer.getvalue()}))
    # Without it, or when it cannot be read, a lettered tile.
    assert not shows_it(renderer.render_ping_card([unknown], NOW))
    assert not shows_it(renderer.render_ping_card([unknown], NOW, {"brand-new-festival": b"not a png"}))
    # A bundled picture wins.
    assert not shows_it(renderer.render_ping_card([item()], NOW, {"castle-battle": buffer.getvalue()}))


def test_artwork_fills_its_tile():
    for art in ("castle-battle", renderer.BEAR_ART, "brand-new-festival"):
        assert max(renderer.artwork(item(art=art), 120).size) == 120
