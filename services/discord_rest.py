"""Discord for the worker: the bot's token over HTTP, without a gateway connection.

The worker (``worker.py``) posts reminders, gift-code summaries, the daily calendar and
update news. A second gateway connection with the same token would receive every event
twice, so it only uses Discord's REST API, through discord.py's own HTTP client (which
keeps to Discord's rate limits).

The handlers that post were written for the bot and ask ``bot.get_channel``,
``bot.guilds``, a channel's server and its roles, and whether the bot may post there
(``channel.permissions_for(guild.me)``). ``RestDiscord`` answers those from a picture of
every server it is in, read over REST when the worker starts and again every
``REFRESH_SECONDS``: the server with its roles, its channels with their permission
overwrites, and the bot's own member. A channel made since the last picture is still
found by ``fetch_channel``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

import discord
from discord.channel import _guild_channel_factory

logger = logging.getLogger(__name__)


class RestDiscord(discord.Client):
    """A ``discord.Client`` that logs in but never connects to the gateway."""

    REFRESH_SECONDS = 10 * 60

    def __init__(self, *, allowed_mentions: discord.AllowedMentions | None = None):
        super().__init__(intents=discord.Intents.none(), allowed_mentions=allowed_mentions)
        self._cleanup_callbacks: list[tuple[str, Callable[[], Awaitable[object]]]] = []
        self._pictured = asyncio.Event()

    # --- what the handlers ask of a bot -------------------------------------------------

    def add_cleanup(self, name: str, callback: Callable[[], Awaitable[object]]) -> None:
        """A step to run on shutdown, as on the bot (``main.DSBot``): last added, first run."""
        self._cleanup_callbacks.append((name, callback))

    async def run_cleanup(self, timeout: float = 15.0) -> None:
        for name, callback in reversed(self._cleanup_callbacks):
            try:
                await asyncio.wait_for(callback(), timeout=timeout)
                logger.info("Shutdown step completed: %s", name)
            except Exception:
                logger.exception("Shutdown step failed: %s", name)

    async def wait_until_ready(self) -> None:
        """Ready once the first picture of the servers is taken."""
        await self._pictured.wait()

    def is_ready(self) -> bool:
        return self._pictured.is_set()

    # --- the picture of the servers -----------------------------------------------------

    async def start_rest(self, token: str) -> None:
        """Log in over HTTP and take the first picture of the servers."""
        await self.login(token)
        await self.refresh_guilds()

    async def refresh_guilds(self) -> int:
        """Read every server the bot is in again; returns how many were read.

        A server that cannot be read this time keeps its previous picture; one the bot
        is no longer in is dropped.
        """
        state = self._connection
        seen: set[int] = set()
        read = 0
        async for partial in self.fetch_guilds(limit=None):
            seen.add(partial.id)
            try:
                guild = await self._read_guild(partial.id)
            except (TimeoutError, discord.HTTPException, OSError) as error:
                logger.warning("Could not read server %s over REST: %s", partial.id, error)
                continue
            state._add_guild(guild)
            read += 1
        for guild in list(state.guilds):
            if guild.id not in seen:
                state._remove_guild(guild)
        self._pictured.set()
        logger.info("Read %s of %s server(s) over Discord's REST API", read, len(seen))
        return read

    async def _read_guild(self, guild_id: int) -> discord.Guild:
        guild = await self.fetch_guild(guild_id, with_counts=False)
        for channel in await self._fetch_channels(guild):
            guild._add_channel(channel)
        if self.user is not None:
            guild._add_member(await guild.fetch_member(self.user.id))
        return guild

    async def _fetch_channels(self, guild: discord.Guild) -> list[discord.abc.GuildChannel]:
        """The server's channels, without those of a type discord.py does not know.

        ``Guild.fetch_channels`` raises ``InvalidData`` for the whole server when Discord
        sends a channel type newer than the library (type 20 appeared in December 2026),
        and nothing can be posted in such a channel anyway.
        """
        channels: list[discord.abc.GuildChannel] = []
        for data in await self.http.get_all_guild_channels(guild.id):
            factory, _ = _guild_channel_factory(data["type"])
            if factory is None:
                logger.debug("Skipping channel %s of unknown type %s", data.get("id"), data["type"])
                continue
            channels.append(factory(guild=guild, state=self._connection, data=data))
        return channels

    async def keep_fresh(self) -> None:
        """Read the servers again every ``REFRESH_SECONDS`` until cancelled."""
        while True:
            await asyncio.sleep(self.REFRESH_SECONDS)
            try:
                await self.refresh_guilds()
            except Exception:
                logger.warning("Could not read the servers again; the last picture stays", exc_info=True)
