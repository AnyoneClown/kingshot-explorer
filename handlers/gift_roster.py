"""Gift codes: the shared list of accounts. Adding accounts by Governor ID, the kingdom
roster for managers (``/giftadmin roster``), removing, pausing and roster health.

Part of ``GiftCodeHandler`` (see ``handlers.gift_code_handler``).
"""

import logging
import re
from typing import TYPE_CHECKING, Any, Dict, Optional, Sequence

import discord

from handlers.permissions import interaction_guild_id, send_denied
from handlers.ui import EmbedColors, OwnedView, build_status_embed, send_ui_error
from services.gift_redemption_service import (
    STATUS_INVALID_ID,
    STATUS_LABELS,
    RosterHealthReport,
)
from services.player_info_service import PlayerLookupUnavailable, uploaded_photo
from services.player_registry_service import RegistrationOutcome, kingdom_key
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
    query = discord.ui.TextInput(label="Player name or ID (empty shows everyone)", required=False, max_length=100)

    def __init__(self, view: "PlayerListPaginationView"):
        super().__init__(timeout=180)
        self.player_view = view
        self.query.default = view.query

    async def on_submit(self, interaction: discord.Interaction):
        view = self.player_view
        if not await view.interaction_check(interaction):
            return
        if view.is_finished():
            await interaction.response.send_message(
                "This player list has expired. Run /giftadmin roster again.", ephemeral=True
            )
            return
        view.query = str(self.query).strip()
        view.current_page = 0
        view.refresh()
        await interaction.response.edit_message(embed=view.build_embed(), view=view)

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        await send_ui_error(interaction, error)


