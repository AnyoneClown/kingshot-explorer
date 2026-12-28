import asyncio
import contextlib
import logging
import random
import re
import time
from urllib.parse import urlsplit

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from handlers.chat_actions import send_chat_posts
from handlers.chat_translation import COMMAND_LIKE, NO_MENTIONS, ChatTranslator, ReadTranslationButton, same_text
from handlers.command_mentions import mention
from handlers.i18n import tr
from handlers.setup_prompts import bot_can_reply
from handlers.translation_text import (
    DISCORD_LIMIT,
    has_picture,
    is_translation_post,
    message_text,
    own_words,
    quoted_chunks,
    readable_text,
    text_locale,
)
from handlers.ui import failure_embed, problem_embed
from services.chat_images import ChatImageLoader, MediaRef
from services.chat_tools import ChatOutbox, ToolContext
from services.chatbot_service import IChatbotService
from services.guild_configuration_service import GuildConfigurationService
from services.interaction_tracking_service import InteractionTrackingService
from services.text_utils import truncate_cleanly
from services.translation_languages import ENGLISH, Language, post_locale
from services.translation_service import (
    ITranslationService,
    TranslationUnavailableError,
    UnknownLanguageError,
    has_translatable_text,
    is_english_language,
)
from config.logging_config import describe_error

logger = logging.getLogger(__name__)

# A command the chat model names in its answer, with or without the backticks around it.
# ``/giftadmin`` is only a group: Discord opens its commands, not the group itself.
_COMMAND_NAME = re.compile(
    r"(?<![\w/<.`])(`?)/(giftadmin (?:redeem|import|roster)|(?!giftadmin)[a-z]+)\b\1(?![\w/`])"
)
_COMMAND_LINK = re.compile(r"</([^:<>]+):\d+>")
# Discord client languages -> the language the "Translate" message command targets.
LOCALE_LANGUAGES = {
    "en-US": "English", "en-GB": "English", "uk": "Ukrainian", "de": "German",
    "fr": "French", "es-ES": "Spanish", "es-419": "Spanish", "pt-BR": "Portuguese", "it": "Italian",
    "pl": "Polish", "tr": "Turkish", "nl": "Dutch", "cs": "Czech", "ro": "Romanian", "hu": "Hungarian",
    "el": "Greek", "bg": "Bulgarian", "hr": "Croatian", "lt": "Lithuanian", "sv-SE": "Swedish",
    "da": "Danish", "fi": "Finnish", "no": "Norwegian", "ja": "Japanese", "ko": "Korean",
    "zh-CN": "Chinese (Simplified)", "zh-TW": "Chinese (Traditional)", "vi": "Vietnamese",
    "th": "Thai", "id": "Indonesian", "hi": "Hindi",
}
# Uses of Apps → Translate one person has in so many seconds; each is a paid model request.
TRANSLATE_MENU_USES, TRANSLATE_MENU_SECONDS = 5, 30.0
# How long a channel keeps what !t and !en say about a mistake.
COMMAND_NOTE_SECONDS = 15
# Attachments the chat model can look at (by content type, or by name when Discord sent none).
_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp")
# Sticker formats that are pictures; a Lottie sticker is a JSON animation.
_PICTURE_STICKER_FORMATS = {"png", "apng", "gif"}

# What the bot says about a message it cannot translate, in English and Ukrainian.
NO_WORDS = ("There are no words to translate here.", "Тут немає слів для перекладу.")
NO_TEXT_IN_PICTURE = (
    "There is no text here. I can't translate the text in a picture.",
    "Тут немає тексту. Текст на картинці я перекласти не можу.",
)
# In a server with AI replies the chat model does look at pictures.
ASK_ABOUT_PICTURE = (
    "There is no text here. To ask what the picture says, reply to it and mention me.",
    "Тут немає тексту. Щоб спитати, що на картинці, дайте на неї відповідь і згадайте мене.",
)
CANNOT_TRANSLATE = (
    "I can't translate right now. Try again in a minute.",
    "Зараз не можу перекласти. Спробуйте ще раз за хвилину.",
)
# The author's name still has to fit above the first part of a private translation.
PRIVATE_CHUNK_LIMIT = 1900


def language_for_locale(locale) -> str:
    """Language name for a Discord locale (English when it is unknown)."""
    return LOCALE_LANGUAGES.get(str(getattr(locale, "value", locale) or ""), "English")


def clickable_commands(text: str) -> str:
    """An answer of the chat model with the bot's commands in it as links that open them, if there is room."""

    def link(match: re.Match) -> str:
        clickable = mention(match[2])
        return clickable if clickable.startswith("</") else match[0]

    linked = _COMMAND_NAME.sub(link, text)
    return linked if len(linked) <= DISCORD_LIMIT else text


