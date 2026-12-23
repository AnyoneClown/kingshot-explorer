"""Posts an alliance's in-game notice in its Discord server, in the server's languages.

A manager picks one alliance of the server's kingdom and a channel in ``/settings``. The
worker reads that alliance's current notice from the KingShot Data API (one read, no
membership in the alliance needed) and posts each new one: once in every language the
server's chat is translated between, and the original when it is in none of them. The
game's API gives only the current notice, so one that was replaced between two readings
is never seen.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import aiohttp
import discord

from config.logging_config import describe_error
from handlers.setup_prompts import bot_can_post
from handlers.ui import EmbedColors, fit_messages, send_nonce
from services.guild_configuration_service import GuildSettings
from services.kingshot_data_service import DataUnavailable
from services.text_utils import positive_int
from services.translation_languages import ENGLISH, Language, languages_from_setting, same_language
from services.translation_service import TranslationError

logger = logging.getLogger(__name__)

# How often the servers' choices are looked at: how long a manager waits for the first notice.
PASS_SECONDS = 2 * 60
# How often one alliance's notice is read.
NOTICE_SECONDS = 10 * 60
# When something that failed (a read, a translation, a post) is tried again.
RETRY_SECONDS = 5 * 60
# After this many failed translations a notice is posted as it was written.
TRANSLATION_TRIES = 3
READS_AT_ONCE = 3

EMBED_AUTHOR_CHARS = 256
EMBED_TEXT_CHARS = 4096
NO_MENTIONS = discord.AllowedMentions.none()


@dataclass(frozen=True)
class AllianceNotice:
    """The notice an alliance shows in the game now."""

    alliance: str  # "[TAG] Name"
    text: str
    written_at: int  # unix seconds; 0 when the game gave none
    author_uid: int | None = None

    @property
    def marker(self) -> str:
        """Tells this notice from the one before it: the same words published again are a new notice."""
        digest = hashlib.blake2b(self.text.encode(), digest_size=8).hexdigest()
        return f"{self.written_at}:{digest}"


def alliance_label(tag: Any, name: Any, aid: int | str) -> str:
    """``[TAG] Name``, or what is known of it."""
    tag, name = (value.strip() if isinstance(value, str) else "" for value in (tag, name))
    return " ".join(part for part in (f"[{tag}]" if tag else "", name) if part) or f"Alliance {aid}"


def parse_notice(data: Any, aid: int) -> AllianceNotice | None:
    """The notice in an API answer; None when the answer is not about this alliance."""
    if not isinstance(data, dict) or positive_int(data.get("aid")) != aid:
        return None
    text = data.get("notice")
    return AllianceNotice(
        alliance=alliance_label(data.get("abbr"), data.get("name"), aid),
        text=text.strip() if isinstance(text, str) else "",
        written_at=positive_int(data.get("notice_time")) or 0,
        author_uid=positive_int(data.get("notice_uid")),
    )


def notice_embeds(notice: AllianceNotice, versions: Sequence[tuple[str, str]], author: str | None) -> list[discord.Embed]:
    """One embed per version (heading, text). The text is a player's: it is shown as typed."""
    embeds = [
        discord.Embed(
            title=heading if len(versions) > 1 else None,
            description=discord.utils.escape_markdown(text)[:EMBED_TEXT_CHARS],
            color=EmbedColors.INFO,
        )
        for heading, text in versions
    ]
    embeds[0].set_author(name=f"📢 {notice.alliance} · alliance notice"[:EMBED_AUTHOR_CHARS])
    embeds[-1].set_footer(text=f"Written in the game by {author}" if author else "Written in the game")
    if notice.written_at:
        embeds[-1].timestamp = datetime.fromtimestamp(notice.written_at, UTC)
    return embeds


