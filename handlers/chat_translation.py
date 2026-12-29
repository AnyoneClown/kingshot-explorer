"""Automatic chat translation: one post under a member's messages in a row.

``ChatTranslator`` waits a few seconds after a member's last message and answers what they
wrote with one post in the server's other languages. It remembers its last few hundred
posts: when a message is deleted its translation goes too, and when one is edited the
translation follows. After a restart older posts are not followed.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import discord

from config.logging_config import describe_error
from handlers.permissions import RefusesBanned
from handlers.setup_prompts import bot_can_reply
from handlers.translation_text import (
    CHUNK_LIMIT,
    DISCORD_LIMIT,
    READ_IN,
    message_text,
    readable_text,
    under_answer,
    write_translations,
)
from services.text_utils import truncate_cleanly
from services.translation_languages import ENGLISH, Language, language_by_code, languages_from_setting, same_language
from services.translation_service import (
    ITranslationService,
    TranslationUnavailableError,
    has_translatable_text,
    looks_clearly_english,
    needs_no_translation,
)

logger = logging.getLogger(__name__)

# Messages that are commands for some bot ("!rank", "/roll"), not text to translate.
COMMAND_LIKE = re.compile(r"[!$/?.][A-Za-z]")
# Model output (translations, chat replies) must never ping anyone.
NO_MENTIONS = discord.AllowedMentions.none()
# What a message gets when its translation was given up on because too many were waiting.
GAVE_UP = "⏳"


class ReadTranslationButton(
    RefusesBanned,
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"translation:read:(?P<language>[A-Za-z-]{2,6}):(?P<message>[0-9]{15,20})",
):
    """Opens the whole translation of a long message for the one who pressed it.

    The message and the language travel in the ``custom_id``, so the button of an old
    announcement still works after a restart.
    """

    # ``open_translation(interaction, message_id, language)`` of the running bot.
    open_translation: Callable[[discord.Interaction, int, Language], Awaitable[None]] | None = None

    def __init__(self, language: Language, message_id: int):
        super().__init__(
            discord.ui.Button(
                label=READ_IN[language.code],
                style=discord.ButtonStyle.secondary,
                custom_id=f"translation:read:{language.code}:{message_id}",
            )
        )
        self.language = language
        self.message_id = message_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        del interaction, item
        return cls(language_by_code(match["language"]) or ENGLISH, int(match["message"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await type(self).open_translation(interaction, self.message_id, self.language)


@dataclass(eq=False)
class _Part:
    """One message of a member and its translations."""

    message: Any
    text: str
    translations: list[tuple[Language, str]] = field(default_factory=list)
    source_language: str | None = None
    # Grows with every edit: a translation of an older text is thrown away.
    version: int = 0
    deleted: bool = False
    task: asyncio.Task | None = None
    post: _Post | None = None


@dataclass(eq=False)
class _Post:
    """One message of the bot with the translations of a few messages of one member."""

    channel: Any
    parts: list[_Part]
    # Messages it may stand right under without pointing at the one it translates.
    right_after: set[int]
    message: Any = None
    content: str = ""
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class _Run:
    """What one member writes in a row: it ends with a pause, or when somebody else writes."""

    def __init__(self, message: Any, *, previous: _Run | None = None):
        self.channel = message.channel
        self.author_id = message.author.id
        # The latest message, and the latest with words in it: not an emoji or a picture.
        self.last_message_id = self.last_words_id = message.id
        self.parts: list[_Part] = []
        self.previous = previous
        self.started_at = self.touched_at = time.monotonic()
        self.closed = asyncio.Event()
        self.answered = asyncio.Event()

    def touch(self, message: Any) -> None:
        self.last_message_id = max(self.last_message_id, message.id)
        if has_translatable_text(readable_text(message)):
            self.last_words_id = max(self.last_words_id, message.id)
        self.touched_at = time.monotonic()


class ChatTranslator:
    """Translates the chat of servers that chose their languages in ``/settings``."""

    # How long after a member's last message their run is over, and how long a run lasts at most.
    PAUSE_SECONDS = 3.0
    LONGEST_RUN_SECONDS = 8.0
    # Once a run is over it waits so long for the posts before it and for its own slowest
    # translation. What the model hangs on is posted when it is ready, as a reply to its message.
    LONGEST_WAIT_SECONDS = 8.0
    # An edited message is translated again once its author has stopped editing.
    EDIT_PAUSE_SECONDS = 2.0
    # Almost every message of a server with two languages is a model request, so a burst waits
    # its turn. Past this wait a message gets ``GAVE_UP`` instead of a translation nobody needs any more.
    MAX_CONCURRENT_REQUESTS = 3
    LONGEST_QUEUE_SECONDS = 60.0
    # The bot's answer to a question does not wait longer than this for its translation.
    ANSWER_SECONDS = 10.0
    REMEMBERED_MESSAGES = 500

    def __init__(
        self,
        translation_service: ITranslationService,
        guild_configuration_service: Any = None,
        *,
        track: Callable[..., Awaitable[None]],
    ):
        """``track`` logs the translations of one message (``TranslationHandler._track_translations``)."""
        self._translation_service = translation_service
        self._settings = guild_configuration_service
        self._track = track
        self._requests = asyncio.Semaphore(self.MAX_CONCURRENT_REQUESTS)
        # When the model last answered a request, and what the bot last posted in each channel.
        self._model_answered_at = 0.0
        self._last_sent: dict[int, int] = {}
        # The latest run of each channel that is not answered yet.
        self._runs: dict[int, _Run] = {}
        self._tasks: set[asyncio.Task] = set()
        # The latest translated messages by their id, the bot's posts by theirs, and what
        # ``!t`` and ``!en`` posted by the id of the message it translates.
        self._parts: OrderedDict[int, _Part] = OrderedDict()
        self._posts: dict[int, _Post] = {}
        self._on_request: OrderedDict[int, list[Any]] = OrderedDict()

    # ------------------------------------------------------------------ what to translate

    async def languages(self, guild: Any, channel: Any = None) -> tuple[Language, ...]:
        """The languages a server translates its chat into, none in a channel it left out."""
        if self._settings is None or guild is None:
            return ()
        try:
            settings = await self._settings.get_or_create_for_guild(guild.id)
        except Exception as exc:
            # Translation is chosen per server: a database hiccup must not switch it on.
            logger.error("Chat translation settings of guild %s could not be read: %s", guild.id, describe_error(exc))
            return ()
        left_out = getattr(settings, "translation_skip_channels", None) or ()
        # A thread follows its channel.
        if getattr(channel, "id", None) in left_out or getattr(channel, "parent_id", None) in left_out:
            return ()
        return languages_from_setting(getattr(settings, "translation_languages", None))

    async def _targets(self, text: str, guild: Any, channel: Any) -> tuple[Language, ...]:
        """The languages ``text`` still has to be translated into, as far as that is known without a model."""
        if not has_translatable_text(text) or needs_no_translation(text):
            return ()
        languages = await self.languages(guild, channel)
        if languages and looks_clearly_english(text):
            return tuple(language for language in languages if language.code != ENGLISH.code)
        return languages

    async def _chat_targets(self, text: str, message: Any) -> tuple[Language, ...]:
        """``_targets`` for the text of a chat message."""
        # "!rank" and "?help" are for some bot; "?? 왜" and "$100 es mucho" are ordinary chat.
        return () if COMMAND_LIKE.match(text) else await self._targets(text, message.guild, message.channel)

    async def _translate(
        self, text: str, languages: tuple[Language, ...]
    ) -> tuple[str | None, list[tuple[Language, str]]]:
        """The language of ``text`` and its translations; nothing when the model fails.

        Raises ``TimeoutError`` when too many requests were waiting before this one.
        """
        async with asyncio.timeout(self.LONGEST_QUEUE_SECONDS):
            await self._requests.acquire()
        try:
            result = await self._translation_service.translate_to_languages(
                text, [language.name for language in languages]
            )
        except TranslationUnavailableError as exc:
            logger.warning("Chat translation skipped, service unavailable: %s", describe_error(exc))
            return None, []
        except Exception as exc:
            logger.error("Chat translation failed: %s", exc, exc_info=True)
            return None, []
        finally:
            self._requests.release()
        self._model_answered_at = time.monotonic()

        source = (result or {}).get("language")
        found = (result or {}).get("translations")
        if not isinstance(found, dict):
            return source, []
        return source, [
            (language, found[language.name])
            for language in languages
            if found.get(language.name)
            and not same_language(source, language.name)
            and not same_text(found[language.name], text)
        ]

    # ------------------------------------------------------------------ messages

    def note(self, message: Any) -> None:
        """Every message of a member goes through here first, in the order they were written.

        One by the same member keeps their run open, also when it is only an emoji; one by
        somebody else ends it.
        """
        run = self._runs.get(message.channel.id)
        if run is None or run.closed.is_set():
            return
        if run.author_id == message.author.id:
            run.touch(message)
        else:
            run.closed.set()

    async def handle(self, message: Any, *, late: bool = False) -> None:
        """Translate a chat message; returns when its translation is posted.

        ``late``: a question to the bot that got no answer after all. The chat has moved on,
        so it is translated by itself, as a reply.
        """
        text = message_text(message)
        languages = await self._chat_targets(text, message)
        # In a channel the bot only reads the translation could not be posted.
        if not languages or not bot_can_reply(message.channel):
            return
        run = _Run(message) if late else self._run_of(message)
        if late:
            run.closed.set()
        part = _Part(message, text)
        part.task = asyncio.create_task(self._translate_part(part, part.version, languages))
        run.parts.append(part)
        self._parts[message.id] = part
        while len(self._parts) > self.REMEMBERED_MESSAGES:
            _, oldest = self._parts.popitem(last=False)
            if oldest.post is not None and oldest.post.message is not None:
                self._posts.pop(oldest.post.message.id, None)
        if len(run.parts) == 1:
            self._start(run, late=late)
        await run.answered.wait()

    def _start(self, run: _Run, *, late: bool) -> None:
        task = asyncio.create_task(self._answer(run, late=late))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _run_of(self, message: Any) -> _Run:
        """The member's open run in the channel, or a new one after it."""
        latest = self._runs.get(message.channel.id)
        if latest is not None and not latest.closed.is_set():
            if latest.author_id == message.author.id:
                latest.touch(message)  # ``note`` came before there was a run to touch.
                return latest
            latest.closed.set()
        run = self._runs[message.channel.id] = _Run(message, previous=latest)
        return run

    async def _translate_part(
        self, part: _Part, version: int, languages: tuple[Language, ...] | None = None, *, after: float = 0.0
    ) -> None:
        """Translate a message, or an edited one again (``languages`` unknown) ``after`` a pause."""
        asked_at = time.monotonic()
        try:
            if after:
                await asyncio.sleep(after)
            if part.deleted or part.version != version:
                return
            if languages is None:
                languages = await self._chat_targets(part.text, part.message)
            source, translations = await self._translate(part.text, languages) if languages else (None, [])
        except TimeoutError:
            logger.warning("Chat translation given up in guild %s: too many are waiting", part.message.guild.id)
            source, translations = None, []
            # Only when the model works and is busy: while it is down the bot is silent.
            if self._model_answered_at > asked_at:
                with contextlib.suppress(discord.HTTPException):
                    await part.message.add_reaction(GAVE_UP)
        if part.deleted or part.version != version:
            return
        part.source_language, part.translations = source, translations
        if part.post is not None:
            await self._show(part.post)

    async def _answer(self, run: _Run, *, late: bool) -> None:
        """Wait for the end of a run and post its translations.

        ``late``: the chat has moved on, so every post is a reply to what it translates.
        """
        try:
            while not run.closed.is_set():
                until = min(run.touched_at + self.PAUSE_SECONDS, run.started_at + self.LONGEST_RUN_SECONDS)
                rest = until - time.monotonic()
                if rest <= 0:
                    run.closed.set()
                    break
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(run.closed.wait(), timeout=rest)
            wait_until = time.monotonic() + (0 if late else self.LONGEST_WAIT_SECONDS)
            if run.previous is not None:
                # The posts of a channel come in the order of its messages.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(run.previous.answered.wait(), timeout=self.LONGEST_WAIT_SECONDS)
                run.previous = None
            # Again when a message was edited meanwhile: that is another task.
            while waiting := [part for part in run.parts if not part.task.done()]:
                rest = wait_until - time.monotonic()
                ready = [part for part in run.parts if part not in waiting]
                if rest <= 0 and any(part.translations for part in ready):
                    self._answer_later(waiting)
                    run.parts = ready
                    break
                await asyncio.wait(
                    [part.task for part in waiting],
                    timeout=rest if rest > 0 else None,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            posted = [part for part in run.parts if part.translations and not part.deleted]
            for part in run.parts:
                if part not in posted:
                    self._parts.pop(part.message.id, None)
            # Without a reply bar a post reads as the translation of the words right above it.
            under_its_words = not late and any(part.message.id == run.last_words_id for part in posted)
            right_after = {run.last_message_id} if under_its_words else set()
            for post in self._posts_for(posted, right_after):
                await self._show(post)
        except Exception:
            logger.error("Could not post a chat translation", exc_info=True)
            return
        finally:
            run.answered.set()
            if self._runs.get(run.channel.id) is run:
                del self._runs[run.channel.id]
        for part in posted:
            if part.post.message is None:
                continue
            await self._track(
                part.message.author,
                original_text=part.text,
                translations=[(language.code, text) for language, text in part.translations],
                source_language=part.source_language,
                translation_type="auto",
                guild=part.message.guild,
                channel=part.message.channel,
            )

    def _answer_later(self, parts: list[_Part]) -> None:
        """Post what the model is slow with by itself: the rest of the run does not wait for it."""
        run = _Run(parts[0].message)
        run.closed.set()
        run.parts = parts
        self._start(run, late=True)

    # ------------------------------------------------------------------ posts

    @staticmethod
    def _posts_for(parts: list[_Part], right_after: set[int]) -> list[_Post]:
        """The translations of a run in as few posts as they fit in whole; a long message has its own."""
        posts: list[_Post] = []
        for part in parts:
            content, shortened = _written([*posts[-1].parts, part]) if posts else ("", [])
            if not posts or shortened or len(content) > CHUNK_LIMIT:
                posts.append(_Post(part.message.channel, [], right_after))
            posts[-1].parts.append(part)
            part.post = posts[-1]
        return posts

    async def _show(self, post: _Post) -> None:
        """Make the bot's message say what ``post`` says now: send it, edit it or delete it."""
        async with post.lock:
            content, shortened = _written(post.parts)
            content = truncate_cleanly(content, DISCORD_LIMIT)
            if content == post.content:
                return
            view = None
            if shortened:
                view = discord.ui.View(timeout=None)
                for part, language in shortened[:25]:
                    view.add_item(ReadTranslationButton(language, part.message.id))
            try:
                if not content:
                    if post.message is not None:
                        self._posts.pop(post.message.id, None)
                        await post.message.delete()
                        post.message = None
                elif post.message is None:
                    post.message = await self._send(post, content, view)
                    self._posts[post.message.id] = post
                else:
                    await post.message.edit(content=content, view=view, suppress=True, allowed_mentions=NO_MENTIONS)
            except discord.NotFound:
                self._forget(post)  # Somebody removed the bot's message.
            except discord.HTTPException as exc:
                logger.warning("Could not update a chat translation: %s", describe_error(exc))
            else:
                post.content = content

    async def _send(self, post: _Post, content: str, view: discord.ui.View | None) -> Any:
        # The links in it have their previews under the original already.
        options: dict[str, Any] = {"content": content, "allowed_mentions": NO_MENTIONS, "suppress_embeds": True}
        if view is not None:
            options["view"] = view
        channel = post.channel
        # Discord may tell about the bot's own post a moment after it is there.
        last = max(getattr(channel, "last_message_id", None) or 0, self._last_sent.get(channel.id, 0))
        if last in post.right_after:
            sent = await channel.send(**options)
            post.right_after.add(sent.id)
        else:
            original = [part for part in post.parts if part.translations and not part.deleted][-1]
            sent = await original.message.reply(**options, mention_author=False)
        self._last_sent[channel.id] = sent.id
        return sent

    def _forget(self, post: _Post) -> None:
        for part in post.parts:
            self._parts.pop(part.message.id, None)
        if post.message is not None:
            self._posts.pop(post.message.id, None)
        post.parts, post.message, post.content = [], None, ""

    def remember_on_request(self, message_id: int, sent: Any) -> None:
        """What ``!t`` or ``!en`` posted for a message goes when the message is deleted."""
        self._on_request.setdefault(message_id, []).append(sent)
        while len(self._on_request) > self.REMEMBERED_MESSAGES:
            self._on_request.popitem(last=False)

    def originals(self, post_id: int) -> list[Any]:
        """The messages one of the bot's posts translates; none when it is not remembered."""
        post = self._posts.get(post_id)
        return [part.message for part in post.parts if not part.deleted] if post is not None else []

    # ------------------------------------------------------------------ edits and deletions

    async def edited(self, payload: discord.RawMessageUpdateEvent) -> None:
        """A message was edited: translate it again and change its part of the post."""
        part = self._parts.get(payload.message_id)
        if part is None:
            return
        text = message_text(payload.message)
        if text == part.text:
            return  # Discord also reports the preview of a link that way.
        part.text = text
        part.version += 1
        part.task = asyncio.create_task(self._translate_part(part, part.version, after=self.EDIT_PAUSE_SECONDS))
        await part.task

    async def deleted(self, message_ids: Iterable[int]) -> None:
        """Messages were deleted: their translations go too."""
        changed: list[_Post] = []
        on_request: list[Any] = []
        for message_id in message_ids:
            removed = self._posts.get(message_id)
            if removed is not None:
                self._forget(removed)
            part = self._parts.pop(message_id, None)
            if part is not None:
                part.deleted = True
                if part.post is not None:
                    changed.append(part.post)
            on_request += self._on_request.pop(message_id, ())
        for post in dict.fromkeys(changed):
            await self._show(post)
        for sent in on_request:
            with contextlib.suppress(discord.HTTPException):
                await sent.delete()

    # ------------------------------------------------------------------ the bot's own answers

    async def with_translation(self, answer: str, message: Any) -> str:
        """The bot's answer to ``message`` with its translation below, for those who read another language."""
        languages = await self._targets(answer, message.guild, message.channel)
        if not languages:
            return answer
        try:
            async with asyncio.timeout(self.ANSWER_SECONDS):
                _, translations = await self._translate(answer, languages)
        except TimeoutError:
            logger.info("The bot's answer goes out without its translation: it took too long")
            return answer
        return under_answer(answer, translations)


def _written(parts: list[_Part]) -> tuple[str, list[tuple[_Part, Language]]]:
    return write_translations((part, part.translations) for part in parts if part.translations and not part.deleted)


def same_text(left: str | None, right: str | None) -> bool:
    """Whether two texts differ in nothing but spaces and capital letters."""

    def normalize(value: str | None) -> str:
        return " ".join(str(value or "").split()).casefold()

    return normalize(left) == normalize(right)
