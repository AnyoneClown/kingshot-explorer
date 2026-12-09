"""Gift codes for members: the ``/gift`` panel, "My accounts", the active codes and
entering a code (members' **Submit a code** and the managers' ``/giftadmin redeem``).

Part of ``GiftCodeHandler`` (see ``handlers.gift_code_handler``).
"""

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, List, Sequence

import discord

from handlers.gift_panel import AddPlayerModal, GiftPanelView, build_panel_embed
from handlers.permissions import interaction_guild_id, send_denied
from handlers.setup_prompts import is_announcement_target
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
from services.kingshot_api import MIN_REQUEST_INTERVAL_SECONDS
from handlers.gift_common import (
    ACCOUNT_ERROR_HINTS,
    AUTO_REDEEM_PENDING,
    CODE_VALID_ERROR_CODES,
    EMBED_FIELD_LIMIT,
    GIFT_CODE_PATTERN,
    JOB_PROBE,
    REDEEM_HOW_TO,
)

if TYPE_CHECKING:
    from handlers.gift_code_handler import GiftCodeHandler

logger = logging.getLogger(__name__)


RERUN_QUEUED, RERUN_NOT_NEEDED, RERUN_TOO_SOON, RERUN_UNAVAILABLE = "queued", "not_needed", "too_soon", "unavailable"
# For a request that names the code (the web site): the bot does not have it, it is
# being redeemed for everyone right now, or somebody is checking it this moment.
RERUN_UNKNOWN, RERUN_RUNNING, RERUN_BUSY = "unknown", "running", "busy"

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


