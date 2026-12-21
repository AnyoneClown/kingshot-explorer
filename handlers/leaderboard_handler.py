"""``/leaderboard``: the game's ranking boards for a kingdom or for all kingdoms."""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from handlers.i18n import tr
from handlers.kingdom_default import which_kingdom_embed
from handlers.permissions import interaction_guild_id
from handlers.ui import EmbedColors, OwnedView, build_status_embed, card_files, render_card, site_button
from services import ranking_card_renderer
from services.leaderboard_service import (
    BOARDS,
    BOARDS_BY_TYPE,
    DEFAULT_BOARD,
    Board,
    BoardEntry,
    BoardSnapshot,
    LeaderboardService,
)

logger = logging.getLogger(__name__)

MAX_KINGDOM_NUMBER = 99999
PAGE_SIZE = ranking_card_renderer.MAX_LEADERBOARD_ROWS
# Public browse panels stay usable for a typical channel discussion.
BROWSE_PANEL_TIMEOUT_SECONDS = 900
# A private copy can be edited only for 15 minutes after its last press: its buttons are
# turned off just before that.
PRIVATE_COPY_TIMEOUT_SECONDS = 840
SCOPE_KINGDOM = "kingdom"
SCOPE_GLOBAL = "global"


def entry_name(board: Board, entry: BoardEntry) -> str:
    """A row's name; an id stands in for a name that could not be found."""
    if entry.name:
        return entry.name
    if board.alliance:
        # A tag alone is a fine label; without one the id is all there is.
        return "Alliance" if entry.tag else f"Alliance {entry.id or 'unknown'}"
    return f"Player {entry.id}" if entry.id else "Unknown player"


