"""``/leaderboard``: the game's ranking boards for a kingdom.

The panel has a menu of the rankings and, when the kingdom has any, a second one of the special
events that run now or ended lately (``services/event_boards_service.py``); the command's
``board`` option suggests both. The panel in the channel is in English. What one person sees is
in their language: the suggestions, a private copy of the panel, their own places, and what went
wrong when there is nothing to post.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime

import discord
from discord import app_commands
from discord.ext import commands

from handlers.command_mentions import mention
from handlers.i18n import COMMAND_TEXTS_UK, locale_of, tr
from handlers.kingdom_default import answer_no_kingdom, server_kingdom
from handlers.permissions import interaction_guild_id
from handlers.player_search import own_accounts, search_key
from handlers.ui import (
    EmbedColors,
    OwnedView,
    card_files,
    failure_embed,
    open_on_site,
    problem_embed,
    render_card,
    site_button,
)
from services import ranking_card_renderer
from services.event_boards_service import NOT_TRACKED, EventBoard, EventBoards, EventBoardsService
from services.leaderboard_service import (
    BOARDS,
    BOARDS_BY_TYPE,
    DEFAULT_BOARD,
    NOT_COLLECTED,
    Board,
    BoardEntry,
    BoardSnapshot,
    LeaderboardService,
)
from services.player_registry_service import PlayerRegistryService, RosterEntry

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
# Suggestions must be with Discord in three seconds: later events are left out of them.
SUGGEST_SECONDS = 2.0
# What Discord allows for a menu and for the suggestions of an option.
MAX_MENU_OPTIONS = 25
# The private line names this many of the caller's accounts: a manager may have added a whole alliance.
MAX_OWN_PLACES = 3

# What the name of a ranking does not say by itself, by its type.
RANKING_NOTES = {
    1: ("Ranks alliances", "Рейтинг альянсів"),
    7: ("The strongest hero", "Найсильніший герой"),
    8: ("All heroes together", "Усі герої разом"),
}
MONTHS_UK = ("січ.", "лют.", "бер.", "квіт.", "трав.", "черв.", "лип.", "серп.", "вер.", "жовт.", "лист.", "груд.")
# How the command names an event that was picked from the suggestions (``EventBoard.key``).
EVENT_KEY = re.compile(r"\d+-\d+")

Ranking = Board | EventBoard


def ranking_name(ranking: Ranking, locale=None) -> str:
    """The name in the reader's language; events and trials keep the game's own in every language."""
    return tr(locale, ranking.name, COMMAND_TEXTS_UK.get(ranking.name, ranking.name))


def ranking_title(ranking: Ranking, kingdom: int, locale=None) -> str:
    return ranking_name(ranking, locale) + tr(locale, f", kingdom {kingdom}", f", королівство {kingdom}")


def entry_name(board: Board, entry: BoardEntry, locale=None) -> str:
    """A row's name; an ID stands in for a name that is not known."""
    if entry.name:
        return entry.name
    if board.alliance:
        # A tag alone is a fine label; without one the ID is all there is.
        alliance = tr(locale, "Alliance", "Альянс")
        return alliance if entry.tag else f"{alliance} {entry.alliance_id or tr(locale, 'unknown', 'невідомий')}"
    return f"ID {entry.player_id}" if entry.player_id else tr(locale, "No name", "Без імені")


def event_days(event: EventBoard, locale=None) -> str:
    """The game days of an event: ``23–24 Dec``, ``30 Dec – 2 Jan`` or ``23 Dec``."""

    def month(day: datetime) -> str:
        return tr(locale, f"{day:%b}", MONTHS_UK[day.month - 1])

    first, last = event.start, event.last_day
    if first.date() == last.date():
        return f"{last.day} {month(last)}"
    if (first.year, first.month) == (last.year, last.month):
        return f"{first.day}–{last.day} {month(last)}"
    return f"{first.day} {month(first)} – {last.day} {month(last)}"


