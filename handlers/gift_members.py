"""Gift codes for members: the ``/gift`` panel, "My accounts", the active codes and
entering a code (members' **Submit a code** and the managers' ``/giftadmin redeem``).

Part of ``GiftCodeHandler`` (see ``handlers.gift_code_handler``).
"""

import logging
import math
import time
from dataclasses import dataclass
from datetime import datetime, UTC
from typing import TYPE_CHECKING, Any
from collections.abc import Sequence

import discord

from handlers.command_mentions import mention
from handlers.gift_panel import (
    PANEL_ADD_ID,
    PANEL_CODES_ID,
    PANEL_SUBMIT_ID,
    AddPlayerModal,
    GiftPanelView,
    SubmitCodeModal,
    build_panel_embed,
    pin_panel,
    remove_panel,
)
from handlers.i18n import locale_of, is_ukrainian, plural, plural_uk, tr, tr_count
from handlers.permissions import interaction_guild_id, send_denied
from handlers.ui import (
    EmbedColors,
    OwnedLayout,
    edit_panel_message,
    failure_embed,
    open_on_site,
    problem_embed,
    site_button,
)
from services.gift_redemption_service import (
    ALREADY_REDEEMED_ERROR_CODES,
    JOB_AUTO,
    STATUS_ALREADY_REDEEMED,
    STATUS_SUCCESS,
    CodeJobGuard,
    RedemptionJob,
    is_global_code_rejection,
    is_lookup_unavailable,
    is_retryable_result,
)
from services.gift_code_service import MANAGER_RERUN_INTERVAL_SECONDS
from services.kingshot_api import HOSTNAME as GIFT_CODE_SITE
from services.public_signup import is_public_account
from services.translation_languages import post_locale
from handlers.gift_common import (
    ACCOUNT_ERROR_HINTS,
    ACCOUNT_ERROR_HINTS_UK,
    AUTO_REDEEM_PENDING,
    AUTO_REDEEM_REJECTED,
    CODE_VALID_ERROR_CODES,
    GIFT_CODE_PATTERN,
    JOB_PROBE,
    bounded_join,
)

if TYPE_CHECKING:
    from handlers.gift_code_handler import GiftCodeHandler

logger = logging.getLogger(__name__)


RERUN_QUEUED, RERUN_NOT_NEEDED, RERUN_TOO_SOON, RERUN_UNAVAILABLE = "queued", "not_needed", "too_soon", "unavailable"
# For a request that names the code (the web site): the bot does not have it, it is
# being redeemed for everyone right now, or somebody is checking it this moment.
RERUN_UNKNOWN, RERUN_RUNNING, RERUN_BUSY = "unknown", "running", "busy"
# The code's expiry date has passed: a run would only be refused by the game.
RERUN_EXPIRED = "expired"

# What became of the check of a code the bot does not have (``check_new_code``): a job
# runs for that code, the runs are stopping, no account to test it with, the code does
# not work, the gift-code server does not answer, the test accounts could not use it, it
# works and is queued for everyone, or the worker did not answer the bot (``gift_runs``).
CHECK_BUSY, CHECK_RESTARTING, CHECK_NOBODY = "busy", "restarting", "nobody"
CHECK_REJECTED, CHECK_UNREACHABLE, CHECK_UNCONFIRMED = "rejected", "unreachable", "unconfirmed"
CHECK_ACCEPTED, CHECK_UNAVAILABLE = "accepted", "unavailable"


@dataclass(frozen=True)
class CodeRerun:
    """What became of a manager's request to run a finished code again."""

    status: str
    # Enabled accounts in the asker's view (their server's; every account for an operator)
    # without the code, and all of them.
    missing: int = 0
    total: int = 0
    # With RERUN_TOO_SOON: how long until a manager may run this code again.
    wait_seconds: float = 0.0
    # With RERUN_QUEUED: about how long the run takes. Worked out where the run is (the
    # worker): only that process knows how many proxies share the requests.
    run_seconds: float = 0.0

    @property
    def minutes(self) -> int:
        """``run_seconds`` in whole minutes, as the person who asked is told."""
        return max(1, round(self.run_seconds / 60))


class AccountsLayout(OwnedLayout):
    """A private message with accounts, each with its own two buttons under its text.

    The controls are made once and put in place again at every drawing, so a press that
    arrives while the message is being redrawn still finds its control.
    """

    PANEL_TIMEOUT_SECONDS = 600.0

    def __init__(self, handler: "GiftCodeHandler", author_id: int, locale=None):
        super().__init__(author_id, timeout=self.PANEL_TIMEOUT_SECONDS, locale=locale)
        self.handler = handler
        # By custom_id.
        self._controls: dict[str, Any] = {}

    def _button(
        self, custom_id: str, label: str, pressed, style: discord.ButtonStyle = discord.ButtonStyle.secondary
    ) -> discord.ui.Button:
        button = self._controls.get(custom_id)
        if button is None:
            button = self._controls[custom_id] = discord.ui.Button(custom_id=custom_id)
        button.label, button.style, button.callback = label, style, pressed
        return button

    def _account_row(self, prefix: str, entry: Any, toggle, remove) -> discord.ui.ActionRow:
        """The two buttons of one account. Both grey: Remove asks first, and that question has the red one."""
        return discord.ui.ActionRow(
            self._button(
                f"{prefix}:toggle:{entry.player_id}",
                tr(self.locale, "Switch codes off", "Вимкнути коди") if entry.enabled
                else tr(self.locale, "Switch codes on", "Увімкнути коди"),
                toggle,
            ),
            self._button(f"{prefix}:remove:{entry.player_id}", tr(self.locale, "Remove", "Вилучити"), remove),
        )


