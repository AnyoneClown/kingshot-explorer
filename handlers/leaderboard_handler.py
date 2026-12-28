"""``/leaderboard``: the game's ranking boards for a kingdom.

The panel has a menu of the rankings and, when the kingdom has any, a second one of the special
events that run now or ended lately (``services/event_boards_service.py``).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

import discord
from discord import app_commands
from discord.ext import commands

from handlers.i18n import tr
from handlers.kingdom_default import which_kingdom_embed
from handlers.permissions import interaction_guild_id
from handlers.ui import EmbedColors, OwnedView, build_status_embed, card_files, render_card, site_button
from services import ranking_card_renderer
from services.event_boards_service import EventBoard, EventBoardsService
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
# The events are read beside the ranking that was asked for and may hold it up for this long at
# most. Events that come later are in the menu from the next press on.
EVENTS_WAIT_SECONDS = 2.0
MAX_MENU_OPTIONS = 25


def entry_name(board: Board, entry: BoardEntry) -> str:
    """A row's name; an ID stands in for a name that is not known."""
    if entry.name:
        return entry.name
    if board.alliance:
        # A tag alone is a fine label; without one the ID is all there is.
        return "Alliance" if entry.tag else f"Alliance {entry.alliance_id or 'unknown'}"
    return f"ID {entry.player_id}" if entry.player_id else "No name"


def event_days(event: EventBoard) -> str:
    """The game days of an event: ``23–24 Dec``, ``30 Dec – 2 Jan`` or ``23 Dec``."""
    first, last = event.start, event.last_day
    if first.date() == last.date():
        return f"{last.day} {last:%b}"
    if (first.year, first.month) == (last.year, last.month):
        return f"{first.day}–{last.day} {last:%b}"
    return f"{first.day} {first:%b} – {last.day} {last:%b}"


def event_note(event: EventBoard, kingdom: int, now: datetime) -> str:
    """What to know about an event's ranking, for the text above its card."""
    end = discord.utils.format_dt(event.end, "f")
    read = discord.utils.format_dt(event.captured_at, "f") if event.captured_at is not None else None
    if event.is_final:
        lines = [f"Final results. The event ended {end}."]
    else:
        # The source calls its last reading final, however long before the end it was made.
        when = f"runs until {end}." if event.is_running(now) else f"ended {end}. The final places may differ."
        lines = [(f"As of {read}. " if read else "") + f"The event {when}"]
    if event.top_200 is not None:
        lines.append(f"Score needed for the top 200: {event.top_200:,}.")
    if event.own_players_only:
        lines.append(
            f"The game ranks several kingdoms together here. These are the players of kingdom {kingdom} "
            "and their places among themselves."
        )
    return "\n".join(lines)


