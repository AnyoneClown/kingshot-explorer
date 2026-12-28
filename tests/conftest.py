from types import SimpleNamespace

import pytest

from handlers import command_mentions, kingdom_default


@pytest.fixture
def gift_cards(monkeypatch):
    """Record what every gift-code result card would show instead of drawing it."""
    drawn = []

    def fake_render(stats, **options):
        drawn.append(SimpleNamespace(stats=stats, **options))
        return b"\x89PNG\r\n\x1a\n card"

    monkeypatch.setattr("services.gift_card_renderer.render_redemption_card", fake_render)
    return drawn


@pytest.fixture(autouse=True)
def _no_known_command_ids():
    """Command IDs are kept for the whole process: a test must not see those of another one."""
    command_mentions.forget()
    yield
    command_mentions.forget()


@pytest.fixture(autouse=True)
def _no_server_setup():
    """The bot hands its setup form to ``kingdom_default`` once for the whole process."""
    kingdom_default.use_setup(None)
    yield
    kingdom_default.use_setup(None)
