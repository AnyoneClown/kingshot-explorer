"""``/help``: one private screen of what the bot does, with clickable commands.

The commands are Discord command mentions (``</gift:123>``): tapping one opens the
real command with Discord's own option hints, validation and autocomplete, so the
help screen needs no forms of its own. What the bot does without a command, in the chat,
is told as far as it is switched on in the server. Its only button is a link to the web site.
"""

import asyncio
import logging
import time
from collections.abc import Iterable
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from handlers import command_mentions
from handlers.i18n import tr
from handlers.language_names import language_list
from handlers.permissions import AccessPolicy
from handlers.ui import EmbedColors, site_view
from services.translation_languages import languages_from_setting

logger = logging.getLogger(__name__)

# What each command is for, in one line of a phone: the command's own form and panels explain
# the rest. A command inside a group is named with a space, like Discord shows it
# ("giftadmin roster"). Every text is an (English, Ukrainian) pair: /help answers in the
# reader's Discord language.
COMMANDS = (
    ("gift", ("the bot redeems gift codes for you", "бот активує коди за вас")),
    ("player", ("a player's profile", "профіль гравця")),
    ("scout", ("top Mystic Trial players", "найкращі в Mystic Trial")),
    ("leaderboard", ("rankings", "рейтинги")),
    ("kvk", ("this KvK, the next one, past results", "поточний, наступний і минулі KvK")),
    ("calendar", ("the kingdom's events", "події королівства")),
    ("reminders", ("reminders and event pings", "нагадування й сповіщення про події")),
)
MANAGER_COMMANDS = (
    ("settings", ("kingdom, channels, languages", "королівство, канали, мови")),
    ("giftadmin import", ("add a whole alliance", "додати цілий альянс")),
    ("giftadmin roster", ("this server's accounts", "акаунти сервера")),
    ("giftadmin redeem", ("a code for everyone", "код для всіх")),
    ("status", ("is everything working", "чи все працює")),
)
# Commands that only make sense inside a server.
GUILD_ONLY_COMMANDS = {"gift", "reminders", "settings"}
# After a failed lookup of the command IDs, wait this long before asking Discord again.
COMMAND_ID_RETRY_SECONDS = 600.0
# Short: somebody waits for the answer.
COMMAND_ID_FETCH_TIMEOUT_SECONDS = 2.0
SETTINGS_TIMEOUT_SECONDS = 5.0