class MyAccountsView(AccountsLayout):
    """A member's accounts in one private message: add one, switch its codes off or on, remove it.

    Below the member's own accounts are those somebody else added that the member asked about
    with **Add my ID**: to look at only, each with a button that takes it out of this message.

    A layout instead of an embed with buttons under it: with the few accounts most members
    have, each one has its own two buttons right under its text, so nothing has to be
    chosen first. Longer lists share one pair of buttons and a menu (Discord allows 40
    components in a message). The message is made this way from its first sending, because
    Discord cannot turn an embed message into a layout or back.

    The bottom row's buttons have the custom ids of the gift-code panel's: once this message
    has expired, or the bot was restarted, the registered panel answers them.

    ``menu``: opened with ``/gift``, so the bottom also has the panel's other two buttons.
    Opened from a panel, they are right there in the channel.
    """

    # Up to this many accounts have buttons of their own.
    OWN_BUTTONS_LIMIT = 4
    # Discord allows 25 options in a menu.
    MENU_LIMIT = 25

    def __init__(self, handler: "GiftCodeHandler", interaction: discord.Interaction, *, menu: bool = False):
        super().__init__(handler, interaction.user.id, locale=locale_of(interaction))
        self.guild_id = interaction_guild_id(interaction)
        self.menu = menu
        # The member's own accounts, and the ones somebody else added.
        self.entries: list[Any] = []
        self.viewed: list[Any] = []
        # How many accounts the member may add; None for a server manager, who has no such limit.
        self.limit: int | None = None
        self.selected_id: str | None = None

    async def load(self) -> None:
        """Read the member's accounts from the database."""
        registry = self.handler._player_registry_service
        self.entries = list(await registry.list_owned_entries(self.author_id))
        viewed = await registry.list_viewed_entries(self.author_id)
        self.viewed = [entry for entry in viewed if self._may_view(entry)][: self.handler.MY_ACCOUNTS_VIEWED]

    def _may_view(self, entry: Any) -> bool:
        """The members of an account's server may see its name and results, and nobody else."""
        guild_id = getattr(entry, "added_in_guild_id", None)
        if guild_id is None or guild_id == self.guild_id:
            return guild_id is not None
        guild = self.handler._bot.get_guild(guild_id)
        return guild is not None and guild.get_member(self.author_id) is not None

    @property
    def selected(self) -> Any:
        """The account the shared buttons of a long list are for."""
        entries = self.entries[: self.MENU_LIMIT]
        return next((entry for entry in entries if str(entry.player_id) == self.selected_id), entries[0])

    async def build(self) -> "MyAccountsView":
        """Lay the message out from the accounts and their latest results."""
        listed = self.entries[: self.handler.MY_ACCOUNTS_LISTED - len(self.viewed)]
        codes, texts = await self.handler._my_account_texts(listed, self.viewed, locale=self.locale)
        self.clear_items()
        panel = discord.ui.Container(accent_colour=EmbedColors.INFO)
        panel.add_item(discord.ui.TextDisplay(self._heading(codes=codes, listed=len(listed))))
        own_buttons = len(self.entries) <= self.OWN_BUTTONS_LIMIT
        for entry, text in zip(listed, texts):
            panel.add_item(discord.ui.Separator())
            panel.add_item(discord.ui.TextDisplay(text))
            if own_buttons:
                panel.add_item(self._account_buttons(entry))
        if not own_buttons:
            panel.add_item(discord.ui.Separator())
            panel.add_item(discord.ui.ActionRow(self._account_menu()))
            panel.add_item(self._account_buttons(self.selected))
        for entry, text in zip(self.viewed, texts[len(listed):]):
            panel.add_item(discord.ui.Separator())
            panel.add_item(discord.ui.Section(discord.ui.TextDisplay(text), accessory=self._hide_button(entry)))
        self.add_item(panel)
        self._add_bottom_rows()
        return self

    def _add_bottom_rows(self) -> None:
        add = self._button(
            PANEL_ADD_ID, tr(self.locale, "Add my ID", "Додати свій ID"), self._add, discord.ButtonStyle.primary
        )
        # With a limit of none the form still tells whether an account somebody else added gets codes.
        add.disabled = bool(self.limit) and len(self.entries) >= self.limit
        site = site_button(open_on_site(self.locale), "/me/players")
        if not self.menu:
            self.add_item(discord.ui.ActionRow(add, site))
            return
        # Two in a row at most, as on the panel: a phone has no room for a third.
        self.add_item(
            discord.ui.ActionRow(
                add,
                self._button(
                    PANEL_CODES_ID,
                    tr(self.locale, "Active codes", "Активні коди"),
                    self.handler._handle_active_codes,
                ),
            )
        )
        self.add_item(
            discord.ui.ActionRow(
                self._button(PANEL_SUBMIT_ID, tr(self.locale, "Submit a code", "Надіслати код"), self._submit),
                site,
            )
        )

    def _heading(self, *, codes: int, listed: int) -> str:
        """The title, how many accounts there may be, and how many of the ``listed`` codes are shown."""
        locale, own = self.locale, len(self.entries)
        title = f"### {tr(locale, 'My accounts', 'Мої акаунти')}"
        results = ""
        if codes and (own or self.viewed):
            results = tr(
                locale,
                f"Results of the last {codes} codes." if codes != 1 else "Result of the last code.",
                f"Результати останніх {codes} кодів." if codes != 1 else "Результат останнього коду.",
            )
        if not own and self.viewed:
            text = tr(locale, "You have not added an account yet.", "Ви ще не додали жодного акаунта.")
            return f"{title}\n{text} {results}".rstrip()
        if not own:
            return title + "\n" + tr(
                locale,
                "You have not added an account yet. If a manager imported your alliance, you may already get codes: "
                "press **Add my ID** to check.",
                "Ви ще не додали жодного акаунта. Якщо менеджер імпортував ваш альянс, коди вже можуть надходити: "
                "натисніть **Додати свій ID**, щоб перевірити.",
            )
        lines = [title]
        if self.limit:
            of_limit = tr(
                locale,
                f"{own} of {plural(self.limit, 'account')}.",
                f"{own} з {plural_uk(self.limit, 'акаунта', 'акаунтів', 'акаунтів')}.",
            )
            if own < self.limit:
                lines.append(f"{of_limit} {results}".rstrip())
            elif own == self.limit:
                lines.append(
                    f"{of_limit} "
                    + tr(
                        locale,
                        "To add another, remove one or ask a server manager.",
                        "Щоб додати інший, вилучіть один або зверніться до менеджера сервера.",
                    )
                )
            else:
                # Accounts added as a manager, or before the limit was lowered.
                lines.append(
                    tr(
                        locale,
                        f"{plural(own, 'account')}, and the limit is {self.limit}. "
                        "To add another, ask a server manager.",
                        f"{plural_uk(own, 'акаунт', 'акаунти', 'акаунтів')}, а ліміт {self.limit}. "
                        "Щоб додати ще один, зверніться до менеджера сервера.",
                    )
                )
        elif results:
            lines.append(results)
        if listed < own:
            # The rest is on the site; the server's whole list is the managers'.
            lines.append(
                tr(
                    locale,
                    f"The first {listed} of {own}. The site shows them all.",
                    f"Перші {listed} з {own}. На сайті є всі.",
                )
            )
        return "\n".join(lines)

    def _account_buttons(self, entry: Any) -> discord.ui.ActionRow:
        async def toggle(interaction: discord.Interaction) -> None:
            await self.handler._toggle_own_account(interaction, self, entry)

        async def remove(interaction: discord.Interaction) -> None:
            await self.handler._request_remove(interaction, entry, on_removed=self.reload)

        return self._account_row("mine", entry, toggle, remove)

    def _hide_button(self, entry: Any) -> discord.ui.Button:
        async def hide(interaction: discord.Interaction) -> None:
            # Acknowledge before the database write (Discord's 3-second deadline).
            await interaction.response.defer()
            await self.handler._player_registry_service.forget_viewer(self.author_id, str(entry.player_id))
            await self.load()
            self.message = await interaction.edit_original_response(view=await self.build())

        return self._button(
            f"mine:hide:{entry.player_id}",
            tr(self.locale, "Stop showing", "Не показувати"),
            hide,
        )

    def _account_menu(self) -> discord.ui.Select:
        menu = self._controls.get("mine:choose")
        if menu is None:
            menu = self._controls["mine:choose"] = discord.ui.Select(custom_id="mine:choose")
            menu.callback = self._choose
        selected = self.selected
        unnamed = tr(self.locale, "No name", "Без імені")
        menu.options = [
            discord.SelectOption(
                label=str(entry.player_name or unnamed)[:100],
                value=str(entry.player_id),
                description=(
                    str(entry.player_id) if entry.enabled
                    else tr(self.locale, f"{entry.player_id}, codes off", f"{entry.player_id}, коди вимк.")
                ),
                default=entry is selected,
            )
            for entry in self.entries[: self.MENU_LIMIT]
        ]
        return menu

    async def _choose(self, interaction: discord.Interaction) -> None:
        self.selected_id = self._controls["mine:choose"].values[0]
        await interaction.response.defer()
        self.message = await interaction.edit_original_response(view=await self.build())

    async def _add(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(AddPlayerModal(self.handler, after=self.reload, locale=interaction))

    async def _submit(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(SubmitCodeModal(self.handler, locale=interaction))

    async def reload(self) -> None:
        """Read the accounts again and redraw (after an account was added or removed)."""
        if self.message is None or self.is_finished():
            return
        await self.load()
        try:
            await self.message.edit(view=await self.build())
        except discord.HTTPException:
            logger.debug("Could not redraw the accounts panel", exc_info=True)

    async def on_timeout(self) -> None:
        """Disable what only this message answers; the bottom row stays, the panel answers it."""
        for custom_id, control in self._controls.items():
            if custom_id.startswith("mine:"):
                control.disabled = True
        if self.message is not None:
            try:
                await edit_panel_message(self.message, view=self)
            except discord.HTTPException:
                logger.debug("Could not disable expired controls", exc_info=True)


class GiftMembersMixin:
    """What members do with gift codes, and entering a code."""

    # Member code submissions: each one costs a request to the gift-code server.
    SUBMIT_USER_COOLDOWN_SECONDS = 60.0
    SUBMIT_USER_MAX_PER_HOUR = 5
    SUBMIT_GUILD_MAX_PER_HOUR = 10
    SUBMIT_MAX_PER_HOUR = 40
    # An entered code is checked with at most this many accounts before it is queued.
    PROBE_ACCOUNTS = 3
    # How often a server manager may run a finished code again (operators: any time).
    MANAGER_RERUN_INTERVAL_SECONDS = MANAGER_RERUN_INTERVAL_SECONDS
    MY_ACCOUNTS_CODES = 3
    # Own accounts and the ones somebody else added together.
    MY_ACCOUNTS_LISTED = 10
    # Accounts somebody else added that one person can look at.
    MY_ACCOUNTS_VIEWED = 3
    # Discord allows 4000 characters in all texts of a layout: ten accounts and the heading fit.
    MY_ACCOUNT_TEXT_LIMIT = 370

    # --------------------------------------------------------- active codes

    async def _handle_active_codes(self, interaction: discord.Interaction) -> None:
        """Privately list the codes that work right now, as copyable lines."""
        await interaction.response.defer(thinking=True, ephemeral=True)

        async def reply_unavailable() -> None:
            await interaction.followup.send(
                embed=failure_embed(
                    tr(interaction, "Could not load the gift codes", "Не вдалося завантажити коди"),
                    tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
                ),
                ephemeral=True,
            )

        try:
            response = await self._gift_code_service.get_available_gift_codes()

            if not response.get("success"):
                logger.warning("The list of gift codes is unavailable: %s", response.get("message"))
                await reply_unavailable()
                return

            codes = [code for code in response.get("data", []) if isinstance(code, dict) and code.get("code")]
            self._remember_active_codes(codes)

            if not codes:
                await interaction.followup.send(
                    embed=self._build_status_embed(
                        title=tr(interaction, "No active codes right now", "Зараз немає активних кодів"),
                        description=tr(
                            interaction,
                            "The bot redeems the next one as soon as it comes out.",
                            "Наступний бот активує, щойно він з'явиться.",
                        ),
                        color=EmbedColors.INFO,
                    ),
                    ephemeral=True,
                )
                return

            view = discord.ui.View(timeout=None)
            view.add_item(
                discord.ui.Button(
                    style=discord.ButtonStyle.link,
                    label=tr(interaction, "Redeem it yourself", "Активувати самостійно"),
                    url=GIFT_CODE_SITE,
                )
            )
            await interaction.followup.send(self._active_codes_text(codes, interaction), view=view, ephemeral=True)

        except Exception as e:
            logger.error(f"Error listing gift codes: {e}", exc_info=True)
            await reply_unavailable()

    @staticmethod
    def _active_codes_text(codes: Sequence[dict], locale=None) -> str:
        """The codes with their expiry, as message text.

        Not an embed: "Copy text" on a phone takes only the text of a message.
        """
        lines = []
        for code in codes:
            expiry = tr(locale, "expiry not stated", "термін не вказано")
            try:
                stamp = int(datetime.fromisoformat(code["expiresAt"].replace("Z", "+00:00")).timestamp())
                # Discord writes "in 8 days" itself. The Ukrainian "до" needs a date after it.
                expiry = tr(locale, f"expires <t:{stamp}:R>", f"діє до <t:{stamp}:d>")
            except (KeyError, ValueError, TypeError, AttributeError):
                pass
            lines.append(f"`{str(code['code']).replace('`', '')[:100]}`, {expiry}")
        note = tr(
            locale,
            "If you added your ID, you get these by themselves.",
            "Якщо ви додали свій ID, вони надійдуть самі.",
        )
        # Discord allows 2000 characters in a message.
        return f"{bounded_join(lines, limit=1800, locale=locale)}\n\n{note}"

    # ------------------------------------------------------------------ panel

    async def _reject_banned(self, interaction: discord.Interaction) -> bool:
        """Buttons bypass the command tree's ban check, so panels repeat it; True when rejected."""
        if not self._access.is_banned(interaction.user.id):
            return False
        await send_denied(interaction, tr(interaction, "You can't use this bot.", "Ви не можете користуватися цим ботом."))
        return True

    async def _handle_gift(self, interaction: discord.Interaction) -> None:
        """``/gift``: the member's accounts, or the gift-code panel for whoever has none yet."""
        guild_id = interaction_guild_id(interaction)
        if guild_id is None:
            await send_denied(interaction, tr(interaction, "Use /gift in a server.", "Скористайтеся /gift на сервері."))
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            if await self._send_my_accounts(interaction, menu=True):
                return
        except Exception:
            # The panel's buttons need nothing from the database until one is pressed.
            logger.exception("Could not open the accounts of user %s with /gift", interaction.user.id)
        # Private, so it is in the member's language; the posted panel is in the server's.
        await interaction.followup.send(
            embed=build_panel_embed(self._max_self_registered, interaction),
            view=GiftPanelView(self, locale=interaction),
            ephemeral=True,
        )

    async def post_panel(self, channel: Any) -> bool:
        """Post the permanent panel in ``channel`` in place of the server's previous one.

        Raises ``discord.HTTPException`` when it cannot be posted; the old panel then stays.
        Returns whether the bot could pin it, so that a manager is asked to only when it could
        not. ``/settings`` posts it when the server's gift-code channel is picked.
        """
        guild = getattr(channel, "guild", None)
        service = self._guild_configuration_service
        settings = None
        if guild is not None and service is not None:
            try:
                settings = await service.get_or_create_for_guild(guild.id)
            except Exception:
                logger.warning("Could not read the settings of guild %s for its panel", guild.id, exc_info=True)
        locale = post_locale(settings)
        message = await channel.send(
            embed=build_panel_embed(self._max_self_registered, locale), view=GiftPanelView(self, locale=locale)
        )
        pinned = await pin_panel(message)
        if settings is not None:
            await remove_panel(guild, settings)
            try:
                await service.update_for_guild(
                    guild.id, gift_panel_channel_id=channel.id, gift_panel_message_id=getattr(message, "id", None)
                )
            except Exception:
                logger.warning("Could not record the gift-code panel of guild %s", guild.id, exc_info=True)
        return pinned

    # ------------------------------------------------------------ my accounts

    async def _handle_my_accounts(self, interaction: discord.Interaction) -> None:
        """The caller's accounts with their latest results and the controls to manage them."""
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            await self._send_my_accounts(interaction)
        except Exception:
            logger.exception("Could not show the accounts of user %s", interaction.user.id)
            await interaction.followup.send(
                embed=failure_embed(
                    tr(interaction, "Could not load your accounts", "Не вдалося завантажити ваші акаунти"),
                    tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
                ),
                ephemeral=True,
            )

    async def _send_my_accounts(self, interaction: discord.Interaction, *, menu: bool = False) -> bool:
        """Answer with "My accounts"; with ``menu`` (``/gift``) only somebody who has an account to see.

        Returns whether it was sent.
        """
        view = MyAccountsView(self, interaction, menu=menu)
        await view.load()
        if menu and not view.entries and not view.viewed:
            return False
        view.limit = None if await self._access.can_manage(interaction) else self._max_self_registered
        await view.build()
        view.message = await interaction.followup.send(view=view, ephemeral=True, wait=True)
        return True

    async def _account_results(self, entries: Sequence[Any], *, locale=None) -> tuple[int, dict[str, list[str]]]:
        """What came of the latest codes for each account, as lines of text by its ID; also how
        many codes that covers.

        The codes are grouped by what came of them.
        """
        codes = [
            str(code.code) for code in await self._gift_code_service.get_recent_gift_codes(self.MY_ACCOUNTS_CODES)
        ]
        rows = await self._gift_code_service.get_redemption_rows(codes, [str(entry.player_id) for entry in entries])
        received: set[tuple[str, str]] = set()
        refused: dict[tuple[str, str], str] = {}
        hints = ACCOUNT_ERROR_HINTS_UK if is_ukrainian(locale) else ACCOUNT_ERROR_HINTS
        for row in rows:
            key = (str(row.gift_code), str(row.player_id))
            # An account that had the code already has its reward too (the site says the same).
            if row.success or row.error_code in ALREADY_REDEEMED_ERROR_CODES:
                received.add(key)
            else:
                refused[key] = hints.get(str(row.error_code or ""), "")
        results: dict[str, list[str]] = {}
        for entry in entries:
            player_id = str(entry.player_id)
            lines = results[player_id] = []
            got = [f"`{code[:40]}`" for code in codes if (code, player_id) in received]
            missed: dict[str, list[str]] = {}
            for code in codes:
                key = (code, player_id)
                if key in refused and key not in received:
                    missed.setdefault(refused[key], []).append(f"`{code[:40]}`")
            waiting = [
                f"`{code[:40]}`" for code in codes
                if (code, player_id) not in received and (code, player_id) not in refused
            ]
            if got:
                lines.append(tr(locale, "Received: ", "Отримано: ") + ", ".join(got))
            if missed:
                reasons = [", ".join(names) + (f" ({reason})" if reason else "") for reason, names in missed.items()]
                lines.append(tr(locale, "Not received: ", "Не отримано: ") + "; ".join(reasons))
            if waiting and entry.enabled:
                lines.append(tr(locale, "No result yet: ", "Ще немає результату: ") + ", ".join(waiting))
        return len(codes), results

    async def _my_account_texts(
        self, entries: Sequence[Any], viewed: Sequence[Any] = (), *, locale=None
    ) -> tuple[int, list[str]]:
        """What "My accounts" says about the member's own accounts, then about those somebody else
        added; also how many of the latest codes it covers.

        Besides the results only what needs attention is said: that an account's codes are off,
        or paused by the bot owners, and whom to ask about an account of somebody else.
        """
        shown = [*entries, *viewed]
        if not shown:
            return 0, []
        codes, results = await self._account_results(shown, locale=locale)
        public_paused = await self._public_codes_paused(shown)
        texts = []
        for index, entry in enumerate(shown):
            own = index < len(entries)
            name = str(entry.player_name or tr(locale, "No name", "Без імені"))[:60]
            about = f"`{entry.player_id}`"
            if entry.kingdom:
                kingdom = discord.utils.escape_markdown(str(entry.kingdom))[:20]
                about += tr(locale, f", kingdom {kingdom}", f", королівство {kingdom}")
            lines = [f"**{discord.utils.escape_markdown(name)}**", about, *results[str(entry.player_id)]]
            if not entry.enabled:
                lines.append(
                    tr(
                        locale,
                        "Codes are off. If you did not switch them off, check the Governor ID in the game.",
                        "Коди вимкнено. Якщо їх вимкнули не ви, перевірте ID правителя в грі.",
                    )
                    if own else tr(
                        locale,
                        "Codes are off. Somebody else added this account: ask a server manager to switch them on.",
                        "Коди вимкнено. Цей акаунт додали не ви: попросіть менеджера сервера їх увімкнути.",
                    )
                )
            else:
                if public_paused and is_public_account(entry):
                    lines.append(
                        tr(locale, "Codes are paused by the bot owners.", "Коди призупинили власники бота.")
                    )
                if not own:
                    lines.append(
                        tr(
                            locale,
                            "Somebody else added this account, so only a server manager can change it.",
                            "Цей акаунт додали не ви, тож змінити його може лише менеджер сервера.",
                        )
                    )
            texts.append(bounded_join(lines, limit=self.MY_ACCOUNT_TEXT_LIMIT, locale=locale))
        return codes, texts

    async def _public_codes_paused(self, entries: Sequence[Any]) -> bool:
        """Whether the owners have paused the public sign-up's codes, for a list that has such accounts."""
        read = getattr(self._player_registry_service, "get_public_signup_state", None)
        if not callable(read) or not any(is_public_account(entry) for entry in entries):
            return False
        return not (await read()).redeem

    async def _toggle_own_account(
        self, interaction: discord.Interaction, view: MyAccountsView, entry: Any
    ) -> None:
        """Pause or resume one of the caller's accounts from "My accounts"."""
        if not await self._may_manage_entry(interaction, entry):
            await send_denied(interaction, self._toggle_denied(interaction))
            return
        # Acknowledge before the database write (Discord's 3-second deadline).
        await interaction.response.defer()
        if await self._player_registry_service.get_entry(entry.player_id) is None:
            await self._say_account_is_gone(interaction, entry)
            await view.reload()
            return
        new_state = not entry.enabled
        await self._player_registry_service.set_players_enabled([entry.player_id], new_state)
        entry.enabled = new_state
        if new_state:
            # A resumed account gets the codes that are active right now.
            await self._catch_up_new_accounts()
        # The message is edited later with this press's token, which lasts longer than the one before.
        view.message = await interaction.edit_original_response(view=await view.build())

    # ------------------------------------------------------------ enter a code

    def _claim_submit_slot(self, user_id: int, guild_id: int | None = None, locale=None) -> str | None:
        """Rate-limit code submissions; returns a refusal text (in ``locale``) or None when allowed.

        Besides the short cooldown there are hourly budgets per member, per server and
        overall, so one person (or one server) cannot use up everybody's submissions.
        """
        now = time.monotonic()
        wait = self.SUBMIT_USER_COOLDOWN_SECONDS - (now - self._submit_cooldowns.get(user_id, float("-inf")))
        if wait > 0:
            seconds = int(wait) + 1
            return tr(
                locale,
                f"You just submitted one. Try again in {seconds} s.",
                f"Ви щойно надіслали код. Спробуйте ще раз за {seconds} с.",
            )
        self._submit_times = [entry for entry in self._submit_times if now - entry[0] < 3600]
        own = [stamp for stamp, user, _ in self._submit_times if user == user_id]
        servers = [stamp for stamp, _, guild in self._submit_times if guild_id is not None and guild == guild_id]
        everyones = [stamp for stamp, _, _ in self._submit_times]

        def again(used: Sequence[float]) -> str:
            # A place is free when the earliest of them is an hour old.
            minutes = max(1, math.ceil((3600 - (now - min(used))) / 60))
            wait = tr_count(locale, minutes, ("minute", "minutes"), ("хвилину", "хвилини", "хвилин"))
            return tr(locale, f"Try again in {wait}.", f"Спробуйте ще раз за {wait}.")

        if len(own) >= self.SUBMIT_USER_MAX_PER_HOUR:
            return tr(
                locale,
                f"You have submitted several codes in the last hour. {again(own)}",
                f"За останню годину ви надіслали кілька кодів. {again(own)}",
            )
        if len(servers) >= self.SUBMIT_GUILD_MAX_PER_HOUR:
            return tr(
                locale,
                f"This server submitted many codes in the last hour. {again(servers)}",
                f"Цей сервер надіслав багато кодів за останню годину. {again(servers)}",
            )
        if len(everyones) >= self.SUBMIT_MAX_PER_HOUR:
            return tr(
                locale,
                f"Too many codes were submitted in the last hour. {again(everyones)}",
                f"За останню годину надіслано забагато кодів. {again(everyones)}",
            )
        self._submit_cooldowns[user_id] = now
        self._submit_times.append((now, user_id, guild_id))
        if len(self._submit_cooldowns) > 1000:
            self._submit_cooldowns = {
                key: stamp for key, stamp in self._submit_cooldowns.items()
                if now - stamp < self.SUBMIT_USER_COOLDOWN_SECONDS
            }
        return None

    def _job_busy_embed(self, job: RedemptionJob, locale=None) -> discord.Embed:
        return self._busy_embed(job.gift_code, auto=job.kind == JOB_AUTO, locale=locale)

    def _busy_embed(self, gift_code: str, *, auto: bool, locale=None) -> discord.Embed:
        if auto:
            description = tr(
                locale,
                f"`{gift_code}` is being redeemed for every account on the list right now. "
                "The gift-code channel shows the result when it is done.",
                f"`{gift_code}` саме зараз активується для всіх акаунтів зі списку. "
                "Коли все завершиться, результат з'явиться в каналі подарункових кодів.",
            )
        else:
            description = tr(
                locale,
                f"Somebody else is checking `{gift_code}` right now. Try again in a minute.",
                f"Хтось інший саме перевіряє `{gift_code}`. Спробуйте ще раз за хвилину.",
            )
        return problem_embed(tr(locale, "Already in progress", "Уже виконується"), description)

    async def _gift_channel_id(self, guild_id: int) -> int | None:
        """The server's gift-code channel, or None when none is set (or it cannot be read)."""
        service = self._guild_configuration_service
        if service is None:
            return None
        try:
            settings = await service.get_settings(guild_id)
        except Exception:
            logger.warning("Could not load the settings of guild %s", guild_id, exc_info=True)
            return None
        channel_id = getattr(settings, "gift_code_channel_id", None)
        return int(channel_id) if channel_id else None

    async def _summary_place(self, guild_id: int, locale=None) -> str:
        """Where a member of this server sees the summary of a run, as a sentence."""
        channel_id = await self._gift_channel_id(guild_id)
        if channel_id:
            return tr(locale, f"The result will be in <#{channel_id}>.", f"Результат буде в <#{channel_id}>.")
        return tr(
            locale,
            "Your own result will be under **My accounts**. This server has no gift-code channel; "
            f"a manager can pick one in {mention('settings')}.",
            "Ваш результат буде в розділі **Мої акаунти**. На цьому сервері немає каналу подарункових кодів; "
            f"менеджер може вибрати його в {mention('settings')}.",
        )

    async def _handle_enter_code(self, interaction: discord.Interaction, raw_code: str) -> None:
        """One way to hand the bot a code (the panel's **Submit a code** and ``/giftadmin redeem``).

        A code the bot does not know is checked with up to ``PROBE_ACCOUNTS`` accounts
        and, when it works, queued for everyone. A code it already redeemed is run
        again when a server manager enters it: only accounts without it are tried.
        """
        guild_id = interaction_guild_id(interaction)
        if guild_id is None:
            await send_denied(interaction, tr(interaction, "Use this in a server.", "Скористайтеся цим на сервері."))
            return
        await interaction.response.defer(thinking=True, ephemeral=True)

        async def reply(embed: discord.Embed, **more: Any) -> None:
            await interaction.followup.send(embed=embed, ephemeral=True, **more)

        gift_code = (raw_code or "").strip()
        if not GIFT_CODE_PATTERN.fullmatch(gift_code):
            await reply(
                problem_embed(
                    tr(interaction, "That does not look like a gift code", "Це не схоже на подарунковий код"),
                    tr(
                        interaction,
                        "Enter the code exactly as published, without spaces.",
                        "Введіть код точно так, як його опублікували, без пробілів.",
                    ),
                )
            )
            return
        if self._closing:
            await self._reply_restarting(interaction, reply)
            return
        try:
            is_manager = await self._access.can_manage(interaction)
            # Only the process that runs the codes knows what is running: with the runs in
            # the worker, it answers that itself (``check_new_code``, ``request_rerun``).
            running = self._jobs.get(gift_code) if self._remote_runs is None else None
            if running is not None:
                await reply(self._job_busy_embed(running, interaction))
                return
            known = await self._gift_code_service.get_gift_code(gift_code)
            if known is not None:
                await self._handle_known_code(interaction, known, guild_id, is_manager, reply)
                return
            if not is_manager:
                refusal = self._claim_submit_slot(interaction.user.id, guild_id, interaction)
                if refusal is not None:
                    await reply(
                        problem_embed(tr(interaction, "Too many codes in a row", "Забагато кодів поспіль"), refusal)
                    )
                    return

            await self._tracking_service.track_user(
                session=None,
                user_id=interaction.user.id,
                username=interaction.user.name,
                discriminator=interaction.user.discriminator,
                display_name=interaction.user.display_name,
            )
            channel_id = getattr(getattr(interaction, "channel", None), "id", None)
            if self._remote_runs is not None:
                check = await self._remote_runs.check_code(
                    gift_code, guild_id=guild_id, requester_id=interaction.user.id, channel_id=channel_id
                )
            else:
                check = await self.check_new_code(
                    gift_code, guild_id=guild_id, requester_id=interaction.user.id, channel_id=channel_id
                )
            await self._reply_to_check(interaction, reply, check, gift_code, guild_id)
        except Exception:
            logger.exception("Could not process the entered gift code '%s'", gift_code)
            await reply(self._not_checked_embed(interaction))

    @staticmethod
    async def _reply_restarting(interaction: discord.Interaction, reply) -> None:
        await reply(
            failure_embed(
                tr(interaction, "The bot is restarting", "Бот перезапускається"),
                tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
            )
        )

    @staticmethod
    def _not_checked_embed(locale=None) -> discord.Embed:
        return failure_embed(
            tr(locale, "Could not check the code", "Не вдалося перевірити код"),
            tr(locale, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
        )

    @staticmethod
    def _rejected_embed(safe_code: str, error_code: Any, locale=None) -> discord.Embed:
        """Why the game takes a code from nobody (``GLOBAL_CODE_ERROR_CODES``), in the reader's language."""
        reasons = {
            "GIFT_CODE_NOT_FOUND": tr(
                locale,
                f"The game does not know `{safe_code}`. Check the spelling and send it again.",
                f"Гра не знає коду `{safe_code}`. Перевірте написання й надішліть ще раз.",
            ),
            "GIFT_CODE_EXPIRED": tr(
                locale, f"`{safe_code}` has expired.", f"Термін дії `{safe_code}` минув."
            ),
            "GIFT_CODE_CLAIM_LIMIT_REACHED": tr(
                locale,
                f"`{safe_code}` is used up: its claim limit is reached.",
                f"`{safe_code}` вичерпано: досягнуто ліміту активацій.",
            ),
        }
        reason = reasons.get(str(error_code or "")) or tr(
            locale, f"The game does not accept `{safe_code}`.", f"Гра не приймає `{safe_code}`."
        )
        return problem_embed(tr(locale, "The code does not work", "Код не діє"), reason)

    @staticmethod
    def _unconfirmed_embed(safe_code: str, tried: int, locale=None) -> discord.Embed:
        """The game refused the test accounts, which says nothing certain about the code."""
        return problem_embed(
            tr(locale, "Not clear whether the code works", "Незрозуміло, чи діє код"),
            tr(
                locale,
                f"The bot tried `{safe_code}` on one account and the game refused it. "
                "You can try it on your own account."
                if tried == 1
                else f"The bot tried `{safe_code}` on a few accounts and the game refused each of them. "
                "You can try it on your own account.",
                f"Бот спробував `{safe_code}` на одному акаунті, і гра відмовила. Спробуйте його на своєму акаунті."
                if tried == 1
                else f"Бот спробував `{safe_code}` на кількох акаунтах, і гра відмовила кожному. "
                "Спробуйте його на своєму акаунті.",
            ),
        )

    async def _reply_to_check(
        self, interaction: discord.Interaction, reply, check: dict[str, Any], gift_code: str, guild_id: int
    ) -> None:
        """Tell the member what the check of their code found (``check_new_code``)."""
        safe_code = gift_code.replace("`", "")
        status = check.get("status")
        accounts = ("account", "accounts"), ("акаунт", "акаунти", "акаунтів")
        if status == CHECK_BUSY:
            await reply(self._busy_embed(gift_code, auto=bool(check.get("auto")), locale=interaction))
        elif status == CHECK_RESTARTING:
            await self._reply_restarting(interaction, reply)
        elif status == CHECK_NOBODY:
            await reply(
                problem_embed(
                    tr(interaction, "Nobody to redeem for yet", "Поки немає для кого активувати"),
                    tr(
                        interaction,
                        f"Press **Add my ID** in {mention('gift')} first, then submit the code again.",
                        f"Спершу натисніть **Додати свій ID** у {mention('gift')}, а тоді надішліть код ще раз.",
                    ),
                )
            )
        elif status == CHECK_REJECTED:
            await reply(self._rejected_embed(safe_code, check.get("errorCode"), interaction))
        elif status == CHECK_UNREACHABLE:
            await reply(
                failure_embed(
                    tr(interaction, "Could not check the code", "Не вдалося перевірити код"),
                    tr(
                        interaction,
                        "The game's gift-code server is not answering. Try again in a minute.",
                        "Ігровий сервер кодів не відповідає. Спробуйте ще раз за хвилину.",
                    ),
                )
            )
        elif status == CHECK_UNCONFIRMED:
            view = discord.ui.View(timeout=None)
            view.add_item(
                discord.ui.Button(
                    style=discord.ButtonStyle.link,
                    label=tr(interaction, "Redeem it yourself", "Активувати самостійно"),
                    url=GIFT_CODE_SITE,
                )
            )
            await reply(self._unconfirmed_embed(safe_code, int(check.get("tried") or 0), interaction), view=view)
        elif status == CHECK_ACCEPTED:
            own_note = (
                tr(interaction, " Your account already received it.", " Ваш акаунт уже його отримав.")
                if check.get("ownReceived") else ""
            )
            # A server is told about its own accounts only; the list as a whole is the operators'.
            if self._access.is_super_admin(interaction.user.id):
                targets = int(check.get("targets") or 0)
                reach = tr(
                    interaction,
                    f"for {tr_count(interaction, targets, *accounts)}",
                    f"для {plural_uk(targets, 'акаунта', 'акаунтів', 'акаунтів')}",
                )
            else:
                here = tr_count(interaction, int(check.get("here") or 0), *accounts)
                reach = tr(
                    interaction,
                    f"for everyone on the gift-code list, including {here} of this server",
                    f"для всіх у списку подарункових кодів, зокрема {here} цього сервера",
                )
            await reply(
                self._build_status_embed(
                    title=tr(interaction, "Code accepted, thank you", "Код прийнято, дякуємо"),
                    description=tr(
                        interaction,
                        f"`{safe_code}` works.{own_note} The bot is redeeming it {reach}. ",
                        f"`{safe_code}` діє.{own_note} Бот активує його {reach}. ",
                    )
                    + (await self._summary_place(guild_id, interaction) if check.get("waitingHere", True) else ""),
                    color=EmbedColors.SUCCESS,
                )
            )
        else:
            # The worker did not answer in time: the check may still run, so say nothing of the code.
            await reply(self._not_checked_embed(interaction))

    async def check_new_code(
        self, gift_code: str, *, guild_id: int | None, requester_id: int, channel_id: int | None = None
    ) -> dict[str, Any]:
        """Test a code the bot does not have with up to ``PROBE_ACCOUNTS`` accounts and,
        when it works, queue it for everyone. Returns ``{"status": CHECK_..., ...}``.

        Discord-free, so the process that runs the codes does it (the worker, asked by
        the bot's **Submit a code** and ``/giftadmin redeem``): a test never runs beside
        a run of the same code, and every request to the gift-code server comes from one
        process, which paces them.
        """
        if self._closing:
            return {"status": CHECK_RESTARTING}
        running = self._jobs.get(gift_code)
        if running is not None:
            return {"status": CHECK_BUSY, "auto": running.kind == JOB_AUTO}
        targets = await self._player_registry_service.get_auto_redeem_targets(
            self_registered_max=self._max_self_registered
        )
        if not targets:
            return {"status": CHECK_NOBODY}
        # The submitter's own account is tried first: they hear at once that it worked.
        owned_ids = {str(entry.player_id) for entry in await self._player_registry_service.list_owned_entries(requester_id)}
        # ...then accounts of this server, before anyone else's.
        probe_players = sorted(
            targets,
            key=lambda player: (
                str(player.player_id) not in owned_ids,
                getattr(player, "added_in_guild_id", None) != guild_id,
            ),
        )[: self.PROBE_ACCOUNTS]

        if self._closing:
            # Shutdown began during the awaits above; a probe now would use closed clients.
            return {"status": CHECK_RESTARTING}
        job = RedemptionJob(gift_code=gift_code, kind=JOB_PROBE, guild_id=guild_id, requester_id=requester_id)
        existing = self._jobs.claim(job)
        if existing is not None:
            return {"status": CHECK_BUSY, "auto": existing.kind == JOB_AUTO}
        try:
            confirmed, probe_player, result, tried = False, probe_players[0], {}, 0
            for probe_player in probe_players:
                tried += 1
                result = await self._redemption.probe_code(
                    gift_code=gift_code,
                    player=probe_player,
                    actor_user_id=requester_id,
                    guild_id=guild_id,
                    channel_id=channel_id,
                )
                confirmed = (
                    result.get("status_category") in (STATUS_SUCCESS, STATUS_ALREADY_REDEEMED)
                    or str(result.get("error_code") or "").upper() in CODE_VALID_ERROR_CODES
                )
                # A rejected code or an outage of the gift-code server says the same for every
                # account; an account that could not be looked up says nothing about the next.
                outage = is_retryable_result(result) and not is_lookup_unavailable(result)
                if confirmed or is_global_code_rejection(result) or outage:
                    break
        finally:
            self._jobs.release(job)

        if is_global_code_rejection(result):
            # The reason as a code: the bot words it in the member's language.
            return {"status": CHECK_REJECTED, "errorCode": result.get("error_code")}
        if is_retryable_result(result):
            return {"status": CHECK_UNREACHABLE}
        if not confirmed:
            return {"status": CHECK_UNCONFIRMED, "tried": tried}

        is_new, _ = await self._gift_code_service.add_submitted_gift_code(gift_code)
        logger.info(
            "User %s entered gift code '%s' in guild %s (new=%s, probe=%s)",
            requester_id, gift_code, guild_id, is_new,
            result.get("error_code") or result.get("status_category"),
        )
        self._ensure_pending_worker()
        return {
            "status": CHECK_ACCEPTED,
            "ownReceived": str(probe_player.player_id) in owned_ids and result.get("status_category") == STATUS_SUCCESS,
            "targets": len(targets),
            "here": sum(1 for player in targets if getattr(player, "added_in_guild_id", None) == guild_id),
            # Whether the run has anyone left to ask about here: without one it posts no summary.
            "waitingHere": any(
                getattr(player, "added_in_guild_id", None) == guild_id
                and str(player.player_id) != str(probe_player.player_id)
                for player in targets
            ),
        }

    async def _handle_known_code(
        self, interaction: discord.Interaction, code_row: Any, guild_id: int, is_manager: bool, reply
    ) -> None:
        """A code the bot already has: members are told so, a manager runs it again."""
        gift_code = str(code_row.code)
        safe_code = gift_code.replace("`", "")
        status = getattr(code_row, "auto_redeem_status", None)
        own_result = tr(
            interaction,
            f"Your own result is under **My accounts** in {mention('gift')}.",
            f"Ваш результат можна побачити в розділі **Мої акаунти** в {mention('gift')}.",
        )
        if not is_manager and status == AUTO_REDEEM_REJECTED:
            # The game refused it for everyone: "already redeemed" would suggest it worked.
            await reply(
                problem_embed(
                    tr(interaction, "This code is no longer valid", "Цей код більше не діє"),
                    tr(
                        interaction,
                        f"The game refuses `{safe_code}` for every account: it has expired or its claim limit "
                        f"is reached. {own_result}",
                        f"Гра не приймає `{safe_code}` для жодного акаунта: його термін минув або ліміт вичерпано. "
                        f"{own_result}",
                    ),
                )
            )
            return
        if status == AUTO_REDEEM_PENDING or not is_manager:
            state = (
                tr(
                    interaction,
                    f"`{safe_code}` is being redeemed for everyone on the list right now.",
                    f"`{safe_code}` саме зараз активується для всіх зі списку.",
                )
                if status == AUTO_REDEEM_PENDING
                else tr(
                    interaction,
                    f"`{safe_code}` has been redeemed for everyone on the list.",
                    f"`{safe_code}` уже активовано для всіх зі списку.",
                )
            )
            await reply(
                self._build_status_embed(
                    title=tr(interaction, "The bot already has this code", "Бот уже має цей код"),
                    description=f"{state} {own_result}",
                    color=EmbedColors.INFO,
                )
            )
            return

        is_operator = self._access.is_super_admin(interaction.user.id)
        if self._remote_runs is not None:
            # The worker holds the runs: it checks again that none is going on for this code.
            rerun = await self._remote_runs.rerun(gift_code, guild_id, is_operator=is_operator)
        else:
            rerun = await self.rerun_known_code(code_row, guild_id, is_operator=is_operator)
        if rerun.status == RERUN_QUEUED:
            logger.info("User %s reopened gift code '%s' from guild %s", interaction.user.id, gift_code, guild_id)
        if rerun.status in (RERUN_BUSY, RERUN_RUNNING):
            await reply(self._busy_embed(gift_code, auto=True, locale=interaction))
        else:
            await reply(await self._rerun_embed(rerun, safe_code, guild_id, everyone=is_operator, locale=interaction))

    async def _rerun_embed(
        self, rerun: "CodeRerun", safe_code: str, guild_id: int, *, everyone: bool, locale=None
    ) -> discord.Embed:
        """The answer to a manager who runs a code again, about their server's accounts.

        ``everyone``: a bot owner's re-run is for the whole list.
        """
        missing, total = rerun.missing, rerun.total
        whose = (
            tr(locale, "on the gift-code list", "у списку подарункових кодів") if everyone
            else tr(locale, "of this server", "цього сервера")
        )
        # "8 of 63 accounts": the server's own ones need no word about whose they are.
        some = tr(
            locale,
            f"{missing} of {total} {'account' if total == 1 else 'accounts'}",
            f"{missing} з {plural_uk(total, 'акаунта', 'акаунтів', 'акаунтів')}",
        ) + (f" {whose}" if everyone else "")
        one_uk = missing % 10 == 1 and missing % 100 != 11
        if rerun.status == RERUN_NOT_NEEDED and not total:
            return problem_embed(
                tr(locale, "No accounts to redeem for", "Немає для кого активувати"),
                tr(
                    locale,
                    f"No account {whose} has codes on. Add Governor IDs with **Add my ID** in {mention('gift')}.",
                    f"Жоден акаунт {whose} не має увімкнених кодів. Додайте ID правителя кнопкою "
                    f"**Додати свій ID** у {mention('gift')}.",
                ),
            )
        if rerun.status == RERUN_NOT_NEEDED:
            return self._build_status_embed(
                title=tr(locale, "Everyone already has this code", "Цей код уже мають усі"),
                description=tr(
                    locale,
                    f"All {total} accounts {whose} with codes on have `{safe_code}`."
                    if total != 1 else f"The one account {whose} with codes on has `{safe_code}`.",
                    f"Усі акаунти {whose} з увімкненими кодами ({total}) мають `{safe_code}`.",
                ),
                color=EmbedColors.SUCCESS,
            )
        if rerun.status == RERUN_TOO_SOON:
            wait = tr_count(
                locale, max(1, round(rerun.wait_seconds / 60)),
                ("minute", "minutes"), ("хвилину", "хвилини", "хвилин"),
            )
            return problem_embed(
                tr(locale, "This code ran less than an hour ago", "Цей код запускали менше години тому"),
                tr(
                    locale,
                    f"You can run `{safe_code}` again in about {wait}.",
                    f"Знову запустити `{safe_code}` можна приблизно за {wait}.",
                ),
            )
        if rerun.status == RERUN_EXPIRED:
            return problem_embed(
                tr(locale, "The code has expired", "Термін дії коду минув"),
                tr(
                    locale,
                    f"{some} did not get `{safe_code}`.",
                    f"{some} не {'отримав' if one_uk else 'отримали'} `{safe_code}`.",
                ),
            )
        if rerun.status != RERUN_QUEUED:
            return failure_embed(
                tr(locale, "Could not run the code again", "Не вдалося запустити код ще раз"),
                tr(locale, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
            )
        minutes = tr_count(locale, rerun.minutes, ("minute", "minutes"), ("хвилина", "хвилини", "хвилин"))
        return self._build_status_embed(
            title=tr(locale, "Running the code again", "Код запущено ще раз"),
            description=tr(
                locale,
                f"{some} {'does' if missing == 1 else 'do'} not have `{safe_code}` yet. "
                f"The bot is redeeming it for {'that account' if missing == 1 else 'them'}, about {minutes}. ",
                f"{some} ще не {'має' if one_uk else 'мають'} `{safe_code}`. "
                f"Бот активує його для {'цього акаунта' if missing == 1 else 'них'}, це приблизно {minutes}. ",
            )
            + await self._summary_place(guild_id, locale),
            color=EmbedColors.SUCCESS,
        )

    async def rerun_known_code(self, code_row: Any, guild_id: int, *, is_operator: bool) -> "CodeRerun":
        """Run a finished code again for a server's accounts that do not have it (managers).

        The run itself is the ordinary automatic one and covers every account without a
        stored result, as any run does. What belongs to the server that asked: the
        count it is told, a second try for its accounts whose earlier failure looked
        final (a fixed Governor ID, a Town Center that has grown since), and a fresh
        summary in its channel. An operator's re-run does all of that for every account.
        """
        gift_code = str(code_row.code)
        targets = await self._player_registry_service.get_auto_redeem_targets()
        if not is_operator:
            targets = [player for player in targets if getattr(player, "added_in_guild_id", None) == guild_id]
        redeemed = await self._gift_code_service.get_redeemed_players(None, gift_code)
        missing = [player for player in targets if str(player.player_id) not in redeemed]
        if not missing:
            return CodeRerun(RERUN_NOT_NEEDED, total=len(targets))
        if self._has_expired(code_row):
            return CodeRerun(RERUN_EXPIRED, missing=len(missing), total=len(targets))
        key = CodeJobGuard.key(gift_code)
        if not is_operator:
            wait = await self._manager_rerun_wait(key, gift_code, guild_id)
            if wait > 0:
                # Every server shares one queue: a server re-running a code over and
                # over would hold up new codes for everyone else. The hour is the
                # server's own, so it neither waits for another server nor shows it
                # when it ran the code.
                return CodeRerun(RERUN_TOO_SOON, missing=len(missing), total=len(targets), wait_seconds=wait)
        if self._closing or not await self._reopen_code(code_row):
            return CodeRerun(RERUN_UNAVAILABLE, missing=len(missing), total=len(targets))
        # None stands for every server: an operator's re-run retries everyone.
        self._retry_failed.setdefault(key, set()).add(None if is_operator else guild_id)
        if not is_operator:
            self._last_manager_rerun[(key, guild_id)] = time.monotonic()
            await self._remember_manager_rerun(gift_code, guild_id)
        self._rerun_guilds.setdefault(key, set()).add(guild_id)
        channel_id = await self._gift_channel_id(guild_id)
        if channel_id:
            # This server gets a fresh summary instead of an edit of the original one.
            (await self._load_announcements(gift_code)).pop(channel_id, None)
        self._ensure_pending_worker()
        return CodeRerun(
            RERUN_QUEUED,
            missing=len(missing),
            total=len(targets),
            run_seconds=self._redemption.estimate_seconds(len(missing)),
        )

    @staticmethod
    def _has_expired(code_row: Any) -> bool:
        expires_at = getattr(code_row, "expires_at", None)
        if not isinstance(expires_at, datetime):
            return False
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        return expires_at <= datetime.now(UTC)

    async def _manager_rerun_wait(self, key: str, gift_code: str, guild_id: int) -> float:
        """Seconds until this server's managers may run the code again (0: now).

        The server's last run is known from memory and from the database: the stored
        time survives a restart and is what the web site shows.
        """
        wait = 0.0
        last_rerun = self._last_manager_rerun.get((key, guild_id))
        if last_rerun is not None:
            wait = self.MANAGER_RERUN_INTERVAL_SECONDS - (time.monotonic() - last_rerun)
        stored = None
        read = getattr(self._gift_code_service, "get_manager_rerun", None)
        if callable(read):
            try:
                stored = await read(gift_code, guild_id)
            except Exception:
                # The limit still holds in memory for as long as the bot runs.
                logger.warning("Could not read the re-run time of gift code %s", gift_code, exc_info=True)
        if isinstance(stored, datetime):
            if stored.tzinfo is None:
                stored = stored.replace(tzinfo=UTC)
            since = (datetime.now(UTC) - stored).total_seconds()
            wait = max(wait, self.MANAGER_RERUN_INTERVAL_SECONDS - since)
        return max(0.0, wait)

    async def _remember_manager_rerun(self, gift_code: str, guild_id: int) -> None:
        mark = getattr(self._gift_code_service, "mark_manager_rerun", None)
        if not callable(mark):
            return
        try:
            await mark(gift_code, guild_id)
        except Exception:
            # The run is queued either way; the limit still holds in memory.
            logger.warning("Could not store the re-run time of gift code %s", gift_code, exc_info=True)

    async def request_rerun(self, gift_code: str, guild_id: int, *, is_operator: bool) -> "CodeRerun":
        """A manager asks, by the code's name, to run a code the bot has again.

        What ``/giftadmin redeem`` does for a known code, for a caller without a Discord
        interaction (the web site). A code the bot does not know is not checked here:
        handing the bot a new code stays in Discord.
        """
        gift_code = (gift_code or "").strip()
        if not GIFT_CODE_PATTERN.fullmatch(gift_code):
            return CodeRerun(RERUN_UNKNOWN)
        if self._remote_runs is not None:
            return await self._remote_runs.rerun(gift_code, guild_id, is_operator=is_operator)
        if self._closing:
            return CodeRerun(RERUN_UNAVAILABLE)
        if self._jobs.get(gift_code) is not None:
            return CodeRerun(RERUN_BUSY)
        known = await self._gift_code_service.get_gift_code(gift_code)
        if known is None:
            return CodeRerun(RERUN_UNKNOWN)
        if getattr(known, "auto_redeem_status", None) == AUTO_REDEEM_PENDING:
            return CodeRerun(RERUN_RUNNING)
        rerun = await self.rerun_known_code(known, guild_id, is_operator=is_operator)
        if rerun.status == RERUN_QUEUED:
            logger.info("Gift code '%s' reopened for guild %s from the web site", gift_code, guild_id)
        return rerun

    # Players a run must have tried before its own speed says when it ends.
    MEASURED_SPEED_MIN_PLAYERS = 20

    def _estimate_finish(self, total: int, results: list[dict], started_at: float | None) -> int | None:
        """Unix time the run should finish: by its own speed so far, or the usual one at its start."""
        remaining = total - len(results)
        if remaining <= 0 or started_at is None:
            return None
        attempted = sum(1 for result in results if result.get("redemption_attempted"))
        now = time.time()
        if attempted >= self.MEASURED_SPEED_MIN_PLAYERS:
            return int(now + remaining * max(0.0, now - started_at) / attempted)
        return int(now + self._redemption.estimate_seconds(remaining))
