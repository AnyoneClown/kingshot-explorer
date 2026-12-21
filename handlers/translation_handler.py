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
from handlers.i18n import is_ukrainian, tr
from handlers.setup_prompts import bot_can_reply
from handlers.ui import EmbedColors, build_status_embed
from services.chat_images import ChatImageLoader, MediaRef
from services.chat_tools import ChatOutbox, ToolContext
from services.chatbot_service import IChatbotService
from services.guild_configuration_service import GuildConfigurationService
from services.interaction_tracking_service import InteractionTrackingService
from services.text_utils import split_for_discord, truncate_cleanly
from services.translation_languages import ENGLISH, Language, languages_from_setting, same_language
from services.translation_service import (
    ITranslationService,
    TranslationUnavailableError,
    UnknownLanguageError,
    has_translatable_text,
    is_english_language,
    looks_clearly_english,
    needs_no_translation,
)
from config.logging_config import describe_error

logger = logging.getLogger(__name__)

# Messages that are commands for some bot ("!rank", "/roll"), not text to translate.
_COMMAND_LIKE = re.compile(r"[!$/?.][A-Za-z]")

# Model output (translations, chat replies) must never ping anyone.
NO_MENTIONS = discord.AllowedMentions.none()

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
TRANSLATE_MENU_COOLDOWN_SECONDS = 5.0
# Attachments the chat model can look at (by content type, or by name when Discord sent none).
_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp")
# Sticker formats that are pictures; a Lottie sticker is a JSON animation.
_PICTURE_STICKER_FORMATS = {"png", "apng", "gif"}


def language_for_locale(locale) -> str:
    """Language name for a Discord locale (English when it is unknown)."""
    return LOCALE_LANGUAGES.get(str(getattr(locale, "value", locale) or ""), "English")