class PlayerListPaginationView(OwnedView):
    """Search, filter and manage a kingdom's gift-code roster in one message (managers)."""

    PAGE_SIZE = 10

    def __init__(
        self,
        handler: "GiftCodeHandler",
        players: list[Any],
        author_id: int,
        *,
        kingdom: str | None = None,
    ):
        super().__init__(author_id)
        self.handler = handler
        self.roster = list(players)
        # The kingdom whose accounts are listed, whoever added them.
        self.kingdom = kingdom
        self.query = ""
        self.status = "all"
        self.current_page = 0
        self.selected_index = 0
        self.selected_player = None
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
        self.player_select.options = [
            discord.SelectOption(
                label=f"{player.player_name or 'Unnamed player'} · {player.player_id}"[:100],
                value=str(index), default=index == self.selected_index,
            ) for index, player in enumerate(page)
        ] or [discord.SelectOption(label="No matching players", value="none")]
        self.player_select.disabled = not page
        self.prev_button.disabled = self.current_page == 0
        self.next_button.disabled = self.current_page == self.page_count - 1
        for option in self.status_select.options:
            option.default = option.value == self.status
        self._refresh_actions()

    def _refresh_actions(self) -> None:
        entry = self.selected_player
        self.remove_button.disabled = entry is None
        if entry is None:
            self.toggle_button.label = "Enable / Disable"
            self.toggle_button.style = discord.ButtonStyle.secondary
            self.toggle_button.disabled = True
        else:
            self.toggle_button.label = "Disable" if entry.enabled else "Enable"
            self.toggle_button.style = discord.ButtonStyle.secondary if entry.enabled else discord.ButtonStyle.success
            self.toggle_button.disabled = False

    def build_embed(self) -> discord.Embed:
        source = self.players
        enabled = sum(bool(player.enabled) for player in source)
        lines = self.handler._build_player_lines(self.page_entries())
        title = f"📋 Kingdom {self.kingdom} Gift-Code Roster" if self.kingdom else "📋 Gift-Code Roster"
        description = (
            f"**{len(self.filtered_players)} matches** · {len(source)} total · "
            f"{enabled} enabled · {len(source) - enabled} disabled\n"
            "Every account of this kingdom on the gift-code list, whoever added it."
        )
        description += f"\nFilter: **{self.status.title()}**"
        if self.query:
            description += f" · Search: {discord.utils.escape_markdown(self.query)}"
        embed = discord.Embed(
            title=title, color=EmbedColors.INFO,
            description=description + "\n\n" + (
                "\n".join(lines) or "No players match. Search with an empty box or change the filter."
            ),
        )
        embed.set_footer(
            text=f"Page {self.current_page + 1}/{self.page_count} · Select a player, then Enable/Disable or Remove"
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

    @discord.ui.select(placeholder="Redemption status", row=1, options=[
        discord.SelectOption(label="All players", value="all"),
        discord.SelectOption(label="Enabled", value="enabled"),
        discord.SelectOption(label="Disabled", value="disabled"),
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

    @discord.ui.button(label="Enable / Disable", style=discord.ButtonStyle.secondary, row=3)
    async def toggle_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handler._toggle_roster_entry(interaction, self)

    @discord.ui.button(label="Remove", style=discord.ButtonStyle.danger, row=3)
    async def remove_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        entry = self.selected_player
        if entry is None:
            await interaction.response.send_message("Select a player first.", ephemeral=True)
            return
        await self.handler._request_remove(
            interaction, entry, on_removed=lambda: self.drop_player(str(entry.player_id))
        )

    @discord.ui.button(label="Roster health", style=discord.ButtonStyle.secondary, row=3)
    async def health_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handler._send_roster_health(interaction, self)


class RemovePlayerConfirmView(OwnedView):
    """Private confirm step before an account is taken off the gift-code list."""

    def __init__(self, handler: "GiftCodeHandler", author_id: int, entry: Any, on_removed=None):
        super().__init__(author_id, timeout=120)
        self.handler = handler
        self.entry = entry
        # Awaited after the account is gone, so the panel that asked can redraw itself.
        self.on_removed = on_removed

    @discord.ui.button(label="Remove from the list", style=discord.ButtonStyle.danger)
    async def confirm_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handler._confirm_remove_player(interaction, self)

    @discord.ui.button(label="Keep", style=discord.ButtonStyle.secondary)
    async def cancel_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(
            embed=build_status_embed(
                title="Nothing Changed",
                description=f"{_player_label(self.entry.player_id, self.entry.player_name)} stays on the gift-code list.",
                color=EmbedColors.INFO,
            ),
            view=None,
        )


class RosterHealthView(OwnedView):
    """Offers to disable players that keep failing as invalid accounts."""

    def __init__(self, handler: "GiftCodeHandler", author_id: int, failing: list[Any]):
        super().__init__(author_id)
        self.handler = handler
        self.failing = failing
        self.disable_button.label = f"Disable these ({len(failing)})"

    @discord.ui.button(label="Disable these", style=discord.ButtonStyle.danger)
    async def disable_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handler._disable_failing_players(interaction, self)


class GiftRosterMixin:
    """Adding, listing, removing and pausing accounts on the gift-code list."""

    ROSTER_HEALTH_CODES = 5

    # ------------------------------------------------------------ add accounts

    @staticmethod
    def _profile_from_lookup(player_id: str, player_info: Dict[str, Any]) -> Dict[str, Any]:
        raw_uid = player_info.get("playerUid") or player_info.get("uid")
        level = player_info.get("levelRenderedDetailed") or player_info.get("level")
        return {
            "player_id": str(player_info.get("playerId") or player_id),
            "player_uid": str(raw_uid) if raw_uid not in (None, "", 0, "0") else None,
            "player_name": player_info.get("name"),
            "kingdom": str(player_info["kingdom"]) if player_info.get("kingdom") is not None else None,
            "castle_level": str(level) if level is not None else None,
            "avatar_url": uploaded_photo(player_info.get("_profile")),
        }

    @staticmethod
    def _limit_hint(max_owned: Optional[int]) -> str:
        return f"You can add up to {max_owned} players yourself. Ask a server manager to add more."

    async def _server_kingdom(self, guild_id: Optional[int]) -> Optional[str]:
        """The kingdom chosen in the server's settings, as profiles store it."""
        if guild_id is None or self._guild_configuration_service is None:
            return None
        settings = await self._guild_configuration_service.get_settings(guild_id)
        return kingdom_key(getattr(settings, "kingdom_id", None))

    async def _may_manage_entry(self, interaction: discord.Interaction, entry: Any) -> bool:
        """Who may remove or switch an account: its owner, its kingdom's managers, operators.

        A server manages the roster it sees: the accounts of the kingdom chosen in its
        settings. Managers of other servers cannot touch them.
        """
        if getattr(entry, "added_by_user_id", None) == interaction.user.id:
            return True
        if self._access.is_super_admin(interaction.user.id):
            return True
        if not await self._access.can_manage(interaction):
            return False
        kingdom = await self._server_kingdom(interaction_guild_id(interaction))
        return kingdom is not None and kingdom_key(getattr(entry, "kingdom", None)) == kingdom

    async def _handle_add_player_slash(self, interaction: discord.Interaction, player_ids: str):
        """Add Governor IDs to the shared gift-code list, within the member's own limit."""
        guild_id = interaction_guild_id(interaction)
        if guild_id is None:
            await send_denied(interaction, "Add Governor IDs in a server.")
            return
        await interaction.response.defer(thinking=True, ephemeral=True)

        raw_ids = list(dict.fromkeys(pid.strip() for pid in re.split(r"[,\s]+", player_ids or "") if pid.strip()))
        if not raw_ids:
            await interaction.followup.send(
                embed=self._build_status_embed(
                    title="❌ Invalid Input",
                    description="Enter one or more Governor IDs separated by commas, e.g. `123456, 654321`.",
                    color=EmbedColors.ERROR,
                ),
                ephemeral=True,
            )
            return

        invalid_ids = [pid for pid in raw_ids if not pid.isdigit()]
        candidates = [pid for pid in raw_ids if pid.isdigit()]
        ignored_ids = candidates[MAX_IDS_PER_ADDPLAYER:]
        candidates = candidates[:MAX_IDS_PER_ADDPLAYER]

        try:
            is_manager = await self._access.can_manage(interaction)
            max_owned = None if is_manager else self._max_self_registered
            if max_owned == 0:
                await send_denied(
                    interaction,
                    "Self-registration is turned off on this bot. Ask a server manager to add your Governor ID.",
                )
                return

            await self._tracking_service.track_user(
                session=None,
                user_id=interaction.user.id,
                username=interaction.user.name,
                discriminator=interaction.user.discriminator,
                display_name=interaction.user.display_name,
            )

            # Skip lookups for players already listed and for players over the member's
            # limit; the registration transaction below re-checks both.
            existing = await self._player_registry_service.get_entries(candidates)
            owned = await self._player_registry_service.count_owned(interaction.user.id) if max_owned is not None else 0
            capacity = len(candidates) if max_owned is None else max(0, max_owned - owned)
            already_ids = [pid for pid in candidates if pid in existing]
            new_ids = [pid for pid in candidates if pid not in existing]
            to_lookup, over_limit = new_ids[:capacity], new_ids[capacity:]

            profiles: list[Dict[str, Any]] = []
            not_found: list[str] = []
            unchecked: list[str] = []
            for index, pid in enumerate(to_lookup):
                try:
                    player_info = await self._player_info_service.get_player_info(pid)
                except PlayerLookupUnavailable as exc:
                    logger.warning("Player lookup unavailable while adding %s: %s", pid, exc)
                    unchecked = to_lookup[index:]
                    break
                if player_info is None:
                    not_found.append(pid)
                    continue
                profiles.append(self._profile_from_lookup(pid, player_info))

            outcome = RegistrationOutcome()
            if profiles:
                outcome = await self._player_registry_service.register_players(
                    profiles,
                    added_by_user_id=interaction.user.id,
                    max_owned=max_owned,
                )
            names = {profile["player_id"]: profile.get("player_name") for profile in profiles}
            kingdoms = sorted(
                {str(profile["kingdom"]) for profile in profiles
                 if profile["player_id"] in outcome.added and profile.get("kingdom")}
            )
            catching_up = bool(outcome.added) and await self._catch_up_new_accounts() > 0
            embed = self._build_add_player_embed(
                outcome=outcome,
                names=names,
                already_ids=already_ids + outcome.already_registered,
                over_limit=over_limit + outcome.over_limit,
                limit_hint=self._limit_hint(max_owned),
                not_found=not_found,
                unchecked=unchecked,
                invalid_ids=invalid_ids,
                ignored_ids=ignored_ids,
                owned_after=(owned + len(outcome.added)) if max_owned is not None else None,
                max_owned=max_owned,
                kingdoms=kingdoms,
                catching_up=catching_up,
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
            logger.info(
                "User %s added %s players to the gift-code list from guild %s",
                interaction.user.id, len(outcome.added), guild_id,
            )
        except Exception as e:
            logger.error("Error adding players %s: %s", player_ids, e, exc_info=True)
            await interaction.followup.send(
                embed=self._build_status_embed(
                    title="❌ Could Not Add Players",
                    description=(
                        "The players could not be saved. Try again in a minute; if it keeps failing, "
                        "a server manager can check `/status`."
                    ),
                    color=EmbedColors.ERROR,
                ),
                ephemeral=True,
            )

    def _build_add_player_embed(
        self,
        *,
        outcome: RegistrationOutcome,
        names: Dict[str, Optional[str]],
        already_ids: list[str],
        over_limit: list[str],
        limit_hint: str,
        not_found: list[str],
        unchecked: list[str],
        invalid_ids: list[str],
        ignored_ids: list[str],
        owned_after: Optional[int],
        max_owned: Optional[int],
        kingdoms: Sequence[str] = (),
        catching_up: bool = False,
    ) -> discord.Embed:
        problems = bool(over_limit or not_found or unchecked or invalid_ids or ignored_ids)
        if outcome.added:
            title = f"✅ Added {len(outcome.added)} Player(s)"
            color = EmbedColors.WARNING if problems else EmbedColors.SUCCESS
        elif already_ids and not problems:
            title, color = "ℹ️ Already on the Gift-Code List", EmbedColors.INFO
        else:
            title, color = "❌ No Players Added", EmbedColors.ERROR
        description = "New gift codes are now redeemed for them automatically." if outcome.added else ""
        if catching_up:
            description += (
                "\nThe codes active right now are being redeemed for them too: "
                "check **My accounts** in a few minutes."
            )
        if kingdoms:
            listed = ", ".join(f"`{kingdom[:10]}`" for kingdom in kingdoms[:5])
            description += f"\nManagers of servers set to kingdom {listed} see them in their roster."
        if owned_after is not None and max_owned is not None:
            description += f"\nYou have added {owned_after}/{max_owned} players."
        embed = discord.Embed(title=title, description=description.strip(), color=color)

        def add_list(name: str, values: list[str], hint: str = "", *, labels: bool = False) -> None:
            if not values:
                return
            items = [_player_label(value, names.get(value)) if labels else f"`{value[:40]}`" for value in values]
            prefix = f"{hint}\n" if hint else ""
            embed.add_field(
                name=f"{name} ({len(values)})",
                value=prefix + bounded_join(items, separator=", " if not labels else "\n",
                                            limit=EMBED_LIST_LIMIT),
                inline=False,
            )

        add_list("Added", outcome.added, labels=True)
        add_list("Already on the list", list(dict.fromkeys(already_ids)))
        add_list("Not added — limit reached", over_limit, limit_hint)
        add_list("Not found", not_found, "Check these Governor IDs in game and try again.")
        add_list(
            "Not checked",
            unchecked,
            "The player lookup service is unavailable right now. Try these again in a few minutes.",
        )
        add_list("Invalid", invalid_ids, "Governor IDs contain digits only.")
        add_list("Ignored", ignored_ids, f"Add at most {MAX_IDS_PER_ADDPLAYER} IDs per command.")
        return embed

    # ------------------------------------------------------ remove an account

    REMOVE_DENIED = (
        "You can only remove players you added. Managers of a server can also remove the players "
        "of that server's kingdom (set in `/settings`)."
    )
    TOGGLE_DENIED = (
        "You can only pause or resume players you added. Managers of a server can also "
        "switch the players of that server's kingdom (set in `/settings`)."
    )

    async def _request_remove(self, interaction: discord.Interaction, entry: Any, *, on_removed=None) -> None:
        """Ask privately before an account is taken off the list (from "My accounts" or the roster).

        ``on_removed`` is awaited once the account is gone, so the panel that asked redraws.
        """
        if not await self._may_manage_entry(interaction, entry):
            await send_denied(interaction, self.REMOVE_DENIED)
            return
        view = RemovePlayerConfirmView(self, interaction.user.id, entry, on_removed)
        await interaction.response.send_message(
            embed=self._build_status_embed(
                title="Remove Player?",
                description=(
                    f"Remove {_player_label(entry.player_id, entry.player_name)} from the gift-code list? "
                    "The list is shared by every server: gift codes are no longer redeemed for this account."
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
            await send_denied(interaction, self.REMOVE_DENIED)
            return
        view.stop()
        # Acknowledge before the database write (Discord's 3-second deadline).
        await interaction.response.defer()
        outcome = await self._player_registry_service.remove_player(entry.player_id)
        if not outcome.removed:
            embed = self._build_status_embed(
                title="Already Removed",
                description=f"{_player_label(entry.player_id, entry.player_name)} is no longer on the gift-code list.",
                color=EmbedColors.INFO,
            )
        else:
            embed = self._build_status_embed(
                title="✅ Player Removed",
                description=f"{_player_label(entry.player_id, entry.player_name)} was removed from the gift-code list.",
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

    async def _handle_list_players_slash(self, interaction: discord.Interaction, kingdom: Optional[int] = None):
        """Managers: the accounts of this server's kingdom (operators: of any kingdom)."""
        guild_id = interaction_guild_id(interaction)
        if guild_id is None:
            await send_denied(
                interaction, "Use /giftadmin roster in a server: it lists the players of that server's kingdom."
            )
            return
        if not await self._access.require_manager(interaction, action="manage the gift-code roster"):
            return
        is_operator = self._access.is_super_admin(interaction.user.id)
        if kingdom is not None and not is_operator:
            await send_denied(
                interaction,
                "Only bot operators can open another kingdom's roster. Leave `kingdom` empty for this server's kingdom.",
            )
            return
        await interaction.response.defer(thinking=True, ephemeral=True)

        try:
            roster_kingdom = kingdom_key(kingdom) or await self._server_kingdom(guild_id)
            if roster_kingdom is None:
                await interaction.followup.send(
                    embed=self._build_status_embed(
                        title="📋 Which Kingdom?",
                        description=(
                            "The roster lists every account of this server's kingdom on the gift-code list, "
                            "and this server has no kingdom yet. Set it in `/settings`.\n"
                            "Your own accounts are under **My accounts** in `/gift`."
                        ),
                        color=EmbedColors.INFO,
                    ),
                    ephemeral=True,
                )
                return

            roster = await self._player_registry_service.list_kingdom_roster(roster_kingdom)
            if not roster:
                await interaction.followup.send(
                    embed=self._build_status_embed(
                        title="📋 No Players Yet",
                        description=(
                            f"No account of kingdom `{roster_kingdom}` is on the gift-code list. Add Governor IDs "
                            "with **Add my ID** in `/gift` or import an alliance with `/giftadmin import`."
                        ),
                        color=EmbedColors.INFO,
                    ),
                    ephemeral=True,
                )
                return

            ordered_players = sorted(roster, key=lambda player: not player.enabled)
            view = PlayerListPaginationView(
                self,
                ordered_players,
                interaction.user.id,
                kingdom=roster_kingdom,
            )
            view.message = await interaction.followup.send(embed=view.build_embed(), view=view, ephemeral=True, wait=True)

        except Exception as e:
            logger.error(f"Error listing players: {e}", exc_info=True)
            await interaction.followup.send(
                embed=self._build_status_embed(
                    title="❌ Could Not List Players",
                    description="The roster could not be loaded. Try again in a minute.",
                    color=EmbedColors.ERROR,
                ),
                ephemeral=True,
            )

    async def _toggle_roster_entry(self, interaction: discord.Interaction, view: PlayerListPaginationView) -> None:
        """Enable/disable the selected account: the roster's managers, or the owner of the account."""
        entry = view.selected_player
        if entry is None:
            await interaction.response.send_message("Select a player first.", ephemeral=True)
            return
        # Checked on every click, not from the open panel: the server's kingdom or the
        # member's role may have changed since the roster was opened.
        if not await self._may_manage_entry(interaction, entry):
            await send_denied(interaction, self.TOGGLE_DENIED)
            return

        # Acknowledge before the database write. A write slower than Discord's 3-second
        # deadline used to fail the click while the change was saved; the button kept
        # its old label, so clicking it again silently undid the change.
        await interaction.response.defer()
        new_state = not entry.enabled
        entry_on_list = await self._player_registry_service.get_entry(entry.player_id)
        if entry_on_list is None:
            await interaction.followup.send(
                "This player is no longer on the gift-code list. Run /giftadmin roster again.", ephemeral=True
            )
            return
        await self._player_registry_service.set_players_enabled([entry.player_id], new_state)
        entry.enabled = new_state
        if new_state:
            # An account switched back on gets the codes that are active right now.
            await self._catch_up_new_accounts()
        view.refresh(keep_selection=True)
        await interaction.edit_original_response(embed=view.build_embed(), view=view)

    async def _send_roster_health(self, interaction: discord.Interaction, view: PlayerListPaginationView) -> None:
        if not await self._access.require_manager(interaction, action="view roster health"):
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            roster = await self._player_registry_service.list_kingdom_roster(view.kingdom)
            report = await self._redemption.build_roster_health(roster, code_limit=self.ROSTER_HEALTH_CODES)
        except Exception:
            logger.exception("Could not build the roster health report for kingdom %s", view.kingdom)
            await interaction.followup.send(
                embed=self._build_status_embed(
                    title="❌ Roster Health Unavailable",
                    description="Redemption history could not be loaded. Try again in a minute.",
                    color=EmbedColors.ERROR,
                ),
                ephemeral=True,
            )
            return
        kwargs: Dict[str, Any] = {"embed": self._build_roster_health_embed(report), "ephemeral": True}
        health_view = None
        if report.failing_players:
            health_view = RosterHealthView(self, interaction.user.id, report.failing_players)
            kwargs.update(view=health_view, wait=True)
        message = await interaction.followup.send(**kwargs)
        if health_view is not None:
            health_view.message = message

    def _build_roster_health_embed(self, report: RosterHealthReport) -> discord.Embed:
        if report.codes:
            code_lines = [
                f"`{code.gift_code}` — reached **{code.reached}**/{report.enabled_players}"
                + (f" · {code.failed} failed" if code.failed else "")
                + (" · in progress" if code.pending else "")
                for code in report.codes
            ]
            description = (
                f"Last {len(report.codes)} gift codes · {report.enabled_players} enabled players in this roster.\n"
                "Reached = claimed by the bot or already claimed.\n\n"
                + bounded_join(code_lines, limit=3000)
            )
        else:
            description = "No gift codes have been tracked yet. Check back after the next code is redeemed."
        embed = discord.Embed(title="🩺 Roster Health", description=description, color=EmbedColors.INFO)
        if report.failing_players:
            lines = [
                f"{discord.utils.escape_markdown(str(player.player_name or 'Unnamed player'))[:60]} · "
                f"`{player.player_id}` — {player.failed_codes} codes ({STATUS_LABELS[STATUS_INVALID_ID]})"
                for player in report.failing_players
            ]
            embed.add_field(
                name=f"Repeatedly failing as invalid accounts ({len(report.failing_players)})",
                value=bounded_join(lines, limit=EMBED_FIELD_LIMIT),
                inline=False,
            )
            embed.set_footer(text="Disable these to stop spending redemption requests on them.")
        else:
            embed.add_field(
                name="No repeated failures",
                value="No enabled player failed as an invalid account on several recent codes.",
                inline=False,
            )
        return embed

    async def _disable_failing_players(self, interaction: discord.Interaction, view: RosterHealthView) -> None:
        if not await self._access.require_manager(interaction, action="disable players"):
            return
        # Acknowledge before the database reads and the write (Discord's 3-second deadline).
        await interaction.response.defer()
        # The report was built for the kingdom this server had then: disable only the
        # accounts this manager may still manage.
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
                title="✅ Players Disabled",
                description=(
                    f"Disabled {changed} player(s) on the gift-code list. "
                    "Re-enable them any time in `/giftadmin roster`."
                ),
                color=EmbedColors.SUCCESS,
            ),
            ephemeral=True,
        )
