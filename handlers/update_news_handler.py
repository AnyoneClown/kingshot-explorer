"""Posts the bot's update news in every server after a deploy.

What there is to say comes from ``services.update_news``. Once the bot is ready, each
server gets the notes it has not seen yet, in the channel its managers chose in
``/settings`` (when they chose none: the gift-code channel, else the general one), written
in the server's chat languages. A server that switched update news off is caught up
silently, so switching it back on never replays old notes.
"""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from collections.abc import Sequence

import aiohttp
import discord

from config.logging_config import describe_error
from handlers import command_mentions
from handlers.i18n import UKRAINIAN, tr
from handlers.setup_prompts import bot_can_post
from handlers.ui import EmbedColors, fit_messages, send_nonce
from services.translation_languages import ENGLISH, Language, languages_from_setting
from services.update_news import (
    UPDATE_NEWS_PICTURES,
    UpdateNote,
    latest_id,
    load_update_news,
    pending_notes,
    picture_path,
)

logger = logging.getLogger(__name__)

NO_MENTIONS = discord.AllowedMentions.none()
# Bot news starts in every server without being switched on, so each post says how to
# move or stop it. The command is in backticks for the translator, which leaves code spans
# alone; a footer shows no markdown, so they are taken out again before posting.
NEWS_FOOTER_SOURCE = "Managers can move or turn off bot news in `/settings`."
NEWS_FOOTER = NEWS_FOOTER_SOURCE.replace("`", "")
NEWS_FOOTER_UK = "Менеджери можуть змінити канал або вимкнути новини бота в /settings."
# Settings and buttons a note may name, as a manager with a Ukrainian Discord sees them
# (tests/test_update_news.py checks that they are what the panels show). A note names them
# in English and in backticks; the Ukrainian version puts the Ukrainian name in front.
UKRAINIAN_NAMES = {
    "Bot news": "Новини бота",
    "Alliance notices": "Оголошення альянсу",
    "Post the gift-code panel": "Опублікувати панель кодів",
    "Add my ID": "Додати свій ID",
    "My accounts": "Мої акаунти",
    "Daily event calendar": "Щоденний календар подій",
    "Event pings": "Сповіщення про події",
    "Chat translation": "Переклад чату",
    "Time zone": "Часовий пояс",
    "AI replies": "Відповіді ШІ",
    "Manager role": "Роль менеджера",
}
GENERAL_CHANNEL_NAME = "general"
# Discord's limits for the parts of one embed.
EMBED_TITLE_CHARS = 256
EMBED_TEXT_CHARS = 4096
EMBED_FOOTER_CHARS = 2048

_CODE_SPAN = re.compile(r"`[^`\n]+`")


def general_channel(guild):
    """The server's general channel: Discord's own system channel, else a text channel
    called "general"; None when the bot can post in neither. Never a guess at another one.
    """
    candidates = [getattr(guild, "system_channel", None)]
    candidates += [
        channel
        for channel in getattr(guild, "text_channels", None) or ()
        if str(getattr(channel, "name", "")).casefold() == GENERAL_CHANNEL_NAME
    ]
    return next((channel for channel in candidates if channel is not None and bot_can_post(channel)), None)


def _open_channel(guild, channel_id: int | None):
    """A saved channel, or None when it is gone or closed to the bot."""
    channel = guild.get_channel(channel_id) if channel_id else None
    return channel if channel is not None and bot_can_post(channel) else None


def news_channel(guild, settings):
    """The channel update news goes to in ``guild`` now, or None when there is nowhere to post.

    When the managers chose none it is the gift-code channel, where people expect the bot,
    and the general one only in a server without it. A chosen channel that is gone or closed
    to the bot is not replaced: the managers moved the news away from there on purpose.
    """
    chosen = getattr(settings, "update_news_channel_id", None)
    if chosen:
        return _open_channel(guild, chosen)
    return _open_channel(guild, getattr(settings, "gift_code_channel_id", None)) or general_channel(guild)


def describe_destination(guild, settings, locale=None) -> str:
    """Where bot news goes, as the settings panel says it (in ``locale``, ``handlers.i18n``)."""
    if not getattr(settings, "update_news_enabled", True):
        return tr(locale, "off", "вимкнено")
    chosen = getattr(settings, "update_news_channel_id", None)
    if chosen:
        return f"<#{chosen}>"
    if guild is None:
        # Which channels are open to the bot is not known here.
        default = getattr(settings, "gift_code_channel_id", None)
        if not default:
            return tr(locale, "the server's general channel", "загальний канал сервера")
    else:
        default = getattr(news_channel(guild, settings), "id", None)
        if default is None:
            return tr(locale, "nowhere, no channel is picked", "ніде, канал не обрано")
    return tr(locale, f"<#{default}>, by default", f"<#{default}>, за замовчуванням")