class LeaderboardView(OwnedView):
    """One message that pages through a board and switches to another one, or to an event.

    The controls are the caller's; anyone else who presses one gets a private copy.
    """

    def __init__(
        self,
        handler: LeaderboardHandler,
        author_id: int,
        *,
        board: Board,
        kingdom: int,
        guild_id: int | None = None,
        server_kingdom: int | None = None,
        timeout: float = BROWSE_PANEL_TIMEOUT_SECONDS,
    ):
        super().__init__(author_id, timeout=timeout)
        self.handler = handler
        self.board = board
        # The events of the second menu, and the one shown now in place of ``board``.
        self.events: tuple[EventBoard, ...] = ()
        self.event: EventBoard | None = None
        # The server the panel was opened in and its kingdom: the site shows that server's
        # rankings, so the link is there only for its kingdom.
        self.guild_id = guild_id
        self.server_kingdom = server_kingdom
        self.site_link: discord.ui.Button | None = None
        self.kingdom = kingdom
        self.snapshot = BoardSnapshot(board=board, kingdom=kingdom)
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
                name=entry_name(self.snapshot.board, entry),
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
                # None while an event is shown: a menu does not answer when its default is picked.
                default=self.event is None and board.type == self.board.type,
            )
            for board in BOARDS
        ]
        self._update_event_menu()
        self.previous_button.disabled = self.page == 0
        self.next_button.disabled = self.page >= self.page_count - 1
        self._update_site_link()

    def _update_event_menu(self) -> None:
        now = datetime.now(UTC)
        self.event_select.options = [
            discord.SelectOption(
                label=event.name[:100],
                value=event.key,
                description=f"{'Running' if event.is_running(now) else 'Ended'}, {event_days(event)}",
                default=self.event is not None and event.key == self.event.key,
            )
            for event in self.events[:MAX_MENU_OPTIONS]
        ]
        # Discord refuses a menu without options.
        shown = self.event_select in self.children
        if self.events and not shown:
            self.add_item(self.event_select)
        elif not self.events and shown:
            self.remove_item(self.event_select)

    def site_path(self) -> str | None:
        """The same board on the site, or None where the site cannot show it."""
        if self.guild_id is None or self.kingdom != self.server_kingdom:
            return None
        shown = f"event={self.event.key}" if self.event is not None else f"board={self.board.type}"
        return f"/s/{self.guild_id}/rankings?{shown}"

    def _update_site_link(self) -> None:
        if self.site_link is not None:
            self.remove_item(self.site_link)
            self.site_link = None
        path = self.site_path()
        if path is not None:
            self.site_link = site_button("This board on the site", path)
            # Beside the other buttons: left to itself it takes the free row of the second menu.
            self.site_link.row = self.next_button.row
            self.add_item(self.site_link)

    async def load(self) -> None:
        """Fetch the selected board and draw its first page."""
        self.snapshot = await self.handler.service.get_board(self.board, self.kingdom)
        self.page = 0
        await self.draw()

    async def find_events(self, wait: float) -> None:
        """Fill the second menu; without events, or while they are not here yet, it is left out."""
        found = await self.handler.find_events(self.kingdom, wait)
        if found:
            self.events = found
            self._update_controls()

    async def draw(self) -> None:
        """Draw the card of the current page."""
        self.card = None
        if self.page_entries():
            self.card = await render_card(
                ranking_card_renderer.render_leaderboard_card,
                self.snapshot.title,
                self.rows(),
                note=self.snapshot.board.unit,
                # The bars of every page are measured against the first place of the whole board.
                scale=max((entry.value or 0 for entry in self.snapshot.entries), default=0),
                count=len(self.snapshot.entries),
            )
        self._update_controls()

    # ---------------------------------------------------------------- message

    def files(self) -> list[discord.File]:
        return card_files(self.card, ranking_card_renderer.LEADERBOARD_FILENAME, self.snapshot.title)

    def build_embed(self) -> discord.Embed:
        title = self.snapshot.title
        if not self.snapshot.entries:
            return build_status_embed(
                title=title,
                description=self.snapshot.error
                or "This ranking is empty right now. Seasonal rankings are empty between seasons.",
                color=EmbedColors.WARNING,
            )
        entries = self.page_entries()
        embed = discord.Embed(title=title, color=EmbedColors.INFO)
        about = [event_note(self.event, self.kingdom, datetime.now(UTC))] if self.event is not None else []
        if self.card:
            # The ranking is on the attached card.
            embed.set_image(url=f"attachment://{ranking_card_renderer.LEADERBOARD_FILENAME}")
        else:
            lines = []
            for entry in entries:
                name = discord.utils.escape_markdown(entry_name(self.snapshot.board, entry)[:80])
                tag = f"`[{entry.tag}]` " if entry.tag else ""
                lines.append(f"**#{entry.rank}** {tag}{name} · {entry.text}")
            about.append("\n".join(lines))
        embed.description = "\n\n".join(about) or None
        footer = f"Ranks {entries[0].rank}–{entries[-1].rank} of {len(self.snapshot.entries)}"
        # An event says above the card how old its ranking is.
        if self.event is None and self.snapshot.fetched_at is not None:
            # Discord puts the time of the data after it: a ranking may be up to a day old.
            footer += " · Updated"
            embed.timestamp = self.snapshot.fetched_at
        embed.set_footer(text=footer)
        return embed

    # --------------------------------------------------------------- controls

    async def send_private_copy(self, interaction: discord.Interaction) -> bool:
        """Someone else's press: their own panel at the same board and page, privately."""
        copy = LeaderboardView(
            self.handler,
            interaction.user.id,
            board=self.board,
            kingdom=self.kingdom,
            guild_id=self.guild_id,
            server_kingdom=self.server_kingdom,
            timeout=PRIVATE_COPY_TIMEOUT_SECONDS,
        )
        # The board is loaded already: the copy starts from what the channel sees.
        copy.snapshot, copy.page, copy.card = self.snapshot, self.page, self.card
        copy.events, copy.event = self.events, self.event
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
        # First, because the private copy of somebody else would mix the old choice with the new.
        if self._loading:
            await interaction.response.send_message(
                tr(interaction, "Still loading. Try again in a moment.", "Ще завантажується. Спробуйте за мить."),
                ephemeral=True,
            )
            return False
        return await super().interaction_check(interaction)

    # Not named ``_refresh``: discord.py calls ``View._refresh(components)`` on every
    # edit of the panel's message, and an override with another signature stops the bot.
    async def _show(self, interaction: discord.Interaction, *, reload: bool) -> None:
        self._loading = True
        try:
            await interaction.response.defer()
            await self.find_events(0)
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
        self.event = None
        await self._show(interaction, reload=True)

    @discord.ui.select(placeholder="Events", row=1)
    async def event_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        event = next((event for event in self.events if event.key == select.values[0]), None)
        if event is not None:
            self.event, self.snapshot, self.page = event, event.snapshot(self.kingdom), 0
        await self._show(interaction, reload=False)

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary, row=2)
    async def previous_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page = max(0, self.page - 1)
        await self._show(interaction, reload=False)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary, row=2)
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page = min(self.page_count - 1, self.page + 1)
        await self._show(interaction, reload=False)


