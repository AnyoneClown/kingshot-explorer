"""The gift-code panel follows the server's gift-code channel.

Whoever sets that channel (``/settings``, the setup form, the web site) calls ``move_panel``
after saving it, so members have the panel's buttons there without another step.
"""

from __future__ import annotations

import logging
from enum import Enum, auto
from typing import Any

import discord

from handlers.gift_panel import PANEL_CODES_ID, PANEL_MINE_ID, remove_panel

logger = logging.getLogger(__name__)


class Panel(Enum):
    """Where the server's gift-code panel ended up."""

    # In the gift-code channel, pinned or there already.
    THERE = auto()
    # In the gift-code channel, but the bot may not pin it.
    UNPINNED = auto()
    # Could not be posted. A panel in the old channel stays, and its buttons keep working.
    FAILED = auto()
    # Taken away: the server has no gift-code channel.
    REMOVED = auto()


async def move_panel(guild: Any, service: Any, gift: Any, channel_id: int | None) -> Panel:
    """Post the panel in the new gift-code channel, or take it away when there is none."""
    if channel_id is None:
        await remove_panel(guild, await service.get_or_create_for_guild(guild.id))
        await service.update_for_guild(guild.id, gift_panel_channel_id=None, gift_panel_message_id=None)
        return Panel.REMOVED
    if await panel_is_there(guild, service, channel_id):
        return Panel.THERE
    channel = guild.get_channel(channel_id)
    if channel is None or not callable(getattr(gift, "post_panel", None)):
        return Panel.FAILED
    try:
        pinned = await gift.post_panel(channel)
    except discord.HTTPException:
        logger.info("Could not post the gift-code panel in channel %s", channel_id, exc_info=True)
        return Panel.FAILED
    return Panel.THERE if pinned else Panel.UNPINNED


async def panel_is_there(guild: Any, service: Any, channel_id: int) -> bool:
    """Whether the server's panel is in its gift-code channel: at most one question to Discord."""
    settings = await service.get_or_create_for_guild(guild.id)
    channel = guild.get_channel(channel_id)
    if channel is None:
        return False
    message_id = getattr(settings, "gift_panel_message_id", None)
    if message_id and getattr(settings, "gift_panel_channel_id", None) == channel_id:
        try:
            await channel.fetch_message(message_id)
        except discord.NotFound:
            return False
        except discord.HTTPException:
            # Unknown is not "gone": a second panel would be worse than a missing button.
            logger.debug("Could not check the gift-code panel in channel %s", channel_id, exc_info=True)
        return True
    if message_id:
        return False
    message_id = await _pinned_panel(channel)
    if message_id is None:
        return False
    await service.update_for_guild(guild.id, gift_panel_channel_id=channel_id, gift_panel_message_id=message_id)
    return True


async def _pinned_panel(channel: Any) -> int | None:
    """A panel that managers posted and pinned before the bot began to remember where it is."""
    me = getattr(getattr(channel, "guild", None), "me", None)
    try:
        async for message in channel.pins():
            if me is not None and message.author.id == me.id and _is_panel(message):
                return message.id
    except discord.HTTPException:
        logger.debug("Could not read the pins of channel %s", getattr(channel, "id", None), exc_info=True)
    return None


def _is_panel(message: Any) -> bool:
    ids = {getattr(item, "custom_id", None) for row in message.components for item in getattr(row, "children", ())}
    return PANEL_CODES_ID in ids and PANEL_MINE_ID in ids