class MyAccountsView(OwnedView):
    """A member's own accounts in one private message: add one, pause or resume it, remove it."""

    # Discord allows 25 options in a menu.
    MENU_LIMIT = 25
    PANEL_TIMEOUT_SECONDS = 600.0

    def __init__(self, handler: "GiftCodeHandler", author_id: int, entries: Sequence[Any]):
        super().__init__(author_id, timeout=self.PANEL_TIMEOUT_SECONDS)
        self.handler = handler
        self.entries = list(entries)
        self.selected_id: str | None = None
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
                    label=f"{entry.player_name or 'Unnamed player'} · {entry.player_id}"[:100],
                    value=str(entry.player_id),
                    description="Receiving codes" if entry.enabled else "Paused",
                    default=str(entry.player_id) == self.selected_id,
                )
                for entry in shown
            ]
            self.add_item(self.account_select)
        entry = self.selected
        self.toggle_button.disabled = self.remove_button.disabled = entry is None
        paused = entry is not None and not entry.enabled
        self.toggle_button.label = "Resume" if paused else "Pause"
        self.toggle_button.style = discord.ButtonStyle.success if paused else discord.ButtonStyle.secondary

    async def build_embed(self) -> discord.Embed:
        return await self.handler._build_my_accounts_embed(
            self.entries, selected_id=self.selected_id if len(self.shown) > 1 else None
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
        await interaction.edit_original_response(embed=await self.build_embed(), view=self)

    @discord.ui.button(label="Add account", style=discord.ButtonStyle.success, row=1)
    async def add_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(AddPlayerModal(self.handler, after=self.reload))

    @discord.ui.button(label="Pause", style=discord.ButtonStyle.secondary, row=1)
    async def toggle_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handler._toggle_own_account(interaction, self)

    @discord.ui.button(label="Remove", style=discord.ButtonStyle.danger, row=1)
    async def remove_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        entry = self.selected
        if entry is None:
            await interaction.response.send_message("Choose an account first.", ephemeral=True)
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
                    title="❌ Could Not Fetch Gift Codes",
                    description="The gift code list is unavailable right now. Try again in a few minutes.",
                    color=EmbedColors.ERROR,
                )
                embed.add_field(name="Details", value=str(response.get("message", "Unknown error"))[:1024], inline=False)
                await interaction.followup.send(embed=embed, ephemeral=True)
                return

            codes = [code for code in response.get("data", []) if isinstance(code, dict) and code.get("code")]
            self._remember_active_codes(codes)

            if not codes:
                await interaction.followup.send(
                    embed=self._build_status_embed(
                        title="📋 No Active Gift Codes",
                        description="No currently active gift codes were found.",
                        color=EmbedColors.INFO,
                    ),
                    ephemeral=True,
                )
                return

            shown = codes[: self.ACTIVE_CODES_LISTED]
            await interaction.followup.send(
                # Plain inline-code lines are easy to copy on mobile.
                content="\n".join(f"`{str(code['code']).replace('`', '')[:100]}`" for code in shown),
                embed=self._build_active_codes_embed(shown, total=len(codes)),
                ephemeral=True,
            )

        except Exception as e:
            logger.error(f"Error listing gift codes: {e}", exc_info=True)
            await interaction.followup.send(
                embed=self._build_status_embed(
                    title="❌ Unexpected Error",
                    description="Could not show the gift codes. Try again in a minute.",
                    color=EmbedColors.ERROR,
                ),
                ephemeral=True,
            )

    @staticmethod
    def _build_active_codes_embed(codes: Sequence[dict], *, total: int) -> discord.Embed:
        embed = discord.Embed(
            title="🎁 Active Gift Codes",
            color=EmbedColors.INFO,
            description=(
                "Accounts on the gift-code list get these automatically; nothing to do.\n" + REDEEM_HOW_TO
            ),
        )
        for code in codes:
            expiry = "Expiration unavailable"
            if code.get("expiresAt"):
                try:
                    dt = datetime.fromisoformat(code["expiresAt"].replace("Z", "+00:00"))
                    expiry = f"Expires <t:{int(dt.timestamp())}:R>"
                except (ValueError, TypeError, AttributeError):
                    pass
            embed.add_field(name=str(code["code"])[:256], value=expiry, inline=False)
        if total > len(codes):
            embed.set_footer(text=f"Showing {len(codes)} of {total} codes")
        return embed

    # ------------------------------------------------------------------ panel

    async def _reject_banned(self, interaction: discord.Interaction) -> bool:
        """Buttons bypass the command tree's ban check, so panels repeat it; True when rejected."""
        if not self._access.is_banned(interaction.user.id):
            return False
        await send_denied(interaction, "You can't use this bot.")
        return True

    async def _handle_gift(self, interaction: discord.Interaction) -> None:
        """``/gift``: the gift-code panel, shown privately to whoever asked."""
        if interaction_guild_id(interaction) is None:
            await send_denied(interaction, "Use /gift in a server.")
            return
        await interaction.response.send_message(
            embed=build_panel_embed(self._max_self_registered), view=GiftPanelView(self), ephemeral=True
        )

    async def post_panel(self, channel: Any) -> None:
        """Post the permanent panel in ``channel``; raises ``discord.HTTPException`` when it cannot."""
        await channel.send(embed=build_panel_embed(self._max_self_registered), view=GiftPanelView(self))

    async def _handle_gift_panel(self, interaction: discord.Interaction) -> None:
        """Post the permanent panel; an unset gift-code channel becomes this channel."""
        if not await self._access.require_manager(interaction, action="post the gift-code panel"):
            return
        guild_id = interaction_guild_id(interaction)
        channel = getattr(interaction, "channel", None)
        if guild_id is None or channel is None or not hasattr(channel, "send"):
            await send_denied(interaction, "Use /giftadmin panel in a server text channel.")
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            await self.post_panel(channel)
        except discord.HTTPException:
            logger.info("Could not post the gift-code panel in channel %s", getattr(channel, "id", None), exc_info=True)
            await interaction.followup.send(
                embed=self._build_status_embed(
                    title="❌ Could Not Post the Panel",
                    description="I need **View Channel**, **Send Messages** and **Embed Links** in this channel.",
                    color=EmbedColors.ERROR,
                ),
                ephemeral=True,
            )
            return
        note = "The panel is posted. Pin it so members can always find it."
        service = self._guild_configuration_service
        try:
            if service is not None and hasattr(service, "update_for_guild"):
                settings = await service.get_settings(guild_id)
                # A thread archives and would silently lose announcements: text channels only.
                if not getattr(settings, "gift_code_channel_id", None) and is_announcement_target(channel):
                    await service.update_for_guild(guild_id, gift_code_channel_id=int(channel.id))
                    note += (
                        f"\nGift-code announcements will be posted in <#{channel.id}> as well "
                        "(no channel was set). Change it in `/settings`."
                    )
        except Exception:
            logger.warning("Could not set the gift-code channel of guild %s from /giftadmin panel", guild_id, exc_info=True)
        await interaction.followup.send(
            embed=self._build_status_embed(title="✅ Gift-Code Panel Posted", description=note, color=EmbedColors.SUCCESS),
            ephemeral=True,
        )

    # ------------------------------------------------------------ my accounts

    async def _handle_my_accounts(self, interaction: discord.Interaction) -> None:
        """The caller's own accounts with their latest results and the controls to manage them."""
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            entries = await self._player_registry_service.list_owned_entries(interaction.user.id)
            view = MyAccountsView(self, interaction.user.id, entries)
            embed = await view.build_embed()
        except Exception:
            logger.exception("Could not show the accounts of user %s", interaction.user.id)
            await interaction.followup.send(
                embed=self._build_status_embed(
                    title="❌ Could Not Load Your Accounts",
                    description="Try again in a minute.",
                    color=EmbedColors.ERROR,
                ),
                ephemeral=True,
            )
            return
        view.message = await interaction.followup.send(embed=embed, view=view, ephemeral=True, wait=True)

    async def _build_my_accounts_embed(
        self, entries: Sequence[Any], *, selected_id: str | None = None
    ) -> discord.Embed:
        """The accounts with the result of the latest codes; ``selected_id`` marks the chosen one."""
        if not entries:
            return self._build_status_embed(
                title="🎁 My Accounts",
                description=(
                    "You have not added an account yet. Press **Add account** and enter your Governor ID: "
                    "new codes are then redeemed for you automatically, starting with the ones active now."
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
                outcome = (3, "✅ redeemed")
            elif row.error_code in ALREADY_REDEEMED_ERROR_CODES:
                outcome = (2, "☑️ already claimed")
            else:
                hint = ACCOUNT_ERROR_HINTS.get(str(row.error_code or ""), "not redeemed")
                outcome = (1, f"❌ {hint}")
            key = (str(row.gift_code), str(row.player_id))
            if key not in outcomes or outcome[0] >= outcomes[key][0]:
                outcomes[key] = outcome
        embed = discord.Embed(
            title="🎁 My Accounts",
            description=f"You have {len(entries)} account(s) on the gift-code list.",
            color=EmbedColors.INFO,
        )
        for entry in shown:
            active = bool(entry.enabled)
            details = [f"`{entry.player_id}`"]
            if entry.kingdom:
                details.append(f"Kingdom {discord.utils.escape_markdown(str(entry.kingdom))[:20]}")
            details.append("✅ receiving codes" if active else "⏸️ paused")
            lines = [" · ".join(details)]
            lines.extend(
                f"`{code[:40]}` {outcomes.get((code, str(entry.player_id)), (0, '— no result yet'))[1]}"
                for code in codes
            )
            marker = "▸ " if selected_id is not None and str(entry.player_id) == selected_id else ""
            embed.add_field(
                name=(marker + discord.utils.escape_markdown(str(entry.player_name or "Unnamed player")))[:256],
                value="\n".join(lines)[:EMBED_FIELD_LIMIT],
                inline=False,
            )
        footer = "Paused account? Check the Governor ID in game, then press Resume."
        if len(entries) > len(shown):
            footer = (
                f"Showing {len(shown)} of {len(entries)} accounts; managers find the rest in /giftadmin roster. "
                + footer
            )
        embed.set_footer(text=footer)
        return embed

    async def _toggle_own_account(self, interaction: discord.Interaction, view: MyAccountsView) -> None:
        """Pause or resume the account chosen in "My accounts"."""
        entry = view.selected
        if entry is None:
            await interaction.response.send_message("Choose an account first.", ephemeral=True)
            return
        if not await self._may_manage_entry(interaction, entry):
            await send_denied(interaction, self.TOGGLE_DENIED)
            return
        # Acknowledge before the database write (Discord's 3-second deadline).
        await interaction.response.defer()
        if await self._player_registry_service.get_entry(entry.player_id) is None:
            await view.reload()
            await interaction.followup.send("This account is no longer on the gift-code list.", ephemeral=True)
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

    def _claim_submit_slot(self, user_id: int, guild_id: int | None = None) -> str | None:
        """Rate-limit code submissions; returns a refusal text or None when allowed.

        Besides the short cooldown there are hourly budgets per member, per server and
        overall, so one person (or one server) cannot use up everybody's submissions.
        """
        now = time.monotonic()
        wait = self.SUBMIT_USER_COOLDOWN_SECONDS - (now - self._submit_cooldowns.get(user_id, float("-inf")))
        if wait > 0:
            return f"You just submitted a code. Try again in {int(wait) + 1} seconds."
        self._submit_times = [entry for entry in self._submit_times if now - entry[0] < 3600]
        if sum(1 for _, user, _ in self._submit_times if user == user_id) >= self.SUBMIT_USER_MAX_PER_HOUR:
            return "You have submitted several codes in the last hour. Try again later."
        if (
            guild_id is not None
            and sum(1 for _, _, guild in self._submit_times if guild == guild_id) >= self.SUBMIT_GUILD_MAX_PER_HOUR
        ):
            return "This server submitted many codes in the last hour. Try again later."
        if len(self._submit_times) >= self.SUBMIT_MAX_PER_HOUR:
            return "Too many codes were submitted in the last hour. Try again later."
        self._submit_cooldowns[user_id] = now
        self._submit_times.append((now, user_id, guild_id))
        if len(self._submit_cooldowns) > 1000:
            self._submit_cooldowns = {
                key: stamp for key, stamp in self._submit_cooldowns.items()
                if now - stamp < self.SUBMIT_USER_COOLDOWN_SECONDS
            }
        return None

    def _job_busy_embed(self, job: RedemptionJob) -> discord.Embed:
        return self._busy_embed(job.gift_code, auto=job.kind == JOB_AUTO)

    def _busy_embed(self, gift_code: str, *, auto: bool) -> discord.Embed:
        if auto:
            description = (
                f"`{gift_code}` is being redeemed for every account on the list right now. "
                "The summary is posted in the gift-code channel when it finishes."
            )
        else:
            description = f"Somebody else is checking `{gift_code}` right now. Try again in a moment."
        return self._build_status_embed(title="⏳ Already in Progress", description=description, color=EmbedColors.WARNING)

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

    async def _summary_place(self, guild_id: int) -> str:
        """Where a member of this server sees the summary of a run, as a sentence."""
        channel_id = await self._gift_channel_id(guild_id)
        if channel_id:
            return f"The summary is posted in <#{channel_id}>."
        return (
            "This server has no gift-code channel, so no summary is posted here; a server manager can "
            "pick one in `/settings`. Your own result is under **My accounts**."
        )

    async def _handle_enter_code(self, interaction: discord.Interaction, raw_code: str) -> None:
        """One way to hand the bot a code (the panel's **Submit a code** and ``/giftadmin redeem``).

        A code the bot does not know is checked with up to ``PROBE_ACCOUNTS`` accounts
        and, when it works, queued for everyone. A code it already redeemed is run
        again when a server manager enters it: only accounts without it are tried.
        """
        guild_id = interaction_guild_id(interaction)
        if guild_id is None:
            await send_denied(interaction, "Use this in a server.")
            return
        await interaction.response.defer(thinking=True, ephemeral=True)

        async def reply(title: str, description: str, color: discord.Color) -> None:
            await interaction.followup.send(
                embed=self._build_status_embed(title=title, description=description, color=color), ephemeral=True
            )

        gift_code = (raw_code or "").strip()
        if not GIFT_CODE_PATTERN.fullmatch(gift_code):
            await reply(
                "❌ That Does Not Look Like a Gift Code",
                "Enter the code exactly as published: up to 64 characters, no spaces.",
                EmbedColors.ERROR,
            )
            return
        if self._closing:
            await reply("⏳ Restarting", "The bot is restarting. Try again in a minute.", EmbedColors.WARNING)
            return
        try:
            is_manager = await self._access.can_manage(interaction)
            # Only the process that runs the codes knows what is running: with the runs in
            # the worker, it answers that itself (``check_new_code``, ``request_rerun``).
            running = self._jobs.get(gift_code) if self._remote_runs is None else None
            if running is not None:
                await interaction.followup.send(embed=self._job_busy_embed(running), ephemeral=True)
                return
            known = await self._gift_code_service.get_gift_code(gift_code)
            if known is not None:
                await self._handle_known_code(interaction, known, guild_id, is_manager, reply)
                return
            if not is_manager:
                refusal = self._claim_submit_slot(interaction.user.id, guild_id)
                if refusal is not None:
                    await reply("⏳ Slow Down", refusal, EmbedColors.WARNING)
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
            await reply("❌ Could Not Check the Code", "Something went wrong. Try again in a minute.", EmbedColors.ERROR)

    async def _reply_to_check(
        self, interaction: discord.Interaction, reply, check: dict[str, Any], gift_code: str, guild_id: int
    ) -> None:
        """Tell the member what the check of their code found (``check_new_code``)."""
        safe_code = gift_code.replace("`", "")
        status = check.get("status")
        message = discord.utils.escape_markdown(str(check.get("message") or "The code was rejected."))[:300]
        if status == CHECK_BUSY:
            await interaction.followup.send(embed=self._busy_embed(gift_code, auto=bool(check.get("auto"))), ephemeral=True)
        elif status == CHECK_RESTARTING:
            await reply("⏳ Restarting", "The bot is restarting. Try again in a minute.", EmbedColors.WARNING)
        elif status == CHECK_NOBODY:
            await reply(
                "ℹ️ Nobody to Redeem For",
                "No account is on the gift-code list yet. Press **Add my ID** in `/gift` first.",
                EmbedColors.INFO,
            )
        elif status == CHECK_REJECTED:
            await reply("❌ The Code Does Not Work", f"`{safe_code}`: {message}", EmbedColors.ERROR)
        elif status == CHECK_UNREACHABLE:
            await reply(
                "⚠️ Could Not Check the Code",
                "The gift-code server is not answering right now. Try again in a few minutes.",
                EmbedColors.WARNING,
            )
        elif status == CHECK_UNCONFIRMED:
            await reply(
                "⚠️ Could Not Check the Code",
                f"The test accounts could not use `{safe_code}` ({message}), so the code is not confirmed "
                "and was not queued. Check the spelling and try again.",
                EmbedColors.WARNING,
            )
        elif status == CHECK_ACCEPTED:
            own_note = " Your account already received it." if check.get("ownReceived") else ""
            # A server is told about its own accounts only; the list as a whole is the operators'.
            if self._access.is_super_admin(interaction.user.id):
                reach = f"for {int(check.get('targets') or 0)} account(s)"
            else:
                here = int(check.get("here") or 0)
                reach = f"for everyone on the gift-code list, {here} account(s) of this server among them"
            await reply(
                "✅ Code Accepted — Thank You!",
                f"`{safe_code}` works.{own_note} It is now being redeemed {reach}. "
                + await self._summary_place(guild_id),
                EmbedColors.SUCCESS,
            )
        else:
            # The worker did not answer in time: the check may still run, so say nothing of the code.
            await reply(
                "⚠️ Could Not Check the Code",
                "The code could not be checked right now. Try again in a few minutes.",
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
        }

    async def _handle_known_code(
        self, interaction: discord.Interaction, code_row: Any, guild_id: int, is_manager: bool, reply
    ) -> None:
        """A code the bot already has: members are told so, a manager runs it again."""
        gift_code = str(code_row.code)
        safe_code = gift_code.replace("`", "")
        if getattr(code_row, "auto_redeem_status", None) == AUTO_REDEEM_PENDING:
            await reply(
                "ℹ️ The Bot Already Has This Code",
                f"`{safe_code}` is being redeemed for everyone on the list right now. "
                "Your own result is under **My accounts** in `/gift`.",
                EmbedColors.INFO,
            )
            return
        if not is_manager:
            await reply(
                "ℹ️ The Bot Already Has This Code",
                f"`{safe_code}` is already redeemed for everyone on the list. "
                "Your own result is under **My accounts** in `/gift`.",
                EmbedColors.INFO,
            )
            return

        is_operator = self._access.is_super_admin(interaction.user.id)
        if self._remote_runs is not None:
            # The worker holds the runs: it checks again that none is going on for this code.
            rerun = await self._remote_runs.rerun(gift_code, guild_id, is_operator=is_operator)
        else:
            rerun = await self.rerun_known_code(code_row, guild_id, is_operator=is_operator)
        whose = "on the gift-code list" if is_operator else "of this server"
        if rerun.status in (RERUN_BUSY, RERUN_RUNNING):
            await interaction.followup.send(embed=self._busy_embed(gift_code, auto=True), ephemeral=True)
        elif rerun.status == RERUN_NOT_NEEDED and not rerun.total:
            await reply(
                "ℹ️ No Accounts to Redeem For",
                f"No enabled account {whose} is waiting for `{safe_code}`. Add Governor IDs with **Add my ID** in `/gift`.",
                EmbedColors.INFO,
            )
        elif rerun.status == RERUN_NOT_NEEDED:
            await reply(
                "✅ Everyone Already Has This Code",
                f"All {rerun.total} enabled account(s) {whose} have `{safe_code}`.",
                EmbedColors.SUCCESS,
            )
        elif rerun.status == RERUN_TOO_SOON:
            await reply(
                "⏳ Ran Recently",
                f"`{safe_code}` was run again less than an hour ago. "
                f"Try again in about {max(1, round(rerun.wait_seconds / 60))} minute(s).",
                EmbedColors.WARNING,
            )
        elif rerun.status in (RERUN_UNAVAILABLE, RERUN_UNKNOWN):
            await reply(
                "⚠️ Could Not Run the Code Again",
                "The code could not be queued right now. Try again in a minute.",
                EmbedColors.WARNING,
            )
        else:
            logger.info("User %s reopened gift code '%s' from guild %s", interaction.user.id, gift_code, guild_id)
            minutes = max(1, round(rerun.missing * MIN_REQUEST_INTERVAL_SECONDS / 60))
            await reply(
                "🎁 Running the Code Again",
                f"`{safe_code}` is being redeemed for the {rerun.missing} of {rerun.total} enabled account(s) "
                f"{whose} that do not have it yet — about {minutes} minute(s). " + await self._summary_place(guild_id),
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
        return CodeRerun(RERUN_QUEUED, missing=len(missing), total=len(targets))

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
                stored = stored.replace(tzinfo=timezone.utc)
            since = (datetime.now(timezone.utc) - stored).total_seconds()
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

    @staticmethod
    def _estimate_finish(total: int, results: list[dict], started_at: float | None) -> int | None:
        """Unix time the run should finish, from observed speed and the 2 s request pacing."""
        remaining = total - len(results)
        if remaining <= 0 or started_at is None:
            return None
        attempted = sum(1 for result in results if result.get("redemption_attempted"))
        elapsed = max(0.0, time.time() - started_at)
        per_player = elapsed / attempted if attempted >= 3 else 0.0
        per_player = max(per_player, MIN_REQUEST_INTERVAL_SECONDS)
        return int(time.time() + remaining * per_player)

    # --------------------------------------------------------------- rosters

    def _build_player_lines(self, players: Sequence[Any]) -> List[str]:
        """Format bounded, labeled roster rows with who added each; missing data stays unavailable."""
        lines = []
        for player in players:
            status = "Enabled" if player.enabled else "Disabled"
            name = discord.utils.escape_markdown(str(player.player_name or "Unnamed player")[:80])
            kingdom = getattr(player, "kingdom", None) or "Unavailable"
            castle = getattr(player, "castle_level", None)
            castle = "Unavailable" if castle in (None, "") else castle
            owner = getattr(player, "added_by_user_id", None)
            owner_text = f" · added by <@{owner}>" if owner else ""
            lines.append(
                f"**{name}** · `{player.player_id}` · {status}\nKingdom: {kingdom} · Castle: {castle}{owner_text}"
            )
        return lines