class LeaderboardView(OwnedView):
    """One message that pages through a board and switches board and scope.

    The controls are the caller's; anyone else who presses one gets a private copy.
    """

    def __init__(
        self,
        handler: LeaderboardHandler,
        author_id: int,
        *,
        board: Board,
        kingdom: int | None,
        global_scope: bool,
        guild_id: int | None = None,
        server_kingdom: int | None = None,
        timeout: float = BROWSE_PANEL_TIMEOUT_SECONDS,
    ):
        super().__init__(author_id, timeout=timeout)
        self.handler = handler
        self.board = board
        # The server the panel was opened in and its kingdom: the site shows that server's
        # rankings, so the link is there only for its kingdom or for all kingdoms.
        self.guild_id = guild_id
        self.server_kingdom = server_kingdom
        self.site_link: discord.ui.Button | None = None
        # The kingdom of the kingdom scope; None when the panel was opened without one.
        self.kingdom = kingdom
        self.global_scope = global_scope or kingdom is None
        self.snapshot = BoardSnapshot(board=board, kingdom=None if self.global_scope else kingdom)
        self.page = 0
        self.card: bytes | None = None
        self._loading = False
        self._update_controls()

    # ------------------------------------------------------------------ state

    @property
    def page_count(self) -> int:
        return max(1, -(-len(self.snapshot.entries) // PAGE_SIZE))

    def page_entries(self) -> list[BoardEntry]:
        start = self.page * PAGE_SIZE
        return self.snapshot.entries[start:start + PAGE_SIZE]

    def rows(self) -> list[ranking_card_renderer.RankedRow]:
        return [
            ranking_card_renderer.RankedRow(
                name=entry_name(self.board, entry),
                value=entry.value,
                text=entry.text,
                rank=entry.rank,
                tag=entry.tag,
            )
            for entry in self.page_entries()
        ]

    def _update_controls(self) -> None:
        self.board_select.options = [
            discord.SelectOption(
                label=board.name,
                value=str(board.type),
                description=("Alliances" if board.alliance else "Players") + f" · {board.unit}",
                default=board.type == self.board.type,
            )
            for board in BOARDS
        ]
        self.previous_button.disabled = self.page == 0
        self.next_button.disabled = self.page >= self.page_count - 1
        if self.global_scope:
            self.scope_button.label = f"Kingdom {self.kingdom}" if self.kingdom is not None else "Kingdom"
            self.scope_button.disabled = self.kingdom is None
        else:
            self.scope_button.label = "All kingdoms"
            self.scope_button.disabled = False
        self._update_site_link()

    def site_path(self) -> str | None:
        """The same board on the site, or None where the site cannot show it."""
        if self.guild_id is None:
            return None
        if self.global_scope:
            return f"/s/{self.guild_id}/rankings?board={self.board.type}&scope=all"
        if self.kingdom is not None and self.kingdom == self.server_kingdom:
            return f"/s/{self.guild_id}/rankings?board={self.board.type}"
        return None

    def _update_site_link(self) -> None:
        if self.site_link is not None:
            self.remove_item(self.site_link)
            self.site_link = None
        path = self.site_path()
        if path is not None:
            self.site_link = site_button("This board on the site", path)
            self.add_item(self.site_link)

    async def load(self) -> None:
        """Fetch the selected board and draw its first page."""
        self.snapshot = await self.handler.service.get_board(
            self.board, None if self.global_scope else self.kingdom
        )
        self.page = 0
        await self.draw()

    async def draw(self) -> None:
        """Name the alliances of the current page and draw its card."""
        entries = self.page_entries()
        self.card = None
        if entries:
            await self.handler.service.name_alliances(self.snapshot, entries)
            self.card = await render_card(
                ranking_card_renderer.render_leaderboard_card,
                self.snapshot.title,
                self.rows(),
                note=self.board.unit,
                scale=self.snapshot.top_value,
                count=len(self.snapshot.entries),
            )
        self._update_controls()

    # ---------------------------------------------------------------- message

    def files(self) -> list[discord.File]:
        return card_files(self.card, ranking_card_renderer.LEADERBOARD_FILENAME)

    def build_embed(self) -> discord.Embed:
        title = f"🏆 {self.snapshot.title}"
        if self.snapshot.error or not self.snapshot.entries:
            return build_status_embed(
                title=title,
                description=self.snapshot.error or "No ranking was returned.",
                color=EmbedColors.WARNING,
                footer="Pick another board below",
            )
        entries = self.page_entries()
        embed = discord.Embed(title=title, color=EmbedColors.INFO)
        if self.card:
            # The ranking is on the attached card.
            embed.set_image(url=f"attachment://{ranking_card_renderer.LEADERBOARD_FILENAME}")
        else:
            lines = []
            for entry in entries:
                name = discord.utils.escape_markdown(entry_name(self.board, entry)[:80])
                tag = f"`[{entry.tag}]` " if entry.tag else ""
                lines.append(f"**#{entry.rank}** {tag}{name} · {entry.text}")
            embed.description = "\n".join(lines)
        embed.set_footer(
            text=(
                f"Ranks {entries[0].rank}–{entries[-1].rank} of {len(self.snapshot.entries)} · "
                f"{self.board.unit} · Page {self.page + 1}/{self.page_count}"
            )
        )
        return embed

    # --------------------------------------------------------------- controls

    async def send_private_copy(self, interaction: discord.Interaction) -> bool:
        """Someone else's press: their own panel at the same board, scope and page, privately."""
        copy = LeaderboardView(
            self.handler,
            interaction.user.id,
            board=self.board,
            kingdom=self.kingdom,
            global_scope=self.global_scope,
            guild_id=self.guild_id,
            server_kingdom=self.server_kingdom,
            timeout=PRIVATE_COPY_TIMEOUT_SECONDS,
        )
        # The board is loaded already: the copy starts from what the channel sees.
        copy.snapshot, copy.page, copy.card = self.snapshot, self.page, self.card
        copy._update_controls()
        await interaction.response.send_message(
            embed=copy.build_embed(), files=copy.files(), view=copy, ephemeral=True
        )
        try:
            copy.message = await interaction.original_response()
        except discord.HTTPException:
            logger.debug("Could not keep the private leaderboard copy", exc_info=True)
        return True

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await super().interaction_check(interaction):
            return False
        if self._loading:
            await interaction.response.send_message(
                tr(interaction, "Still loading. Try again in a moment.", "Ще завантажується. Спробуйте за мить."),
                ephemeral=True,
            )
            return False
        return True

    # Not named ``_refresh``: discord.py calls ``View._refresh(components)`` on every
    # edit of the panel's message, and an override with another signature stops the bot.
    async def _show(self, interaction: discord.Interaction, *, reload: bool) -> None:
        self._loading = True
        try:
            await interaction.response.defer()
            if reload:
                await self.load()
            else:
                await self.draw()
            # Kept for ``on_timeout``: this press gives the message 15 more minutes of edits.
            self.message = await interaction.edit_original_response(
                embed=self.build_embed(), attachments=self.files(), view=self
            )
        finally:
            self._loading = False

    @discord.ui.select(placeholder="Pick a board", row=0)
    async def board_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        self.board = BOARDS_BY_TYPE.get(int(select.values[0]), self.board)
        await self._show(interaction, reload=True)

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary, row=1)
    async def previous_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page = max(0, self.page - 1)
        await self._show(interaction, reload=False)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary, row=1)
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page = min(self.page_count - 1, self.page + 1)
        await self._show(interaction, reload=False)

    @discord.ui.button(label="All kingdoms", style=discord.ButtonStyle.primary, row=1)
    async def scope_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.global_scope = not self.global_scope
        await self._show(interaction, reload=True)