class TranslationHandler:
    """Handles translation-related Discord commands and events."""

    DEFAULT_CHAT_USER_COOLDOWN_SECONDS = 10.0
    # Pictures the bot looks at for one reply (``CHAT_MAX_IMAGES``). A picture in the
    # message being answered, or in the one it replies to, keeps enough detail to read a
    # screenshot; pictures from earlier chat are context and get a smaller, cheaper copy.
    DEFAULT_MAX_CHAT_IMAGES = 4
    DIRECT_IMAGE_SIDE = 1280
    CONTEXT_IMAGE_SIDE = 768

    def __init__(
        self,
        translation_service: ITranslationService,
        chatbot_service: IChatbotService,
        bot: commands.Bot,
        config=None,
        interaction_tracking_service: InteractionTrackingService | None = None,
        guild_configuration_service: GuildConfigurationService | None = None,
        access_policy=None,
        image_loader: ChatImageLoader | None = None,
    ):
        """
        Initialize translation handler.

        Args:
            translation_service: Service for handling translations
            chatbot_service: Service for contextual conversational replies
            bot: Discord bot instance
            config: Bot configuration (chat limits, legacy banned list and role name)
            access_policy: ``AccessPolicy``; banned users are ignored everywhere
            image_loader: downloads pictures for chat replies; without it the chat
                model is only told that a picture was posted
        """
        self._image_loader = image_loader
        self._translation_service = translation_service
        self._chatbot_service = chatbot_service
        self._bot = bot
        self._config = config
        self._last_chat_reply_at: dict[int, float] = {}
        self._last_reaction_at: dict[int, float] = {}
        self._last_user_reply_at: dict[int, float] = {}
        self._interaction_tracking_service = interaction_tracking_service or InteractionTrackingService()
        self._guild_configuration_service = guild_configuration_service
        self._access = access_policy
        # The question of each member that waits out the pause between two answers.
        self._waiting_questions: dict[tuple[int, int], asyncio.Event] = {}
        self._translator = ChatTranslator(
            translation_service, guild_configuration_service, track=self._track_translations
        )

    def register_commands(self):
        """Register all translation commands with the bot."""

        @self._bot.command(name="t", aliases=["translate"])
        async def translate_command(ctx, *, target_language: str):
            """Translates a replied-to message into a specified language."""
            await self._handle_translate_to_language(ctx, target_language)

        @translate_command.error
        async def translate_command_error(ctx, error):
            """Handles errors for the !t command (e.g. a missing language)."""
            await self._handle_command_error(ctx, error)

        @self._bot.command(name="en")
        async def en_command(ctx):
            """Translates a replied-to message into English."""
            await self._handle_translate_to_english(ctx)

        @en_command.error
        async def en_command_error(ctx, error):
            """Handles errors for the !en command."""
            await self._handle_command_error(ctx, error)

        tree = getattr(self._bot, "tree", None)
        if tree is not None and hasattr(tree, "context_menu"):

            @tree.context_menu(name="Translate")
            @app_commands.checks.cooldown(TRANSLATE_MENU_USES, TRANSLATE_MENU_SECONDS)
            async def translate_message(interaction: discord.Interaction, message: discord.Message):
                """Right-click a message → Apps → Translate: a private translation."""
                await self._handle_translate_message_menu(interaction, message)

        # The buttons under long translations, also of posts from before this start.
        ReadTranslationButton.open_translation = self._open_translation
        self._bot.add_dynamic_items(ReadTranslationButton)

    def register_events(self):
        """Register message events for automatic translation and chat replies."""

        @self._bot.event
        async def on_message(message):
            if message.author == self._bot.user or message.author.bot:
                return

            # "X pinned a message", thread-created notices and joins are not chat: their
            # content is a name or empty, and they cannot be replied to.
            is_system = getattr(message, "is_system", None)
            if callable(is_system) and is_system() is True:
                return

            # Banned users are ignored entirely: no prefix commands, translation or chat.
            if self._is_banned(message.author.id):
                return

            await self._bot.process_commands(message)

            # Stop if command or DM. "!!! Увага" and "!Увага" are chat, not commands.
            if self._is_command(message.content) or not message.guild:
                return

            self._translator.note(message)
            direct_trigger = await self._asks_the_bot(message)
            if direct_trigger and self._is_for_the_bot_alone(message) and bot_can_reply(message.channel):
                # The answer brings its own translation; the question gets one only when
                # there was no answer after all.
                if not await self._handle_contextual_chat(message, direct_trigger=True):
                    await self._handle_auto_translation(message, late=True)
                return

            # Side by side: a remark of the bot, or its answer under one of its posts, does not
            # wait for the translation of the same message. The other one still finishes when
            # one of them fails.
            outcomes = await asyncio.gather(
                self._handle_auto_translation(message),
                self._handle_contextual_chat(message, direct_trigger=direct_trigger),
                return_exceptions=True,
            )
            for outcome in outcomes:
                if isinstance(outcome, BaseException):
                    raise outcome

        # Raw events: they also come for messages the bot no longer has in its cache.
        async def message_edited(payload):
            await self._translator.edited(payload)

        async def message_deleted(payload):
            await self._translator.deleted([payload.message_id])

        async def messages_deleted(payload):
            await self._translator.deleted(payload.message_ids)

        self._bot.add_listener(message_edited, "on_raw_message_edit")
        self._bot.add_listener(message_deleted, "on_raw_message_delete")
        self._bot.add_listener(messages_deleted, "on_raw_bulk_message_delete")

    # ------------------------------------------------------------------ access

    def _is_command(self, content: str) -> bool:
        """Whether a message calls a command, of this bot or (with its prefix) an unknown one."""
        prefix = self._bot.command_prefix
        name = content[len(prefix):][:1] if content.startswith(prefix) else ""
        return name.isascii() and name.isalnum()

    def _is_banned(self, user_id) -> bool:
        if self._access is not None:
            try:
                if self._access.is_banned(user_id):
                    return True
            except Exception:
                logger.debug("Access policy ban check failed for %s", user_id, exc_info=True)
        banned = getattr(self._config, "banned_players", None) or ()
        return user_id in banned

    # ------------------------------------------------------------------ private translation

    async def _handle_translate_message_menu(self, interaction: discord.Interaction, message: discord.Message):
        """Translate one message into the caller's Discord language, visible only to them."""
        await interaction.response.defer(ephemeral=True, thinking=True)
        text = readable_text(message)
        language = language_for_locale(getattr(interaction, "locale", None))
        result = await self._translate_privately(interaction, message, text, language)
        if result is not None:
            await self._track_translations(
                interaction.user,
                original_text=text,
                translations=[(language, result["text"])],
                source_language=result.get("language"),
                translation_type="context_menu",
                guild=interaction.guild,
                channel=interaction.channel or message.channel,
            )

    async def _open_translation(self, interaction: discord.Interaction, message_id: int, language: Language) -> None:
        """A button under a long translation: the whole of it, for the one who pressed it."""
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            message = await interaction.channel.fetch_message(message_id)
        except discord.NotFound:
            await interaction.followup.send(
                embed=problem_embed(
                    tr(interaction, "This message was deleted", "Це повідомлення видалили"),
                    tr(interaction, "There is nothing left to translate.", "Перекладати вже нічого."),
                ),
                ephemeral=True,
            )
            return
        except (discord.HTTPException, aiohttp.ClientError, OSError) as exc:
            logger.warning("Could not read message %s for its translation: %s", message_id, describe_error(exc))
            await interaction.followup.send(embed=self._unavailable_embed(interaction), ephemeral=True)
            return
        # The translation is in the service's cache unless the bot was restarted since.
        await self._translate_privately(interaction, message, message_text(message), language.name)

    async def _translate_privately(
        self, interaction: discord.Interaction, message: discord.Message, text: str, language: str
    ) -> dict | None:
        """Send ``text`` of a message in ``language`` to one person; None when it could not be translated."""
        if not has_translatable_text(text):
            await interaction.followup.send(
                await self._no_words(interaction, message, interaction.guild), ephemeral=True
            )
            return None
        try:
            result = await self._translation_service.translate_to_language(text, language) or {}
        except TranslationUnavailableError:
            await interaction.followup.send(embed=self._unavailable_embed(interaction), ephemeral=True)
            return None
        except Exception as e:
            logger.error(f"Error in a private translation: {e}", exc_info=True)
            await interaction.followup.send(embed=self._unavailable_embed(interaction), ephemeral=True)
            return None

        translated_text = result.get("text")
        if not translated_text:
            await interaction.followup.send(tr(interaction, *NO_WORDS), ephemeral=True)
            return None
        if same_text(translated_text, text):
            await interaction.followup.send(
                tr(
                    interaction,
                    f"This is already in {language}.",
                    "Це вже українською." if language == "Ukrainian" else "Це вже цією мовою.",
                ),
                ephemeral=True,
            )
            return None

        chunks = quoted_chunks(translated_text, limit=PRIVATE_CHUNK_LIMIT)
        author_name = getattr(getattr(message, "author", None), "display_name", None)
        if author_name:
            chunks[0] = f"-# {discord.utils.escape_markdown(author_name)}\n{chunks[0]}"
        extras = {}
        jump_url = getattr(message, "jump_url", None)
        if jump_url:
            view = discord.ui.View()
            view.add_item(discord.ui.Button(label=tr(interaction, "Go to message", "До оригіналу"), url=jump_url))
            extras["view"] = view
        for index, chunk in enumerate(chunks):
            await interaction.followup.send(
                chunk,
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
                suppress_embeds=True,
                **(extras if index == len(chunks) - 1 else {}),
            )
        return result

    @staticmethod
    def _unavailable_embed(locale) -> discord.Embed:
        return failure_embed(
            tr(locale, "I can't translate right now", "Зараз не можу перекласти"),
            tr(locale, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
        )

    async def _no_words(self, locale, message, guild) -> str:
        """Why there is nothing to translate in a message."""
        if not has_picture(message):
            return tr(locale, *NO_WORDS)
        reads_pictures = self._image_loader is not None and await self._ai_replies_enabled_for_guild(
            getattr(guild, "id", None), default_enabled=False
        )
        return tr(locale, *(ASK_ABOUT_PICTURE if reads_pictures else NO_TEXT_IN_PICTURE))

    # ------------------------------------------------------------------ !t and !en

    async def _handle_translate_to_language(self, ctx, target_language: str):
        """``!t <language>``: translate the replied-to message for the whole channel."""
        await self._translate_replied(ctx, target_language)

    async def _handle_translate_to_english(self, ctx):
        """``!en``: the same into English."""
        await self._translate_replied(ctx, None)

    async def _translate_replied(self, ctx, target_language: str | None) -> None:
        """Answer the replied-to message with its translation (``None``: into English)."""
        if self._is_banned(ctx.author.id):
            return
        if not ctx.message.reference:
            await self._explain_commands(ctx)
            return
        try:
            try:
                original = await ctx.channel.fetch_message(ctx.message.reference.message_id)
            except discord.HTTPException:
                await self._note(
                    ctx,
                    "I can't see that message. It may be deleted.",
                    "Не бачу того повідомлення. Можливо, його видалили.",
                )
                return
            text = readable_text(original)
            if not has_translatable_text(text):
                await self._note(ctx, *[await self._no_words(locale, original, ctx.guild) for locale in ("en", "uk")])
                return
            try:
                async with ctx.typing():
                    if target_language is None:
                        result = await self._translation_service.translate_to_english(text)
                    else:
                        result = await self._translation_service.translate_to_language(text, target_language)
            except UnknownLanguageError:
                name = truncate_cleanly(" ".join(target_language.replace("`", "").split()), 40) or "?"
                await self._note(ctx, f"I don't know the language `{name}`.", f"Не знаю мови `{name}`.")
                return

            translated_text = (result or {}).get("text")
            source_language = (result or {}).get("language")
            if not translated_text:
                await self._note(ctx, *NO_WORDS)
                return
            if same_text(translated_text, text) or (target_language is None and is_english_language(source_language)):
                await self._note(
                    ctx,
                    "This is already in English." if target_language is None else "This is already in that language.",
                    "Це вже англійською." if target_language is None else "Це вже цією мовою.",
                )
                return

            chunks = quoted_chunks(translated_text)
            sent = await self._send_reply(original.reply, content=chunks[0], suppress_embeds=True)
            self._translator.remember_on_request(original.id, sent)
            for chunk in chunks[1:]:
                sent = await ctx.channel.send(content=chunk, allowed_mentions=NO_MENTIONS, suppress_embeds=True)
                self._translator.remember_on_request(original.id, sent)
            await self._track_translations(
                ctx.author,
                original_text=text,
                translations=[(target_language or ENGLISH.code, translated_text)],
                source_language=source_language,
                translation_type="command",
                guild=ctx.guild,
                channel=ctx.channel,
            )
        except TranslationUnavailableError:
            await self._note(ctx, *CANNOT_TRANSLATE)
        except Exception as e:
            logger.error(f"Error in a translation command: {e}", exc_info=True)
            await self._note(ctx, *CANNOT_TRANSLATE)

    async def _explain_commands(self, ctx) -> None:
        prefix = getattr(ctx, "clean_prefix", None) or "!"
        commands_named = f"`{prefix}en`", f"`{prefix}t Spanish`"
        await self._note(
            ctx,
            "Reply to a message with {} or {}.".format(*commands_named),
            "Дайте відповідь на повідомлення: {} або {}.".format(*commands_named),
        )

    async def _note(self, ctx, english: str, ukrainian: str) -> None:
        """A line about a mistake that goes away by itself.

        A typed command does not tell the reader's language, so it is in both where the
        server's languages include Ukrainian.
        """
        languages = await self._translator.languages(ctx.guild)
        both = any(language.code == "uk" for language in languages)
        try:
            await ctx.reply(
                f"{english}\n{ukrainian}" if both else english,
                mention_author=False,
                allowed_mentions=NO_MENTIONS,
                delete_after=COMMAND_NOTE_SECONDS,
            )
        except discord.HTTPException as exc:
            logger.info("Could not answer a translation command: %s", describe_error(exc))

    async def _handle_command_error(self, ctx, error):
        """Handle errors for translation commands."""
        if isinstance(error, commands.MissingRequiredArgument):
            await self._explain_commands(ctx)
        else:
            logger.error("Unhandled error in command", exc_info=(type(error), error, error.__traceback__))
            await self._note(ctx, *CANNOT_TRANSLATE)

    # ------------------------------------------------------------------ chat translation

    async def adopt_translator_roles(self, guilds) -> None:
        """``adopt_translator_role`` for every server the bot is in, when it starts.

        The settings of all servers are read in one query first, which fills the
        settings cache, instead of one query per server.
        """
        service = self._guild_configuration_service
        guilds = list(guilds or ())
        if service is None or not guilds:
            return
        try:
            await service.list_all()
        except Exception:
            # Each server below then reads its own settings.
            logger.warning("Could not read the settings of all servers at once", exc_info=True)
        for guild in guilds:
            await self.adopt_translator_role(guild)

    async def adopt_translator_role(self, guild) -> None:
        """Carry a server over from the old ``Translator`` role, once.

        Translation used to be switched on per member by a role. A server that never
        chose its languages keeps what it had: English translation if the role is in
        use there, nothing otherwise. Called for every server when the bot starts or
        joins; servers that have a choice stored are left alone.
        """
        service = self._guild_configuration_service
        if service is None or guild is None:
            return
        try:
            settings = await service.get_or_create_for_guild(guild.id)
            if getattr(settings, "translation_languages", None) is not None:
                return
            role_name = getattr(self._config, "translator_role_name", None) or "Translator"
            role = discord.utils.get(getattr(guild, "roles", None) or (), name=role_name)
            in_use = bool(role is not None and getattr(role, "members", None))
            if role is not None and not in_use and getattr(guild, "chunked", True) is False:
                # The member list is not loaded, so "nobody has the role" proves nothing.
                return
            await service.update_for_guild(guild.id, translation_languages=ENGLISH.code if in_use else "")
            logger.info(
                "Chat translation for guild %s: %s (carried over from the %r role)",
                guild.id,
                "English" if in_use else "off",
                role_name,
            )
        except Exception:
            logger.warning("Could not carry over the translator role of guild %s", guild.id, exc_info=True)

    async def _handle_auto_translation(self, message: discord.Message, *, late: bool = False):
        """Translate a chat message into every server language it is not written in."""
        if self._is_banned(message.author.id):
            return
        await self._translator.handle(message, late=late)

    async def _track_translations(
        self,
        author,
        *,
        original_text: str,
        translations: list[tuple[str, str]],
        source_language: str | None,
        translation_type: str,
        guild,
        channel,
    ) -> None:
        """Log a message's translations, given as ``(target_language, text)``, at once."""
        try:
            await self._interaction_tracking_service.track_translations(
                user_id=author.id,
                original_text=original_text,
                # The columns are VARCHAR(50); a chatty model-reported language name
                # must not lose the whole row.
                translations=[(str(target)[:50], text) for target, text in translations],
                source_language=str(source_language)[:50] if source_language else None,
                translation_type=translation_type,
                guild_id=guild.id if guild else None,
                channel_id=getattr(channel, "id", None),
                username=author.name,
                discriminator=author.discriminator,
                display_name=author.display_name,
            )
        except Exception as db_error:
            logger.error(f"Database tracking error: {db_error}", exc_info=True)

    # ------------------------------------------------------------------ contextual chat

    async def _asks_the_bot(self, message: discord.Message) -> bool:
        """Whether a message is addressed to the bot in a server where it answers."""
        guild_id = message.guild.id if message.guild else None
        direct_trigger = self._has_direct_mention_or_resolved_reply(message)
        if not direct_trigger and not self._has_unresolved_reference(message):
            return False
        # Only pay for the referenced-message fetch when replies are on for this server.
        if not await self._ai_replies_enabled_for_guild(guild_id, default_enabled=True):
            return False
        return direct_trigger or await self._is_direct_mention_or_reply(message)

    async def _handle_contextual_chat(self, message: discord.Message, *, direct_trigger: bool | None = None) -> bool:
        """Optionally reply to chat using recent message history as context.

        ``direct_trigger`` is ``_asks_the_bot``, asked here when it is not given. True when
        the bot answered in words, or with a card.
        """
        if self._is_banned(message.author.id):
            return False
        if direct_trigger is None:
            direct_trigger = await self._asks_the_bot(message)

        guild_id = message.guild.id if message.guild else None
        if not (message.content or "").strip() and not direct_trigger:
            return False

        reply_candidate = direct_trigger or await self._should_attempt_reply(message)
        # A message nobody addressed to the bot may still get an emoji from it.
        named = not direct_trigger and self._names_bot(message)
        reaction_candidate = not direct_trigger and await self._should_consider_reaction(message, named=named)
        if not reply_candidate and not reaction_candidate:
            return False
        if not bot_can_reply(message.channel):
            return False

        previous_reaction_at = self._last_reaction_at.get(message.channel.id)
        if not direct_trigger:
            # Claim the channel before generating: a second candidate arriving while the
            # model is still deciding must not produce a second random reply or reaction.
            if reply_candidate:
                self._last_chat_reply_at[message.channel.id] = time.monotonic()
            if reaction_candidate:
                self._last_reaction_at[message.channel.id] = time.monotonic()

        answered = False
        try:
            latest = self._with_media({}, message)
            # Cards the tools want posted with the reply (a /player card, a reminder preview).
            outbox = ChatOutbox() if direct_trigger and guild_id else None
            tool_context = (
                ToolContext(
                    guild_id=guild_id,
                    channel_id=message.channel.id,
                    user_id=message.author.id,
                    message=message,
                    outbox=outbox,
                )
                if outbox is not None
                else None
            )
            async with self._typing(message.channel) if direct_trigger else contextlib.nullcontext():
                # Random candidates are limited by the channel's pause; they must not use up
                # the member's, or a real question right afterwards would have to wait.
                waited = await self._wait_for_turn(message) if direct_trigger else 0.0
                if waited is None:
                    logger.debug("Question %s gives way to a newer one of its author", message.id)
                    return False
                history, reply_context = await asyncio.gather(
                    self._collect_conversation_context(message, until_now=waited > 0),
                    self._collect_reply_context(message),
                )
                # The bot looks at pictures only when it was asked something; a random
                # candidate is told that a picture was posted, nothing more.
                await self._show_pictures(latest, reply_context, history, look=direct_trigger)
                reply_text = await self._chatbot_service.generate_contextual_reply(
                    self._content_for_ai(message),
                    history,
                    force_reply=direct_trigger,
                    reply_context=reply_context,
                    tool_context=tool_context,
                    author=getattr(message.author, "display_name", None),
                    attachments=latest.get("attachments"),
                    allow_reaction=self._reactions_enabled() if direct_trigger else reaction_candidate,
                    allow_reply=reply_candidate,
                    named=named,
                )
                failed = getattr(reply_text, "is_fallback", False)
                # Only a reaction was on offer for a message that is no reply candidate.
                text = "" if failed or not reply_candidate else str(reply_text or "")
                if text:
                    limit = self._config.max_chat_response_chars if self._config else 500
                    text = clickable_commands(truncate_cleanly(text, limit))
                    text = await self._translator.with_translation(text, message)

            reaction = getattr(reply_text, "reaction", None)
            reacted = bool(reaction) and await self._add_reaction(message, reaction, direct=direct_trigger)
            if not reaction and reaction_candidate:
                # Nothing to react to: the channel's pause between reactions was not used.
                if previous_reaction_at is None:
                    self._last_reaction_at.pop(message.channel.id, None)
                else:
                    self._last_reaction_at[message.channel.id] = previous_reaction_at

            posts = outbox.posts if outbox is not None else []
            if text or posts:
                if posts:
                    posted = await send_chat_posts(message, text or None, posts, allowed_mentions=NO_MENTIONS)
                    if not posted and direct_trigger:
                        # Discord refused the card and there was no text beside it.
                        await self._send_reply(message.reply, content=await self._no_answer(message))
                else:
                    await self._send_reply(message.reply, content=text)
                answered = True
                self._last_chat_reply_at[message.channel.id] = time.monotonic()
            elif direct_trigger and not reacted:
                # A question never ends in silence: the emoji in words when it may not be a
                # reaction, or a sentence that says there is no answer.
                await self._send_reply(message.reply, content=reaction or await self._no_answer(message))
            elif not reacted:
                logger.info(
                    "Contextual chat produced no reply for message %s in channel %s", message.id, message.channel.id
                )
        except Exception as e:
            logger.error(f"Contextual chat error: {e}", exc_info=True)
            if direct_trigger and not answered:
                try:
                    await self._send_reply(message.reply, content=await self._no_answer(message))
                except discord.HTTPException as exc:
                    logger.info("Could not answer message %s: %s", message.id, describe_error(exc))
        return answered

    async def _no_answer(self, message: discord.Message) -> str:
        """What the bot says when no model answered: in the language of the question, or of the
        server for a question without words."""
        locale = text_locale(message.content)
        if locale is None and self._guild_configuration_service is not None and message.guild:
            with contextlib.suppress(Exception):
                locale = post_locale(await self._guild_configuration_service.get_or_create_for_guild(message.guild.id))
        return tr(
            locale,
            "I can't answer right now. Ask me again in a minute.",
            "Зараз не можу відповісти. Спитайте ще раз за хвилину.",
        )

    @staticmethod
    @contextlib.asynccontextmanager
    async def _typing(channel):
        """The typing indicator, or nothing when Discord refuses it: the answer matters more."""
        indicator = channel.typing()
        try:
            await indicator.__aenter__()
        except (discord.HTTPException, aiohttp.ClientError, OSError, TimeoutError) as exc:
            logger.info("No typing indicator in channel %s: %s", getattr(channel, "id", None), describe_error(exc))
            yield
            return
        try:
            yield
        finally:
            await indicator.__aexit__(None, None, None)

    # ------------------------------------------------------------------ reactions

    def _reactions_enabled(self) -> bool:
        return bool(getattr(self._config, "reactions_enabled", False))

    def _names_bot(self, message: discord.Message) -> bool:
        """True when the text talks about the bot by name ("clown is on fire today") without a mention."""
        names = set(getattr(self._config, "bot_names", None) or ())
        bot_user = self._bot.user
        names.update(
            getattr(source, attribute, None)
            for source in (bot_user, getattr(getattr(message, "guild", None), "me", None))
            for attribute in ("display_name", "name")
        )
        text = str(getattr(message, "content", "") or "").casefold()
        return any(
            # Two extra letters cover the case endings of inflected languages ("клоуна", "clowns").
            re.search(rf"(?<!\w){re.escape(name.casefold())}\w{{0,2}}(?!\w)", text)
            for name in names
            if isinstance(name, str) and len(name.strip()) >= 3
        )

    async def _should_consider_reaction(self, message: discord.Message, *, named: bool) -> bool:
        """Whether to ask the model if a message nobody addressed to the bot deserves an emoji.

        Asked for every message that names the bot and for a random share of the rest,
        at most once per channel in ``REACTION_COOLDOWN_SECONDS``.
        """
        if not self._reactions_enabled():
            return False
        content = (message.content or "").strip()
        if not has_translatable_text(content) or COMMAND_LIKE.match(content):
            return False
        last = self._last_reaction_at.get(message.channel.id)
        cooldown = float(getattr(self._config, "reaction_cooldown_seconds", 120.0))
        if last is not None and time.monotonic() - last < cooldown:
            return False
        if not named and random.random() >= float(getattr(self._config, "reaction_chance", 0.0)):
            return False
        guild_id = message.guild.id if message.guild else None
        # Reactions belong to the same per-server switch as AI replies.
        return await self._ai_replies_enabled_for_guild(guild_id, default_enabled=False)

    async def _add_reaction(self, message: discord.Message, emoji: str, *, direct: bool) -> bool:
        """Put an emoji under a message; False when it may not or the message is gone."""
        try:
            await message.add_reaction(emoji)
        except Exception as exc:
            logger.info("Could not react to message %s: %s", message.id, exc)
            return False
        logger.info(
            "Reacted to message %s in channel %s with %s (direct_trigger=%s)",
            message.id, message.channel.id, emoji, direct,
        )
        return True

    async def _wait_for_turn(self, message: discord.Message) -> float | None:
        """Wait out the rest of the pause between two answers to one member (seconds waited).

        One question of a member waits in a channel. None when a newer one took its place:
        the model reads the recent chat, so the answer to that one covers both.
        """
        cooldown = getattr(self._config, "chat_user_cooldown_seconds", None)
        cooldown = self.DEFAULT_CHAT_USER_COOLDOWN_SECONDS if cooldown is None else float(cooldown)
        if cooldown <= 0:
            return 0.0

        user_id = message.author.id
        key = (message.channel.id, user_id)
        earlier = self._waiting_questions.get(key)
        if earlier is not None:
            earlier.set()
        replaced = self._waiting_questions[key] = asyncio.Event()
        waited = 0.0
        try:
            while (rest := self._last_user_reply_at.get(user_id, -cooldown) + cooldown - time.monotonic()) > 0:
                waited += rest
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(replaced.wait(), timeout=rest)
                    return None
        finally:
            if self._waiting_questions.get(key) is replaced:
                del self._waiting_questions[key]
        now = self._last_user_reply_at[user_id] = time.monotonic()
        if len(self._last_user_reply_at) > 1000:
            self._last_user_reply_at = {
                uid: stamp for uid, stamp in self._last_user_reply_at.items() if now - stamp < cooldown
            }
        return waited

    # ------------------------------------------------------------------ replies

    @staticmethod
    async def _send_reply(reply_callable, *, content: str, **options):
        """Send a reply that never pings anyone."""
        return await reply_callable(content=content, allowed_mentions=NO_MENTIONS, mention_author=False, **options)

    async def _should_attempt_reply(self, message: discord.Message) -> bool:
        """Return True if the bot should try joining the chat with a message nobody addressed to it."""
        if not self._config or self._config.random_reply_chance <= 0:
            return False
        guild_id = message.guild.id if message.guild else None
        if not await self._ai_replies_enabled_for_guild(guild_id, default_enabled=True):
            return False

        content = (message.content or "").strip()
        if len(content) < 4:
            return False

        # Cheap heuristics: random replies need real words and some substance.
        if not has_translatable_text(content):
            return False
        if len(content.split()) < 3 and "?" not in content:
            return False

        last_reply_at = self._last_chat_reply_at.get(message.channel.id)
        if last_reply_at is not None:
            if time.monotonic() - last_reply_at < self._config.random_reply_cooldown_seconds:
                return False

        return random.random() < self._config.random_reply_chance

    async def _ai_replies_enabled_for_guild(self, guild_id: int | None, *, default_enabled: bool) -> bool:
        if guild_id is None:
            return default_enabled

        if self._guild_configuration_service is not None:
            try:
                guild_config = await self._guild_configuration_service.get_or_create_for_guild(guild_id)
                if guild_config is not None:
                    return bool(guild_config.use_random_replies)
            except Exception as exc:
                logger.error(
                    "Guild configuration lookup failed for AI replies in guild %s: %s",
                    guild_id,
                    exc,
                    exc_info=True,
                )
                # AI replies are opt-in per server: a database hiccup must not switch
                # them on where nobody enabled them.
                return False

        return default_enabled

    def _has_direct_mention_or_resolved_reply(self, message: discord.Message) -> bool:
        """Detect direct triggers that do not require an API fetch."""
        if self._message_mentions_bot(message):
            return True

        reference = message.reference
        if not reference:
            return False

        return self._message_speaks_for_bot(getattr(reference, "resolved", None))

    def _message_speaks_for_bot(self, message: object) -> bool:
        """The bot's own words. A translation is somebody else's: a reply to it is for them."""
        return self._message_is_from_bot(message) and not is_translation_post(message)

    def _is_for_the_bot_alone(self, message: discord.Message) -> bool:
        """Whether a message that ``_asks_the_bot`` is a question and nothing else.

        A reply to a post of the bot (an event ping, a reminder, a gift code) is answered too,
        but it may as well be a word to the others: "I'll be late, start without me".
        """
        replied_to = getattr(message.reference, "resolved", None)
        return (
            not self._message_is_from_bot(replied_to)
            or self._is_chat_answer(replied_to)
            or self._typed_mention(message)
        )

    @staticmethod
    def _is_chat_answer(message: object) -> bool:
        """Whether a message of the bot is its words in a conversation, not a post or a command's answer.

        In the chat it always replies to a member. So does the second answer of a command, but
        that comes through a webhook.
        """
        answers = getattr(getattr(message, "reference", None), "message_id", None)
        return bool(answers and getattr(message, "content", None)) and not getattr(message, "webhook_id", None)

    @staticmethod
    def _is_forward(message: object) -> bool:
        reference = getattr(message, "reference", None)
        return getattr(reference, "type", None) == discord.MessageReferenceType.forward

    @classmethod
    def _has_unresolved_reference(cls, message: discord.Message) -> bool:
        """True when the message replies to something Discord did not include in the event."""
        reference = getattr(message, "reference", None)
        if not reference or not getattr(reference, "message_id", None) or cls._is_forward(message):
            return False
        return getattr(reference, "resolved", None) is None

    async def _is_direct_mention_or_reply(self, message: discord.Message) -> bool:
        """Detect whether the message is directly aimed at the bot."""
        if self._has_direct_mention_or_resolved_reply(message):
            return True

        reference = message.reference
        if not reference:
            return False

        message_id = getattr(reference, "message_id", None)
        if not message_id:
            return False

        try:
            replied_to = await message.channel.fetch_message(message_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            logger.debug("Could not fetch referenced message %s for direct reply detection", message_id, exc_info=True)
            return False

        # What follows reads the same message.
        reference.resolved = replied_to
        return self._message_speaks_for_bot(replied_to)

    def _message_mentions_bot(self, message: discord.Message) -> bool:
        bot_user = self._bot.user
        if not bot_user:
            return False
        if self._typed_mention(message):
            return True

        # Discord also counts the author of the replied-to message as mentioned.
        resolved = getattr(getattr(message, "reference", None), "resolved", None)
        if self._message_is_from_bot(resolved) and is_translation_post(resolved):
            return False
        bot_id = getattr(bot_user, "id", None)
        return any(
            mention == bot_user or getattr(mention, "id", None) == bot_id
            for mention in getattr(message, "mentions", ())
        )

    def _typed_mention(self, message: discord.Message) -> bool:
        """Whether the bot is mentioned in the text of a message."""
        if getattr(self._bot.user, "id", None) in (getattr(message, "raw_mentions", None) or ()):
            return True
        # Typing "@<bot name>" also offers the bot's own managed role; picking it still
        # addresses the bot, so it must not fall through to the random-reply path.
        role_ids = getattr(message, "raw_role_mentions", None) or ()
        if not role_ids:
            return False
        self_role = getattr(getattr(message, "guild", None), "self_role", None)
        return self_role is not None and getattr(self_role, "id", None) in role_ids

    def _message_is_from_bot(self, message: object) -> bool:
        bot_user = self._bot.user
        if not message or not bot_user:
            return False

        author = getattr(message, "author", None)
        if not author:
            return False

        bot_id = getattr(bot_user, "id", None)
        return author == bot_user or getattr(author, "id", None) == bot_id

    @staticmethod
    def _content_for_ai(message: discord.Message) -> str:
        """Return content with Discord mention tokens resolved to readable names."""
        clean_content = getattr(message, "clean_content", None)
        if not isinstance(clean_content, str) or not clean_content.strip():
            clean_content = message_text(message)
        return _COMMAND_LINK.sub(r"/\1", clean_content).strip()

    async def _collect_conversation_context(
        self, message: discord.Message, *, until_now: bool = False
    ) -> list[dict[str, object]]:
        """Collect recent messages above the current one for context.

        ``until_now``: the question has waited, so what was said since counts too, first of
        all the bot's answer to the question before it.
        """
        history_limit = self._config.chat_history_limit if self._config else 25
        collected: list[dict[str, object]] = []

        before = None if until_now else message
        async for previous in message.channel.history(limit=history_limit, before=before, oldest_first=False):
            if previous.author.bot and previous.author != self._bot.user:
                continue
            if until_now and previous.id == message.id:
                continue

            is_own = previous.author == self._bot.user
            if is_own and is_translation_post(previous):
                continue  # The message it translates is in the history already.
            content = self._content_for_ai(previous)
            entry = {
                "author": previous.author.display_name,
                "is_bot": is_own,
                "timestamp": previous.created_at.isoformat(),
                "content": own_words(content) if is_own else content,
            }
            # The bot's own picture cards are not re-read as chat context.
            if not is_own:
                self._with_media(entry, previous)
            if not entry["content"] and "media" not in entry and "notes" not in entry:
                continue

            collected.append(entry)

        collected.reverse()
        return collected

    async def _collect_reply_context(self, message: discord.Message) -> dict[str, object] | None:
        """Collect the exact message this message replies to, if available."""
        reference = message.reference
        if not reference or self._is_forward(message):
            return None

        resolved = getattr(reference, "resolved", None)
        replied_to = resolved if isinstance(resolved, discord.Message) else None

        if replied_to is None and reference.message_id:
            try:
                replied_to = await message.channel.fetch_message(reference.message_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                logger.debug("Could not fetch replied-to message %s", reference.message_id, exc_info=True)
                return None

        if replied_to is None:
            return None

        is_own = replied_to.author == self._bot.user
        author, content = replied_to.author.display_name, self._content_for_ai(replied_to)
        if is_own:
            content = own_words(content)
            originals = self._translator.originals(replied_to.id)
            if originals:
                # A translation is the words of the member it translates, not the bot's.
                is_own, author = False, originals[-1].author.display_name
                written = "\n".join(self._content_for_ai(original) for original in originals)
                content = f"{written}\n(translated for the chat: {content})"
        entry = self._with_media(
            {
                "author": author,
                "is_bot": is_own,
                "timestamp": replied_to.created_at.isoformat(),
                "content": content,
            },
            replied_to,
        )
        if not entry["content"] and "media" not in entry and "notes" not in entry:
            return None
        return entry

    # ------------------------------------------------------------------ pictures

    @staticmethod
    def _with_media(entry: dict[str, object], message) -> dict[str, object]:
        """Add what was posted with a message: pictures under ``media``, the rest under ``notes``."""
        media: list[MediaRef] = []
        notes: list[str] = []
        # A forwarded message keeps what was posted with it in its snapshot.
        snapshots = getattr(message, "message_snapshots", None)
        parts = [message, *(snapshots if isinstance(snapshots, (list, tuple)) else ())]

        def posted(kind: str) -> list:
            return [item for part in parts for item in getattr(part, kind, None) or ()]

        for attachment in posted("attachments"):
            name = str(getattr(attachment, "filename", "") or "")
            kind = str(getattr(attachment, "content_type", "") or "").lower()
            url = getattr(attachment, "url", None)
            if url and (kind.startswith("image/") or (not kind and name.lower().endswith(_IMAGE_EXTENSIONS))):
                media.append(
                    MediaRef(
                        url=url,
                        key=f"attachment:{getattr(attachment, 'id', url)}",
                        name=name,
                        size=getattr(attachment, "size", None),
                    )
                )
            elif kind.startswith("video/"):
                notes.append("video")
            elif kind.startswith("audio/"):
                notes.append("audio")
            else:
                notes.append(f"file {name}" if name else "file")
        for embed in posted("embeds"):
            # A GIF from Discord's picker is a link with a video: its preview frame is the picture.
            # Discord's proxy address is used, never the address the member posted.
            url = getattr(getattr(embed, "thumbnail", None), "proxy_url", None) or getattr(
                getattr(embed, "image", None), "proxy_url", None
            )
            if url and getattr(embed, "type", None) in ("image", "gifv", "rich"):
                media.append(MediaRef(url=url, key=f"embed:{urlsplit(url).path}", name="gif"))
        for sticker in posted("stickers"):
            name = str(getattr(sticker, "name", "") or "")
            url = getattr(sticker, "url", None)
            if url and getattr(getattr(sticker, "format", None), "name", None) in _PICTURE_STICKER_FORMATS:
                media.append(MediaRef(url=url, key=f"sticker:{getattr(sticker, 'id', url)}", name=name))
            else:
                notes.append(f"sticker {name}".strip())
        if media:
            entry["media"] = media
        if notes:
            entry["notes"] = notes
        return entry

    async def _show_pictures(
        self,
        latest: dict[str, object],
        reply_context: dict[str, object] | None,
        history: list[dict[str, object]],
        *,
        look: bool,
    ) -> None:
        """Turn each entry's ``media`` and ``notes`` into the ``attachments`` the chat model gets.

        With ``look``, up to the configured number of pictures are downloaded, the
        newest first: the message being answered, the one it replies to, then earlier
        chat. Every other picture is passed on as the word "image".
        """
        holders = [(latest, self.DIRECT_IMAGE_SIDE)]
        if reply_context is not None:
            holders.append((reply_context, self.DIRECT_IMAGE_SIDE))
        holders += [(entry, self.CONTEXT_IMAGE_SIDE) for entry in reversed(history)]

        limit = getattr(self._config, "chat_max_images", None)
        limit = self.DEFAULT_MAX_CHAT_IMAGES if limit is None else int(limit)
        wanted: dict[str, tuple[MediaRef, int]] = {}
        if look and self._image_loader is not None:
            for holder, side in holders:
                for ref in holder.get("media", ()):
                    if ref.key not in wanted and len(wanted) < limit:
                        wanted[ref.key] = (ref, side)
        loaded = dict(
            zip(
                wanted,
                await asyncio.gather(*(self._image_loader.load(ref, max_side=side) for ref, side in wanted.values())),
            )
        ) if wanted else {}

        for holder, _ in holders:
            media = holder.pop("media", ())
            notes = holder.pop("notes", ())
            attachments = [loaded.get(ref.key) or "image" for ref in media] + list(notes)
            if attachments:
                holder["attachments"] = attachments