def keeps_code_spans(original: str, translated: str) -> bool:
    """Whether every `code` span of ``original`` (command names, button labels) survived translation as written."""
    return all(span in translated for span in _CODE_SPAN.findall(original))


def with_ukrainian_names(text: str) -> str:
    """``«Сповіщення про події» (`Event pings`)`` for each `Event pings` of a Ukrainian text:
    a manager's panel is in the language of their own Discord, so both names are given."""

    def both(match: re.Match[str]) -> str:
        ukrainian = UKRAINIAN_NAMES.get(match[1])
        return f"«{ukrainian}» (`{match[1]}`)" if ukrainian else match[0]

    # The model may have put quotes around the name already.
    return re.sub(r"«?`([^`\n]+)`»?", both, text)


def with_pictures(
    groups: list[list[discord.Embed]], pictures: Sequence[Path]
) -> list[tuple[list[discord.Embed], list[Path]]]:
    """The messages of a note with its pictures under the text: one embed per picture in
    the last message, the footer under the last picture. A server has at most three
    languages, so three embeds and MAX_PICTURES stay within Discord's 10."""
    messages: list[tuple[list[discord.Embed], list[Path]]] = [(group, []) for group in groups]
    if not pictures:
        return messages
    shown = [
        discord.Embed(color=EmbedColors.INFO).set_image(url=f"attachment://{path.name}") for path in pictures
    ]
    last = groups[-1]
    footer = last[-1].footer.text
    if footer:
        last[-1].remove_footer()
        shown[-1].set_footer(text=footer)
    messages[-1] = (last + shown, list(pictures))
    return messages