class LeaderboardHandler:
    """Registers ``/leaderboard`` and opens its panel."""

    def __init__(
        self,
        leaderboard_service: LeaderboardService,
        bot: commands.Bot,
        guild_configuration_service=None,
    ):
        self.service = leaderboard_service
        self._bot = bot
        self._guild_configuration_service = guild_configuration_service
        logger.info("LeaderboardHandler initialized")

    def register_commands(self) -> None:
        @self._bot.tree.command(
            name="leaderboard",
            description="Rankings of a kingdom or of all kingdoms: power, kills, alliances, trials",
        )
        @app_commands.describe(
            board="Which ranking to show. Personal Power when left empty",
            kingdom="Kingdom number. Leave empty to use this server's kingdom",
            scope="One kingdom or all kingdoms together",
        )
        @app_commands.choices(
            board=[app_commands.Choice(name=board.name, value=board.type) for board in BOARDS],
            scope=[
                app_commands.Choice(name="Kingdom", value=SCOPE_KINGDOM),
                app_commands.Choice(name="All kingdoms", value=SCOPE_GLOBAL),
            ],
        )
        @app_commands.checks.cooldown(4, 30.0)
        async def leaderboard(
            interaction: discord.Interaction,
            board: app_commands.Choice[int] | None = None,
            kingdom: app_commands.Range[int, 1, MAX_KINGDOM_NUMBER] | None = None,
            scope: app_commands.Choice[str] | None = None,
        ):
            await self._handle_leaderboard(
                interaction,
                board.value if board is not None else None,
                kingdom,
                scope.value if scope is not None else None,
            )

    async def _server_kingdom(self, guild_id: int | None) -> int | None:
        if guild_id is None or self._guild_configuration_service is None:
            return None
        try:
            settings = await self._guild_configuration_service.get_settings(guild_id)
        except Exception:
            logger.warning("Could not load settings for guild %s", guild_id, exc_info=True)
            return None
        return getattr(settings, "kingdom_id", None)

    async def _handle_leaderboard(
        self,
        interaction: discord.Interaction,
        board_type: int | None = None,
        kingdom: int | None = None,
        scope: str | None = None,
    ) -> None:
        guild_id = interaction_guild_id(interaction)
        # Acknowledge first: the settings lookup below may wait on the database.
        await interaction.response.defer(thinking=True, ephemeral=True)
        board = BOARDS_BY_TYPE.get(board_type, DEFAULT_BOARD) if board_type is not None else DEFAULT_BOARD
        global_scope = scope == SCOPE_GLOBAL
        own_kingdom = await self._server_kingdom(guild_id)
        if kingdom is None:
            # Also for the global board: its panel can then switch to the server's kingdom.
            kingdom = own_kingdom
        if kingdom is None and not global_scope:
            await interaction.edit_original_response(
                embed=which_kingdom_embed(
                    interaction,
                    "`/leaderboard kingdom:830`",
                    "leaderboard",
                    guild_id is not None,
                    extra_en=", or choose `scope: All kingdoms`",
                    extra_uk=", або виберіть `scope: All kingdoms`",
                ),
            )
            return

        logger.info(
            "Leaderboard %s for %s requested by %s in %s",
            board.name,
            "all kingdoms" if global_scope else f"kingdom {kingdom}",
            interaction.user.id,
            guild_id if guild_id is not None else "DM",
        )
        view = LeaderboardView(
            self,
            interaction.user.id,
            board=board,
            kingdom=kingdom,
            global_scope=global_scope,
            guild_id=guild_id,
            server_kingdom=own_kingdom,
        )
        await view.load()
        # Complete the private defer before posting the public panel.
        await interaction.edit_original_response(content=tr(interaction, "Leaderboard ready.", "Рейтинг готовий."))
        view.message = await interaction.followup.send(
            embed=view.build_embed(), files=view.files(), view=view, wait=True
        )
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            logger.debug("Could not remove the private leaderboard receipt", exc_info=True)