def event_note(event: EventBoard, kingdom: int, now: datetime, locale=None) -> str:
    """What to know about an event's ranking, for the text above its card."""
    end = discord.utils.format_dt(event.end, "f")
    if event.is_final:
        lines = [tr(locale, f"Final results. The event ended {end}.", f"Остаточні результати. Подія завершилася {end}.")]
    else:
        # The source calls its last reading final, however long before the end it was made.
        line = (
            tr(locale, f"The event runs until {end}.", f"Подія триває до {end}.")
            if event.is_running(now)
            else tr(
                locale,
                f"The event ended {end}. The final places may differ.",
                f"Подія завершилася {end}. Остаточні місця можуть відрізнятися.",
            )
        )
        if event.captured_at is not None:
            read = discord.utils.format_dt(event.captured_at, "f")
            line = tr(locale, f"As of {read}. ", f"Станом на {read}. ") + line
        lines = [line]
    if event.top_200 is not None:
        lines.append(
            tr(locale, f"Score needed for the top 200: {event.top_200:,}.", f"Потрібно очок для топ-200: {event.top_200:,}.")
        )
    if event.own_players_only:
        lines.append(
            tr(
                locale,
                f"Only players of kingdom {kingdom}, ranked among themselves.",
                f"Лише гравці королівства {kingdom} та їхні місця між собою.",
            )
        )
    return "\n".join(lines)


def unknown_kingdom_embed(source, kingdom: int, *, from_settings: bool = False) -> discord.Embed:
    """The game data knows no such kingdom: a typo, or a wrong number in the server's settings."""
    return problem_embed(
        tr(source, f"No data about kingdom {kingdom}", f"Про королівство {kingdom} немає даних"),
        tr(
            source,
            f"This kingdom is set in {mention('settings')}. A server manager can change it.",
            f"Це королівство вказано в {mention('settings')}. Його може змінити менеджер сервера.",
        )
        if from_settings
        else tr(source, "Check the kingdom number.", "Перевірте номер королівства."),
    )


