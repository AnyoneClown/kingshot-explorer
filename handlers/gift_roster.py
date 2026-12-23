"""Gift codes: the list of accounts. Adding accounts by Governor ID, the server roster
for managers (``/giftadmin roster``), removing, pausing and roster health.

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

from handlers.i18n import locale_of, plural, plural_uk, tr, tr_count
from handlers.permissions import interaction_guild_id, send_denied
from handlers.ui import EmbedColors, OwnedView, build_status_embed, send_ui_error, site_button
from services.gift_redemption_service import RosterHealthReport
from services.player_enrollment_service import Enrollment, add_players_by_id
from services.player_registry_service import kingdom_key
from services.server_roles import may_manage_account
from handlers.gift_common import (
    EMBED_FIELD_LIMIT,
    EMBED_LIST_LIMIT,
    MAX_IDS_PER_ADDPLAYER,
    _player_label,
    bounded_join,
)

if TYPE_CHECKING:
    from handlers.gift_code_handler import GiftCodeHandler

logger = logging.getLogger(__name__)


class PlayerSearchModal(discord.ui.Modal, title="Find a player"):
    def __init__(self, view: "PlayerListPaginationView"):
        super().__init__(timeout=180, title=tr(view.locale, "Find a player", "Знайти гравця"))
        self.player_view = view
        self.query = discord.ui.TextInput(required=False, max_length=100, default=view.query)
        self.add_item(
            discord.ui.Label(
                text=tr(view.locale, "Player name or ID (empty shows everyone)", "Ім'я або ID (порожнє поле показує всіх)"),
                component=self.query,
            )
        )

    async def on_submit(self, interaction: discord.Interaction):
        view = self.player_view
        if not await view.interaction_check(interaction):
            return
        if view.is_finished():
            await interaction.response.send_message(
                tr(
                    interaction,
                    "This player list has expired. Run /giftadmin roster again.",
                    "Цей список застарів. Запустіть /giftadmin roster ще раз.",
                ),
                ephemeral=True,
            )
            return
        view.query = str(self.query).strip()
        view.current_page = 0
        view.refresh()
        await interaction.response.edit_message(embed=view.build_embed(), view=view)

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        await send_ui_error(interaction, error)


class PlayerListPaginationView(OwnedView):
    """Search, filter and manage a server's gift-code roster in one message (managers)."""

    PAGE_SIZE = 10

    def __init__(
        self,
        handler: "GiftCodeHandler",
        players: list[Any],
        author_id: int,
        *,
        kingdom: str | None = None,
        guild_id: int | None = None,
        is_operator: bool = False,
        server_count: int | None = None,
        server_limit: int | None = None,
        locale=None,
    ):
        super().__init__(author_id)
        self.handler = handler
        # The manager's Discord language: the roster is private to them.
        self.locale = locale
        self.player_select.placeholder = tr(locale, "Select a player", "Оберіть гравця")
        self.status_select.placeholder = tr(locale, "Codes on or off", "Коди увімкнено чи вимкнено")
        for option, (en, uk) in zip(
            self.status_select.options,
            (("All players", "Усі гравці"), ("Codes on", "Коди увімк."), ("Codes off", "Коди вимк.")),
        ):
            option.label = tr(locale, en, uk)
        self.prev_button.label = tr(locale, "Previous", "Назад")
        self.next_button.label = tr(locale, "Next", "Далі")
        self.search_button.label = tr(locale, "Search", "Пошук")
        self.remove_button.label = tr(locale, "Remove", "Вилучити")
        self.health_button.label = tr(locale, "Roster health", "Стан списку")
        self.roster = list(players)
        # The server whose accounts are listed; None when an operator opened every
        # account of ``kingdom`` instead.
        self.guild_id = guild_id
        self.kingdom = kingdom
        self.is_operator = is_operator
        self.server_count = server_count
        self.server_limit = server_limit
        self.query = ""
        self.status = "all"
        self.current_page = 0
        self.selected_index = 0
        self.selected_player = None
        if guild_id is not None:
            # The site's table shows every account at once and switches many together.
            table = site_button(tr(locale, "Table on the site", "Таблиця на сайті"), f"/s/{guild_id}/players")
            table.row = self.health_button.row
            self.add_item(table)
        self.refresh()

    @property
    def players(self) -> list[Any]:
        return self.roster

    def page_entries(self) -> list[Any]:
        start = self.current_page * self.PAGE_SIZE
        return self.filtered_players[start : start + self.PAGE_SIZE]

    def refresh(self, *, keep_selection: bool = False) -> None:
        query = self.query.casefold()
        self.filtered_players = [
            player for player in self.players
            if (self.status == "all" or bool(player.enabled) == (self.status == "enabled"))
            and (query in str(player.player_id).casefold()
                 or query in str(player.player_name or "").casefold())
        ]
        self.page_count = max(1, (len(self.filtered_players) + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
        self.current_page = min(max(0, self.current_page), self.page_count - 1)
        page = self.page_entries()
        if not keep_selection:
            self.selected_index = 0
        self.selected_index = min(self.selected_index, max(0, len(page) - 1))
        self.selected_player = page[self.selected_index] if page else None
        unnamed = tr(self.locale, "No name", "Без імені")
        self.player_select.options = [
            discord.SelectOption(
                label=f"{player.player_name or unnamed} · {player.player_id}"[:100],
                value=str(index), default=index == self.selected_index,
            ) for index, player in enumerate(page)
        ] or [discord.SelectOption(label=tr(self.locale, "No matching players", "Немає таких гравців"), value="none")]
        self.player_select.disabled = not page
        self.prev_button.disabled = self.current_page == 0
        self.next_button.disabled = self.current_page == self.page_count - 1
        for option in self.status_select.options:
            option.default = option.value == self.status
        self._refresh_actions()

    def manageable(self, entry: Any) -> bool:
        """Whether this manager may switch or remove ``entry`` (re-checked on every click)."""
        return (
            self.is_operator
            or getattr(entry, "added_by_user_id", None) == self.author_id
            or (self.guild_id is not None and getattr(entry, "added_in_guild_id", None) == self.guild_id)
        )

    def _refresh_actions(self) -> None:
        entry = self.selected_player
        self.remove_button.disabled = entry is None or not self.manageable(entry)
        if entry is None:
            self.toggle_button.label = tr(self.locale, "Switch codes on / off", "Увімкнути / вимкнути коди")
            self.toggle_button.style = discord.ButtonStyle.secondary
            self.toggle_button.disabled = True
        else:
            self.toggle_button.label = (
                tr(self.locale, "Switch codes off", "Вимкнути коди") if entry.enabled
                else tr(self.locale, "Switch codes on", "Увімкнути коди")
            )
            self.toggle_button.style = discord.ButtonStyle.secondary if entry.enabled else discord.ButtonStyle.success
            self.toggle_button.disabled = not self.manageable(entry)

    def build_embed(self) -> discord.Embed:
        locale = self.locale
        if self.guild_id is None:
            title = tr(
                locale,
                f"Gift-code accounts of kingdom {self.kingdom}, from every server",
                f"Акаунти королівства {self.kingdom} для подарункових кодів, з усіх серверів",
            )
        else:
            title = tr(locale, "This server's gift-code accounts", "Акаунти сервера для подарункових кодів")
        total = len(self.players)
        enabled = sum(bool(player.enabled) for player in self.players)
        head = [
            tr(
                locale,
                f"Accounts: {total}, codes are on for {enabled}.",
                f"Акаунтів: {total}, коди увімкнено для {enabled}.",
            )
        ]
        if self.server_limit is not None and self.server_count is not None:
            limit = tr(
                locale,
                f"Added by members: **{self.server_count} of {self.server_limit}**.",
                f"Додали учасники: **{self.server_count} з {self.server_limit}**.",
            )
            if self.server_count > self.server_limit:
                limit += tr(
                    locale, " Accounts over the limit get no codes.", " Акаунти понад ліміт не отримують кодів."
                )
            head.append(limit)
        if self.query or self.status != "all":
            filters = []
            if self.query:
                query = discord.utils.escape_markdown(self.query)
                filters.append(tr(locale, f"“{query}”", f"«{query}»"))
            if self.status != "all":
                filters.append(
                    tr(locale, "codes on", "коди увімк.") if self.status == "enabled"
                    else tr(locale, "codes off", "коди вимк.")
                )
            head.append(tr(locale, "Found: ", "Знайдено: ") + f"{len(self.filtered_players)} ({', '.join(filters)})")
        lines = self.handler._build_player_lines(self.page_entries(), locale)
        embed = discord.Embed(
            title=title, color=EmbedColors.INFO,
            description="\n".join(head) + "\n\n" + (
                "\n".join(lines) or tr(
                    locale,
                    "No players match. Search with an empty box or change the filter.",
                    "Таких гравців немає. Шукайте з порожнім полем або змініть фільтр.",
                )
            ),
        )
        if self.page_count > 1:
            page = self.current_page + 1
            embed.set_footer(
                text=tr(locale, f"Page {page} of {self.page_count}", f"Сторінка {page} з {self.page_count}")
            )
        return embed

    async def drop_player(self, player_id: str) -> None:
        """Take a removed account out of the open roster and redraw it."""
        self.roster = [player for player in self.roster if str(player.player_id) != str(player_id)]
        self.refresh()
        if self.message is None:
            return
        try:
            await self.message.edit(embed=self.build_embed(), view=self)
        except discord.HTTPException:
            logger.debug("Could not redraw the roster after a removal", exc_info=True)

    @discord.ui.select(placeholder="Select a player", row=0)
    async def player_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        index = int(select.values[0])
        self.selected_index = index
        self.selected_player = self.filtered_players[self.current_page * self.PAGE_SIZE + index]
        for option in select.options:
            option.default = option.value == select.values[0]
        self._refresh_actions()
        await interaction.response.edit_message(view=self)

    @discord.ui.select(placeholder="Codes on or off", row=1, options=[
        discord.SelectOption(label="All players", value="all"),
        discord.SelectOption(label="Codes on", value="enabled"),
        discord.SelectOption(label="Codes off", value="disabled"),
    ])
    async def status_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        self.status = select.values[0]
        self.current_page = 0
        self.refresh()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary, row=2)
    async def prev_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.current_page -= 1
        self.refresh()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary, row=2)
    async def next_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.current_page += 1
        self.refresh()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="Search", style=discord.ButtonStyle.secondary, row=2)
    async def search_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(PlayerSearchModal(self))

    @discord.ui.button(label="Switch codes on / off", style=discord.ButtonStyle.secondary, row=3)
    async def toggle_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handler._toggle_roster_entry(interaction, self)

    @discord.ui.button(label="Remove", style=discord.ButtonStyle.danger, row=3)
    async def remove_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        entry = self.selected_player
        if entry is None:
            await interaction.response.send_message(
                tr(interaction, "Select a player first.", "Спершу виберіть гравця."), ephemeral=True
            )
            return
        await self.handler._request_remove(
            interaction, entry, on_removed=lambda: self.drop_player(str(entry.player_id))
        )

    @discord.ui.button(label="Roster health", style=discord.ButtonStyle.secondary, row=3)
    async def health_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handler._send_roster_health(interaction, self)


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
        await interaction.response.edit_message(
            embed=build_status_embed(
                title=tr(interaction, "Nothing changed", "Нічого не змінено"),
                description=tr(
                    interaction,
                    f"{_player_label(self.entry.player_id, self.entry.player_name)} stays on the gift-code list.",
                    f"{_player_label(self.entry.player_id, self.entry.player_name)} лишається в списку подарункових кодів.",
                ),
                color=EmbedColors.INFO,
            ),
            view=None,
        )


