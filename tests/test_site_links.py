"""The bot's public posts lead to the same thing on the web site, in that server's part of it."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from handlers.calendar_handler import build_digest_view
from handlers.gift_announcements import announcement_view
from handlers.kvk_handler import KVKHandler, comparison_view
from handlers.leaderboard_handler import LeaderboardHandler, LeaderboardView
from handlers.ui import OwnedView, site_button
from services.leaderboard_service import BOARDS_BY_TYPE

SITE = "https://kingshot.example"
GUILD = 4242


@pytest.fixture(autouse=True)
def site(monkeypatch):
    monkeypatch.setenv("WEB_PUBLIC_URL", SITE)


def links(view: discord.ui.View) -> dict[str, str]:
    return {
        item.label: item.url for item in view.children if getattr(item, "url", None)
    }


@pytest.mark.asyncio  # a discord View needs a running loop
async def test_a_code_summary_in_a_server_links_to_that_code_on_the_servers_site():
    channel = SimpleNamespace(id=1, guild=SimpleNamespace(id=GUILD))

    assert links(announcement_view("XMAS 25", channel)) == {
        "Add an account": f"{SITE}/me/players",
        "All results": f"{SITE}/s/{GUILD}/codes/XMAS%2025",
    }
    # A channel with no server (the legacy summary channels may be anything) keeps the sign-up only.
    assert links(announcement_view("XMAS", SimpleNamespace(id=1))) == {
        "Add an account": f"{SITE}/me/players"
    }


@pytest.mark.asyncio
async def test_the_daily_calendar_post_links_to_the_servers_calendar():
    view = build_digest_view(795, GUILD)

    assert links(view) == {"Calendar on the site": f"{SITE}/s/{GUILD}/calendar"}
    # The day buttons stay what survives a restart; the link needs no custom_id.
    assert view.is_persistent()
    assert links(build_digest_view(795)) == {}


@pytest.mark.asyncio
async def test_the_leaderboard_links_to_the_site_only_for_what_the_site_shows():
    handler = LeaderboardHandler(object(), object())
    board = BOARDS_BY_TYPE[3]

    own = LeaderboardView(
        handler,
        1,
        board=board,
        kingdom=830,
        guild_id=GUILD,
        server_kingdom=830,
    )
    assert links(own) == {
        "This board on the site": f"{SITE}/s/{GUILD}/rankings?board=3"
    }
    # The link follows the board, and there is one at a time.
    own.board = BOARDS_BY_TYPE[1]
    own._update_controls()
    assert links(own) == {
        "This board on the site": f"{SITE}/s/{GUILD}/rankings?board=1"
    }
    # The site shows the server's own kingdom: another kingdom's board has no page there.
    other = LeaderboardView(
        handler,
        1,
        board=board,
        kingdom=999,
        guild_id=GUILD,
        server_kingdom=830,
    )
    assert links(other) == {}
    # In a DM there is no server to show.
    assert links(LeaderboardView(handler, 1, board=board, kingdom=830)) == {}


@pytest.mark.asyncio
async def test_the_kvk_comparison_links_to_the_servers_kvk_page():
    view = comparison_view(830, 831, 1, f"/s/{GUILD}/kvk?vs=831")

    assert links(view) == {"Open on the site": f"{SITE}/s/{GUILD}/kvk?vs=831"}
    # The other button keeps working after a restart, so the whole view may stay for good.
    assert view.children[0].item.label == "Top alliances and players" and view.is_persistent()


@pytest.mark.asyncio
async def test_an_expired_panel_keeps_its_link_to_the_site():
    view = OwnedView(1)
    view.add_item(discord.ui.Button(label="Next"))
    view.add_item(site_button("On the site", "/me/players"))
    view.message = SimpleNamespace(edit=AsyncMock())

    await view.on_timeout()

    assert [(item.label, item.disabled) for item in view.children] == [
        ("Next", True),
        ("On the site", False),
    ]


@pytest.mark.asyncio
async def test_kvk_links_to_the_site_only_for_the_servers_own_kingdom():
    settings = SimpleNamespace(
        get_settings=AsyncMock(return_value=SimpleNamespace(kingdom_id=830))
    )
    handler = SimpleNamespace(_guild_configuration_service=settings)
    in_server = SimpleNamespace(guild_id=GUILD, guild=SimpleNamespace(id=GUILD))

    async def path(kingdom, *, from_settings=False, interaction=in_server):
        return await KVKHandler._site_path(
            handler, interaction, SimpleNamespace(from_settings=from_settings), kingdom
        )

    assert await path(830, from_settings=True) == f"/s/{GUILD}/kvk"
    assert await path(830) == f"/s/{GUILD}/kvk"
    assert await path(999) is None
    assert (
        await path(830, interaction=SimpleNamespace(guild_id=None, guild=None)) is None
    )
