"""``/help``: one private screen of what the bot does, with clickable commands.

The commands are Discord command mentions (``</gift:123>``): tapping one opens the
real command with Discord's own option hints, validation and autocomplete, so the
help screen needs no forms of its own. Its only button is a link to the web site.
"""

import asyncio
import logging
import time
from collections.abc import Iterable

import discord
from discord import app_commands
from discord.ext import commands

from handlers import command_mentions
from handlers.i18n import tr
from handlers.permissions import AccessPolicy
from handlers.ui import EmbedColors, site_view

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
    ("kvk", ("KvK history, compare kingdoms", "історія KvK, порівняння")),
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
COMMAND_ID_FETCH_TIMEOUT_SECONDS = 2.0


class HelpHandler:
    def __init__(
        self,
        bot: commands.Bot,
        admin_user_ids: set[int] | None = None,
        access_policy: AccessPolicy | None = None,
    ):
        self._bot = bot
        self._admin_user_ids = admin_user_ids if admin_user_ids is not None else set()
        self._access_policy = access_policy
        # Top-level command name -> Discord command ID, for clickable mentions.
        self._command_ids: dict[str, int] = {}
        self._command_ids_retry_at = 0.0

    @property
    def _access(self) -> AccessPolicy:
        # Without an injected policy, read the admin set live so changes apply immediately.
        return self._access_policy or AccessPolicy(self._admin_user_ids)

    # ------------------------------------------------------------ command IDs

    def remember_commands(self, synced: Iterable) -> None:
        """Keep the IDs of the synced commands (called after ``tree.sync()``)."""
        synced = list(synced or ())
        command_mentions.remember(synced)  # for every other text that names a command
        for command in synced:
            name, command_id = getattr(command, "name", None), getattr(command, "id", None)
            if name and command_id:
                self._command_ids[str(name)] = int(command_id)

    async def ensure_command_ids(self) -> None:
        """Load the command IDs when the sync did not provide them; never raises."""
        if self._command_ids or time.monotonic() < self._command_ids_retry_at:
            return
        self._command_ids_retry_at = time.monotonic() + COMMAND_ID_RETRY_SECONDS
        fetch = getattr(getattr(self._bot, "tree", None), "fetch_commands", None)
        if not callable(fetch):
            return
        try:
            # Short: /help must answer within Discord's three seconds.
            self.remember_commands(await asyncio.wait_for(fetch(), COMMAND_ID_FETCH_TIMEOUT_SECONDS))
        except Exception:
            logger.info("Could not load command IDs for /help; commands are shown as text", exc_info=True)

    def mention(self, name: str) -> str:
        """A clickable mention of a command, or its name as text when the ID is unknown."""
        command_id = self._command_ids.get(name.split()[0])
        return f"</{name}:{command_id}>" if command_id else f"`/{name}`"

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

    def build_embed(self, *, in_guild: bool, is_manager: bool, locale=None) -> discord.Embed:
        """The help screen in the language of ``locale`` (an interaction or a locale)."""
        embed = discord.Embed(
            title=tr(locale, "What this bot does", "Що вміє цей бот"),
            description=tr(locale, "Tap a command to run it.", "Торкніться команди, щоб її запустити.")
            + "\n\n"
            + self._command_lines(COMMANDS, in_guild=in_guild, locale=locale),
            color=EmbedColors.INFO,
        )
        if self._bot.get_command("t") is not None:
            prefix = self._bot.command_prefix
            embed.add_field(
                name=tr(locale, "Translation", "Переклад"),
                value=tr(
                    locale,
                    "Hold a message (right-click on a computer) → **Apps → Translate**. Only you see it.\n"
                    f"For everyone: reply to it with `{prefix}en` or `{prefix}t Polish`.",
                    "Утримуйте повідомлення (на комп'ютері: права кнопка) → **Застосунки → Перекласти**. "
                    "Бачите лише ви.\n"
                    f"Для всіх: дайте на нього відповідь `{prefix}en` або `{prefix}t Polish`.",
                ),
                inline=False,
            )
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
                await ctx.reply(
                    f"Use {self.mention('help')}: it lists everything the bot does, with clickable commands.",
                    mention_author=False,
                )

    async def _handle_help(self, interaction: discord.Interaction) -> None:
        in_guild = interaction.guild is not None
        is_manager = in_guild and await self._access.can_manage(interaction)
        await self.ensure_command_ids()
        await interaction.response.send_message(
            embed=self.build_embed(in_guild=in_guild, is_manager=is_manager, locale=interaction),
            view=site_view(tr(interaction, "Open the site", "Відкрити сайт")),
            ephemeral=True,
        )
