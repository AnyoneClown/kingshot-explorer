"""Gift codes: the list of accounts. Adding accounts by Governor ID, the server's accounts
for managers (``/giftadmin roster``: first the ones that need attention), removing them and
switching their codes off.

An account belongs to the server it was added from (``added_in_guild_id``): the roster
of a server is those accounts and nothing else, its managers manage them and they count
toward the server's limit. The bot owners can also open every account of a kingdom.

Everything here is private to whoever asked, so it follows their Discord language
(``handlers.i18n``).

Part of ``GiftCodeHandler`` (see ``handlers.gift_code_handler``).
"""

import logging
from typing import TYPE_CHECKING, Any

import discord

from handlers.command_mentions import mention
from handlers.gift_members import AccountsLayout
from handlers.gift_panel import AddPlayerModal
from handlers.i18n import locale_of, plural, plural_uk, tr, tr_count
from handlers.permissions import interaction_guild_id, send_denied
from handlers.ui import (
    EmbedColors,
    OwnedView,
    build_status_embed,
    failure_embed,
    problem_embed,
    send_ui_error,
    site_button,
)
from services.leaderboard_service import town_center_name
from services.player_enrollment_service import Enrollment, add_players_by_id
from services.player_registry_service import kingdom_key
from services.public_signup import is_public_account
from services.server_roles import may_manage_account
from handlers.gift_common import (
    EMBED_LIST_LIMIT,
    MAX_IDS_PER_ADDPLAYER,
    _player_label,
    bounded_join,
)

if TYPE_CHECKING:
    from handlers.gift_code_handler import GiftCodeHandler

logger = logging.getLogger(__name__)

# Why the game keeps refusing an account, in the few words its line has room for.
REFUSALS = {
    "INVALID_PLAYER_ID": ("ID not found", "ID не знайдено"),
    "INVALID_USER_ID": ("ID not found", "ID не знайдено"),
    "KINGDOM_MISMATCH": ("other kingdom", "інше королівство"),
}


def _refusal(error_code: Any, locale=None) -> str:
    return tr(locale, *REFUSALS.get(str(error_code), ("refused", "відмова")))