class HelpHandler:
    def __init__(
        self,
        bot: commands.Bot,
        admin_user_ids: set[int] | None = None,
        access_policy: AccessPolicy | None = None,
        guild_configuration_service=None,
        *,
        sees_pictures: bool = True,
    ):
        self._bot = bot
        self._admin_user_ids = admin_user_ids if admin_user_ids is not None else set()
        self._access_policy = access_policy
        self._guild_config_service = guild_configuration_service
        # Whether the bot looks at the pictures of a question (``CHAT_MAX_IMAGES``).
        self._sees_pictures = sees_pictures
        self._command_ids_retry_at = 0.0

    @property
    def _access(self) -> AccessPolicy:
        # Without an injected policy, read the admin set live so changes apply immediately.
        return self._access_policy or AccessPolicy(self._admin_user_ids)

    # ------------------------------------------------------------ command IDs

    def remember_commands(self, synced: Iterable) -> None:
        """Keep the IDs of the synced commands (called after ``tree.sync()``)."""
        command_mentions.remember(synced)

    async def ensure_command_ids(self) -> None:
        """Load the command IDs when the sync did not provide them; never raises."""
        if command_mentions.known() or time.monotonic() < self._command_ids_retry_at:
            return
        self._command_ids_retry_at = time.monotonic() + COMMAND_ID_RETRY_SECONDS
        await command_mentions.load(self._bot, COMMAND_ID_FETCH_TIMEOUT_SECONDS)

    def mention(self, name: str) -> str:
        """A clickable mention of a command, or its name as text when the ID is unknown."""
        return command_mentions.mention(name)

    # ----------------------------------------------------------------- content

    def find_command(self, name: str):
        """Resolve "giftadmin roster" style names: a top-level command or a subcommand of a group."""
        first, *rest = name.split()
        command = self._bot.tree.get_command(first)
        for part in rest:
            command = command.get_command(part) if isinstance(command, app_commands.Group) else None
        return None if isinstance(command, app_commands.Group) else command

    def _command_lines(self, commands: Iterable, *, in_guild: bool, locale) -> str:
        """``</gift:1> the bot redeems gift codes for you`` for each command this bot has."""
        return "\n".join(
            f"{self.mention(name)} {tr(locale, *text)}"
            for name, text in commands
            if self.find_command(name) is not None and (in_guild or name.split()[0] not in GUILD_ONLY_COMMANDS)
        )

    def _chat_lines(self, settings: Any, locale) -> str:
        """What the bot does in the chat, without a command: only what is on in this server."""
        lines = []
        if getattr(settings, "use_random_replies", False):
            lines.append(
                tr(
                    locale,
                    "Mention the bot to ask about the game, a player or a screenshot.",
                    "Згадайте бота, щоб спитати про гру, гравця чи скриншот.",
                )
                if self._sees_pictures
                else tr(
                    locale,
                    "Mention the bot to ask about the game or a player.",
                    "Згадайте бота, щоб спитати про гру чи гравця.",
                )
            )
        languages = [
            language.name for language in languages_from_setting(getattr(settings, "translation_languages", None))
        ]
        if languages:
            names = language_list(languages, locale)
            lines.append(
                tr(locale, f"Messages are translated into {names}.", f"Повідомлення перекладаються {names}.")
                if len(languages) == 1
                else tr(
                    locale,
                    f"Messages are translated between {names}.",
                    f"Повідомлення перекладаються між {names}.",
                )
            )
        if self._bot.get_command("t") is not None:
            prefix = self._bot.command_prefix
            lines.append(
                tr(
                    locale,
                    "To translate a message only for you, hold it → **Apps → Translate**. "
                    f"For everyone, reply to it with `{prefix}en` or `{prefix}t Polish`.",
                    "Щоб перекласти повідомлення лише для себе, утримуйте його → **Застосунки → Перекласти**. "
                    f"Для всіх: дайте на нього відповідь `{prefix}en` або `{prefix}t Polish`.",
                )
            )
        return "\n".join(lines)

    def build_embed(
        self, *, in_guild: bool, is_manager: bool, locale=None, settings: Any = None
    ) -> discord.Embed:
        """The help screen in the language of ``locale`` (an interaction or a locale).

        ``settings`` are the server's; without them it names no feature that a server switches on.
        """
        embed = discord.Embed(
            title=tr(locale, "What this bot does", "Що вміє цей бот"),
            description=self._command_lines(COMMANDS, in_guild=in_guild, locale=locale),
            color=EmbedColors.INFO,
        )
        chat_lines = self._chat_lines(settings, locale)
        if chat_lines:
            embed.add_field(name=tr(locale, "Chat", "Чат"), value=chat_lines, inline=False)
        manager_lines = self._command_lines(MANAGER_COMMANDS, in_guild=in_guild, locale=locale) if is_manager else ""
        if manager_lines:
            embed.add_field(
                name=tr(locale, "For server managers", "Менеджерам сервера"), value=manager_lines, inline=False
            )
        return embed

    # ---------------------------------------------------------------- command

    def register_commands(self) -> None:
        @self._bot.tree.command(name="help", description="What the bot does and the commands for it")
        async def help_command(interaction: discord.Interaction):
            await self._handle_help(interaction)

        # A prefix "help" (``!help``) points to /help. Only when the bot has no help
        # command of its own: discord.py's default lists just the prefix commands.
        if self._bot.get_command("help") is None:

            @self._bot.command(name="help")
            async def prefix_help(ctx: commands.Context, *, _rest: str = ""):
                await self.ensure_command_ids()
                await ctx.reply(f"{self.mention('help')} shows what the bot does.", mention_author=False)

    async def _settings(self, guild) -> Any:
        """The server's settings, or None: help is shown without them too."""
        if guild is None or self._guild_config_service is None:
            return None
        try:
            return await asyncio.wait_for(self._guild_config_service.get_settings(guild.id), SETTINGS_TIMEOUT_SECONDS)
        except Exception:
            logger.warning("Could not load the settings of guild %s for /help", guild.id, exc_info=True)
            return None

    async def _handle_help(self, interaction: discord.Interaction) -> None:
        # The database and Discord are asked below: together they may take more than the three
        # seconds Discord gives for an answer.
        await interaction.response.defer(ephemeral=True, thinking=True)
        in_guild = interaction.guild is not None
        is_manager = in_guild and await self._access.can_manage(interaction)
        await self.ensure_command_ids()
        await interaction.followup.send(
            embed=self.build_embed(
                in_guild=in_guild,
                is_manager=is_manager,
                locale=interaction,
                settings=await self._settings(interaction.guild),
            ),
            view=site_view(tr(interaction, "Open the site", "Відкрити сайт")),
            ephemeral=True,
        )
