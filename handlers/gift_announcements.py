"""Gift codes: the summaries of automatic redemption runs posted in the servers' channels.

A code is redeemed for every account on the list, but a server is told about its own
accounts only (the ones added from it): its summary, the live progress and the result
card count nobody else's. A run is announced once per channel; later passes and the live
progress edit that message. Part of ``GiftCodeHandler`` (see ``handlers.gift_code_handler``).
"""

import asyncio
import logging
from datetime import datetime, UTC
from io import BytesIO
from typing import Any
from collections.abc import Sequence
from urllib.parse import quote

import discord

from handlers.setup_prompts import bot_can_attach
from handlers.i18n import plural
from handlers.ui import EmbedColors, site_button, site_view
from services import gift_card_renderer
from services.card_drawing import AMBER, BLUE, GOOD, MUTED
from services.gift_redemption_service import (
    STATUS_SKIPPED,
    CodeJobGuard,
    format_status_counts,
    has_success,
    is_global_code_rejection,
    is_retryable_result,
)
from handlers.gift_common import (
    REDEEM_HOW_TO,
    RERUN_NOTE,
)
from config.logging_config import describe_error

logger = logging.getLogger(__name__)


def announcement_view(gift_code: str, channel: Any) -> discord.ui.View:
    """The buttons under a code's summary: the site's sign-up, where anyone can get codes for
    any account, and, in a server, this code's page in that server's part of the site (who
    got it, who did not and why)."""
    view = site_view("Get codes for any account", "/me/players")
    guild_id = getattr(getattr(channel, "guild", None), "id", None)
    if isinstance(guild_id, int):
        view.add_item(site_button("This code on the site", f"/s/{guild_id}/codes/{quote(gift_code, safe='')}"))
    return view