class UpdateNewsHandler:
    """Gives every server the update notes it has not seen, once per start of the bot."""

    def __init__(
        self,
        bot,
        guild_configuration_service,
        translation_service=None,
        *,
        notes: Sequence[UpdateNote] | None = None,
        pictures_dir: Path = UPDATE_NEWS_PICTURES,
    ):
        self._bot = bot
        self._guild_config_service = guild_configuration_service
        self._translation_service = translation_service
        self._notes = tuple(notes) if notes is not None else None
        self._pictures_dir = pictures_dir
        # (text, language code) -> its translation, or None when it could not be made.
        self._translations: dict[tuple[str, str], str | None] = {}
        self._task: asyncio.Task | None = None

    @property
    def notes(self) -> tuple[UpdateNote, ...]:
        if self._notes is None:
            self._notes = load_update_news()
        return self._notes

    def start(self) -> None:
        """Post what is pending, in the background. Later calls (reconnects) do nothing."""
        if self._task is None:
            self._task = asyncio.create_task(self.post_pending())

    async def stop(self, timeout: float = 5.0) -> None:
        """Stop posting; the server it was at gives back the notes it did not get."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.wait({self._task}, timeout=timeout)

    async def mark_seen(self, guild_id: int) -> None:
        """A server that just added the bot starts from today: it is not told the past."""
        newest = latest_id(self.notes)
        if newest is None:
            return
        try:
            await self._guild_config_service.update_for_guild(guild_id, update_news_last_id=newest)
        except Exception:
            logger.warning("Could not mark update news as seen for guild %s", guild_id, exc_info=True)

    async def post_pending(self) -> int:
        """Post the pending notes of every server; returns how many notes were posted."""
        notes = self.notes
        if not notes:
            return 0
        posted = 0
        for guild in list(self._bot.guilds):
            try:
                posted += await self._post_for_guild(guild, notes)
            except Exception:
                logger.exception("Bot news failed for guild %s", getattr(guild, "id", "?"))
        if posted:
            logger.info("Posted %s update note(s)", posted)
        return posted

    async def _post_for_guild(self, guild, notes: Sequence[UpdateNote]) -> int:
        settings = await self._guild_config_service.get_settings(guild.id)
        seen = getattr(settings, "update_news_last_id", None)
        newest = notes[-1].id
        if seen == newest:
            return 0
        pending = pending_notes(notes, seen)
        if not pending or not getattr(settings, "update_news_enabled", True):
            # Nothing to say (the marked note was withdrawn) or news is off here: catch
            # up silently, so the next note, or switching news on, starts from now.
            await self._guild_config_service.claim_update_news(guild.id, seen, newest)
            return 0
        channel = news_channel(guild, settings)
        if channel is None:
            # The marker stays: the notes are posted after a start that finds a channel.
            logger.info("No channel for update news in guild %s", guild.id)
            return 0
        languages = languages_from_setting(getattr(settings, "translation_languages", None)) or (ENGLISH,)
        # The worker has no commands of its own: it asks Discord which IDs they have.
        await command_mentions.load(self._bot)
        # Translated before the claim: it takes a while, and a bot stopped meanwhile would
        # leave the notes marked as posted.
        written = [(note, await self._messages(note, languages)) for note in pending]
        # Claimed before posting: a second instance of the bot must not post it too.
        if not await self._guild_config_service.claim_update_news(guild.id, seen, newest):
            return 0
        sent = 0
        try:
            for note, messages in written:
                pictures = [
                    path
                    for path in (
                        picture_path(name, getattr(settings, "kingdom_id", None), self._pictures_dir)
                        for name in note.pictures
                    )
                    if path is not None
                ]
                for part, (embeds, files) in enumerate(with_pictures(messages, pictures)):
                    extra = {"files": [discord.File(path, filename=path.name) for path in files]} if files else {}
                    nonce = send_nonce("news", guild.id, note.id, part)
                    await channel.send(embeds=embeds, allowed_mentions=NO_MENTIONS, nonce=nonce, **extra)
                sent += 1
        except BaseException as error:
            # Give back what was not posted, for the next start: also when the connection
            # broke, or the worker is being stopped (a cancelled task may still finish this).
            await self._guild_config_service.claim_update_news(guild.id, newest, pending[sent - 1].id if sent else seen)
            if not isinstance(error, (discord.HTTPException, aiohttp.ClientError, OSError, TimeoutError)):
                raise
            logger.warning("Could not post update news in guild %s: %s", guild.id, describe_error(error))
        return sent

    async def _messages(self, note: UpdateNote, languages: Sequence[Language]) -> list[list[discord.Embed]]:
        """One embed per language, grouped into as few messages as Discord's size limit allows."""
        versions: list[tuple[Language, str, str, str]] = []
        for language in languages:
            title, text, footer = await self._localized(note, language)
            if not any(text == other[2] for other in versions):
                versions.append((language, title, text, footer))
        embeds = []
        for index, (language, title, text, footer) in enumerate(versions):
            if len(versions) > 1:
                # The flag is how a reader finds their own language in the post.
                title = f"{language.flag} {title}"
            # Only now: a translator would not keep the IDs, but it keeps a name in backticks.
            text = command_mentions.link_names(text)
            embed = discord.Embed(
                title=title[:EMBED_TITLE_CHARS], description=text[:EMBED_TEXT_CHARS], color=EmbedColors.INFO
            )
            if index == len(versions) - 1:
                embed.set_footer(text=footer[:EMBED_FOOTER_CHARS])
            embeds.append(embed)
        return fit_messages(embeds)

    async def _localized(self, note: UpdateNote, language: Language) -> tuple[str, str, str]:
        """Title, text and footer of ``note`` in ``language``; English for whatever cannot be translated."""
        if language.code == ENGLISH.code:
            return note.title, note.text, NEWS_FOOTER
        title, text = [await self._translate(part, language) for part in (note.title, note.text)]
        if text is None:
            # Without its text a note is not translated at all: no mixed-language posts.
            return note.title, note.text, NEWS_FOOTER
        if language.code == UKRAINIAN:
            return title or note.title, with_ukrainian_names(text), NEWS_FOOTER_UK
        footer = await self._translate(NEWS_FOOTER_SOURCE, language)
        return title or note.title, text, footer.replace("`", "") if footer else NEWS_FOOTER

    async def _translate(self, text: str, language: Language) -> str | None:
        key = (text, language.code)
        if key not in self._translations:
            self._translations[key] = await self._request_translation(text, language)
        return self._translations[key]

    async def _request_translation(self, text: str, language: Language) -> str | None:
        if self._translation_service is None:
            return None
        try:
            result = await self._translation_service.translate_to_language(text, language.name)
        except Exception:
            logger.warning("Could not translate update news into %s", language.name, exc_info=True)
            return None
        translated = str((result or {}).get("text") or "").strip()
        if not translated or not keeps_code_spans(text, translated):
            logger.warning("Unusable %s translation of update news; posting it in English", language.name)
            return None
        return translated