class TranslationHandler:
    """Handles translation-related Discord commands and events."""

    DEFAULT_CHAT_USER_COOLDOWN_SECONDS = 10.0
    EMBED_TEXT_LIMIT = 3800
    MESSAGE_CHUNK_LIMIT = 1800
    MAX_TRANSLATION_MESSAGES = 3
    # Chat translation asks the model about almost every message of a server with two
    # languages. A burst waits its turn; past the backlog limit messages are skipped
    # rather than answered minutes late or pushing the API key over its rate limit.
    MAX_CONCURRENT_AUTO_TRANSLATIONS = 3
    MAX_PENDING_AUTO_TRANSLATIONS = 12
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
        self._auto_translation_slots = asyncio.Semaphore(self.MAX_CONCURRENT_AUTO_TRANSLATIONS)
        self._pending_auto_translations = 0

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
            @app_commands.checks.cooldown(1, TRANSLATE_MENU_COOLDOWN_SECONDS)
            async def translate_message(interaction: discord.Interaction, message: discord.Message):
                """Right-click a message → Apps → Translate: a private translation."""
                await self._handle_translate_message_menu(interaction, message)

    def register_events(self):
        """Register message events for automatic translation."""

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

            # Side by side: an answer to a mention does not wait for the translation of
            # the same message (a model request, a Discord post and a database write).
            # The other one still finishes when one of them fails.
            outcomes = await asyncio.gather(
                self._handle_auto_translation(message),
                self._handle_contextual_chat(message),
                return_exceptions=True,
            )
            for outcome in outcomes:
                if isinstance(outcome, BaseException):
                    raise outcome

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

    async def _reply_blocked(self, ctx) -> None:
        await ctx.reply(
            embed=build_status_embed(
                title="Translation blocked",
                description="You are currently blocked from using translation commands.",
                color=EmbedColors.ERROR,
            )
        )

    @staticmethod
    def _message_text(message) -> str:
        """Message text; a forwarded message has empty content and keeps it in its snapshot."""
        content = getattr(message, "content", None) or ""
        if content.strip():
            return content
        snapshots = getattr(message, "message_snapshots", None)
        for snapshot in snapshots if isinstance(snapshots, (list, tuple)) else ():
            snapshot_content = getattr(snapshot, "content", None)
            if isinstance(snapshot_content, str) and snapshot_content.strip():
                return snapshot_content
        return content

    @staticmethod
    def _unavailable_embed(locale=None) -> discord.Embed:
        return build_status_embed(
            title=tr(locale, "Translation unavailable", "Переклад недоступний"),
            description=tr(
                locale,
                "The translation service is unavailable right now. Try again in a moment.",
                "Служба перекладу зараз недоступна. Спробуйте ще раз за хвилину.",
            ),
            color=EmbedColors.ERROR,
        )

    @staticmethod
    def _nothing_to_translate_embed(locale=None, *, replied: bool = True) -> discord.Embed:
        return build_status_embed(
            title=tr(locale, "Nothing to translate", "Нічого перекладати"),
            description=tr(
                locale,
                ("The replied-to message" if replied else "This message")
                + " only contains emoji, mentions, links or numbers.",
                "Це повідомлення містить лише емодзі, згадки, посилання або числа.",
            ),
            color=EmbedColors.WARNING,
        )

    async def _fetch_replied_text(self, ctx) -> str | None:
        """Return the replied-to message text, replying with an explanation when unusable."""
        try:
            original_message = await ctx.channel.fetch_message(ctx.message.reference.message_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            await ctx.reply(
                embed=build_status_embed(
                    title="Message unavailable",
                    description="I couldn't read the replied-to message. It may have been deleted.",
                    color=EmbedColors.WARNING,
                )
            )
            return None

        text_to_translate = self._message_text(original_message)
        if not text_to_translate:
            await ctx.reply(
                embed=build_status_embed(
                    title="Empty message",
                    description="The replied-to message does not contain text to translate.",
                    color=EmbedColors.WARNING,
                )
            )
            return None
        if not has_translatable_text(text_to_translate):
            await ctx.reply(embed=self._nothing_to_translate_embed())
            return None
        return text_to_translate

    # ------------------------------------------------------------------ commands

    async def _handle_translate_message_menu(self, interaction: discord.Interaction, message: discord.Message):
        """Translate one message into the caller's Discord language, visible only to them."""
        language = language_for_locale(getattr(interaction, "locale", None))
        # The frame is in the reader's language too: Ukrainian for a Ukrainian client (the
        # translation then is Ukrainian as well), English for every other one.
        ukrainian = is_ukrainian(interaction)
        text = self._message_text(message)
        if not text.strip() or not has_translatable_text(text):
            await interaction.response.send_message(
                embed=self._nothing_to_translate_embed(interaction, replied=False), ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await self._translation_service.translate_to_language(text, language)
        except TranslationUnavailableError:
            await interaction.followup.send(embed=self._unavailable_embed(interaction), ephemeral=True)
            return
        except Exception as e:
            logger.error(f"Error in the Translate message command: {e}", exc_info=True)
            await interaction.followup.send(embed=self._unavailable_embed(interaction), ephemeral=True)
            return

        translated_text = (result or {}).get("text")
        if not translated_text:
            await interaction.followup.send(
                embed=self._nothing_to_translate_embed(interaction, replied=False), ephemeral=True
            )
            return
        if self._same_text(translated_text, text):
            await interaction.followup.send(
                embed=build_status_embed(
                    title="Уже українською" if ukrainian else f"Already {language}",
                    description=(
                        "Це повідомлення вже українською."
                        if ukrainian
                        else f"This message already appears to be in {language}."
                    ),
                    color=EmbedColors.SUCCESS,
                ),
                ephemeral=True,
            )
            return

        author_name = getattr(getattr(message, "author", None), "display_name", None)
        by_author = tr(interaction, f"Message by {author_name} · ", f"Повідомлення від {author_name} · ")
        embed = build_status_embed(
            title="Переклад українською" if ukrainian else f"Translated to {language}",
            description=self._quote_for_embed(translated_text),
            color=EmbedColors.INFO,
            footer=(by_author if author_name else "") + tr(interaction, "Only you can see this", "Це бачите лише ви"),
        )
        extras = {}
        jump_url = getattr(message, "jump_url", None)
        if jump_url:
            view = discord.ui.View()
            view.add_item(
                discord.ui.Button(label=tr(interaction, "Original message", "Оригінал повідомлення"), url=jump_url)
            )
            extras["view"] = view
        await interaction.followup.send(embed=embed, ephemeral=True, allowed_mentions=NO_MENTIONS, **extras)
        await self._track_translation(
            interaction.user,
            original_text=text,
            translated_text=translated_text,
            target_language=language,
            source_language=(result or {}).get("language"),
            translation_type="context_menu",
            guild=getattr(interaction, "guild", None),
            channel=getattr(interaction, "channel", None) or getattr(message, "channel", None),
        )

    async def _handle_translate_to_language(self, ctx, target_language: str):
        """Handle translation to a specific language command."""
        if self._is_banned(ctx.author.id):
            await self._reply_blocked(ctx)
            return

        if not ctx.message.reference:
            await ctx.reply(
                embed=build_status_embed(
                    title="Reply required",
                    description="Reply to a message first, then use this command. Example: `!t spanish`.",
                    color=EmbedColors.WARNING,
                )
            )
            return

        try:
            text_to_translate = await self._fetch_replied_text(ctx)
            if text_to_translate is None:
                return

            try:
                async with ctx.typing():
                    result = await self._translation_service.translate_to_language(text_to_translate, target_language)
            except UnknownLanguageError:
                await ctx.reply(
                    embed=build_status_embed(
                        title="Unknown language",
                        description=(
                            f"I don't recognise `{truncate_cleanly(target_language, 40)}` as a language. "
                            "Try a common language name like `Spanish`, `French`, or `English`."
                        ),
                        color=EmbedColors.WARNING,
                    ),
                    allowed_mentions=NO_MENTIONS,
                )
                return
            except TranslationUnavailableError:
                await ctx.reply(embed=self._unavailable_embed())
                return

            translated_text = (result or {}).get("text")
            if not translated_text:
                await ctx.reply(embed=self._nothing_to_translate_embed())
                return

            embed = build_status_embed(
                title=f"Translated to {truncate_cleanly(target_language, 60)}",
                description=self._quote_for_embed(translated_text),
                color=EmbedColors.INFO,
            )
            await self._send_reply(
                ctx.reply,
                embed=embed,
            )

            await self._track_translation(
                ctx.author,
                original_text=text_to_translate,
                translated_text=translated_text,
                target_language=target_language,
                source_language=result.get("language"),
                translation_type="command",
                guild=ctx.guild,
                channel=ctx.channel,
            )
        except Exception as e:
            logger.error(f"Error in translate command: {e}", exc_info=True)
            await ctx.reply(embed=self._unavailable_embed())

    async def _handle_translate_to_english(self, ctx):
        """Handle translation to English command."""
        if self._is_banned(ctx.author.id):
            await self._reply_blocked(ctx)
            return

        if not ctx.message.reference:
            await ctx.reply(
                embed=build_status_embed(
                    title="Reply required",
                    description="Reply to a message first, then use `!en`.",
                    color=EmbedColors.WARNING,
                )
            )
            return

        try:
            text_to_translate = await self._fetch_replied_text(ctx)
            if text_to_translate is None:
                return

            try:
                async with ctx.typing():
                    result = await self._translation_service.translate_to_english(text_to_translate)
            except TranslationUnavailableError:
                await ctx.reply(embed=self._unavailable_embed())
                return

            if not result or not result.get("text"):
                await ctx.reply(embed=self._nothing_to_translate_embed())
                return

            translated_text = result["text"]
            source_language = result.get("language")
            if is_english_language(source_language) or self._same_text(translated_text, text_to_translate):
                await ctx.reply(
                    embed=build_status_embed(
                        title="Already English",
                        description="The replied-to message already appears to be in English.",
                        color=EmbedColors.SUCCESS,
                    )
                )
                return

            embed = build_status_embed(
                title=f"Translated from {truncate_cleanly(str(source_language or 'unknown'), 60)}",
                description=self._quote_for_embed(translated_text),
                color=EmbedColors.INFO,
            )
            await self._send_reply(
                ctx.reply,
                embed=embed,
            )

            await self._track_translation(
                ctx.author,
                original_text=text_to_translate,
                translated_text=translated_text,
                target_language="en",
                source_language=source_language,
                translation_type="command",
                guild=ctx.guild,
                channel=ctx.channel,
            )
        except Exception as e:
            logger.error(f"Error in !en command: {e}", exc_info=True)
            await ctx.reply(embed=self._unavailable_embed())

    async def _handle_command_error(self, ctx, error):
        """Handle errors for translation commands."""
        if isinstance(error, commands.MissingRequiredArgument):
            prefix = getattr(ctx, "clean_prefix", None) or "!"
            await ctx.reply(
                embed=build_status_embed(
                    title="Language required",
                    description=f"Reply to a message with `{prefix}t <language>`, for example `{prefix}t spanish`.",
                    color=EmbedColors.WARNING,
                )
            )
        else:
            logger.error("Unhandled error in command", exc_info=(type(error), error, error.__traceback__))
            await ctx.reply(
                embed=build_status_embed(
                    title="Command failed",
                    description="An unexpected error occurred while processing the command.",
                    color=EmbedColors.ERROR,
                )
            )

    # ------------------------------------------------------------------ auto translation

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

    async def _server_languages(self, guild) -> tuple[Language, ...]:
        """The languages this server translates its chat into (none: translation is off)."""
        service = self._guild_configuration_service
        if service is None or guild is None:
            return ()
        try:
            settings = await service.get_or_create_for_guild(guild.id)
        except Exception as exc:
            # Translation is chosen per server: a database hiccup must not switch it on.
            logger.error("Guild configuration lookup failed for translation in guild %s: %s", guild.id, describe_error(exc))
            return ()
        return languages_from_setting(getattr(settings, "translation_languages", None))

    async def _handle_auto_translation(self, message: discord.Message):
        """Translate a chat message into every server language it is not written in."""
        content = self._message_text(message)
        # Skip empty or command-like messages ("!rank", "?help"); "?? 왜" and "$100 es
        # mucho" are ordinary chat.
        if not content.strip() or _COMMAND_LIKE.match(content):
            return

        if self._is_banned(message.author.id):
            logger.debug(f"User {message.author.id} is banned from auto-translation")
            return

        # Cheap local gates before the settings lookup and the LLM call.
        if not has_translatable_text(content) or needs_no_translation(content):
            return

        languages = await self._server_languages(message.guild)
        if not languages:
            return
        if looks_clearly_english(content):
            # No need to ask the model which language this is.
            languages = tuple(language for language in languages if language.code != ENGLISH.code)
            if not languages:
                return
        if not bot_can_reply(message.channel):
            return  # A channel the bot only reads: the translation could not be posted.

        if self._pending_auto_translations >= self.MAX_PENDING_AUTO_TRANSLATIONS:
            logger.warning(
                "Auto-translation skipped in guild %s: %s translations are already waiting",
                message.guild.id,
                self._pending_auto_translations,
            )
            return
        self._pending_auto_translations += 1
        try:
            async with self._auto_translation_slots:
                result = await self._translation_service.translate_to_languages(
                    content, [language.name for language in languages]
                )
        except TranslationUnavailableError as exc:
            logger.warning("Auto-translation skipped, service unavailable: %s", describe_error(exc))
            return
        except Exception as e:
            logger.error(f"Auto-translation error: {e}", exc_info=True)
            return
        finally:
            self._pending_auto_translations -= 1

        if not result:
            return
        source_language = result.get("language")
        raw_translations = result.get("translations")
        if not isinstance(raw_translations, dict):
            return
        translations: list[tuple[Language, str]] = []
        for language in languages:
            translated_text = raw_translations.get(language.name)
            if (
                not translated_text
                or same_language(source_language, language.name)
                or self._same_text(translated_text, content)
            ):
                continue
            translations.append((language, translated_text))
        if not translations:
            return

        try:
            chunks = self._translation_messages(translations)
            await self._send_reply(
                message.reply,
                content=chunks[0],
                mention_author=False,
            )
            for chunk in chunks[1:]:
                await message.channel.send(content=chunk, allowed_mentions=NO_MENTIONS)
        except Exception as e:
            logger.error(f"Auto-translation reply failed: {e}", exc_info=True)
            return

        await self._track_translations(
            message.author,
            original_text=content,
            translations=[(language.code, translated_text) for language, translated_text in translations],
            source_language=source_language,
            translation_type="auto",
            guild=message.guild,
            channel=message.channel,
        )

    async def _track_translation(
        self,
        author,
        *,
        original_text: str,
        translated_text: str,
        target_language: str,
        source_language: str | None,
        translation_type: str,
        guild,
        channel,
    ) -> None:
        await self._track_translations(
            author,
            original_text=original_text,
            translations=[(target_language, translated_text)],
            source_language=source_language,
            translation_type=translation_type,
            guild=guild,
            channel=channel,
        )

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

    async def _handle_contextual_chat(self, message: discord.Message):
        """Optionally reply to chat using recent message history as context."""
        if self._is_banned(message.author.id):
            return

        guild_id = message.guild.id if message.guild else None
        direct_trigger = self._has_direct_mention_or_resolved_reply(message)
        if not direct_trigger and self._has_unresolved_reference(message):
            # Only pay for the referenced-message fetch when replies are on for this server.
            if await self._ai_replies_enabled_for_guild(guild_id, default_enabled=True):
                direct_trigger = await self._is_direct_mention_or_reply(message)

        if not (message.content or "").strip() and not direct_trigger:
            return

        reply_candidate = await self._should_attempt_reply(message, direct_trigger=direct_trigger)
        # A message nobody addressed to the bot may still get an emoji from it.
        named = not direct_trigger and self._names_bot(message)
        reaction_candidate = not direct_trigger and await self._should_consider_reaction(message, named=named)
        if not reply_candidate and not reaction_candidate:
            return
        if not bot_can_reply(message.channel):
            return

        previous_reaction_at = self._last_reaction_at.get(message.channel.id)
        if direct_trigger:
            # Random candidates are limited by the channel cooldown; they must not use up
            # the user's slot, or a real question right afterwards would be ignored.
            if not self._claim_user_reply_slot(message.author.id):
                logger.debug("Chat reply skipped for user %s: per-user cooldown", message.author.id)
                return
        else:
            # Claim the channel before generating: a second candidate arriving while the
            # model is still deciding must not produce a second random reply or reaction.
            if reply_candidate:
                self._last_chat_reply_at[message.channel.id] = time.monotonic()
            if reaction_candidate:
                self._last_reaction_at[message.channel.id] = time.monotonic()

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
                history, reply_context = await asyncio.gather(
                    self._collect_conversation_context(message), self._collect_reply_context(message)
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

            reaction = getattr(reply_text, "reaction", None)
            if reaction:
                await self._add_reaction(message, reaction, direct=direct_trigger)
            elif reaction_candidate:
                # Nothing to react to: the channel's pause between reactions was not used.
                if previous_reaction_at is None:
                    self._last_reaction_at.pop(message.channel.id, None)
                else:
                    self._last_reaction_at[message.channel.id] = previous_reaction_at

            if not direct_trigger and not reply_candidate:
                # Only a reaction was on offer for this message.
                reply_text = ""
            posts = outbox.posts if outbox is not None else []
            if posts and getattr(reply_text, "is_fallback", False):
                # The card answers the request; "I couldn't generate a reply" next to it would not.
                reply_text = ""
            if not reply_text and not posts:
                if not reaction:
                    logger.info(
                        "Contextual chat produced no reply for message %s in channel %s (direct_trigger=%s)",
                        message.id,
                        message.channel.id,
                        direct_trigger,
                    )
                return

            text = truncate_cleanly(
                str(reply_text),
                self._config.max_chat_response_chars if self._config else 500,
            ) if reply_text else None
            if posts:
                await send_chat_posts(message, text, posts, allowed_mentions=NO_MENTIONS)
            else:
                await self._send_reply(message.reply, content=text, mention_author=False)

            self._last_chat_reply_at[message.channel.id] = time.monotonic()
        except Exception as e:
            logger.error(f"Contextual chat error: {e}", exc_info=True)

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
        if not has_translatable_text(content) or _COMMAND_LIKE.match(content):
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

    async def _add_reaction(self, message: discord.Message, emoji: str, *, direct: bool) -> None:
        """Put an emoji under a message; a missing permission or a deleted message is not an error."""
        try:
            await message.add_reaction(emoji)
        except Exception as exc:
            logger.info("Could not react to message %s: %s", message.id, exc)
            return
        logger.info(
            "Reacted to message %s in channel %s with %s (direct_trigger=%s)",
            message.id, message.channel.id, emoji, direct,
        )

    def _claim_user_reply_slot(self, user_id: int) -> bool:
        """Allow at most one AI reply attempt per user per cooldown window."""
        cooldown = getattr(self._config, "chat_user_cooldown_seconds", None)
        if cooldown is None:
            cooldown = self.DEFAULT_CHAT_USER_COOLDOWN_SECONDS
        cooldown = float(cooldown)
        if cooldown <= 0:
            return True

        now = time.monotonic()
        last = self._last_user_reply_at.get(user_id)
        if last is not None and now - last < cooldown:
            return False
        self._last_user_reply_at[user_id] = now
        if len(self._last_user_reply_at) > 1000:
            self._last_user_reply_at = {
                uid: stamp for uid, stamp in self._last_user_reply_at.items() if now - stamp < cooldown
            }
        return True

    # ------------------------------------------------------------------ replies

    async def _send_reply(
        self,
        reply_callable,
        *,
        content: str | None = None,
        embed: discord.Embed | None = None,
        mention_author: bool = False,
    ):
        """Send a reply that never pings anyone."""
        reply_kwargs = {"allowed_mentions": NO_MENTIONS, "mention_author": mention_author}
        if content is not None:
            reply_kwargs["content"] = content
        if embed is not None:
            reply_kwargs["embed"] = embed
        return await reply_callable(**reply_kwargs)

    async def _should_attempt_reply(self, message: discord.Message, *, direct_trigger: bool | None = None) -> bool:
        """Return True if the bot should try generating a chat reply."""
        if direct_trigger is None:
            direct_trigger = self._has_direct_mention_or_resolved_reply(message)

        guild_id = message.guild.id if message.guild else None
        default_enabled = True if direct_trigger else bool(getattr(self._config, "random_reply_chance", 0) > 0)
        if not await self._ai_replies_enabled_for_guild(guild_id, default_enabled=default_enabled):
            return False

        if direct_trigger:
            return True

        if not self._config:
            return False

        if self._config.random_reply_chance <= 0:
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
        return self._message_is_from_bot(message) and not self._is_translation_post(message)

    @staticmethod
    def _is_translation_post(message: object) -> bool:
        """Whether a message of the bot is a translation: quotes under language headings only."""
        lines = str(getattr(message, "content", None) or "").splitlines()
        return bool(lines) and all(line.startswith((">", "-# ")) for line in lines)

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

        return self._message_speaks_for_bot(replied_to)

    def _message_mentions_bot(self, message: discord.Message) -> bool:
        bot_user = self._bot.user
        if not bot_user:
            return False

        bot_id = getattr(bot_user, "id", None)
        resolved = getattr(getattr(message, "reference", None), "resolved", None)
        if self._message_is_from_bot(resolved) and self._is_translation_post(resolved):
            # Discord also counts the author of the replied-to message as mentioned.
            if bot_id in (getattr(message, "raw_mentions", None) or ()):
                return True
        elif any(
            mention == bot_user or getattr(mention, "id", None) == bot_id
            for mention in getattr(message, "mentions", ())
        ):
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
        if isinstance(clean_content, str) and clean_content.strip():
            return clean_content.strip()
        return str(TranslationHandler._message_text(message)).strip()

    async def _collect_conversation_context(self, message: discord.Message) -> list[dict[str, object]]:
        """Collect recent messages above the current one for context."""
        history_limit = self._config.chat_history_limit if self._config else 25
        collected: list[dict[str, object]] = []

        async for previous in message.channel.history(limit=history_limit, before=message, oldest_first=False):
            if previous.author.bot and previous.author != self._bot.user:
                continue

            is_own = previous.author == self._bot.user
            if is_own and self._is_translation_post(previous):
                continue  # The message it translates is in the history already.
            entry = {
                "author": previous.author.display_name,
                "is_bot": is_own,
                "timestamp": previous.created_at.isoformat(),
                "content": self._content_for_ai(previous),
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

        entry = self._with_media(
            {
                "author": replied_to.author.display_name,
                "is_bot": replied_to.author == self._bot.user,
                "timestamp": replied_to.created_at.isoformat(),
                "content": self._content_for_ai(replied_to),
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

    # ------------------------------------------------------------------ formatting

    @staticmethod
    def _same_text(left: str | None, right: str | None) -> bool:
        def normalize(value: str | None) -> str:
            return " ".join(str(value or "").split()).casefold()

        return normalize(left) == normalize(right)

    @classmethod
    def _quote_for_embed(cls, text: str, limit: int = 4000) -> str:
        quoted = cls._as_quote_block(truncate_cleanly(text, cls.EMBED_TEXT_LIMIT))
        return quoted if len(quoted) <= limit else truncate_cleanly(quoted, limit)

    def _quoted_chunks(self, text: str) -> list[str]:
        """Split a long translation into quoted messages that each fit Discord's limit.

        Quoting adds two characters per line, so a chunk of many short lines can pass
        2000 characters after it was split; the split is redone with a smaller limit
        instead of cutting lines out of the middle of the translation.
        """
        limit = self.MESSAGE_CHUNK_LIMIT
        while True:
            chunks = split_for_discord(text, limit, max_chunks=self.MAX_TRANSLATION_MESSAGES)
            quoted = [self._as_quote_block(chunk) for chunk in chunks]
            if all(len(chunk) <= 2000 for chunk in quoted) or limit <= 400:
                return [chunk if len(chunk) <= 2000 else truncate_cleanly(chunk, 2000) for chunk in quoted]
            limit -= 200

    def _translation_messages(self, translations: list[tuple[Language, str]]) -> list[str]:
        """The reply for one message's translations, as Discord messages of at most 2000 characters.

        One translation is a plain quote. Several are quotes under a small heading
        with each language's flag and own name, packed into as few messages as fit.
        """
        if len(translations) == 1:
            return self._quoted_chunks(translations[0][1])
        blocks: list[str] = []
        for language, text in translations:
            heading = f"-# {language.flag} {language.native}"
            chunks = self._quoted_chunks(text)
            blocks.append(truncate_cleanly(f"{heading}\n{chunks[0]}", 2000))
            blocks.extend(chunks[1:])
        messages: list[str] = []
        for block in blocks:
            if messages and len(messages[-1]) + 1 + len(block) <= 2000:
                messages[-1] = f"{messages[-1]}\n{block}"
            else:
                messages.append(block)
        return messages

    @staticmethod
    def _as_quote_block(text: str) -> str:
        """Convert arbitrary text to Discord quote block formatting."""
        lines = text.splitlines() or [text]
        return "\n".join(f"> {line}" if line else ">" for line in lines)
