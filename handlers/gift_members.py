"""Gift codes for members: the ``/gift`` panel, "My accounts", the active codes and
entering a code (members' **Submit a code** and the managers' ``/giftadmin redeem``).

Part of ``GiftCodeHandler`` (see ``handlers.gift_code_handler``).
"""

import logging
import time
from dataclasses import dataclass
from datetime import datetime, UTC
from typing import TYPE_CHECKING, Any
from collections.abc import Sequence

import discord

from handlers.gift_panel import AddPlayerModal, GiftPanelView, build_panel_embed
from handlers.i18n import locale_of, is_ukrainian, plural_uk, tr, tr_count
from handlers.permissions import interaction_guild_id, send_denied
from handlers.ui import EmbedColors, OwnedView
from services.gift_redemption_service import (
    ALREADY_REDEEMED_ERROR_CODES,
    JOB_AUTO,
    STATUS_ALREADY_REDEEMED,
    STATUS_SUCCESS,
    CodeJobGuard,
    RedemptionJob,
    is_global_code_rejection,
    is_retryable_result,
)
from services.gift_code_service import MANAGER_RERUN_INTERVAL_SECONDS
from services.leaderboard_service import town_center_name
from services.public_signup import is_public_account
from handlers.gift_common import (
    ACCOUNT_ERROR_HINTS,
    ACCOUNT_ERROR_HINTS_UK,
    AUTO_REDEEM_PENDING,
    AUTO_REDEEM_REJECTED,
    CODE_VALID_ERROR_CODES,
    EMBED_FIELD_LIMIT,
    GIFT_CODE_PATTERN,
    JOB_PROBE,
    REDEEM_HOW_TO,
    REDEEM_HOW_TO_UK,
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


class MyAccountsView(OwnedView):
    """A member's own accounts in one private message: add one, switch its codes off or on, remove it.

    ``locale`` is the member's Discord language (``handlers.i18n``).
    """

    # Discord allows 25 options in a menu.
    MENU_LIMIT = 25
    PANEL_TIMEOUT_SECONDS = 600.0

    def __init__(self, handler: "GiftCodeHandler", author_id: int, entries: Sequence[Any], locale=None):
        super().__init__(author_id, timeout=self.PANEL_TIMEOUT_SECONDS)
        self.handler = handler
        self.entries = list(entries)
        self.locale = locale
        self.selected_id: str | None = None
        self.account_select.placeholder = tr(locale, "Choose an account", "Виберіть акаунт")
        self.add_button.label = tr(locale, "Add my ID", "Додати свій ID")
        self.remove_button.label = tr(locale, "Remove", "Вилучити")
        self.refresh()

    @property
    def shown(self) -> list[Any]:
        return self.entries[: self.MENU_LIMIT]

    @property
    def selected(self) -> Any:
        return next((entry for entry in self.shown if str(entry.player_id) == self.selected_id), None)

    def refresh(self) -> None:
        shown = self.shown
        if self.selected is None:
            self.selected_id = str(shown[0].player_id) if shown else None
        # A menu needs at least one option, and one account needs no menu.
        self.remove_item(self.account_select)
        if len(shown) > 1:
            self.account_select.options = [
                discord.SelectOption(
                    label=f"{entry.player_name or tr(self.locale, 'Unnamed player', 'Гравець без імені')} · {entry.player_id}"[:100],
                    value=str(entry.player_id),
                    description=(
                        tr(self.locale, "Codes on", "Коди увімк.") if entry.enabled
                        else tr(self.locale, "Codes off", "Коди вимк.")
                    ),
                    default=str(entry.player_id) == self.selected_id,
                )
                for entry in shown
            ]
            self.add_item(self.account_select)
        entry = self.selected
        self.toggle_button.disabled = self.remove_button.disabled = entry is None
        paused = entry is not None and not entry.enabled
        self.toggle_button.label = (
            tr(self.locale, "Switch codes on", "Увімкнути коди") if paused
            else tr(self.locale, "Switch codes off", "Вимкнути коди")
        )
        self.toggle_button.style = discord.ButtonStyle.success if paused else discord.ButtonStyle.secondary

    async def build_embed(self) -> discord.Embed:
        return await self.handler._build_my_accounts_embed(
            self.entries, selected_id=self.selected_id if len(self.shown) > 1 else None, locale=self.locale
        )

    async def reload(self) -> None:
        """Read the accounts again and redraw (after an account was added or removed)."""
        self.entries = list(await self.handler._player_registry_service.list_owned_entries(self.author_id))
        self.refresh()
        if self.message is None or self.is_finished():
            return
        try:
            await self.message.edit(embed=await self.build_embed(), view=self)
        except discord.HTTPException:
            logger.debug("Could not redraw the accounts panel", exc_info=True)

    @discord.ui.select(placeholder="Choose an account", row=0)
    async def account_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        self.selected_id = select.values[0]
        self.refresh()
        await interaction.response.defer()
        self.message = await interaction.edit_original_response(embed=await self.build_embed(), view=self)

    @discord.ui.button(label="Add my ID", style=discord.ButtonStyle.success, row=1)
    async def add_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(AddPlayerModal(self.handler, after=self.reload, locale=interaction))

    @discord.ui.button(label="Switch codes off", style=discord.ButtonStyle.secondary, row=1)
    async def toggle_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handler._toggle_own_account(interaction, self)

    @discord.ui.button(label="Remove", style=discord.ButtonStyle.danger, row=1)
    async def remove_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        entry = self.selected
        if entry is None:
            await interaction.response.send_message(
                tr(interaction, "Choose an account first.", "Спершу виберіть акаунт."), ephemeral=True
            )
            return
        await self.handler._request_remove(interaction, entry, on_removed=self.reload)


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
    MY_ACCOUNTS_LISTED = 10
    ACTIVE_CODES_LISTED = 20

    # --------------------------------------------------------- active codes

    async def _handle_active_codes(self, interaction: discord.Interaction) -> None:
        """Privately list the codes that work right now, as copyable lines."""
        await interaction.response.defer(thinking=True, ephemeral=True)

        try:
            response = await self._gift_code_service.get_available_gift_codes()

            if not response.get("success"):
                embed = self._build_status_embed(
                    title=tr(interaction, "❌ Could not fetch the gift codes", "❌ Не вдалося отримати подарункові коди"),
                    description=tr(
                        interaction,
                        "The gift code list is unavailable right now. Try again in a few minutes.",
                        "Список подарункових кодів зараз недоступний. Спробуйте за кілька хвилин.",
                    ),
                    color=EmbedColors.ERROR,
                )
                embed.add_field(
                    name=tr(interaction, "Details", "Подробиці"),
                    value=str(response.get("message", "Unknown error"))[:1024],
                    inline=False,
                )
                await interaction.followup.send(embed=embed, ephemeral=True)
                return

            codes = [code for code in response.get("data", []) if isinstance(code, dict) and code.get("code")]
            self._remember_active_codes(codes)

            if not codes:
                await interaction.followup.send(
                    embed=self._build_status_embed(
                        title=tr(interaction, "📋 No active gift codes", "📋 Немає активних подарункових кодів"),
                        description=tr(
                            interaction,
                            "No gift code works right now.",
                            "Зараз не діє жоден подарунковий код.",
                        ),
                        color=EmbedColors.INFO,
                    ),
                    ephemeral=True,
                )
                return

            shown = codes[: self.ACTIVE_CODES_LISTED]
            await interaction.followup.send(
                # Plain inline-code lines are easy to copy on mobile.
                content="\n".join(f"`{str(code['code']).replace('`', '')[:100]}`" for code in shown),
                embed=self._build_active_codes_embed(shown, total=len(codes), locale=interaction),
                ephemeral=True,
            )

        except Exception as e:
            logger.error(f"Error listing gift codes: {e}", exc_info=True)
            await interaction.followup.send(
                embed=self._build_status_embed(
                    title=tr(interaction, "❌ Something went wrong", "❌ Щось пішло не так"),
                    description=tr(
                        interaction,
                        "Could not show the gift codes. Try again in a minute.",
                        "Не вдалося показати подарункові коди. Спробуйте ще раз за хвилину.",
                    ),
                    color=EmbedColors.ERROR,
                ),
                ephemeral=True,
            )

    @staticmethod
    def _build_active_codes_embed(codes: Sequence[dict], *, total: int, locale=None) -> discord.Embed:
        embed = discord.Embed(
            title=tr(locale, "🎁 Active gift codes", "🎁 Активні подарункові коди"),
            color=EmbedColors.INFO,
            description=tr(
                locale,
                "Accounts on the gift-code list get these automatically; nothing to do.\n" + REDEEM_HOW_TO,
                "Акаунти зі списку подарункових кодів отримують їх самі, нічого робити не треба.\n"
                + REDEEM_HOW_TO_UK,
            ),
        )
        for code in codes:
            expiry = tr(locale, "Expiry not stated", "Термін дії не вказано")
            if code.get("expiresAt"):
                try:
                    dt = datetime.fromisoformat(code["expiresAt"].replace("Z", "+00:00"))
                    stamp = f"<t:{int(dt.timestamp())}:R>"
                    expiry = tr(locale, f"Expires {stamp}", f"Діє до {stamp}")
                except (ValueError, TypeError, AttributeError):
                    pass
            embed.add_field(name=str(code["code"])[:256], value=expiry, inline=False)
        if total > len(codes):
            embed.set_footer(
                text=tr(locale, f"Showing {len(codes)} of {total} codes", f"Показано {len(codes)} з {total} кодів")
            )
        return embed

    # ------------------------------------------------------------------ panel

    async def _reject_banned(self, interaction: discord.Interaction) -> bool:
        """Buttons bypass the command tree's ban check, so panels repeat it; True when rejected."""
        if not self._access.is_banned(interaction.user.id):
            return False
        await send_denied(interaction, tr(interaction, "You can't use this bot.", "Ви не можете користуватися цим ботом."))
        return True

    async def _handle_gift(self, interaction: discord.Interaction) -> None:
        """``/gift``: the gift-code panel, shown privately to whoever asked."""
        guild_id = interaction_guild_id(interaction)
        if guild_id is None:
            await send_denied(interaction, tr(interaction, "Use /gift in a server.", "Скористайтеся /gift на сервері."))
            return
        # Private, so it is in the member's language; the posted panel stays English.
        await interaction.response.send_message(
            embed=build_panel_embed(self._max_self_registered, interaction),
            view=GiftPanelView(self, guild_id, locale=interaction),
            ephemeral=True,
        )

    async def post_panel(self, channel: Any) -> None:
        """Post the permanent panel in ``channel``; raises ``discord.HTTPException`` when it cannot.

        The one way to post it is **Post the gift-code panel** in ``/settings``, which
        posts it in the server's gift-code channel.
        """
        guild_id = getattr(getattr(channel, "guild", None), "id", None)
        await channel.send(embed=build_panel_embed(self._max_self_registered), view=GiftPanelView(self, guild_id))

    # ------------------------------------------------------------ my accounts

    async def _handle_my_accounts(self, interaction: discord.Interaction) -> None:
        """The caller's own accounts with their latest results and the controls to manage them."""
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            entries = await self._player_registry_service.list_owned_entries(interaction.user.id)
            view = MyAccountsView(self, interaction.user.id, entries, locale=locale_of(interaction))
            embed = await view.build_embed()
        except Exception:
            logger.exception("Could not show the accounts of user %s", interaction.user.id)
            await interaction.followup.send(
                embed=self._build_status_embed(
                    title=tr(interaction, "❌ Could not load your accounts", "❌ Не вдалося завантажити ваші акаунти"),
                    description=tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
                    color=EmbedColors.ERROR,
                ),
                ephemeral=True,
            )
            return
        view.message = await interaction.followup.send(embed=embed, view=view, ephemeral=True, wait=True)

    async def _build_my_accounts_embed(
        self, entries: Sequence[Any], *, selected_id: str | None = None, locale=None
    ) -> discord.Embed:
        """The accounts with the result of the latest codes; ``selected_id`` marks the chosen one."""
        title = tr(locale, "🎁 My accounts", "🎁 Мої акаунти")
        if not entries:
            return self._build_status_embed(
                title=title,
                description=tr(
                    locale,
                    "You have not added an account yet. Press **Add my ID** and enter your Governor ID: "
                    "new codes are then redeemed for you automatically, starting with the ones active now.",
                    "Ви ще не додали жодного акаунта. Натисніть **Додати свій ID** і введіть ID правителя: "
                    "нові коди активуватимуться для вас самі, починаючи з тих, що діють зараз.",
                ),
                color=EmbedColors.INFO,
            )
        shown = list(entries)[: self.MY_ACCOUNTS_LISTED]
        codes = [
            str(code.code) for code in await self._gift_code_service.get_recent_gift_codes(self.MY_ACCOUNTS_CODES)
        ]
        rows = await self._gift_code_service.get_redemption_rows(codes, [str(entry.player_id) for entry in shown])
        outcomes: dict[tuple[str, str], tuple[int, str]] = {}
        for row in rows:
            if row.success:
                outcome = (3, tr(locale, "✅ redeemed", "✅ активовано"))
            elif row.error_code in ALREADY_REDEEMED_ERROR_CODES:
                # The account had it already: done, not a failure (the site says the same).
                outcome = (2, tr(locale, "☑️ already had it", "☑️ вже мав"))
            else:
                hints = ACCOUNT_ERROR_HINTS_UK if is_ukrainian(locale) else ACCOUNT_ERROR_HINTS
                hint = hints.get(str(row.error_code or ""), tr(locale, "not redeemed", "не активовано"))
                outcome = (1, f"❌ {hint}")
            key = (str(row.gift_code), str(row.player_id))
            if key not in outcomes or outcome[0] >= outcomes[key][0]:
                outcomes[key] = outcome
        count = tr_count(locale, len(entries), ("account", "accounts"), ("акаунт", "акаунти", "акаунтів"))
        embed = discord.Embed(
            title=title,
            description=tr(
                locale,
                f"You have {count} on the gift-code list.",
                f"У списку подарункових кодів у вас {count}.",
            ),
            color=EmbedColors.INFO,
        )
        no_result = tr(locale, "— no result yet", "— результату ще немає")
        public_paused = await self._public_codes_paused(shown)
        for entry in shown:
            active = bool(entry.enabled)
            details = [f"`{entry.player_id}`"]
            if entry.kingdom:
                kingdom = discord.utils.escape_markdown(str(entry.kingdom))[:20]
                details.append(tr(locale, f"Kingdom {kingdom}", f"Королівство {kingdom}"))
            if active and public_paused and is_public_account(entry):
                details.append(tr(locale, "⏸️ codes paused by the bot owners", "⏸️ коди призупинили власники бота"))
            else:
                details.append(
                    tr(locale, "✅ codes on", "✅ коди увімк.") if active else tr(locale, "⏸️ codes off", "⏸️ коди вимк.")
                )
            lines = [" · ".join(details)]
            lines.extend(
                f"`{code[:40]}` {outcomes.get((code, str(entry.player_id)), (0, no_result))[1]}"
                for code in codes
            )
            marker = "▸ " if selected_id is not None and str(entry.player_id) == selected_id else ""
            name = entry.player_name or tr(locale, "Unnamed player", "Гравець без імені")
            embed.add_field(
                name=(marker + discord.utils.escape_markdown(str(name)))[:256],
                value="\n".join(lines)[:EMBED_FIELD_LIMIT],
                inline=False,
            )
        footer = tr(
            locale,
            "Codes off? Check the Governor ID in game, then press Switch codes on.",
            "Коди вимкнено? Перевірте ID правителя в грі, тоді натисніть «Увімкнути коди».",
        )
        if len(entries) > len(shown):
            # Members see the rest of their accounts on the site; the roster is the managers'.
            footer = (
                tr(
                    locale,
                    f"Showing {len(shown)} of {len(entries)} accounts; all of them are under My accounts on the web site. ",
                    f"Показано {len(shown)} з {len(entries)}; усі акаунти є в розділі «Мої акаунти» на сайті. ",
                )
                + footer
            )
        embed.set_footer(text=footer)
        return embed

    async def _public_codes_paused(self, entries: Sequence[Any]) -> bool:
        """Whether the owners have paused the public sign-up's codes, for a list that has such accounts."""
        read = getattr(self._player_registry_service, "get_public_signup_state", None)
        if not callable(read) or not any(is_public_account(entry) for entry in entries):
            return False
        return not (await read()).redeem

    async def _toggle_own_account(self, interaction: discord.Interaction, view: MyAccountsView) -> None:
        """Pause or resume the account chosen in "My accounts"."""
        entry = view.selected
        if entry is None:
            await interaction.response.send_message(
                tr(interaction, "Choose an account first.", "Спершу виберіть акаунт."), ephemeral=True
            )
            return
        if not await self._may_manage_entry(interaction, entry):
            await send_denied(interaction, self._toggle_denied(interaction))
            return
        # Acknowledge before the database write (Discord's 3-second deadline).
        await interaction.response.defer()
        if await self._player_registry_service.get_entry(entry.player_id) is None:
            await view.reload()
            await interaction.followup.send(
                tr(
                    interaction,
                    "This account is no longer on the gift-code list.",
                    "Цього акаунта вже немає в списку подарункових кодів.",
                ),
                ephemeral=True,
            )
            return
        new_state = not entry.enabled
        await self._player_registry_service.set_players_enabled([entry.player_id], new_state)
        entry.enabled = new_state
        if new_state:
            # A resumed account gets the codes that are active right now.
            await self._catch_up_new_accounts()
        view.refresh()
        await interaction.edit_original_response(embed=await view.build_embed(), view=view)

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
                f"You just submitted a code. Try again in {seconds} s.",
                f"Ви щойно надіслали код. Спробуйте ще раз за {seconds} с.",
            )
        self._submit_times = [entry for entry in self._submit_times if now - entry[0] < 3600]
        if sum(1 for _, user, _ in self._submit_times if user == user_id) >= self.SUBMIT_USER_MAX_PER_HOUR:
            return tr(
                locale,
                "You have submitted several codes in the last hour. Try again later.",
                "За останню годину ви надіслали кілька кодів. Спробуйте пізніше.",
            )
        if (
            guild_id is not None
            and sum(1 for _, _, guild in self._submit_times if guild == guild_id) >= self.SUBMIT_GUILD_MAX_PER_HOUR
        ):
            return tr(
                locale,
                "This server submitted many codes in the last hour. Try again later.",
                "Цей сервер надіслав багато кодів за останню годину. Спробуйте пізніше.",
            )
        if len(self._submit_times) >= self.SUBMIT_MAX_PER_HOUR:
            return tr(
                locale,
                "Too many codes were submitted in the last hour. Try again later.",
                "За останню годину надіслано забагато кодів. Спробуйте пізніше.",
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
                "The summary is posted in the gift-code channel when it finishes.",
                f"`{gift_code}` саме зараз активується для всіх акаунтів зі списку. "
                "Коли закінчиться, підсумок з'явиться в каналі подарункових кодів.",
            )
        else:
            description = tr(
                locale,
                f"Somebody else is checking `{gift_code}` right now. Try again in a moment.",
                f"Хтось інший саме перевіряє `{gift_code}`. Спробуйте ще раз за мить.",
            )
        return self._build_status_embed(
            title=tr(locale, "⏳ Already in progress", "⏳ Уже виконується"),
            description=description,
            color=EmbedColors.WARNING,
        )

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
            return tr(locale, f"The summary is posted in <#{channel_id}>.", f"Підсумок буде в <#{channel_id}>.")
        return tr(
            locale,
            "This server has no gift-code channel, so no summary is posted here; a server manager can "
            "pick one in `/settings`. Your own result is under **My accounts**.",
            "На цьому сервері немає каналу подарункових кодів, тож підсумку тут не буде; менеджер сервера "
            "може вибрати канал у `/settings`. Ваш власний результат — у розділі **Мої акаунти**.",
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

        async def reply(title: str, description: str, color: discord.Color) -> None:
            # Titles and descriptions come in the member's language (``tr(interaction, ...)``).
            await interaction.followup.send(
                embed=self._build_status_embed(title=title, description=description, color=color), ephemeral=True
            )

        gift_code = (raw_code or "").strip()
        if not GIFT_CODE_PATTERN.fullmatch(gift_code):
            await reply(
                tr(interaction, "❌ That does not look like a gift code", "❌ Це не схоже на подарунковий код"),
                tr(
                    interaction,
                    "Enter the code exactly as published: up to 64 characters, no spaces.",
                    "Введіть код точно так, як його опублікували: до 64 символів, без пробілів.",
                ),
                EmbedColors.ERROR,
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
                await interaction.followup.send(embed=self._job_busy_embed(running, interaction), ephemeral=True)
                return
            known = await self._gift_code_service.get_gift_code(gift_code)
            if known is not None:
                await self._handle_known_code(interaction, known, guild_id, is_manager, reply)
                return
            if not is_manager:
                refusal = self._claim_submit_slot(interaction.user.id, guild_id, interaction)
                if refusal is not None:
                    await reply(tr(interaction, "⏳ Slow down", "⏳ Не так швидко"), refusal, EmbedColors.WARNING)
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
            await reply(
                tr(interaction, "❌ Could not check the code", "❌ Не вдалося перевірити код"),
                tr(interaction, "Something went wrong. Try again in a minute.", "Щось пішло не так. Спробуйте ще раз за хвилину."),
                EmbedColors.ERROR,
            )

    @staticmethod
    async def _reply_restarting(interaction: discord.Interaction, reply) -> None:
        await reply(
            tr(interaction, "⏳ Restarting", "⏳ Перезапуск"),
            tr(interaction, "The bot is restarting. Try again in a minute.", "Бот перезапускається. Спробуйте ще раз за хвилину."),
            EmbedColors.WARNING,
        )

    async def _reply_to_check(
        self, interaction: discord.Interaction, reply, check: dict[str, Any], gift_code: str, guild_id: int
    ) -> None:
        """Tell the member what the check of their code found (``check_new_code``)."""
        safe_code = gift_code.replace("`", "")
        status = check.get("status")
        # The gift-code server's own reason, as it gave it (English).
        message = discord.utils.escape_markdown(str(check.get("message") or "The code was rejected."))[:300]
        not_checked = tr(interaction, "⚠️ Could not check the code", "⚠️ Не вдалося перевірити код")
        accounts = ("account", "accounts"), ("акаунт", "акаунти", "акаунтів")
        if status == CHECK_BUSY:
            await interaction.followup.send(
                embed=self._busy_embed(gift_code, auto=bool(check.get("auto")), locale=interaction), ephemeral=True
            )
        elif status == CHECK_RESTARTING:
            await self._reply_restarting(interaction, reply)
        elif status == CHECK_NOBODY:
            await reply(
                tr(interaction, "ℹ️ Nobody to redeem for", "ℹ️ Немає для кого активувати"),
                tr(
                    interaction,
                    "No account is on the gift-code list yet. Press **Add my ID** in `/gift` first.",
                    "У списку подарункових кодів ще немає жодного акаунта. Спершу натисніть **Додати свій ID** у `/gift`.",
                ),
                EmbedColors.INFO,
            )
        elif status == CHECK_REJECTED:
            await reply(
                tr(interaction, "❌ The code does not work", "❌ Код не діє"), f"`{safe_code}`: {message}", EmbedColors.ERROR
            )
        elif status == CHECK_UNREACHABLE:
            await reply(
                not_checked,
                tr(
                    interaction,
                    "The gift-code server is not answering right now. Try again in a few minutes.",
                    "Сервер подарункових кодів зараз не відповідає. Спробуйте за кілька хвилин.",
                ),
                EmbedColors.WARNING,
            )
        elif status == CHECK_UNCONFIRMED:
            await reply(
                not_checked,
                tr(
                    interaction,
                    f"The test accounts could not use `{safe_code}` ({message}), so the code is not confirmed "
                    "and was not queued. Check the spelling and try again.",
                    f"Тестові акаунти не змогли використати `{safe_code}` ({message}), тож код не підтверджено "
                    "і в чергу не додано. Перевірте написання й спробуйте ще раз.",
                ),
                EmbedColors.WARNING,
            )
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
                    f"for everyone on the gift-code list, {here} of this server among them",
                    f"для всіх у списку подарункових кодів, серед них {here} цього сервера",
                )
            await reply(
                tr(interaction, "✅ Code accepted — thank you!", "✅ Код прийнято — дякуємо!"),
                tr(
                    interaction,
                    f"`{safe_code}` works.{own_note} It is now being redeemed {reach}. ",
                    f"`{safe_code}` діє.{own_note} Зараз він активується {reach}. ",
                )
                + (await self._summary_place(guild_id, interaction) if check.get("waitingHere", True) else ""),
                EmbedColors.SUCCESS,
            )
        else:
            # The worker did not answer in time: the check may still run, so say nothing of the code.
            await reply(
                not_checked,
                tr(
                    interaction,
                    "The code could not be checked right now. Try again in a few minutes.",
                    "Зараз не вдалося перевірити код. Спробуйте за кілька хвилин.",
                ),
                EmbedColors.WARNING,
            )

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
            confirmed, probe_player, result = False, probe_players[0], {}
            for probe_player in probe_players:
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
                # A rejected code or an outage says the same for every account.
                if confirmed or is_global_code_rejection(result) or is_retryable_result(result):
                    break
        finally:
            self._jobs.release(job)

        message = str(result.get("message") or "The code was rejected.")
        if is_global_code_rejection(result):
            return {"status": CHECK_REJECTED, "message": message}
        if is_retryable_result(result):
            return {"status": CHECK_UNREACHABLE}
        if not confirmed:
            return {"status": CHECK_UNCONFIRMED, "message": message}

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
        known_title = tr(interaction, "ℹ️ The bot already has this code", "ℹ️ Бот уже має цей код")
        own_result = tr(
            interaction,
            "Your own result is under **My accounts** in `/gift`.",
            "Ваш власний результат — у розділі **Мої акаунти** в `/gift`.",
        )
        if getattr(code_row, "auto_redeem_status", None) == AUTO_REDEEM_PENDING:
            await reply(
                known_title,
                tr(
                    interaction,
                    f"`{safe_code}` is being redeemed for everyone on the list right now. ",
                    f"`{safe_code}` саме зараз активується для всіх зі списку. ",
                )
                + own_result,
                EmbedColors.INFO,
            )
            return
        if not is_manager and getattr(code_row, "auto_redeem_status", None) == AUTO_REDEEM_REJECTED:
            # The game refused it for everyone: "already redeemed" would suggest it worked.
            await reply(
                tr(interaction, "⛔ This code no longer works", "⛔ Цей код більше не діє"),
                tr(
                    interaction,
                    f"The game refuses `{safe_code}` for every account: it has expired, run out or is not valid. ",
                    f"Гра відмовляє в `{safe_code}` для всіх акаунтів: його термін минув, ліміт вичерпано або він недійсний. ",
                )
                + own_result,
                EmbedColors.WARNING,
            )
            return
        if not is_manager:
            await reply(
                known_title,
                tr(
                    interaction,
                    f"`{safe_code}` is already redeemed for everyone on the list. ",
                    f"`{safe_code}` уже активовано для всіх зі списку. ",
                )
                + own_result,
                EmbedColors.INFO,
            )
            return

        is_operator = self._access.is_super_admin(interaction.user.id)
        if self._remote_runs is not None:
            # The worker holds the runs: it checks again that none is going on for this code.
            rerun = await self._remote_runs.rerun(gift_code, guild_id, is_operator=is_operator)
        else:
            rerun = await self.rerun_known_code(code_row, guild_id, is_operator=is_operator)
        whose = (
            tr(interaction, "on the gift-code list", "у списку подарункових кодів") if is_operator
            else tr(interaction, "of this server", "цього сервера")
        )
        minutes_words = ("minute", "minutes"), ("хвилину", "хвилини", "хвилин")
        if rerun.status in (RERUN_BUSY, RERUN_RUNNING):
            await interaction.followup.send(embed=self._busy_embed(gift_code, auto=True, locale=interaction), ephemeral=True)
        elif rerun.status == RERUN_NOT_NEEDED and not rerun.total:
            await reply(
                tr(interaction, "ℹ️ No accounts to redeem for", "ℹ️ Немає акаунтів для активації"),
                tr(
                    interaction,
                    f"No account {whose} with codes on is waiting for `{safe_code}`. "
                    "Add Governor IDs with **Add my ID** in `/gift`.",
                    f"Жоден акаунт {whose} з увімкненими кодами не чекає на `{safe_code}`. "
                    "Додайте ID правителя кнопкою **Додати свій ID** у `/gift`.",
                ),
                EmbedColors.INFO,
            )
        elif rerun.status == RERUN_NOT_NEEDED:
            await reply(
                tr(interaction, "✅ Everyone already has this code", "✅ Цей код уже мають усі"),
                tr(
                    interaction,
                    f"All {rerun.total} accounts {whose} with codes on have `{safe_code}`."
                    if rerun.total != 1 else f"The one account {whose} with codes on has `{safe_code}`.",
                    f"Усі акаунти {whose} з увімкненими кодами ({rerun.total}) мають `{safe_code}`.",
                ),
                EmbedColors.SUCCESS,
            )
        elif rerun.status == RERUN_TOO_SOON:
            wait = tr_count(interaction, max(1, round(rerun.wait_seconds / 60)), *minutes_words)
            await reply(
                tr(interaction, "⏳ Ran recently", "⏳ Нещодавно запускали"),
                tr(
                    interaction,
                    f"`{safe_code}` was run again less than an hour ago. Try again in about {wait}.",
                    f"`{safe_code}` запускали повторно менше години тому. Спробуйте ще раз приблизно за {wait}.",
                ),
                EmbedColors.WARNING,
            )
        elif rerun.status == RERUN_EXPIRED:
            await reply(
                tr(interaction, "⌛ The code has expired", "⌛ Термін дії коду минув"),
                tr(
                    interaction,
                    f"`{safe_code}` can no longer be redeemed: {rerun.missing} of {rerun.total} accounts {whose} "
                    "with codes on did not get it.",
                    f"`{safe_code}` більше не можна активувати: {rerun.missing} з {rerun.total} акаунтів {whose} "
                    "з увімкненими кодами його не отримали.",
                ),
                EmbedColors.WARNING,
            )
        elif rerun.status in (RERUN_UNAVAILABLE, RERUN_UNKNOWN):
            await reply(
                tr(interaction, "⚠️ Could not run the code again", "⚠️ Не вдалося запустити код ще раз"),
                tr(
                    interaction,
                    "The code could not be queued right now. Try again in a minute.",
                    "Зараз не вдалося поставити код у чергу. Спробуйте ще раз за хвилину.",
                ),
                EmbedColors.WARNING,
            )
        else:
            logger.info("User %s reopened gift code '%s' from guild %s", interaction.user.id, gift_code, guild_id)
            minutes = tr_count(interaction, rerun.minutes, *minutes_words)
            await reply(
                tr(interaction, "🎁 Running the code again", "🎁 Код запущено ще раз"),
                tr(
                    interaction,
                    f"`{safe_code}` is being redeemed for the {rerun.missing} of {rerun.total} accounts {whose} "
                    f"with codes on that do not have it yet — about {minutes}. ",
                    f"`{safe_code}` активується для {rerun.missing} з {rerun.total} акаунтів {whose} з увімкненими "
                    f"кодами, які його ще не мають, — приблизно {minutes}. ",
                )
                + await self._summary_place(guild_id, interaction),
                EmbedColors.SUCCESS,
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

    # --------------------------------------------------------------- rosters

    def _build_player_lines(self, players: Sequence[Any], locale=None) -> list[str]:
        """Format bounded, labeled roster rows with who added each; missing data stays unavailable."""
        lines = []
        unknown = tr(locale, "Unavailable", "Невідомо")
        for player in players:
            status = tr(locale, "Codes on", "Коди увімк.") if player.enabled else tr(locale, "Codes off", "Коди вимк.")
            name = discord.utils.escape_markdown(
                str(player.player_name or tr(locale, "Unnamed player", "Гравець без імені"))[:80]
            )
            kingdom = getattr(player, "kingdom", None) or unknown
            castle = getattr(player, "castle_level", None)
            castle = town_center_name(castle) or unknown
            owner = getattr(player, "added_by_user_id", None)
            owner_text = tr(locale, f" · added by <@{owner}>", f" · додав <@{owner}>") if owner else ""
            lines.append(
                f"**{name}** · `{player.player_id}` · {status}\n"
                + tr(
                    locale,
                    f"Kingdom: {kingdom} · Town Center: {castle}{owner_text}",
                    f"Королівство: {kingdom} · Ратуша: {castle}{owner_text}",
                )
            )
        return lines