def not_loaded_embed(source) -> discord.Embed:
    return failure_embed(
        tr(source, "The ranking did not load", "Рейтинг не завантажився"),
        tr(source, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
    )


def no_rows_embed(snapshot: BoardSnapshot, source, *, from_settings: bool = False) -> discord.Embed:
    """Why a ranking has nothing to show, to the person who asked for it."""
    kingdom, name = snapshot.kingdom, ranking_name(snapshot.board, source)
    if snapshot.unknown_kingdom:
        return unknown_kingdom_embed(source, kingdom, from_settings=from_settings)
    if snapshot.error == NOT_COLLECTED:
        return problem_embed(
            tr(source, f"No {name} ranking for kingdom {kingdom} yet", f"{name}: для королівства {kingdom} ще немає даних"),
            tr(
                source,
                "This ranking has not been read from the game so far. Choose another one.",
                "Цей рейтинг ще не зчитували з гри. Оберіть інший.",
            ),
        )
    if snapshot.error:
        return not_loaded_embed(source)
    return problem_embed(
        tr(
            source,
            f"{name} has no results in kingdom {kingdom} right now",
            f"{name}: у королівстві {kingdom} зараз немає результатів",
        ),
        tr(source, "Seasonal rankings are empty between seasons.", "Сезонні рейтинги порожні між сезонами."),
    )


def matching(rankings: Iterable[Ranking], typed: str) -> list[Ranking]:
    """The rankings whose name has every typed word, in either language: ``kills`` finds Kill Count."""
    words = search_key(typed).split()

    def text(ranking: Ranking) -> str:
        unit = ranking.unit if isinstance(ranking, Board) else ""
        return search_key(f"{ranking.name} {ranking_name(ranking, 'uk')} {unit}")

    return [ranking for ranking in rankings if all(word in text(ranking) for word in words)]


def named(rankings: Iterable[Ranking], typed: str) -> list[Ranking]:
    """The rankings of exactly this name, in either language."""
    key = search_key(typed)
    return [
        ranking for ranking in rankings if key in (search_key(ranking.name), search_key(ranking_name(ranking, "uk")))
    ]


def own_places(snapshot: BoardSnapshot, ranking: Ranking, accounts: Iterable[RosterEntry], locale) -> str:
    """Where the caller's own accounts stand, one line each and the best first; empty when none is ranked."""
    own = {account.player_id for account in accounts}
    board, among, among_uk = ranking_name(ranking, locale), "", ""
    if isinstance(ranking, EventBoard) and ranking.own_players_only:
        # The game counts other kingdoms' players too, so the place there is another one.
        among, among_uk = f" of kingdom {snapshot.kingdom}", f" серед гравців королівства {snapshot.kingdom}"
    lines = []
    for entry in [entry for entry in snapshot.entries if entry.player_id in own][:MAX_OWN_PLACES]:
        name = discord.utils.escape_markdown(entry_name(snapshot.board, entry, locale))
        known = entry.value is not None
        lines.append(
            tr(
                locale,
                f"{name} is #{entry.rank}{among} in {board}" + (f" with {entry.text}." if known else "."),
                f"{name}: місце {entry.rank}{among_uk} у рейтингу «{board}»" + (f", {entry.text}." if known else "."),
            )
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
        board: Board = DEFAULT_BOARD,
        event: EventBoard | None = None,
        kingdom: int,
        guild_id: int | None = None,
        server_kingdom: int | None = None,
        private: bool = False,
        locale=None,
    ):
        super().__init__(author_id, timeout=PRIVATE_COPY_TIMEOUT_SECONDS if private else BROWSE_PANEL_TIMEOUT_SECONDS)
        self.remove_when_expired = not private
        # The language of a private copy's reader; None, English, in the channel.
        self.locale = locale
        self.handler = handler
        self.board = board
        # The events of the second menu, and the one shown now in place of ``board``.
        self.events: tuple[EventBoard, ...] = ()
        self.event = event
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
        self.board_select.placeholder = tr(locale, "Choose a ranking", "Оберіть рейтинг")
        self.event_select.placeholder = tr(locale, "Choose an event", "Оберіть подію")
        self.previous_button.label = tr(locale, "Previous", "Назад")
        self.next_button.label = tr(locale, "Next", "Далі")
        self._update_controls()

    # ------------------------------------------------------------------ state

    @property
    def title(self) -> str:
        return ranking_title(self.event or self.board, self.kingdom, self.locale)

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
        # A menu does not answer when its default is picked: there is none while an event is shown,
        # nor after a ranking failed, so that it can be tried again.
        chosen = self.board if self.event is None and not self.snapshot.error else None
        self.board_select.options = [
            discord.SelectOption(
                label=ranking_name(board, self.locale),
                value=str(board.type),
                description=tr(self.locale, *RANKING_NOTES[board.type]) if board.type in RANKING_NOTES else None,
                default=board is chosen,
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
                label=ranking_name(event, self.locale)[:100],
                value=event.key,
                description=(
                    tr(self.locale, "Running, ", "Триває, ")
                    if event.is_running(now)
                    else tr(self.locale, "Ended, ", "Завершено, ")
                )
                + event_days(event, self.locale),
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
            self.site_link = site_button(open_on_site(self.locale), path)
            # Beside the other buttons: left to itself it takes the free row of the second menu.
            self.site_link.row = self.next_button.row
            self.add_item(self.site_link)

    async def load(self) -> None:
        """Take the chosen event, or fetch the chosen board, and draw its first page."""
        if self.event is not None:
            self.snapshot = self.event.snapshot(self.kingdom)
        else:
            self.snapshot = await self.handler.service.get_board(self.board, self.kingdom)
        self.page = 0
        await self.draw()

    async def find_events(self, wait: float) -> None:
        """Fill the second menu; without events, or while they are not here yet, it is left out."""
        found = (await self.handler.find_events(self.kingdom, wait)).boards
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
        return card_files(self.card, ranking_card_renderer.LEADERBOARD_FILENAME, self.title)

    def build_embed(self) -> discord.Embed:
        if not self.snapshot.entries:
            # Chosen in the open panel: what was chosen stays above why it is not here.
            embed = no_rows_embed(self.snapshot, self.locale)
            embed.title, embed.description = self.title, f"{embed.title}. {embed.description}"
            return embed
        entries = self.page_entries()
        embed = discord.Embed(title=self.title, color=EmbedColors.INFO)
        about = []
        if self.event is not None:
            about.append(event_note(self.event, self.kingdom, datetime.now(UTC), self.locale))
        if self.card:
            # The ranking is on the attached card.
            embed.set_image(url=f"attachment://{ranking_card_renderer.LEADERBOARD_FILENAME}")
        else:
            lines = []
            for entry in entries:
                name = discord.utils.escape_markdown(entry_name(self.snapshot.board, entry, self.locale)[:80])
                tag = f"`[{entry.tag}]` " if entry.tag else ""
                lines.append(f"**#{entry.rank}** {tag}{name}, {entry.text}")
            about.append("\n".join(lines))
        embed.description = "\n\n".join(about) or None
        first, last, total = entries[0].rank, entries[-1].rank, len(self.snapshot.entries)
        footer = tr(
            self.locale,
            f"Ranks {first}–{last} of {total}",
            f"Місця {first}–{last} {'зі' if 100 <= total < 200 else 'з'} {total}",
        )
        # An event says above the card how old its ranking is.
        if self.event is None and self.snapshot.fetched_at is not None:
            # Discord puts the time of the data after it: a ranking may be up to a day old.
            footer += tr(self.locale, ", updated", ", оновлено")
            embed.timestamp = self.snapshot.fetched_at
        embed.set_footer(text=footer)
        return embed

    # --------------------------------------------------------------- controls

    async def send_private_copy(self, interaction: discord.Interaction) -> bool:
        """Someone else's press: their own panel at the same board and page, privately and in their language."""
        copy = LeaderboardView(
            self.handler,
            interaction.user.id,
            board=self.board,
            event=self.event,
            kingdom=self.kingdom,
            guild_id=self.guild_id,
            server_kingdom=self.server_kingdom,
            private=True,
            locale=locale_of(interaction),
        )
        # The board is loaded already: the copy starts from what the channel sees.
        copy.snapshot, copy.page, copy.card = self.snapshot, self.page, self.card
        copy.events = self.events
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
                embed=problem_embed(
                    tr(interaction, "Still loading", "Ще завантажується"),
                    tr(interaction, "Press again in a few seconds.", "Натисніть ще раз за кілька секунд."),
                ),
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

    @discord.ui.select(row=0)
    async def board_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        self.board = BOARDS_BY_TYPE.get(int(select.values[0]), self.board)
        self.event = None
        await self._show(interaction, reload=True)

    @discord.ui.select(row=1)
    async def event_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        self.event = next((event for event in self.events if event.key == select.values[0]), self.event)
        await self._show(interaction, reload=True)

    @discord.ui.button(row=2)
    async def previous_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.page = max(0, self.page - 1)
        await self._show(interaction, reload=False)

    @discord.ui.button(row=2)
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
        player_registry_service: PlayerRegistryService | None = None,
    ):
        self.service = leaderboard_service
        self._event_boards = event_boards_service
        self._bot = bot
        self._guild_configuration_service = guild_configuration_service
        # Whose accounts are whose: the caller is told where their own ones stand.
        self._player_registry_service = player_registry_service
        logger.info("LeaderboardHandler initialized")

    def register_commands(self) -> None:
        @self._bot.tree.command(
            name="leaderboard",
            description="Rankings of a kingdom: power, kills, alliances, gear, trials, events",
        )
        @app_commands.describe(
            board="A ranking or an event. Personal Power when left empty",
            kingdom="Kingdom number. Leave empty to use this server's kingdom",
        )
        @app_commands.checks.cooldown(4, 30.0)
        async def leaderboard(
            interaction: discord.Interaction,
            board: str | None = None,
            kingdom: app_commands.Range[int, 1, MAX_KINGDOM_NUMBER] | None = None,
        ):
            await self._handle_leaderboard(interaction, board, kingdom)

        @leaderboard.autocomplete("board")
        async def suggest_board(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
            return await self._suggest_rankings(interaction, current)

    async def find_events(self, kingdom: int, wait: float | None) -> EventBoards:
        """The kingdom's event rankings, or none when there are none or they are not here in ``wait`` seconds."""
        if self._event_boards is None:
            return EventBoards(kingdom)
        return await self._event_boards.get_boards(kingdom, wait=wait)

    async def _suggest_rankings(
        self, interaction: discord.Interaction, typed: str
    ) -> list[app_commands.Choice[str]]:
        """The running events, then the rankings; an ended event is there once it is typed."""
        events: tuple[EventBoard, ...] = ()
        try:
            async with asyncio.timeout(SUGGEST_SECONDS):
                kingdom = getattr(interaction.namespace, "kingdom", None)
                if kingdom is None:
                    kingdom = await server_kingdom(
                        self._guild_configuration_service, interaction_guild_id(interaction)
                    )
                if isinstance(kingdom, int) and 1 <= kingdom <= MAX_KINGDOM_NUMBER:
                    # The command reads the events anyway, so this costs no request more.
                    events = (await self.find_events(kingdom, None)).boards
        except TimeoutError:
            logger.debug("The events came too late for the suggestions of /leaderboard")
        now = datetime.now(UTC)
        running = [event for event in events if event.is_running(now)]
        rankings: Sequence[Ranking] = [*running, *BOARDS]
        if typed.strip():
            rankings = matching([*rankings, *(event for event in events if not event.is_running(now))], typed)
        return [self._choice(ranking, interaction) for ranking in rankings[:MAX_MENU_OPTIONS]]

    @staticmethod
    def _choice(ranking: Ranking, locale) -> app_commands.Choice[str]:
        name = ranking_name(ranking, locale)
        if isinstance(ranking, Board):
            return app_commands.Choice(name=name, value=ranking.name)
        days = event_days(ranking, locale)
        return app_commands.Choice(
            name=name[:60] + tr(locale, f", event {days}", f", подія {days}"), value=ranking.key
        )

    async def _asked_ranking(
        self, interaction: discord.Interaction, typed: str, kingdom: int, *, from_settings: bool
    ) -> tuple[Ranking | None, discord.Embed | None]:
        """What the ``board`` option means: a suggestion that was picked, or text that fits one ranking.

        Without one, the second value says why.
        """
        if not typed:
            return DEFAULT_BOARD, None
        if boards := named(BOARDS, typed):
            return boards[0], None
        found = await self.find_events(kingdom, None)
        if EVENT_KEY.fullmatch(typed):
            event = next((event for event in found.boards if event.key == typed), None)
            if event is not None:
                return event, None
            if found.error == NOT_TRACKED:
                return None, unknown_kingdom_embed(interaction, kingdom, from_settings=from_settings)
            if found.error:
                return None, not_loaded_embed(interaction)
            return None, problem_embed(
                tr(
                    interaction,
                    f"This event has no ranking in kingdom {kingdom}",
                    f"Для цієї події немає рейтингу в королівстві {kingdom}",
                ),
                tr(interaction, "Choose another one from the list.", "Оберіть іншу зі списку."),
            )
        everything = [*found.boards, *BOARDS]
        fitting = named(everything, typed) or matching(everything, typed)
        # Two runs of one event have one name: the first is the one that runs, or ended last.
        names = list(dict.fromkeys(ranking_name(ranking, interaction) for ranking in fitting))
        if len(names) == 1:
            return fitting[0], None
        if names:
            some = ", ".join(names[:5])
            return None, problem_embed(
                tr(interaction, "Which ranking?", "Який рейтинг?"),
                tr(
                    interaction,
                    f"Several fit: {some}. Pick one from the list.",
                    f"Підходять кілька: {some}. Оберіть один зі списку.",
                ),
            )
        some = ", ".join(ranking_name(ranking, interaction) for ranking in [*found.boards[:1], *BOARDS[:3]])
        return None, problem_embed(
            tr(interaction, "There is no such ranking", "Такого рейтингу немає"),
            tr(
                interaction,
                f"Pick one from the list, for example: {some}.",
                f"Оберіть рейтинг зі списку, наприклад: {some}.",
            ),
        )

    async def _handle_leaderboard(
        self,
        interaction: discord.Interaction,
        board: str | None = None,
        kingdom: int | None = None,
    ) -> None:
        guild_id = interaction_guild_id(interaction)
        # Acknowledge first: the settings lookup below may wait on the database. Privately: a
        # typo or a failure is for the caller only, and the panel is posted once it has rows.
        await interaction.response.defer(thinking=True, ephemeral=True)
        own_kingdom = await server_kingdom(self._guild_configuration_service, guild_id)
        from_settings = kingdom is None
        if kingdom is None:
            kingdom = own_kingdom
        if kingdom is None:

            async def again(submitted: discord.Interaction, chosen: int) -> None:
                await self._handle_leaderboard(submitted, board, chosen)

            await answer_no_kingdom(interaction, command="leaderboard", rerun=again)
            return

        ranking, problem = await self._asked_ranking(
            interaction, (board or "").strip(), kingdom, from_settings=from_settings
        )
        if ranking is None:
            await interaction.edit_original_response(embed=problem)
            return
        logger.info(
            "Leaderboard %s for kingdom %s requested by %s in %s",
            ranking.name,
            kingdom,
            interaction.user.id,
            guild_id if guild_id is not None else "DM",
        )
        event = ranking if isinstance(ranking, EventBoard) else None
        view = LeaderboardView(
            self,
            interaction.user.id,
            board=DEFAULT_BOARD if isinstance(ranking, EventBoard) else ranking,
            event=event,
            kingdom=kingdom,
            guild_id=guild_id,
            server_kingdom=own_kingdom,
        )
        _, _, accounts = await asyncio.gather(
            view.load(),
            view.find_events(EVENTS_WAIT_SECONDS),
            own_accounts(self._player_registry_service, interaction.user.id, guild_id, self._bot),
        )
        if not view.snapshot.entries:
            await interaction.edit_original_response(
                embed=no_rows_embed(view.snapshot, interaction, from_settings=from_settings)
            )
            return
        places = own_places(view.snapshot, ranking, accounts or (), interaction)
        # Complete the private defer before posting the public panel.
        await interaction.edit_original_response(
            content=places or tr(interaction, "Leaderboard ready.", "Рейтинг готовий.")
        )
        try:
            view.message = await interaction.followup.send(
                embed=view.build_embed(), files=view.files(), view=view, wait=True
            )
        except discord.HTTPException:
            logger.warning("Could not post the leaderboard of kingdom %s", kingdom, exc_info=True)
            # In place of the line that says it is ready.
            await interaction.edit_original_response(
                content=None,
                embed=failure_embed(
                    tr(interaction, "The ranking was not posted", "Рейтинг не опубліковано"),
                    tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
                ),
            )
            return
        if places:
            return
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            logger.debug("Could not remove the private leaderboard receipt", exc_info=True)
