"""Posts an alliance's in-game notice in its Discord server, in the server's languages.

A manager picks one alliance of the server's kingdom and a channel in ``/settings``. The
worker reads that alliance's current notice from the old KingShot Data API, the only one
that has it (services/alliance_notice_source.py; one read, no membership in the alliance
needed) and posts each new one, once in every language the server's chat is translated
between. When the original is in none of them, a button under the post shows it privately:
the worker keeps the text (services/alliance_notice_originals.py), the bot answers the press.
The game's API gives only the current notice, so one that was replaced between two readings
is never seen.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

import aiohttp
import discord

from config.logging_config import describe_error
from handlers.i18n import tr
from handlers.language_names import language_name
from handlers.permissions import RefusesBanned
from handlers.setup_prompts import bot_can_post
from handlers.ui import EmbedColors, failure_embed, fit_messages, problem_embed, send_nonce
from services.alliance_notice_originals import KEEP_DAYS, AllianceNoticeOriginals, NoticeOriginal
from services.alliance_notice_source import DataUnavailable
from services.alliances import alliance_label
from services.guild_configuration_service import GuildSettings
from services.text_utils import positive_int
from services.translation_languages import ENGLISH, Language, languages_from_setting, post_locale, same_language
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


@dataclass(frozen=True)
class NoticeTexts:
    """What a server gets of a notice."""

    versions: tuple[tuple[str, str], ...]  # (heading, text), in the order they are shown
    # The original, when it is not among them.
    hidden: NoticeOriginal | None = None


def original_label(language: str | None, locale: Any = None) -> str:
    """"Original (Korean)", or "Original" when its language is not known."""
    name = language_name(language, locale).split(" (")[0][:40]  # "Chinese (Simplified)" has its own
    return tr(locale, "Original", "Оригінал") + (f" ({name})" if name else "")


def shown_as_typed(text: str) -> str:
    """A player's text for an embed, without the formatting its characters would mean."""
    return discord.utils.escape_markdown(text)[:EMBED_TEXT_CHARS]


def notice_embeds(
    notice: AllianceNotice, versions: Sequence[tuple[str, str]], author: str | None, locale: Any = None
) -> list[discord.Embed]:
    """One embed per version (heading, text); ``locale`` is the language of the line under them."""
    embeds = [
        discord.Embed(
            title=heading if len(versions) > 1 else None, description=shown_as_typed(text), color=EmbedColors.INFO
        )
        for heading, text in versions
    ]
    embeds[0].set_author(name=notice.alliance[:EMBED_AUTHOR_CHARS])
    embeds[-1].set_footer(
        text=tr(locale, f"Written in the game by {author}", f"Написано в грі, автор {author}")
        if author
        else tr(locale, "Written in the game", "Написано в грі")
    )
    if notice.written_at:
        embeds[-1].timestamp = datetime.fromtimestamp(notice.written_at, UTC)
    return embeds


class OriginalNoticeButton(
    RefusesBanned,
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"notice:original:(?P<key>[0-9]{1,20}:[0-9]{1,20}:[0-9a-f]{16})",
):
    """Shows whoever presses it the notice as it was written. The worker posts it, the bot
    answers: the key of the text travels in the ``custom_id``, so posts from before a restart
    work too (``main.py`` registers the class)."""

    originals = AllianceNoticeOriginals()

    def __init__(self, key: str, label: str = "Original"):
        super().__init__(
            discord.ui.Button(
                label=label, style=discord.ButtonStyle.secondary, custom_id=f"notice:original:{key}"
            )
        )
        self.key = key

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        del interaction, item
        return cls(match["key"])

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            original = await self.originals.get(self.key)
        except Exception:
            logger.exception("Could not load the original of an alliance notice")
            embed = failure_embed(
                tr(interaction, "Couldn't load the original", "Не вдалося завантажити оригінал"),
                tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
            )
        else:
            if original is None:
                embed = problem_embed(
                    tr(interaction, "The original is no longer kept", "Оригінал уже не зберігається"),
                    tr(
                        interaction,
                        f"It can be opened for {KEEP_DAYS} days after the post.",
                        f"Його можна відкрити протягом {KEEP_DAYS} днів після публікації.",
                    ),
                )
            else:
                embed = discord.Embed(
                    title=original_label(original.language, interaction),
                    description=shown_as_typed(original.text),
                    color=EmbedColors.INFO,
                )
        await interaction.followup.send(embed=embed, ephemeral=True)


class AllianceNoticeHandler:
    """Reads the chosen alliances' notices and posts the new ones. Runs in the worker."""

    def __init__(
        self,
        client,
        guild_configuration_service,
        notice_source,
        translation_service=None,
        *,
        originals: AllianceNoticeOriginals | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._client = client
        self._guild_config_service = guild_configuration_service
        self._data = notice_source
        self._translation_service = translation_service
        self._originals = originals or AllianceNoticeOriginals()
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
        texts = await self._texts(guild.id, notice, languages)
        if texts is None:
            return False
        locale = post_locale(settings)
        key = f"{settings.alliance_notice_aid}:{notice.marker}"
        texts = await self._keep_original(key, texts, locale)
        messages = fit_messages(notice_embeds(notice, texts.versions, await self._author(notice), locale))
        # Claimed before posting, as the update news is: another worker must not post it too.
        seen = settings.alliance_notice_last
        if not await self._guild_config_service.claim_alliance_notice(guild.id, seen, notice.marker):
            return False
        try:
            for part, embeds in enumerate(messages):
                extra = {}
                if texts.hidden is not None and part == len(messages) - 1:
                    view = discord.ui.View(timeout=None)
                    view.add_item(OriginalNoticeButton(key, original_label(texts.hidden.language, locale)))
                    extra["view"] = view
                nonce = send_nonce("notice", guild.id, channel.id, notice.marker, part)
                await channel.send(embeds=embeds, allowed_mentions=NO_MENTIONS, nonce=nonce, **extra)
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

    async def _texts(self, guild_id: int, notice: AllianceNotice, languages: Sequence[Language]) -> NoticeTexts | None:
        """The notice in each language of the server, or as it was written when there is
        nothing to translate. None: it could not be translated now and is tried again."""
        untranslated = NoticeTexts((("", notice.text),))  # alone it needs no heading
        if self._translation_service is None:
            return untranslated
        try:
            answer = await self._translation_service.translate_to_languages(
                notice.text, [language.name for language in languages]
            )
        except TranslationError as error:
            marker, failures = self._untranslated.get(guild_id, (notice.marker, 0))
            failures = failures + 1 if marker == notice.marker else 1
            self._untranslated[guild_id] = (notice.marker, failures)
            logger.warning("Could not translate an alliance notice for guild %s: %s", guild_id, describe_error(error))
            return untranslated if failures >= TRANSLATION_TRIES else None
        if answer is None:  # nothing to translate in it: only emoji, for example
            return untranslated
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
        if not versions:
            return untranslated
        return NoticeTexts(tuple(versions), None if original_shown else NoticeOriginal(notice.text, written_in or None))

    async def _keep_original(self, key: str, texts: NoticeTexts, locale: str) -> NoticeTexts:
        """Store the original for the button. When that fails it is shown in the post instead."""
        if texts.hidden is None:
            return texts
        try:
            await self._originals.save(key, texts.hidden)
        except Exception:
            logger.warning("Could not keep the original of an alliance notice; it is posted with it", exc_info=True)
            shown = (original_label(texts.hidden.language, locale), texts.hidden.text)
            return replace(texts, versions=(*texts.versions, shown), hidden=None)
        return texts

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