class PlayerSearchModal(discord.ui.Modal, title="Find a player"):
    def __init__(self, view: "RosterView"):
        super().__init__(timeout=300, title=tr(view.locale, "Find a player", "Знайти гравця"))
        self.player_view = view
        self.query = discord.ui.TextInput(required=False, max_length=100, default=view.query or None)
        self.add_item(
            discord.ui.Label(
                text=tr(view.locale, "Player name or Governor ID", "Ім'я гравця або ID правителя"),
                description=tr(
                    view.locale, "Leave it empty to see every account.", "Залиште порожнім, щоб побачити всі акаунти."
                ),
                component=self.query,
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        view = self.player_view
        if not await view.interaction_check(interaction):
            return
        if view.is_finished():
            await interaction.response.send_message(
                embed=problem_embed(
                    tr(interaction, "This list has expired", "Цей список застарів"),
                    tr(
                        interaction,
                        f"Open it again: {mention('giftadmin roster')}.",
                        f"Відкрийте його знову: {mention('giftadmin roster')}.",
                    ),
                ),
                ephemeral=True,
            )
            return
        view.query, view.page = str(self.query).strip(), 0
        await view.redraw(interaction)

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        await send_ui_error(interaction, error)


class RosterView(AccountsLayout):
    """A server's gift-code accounts for its managers, in one private message.

    It opens with the accounts that need attention: those the game keeps refusing and those
    whose codes are off. A search shows each match with its own two buttons; an empty one
    lists every account, for managers who do not sign in to the site with its table.

    ``guild_id``: the server whose accounts are listed; None when a bot owner opened every
    account of ``kingdom`` instead.
    """

    # Discord allows 40 components in a message, and an account with its buttons takes five.
    FOUND_PER_PAGE = 6
    OFF_PER_PAGE = 10
    REFUSED_LISTED = 10

    def __init__(
        self,
        handler: "GiftCodeHandler",
        author_id: int,
        *,
        guild_id: int | None = None,
        kingdom: str | None = None,
        locale=None,
    ):
        super().__init__(handler, author_id, locale=locale)
        self.guild_id = guild_id
        self.kingdom = kingdom
        self.roster: list[Any] = []
        # The accounts the game keeps refusing (``FailingPlayer``); None when that is not known.
        self.failing: list[Any] | None = []
        # How many of the accounts count toward the server's limit, if it has one.
        self.server_count: int | None = None
        # What was searched for: None on the first screen, "" lists every account.
        self.query: str | None = None
        self.page = 0

    async def load(self) -> None:
        """Read the accounts, and which of them the game refuses."""
        registry = self.handler._player_registry_service
        if self.guild_id is None:
            roster = await registry.list_kingdom_roster(self.kingdom)
        else:
            roster = await registry.list_guild_roster(self.guild_id)
            if registry.server_limit is not None:
                self.server_count = await registry.count_server_accounts(self.guild_id)
        self.roster = sorted(
            roster, key=lambda entry: (not entry.player_name, str(entry.player_name or "").casefold(), entry.player_id)
        )
        try:
            report = await self.handler._redemption.build_roster_health(
                self.roster, code_limit=self.handler.ROSTER_HEALTH_CODES
            )
            self.failing = report.failing_players
        except Exception:
            # The accounts can be managed all the same.
            logger.exception("Could not check which accounts of guild %s the game refuses", self.guild_id)
            self.failing = None

    @property
    def refused(self) -> list[Any]:
        """The accounts the game keeps refusing whose codes are still on."""
        enabled = {str(entry.player_id) for entry in self.roster if entry.enabled}
        return [player for player in self.failing or () if str(player.player_id) in enabled]

    def matches(self) -> list[Any]:
        query = (self.query or "").casefold()
        return [
            entry for entry in self.roster
            if query in str(entry.player_id) or query in str(entry.player_name or "").casefold()
        ]

    def _page_of(self, entries: list[Any], size: int) -> tuple[list[Any], int]:
        """The entries of the current page and how many pages there are."""
        pages = max(1, -(-len(entries) // size))
        self.page = min(max(0, self.page), pages - 1)
        return entries[self.page * size : (self.page + 1) * size], pages

    # -------------------------------------------------------------- drawing

    def build(self) -> "RosterView":
        self.clear_items()
        panel = discord.ui.Container(accent_colour=EmbedColors.INFO)
        find = self._button(
            "roster:find", tr(self.locale, "Find a player", "Знайти гравця"), self._find, discord.ButtonStyle.primary
        )
        if self.query is None:
            self._add_overview(panel)
            buttons = [find]
            refused = len(self.refused)
            if refused:
                buttons.append(
                    self._button(
                        "roster:off",
                        tr(self.locale, "Switch its codes off", "Вимкнути йому коди") if refused == 1
                        else tr(self.locale, f"Switch codes off for these {refused}", f"Вимкнути коди цим {refused}"),
                        self._switch_off,
                    )
                )
            if self.guild_id is not None:
                buttons.append(
                    site_button(tr(self.locale, "All accounts", "Усі акаунти"), f"/s/{self.guild_id}/players")
                )
        else:
            self._add_matches(panel)
            buttons = [find, self._button("roster:back", tr(self.locale, "Back", "Назад"), self._back)]
        self.add_item(panel)
        self.add_item(discord.ui.ActionRow(*buttons))
        return self

    def _title(self) -> str:
        if self.guild_id is None:
            title = tr(
                self.locale,
                f"Gift-code accounts of kingdom {self.kingdom}, from every server",
                f"Акаунти королівства {self.kingdom} для подарункових кодів, з усіх серверів",
            )
        else:
            title = tr(
                self.locale, "Gift-code accounts of this server", "Акаунти сервера для подарункових кодів"
            )
        return f"### {title}"

    def _count(self) -> str:
        """How many accounts there are, of how many the server may have, and how many get codes."""
        locale, total = self.locale, len(self.roster)
        on = sum(bool(entry.enabled) for entry in self.roster)
        limit = self.handler._player_registry_service.server_limit
        count = self.server_count if limit is not None else None
        if count == total:
            text = tr(
                locale,
                f"**{total} of {limit}**, codes are on for {on}.",
                f"**{total} з {limit}**, коди увімкнено для {on}.",
            )
        else:
            text = tr(
                locale,
                f"**{plural(total, 'account')}**, codes are on for {on}.",
                f"**{plural_uk(total, 'акаунт', 'акаунти', 'акаунтів')}**, коди увімкнено для {on}.",
            )
            if count is not None:
                # What the bot owners added is not limited.
                text += tr(
                    locale,
                    f" Of the server's limit, {count} of {limit} are used.",
                    f" Ліміт сервера: використано {count} з {limit}.",
                )
        if count is not None and count > limit:
            text += tr(locale, " Accounts over the limit get no codes.", " Акаунти понад ліміт не отримують кодів.")
        return text

    def _add_overview(self, panel: discord.ui.Container) -> None:
        locale = self.locale
        panel.add_item(discord.ui.TextDisplay(f"{self._title()}\n{self._count()}"))
        refused, off = self.refused, [entry for entry in self.roster if not entry.enabled]
        if refused:
            lines = [
                f"{self._name(player)} `{player.player_id}`: {_refusal(player.error_code, locale)}"
                for player in refused[: self.REFUSED_LISTED]
            ]
            if len(refused) > len(lines):
                more = len(refused) - len(lines)
                lines.append(tr(locale, f"and {more} more", f"і ще {more}"))
            title = (
                tr(locale, "The game refuses this one", "Гра відмовляє цьому акаунту") if len(refused) == 1
                else tr(locale, "The game refuses these", "Гра відмовляє цим акаунтам")
            )
            self._add_block(panel, title, lines)
        if off:
            page, pages = self._page_of(off, self.OFF_PER_PAGE)
            title = tr(locale, "Codes are off", "Коди вимкнено")
            if pages > 1:
                title += tr(locale, f", page {self.page + 1} of {pages}", f", сторінка {self.page + 1} з {pages}")
            self._add_block(
                panel,
                title,
                [
                    ", ".join(filter(None, [f"{self._name(entry)} `{entry.player_id}`", self._added_by(entry)]))
                    for entry in page
                ],
            )
            self._add_pager(panel, pages)
        if self.failing is None:
            panel.add_item(discord.ui.Separator())
            panel.add_item(
                discord.ui.TextDisplay(
                    tr(
                        locale,
                        "Could not check which accounts the game refuses. Open this list again in a minute.",
                        "Не вдалося перевірити, яким акаунтам відмовляє гра. Відкрийте цей список знову за хвилину.",
                    )
                )
            )
        elif self.roster and not refused and not off:
            panel.add_item(discord.ui.Separator())
            panel.add_item(
                discord.ui.TextDisplay(
                    tr(locale, "No account needs your attention.", "Жоден акаунт не потребує вашої уваги.")
                )
            )

    def _add_matches(self, panel: discord.ui.Container) -> None:
        locale, found = self.locale, self.matches()
        page, pages = self._page_of(found, self.FOUND_PER_PAGE)
        query = discord.utils.escape_markdown(self.query or "")
        if not query:
            head = tr(locale, f"All accounts: {len(found)}.", f"Усі акаунти: {len(found)}.")
        elif found:
            head = tr(
                locale,
                f"{plural(len(found), 'account')} for “{query}”.",
                f"{plural_uk(len(found), 'акаунт', 'акаунти', 'акаунтів')} за запитом «{query}».",
            )
        else:
            head = tr(
                locale,
                f"No account matches “{query}”. An empty search shows all of them.",
                f"За запитом «{query}» нічого немає. Порожній пошук показує всі акаунти.",
            )
        if pages > 1:
            head += tr(locale, f" Page {self.page + 1} of {pages}.", f" Сторінка {self.page + 1} з {pages}.")
        panel.add_item(discord.ui.TextDisplay(f"{self._title()}\n{head}"))
        reasons = {str(player.player_id): player.error_code for player in self.refused}
        for entry in page:
            castle = town_center_name(getattr(entry, "castle_level", None))
            about = [
                f"`{entry.player_id}`",
                tr(locale, f"kingdom {entry.kingdom}", f"королівство {entry.kingdom}") if entry.kingdom else "",
                tr(locale, f"Town Center {castle}", f"Ратуша {castle}") if castle else "",
                self._added_by(entry),
            ]
            lines = [f"**{self._name(entry)}**", ", ".join(filter(None, about))]
            if not entry.enabled:
                lines.append(tr(locale, "Codes are off.", "Коди вимкнено."))
            elif str(entry.player_id) in reasons:
                reason = _refusal(reasons[str(entry.player_id)], locale)
                lines.append(tr(locale, f"The game refuses it: {reason}.", f"Гра відмовляє: {reason}."))
            panel.add_item(discord.ui.Separator())
            panel.add_item(discord.ui.TextDisplay("\n".join(lines)))
            panel.add_item(self._account_buttons(entry))
        self._add_pager(panel, pages)

    def _add_block(self, panel: discord.ui.Container, title: str, lines: list[str]) -> None:
        # Two blocks of ten accounts and the heading fit Discord's 4000 characters.
        text = bounded_join(lines, limit=1750, locale=self.locale)
        panel.add_item(discord.ui.Separator())
        panel.add_item(discord.ui.TextDisplay(f"**{title}**\n{text}"))

    def _add_pager(self, panel: discord.ui.Container, pages: int) -> None:
        if pages < 2:
            return
        previous = self._button("roster:previous", tr(self.locale, "Previous page", "Попередня"), self._previous)
        following = self._button("roster:next", tr(self.locale, "Next page", "Наступна"), self._next)
        previous.disabled, following.disabled = self.page == 0, self.page == pages - 1
        panel.add_item(discord.ui.ActionRow(previous, following))

    def _name(self, entry: Any) -> str:
        name = str(entry.player_name or tr(self.locale, "No name", "Без імені"))
        return discord.utils.escape_markdown(name[:60])

    def _added_by(self, entry: Any) -> str:
        owner = getattr(entry, "added_by_user_id", None)
        return tr(self.locale, f"added by <@{owner}>", f"додав <@{owner}>") if owner else ""

    def _account_buttons(self, entry: Any) -> discord.ui.ActionRow:
        async def toggle(interaction: discord.Interaction) -> None:
            await self.handler._toggle_roster_entry(interaction, self, entry)

        async def remove(interaction: discord.Interaction) -> None:
            await self.handler._request_remove(interaction, entry, on_removed=self.reload)

        return self._account_row("roster", entry, toggle, remove)

    # -------------------------------------------------------------- presses

    async def redraw(self, interaction: discord.Interaction) -> None:
        """Answer a press with the message as it is now."""
        if not interaction.response.is_done():
            await interaction.response.defer()
        # The message is edited later with this press's token, which lasts longer than the one before.
        self.message = await interaction.edit_original_response(view=self.build())

    async def reload(self) -> None:
        """Read the accounts again and redraw (after some were removed or switched off)."""
        if self.message is None or self.is_finished():
            return
        await self.load()
        try:
            await self.message.edit(view=self.build())
        except discord.HTTPException:
            logger.debug("Could not redraw the server's accounts", exc_info=True)

    async def _find(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(PlayerSearchModal(self))

    async def _back(self, interaction: discord.Interaction) -> None:
        self.query, self.page = None, 0
        await self.redraw(interaction)

    async def _previous(self, interaction: discord.Interaction) -> None:
        self.page -= 1
        await self.redraw(interaction)

    async def _next(self, interaction: discord.Interaction) -> None:
        self.page += 1
        await self.redraw(interaction)

    async def _switch_off(self, interaction: discord.Interaction) -> None:
        await self.handler._ask_switch_off(interaction, self)


class RemovePlayerConfirmView(OwnedView):
    """Private confirm step before an account is taken off the gift-code list."""

    def __init__(self, handler: "GiftCodeHandler", author_id: int, entry: Any, on_removed=None, locale=None):
        super().__init__(author_id, timeout=120)
        self.handler = handler
        self.entry = entry
        self.locale = locale
        # Awaited after the account is gone, so the panel that asked can redraw itself.
        self.on_removed = on_removed
        self.confirm_button.label = tr(locale, "Remove", "Вилучити")
        self.cancel_button.label = tr(locale, "Keep", "Залишити")

    @discord.ui.button(label="Remove", style=discord.ButtonStyle.danger)
    async def confirm_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handler._confirm_remove_player(interaction, self)

    @discord.ui.button(label="Keep", style=discord.ButtonStyle.secondary)
    async def cancel_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        label = _player_label(self.entry.player_id, self.entry.player_name)
        await interaction.response.edit_message(
            embed=build_status_embed(
                title=tr(interaction, "Nothing changed", "Нічого не змінено"),
                description=tr(interaction, f"{label} was not removed.", f"{label} не вилучено."),
                color=EmbedColors.INFO,
            ),
            view=None,
        )


class SwitchOffConfirmView(OwnedView):
    """Private confirm step before the codes of the accounts the game refuses are switched off."""

    def __init__(self, handler: "GiftCodeHandler", roster: RosterView, locale=None):
        super().__init__(roster.author_id, timeout=120)
        self.handler = handler
        self.roster = roster
        # The accounts the question names; the open list may have others by the time it is answered.
        self.player_ids = [str(player.player_id) for player in roster.refused]
        self.confirm_button.label = tr(locale, "Switch codes off", "Вимкнути коди")
        self.cancel_button.label = tr(locale, "Keep them on", "Не вимикати")

    @discord.ui.button(label="Switch codes off", style=discord.ButtonStyle.primary)
    async def confirm_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handler._switch_off_refused(interaction, self)

    @discord.ui.button(label="Keep them on", style=discord.ButtonStyle.secondary)
    async def cancel_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(
            embed=build_status_embed(
                title=tr(interaction, "Nothing changed", "Нічого не змінено"),
                description=tr(interaction, "Their codes stay on.", "Коди для них лишаються ввімкненими."),
                color=EmbedColors.INFO,
            ),
            view=None,
        )


class AddReplyView(OwnedView):
    """The buttons under the answer to **Add my ID**: the form again, and the member's accounts.

    ``retry`` is what the form opens with, None when there is nothing to correct; ``accounts``
    is whether to offer "My accounts". ``after`` goes to the form (``AddPlayerModal``).
    """

    # Long enough to look the ID up in the game.
    PANEL_TIMEOUT_SECONDS = 600.0

    def __init__(
        self, handler: "GiftCodeHandler", author_id: int, *, retry: str | None, accounts: bool, after=None, locale=None
    ):
        super().__init__(author_id, timeout=self.PANEL_TIMEOUT_SECONDS)
        self.handler = handler
        self.retry = retry
        self.after = after
        self.retry_button.label = tr(locale, "Try again", "Спробувати ще раз")
        self.mine_button.label = tr(locale, "My accounts", "Мої акаунти")
        if retry is None:
            self.remove_item(self.retry_button)
        if not accounts:
            self.remove_item(self.mine_button)

    @discord.ui.button(label="Try again", style=discord.ButtonStyle.primary)
    async def retry_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(
            AddPlayerModal(self.handler, after=self.after, locale=interaction, typed=self.retry or "")
        )

    @discord.ui.button(label="My accounts", style=discord.ButtonStyle.secondary)
    async def mine_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handler._handle_my_accounts(interaction)


class GiftRosterMixin:
    """Adding, listing, removing and pausing accounts on the gift-code list."""

    ROSTER_HEALTH_CODES = 5

    # ------------------------------------------------------------ add accounts

    def _server_limit_hint(self, locale=None) -> str:
        limit = getattr(self._player_registry_service, "server_limit", None)
        return tr(
            locale,
            f"A server can hold {limit} accounts added by its members. "
            f"A manager can make room in {mention('giftadmin roster')}.",
            f"На сервері може бути {limit} акаунтів, доданих учасниками. "
            f"Менеджер може звільнити місце в {mention('giftadmin roster')}.",
        )

    async def _may_manage_entry(self, interaction: discord.Interaction, entry: Any) -> bool:
        """Who may remove or switch an account: whoever added it, the managers of the
        server it was added from, operators (``services.server_roles``).

        Not the managers of a server set to the account's kingdom: anyone can type any
        kingdom in ``/settings``.
        """
        user_id = interaction.user.id
        if may_manage_account(entry, user_id=user_id, is_owner=self._access.is_super_admin(user_id)):
            return True
        guild_id = interaction_guild_id(interaction)
        if guild_id is None or getattr(entry, "added_in_guild_id", None) != guild_id:
            return False
        return await self._access.can_manage(interaction)

    async def _handle_add_player_slash(self, interaction: discord.Interaction, player_ids: str, *, after=None):
        """Add Governor IDs to this server's gift-code list, within the member's own limit.

        ``after`` is awaited once the reply is sent, so "My accounts" redraws when the form was
        opened there. Opened anywhere else, a button under the reply leads to it.
        """
        guild_id, user_id = interaction_guild_id(interaction), interaction.user.id
        if guild_id is None:
            await send_denied(interaction, tr(interaction, "Add Governor IDs in a server.", "Додавайте ID правителя на сервері."))
            return
        await interaction.response.defer(thinking=True, ephemeral=True)

        async def reply(embed: discord.Embed, *, retry: str | None, accounts: bool = False) -> None:
            if retry is None and not accounts:
                await interaction.followup.send(embed=embed, ephemeral=True)
                return
            view = AddReplyView(
                self, user_id, retry=retry, accounts=accounts, after=after, locale=locale_of(interaction)
            )
            view.message = await interaction.followup.send(embed=embed, view=view, ephemeral=True, wait=True)

        try:
            is_manager = await self._access.can_manage(interaction)
            # The new accounts point at the member's row in ``users``.
            await self._tracking_service.track_user(
                session=None,
                user_id=user_id,
                username=interaction.user.name,
                discriminator=interaction.user.discriminator,
                display_name=interaction.user.display_name,
            )
            enrollment = await add_players_by_id(
                player_ids,
                registry=self._player_registry_service,
                player_info_service=self._player_info_service,
                user_id=user_id,
                guild_id=guild_id,
                is_manager=is_manager,
                max_self_registered=self._max_self_registered,
            )
            if enrollment.empty:
                await reply(
                    problem_embed(
                        tr(interaction, "No Governor ID entered", "Не введено ID правителя"),
                        tr(
                            interaction,
                            "Type one or more Governor IDs separated by commas, for example `123456, 654321`.",
                            "Введіть один або кілька ID правителя через кому, наприклад `123456, 654321`.",
                        ),
                    ),
                    retry="",
                )
                return
            listed = await self._listed_accounts(enrollment, user_id, guild_id)
            catching_up = bool(enrollment.added) and await self._catch_up_new_accounts() > 0
            if len(listed) == 1 and enrollment.is_only(listed[0].player_id):
                embed = await self._listed_account_embed(listed[0], user_id, is_manager=is_manager, locale=interaction)
            else:
                embed = self._build_add_player_embed(
                    enrollment, listed=listed, catching_up=catching_up, is_manager=is_manager, locale=interaction
                )
            wrong = [*enrollment.not_found, *enrollment.invalid, *enrollment.unchecked]
            if not enrollment.over_limit and not enrollment.over_server_limit:
                # There may be room for those over the number one form takes.
                wrong += enrollment.ignored
            await reply(
                embed,
                # Without spaces: what came from the form fits it again.
                retry=",".join(wrong) or None,
                accounts=after is None and bool(
                    enrollment.added or listed or (enrollment.over_limit and not enrollment.self_registration_off)
                ),
            )
            logger.info(
                "User %s added %s players to the gift-code list from guild %s", user_id, len(enrollment.added), guild_id,
            )
        except Exception as e:
            logger.error("Error adding players %s: %s", player_ids, e, exc_info=True)
            await reply(
                failure_embed(
                    tr(interaction, "Could not add the accounts", "Не вдалося додати акаунти"),
                    tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
                ),
                retry=player_ids,
            )
            return
        if after is not None:
            try:
                await after()
            except Exception:
                logger.warning("Could not redraw the accounts of user %s", user_id, exc_info=True)

    async def _listed_accounts(self, enrollment: Enrollment, user_id: int, guild_id: int) -> list[Any]:
        """The accounts among the typed IDs that were on the list and that this person may see:
        this server's and their own. From now on "My accounts" shows the others' to them too.
        """
        if not enrollment.already:
            return []
        entries = await self._player_registry_service.get_entries(enrollment.already)
        listed = [
            entry for player_id in enrollment.already
            if (entry := entries.get(player_id)) is not None
            and (entry.added_in_guild_id == guild_id or entry.added_by_user_id == user_id)
        ]
        others = [str(entry.player_id) for entry in listed if entry.added_by_user_id != user_id]
        # Somebody who pastes a whole alliance is checking a list, not looking for their own account.
        if 0 < len(others) <= self.MY_ACCOUNTS_VIEWED:
            try:
                await self._player_registry_service.remember_viewer(user_id, others, keep=self.MY_ACCOUNTS_VIEWED)
            except Exception:
                logger.warning("Could not remember the accounts user %s asked about", user_id, exc_info=True)
        return listed

    async def _game_refuses(self, entry: Any) -> bool:
        """Whether the game keeps refusing this account, as ``/giftadmin roster`` tells the managers."""
        try:
            report = await self._redemption.build_roster_health([entry], code_limit=self.ROSTER_HEALTH_CODES)
        except Exception:
            logger.warning("Could not check whether the game refuses account %s", entry.player_id, exc_info=True)
            return False
        return bool(report.failing_players)

    async def _listed_account_embed(
        self, entry: Any, user_id: int, *, is_manager: bool = False, locale=None
    ) -> discord.Embed:
        """The answer to one ID that is on the list already: whether its codes are on, and its results."""
        own = entry.added_by_user_id == user_id
        name = discord.utils.escape_markdown(str(entry.player_name or entry.player_id)[:60])
        color = EmbedColors.WARNING
        if not entry.enabled:
            title = tr(locale, f"Codes are off for {name}", f"Для {name} коди вимкнено")
            if own:
                text = tr(
                    locale, "You can switch them on in **My accounts**.",
                    "Увімкнути їх можна в розділі **Мої акаунти**.",
                )
            elif is_manager:
                text = tr(
                    locale,
                    f"Find the player in {mention('giftadmin roster')} to switch them on.",
                    f"Щоб увімкнути їх, знайдіть гравця в {mention('giftadmin roster')}.",
                )
            else:
                text = tr(
                    locale, "Ask a server manager to switch them on.", "Попросіть менеджера сервера їх увімкнути."
                )
        elif is_public_account(entry) and await self._public_codes_paused([entry]):
            title = tr(locale, f"Codes are paused for {name}", f"Для {name} коди призупинено")
            text = tr(locale, "The bot owners paused them.", "Їх призупинили власники бота.")
        elif await self._game_refuses(entry):
            title = tr(locale, f"The game refuses {name}", f"Гра відмовляє акаунту {name}")
            text = (
                tr(
                    locale,
                    "Check the Governor ID in the game. If it is wrong, remove this account and add the right one.",
                    "Перевірте ID правителя в грі. Якщо він неправильний, вилучіть цей акаунт і додайте правильний.",
                )
                if own else tr(
                    locale, "Ask a server manager to check this account.",
                    "Попросіть менеджера сервера перевірити цей акаунт.",
                )
            )
        else:
            title = tr(
                locale, f"{name} already gets gift codes", f"{name} уже отримує подарункові коди"
            )
            text = (
                tr(
                    locale,
                    "You have already added this account, so the codes come automatically.",
                    "Ви вже додали цей акаунт, тож коди надходять самі.",
                )
                if own else tr(
                    locale,
                    "This account is on this server's list, so the codes come automatically.",
                    "Цей акаунт уже є на сервері, тож коди надходять самі.",
                )
            )
            color = EmbedColors.SUCCESS
        results: list[str] = []
        try:
            _, by_account = await self._account_results([entry], locale=locale)
            results = by_account[str(entry.player_id)]
        except Exception:
            logger.warning("Could not read the results of account %s", entry.player_id, exc_info=True)
        return discord.Embed(title=title, description="\n".join([text, *results]), color=color)

    def _build_add_player_embed(
        self,
        enrollment: Enrollment,
        *,
        listed: list[Any] | None = None,
        catching_up: bool = False,
        is_manager: bool = False,
        locale=None,
    ) -> discord.Embed:
        """What became of the IDs someone added, in their language (``locale``).

        The text is about the accounts that were added; a field for each other group says
        what to do about it. With nothing added and one such group, it is the message itself.
        """
        added, listed = enrollment.added, listed or []
        groups = self._add_player_groups(enrollment, listed, locale)
        if not added and len(groups) == 1:
            title, value, color = groups[0]
            return discord.Embed(title=title, description=value, color=color)
        title, text = "", []
        if added:
            name = enrollment.names.get(added[0])
            if len(added) == 1 and name:
                name = discord.utils.escape_markdown(str(name)[:60])
                title = tr(locale, f"Added {name}", f"Додано {name}")
                text.append(tr(locale, f"Governor ID `{added[0]}`", f"ID правителя `{added[0]}`"))
            else:
                count = tr_count(locale, len(added), ("account", "accounts"), ("акаунт", "акаунти", "акаунтів"))
                title = tr(locale, f"Added {count}", f"Додано {count}")
                text.append(
                    bounded_join(
                        [_player_label(value, enrollment.names.get(value)) for value in added],
                        limit=EMBED_LIST_LIMIT, locale=locale,
                    )
                    + "\n"
                )
            text.append(
                tr(
                    locale,
                    "The codes active now arrive in a few minutes, new ones as soon as they come out.",
                    "Чинні коди дійдуть за кілька хвилин, а нові бот активує сам, щойно вони з'являться.",
                )
                if catching_up else tr(
                    locale,
                    "The bot redeems new gift codes for you by itself.",
                    "Нові подарункові коди бот активуватиме сам.",
                )
            )
            if is_manager:
                text.append(
                    tr(
                        locale,
                        f"Everyone's accounts in this server: {mention('giftadmin roster')}.",
                        f"Усі акаунти цього сервера: {mention('giftadmin roster')}.",
                    )
                )
        # Blue groups are accounts that are on a list already.
        if any(group_color != EmbedColors.INFO for *_, group_color in groups):
            color = EmbedColors.WARNING
            title = title or tr(locale, "No account was added", "Жодного акаунта не додано")
        else:
            color = EmbedColors.SUCCESS if added else EmbedColors.INFO
            title = title or tr(locale, "Nothing new to add", "Додавати нічого")
        limit = enrollment.max_owned
        if added and not enrollment.over_limit and enrollment.owned_after is not None and limit is not None:
            left = max(0, limit - enrollment.owned_after)
            text.append(
                tr(locale, f"You can add {left} more.", f"Можна додати ще {left}.") if left
                else tr(
                    locale,
                    f"Your limit is {plural(limit, 'account')}, so this was the last one.",
                    f"Ваш ліміт: {plural_uk(limit, 'акаунт', 'акаунти', 'акаунтів')}, більше додати не можна.",
                )
            )
        embed = discord.Embed(title=title, description="\n".join(text) or None, color=color)
        for name, value, _ in groups:
            embed.add_field(name=name, value=value, inline=False)
        return embed

    @staticmethod
    def _elsewhere(enrollment: Enrollment, listed: list[Any]) -> list[str]:
        """The IDs on a list this person may not see: another server's, or no server's."""
        seen = {str(entry.player_id) for entry in listed}
        return [player_id for player_id in enrollment.already if player_id not in seen]

    def _add_player_groups(
        self, enrollment: Enrollment, listed: list[Any], locale=None
    ) -> list[tuple[str, str, discord.Color]]:
        """The IDs that were not added, by the reason: what happened, the IDs with what to do, a colour."""
        groups: list[tuple[str, str, discord.Color]] = []

        def add(
            ids: list[str], one: tuple[str, str], many: tuple[str, str], hint: str = "",
            color: discord.Color = EmbedColors.WARNING,
        ) -> None:
            if not ids:
                return
            items = bounded_join(
                [f"`{value[:40].replace('`', '')}`" for value in ids],
                separator=", ", limit=EMBED_LIST_LIMIT, locale=locale,
            )
            title = tr(locale, *(one if len(ids) == 1 else many))
            groups.append((title, f"{items}\n{hint}" if hint else items, color))

        if listed:
            lines = [
                _player_label(entry.player_id, entry.player_name)
                + ("" if entry.enabled else tr(locale, ", codes are off", ", коди вимкнено"))
                for entry in listed
            ]
            groups.append(
                (
                    tr(locale, "Already added", "Уже додано"),
                    bounded_join(lines, limit=EMBED_LIST_LIMIT, locale=locale),
                    EmbedColors.INFO,
                )
            )
        elsewhere = self._elsewhere(enrollment, listed)
        add(
            elsewhere,
            ("This account is already added somewhere else", "Цей акаунт уже додано деінде"),
            ("These accounts are already added somewhere else", "Ці акаунти вже додано деінде"),
            tr(
                locale,
                "It gets gift codes if they are switched on there. Whoever added it can check that in **My accounts**.",
                "Він отримує коди, якщо їх там увімкнено. Перевірити це може той, хто його додав, у розділі "
                "**Мої акаунти**.",
            )
            if len(elsewhere) == 1 else tr(
                locale,
                "They get gift codes if they are switched on there. Whoever added them can check that in "
                "**My accounts**.",
                "Вони отримують коди, якщо їх там увімкнено. Перевірити це може той, хто їх додав, у розділі "
                "**Мої акаунти**.",
            ),
            EmbedColors.INFO,
        )
        if enrollment.self_registration_off:
            title = ("Members cannot add accounts in this bot", "У цьому боті учасники не додають акаунти самі")
            hint = tr(
                locale,
                "Ask a server manager to add your Governor ID.",
                "Попросіть менеджера сервера додати ваш ID правителя.",
            )
        else:
            title, limit = ("Over your limit", "Понад ваш ліміт"), enrollment.max_owned or 0
            hint = tr(
                locale,
                f"You can add up to {plural(limit, 'account')}. Remove one first, or ask a server manager.",
                f"Можна додати до {plural_uk(limit, 'акаунта', 'акаунтів', 'акаунтів')}. Спершу вилучіть "
                "один або зверніться до менеджера сервера.",
            )
        add(enrollment.over_limit, title, title, hint)
        title = ("The server's limit is reached", "Ліміт сервера вичерпано")
        add(enrollment.over_server_limit, title, title, self._server_limit_hint(locale))
        add(
            enrollment.not_found,
            ("No player has this ID", "Гравця з таким ID немає"),
            ("No player has these IDs", "Гравців із такими ID немає"),
        )
        title = ("The player search does not answer", "Пошук гравців не відповідає")
        add(
            enrollment.unchecked, title, title,
            tr(locale, "Try again in a minute.", "Спробуйте ще раз за хвилину."), EmbedColors.ERROR,
        )
        add(
            enrollment.invalid,
            ("This is not a Governor ID", "Це не ID правителя"),
            ("These are not Governor IDs", "Це не ID правителя"),
            tr(locale, "An ID has digits only.", "ID складається лише з цифр."),
        )
        title = ("Too many IDs at once", "Забагато ID за раз")
        add(
            enrollment.ignored, title, title,
            tr(
                locale,
                f"Add up to {MAX_IDS_PER_ADDPLAYER} IDs at a time.",
                f"Додавайте щонайбільше {MAX_IDS_PER_ADDPLAYER} ID за раз.",
            ),
        )
        return groups

    # ------------------------------------------------------ remove an account

    REMOVE_DENIED = (
        "You can only remove accounts you added. Managers of a server can also remove the accounts "
        "added in that server."
    )
    REMOVE_DENIED_UK = (
        "Вилучати можна лише акаунти, які ви додали. Менеджери сервера також можуть вилучати акаунти, "
        "додані на цьому сервері."
    )
    TOGGLE_DENIED = (
        "You can only switch codes on or off for accounts you added. Managers of a server can also "
        "switch the accounts added in that server."
    )
    TOGGLE_DENIED_UK = (
        "Вмикати й вимикати коди можна лише для акаунтів, які ви додали. Менеджери сервера також можуть "
        "перемикати акаунти, додані на цьому сервері."
    )

    def _remove_denied(self, interaction: discord.Interaction) -> str:
        return tr(interaction, self.REMOVE_DENIED, self.REMOVE_DENIED_UK)

    def _toggle_denied(self, interaction: discord.Interaction) -> str:
        return tr(interaction, self.TOGGLE_DENIED, self.TOGGLE_DENIED_UK)

    async def _request_remove(self, interaction: discord.Interaction, entry: Any, *, on_removed=None) -> None:
        """Ask privately before an account is taken off the list (from "My accounts" or the roster).

        ``on_removed`` is awaited once the account is gone, so the panel that asked redraws.
        """
        if not await self._may_manage_entry(interaction, entry):
            await send_denied(interaction, self._remove_denied(interaction))
            return
        view = RemovePlayerConfirmView(self, interaction.user.id, entry, on_removed, locale=locale_of(interaction))
        label = _player_label(entry.player_id, entry.player_name)
        await interaction.response.send_message(
            embed=self._build_status_embed(
                title=tr(interaction, "Remove this account?", "Вилучити цей акаунт?"),
                description=tr(
                    interaction,
                    f"{label} will get no more gift codes. You can add it again later.",
                    f"{label} більше не отримуватиме подарункових кодів. Згодом його можна додати знову.",
                ),
                color=EmbedColors.WARNING,
            ),
            view=view,
            ephemeral=True,
        )
        try:
            view.message = await interaction.original_response()
        except discord.HTTPException:
            logger.debug("Could not load the remove confirmation message", exc_info=True)

    async def _confirm_remove_player(self, interaction: discord.Interaction, view: RemovePlayerConfirmView) -> None:
        entry = view.entry
        if not await self._may_manage_entry(interaction, entry):
            await send_denied(interaction, self._remove_denied(interaction))
            return
        view.stop()
        # Acknowledge before the database write (Discord's 3-second deadline).
        await interaction.response.defer()
        # The account as it is now: it may have been moved to another server meanwhile.
        current = await self._player_registry_service.get_entry(entry.player_id)
        if current is not None and not await self._may_manage_entry(interaction, current):
            await send_denied(interaction, self._remove_denied(interaction))
            return
        outcome = await self._player_registry_service.remove_player(entry.player_id)
        label = _player_label(entry.player_id, entry.player_name)
        if not outcome.removed:
            embed = self._build_status_embed(
                title=tr(interaction, "Already removed", "Уже вилучено"),
                description=tr(
                    interaction,
                    f"Somebody removed {label} before you.",
                    f"Хтось вилучив {label} раніше за вас.",
                ),
                color=EmbedColors.INFO,
            )
        else:
            embed = self._build_status_embed(
                title=tr(interaction, "Account removed", "Акаунт вилучено"),
                description=tr(
                    interaction,
                    f"{label} gets no more gift codes.",
                    f"{label} більше не отримує подарункових кодів.",
                ),
                color=EmbedColors.SUCCESS,
            )
            logger.info("Player %s removed from the gift-code list by %s", entry.player_id, interaction.user.id)
        await interaction.edit_original_response(embed=embed, view=None)
        if view.on_removed is not None:
            try:
                await view.on_removed()
            except Exception:
                logger.warning("Could not redraw the panel after removing %s", entry.player_id, exc_info=True)

    # ------------------------------------------------------ /giftadmin roster

    async def _handle_list_players_slash(self, interaction: discord.Interaction, kingdom: int | None = None):
        """Managers: the accounts added in this server (operators: also every account of a kingdom)."""
        guild_id = interaction_guild_id(interaction)
        if guild_id is None:
            command = mention("giftadmin roster")
            await send_denied(
                interaction,
                tr(
                    interaction,
                    f"Use {command} in a server: it shows the accounts added in that server.",
                    f"Скористайтеся {command} на сервері: там акаунти, додані на ньому.",
                ),
            )
            return
        if not await self._access.require_manager(
            interaction, action="manage the server's accounts", action_uk="керувати акаунтами сервера"
        ):
            return
        if kingdom is not None and not self._access.is_super_admin(interaction.user.id):
            await send_denied(
                interaction,
                tr(
                    interaction,
                    "Only the bot owners can open a kingdom's accounts. Leave `kingdom` empty for this server's accounts.",
                    "Акаунти королівства відкривають лише власники бота. Залиште `kingdom` порожнім, щоб побачити акаунти сервера.",
                ),
            )
            return
        await interaction.response.defer(thinking=True, ephemeral=True)

        try:
            # An operator's ``kingdom`` opens that kingdom's accounts, whichever server they belong to.
            view = RosterView(
                self,
                interaction.user.id,
                guild_id=None if kingdom is not None else guild_id,
                kingdom=kingdom_key(kingdom),
                locale=locale_of(interaction),
            )
            await view.load()
            if not view.roster:
                await interaction.followup.send(
                    embed=self._build_status_embed(
                        title=(
                            tr(
                                interaction,
                                f"No accounts of kingdom {view.kingdom} yet",
                                f"Акаунтів королівства {view.kingdom} ще немає",
                            )
                            if view.guild_id is None
                            else tr(interaction, "No accounts in this server yet", "На цьому сервері ще немає акаунтів")
                        ),
                        description=tr(
                            interaction,
                            f"Add Governor IDs with **Add my ID** in {mention('gift')}, or a whole alliance with "
                            f"{mention('giftadmin import')}.",
                            f"Додайте ID правителя кнопкою **Додати свій ID** у {mention('gift')} або цілий альянс через "
                            f"{mention('giftadmin import')}.",
                        ),
                        color=EmbedColors.INFO,
                    ),
                    ephemeral=True,
                )
                return
            view.message = await interaction.followup.send(view=view.build(), ephemeral=True, wait=True)

        except Exception as e:
            logger.error(f"Error listing players: {e}", exc_info=True)
            await interaction.followup.send(
                embed=failure_embed(
                    tr(interaction, "Could not load the accounts", "Не вдалося завантажити акаунти"),
                    tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
                ),
                ephemeral=True,
            )

    async def _toggle_roster_entry(self, interaction: discord.Interaction, view: RosterView, entry: Any) -> None:
        """Switch codes on or off for an account of the open list: the server's managers, or whoever added it."""
        # Checked on every click, not from the open panel: the member's role may have
        # changed, or the account moved to another server, since the list was opened.
        if not await self._may_manage_entry(interaction, entry):
            await send_denied(interaction, self._toggle_denied(interaction))
            return

        # Acknowledge before the database write. A write slower than Discord's 3-second
        # deadline used to fail the click while the change was saved; the button kept
        # its old label, so clicking it again silently undid the change.
        await interaction.response.defer()
        new_state = not entry.enabled
        entry_on_list = await self._player_registry_service.get_entry(entry.player_id)
        if entry_on_list is None:
            await self._say_account_is_gone(interaction, entry)
            await view.reload()
            return
        # The account as it is now: it may have been moved to another server meanwhile.
        if not await self._may_manage_entry(interaction, entry_on_list):
            await send_denied(interaction, self._toggle_denied(interaction))
            return
        await self._player_registry_service.set_players_enabled([entry.player_id], new_state)
        entry.enabled = new_state
        if new_state:
            # An account switched back on gets the codes that are active right now.
            await self._catch_up_new_accounts()
        await view.redraw(interaction)

    async def _say_account_is_gone(self, interaction: discord.Interaction, entry: Any) -> None:
        label = _player_label(entry.player_id, entry.player_name)
        await interaction.followup.send(
            embed=problem_embed(
                tr(interaction, "This account is no longer here", "Цього акаунта тут уже немає"),
                tr(
                    interaction,
                    f"Somebody removed {label}.",
                    f"Хтось вилучив {label}.",
                ),
            ),
            ephemeral=True,
        )

    async def _ask_switch_off(self, interaction: discord.Interaction, roster: RosterView) -> None:
        """Ask privately before the codes of every account the game refuses are switched off."""
        if not await self._may_switch_off(interaction):
            return
        if not roster.refused:
            # They were switched off one by one since this button was drawn.
            await roster.redraw(interaction)
            return
        view = SwitchOffConfirmView(self, roster, locale=locale_of(interaction))
        names = bounded_join(
            [_player_label(player.player_id, player.player_name) for player in roster.refused],
            limit=1500, locale=interaction,
        )
        count = len(view.player_ids)
        await interaction.response.send_message(
            embed=self._build_status_embed(
                title=tr(
                    interaction,
                    f"Switch codes off for {plural(count, 'account')}?",
                    f"Вимкнути коди для {plural_uk(count, 'акаунта', 'акаунтів', 'акаунтів')}?",
                ),
                description=names + "\n\n" + tr(
                    interaction,
                    "Nobody is removed, and you can switch the codes on again at any time.",
                    "Нікого не буде вилучено, і коди можна будь-коли ввімкнути знову.",
                ),
                color=EmbedColors.WARNING,
            ),
            view=view,
            ephemeral=True,
        )
        try:
            view.message = await interaction.original_response()
        except discord.HTTPException:
            logger.debug("Could not load the switch-off question", exc_info=True)

    async def _may_switch_off(self, interaction: discord.Interaction) -> bool:
        return await self._access.require_manager(
            interaction, action="switch codes off", action_uk="вимикати коди"
        )

    async def _switch_off_refused(self, interaction: discord.Interaction, view: SwitchOffConfirmView) -> None:
        if not await self._may_switch_off(interaction):
            return
        view.stop()
        # Acknowledge before the database reads and the write (Discord's 3-second deadline).
        await interaction.response.defer()
        # The accounts as they are now, and only those this manager may still manage.
        entries = await self._player_registry_service.get_entries(view.player_ids)
        allowed = [
            player_id for player_id, entry in entries.items()
            if entry.enabled and await self._may_manage_entry(interaction, entry)
        ]
        changed = await self._player_registry_service.set_players_enabled(allowed, False) if allowed else 0
        if changed:
            embed = self._build_status_embed(
                title=tr(
                    interaction,
                    f"Codes are off for {plural(changed, 'account')}",
                    f"Коди вимкнено для {plural_uk(changed, 'акаунта', 'акаунтів', 'акаунтів')}",
                ),
                description=tr(
                    interaction,
                    "Usually the Governor ID is wrong or the player moved to another kingdom.",
                    "Зазвичай ID правителя неправильний або гравець перейшов до іншого королівства.",
                ),
                color=EmbedColors.SUCCESS,
            )
        else:
            embed = self._build_status_embed(
                title=tr(interaction, "Nothing changed", "Нічого не змінено"),
                description=tr(
                    interaction,
                    "The codes of these accounts are off already, or the accounts are no longer here.",
                    "Для цих акаунтів коди вже вимкнено, або акаунтів тут уже немає.",
                ),
                color=EmbedColors.INFO,
            )
        await interaction.edit_original_response(embed=embed, view=None)
        try:
            await view.roster.reload()
        except Exception:
            logger.warning("Could not redraw the server's accounts after switching codes off", exc_info=True)