class RosterHealthView(OwnedView):
    """Offers to switch codes off for players that keep failing as invalid accounts."""

    def __init__(self, handler: "GiftCodeHandler", author_id: int, failing: list[Any], locale=None):
        super().__init__(author_id)
        self.handler = handler
        self.failing = failing
        self.disable_button.label = tr(
            locale, f"Switch codes off for these ({len(failing)})", f"Вимкнути їм коди ({len(failing)})"
        )

    @discord.ui.button(label="Switch codes off for these", style=discord.ButtonStyle.danger)
    async def disable_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handler._disable_failing_players(interaction, self)


class OpenAccountsView(OwnedView):
    """The button under "Added …" that opens the member's own accounts."""

    def __init__(self, handler: "GiftCodeHandler", author_id: int, locale=None):
        super().__init__(author_id)
        self.handler = handler
        self.mine_button.label = tr(locale, "My accounts", "Мої акаунти")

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
            "A manager can make room in `/giftadmin roster`.",
            f"На сервері може бути {limit} акаунтів, доданих учасниками. "
            "Менеджер може звільнити місце в `/giftadmin roster`.",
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

    async def _handle_add_player_slash(
        self, interaction: discord.Interaction, player_ids: str, *, offer_accounts: bool = True
    ):
        """Add Governor IDs to this server's gift-code list, within the member's own limit.

        ``offer_accounts``: a button under the reply opens "My accounts", for whoever is not
        looking at them already.
        """
        guild_id = interaction_guild_id(interaction)
        if guild_id is None:
            await send_denied(interaction, tr(interaction, "Add Governor IDs in a server.", "Додавайте ID правителя на сервері."))
            return
        await interaction.response.defer(thinking=True, ephemeral=True)

        try:
            is_manager = await self._access.can_manage(interaction)
            if not is_manager and self._max_self_registered == 0:
                await send_denied(
                    interaction,
                    tr(
                        interaction,
                        "Members cannot add accounts themselves on this bot. Ask a server manager to add your Governor ID.",
                        "На цьому боті учасники не додають акаунти самі. Попросіть менеджера сервера додати ваш ID правителя.",
                    ),
                )
                return
            # The new accounts point at the member's row in ``users``.
            await self._tracking_service.track_user(
                session=None,
                user_id=interaction.user.id,
                username=interaction.user.name,
                discriminator=interaction.user.discriminator,
                display_name=interaction.user.display_name,
            )
            enrollment = await add_players_by_id(
                player_ids,
                registry=self._player_registry_service,
                player_info_service=self._player_info_service,
                user_id=interaction.user.id,
                guild_id=guild_id,
                is_manager=is_manager,
                max_self_registered=self._max_self_registered,
            )
            if enrollment.empty:
                await interaction.followup.send(
                    embed=self._build_status_embed(
                        title=tr(interaction, "No Governor ID entered", "Не введено ID правителя"),
                        description=tr(
                            interaction,
                            "Type one or more Governor IDs separated by commas, for example `123456, 654321`.",
                            "Введіть один або кілька ID правителя через кому, наприклад `123456, 654321`.",
                        ),
                        color=EmbedColors.ERROR,
                    ),
                    ephemeral=True,
                )
                return
            catching_up = bool(enrollment.added) and await self._catch_up_new_accounts() > 0
            reply: dict[str, Any] = {
                "embed": self._build_add_player_embed(
                    enrollment, catching_up=catching_up, is_manager=is_manager, locale=interaction
                ),
                "ephemeral": True,
            }
            view = None
            if offer_accounts and (enrollment.added or enrollment.over_limit):
                view = OpenAccountsView(self, interaction.user.id, locale=interaction)
                reply.update(view=view, wait=True)
            message = await interaction.followup.send(**reply)
            if view is not None:
                view.message = message
            logger.info(
                "User %s added %s players to the gift-code list from guild %s",
                interaction.user.id, len(enrollment.added), guild_id,
            )
        except Exception as e:
            logger.error("Error adding players %s: %s", player_ids, e, exc_info=True)
            await interaction.followup.send(
                embed=self._build_status_embed(
                    title=tr(interaction, "Could not add the accounts", "Не вдалося додати акаунти"),
                    description=tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
                    color=EmbedColors.ERROR,
                ),
                ephemeral=True,
            )

    def _build_add_player_embed(
        self, enrollment: Enrollment, *, catching_up: bool = False, is_manager: bool = False, locale=None
    ) -> discord.Embed:
        """What became of the IDs someone added, in their language (``locale``).

        The text is about the accounts that were added; a field for each other group says
        what to do about it.
        """
        added = enrollment.added
        problems = bool(
            enrollment.over_limit or enrollment.over_server_limit or enrollment.not_found
            or enrollment.unchecked or enrollment.invalid or enrollment.ignored
        )
        text: list[str] = []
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
                        "Everyone's accounts in this server: `/giftadmin roster`.",
                        "Усі акаунти цього сервера: `/giftadmin roster`.",
                    )
                )
            color = EmbedColors.WARNING if problems else EmbedColors.SUCCESS
        elif enrollment.already and not problems:
            title, color = tr(locale, "Nothing new to add", "Додавати нічого"), EmbedColors.INFO
        else:
            title, color = tr(locale, "No account was added", "Жодного акаунта не додано"), EmbedColors.ERROR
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
        embed = discord.Embed(title=title, description="\n".join(text), color=color)

        def add_list(name: str, values: list[str], hint: str = "") -> None:
            if not values:
                return
            items = bounded_join(
                [f"`{value[:40]}`" for value in values], separator=", ", limit=EMBED_LIST_LIMIT, locale=locale
            )
            embed.add_field(
                name=name if len(values) == 1 else f"{name} ({len(values)})",
                value=f"{items}\n{hint}" if hint else items,
                inline=False,
            )

        add_list(tr(locale, "Already on this server's list", "Уже в списку цього сервера"), enrollment.already_here)
        add_list(
            tr(locale, "Already on another list", "Уже в іншому списку"),
            enrollment.already_elsewhere,
            tr(
                locale,
                "Gift codes reach it already. It is managed where it was added."
                if len(enrollment.already_elsewhere) == 1
                else "Gift codes reach them already. They are managed where they were added.",
                "Коди вже надходять. Керувати можна там, де акаунт додали.",
            ),
        )
        add_list(
            tr(locale, "Over your limit", "Понад ваш ліміт"),
            enrollment.over_limit,
            tr(
                locale,
                f"You can add up to {plural(limit or 0, 'account')}. Remove one first, or ask a server manager.",
                f"Можна додати до {plural_uk(limit or 0, 'акаунта', 'акаунтів', 'акаунтів')}. Спершу вилучіть "
                "один або зверніться до менеджера сервера.",
            ),
        )
        add_list(
            tr(locale, "Over the server's limit", "Понад ліміт сервера"),
            enrollment.over_server_limit,
            self._server_limit_hint(locale),
        )
        add_list(
            tr(locale, "Not found", "Не знайдено"),
            enrollment.not_found,
            tr(locale, "Check the ID in the game and try again.", "Перевірте ID у грі й спробуйте ще раз."),
        )
        add_list(
            tr(locale, "Not checked", "Не перевірено"),
            enrollment.unchecked,
            tr(
                locale,
                "The player search does not answer right now. Try again in a few minutes.",
                "Пошук гравців зараз не відповідає. Спробуйте ще раз за кілька хвилин.",
            ),
        )
        add_list(
            tr(locale, "Not a Governor ID", "Це не ID правителя"),
            enrollment.invalid,
            tr(locale, "An ID has digits only.", "ID складається лише з цифр."),
        )
        add_list(
            tr(locale, "Left out", "Пропущено"),
            enrollment.ignored,
            tr(
                locale,
                f"Add up to {MAX_IDS_PER_ADDPLAYER} IDs at a time.",
                f"Додавайте щонайбільше {MAX_IDS_PER_ADDPLAYER} ID за раз.",
            ),
        )
        return embed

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
                    f"{label} is no longer on the gift-code list.",
                    f"{label} уже немає в списку подарункових кодів.",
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
            await send_denied(
                interaction,
                tr(
                    interaction,
                    "Use /giftadmin roster in a server: it lists the accounts added in that server.",
                    "Скористайтеся /giftadmin roster на сервері: там список акаунтів, доданих на ньому.",
                ),
            )
            return
        if not await self._access.require_manager(
            interaction, action="manage the gift-code roster", action_uk="керувати списком подарункових кодів"
        ):
            return
        is_operator = self._access.is_super_admin(interaction.user.id)
        if kingdom is not None and not is_operator:
            await send_denied(
                interaction,
                tr(
                    interaction,
                    "Only the bot owners can open a kingdom's accounts. Leave `kingdom` empty for this server's roster.",
                    "Акаунти королівства відкривають лише власники бота. Залиште `kingdom` порожнім, щоб побачити список сервера.",
                ),
            )
            return
        await interaction.response.defer(thinking=True, ephemeral=True)

        try:
            # An operator's ``kingdom`` opens that kingdom's accounts, whichever server they belong to.
            roster_guild = None if kingdom is not None else guild_id
            roster_kingdom = kingdom_key(kingdom)
            roster = await self._load_roster(roster_guild, roster_kingdom)
            if not roster:
                await interaction.followup.send(
                    embed=self._build_status_embed(
                        title=(
                            tr(
                                interaction,
                                f"No accounts of kingdom {roster_kingdom} yet",
                                f"Акаунтів королівства {roster_kingdom} ще немає",
                            )
                            if roster_guild is None
                            else tr(interaction, "No accounts in this server yet", "На цьому сервері ще немає акаунтів")
                        ),
                        description=tr(
                            interaction,
                            "Add Governor IDs with **Add my ID** in `/gift`, or a whole alliance with "
                            "`/giftadmin import`.",
                            "Додайте ID правителя кнопкою **Додати свій ID** у `/gift` або цілий альянс через "
                            "`/giftadmin import`.",
                        ),
                        color=EmbedColors.INFO,
                    ),
                    ephemeral=True,
                )
                return

            server_count = None
            server_limit = getattr(self._player_registry_service, "server_limit", None)
            if roster_guild is not None and server_limit is not None:
                server_count = await self._player_registry_service.count_server_accounts(roster_guild)
            view = PlayerListPaginationView(
                self,
                # Enabled accounts before disabled ones.
                sorted(roster, key=lambda player: not player.enabled),
                interaction.user.id,
                kingdom=roster_kingdom,
                guild_id=roster_guild,
                is_operator=is_operator,
                server_count=server_count,
                server_limit=server_limit,
                locale=locale_of(interaction),
            )
            view.message = await interaction.followup.send(embed=view.build_embed(), view=view, ephemeral=True, wait=True)

        except Exception as e:
            logger.error(f"Error listing players: {e}", exc_info=True)
            await interaction.followup.send(
                embed=self._build_status_embed(
                    title=tr(interaction, "Could not load the accounts", "Не вдалося завантажити акаунти"),
                    description=tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
                    color=EmbedColors.ERROR,
                ),
                ephemeral=True,
            )

    async def _load_roster(self, guild_id: int | None, kingdom: str | None) -> list[Any]:
        """A server's accounts, or (operators, ``guild_id`` None) every account of a kingdom."""
        if guild_id is not None:
            return await self._player_registry_service.list_guild_roster(guild_id)
        return await self._player_registry_service.list_kingdom_roster(kingdom)

    async def _toggle_roster_entry(self, interaction: discord.Interaction, view: PlayerListPaginationView) -> None:
        """Switch codes on or off for the selected account: the roster's managers, or whoever added it."""
        entry = view.selected_player
        if entry is None:
            await interaction.response.send_message(
                tr(interaction, "Select a player first.", "Спершу виберіть гравця."), ephemeral=True
            )
            return
        # Checked on every click, not from the open panel: the member's role may have
        # changed, or the account moved to another server, since the roster was opened.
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
            await interaction.followup.send(
                tr(
                    interaction,
                    "This account is no longer on the gift-code list. Run /giftadmin roster again.",
                    "Цього акаунта вже немає в списку подарункових кодів. Запустіть /giftadmin roster ще раз.",
                ),
                ephemeral=True,
            )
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
        view.refresh(keep_selection=True)
        await interaction.edit_original_response(embed=view.build_embed(), view=view)

    async def _send_roster_health(self, interaction: discord.Interaction, view: PlayerListPaginationView) -> None:
        if not await self._access.require_manager(
            interaction, action="view roster health", action_uk="переглянути стан списку"
        ):
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            roster = await self._load_roster(view.guild_id, view.kingdom)
            # The report offers to disable players: only those this manager may switch.
            roster = [player for player in roster if view.manageable(player)]
            report = await self._redemption.build_roster_health(roster, code_limit=self.ROSTER_HEALTH_CODES)
        except Exception:
            logger.exception("Could not build the roster health report of guild %s", view.guild_id)
            await interaction.followup.send(
                embed=self._build_status_embed(
                    title=tr(interaction, "Could not check the roster", "Не вдалося перевірити список"),
                    description=tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
                    color=EmbedColors.ERROR,
                ),
                ephemeral=True,
            )
            return
        kwargs: dict[str, Any] = {"embed": self._build_roster_health_embed(report, interaction), "ephemeral": True}
        health_view = None
        if report.failing_players:
            health_view = RosterHealthView(self, interaction.user.id, report.failing_players, locale=locale_of(interaction))
            kwargs.update(view=health_view, wait=True)
        message = await interaction.followup.send(**kwargs)
        if health_view is not None:
            health_view.message = message

    def _build_roster_health_embed(self, report: RosterHealthReport, locale=None) -> discord.Embed:
        if report.codes:
            enabled = report.enabled_players
            code_lines = [
                tr(
                    locale,
                    f"`{code.gift_code}`: **{code.reached} of {enabled}** have it",
                    f"`{code.gift_code}`: мають **{code.reached} з {enabled}**",
                )
                + (tr(locale, f", {code.failed} failed", f", відмов: {code.failed}") if code.failed else "")
                + (tr(locale, ", still running", ", ще триває") if code.pending else "")
                for code in report.codes
            ]
            description = tr(
                locale,
                "How many accounts with codes on have the latest codes.\n\n",
                "Скільки акаунтів з увімкненими кодами отримали останні коди.\n\n",
            ) + bounded_join(code_lines, limit=3000, locale=locale)
        else:
            description = tr(
                locale, "No codes yet. Look again after the next one.", "Кодів ще не було. Загляньте після наступного."
            )
        embed = discord.Embed(
            title=tr(locale, "Roster health", "Стан списку"), description=description, color=EmbedColors.INFO
        )
        if report.failing_players:
            lines = [
                _player_label(player.player_id, player.player_name)
                + ": "
                + tr_count(locale, player.failed_codes, ("code", "codes"), ("код", "коди", "кодів"))
                for player in report.failing_players
            ]
            embed.add_field(
                name=tr(locale, "The game keeps refusing these accounts", "Гра раз у раз відмовляє цим акаунтам"),
                value=bounded_join(lines, limit=EMBED_FIELD_LIMIT, locale=locale),
                inline=False,
            )
            embed.set_footer(
                text=tr(
                    locale,
                    "Usually the Governor ID is wrong or the player moved to another kingdom.",
                    "Зазвичай ID правителя неправильний або гравець перейшов до іншого королівства.",
                )
            )
        elif report.codes:
            embed.description += tr(
                locale, "\n\nNo account keeps failing.", "\n\nАкаунтів, яким гра раз у раз відмовляє, немає."
            )
        return embed

    async def _disable_failing_players(self, interaction: discord.Interaction, view: RosterHealthView) -> None:
        if not await self._access.require_manager(
            interaction, action="switch codes off", action_uk="вимикати коди"
        ):
            return
        # Acknowledge before the database reads and the write (Discord's 3-second deadline).
        await interaction.response.defer()
        # Disable only the accounts this manager may still manage.
        entries = await self._player_registry_service.get_entries([str(player.player_id) for player in view.failing])
        allowed = [
            player_id for player_id, entry in entries.items() if await self._may_manage_entry(interaction, entry)
        ]
        changed = await self._player_registry_service.set_players_enabled(allowed, False)
        view.disable_button.disabled = True
        view.stop()
        await interaction.edit_original_response(view=view)
        await interaction.followup.send(
            embed=self._build_status_embed(
                title=tr(
                    interaction,
                    f"Codes switched off for {plural(changed, 'account')}",
                    f"Коди вимкнено для {plural_uk(changed, 'акаунта', 'акаунтів', 'акаунтів')}",
                ),
                description=tr(
                    interaction,
                    "Nobody was removed from the list. You can switch the codes on again at any time.",
                    "Зі списку нікого не вилучено, коди можна будь-коли ввімкнути знову.",
                ),
                color=EmbedColors.SUCCESS,
            ),
            ephemeral=True,
        )