class LeaderboardHandler:
    """Registers ``/leaderboard`` and opens its panel."""

    def __init__(
        self,
        leaderboard_service: LeaderboardService,
        bot: commands.Bot,
        guild_configuration_service=None,
        event_boards_service: EventBoardsService | None = None,
    ):
        self.service = leaderboard_service
        self._event_boards = event_boards_service
        self._bot = bot
        self._guild_configuration_service = guild_configuration_service
        logger.info("LeaderboardHandler initialized")

    def register_commands(self) -> None:
        @self._bot.tree.command(
            name="leaderboard",
            description="Rankings of a kingdom: power, kills, alliances, gear, trials",
        )
        @app_commands.describe(
            board="Which ranking to show. Personal Power when left empty",
            kingdom="Kingdom number. Leave empty to use this server's kingdom",
        )
        @app_commands.choices(board=[app_commands.Choice(name=board.name, value=board.type) for board in BOARDS])
        @app_commands.checks.cooldown(4, 30.0)
        async def leaderboard(
            interaction: discord.Interaction,
            board: app_commands.Choice[int] | None = None,
            kingdom: app_commands.Range[int, 1, MAX_KINGDOM_NUMBER] | None = None,
        ):
            await self._handle_leaderboard(interaction, board.value if board is not None else None, kingdom)

    async def find_events(self, kingdom: int, wait: float) -> tuple[EventBoard, ...]:
        """The kingdom's event rankings, or none when there are none or they are not here in ``wait`` seconds."""
        if self._event_boards is None:
            return ()
        return (await self._event_boards.get_boards(kingdom, wait=wait)).boards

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
    ) -> None:
        guild_id = interaction_guild_id(interaction)
        # Acknowledge first: the settings lookup below may wait on the database.
        await interaction.response.defer(thinking=True, ephemeral=True)
        board = BOARDS_BY_TYPE.get(board_type, DEFAULT_BOARD) if board_type is not None else DEFAULT_BOARD
        own_kingdom = await self._server_kingdom(guild_id)
        if kingdom is None:
            kingdom = own_kingdom
        if kingdom is None:
            await interaction.edit_original_response(
                embed=which_kingdom_embed(
                    interaction, "`/leaderboard kingdom:830`", "leaderboard", guild_id is not None
                ),
            )
            return

        logger.info(
            "Leaderboard %s for kingdom %s requested by %s in %s",
            board.name,
            kingdom,
            interaction.user.id,
            guild_id if guild_id is not None else "DM",
        )
        view = LeaderboardView(
            self,
            interaction.user.id,
            board=board,
            kingdom=kingdom,
            guild_id=guild_id,
            server_kingdom=own_kingdom,
        )
        await asyncio.gather(view.load(), view.find_events(EVENTS_WAIT_SECONDS))
        # Complete the private defer before posting the public panel.
        await interaction.edit_original_response(content=tr(interaction, "Leaderboard ready.", "Рейтинг готовий."))
        view.message = await interaction.followup.send(
            embed=view.build_embed(), files=view.files(), view=view, wait=True
        )
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            logger.debug("Could not remove the private leaderboard receipt", exc_info=True)
