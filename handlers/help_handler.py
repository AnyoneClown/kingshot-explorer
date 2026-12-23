"""``/help``: one private screen of what the bot does, with clickable commands.

The commands are Discord command mentions (``</gift:123>``): tapping one opens the
real command with Discord's own option hints, validation and autocomplete, so the
help screen needs no buttons or forms of its own.
"""

import asyncio
import logging
import time
from collections.abc import Iterable

import discord
from discord import app_commands
from discord.ext import commands

from handlers.i18n import is_ukrainian, tr
from handlers.permissions import AccessPolicy
from handlers.ui import EmbedColors, site_url

logger = logging.getLogger(__name__)

# (section title, manager-only, ((command, what it is for), ...)); a command inside a
# group is named with a space, like Discord shows it ("giftadmin roster"). Every text is
# an (English, Ukrainian) pair: /help answers in the reader's Discord language.
SECTIONS = (
    (
        ("🎁 Gift codes", "🎁 Подарункові коди"),
        False,
        (
            (
                "gift",
                (
                    "add your Governor ID and new codes are redeemed for you automatically; "
                    "see your accounts, copy the active codes, send in a code the bot has not found yet",
                    "додайте ID правителя, і нові коди активуватимуться для вас самі; "
                    "ваші акаунти, активні коди для копіювання, надіслати код, якого бот ще не знайшов",
                ),
            ),
        ),
    ),
    (
        ("🔎 Players and kingdoms", "🔎 Гравці та королівства"),
        False,
        (
            ("player", ("a player's profile: stats, heroes and governor gear", "профіль гравця: показники, герої та спорядження правителя")),
            (
                "scout",
                (
                    "a kingdom's top Mystic Trial players with their Arena heroes and hero gear",
                    "найкращі гравці Mystic Trial королівства з їхніми героями Арени та спорядженням",
                ),
            ),
            ("leaderboard", ("rankings: power, kills, alliances, trials", "рейтинги: сила, убивства, альянси, випробування")),
            ("kvk", ("a kingdom's KvK history, or two kingdoms compared", "історія KvK королівства або порівняння двох")),
            ("calendar", ("the kingdom's events today, this week and next week", "події королівства сьогодні, цього тижня і наступного")),
        ),
    ),
    (
        ("⏰ Reminders", "⏰ Нагадування"),
        False,
        (
            (
                "reminders",
                (
                    "this channel's reminders; server managers create, edit and cancel them there. "
                    "Its 🔔 **Event pings** button: pings before calendar events and Bear Traps "
                    "(also on the web site's Reminders page)",
                    "нагадування цього каналу; менеджери сервера створюють, змінюють і скасовують їх там. "
                    "Кнопка 🔔 **Сповіщення про події**: сповіщення перед подіями календаря та Bear Traps "
                    "(також на сторінці «Нагадування» на сайті)",
                ),
            ),
        ),
    ),
    (
        ("🛠️ Server managers", "🛠️ Менеджерам сервера"),
        True,
        (
            (
                "settings",
                (
                    "the server's kingdom, channels, chat translation, update news, alliance notices, timezone, "
                    "manager role and AI replies; post the gift-code panel",
                    "королівство сервера, канали, переклад чату, новини оновлень, оголошення альянсу, часовий "
                    "пояс, роль менеджера й відповіді ШІ; опублікувати панель подарункових кодів",
                ),
            ),
            ("giftadmin import", ("add a whole alliance to the gift-code list", "додати весь альянс до списку подарункових кодів")),
            (
                "giftadmin roster",
                (
                    "the accounts added in this server: codes on, codes off, remove",
                    "акаунти, додані на цьому сервері: увімкнути чи вимкнути коди, видалити",
                ),
            ),
            ("giftadmin redeem", ("hand the bot a code, or run a known code again", "дати боту код або запустити відомий код ще раз")),
        ),
    ),
    (("ℹ️ Bot", "ℹ️ Бот"), False, (("status", ("is the bot healthy", "чи все гаразд із ботом")),)),
)
# Commands that only make sense inside a server.
GUILD_ONLY_COMMANDS = {"gift", "reminders", "settings"}
KINGDOM_HINT = (
    "Commands that take a kingdom use this server's kingdom when you leave it empty.",
    "Команди з королівством беруть королівство цього сервера, якщо його не вказати.",
)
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
        for command in synced or ():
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

    def build_embed(self, *, in_guild: bool, is_manager: bool, locale=None) -> discord.Embed:
        """The help screen in the language of ``locale`` (an interaction or a locale)."""
        language = 1 if is_ukrainian(locale) else 0
        embed = discord.Embed(
            title=tr(locale, "What this bot does", "Що вміє цей бот"),
            description=tr(locale, "Tap a command to run it.", "Торкніться команди, щоб її запустити."),
            color=EmbedColors.INFO,
        )
        for title, manager_only, entries in SECTIONS:
            if manager_only and not is_manager:
                continue
            lines = [
                f"{self.mention(name)} — {text[language]}"
                for name, text in entries
                if self.find_command(name) is not None and (in_guild or name.split()[0] not in GUILD_ONLY_COMMANDS)
            ]
            if lines:
                embed.add_field(name=title[language], value="\n".join(lines)[:1024], inline=False)
        if self._bot.get_command("t") is not None:
            prefix = self._bot.command_prefix
            embed.add_field(
                name=tr(locale, "🌐 Translation", "🌐 Переклад"),
                value=tr(
                    locale,
                    "Chat is translated automatically between the languages a server manager picks in "
                    "`/settings`; nobody needs a role for it.\n"
                    "Right-click a message (long-press on mobile) → **Apps → Translate** to read it in your "
                    "Discord language; only you see the result.\n"
                    f"To translate for everyone, reply to a message with `{prefix}en` for English or "
                    f"`{prefix}t Spanish` for another language.",
                    "Чат перекладається сам між мовами, які менеджер сервера вибрав у `/settings`; "
                    "роль для цього не потрібна.\n"
                    "Клацніть повідомлення правою кнопкою (на телефоні — довге натискання) → "
                    "**Застосунки → Перекласти**, щоб прочитати його мовою свого Discord; результат бачите лише ви.\n"
                    f"Щоб перекласти для всіх, дайте відповідь на повідомлення командою `{prefix}en` (англійською) "
                    f"або `{prefix}t Ukrainian` (іншою мовою).",
                ),
                inline=False,
            )
        embed.add_field(
            name=tr(locale, "🖥️ Web site", "🖥️ Сайт"),
            value=tr(
                locale,
                f"{site_url()} — sign in with Discord. Your server's gift-code list, every code's results, "
                "KvK, rankings and the calendar. Anyone, in a server with the bot or not, can add their own "
                "game accounts there and get every gift code.",
                f"{site_url()} — вхід через Discord. Список подарункових кодів вашого сервера, результати кожного "
                "коду, KvK, рейтинги й календар. Будь-хто, на сервері з ботом чи ні, може додати там свої "
                "ігрові акаунти й отримувати всі подарункові коди.",
            ),
            inline=False,
        )
        embed.set_footer(text=KINGDOM_HINT[language])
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
            embed=self.build_embed(in_guild=in_guild, is_manager=is_manager, locale=interaction), ephemeral=True
        )
