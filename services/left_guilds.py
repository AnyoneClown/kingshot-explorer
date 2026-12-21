"""Servers the bot was removed from: their settings stay, for the day it is added again."""

from __future__ import annotations

from sqlalchemy import exists

from db.models import DiscordGuild


def bot_has_left(guild_id):
    """SQL condition on a column of server ids: the bot is known to be in that server no more.

    A server without a record in ``discord_guilds`` counts as one the bot is in."""
    return exists().where(DiscordGuild.guild_id == guild_id, DiscordGuild.bot_present.is_(False))