class AllianceNoticeHandler:
    """Reads the chosen alliances' notices and posts the new ones. Runs in the worker."""

    def __init__(
        self,
        client,
        guild_configuration_service,
        kingshot_data_service,
        translation_service=None,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._client = client
        self._guild_config_service = guild_configuration_service
        self._data = kingshot_data_service
        self._translation_service = translation_service
        self._clock = clock
        # (kingdom, alliance) -> its notice as last read, and when it is read again.
        self._notices: dict[tuple[int, int], AllianceNotice] = {}
        self._read_at: dict[tuple[int, int], float] = {}
        # Server -> when posting there is tried again, and (notice, failed translations).
        self._retry_at: dict[int, float] = {}
        self._untranslated: dict[int, tuple[str, int]] = {}
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="worker-alliance-notices")

    async def stop(self, timeout: float = 5.0) -> None:
        """Stop; a server whose notice was on its way gets it after the next start."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.wait({self._task}, timeout=timeout)

    async def _run(self) -> None:
        while True:
            await self.run_once()
            await asyncio.sleep(PASS_SECONDS)

    async def run_once(self) -> int:
        """One pass over the servers that chose an alliance; returns how many notices were posted."""
        try:
            return await self._pass()
        except Exception:
            logger.exception("Could not look for new alliance notices")
            return 0

    async def _pass(self) -> int:
        guilds = {guild.id: guild for guild in self._client.guilds}
        wanted: dict[tuple[int, int], list[GuildSettings]] = {}
        for settings in await self._guild_config_service.list_all():
            aid, kingdom = settings.alliance_notice_aid, settings.kingdom_id
            if aid and kingdom and settings.alliance_notice_channel_id and settings.guild_id in guilds:
                wanted.setdefault((kingdom, aid), []).append(settings)

        self._notices = {key: notice for key, notice in self._notices.items() if key in wanted}
        self._read_at = {key: due for key, due in self._read_at.items() if key in wanted}
        gate = asyncio.Semaphore(READS_AT_ONCE)

        async def read(key: tuple[int, int]) -> None:
            async with gate:
                await self._read(*key)

        await asyncio.gather(*(read(key) for key in wanted if self._clock() >= self._read_at.get(key, 0)))

        posted = 0
        for key, servers in wanted.items():
            notice = self._notices.get(key)
            if notice is None or not notice.text:
                continue
            for settings in servers:
                guild_id = settings.guild_id
                if settings.alliance_notice_last == notice.marker or self._clock() < self._retry_at.get(guild_id, 0):
                    continue
                # Whatever stops the post now, it is tried again later, not at every pass.
                self._retry_at[guild_id] = self._clock() + RETRY_SECONDS
                try:
                    if await self._post(guilds[guild_id], settings, notice):
                        posted += 1
                        self._retry_at.pop(guild_id, None)
                except Exception:
                    logger.exception("Could not post the alliance notice in guild %s", guild_id)
        return posted

    async def _read(self, kingdom: int, aid: int) -> None:
        key = (kingdom, aid)
        result = await self._data.get_alliance_notice(aid, kingdom)
        again_in = NOTICE_SECONDS
        if result.get("success"):
            notice = parse_notice(result.get("data"), aid)
            if notice is not None:
                self._notices[key] = notice
        elif result.get("status_code") == 404:
            logger.info("There is no alliance %s in kingdom %s", aid, kingdom)
            self._notices.pop(key, None)
        else:
            logger.warning("Could not read the notice of alliance %s: %s", aid, result.get("error_message"))
            again_in = RETRY_SECONDS
        self._read_at[key] = self._clock() + again_in

    async def _post(self, guild, settings: GuildSettings, notice: AllianceNotice) -> bool:
        channel = guild.get_channel(settings.alliance_notice_channel_id)
        if channel is None or not bot_can_post(channel):
            # ``/settings`` says so to the managers; the notice waits for a channel that works.
            logger.info("The channel for alliance notices in guild %s is closed to the bot", guild.id)
            return False
        languages = languages_from_setting(settings.translation_languages) or (ENGLISH,)
        versions = await self._versions(guild.id, notice, languages)
        if versions is None:
            return False
        messages = fit_messages(notice_embeds(notice, versions, await self._author(notice)))
        # Claimed before posting, as the update news is: another worker must not post it too.
        seen = settings.alliance_notice_last
        if not await self._guild_config_service.claim_alliance_notice(guild.id, seen, notice.marker):
            return False
        try:
            for part, embeds in enumerate(messages):
                nonce = send_nonce("notice", guild.id, channel.id, notice.marker, part)
                await channel.send(embeds=embeds, allowed_mentions=NO_MENTIONS, nonce=nonce)
        except BaseException as error:
            # Give it back, also when the worker is being stopped.
            await self._guild_config_service.claim_alliance_notice(guild.id, notice.marker, seen)
            if not isinstance(error, (discord.HTTPException, aiohttp.ClientError, OSError, TimeoutError)):
                raise
            logger.warning("Could not post the alliance notice in guild %s: %s", guild.id, describe_error(error))
            return False
        self._untranslated.pop(guild.id, None)
        logger.info("Posted a notice of %s in guild %s", notice.alliance, guild.id)
        return True

    async def _versions(
        self, guild_id: int, notice: AllianceNotice, languages: Sequence[Language]
    ) -> list[tuple[str, str]] | None:
        """(heading, text) for each language of the server, then the original if it is in none
        of them. None: it could not be translated now and is tried again."""
        original = [("Original", notice.text)]
        if self._translation_service is None:
            return original
        try:
            answer = await self._translation_service.translate_to_languages(
                notice.text, [language.name for language in languages]
            )
        except TranslationError as error:
            marker, failures = self._untranslated.get(guild_id, (notice.marker, 0))
            failures = failures + 1 if marker == notice.marker else 1
            self._untranslated[guild_id] = (notice.marker, failures)
            logger.warning("Could not translate an alliance notice for guild %s: %s", guild_id, describe_error(error))
            return original if failures >= TRANSLATION_TRIES else None
        if answer is None:  # nothing to translate in it: only emoji, for example
            return original
        written_in = str(answer.get("language") or "")
        translations = answer.get("translations") or {}
        versions = []
        original_shown = False
        for language in languages:
            text = translations.get(language.name)
            if text is None and not original_shown and same_language(written_in, language.name):
                text, original_shown = notice.text, True
            if text is not None:
                versions.append((f"{language.flag} {language.native}", text))
        if not original_shown:
            versions.append((f"Original · {written_in}" if written_in else "Original", notice.text))
        return versions

    async def _author(self, notice: AllianceNotice) -> str | None:
        """The name of the R4 or R5 who wrote it; the notice is posted without one if it is not known."""
        if notice.author_uid is None:
            return None
        try:
            profiles = await self._data.resolve_players([notice.author_uid])
        except DataUnavailable:
            return None
        name = (profiles.get(str(notice.author_uid)) or {}).get("name")
        return name.strip() or None if isinstance(name, str) else None
