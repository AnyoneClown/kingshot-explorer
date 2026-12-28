"""The gift-code panel follows the gift-code channel."""

from types import SimpleNamespace

import discord
import pytest

from handlers.gift_channel import Panel, move_panel, panel_is_there
from handlers.gift_panel import GiftPanelView, panel_buttons
from tests.settings_fakes import EVENTS, GAME_CODES, GUILD, FakeGift, FakeSettings, fake_guild, http_error

THERE = {"gift_panel_channel_id": GAME_CODES, "gift_panel_message_id": 8000}


def message(message_id, author_id, buttons):
    return SimpleNamespace(
        id=message_id, author=SimpleNamespace(id=author_id), components=[SimpleNamespace(children=list(buttons))]
    )


@pytest.mark.asyncio
async def test_the_panel_is_posted_once_and_removed_with_the_channel():
    service, guild = FakeSettings(), fake_guild(GAME_CODES)
    gift = FakeGift(service)
    assert await move_panel(guild, service, gift, GAME_CODES) is Panel.THERE
    # The same channel again: the panel that is there stays.
    assert await move_panel(guild, service, gift, GAME_CODES) is Panel.THERE and gift.posted == [GAME_CODES]
    assert await move_panel(guild, service, gift, None) is Panel.REMOVED
    assert guild.get_channel(GAME_CODES).messages == set()
    assert (service.now.gift_panel_channel_id, service.now.gift_panel_message_id) == (None, None)

    gift.pinned = False
    assert await move_panel(guild, service, gift, GAME_CODES) is Panel.UNPINNED


@pytest.mark.asyncio
async def test_a_panel_that_cannot_be_posted_leaves_the_old_one():
    service, guild = FakeSettings(**THERE), fake_guild(GAME_CODES, EVENTS)
    guild.get_channel(GAME_CODES).messages.add(8000)
    assert await move_panel(guild, service, FakeGift(service, error=http_error()), EVENTS) is Panel.FAILED
    assert guild.get_channel(GAME_CODES).messages == {8000} and service.now.gift_panel_message_id == 8000
    # No such channel, or nobody to post it.
    assert await move_panel(guild, service, FakeGift(service), 1) is Panel.FAILED
    assert await move_panel(guild, service, None, EVENTS) is Panel.FAILED


@pytest.mark.asyncio
async def test_a_deleted_panel_is_noticed_and_one_that_cannot_be_checked_is_left_alone():
    service, guild = FakeSettings(**THERE), fake_guild(GAME_CODES, EVENTS)
    channel = guild.get_channel(GAME_CODES)
    assert await panel_is_there(guild, service, GAME_CODES) is False
    channel.messages.add(8000)
    assert await panel_is_there(guild, service, GAME_CODES) is True
    assert await panel_is_there(guild, service, EVENTS) is False and await panel_is_there(guild, service, 1) is False

    async def refused(message_id):
        raise http_error()  # no Read Message History

    channel.fetch_message = refused
    assert await panel_is_there(guild, service, GAME_CODES) is True


@pytest.mark.asyncio
async def test_a_pinned_panel_from_before_the_bot_remembered_it_is_adopted():
    service, guild = FakeSettings(), fake_guild(GAME_CODES)
    channel = guild.get_channel(GAME_CODES)
    panel = GiftPanelView(None).children
    channel.pinned = [message(1, 77, panel), message(2, guild.me.id, panel_buttons())]
    # Somebody else's message, and a post of the bot that only carries two of the buttons.
    assert await panel_is_there(guild, service, GAME_CODES) is False and service.updates == []
    channel.pinned.append(message(3, guild.me.id, panel))
    assert await panel_is_there(guild, service, GAME_CODES) is True
    assert service.updates == [{"gift_panel_channel_id": GAME_CODES, "gift_panel_message_id": 3}]
    assert service.now.guild_id == GUILD

    async def refused():
        raise http_error(discord.Forbidden)
        yield

    channel.pins = refused
    assert await panel_is_there(guild, FakeSettings(), GAME_CODES) is False
