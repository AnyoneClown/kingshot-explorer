import io
from datetime import UTC, datetime, timedelta

import pytest
from PIL import Image

from services import card_drawing
from services import ping_card_renderer as renderer
from services.calendar_ping_service import PingItem

START = datetime(2026, 12, 24, 14, 30, tzinfo=UTC)


def item(title="Castle Battle", length=timedelta(hours=5), **changes):
    return PingItem("slot", title, "WAR", "castle-battle", START, START + length if length else None, **changes)


@pytest.fixture
def drawn(monkeypatch):
    """Every text put on a card."""
    texts = []
    text = card_drawing.Card.text

    def recording(self, x, y, value, *args, **kwargs):
        texts.append(value)
        return text(self, x, y, value, *args, **kwargs)

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    return texts


def test_a_card_has_the_start_once_and_an_end_for_every_event(drawn):
    renderer.render_ping_card([
        item(), item("Bear Trap 2", timedelta(minutes=30)), item("KvK", timedelta(days=2), estimated=True), item("Gala", None),
    ])

    assert drawn == [
        "14:30 UTC", "Thu, Dec 24",
        "5h", "Castle Battle", "until 19:30",
        "30m", "Bear Trap 2", "until 15:00",
        "2d", "KvK", "until Sat 26, 14:30, date estimated",
        "Gala",
    ]  # fmt: skip


def test_an_unknown_hour_is_said_and_never_shown_as_midnight(drawn):
    unknown = item("KvK", timedelta(days=2), day_precision=True)

    renderer.render_ping_card([unknown, unknown])
    assert drawn == ["Thu, Dec 24", "hour not announced", "KvK", "KvK"]

    drawn.clear()
    renderer.render_ping_card([item(), unknown])
    assert drawn[0] == "14:30 UTC" and drawn[-2:] == ["KvK", "hour not announced"]


def test_a_long_list_is_cut_to_what_discord_shows_whole(drawn):
    image = Image.open(io.BytesIO(renderer.render_ping_card([item()] * 10)))

    assert image.height <= card_drawing.px(332)
    assert drawn.count("Castle Battle") == renderer.MAX_ROWS and drawn[-1] == "and 3 more"