class GiftAnnouncementsMixin:
    """Builds, posts and updates the summaries of automatic runs."""

    # -------------------------------------------------------- announcements

    # How a server's summary names the accounts it covers.
    SERVER_SCOPE = "this server's accounts"

    @staticmethod
    def _servers_of(players: Sequence[Any] | None) -> dict[str, Any]:
        """The server each account belongs to (None: no server), by Governor ID."""
        return {str(player.player_id): getattr(player, "added_in_guild_id", None) for player in players or ()}

    @staticmethod
    def _owners_of(players: Sequence[Any] | None) -> dict[str, Any]:
        """The Discord user who added each account (None: unknown), by Governor ID."""
        return {str(player.player_id): getattr(player, "added_by_user_id", None) for player in players or ()}

    @staticmethod
    def _of_server(results: Sequence[dict[str, Any]], servers: dict[str, Any], guild_id: int) -> list[dict[str, Any]]:
        """The results of the accounts that belong to ``guild_id``."""
        return [result for result in results if servers.get(str(result.get("player_id"))) == guild_id]

    @staticmethod
    def _kingdoms_of(players: Sequence[Any] | None) -> dict[str, Any]:
        """Stored kingdom of each account, by Governor ID (the result card's breakdown)."""
        return {str(player.player_id): getattr(player, "kingdom", None) for player in players or ()}

    @staticmethod
    def _code_field(gift_code: str, expires_at: Any = None) -> str:
        """The code as copyable text, with its expiry when one is known and in the future."""
        value = f"`{gift_code}`"
        if isinstance(expires_at, datetime):
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            if expires_at > datetime.now(UTC):
                value += f" · expires <t:{int(expires_at.timestamp())}:R>"
        return value

    @staticmethod
    def _code_rejection(
        results: Sequence[dict[str, Any]], rejection: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """The answer that says the code stopped working for everyone, when it cost these accounts something.

        ``rejection`` is that answer in the whole run: it comes for one account, often another
        server's, and every account after it is skipped. A server whose accounts all had
        their turn before that is told nothing of it.
        """
        own = next((result for result in results if is_global_code_rejection(result)), None)
        if own is None and rejection is not None:
            skipped = any(result.get("status_category") == STATUS_SKIPPED for result in results)
            return rejection if skipped else None
        return own

    @classmethod
    def _auto_card_style(
        cls, results: list[dict[str, Any]], *, final: bool, rejection: dict[str, Any] | None = None
    ) -> tuple[str, Any]:
        """Title and accent color of the result card, matching the embed's headline."""
        if cls._code_rejection(results, rejection) is not None:
            return "Gift code partly redeemed", AMBER
        if not final:
            retrying = sum(1 for result in results if is_retryable_result(result))
            return (f"Redeeming · retrying {retrying}" if retrying else "Redeeming…"), BLUE
        if not has_success(results):
            return "No new rewards", MUTED
        return "Gift code redeemed", GOOD

    async def _render_auto_card(
        self,
        gift_code: str,
        results: list[dict[str, Any]],
        kingdoms: dict[str, Any] | None,
        *,
        final: bool,
        expires_at: Any = None,
        rejection: dict[str, Any] | None = None,
    ) -> bytes | None:
        """The result card as PNG bytes, or None when it cannot be drawn (the text summary stays)."""
        if not results:
            return None
        try:
            title, accent = self._auto_card_style(results, final=final, rejection=rejection)
            stats = gift_card_renderer.build_redemption_stats(gift_code, results, kingdoms)
            return await asyncio.to_thread(
                gift_card_renderer.render_redemption_card,
                stats,
                title=title,
                accent=accent,
                expires_at=expires_at if isinstance(expires_at, datetime) else None,
            )
        except Exception:
            logger.warning("Could not draw the result card of gift code '%s'", gift_code, exc_info=True)
            return None

    def _build_auto_redemption_embed(
        self,
        gift_code: str,
        total_players: int,
        results: list[dict[str, Any]],
        *,
        scope: str = "every registered player",
        final: bool = True,
        expires_at: Any = None,
        note: str | None = None,
        rejection: dict[str, Any] | None = None,
    ) -> discord.Embed:
        global_code_error = self._code_rejection(results, rejection)
        retrying = 0 if final else sum(1 for result in results if is_retryable_result(result))
        if global_code_error is None and retrying:
            title = "🎁 New gift code redeemed!"
            description = (
                f"Auto-redemption reached {scope}. {plural(retrying, 'player')} hit temporary gift-code server "
                "errors and are retried automatically; this message is updated when it finishes."
            )
            color = EmbedColors.SUCCESS
        elif global_code_error is not None:
            title = "⚠️ Gift code partly redeemed"
            description = (
                f"Auto-redemption reached {scope} until the code stopped working: "
                f"{global_code_error.get('message') or 'the gift code was rejected.'}"
            )
            color = EmbedColors.WARNING
        elif not final:
            # The pass ended early (temporary gift-code server errors); players without
            # a result are still to come, so nothing here may say "finished".
            title = "🎁 New gift code redeemed!" if has_success(results) else "🎁 New gift code — redeeming…"
            description = (
                f"Auto-redemption for {scope} was interrupted by temporary gift-code server errors. "
                "It continues automatically; this message is updated when it finishes."
            )
            color = EmbedColors.SUCCESS if has_success(results) else EmbedColors.INFO
        elif not has_success(results):
            title = "ℹ️ Gift code finished without new rewards"
            description = f"Auto-redemption finished for {scope}; nobody received a new reward."
            color = EmbedColors.INFO
        else:
            title = "🎁 New gift code redeemed!"
            description = f"Auto-redemption finished for {scope}."
            color = EmbedColors.SUCCESS
        if note:
            description = f"{description}\n{note}"
        embed = discord.Embed(title=title, description=description[:4096], color=color)
        embed.add_field(name="Gift code", value=self._code_field(gift_code, expires_at), inline=False)
        embed.add_field(
            name="Results",
            value=f"{format_status_counts(results)}\n**👥 Total players:** {total_players}",
            inline=False,
        )
        embed.set_footer(text="Check in-game mail for successfully redeemed codes!")
        return embed

    def _build_auto_progress_embed(
        self,
        gift_code: str,
        total_players: int,
        results: list[dict[str, Any]],
        *,
        scope: str,
        finish: int | None,
        expires_at: Any = None,
    ) -> discord.Embed:
        """The announcement shown while an automatic run is still going."""
        lines = [f"Redeeming for {scope}: **{len(results)}/{total_players}** players processed."]
        if finish is not None:
            lines.append(f"The whole run should finish <t:{finish}:R>.")
        embed = discord.Embed(
            title="🎁 New gift code — redeeming…", description="\n".join(lines), color=EmbedColors.INFO
        )
        embed.add_field(name="Gift code", value=self._code_field(gift_code, expires_at), inline=False)
        embed.add_field(
            name="Results so far",
            value=format_status_counts(results, hide_zero=True) or "Waiting for this roster's turn.",
            inline=False,
        )
        embed.add_field(name="Don't want to wait?", value=REDEEM_HOW_TO, inline=False)
        embed.set_footer(text="This message is updated during the run and becomes the summary.")
        return embed

    def _guild_gift_channel(self, settings: Any) -> Any:
        """The server's configured gift-code channel, or None when it is unusable."""
        channel_id = getattr(settings, "gift_code_channel_id", None)
        if not channel_id:
            return None
        channel = self._bot.get_channel(channel_id)
        channel_guild_id = getattr(getattr(channel, "guild", None), "id", None)
        if channel is None or channel_guild_id != settings.guild_id or not hasattr(channel, "send"):
            logger.warning("Gift-code channel %s of guild %s is unavailable", channel_id, settings.guild_id)
            return None
        return channel

    async def _guild_gift_settings(self) -> list[Any]:
        if self._guild_configuration_service is None:
            return []
        return [
            settings
            for settings in await self._guild_configuration_service.list_all()
            if getattr(settings, "gift_code_channel_id", None)
        ]

    def _legacy_announcement_channels(self, guild_settings: Sequence[Any]) -> list[tuple[int, Any]]:
        """``AUTO_REDEEM_CHANNELS`` that are not also a server's own gift-code channel.

        A channel that a server picked in ``/settings`` gets that server's summary;
        posting the global one there too would make the two overwrite each other.
        """
        configured = {int(settings.gift_code_channel_id) for settings in guild_settings}
        channels: list[tuple[int, Any]] = []
        for channel_id in getattr(self._config, "auto_redeem_channels", None) or ():
            if int(channel_id) in configured:
                continue
            channel = self._bot.get_channel(channel_id)
            if channel and isinstance(channel, discord.TextChannel):
                channels.append((channel_id, channel))
            else:
                logger.warning("Configured auto-redeem channel %s not found or is not a text channel", channel_id)
        return channels

    async def _announce_auto_progress(
        self,
        gift_code: str,
        targets: Sequence[Any],
        results: list[dict[str, Any]],
        *,
        expires_at: Any = None,
        started_at: float | None = None,
    ) -> None:
        """Post or refresh the "redeeming now" announcement in every announcement channel."""
        finish = self._estimate_finish(len(targets), results, started_at)
        guild_settings = await self._guild_gift_settings()
        for channel_id, channel in self._legacy_announcement_channels(guild_settings):
            embed = self._build_auto_progress_embed(
                gift_code, len(targets), results, scope="every registered player", finish=finish,
                expires_at=expires_at,
            )
            try:
                await self._post_or_update_announcement(gift_code, channel_id, channel, embed)
            except Exception as e:
                logger.error("Failed to post live gift code announcement to channel %s: %s", channel_id, describe_error(e))
        servers = self._servers_of(targets)
        for settings in guild_settings:
            guild_targets = sum(1 for guild_id in servers.values() if guild_id == settings.guild_id)
            if not guild_targets:
                continue
            channel = self._guild_gift_channel(settings)
            if channel is None:
                continue
            embed = self._build_auto_progress_embed(
                gift_code, guild_targets, self._of_server(results, servers, settings.guild_id),
                scope=self.SERVER_SCOPE, finish=finish, expires_at=expires_at,
            )
            try:
                await self._post_or_update_announcement(gift_code, settings.gift_code_channel_id, channel, embed)
            except Exception as e:
                logger.error("Failed to post live gift code announcement to guild %s: %s", settings.guild_id, describe_error(e))

    async def _announce_auto_redemption(
        self,
        gift_code: str,
        results: list[dict[str, Any]],
        *,
        final: bool = True,
        expires_at: Any = None,
        note: str | None = None,
        players: Sequence[Any] | None = None,
        rerun: bool = False,
    ) -> None:
        """Global summary for the operators' legacy channels, a summary of its own accounts for
        each configured server.

        A summary is posted where it contains a new success, and wherever a live
        announcement of this code already stands (it must not stay "redeeming"). A
        pass that leaves the code pending (``final=False``) posts the summary right
        away; later passes of the same code edit that message instead of posting
        another one. Message IDs are stored, so this also holds across restarts.

        ``players`` (the run's targets) say which server each account belongs to, and
        its stored kingdom for the result card's breakdown.

        A ``rerun`` (a finished code run again for accounts added later) only updates
        the summaries that already exist; the servers of a manager who asked for the
        re-run get a fresh one.
        """
        kingdoms = self._kingdoms_of(players)
        try:
            await self._send_auto_redemption_announcement(
                gift_code=gift_code,
                total_players=len(results),
                results=results,
                final=final,
                expires_at=expires_at,
                note=note,
                kingdoms=kingdoms,
                rerun=rerun,
            )
        except Exception:
            logger.exception("Could not post the global gift-code announcement for '%s'", gift_code)
        try:
            await self._announce_to_guild_channels(
                gift_code, results, final=final, expires_at=expires_at, note=note, kingdoms=kingdoms,
                servers=self._servers_of(players) if players is not None else None, rerun=rerun,
            )
        except Exception:
            logger.exception("Could not post the servers' gift-code announcements for '%s'", gift_code)
        finally:
            if final:
                key = CodeJobGuard.key(gift_code)
                self._auto_announcements.pop(key, None)
                self._announcements_loaded.discard(key)

    def _summary_changed(
        self, gift_code: str, guild_id: int | None, results: Sequence[dict[str, Any]], *, final: bool
    ) -> bool:
        """Whether a re-run's pass has something new for this server (None: the global summary).

        A re-run asks the game about a few accounts and reads the rest from the log.
        Drawing and uploading every server's picture again for one account added in one of
        them took most of such a run. A summary left at "retrying" by an earlier pass is
        always updated.
        """
        key = (CodeJobGuard.key(gift_code), guild_id)
        changed = any(result.get("redemption_attempted") for result in results) or key in self._open_summaries
        if final:
            self._open_summaries.discard(key)
        elif changed:
            self._open_summaries.add(key)
        return changed

    async def _load_announcements(self, gift_code: str) -> dict[int, Any]:
        """Messages already posted for this code by channel ID (memory, then the database)."""
        key = CodeJobGuard.key(gift_code)
        posted = self._auto_announcements.setdefault(key, {})
        if key in self._announcements_loaded:
            return posted
        loader = getattr(self._gift_code_service, "get_announcements", None)
        if not callable(loader):
            return posted
        try:
            stored = await self._read_announcements(loader, gift_code)
        except Exception:
            # Read again next time: without the stored messages a summary is posted twice.
            logger.warning("Could not load stored announcements for '%s'", gift_code, exc_info=True)
            return posted
        self._announcements_loaded.add(key)
        for channel_id, message_id in stored.items():
            if channel_id in posted:
                continue
            channel = self._bot.get_channel(channel_id)
            get_partial_message = getattr(channel, "get_partial_message", None)
            if callable(get_partial_message):
                posted[channel_id] = get_partial_message(message_id)
        return posted

    # The wait before the second and last try to read them.
    ANNOUNCEMENTS_RETRY_SECONDS = 2.0

    async def _read_announcements(self, loader: Any, gift_code: str) -> dict[int, int]:
        try:
            return await loader(gift_code)
        except Exception:
            await asyncio.sleep(self.ANNOUNCEMENTS_RETRY_SECONDS)
            return await loader(gift_code)

    async def _post_or_update_announcement(
        self,
        gift_code: str,
        channel_id: int,
        channel: Any,
        embed: discord.Embed,
        card: bytes | None = None,
        *,
        update_only: bool = False,
    ) -> str:
        """Edit this code's earlier summary in the channel, or post one; returns what happened.

        With ``update_only`` nothing new is posted: a channel without an editable
        summary of this code is left alone ("skipped").

        ``card`` is the result picture: it replaces the text "Results" field where the
        bot may attach files. Without one, a picture left by an earlier summary is removed.
        """
        if card is not None and not bot_can_attach(channel):
            card = None
        if card is not None:
            embed = embed.copy()
            for index, embed_field in enumerate(embed.fields):
                if embed_field.name == "Results":
                    embed.remove_field(index)
                    break
            embed.set_image(url=f"attachment://{gift_card_renderer.CARD_FILENAME}")

        def attachments() -> list[discord.File]:
            # A File can be sent once, so each attempt gets its own.
            if card is None:
                return []
            return [discord.File(BytesIO(card), filename=gift_card_renderer.CARD_FILENAME)]

        view = announcement_view(gift_code, channel)
        posted = await self._load_announcements(gift_code)
        previous = posted.get(channel_id)
        if previous is not None:
            try:
                await previous.edit(embed=embed, attachments=attachments(), view=view)
                return "updated"
            except discord.HTTPException as error:
                if error.status == 429 or error.status >= 500:
                    # Discord's own trouble: the message is still there, and a second one
                    # beside it would stay for good.
                    raise
                # The first summary was deleted (or cannot be edited any more): post the
                # update as a new message rather than losing it.
                posted.pop(channel_id, None)
        if update_only:
            return "skipped"
        files = attachments()
        message = await (
            channel.send(embed=embed, files=files, view=view) if files else channel.send(embed=embed, view=view)
        )
        posted[channel_id] = message
        message_id = getattr(message, "id", None)
        saver = getattr(self._gift_code_service, "save_announcement", None)
        if isinstance(message_id, int) and callable(saver):
            try:
                await saver(gift_code, channel_id, message_id)
            except Exception:
                logger.warning("Could not store the announcement message of '%s'", gift_code, exc_info=True)
        return "posted"

    async def _send_auto_redemption_announcement(
        self,
        *,
        gift_code: str,
        total_players: int,
        results: list[dict[str, Any]],
        final: bool = True,
        expires_at: Any = None,
        note: str | None = None,
        kingdoms: dict[str, Any] | None = None,
        rerun: bool = False,
    ) -> None:
        """Post the global summary to the legacy ``AUTO_REDEEM_CHANNELS``."""
        channel_ids = getattr(self._config, "auto_redeem_channels", None) or set()
        if not channel_ids:
            return
        existing = await self._load_announcements(gift_code)
        announce_new = has_success(results) and not rerun
        if not announce_new and not existing:
            return
        if rerun and not self._summary_changed(gift_code, None, results, final=final):
            return

        embed = self._build_auto_redemption_embed(
            gift_code, total_players, results, final=final, expires_at=expires_at, note=note
        )
        channels = [
            (channel_id, channel)
            for channel_id, channel in self._legacy_announcement_channels(await self._guild_gift_settings())
            if announce_new or channel_id in existing
        ]
        card = (
            await self._render_auto_card(gift_code, results, kingdoms, final=final, expires_at=expires_at)
            if channels
            else None
        )
        for channel_id, channel in channels:
            try:
                action = await self._post_or_update_announcement(
                    gift_code, channel_id, channel, embed, card, update_only=rerun
                )
                logger.info("Announced gift code %s in channel %s (%s)", gift_code, channel_id, action)
            except Exception as e:
                logger.error("Failed to send gift code announcement to channel %s: %s", channel_id, describe_error(e))

    async def _announce_to_guild_channels(
        self,
        gift_code: str,
        results: list[dict[str, Any]],
        *,
        final: bool = True,
        expires_at: Any = None,
        note: str | None = None,
        kingdoms: dict[str, Any] | None = None,
        servers: dict[str, Any] | None = None,
        rerun: bool = False,
    ) -> None:
        """Post each configured server a summary of its own accounts' results."""
        settings_list = await self._guild_gift_settings()
        if not settings_list:
            return
        existing = await self._load_announcements(gift_code)
        # Servers whose manager asked for this re-run: they get a summary whatever it found.
        fresh_guilds = self._rerun_guilds.get(CodeJobGuard.key(gift_code), set()) if rerun else set()
        announce_new = has_success(results) and not rerun
        if not announce_new and not existing and not fresh_guilds:
            return
        if servers is None:
            # A caller without the run's targets: read the accounts from the list.
            entries = await self._player_registry_service.get_entries(
                [str(result["player_id"]) for result in results if result.get("player_id") is not None]
            )
            servers = self._servers_of(entries.values())
            kingdoms = kingdoms or self._kingdoms_of(entries.values())
        rejection = self._code_rejection(results)
        for settings in settings_list:
            subset = self._of_server(results, servers, settings.guild_id)
            fresh = settings.guild_id in fresh_guilds
            if (
                not fresh
                and settings.gift_code_channel_id not in existing
                and (rerun or not has_success(subset))
            ):
                continue
            if (
                rerun
                and not self._summary_changed(gift_code, settings.guild_id, subset, final=final)
                and not fresh
            ):
                continue
            channel = self._guild_gift_channel(settings)
            if channel is None:
                continue
            embed = self._build_auto_redemption_embed(
                gift_code, len(subset), subset, scope=self.SERVER_SCOPE, final=final, expires_at=expires_at,
                note=note or (RERUN_NOTE if fresh else None), rejection=rejection,
            )
            card = await self._render_auto_card(
                gift_code, subset, kingdoms, final=final, expires_at=expires_at, rejection=rejection
            )
            try:
                action = await self._post_or_update_announcement(
                    gift_code, settings.gift_code_channel_id, channel, embed, card,
                    update_only=rerun and not fresh,
                )
                logger.info("Announced gift code %s to guild %s (%s)", gift_code, settings.guild_id, action)
            except Exception as e:
                logger.error("Failed to announce gift code %s to guild %s: %s", gift_code, settings.guild_id, describe_error(e))
