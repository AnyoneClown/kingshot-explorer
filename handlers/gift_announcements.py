"""Gift codes: the summaries of automatic redemption runs posted in the servers' channels.

A code is redeemed for every account on the list, but a server is told about its own
accounts only (the ones added from it): its summary, the live progress and the result
card count nobody else's. A run is announced once per channel; later passes and the live
progress edit that message. A server where nobody added an account gets the code itself and
the way to get it. The posts are in the server's language (``post_locale``), the picture is
English. Part of ``GiftCodeHandler`` (see ``handlers.gift_code_handler``).
"""

import asyncio
import logging
from datetime import datetime, UTC
from typing import Any
from collections.abc import Sequence
from urllib.parse import quote

import discord

from handlers.gift_panel import PANEL_ADD_ID, panel_buttons
from handlers.i18n import is_ukrainian, plural, plural_uk, tr
from handlers.setup_prompts import bot_can_attach
from handlers.ui import EmbedColors, card_files, site_button
from services import gift_card_renderer
from services.card_drawing import AMBER, BLUE, GOOD, MUTED
from services.gift_redemption_service import (
    STATUS_ALREADY_REDEEMED,
    STATUS_API_REJECTED,
    STATUS_INVALID_ID,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    CodeJobGuard,
    count_statuses,
    has_success,
    is_global_code_rejection,
    is_retryable_result,
)
from services.translation_languages import post_locale
from config.logging_config import describe_error

logger = logging.getLogger(__name__)

CODE_EXPIRED = "GIFT_CODE_EXPIRED"
CODE_LIMIT_REACHED = "GIFT_CODE_CLAIM_LIMIT_REACHED"

# What a post says after "got it before" (in Ukrainian after "got it, then"), by the answer
# that ended the code for everyone.
CODE_ENDED = {
    CODE_EXPIRED: ("it expired", "термін дії коду минув"),
    CODE_LIMIT_REACHED: ("its claim limit was reached", "ліміт активацій вичерпано"),
}
CODE_ENDED_OTHERWISE = ("the game stopped accepting it", "гра перестала приймати код")

# The same as a sentence of its own, for a server without accounts.
CODE_IS_OVER = {
    CODE_EXPIRED: ("The code has expired.", "Термін дії коду минув."),
    CODE_LIMIT_REACHED: (
        "The code is used up: its claim limit is reached.",
        "Код вичерпано: досягнуто ліміту активацій.",
    ),
}
CODE_IS_OVER_OTHERWISE = ("The game no longer accepts this code.", "Гра більше не приймає цей код.")

# What the counts under a finished run call each result. The accounts the game did not
# answer for are not among them: the sentence above names their number.
RESULT_LABELS = {
    STATUS_SUCCESS: ("Received", "Отримали"),
    STATUS_ALREADY_REDEEMED: ("Already had it", "Уже мали"),
    STATUS_API_REJECTED: ("Rejected", "Гра відмовила"),
    STATUS_INVALID_ID: ("Invalid ID", "Неправильний ID"),
    STATUS_SKIPPED: ("Skipped", "Пропущено"),
}


def announcement_view(gift_code: str, channel: Any, locale: Any = None) -> discord.ui.View:
    """The buttons under a code's post: the panel's own **Add my ID** and **My accounts**,
    answered in Discord, and, in a server, the link to this code's page in that server's part
    of the site (who got it, who did not and why)."""
    view = discord.ui.View(timeout=None)
    for button in panel_buttons(locale):
        view.add_item(button)
    guild_id = getattr(getattr(channel, "guild", None), "id", None)
    if isinstance(guild_id, int):
        view.add_item(
            site_button(
                tr(locale, "All results", "Усі результати"), f"/s/{guild_id}/codes/{quote(gift_code, safe='')}"
            )
        )
    return view


def invitation_view(locale: Any = None) -> discord.ui.View:
    """The one button under a code's post in a server where nobody has an account."""
    view = discord.ui.View(timeout=None)
    for button in panel_buttons(locale, (PANEL_ADD_ID,)):
        view.add_item(button)
    return view


def result_counts(results: Sequence[dict[str, Any]], locale: Any = None) -> str:
    """The results that occurred, one per line; a line with a zero says nothing."""
    counts = count_statuses(results)
    return "\n".join(
        f"{tr(locale, *labels)}: {counts[status]}" for status, labels in RESULT_LABELS.items() if counts[status]
    )


def _of_accounts_uk(total: int) -> str:
    """The end of "55 з 63 акаунтів"."""
    return plural_uk(total, "акаунта", "акаунтів", "акаунтів")


def _verb_uk(count: int, one: str, many: str) -> str:
    """The verb that goes with a Ukrainian count: 21 акаунт має, 22 акаунти мають."""
    return one if count % 10 == 1 and count % 100 != 11 else many


def _have_the_reward(have: int, total: int, locale: Any = None) -> str:
    """The main sentence of a run: "**55 of 63** accounts have the reward"."""
    if is_ukrainian(locale):
        if have and have == total:
            return "Нагороду вже має **1 акаунт**" if total == 1 else f"Нагорода вже на всіх акаунтах (**{total}**)"
        return f"Нагороду {_verb_uk(have, 'має', 'мають')} **{have} з {_of_accounts_uk(total)}**"
    if have and have == total:
        return "**1 account** has the reward" if total == 1 else f"**All {total} accounts** have the reward"
    noun = "account" if total == 1 else "accounts"
    verb = "has" if have == 1 or total == 1 else "have"
    return f"**{have} of {total}** {noun} {verb} the reward"


class GiftAnnouncementsMixin:
    """Builds, posts and updates the summaries of automatic runs."""

    # -------------------------------------------------------- announcements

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
    def _code_line(gift_code: str, expires_at: Any = None, locale: Any = None) -> str:
        """The code as copyable text, with its expiry when one is known and in the future."""
        value = f"`{gift_code}`"
        if isinstance(expires_at, datetime):
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=UTC)
            if expires_at > datetime.now(UTC):
                stamp = f"<t:{int(expires_at.timestamp())}:R>"
                value += tr(locale, f" · expires {stamp}", f", закінчується {stamp}")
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
        """Title and accent color of the result card."""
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
        total: int,
        final: bool,
        expires_at: Any = None,
        rejection: dict[str, Any] | None = None,
    ) -> bytes | None:
        """The result card as PNG bytes, or None when it cannot be drawn (the counts stay as text).

        ``total`` is how many accounts the run is for: the ones without an answer yet are counted too.
        """
        if not results:
            return None
        try:
            title, accent = self._auto_card_style(results, final=final, rejection=rejection)
            stats = gift_card_renderer.build_redemption_stats(gift_code, results, kingdoms, total_players=total)
            return await asyncio.to_thread(
                gift_card_renderer.render_redemption_card,
                stats,
                final=final,
                title=title,
                accent=accent,
                expires_at=expires_at if isinstance(expires_at, datetime) else None,
            )
        except Exception:
            logger.warning("Could not draw the result card of gift code '%s'", gift_code, exc_info=True)
            return None

    @staticmethod
    def _card_text(gift_code: str, results: Sequence[dict[str, Any]], total: int, locale: Any = None) -> str:
        """The result picture in words."""
        counts = count_statuses(results)
        have = counts[STATUS_SUCCESS] + counts[STATUS_ALREADY_REDEEMED]
        return tr(
            locale,
            f"Result of gift code {gift_code}: {have} of {plural(total, 'account')} "
            f"{'has' if have == 1 or total == 1 else 'have'} the reward",
            f"Результат коду {gift_code}: нагороду {_verb_uk(have, 'має', 'мають')} {have} з {_of_accounts_uk(total)}",
        )

    def _build_auto_redemption_embed(
        self,
        gift_code: str,
        total_players: int,
        results: list[dict[str, Any]],
        *,
        final: bool = True,
        expires_at: Any = None,
        expired: bool = False,
        rejection: dict[str, Any] | None = None,
        run_again: bool = False,
        locale: Any = None,
    ) -> discord.Embed:
        """The post about a run: the code, and in one sentence who has its reward now.

        ``total_players`` counts every account the run is for, so accounts it has not
        reached show up as missing. ``expired``: the code ran out while the bot waited to try
        the accounts without an answer again. ``run_again`` is the fresh post of a run a
        manager asked for: the code is not new there.
        """
        counts = count_statuses(results)
        have = counts[STATUS_SUCCESS] + counts[STATUS_ALREADY_REDEEMED]
        reward = _have_the_reward(have, total_players, locale)
        # Asked about without an answer, or not asked about at all.
        unanswered = max(0, total_players - len(results)) + sum(1 for result in results if is_retryable_result(result))
        ended = self._code_rejection(results, rejection)
        color = EmbedColors.SUCCESS if has_success(results) else EmbedColors.INFO
        if ended is not None:
            before, then = CODE_ENDED.get(str(ended.get("error_code") or ""), CODE_ENDED_OTHERWISE)
            if have:
                text = tr(
                    locale,
                    f"**{have} of {total_players}** accounts got it before {before}.",
                    f"Нагороду {_verb_uk(have, 'отримав', 'отримали')} "
                    f"**{have} з {_of_accounts_uk(total_players)}**, потім {then}.",
                )
            else:
                text = tr(
                    locale, f"No account got it before {before}.", f"Жоден акаунт не отримав нагороду: {then}."
                )
            color = EmbedColors.WARNING
        elif final and not total_players:
            text = tr(
                locale,
                "No account of this server has codes on.",
                "На цьому сервері немає акаунтів з увімкненими кодами.",
            )
        elif not final and have:
            text = tr(
                locale,
                f"{reward}. The game has not answered for {unanswered} yet, the bot keeps trying.",
                f"{reward}. Для {unanswered} гра ще не відповіла, бот пробує далі.",
            )
        elif not final:
            text = tr(
                locale,
                "The game has not answered yet, the bot keeps trying.",
                "Гра ще не відповіла, бот пробує далі.",
            )
        elif expired and unanswered:
            text = tr(
                locale,
                f"{reward}. The code expired before the bot could try the others again.",
                f"{reward}. Термін дії коду минув, перш ніж бот устиг спробувати решту ще раз.",
            )
        elif has_success(results):
            text = tr(locale, f"{reward}. Look in your in-game mail.", f"{reward}. Шукайте її в ігровій пошті.")
        elif have and have == total_players:
            text = tr(locale, "Every account already had it.", "Усі акаунти вже мали цю нагороду.")
        elif have:
            text = tr(locale, f"{reward}, nobody new this time.", f"{reward}, нових цього разу немає.")
        else:
            text = f"{reward}."
        if final and unanswered and ended is None and not expired:
            text += tr(
                locale,
                f" The game never answered for {unanswered}.",
                f" Для {unanswered} гра так і не відповіла.",
            )
        embed = discord.Embed(
            title=(
                tr(locale, "Gift code run again", "Подарунковий код активовано ще раз")
                if run_again
                else self._new_code_title(locale)
            ),
            description=f"{self._code_line(gift_code, expires_at, locale)}\n{text}"[:4096],
            color=color,
        )
        # Until the run is over the sentence says all there is. The result picture takes the
        # place of this field (``_post_or_update_announcement``).
        if final and (counted := result_counts(results, locale)):
            embed.add_field(name=tr(locale, "Results", "Результати"), value=counted, inline=False)
        return embed

    @staticmethod
    def _new_code_title(locale: Any = None) -> str:
        return tr(locale, "New gift code", "Новий подарунковий код")

    def _build_auto_progress_embed(
        self,
        gift_code: str,
        total_players: int,
        results: list[dict[str, Any]],
        *,
        finish: int | None,
        expires_at: Any = None,
        locale: Any = None,
    ) -> discord.Embed:
        """The same post while the run is still going; ``finish`` is when the whole run should end."""
        done = len(results)
        if done and done >= total_players:
            # These accounts are through while the run goes on for other servers' ones: what
            # there is to say of them is known already. The picture comes with the summary.
            return self._build_auto_redemption_embed(
                gift_code, total_players, results, final=self._is_settled(results, total_players),
                expires_at=expires_at, locale=locale,
            ).clear_fields()
        by = f"<t:{finish}:t>" if finish is not None else ""
        if not done:
            text = tr(
                locale,
                f"The bot is redeeming it for **{plural(total_players, 'account')}**"
                + (f", done by about {by}." if by else "."),
                f"Бот активує його для **{_of_accounts_uk(total_players)}**"
                + (f", закінчить приблизно о {by}." if by else "."),
            )
        else:
            text = tr(
                locale,
                f"**{done} of {total_players}** accounts done" + (f", the rest by about {by}." if by else "."),
                f"Готово **{done} з {_of_accounts_uk(total_players)}**"
                + (f", решта приблизно о {by}." if by else "."),
            )
        return discord.Embed(
            title=self._new_code_title(locale),
            description=f"{self._code_line(gift_code, expires_at, locale)}\n{text}",
            color=EmbedColors.INFO,
        )

    @staticmethod
    def _is_settled(results: Sequence[dict[str, Any]], total: int) -> bool:
        """Whether the game has answered for each of ``total`` accounts."""
        return len(results) >= total and not any(map(is_retryable_result, results))

    def _build_invitation_embed(
        self, gift_code: str, *, ended: str | None = None, last: bool = False, expires_at: Any = None, locale: Any = None
    ) -> discord.Embed:
        """The code in a server where nobody has an account; ``ended`` is the game's answer that ended it.

        ``last``: the bot posts no more codes there until somebody adds an account, and says so.
        """
        if ended is None:
            text = tr(
                locale,
                "Nobody in this server gets codes from the bot yet. Add your Governor ID and this one "
                "comes to your in-game mail in a few minutes.",
                "На цьому сервері бот ще ні для кого не активує коди. Додайте свій ID правителя, і за кілька "
                "хвилин нагорода прийде на вашу ігрову пошту.",
            )
        else:
            over = tr(locale, *CODE_IS_OVER.get(ended, CODE_IS_OVER_OTHERWISE))
            text = tr(
                locale,
                f"{over} Add your Governor ID and the bot redeems the next one for you.",
                f"{over} Додайте свій ID правителя, і наступний бот активує для вас.",
            )
        if last:
            text += tr(
                locale,
                "\nThe bot posts no more codes here until someone adds an account.",
                "\nБот не публікуватиме тут нових кодів, доки хтось не додасть акаунт.",
            )
        return discord.Embed(
            title=self._new_code_title(locale),
            description=f"{self._code_line(gift_code, None if ended else expires_at, locale)}\n{text}",
            color=EmbedColors.INFO,
        )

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

    async def _all_guild_settings(self) -> list[Any]:
        if self._guild_configuration_service is None:
            return []
        return list(await self._guild_configuration_service.list_all())

    @staticmethod
    def _with_gift_channel(guild_settings: Sequence[Any]) -> list[Any]:
        return [settings for settings in guild_settings if getattr(settings, "gift_code_channel_id", None)]

    def _legacy_announcement_channels(self, guild_settings: Sequence[Any]) -> list[tuple[int, Any, str]]:
        """``AUTO_REDEEM_CHANNELS`` that are not also a server's own gift-code channel, each
        with the language of its server.

        A channel that a server picked in ``/settings`` gets that server's summary;
        posting the global one there too would make the two overwrite each other.
        """
        configured = {int(settings.gift_code_channel_id) for settings in self._with_gift_channel(guild_settings)}
        by_guild = {settings.guild_id: settings for settings in guild_settings}
        channels: list[tuple[int, Any, str]] = []
        for channel_id in getattr(self._config, "auto_redeem_channels", None) or ():
            if int(channel_id) in configured:
                continue
            channel = self._bot.get_channel(channel_id)
            if channel and isinstance(channel, discord.TextChannel):
                guild_id = getattr(getattr(channel, "guild", None), "id", None)
                channels.append((channel_id, channel, post_locale(by_guild.get(guild_id))))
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
        settled: set[int] | None = None,
    ) -> None:
        """Post or refresh the "redeeming now" announcement in every announcement channel.

        ``settled`` keeps the servers whose accounts are all through and whose post says so:
        it has nothing new to say until the summary.
        """
        settled = set() if settled is None else settled
        finish = self._estimate_finish(len(targets), results, started_at)
        all_settings = await self._all_guild_settings()
        for channel_id, channel, locale in self._legacy_announcement_channels(all_settings):
            embed = self._build_auto_progress_embed(
                gift_code, len(targets), results, finish=finish, expires_at=expires_at, locale=locale
            )
            try:
                await self._post_or_update_announcement(
                    gift_code, channel_id, channel, embed, view=announcement_view(gift_code, channel, locale)
                )
            except Exception as e:
                logger.error("Failed to post live gift code announcement to channel %s: %s", channel_id, describe_error(e))
        servers = self._servers_of(targets)
        existing = await self._load_announcements(gift_code)
        for settings in self._with_gift_channel(all_settings):
            guild_targets = sum(1 for guild_id in servers.values() if guild_id == settings.guild_id)
            if not guild_targets:
                if settings.gift_code_channel_id not in existing:
                    await self._invite_to_code(gift_code, settings, works=self._code_works(results), expires_at=expires_at)
                continue
            if settings.guild_id in settled:
                continue
            channel = self._guild_gift_channel(settings)
            if channel is None:
                continue
            locale = post_locale(settings)
            subset = self._of_server(results, servers, settings.guild_id)
            embed = self._build_auto_progress_embed(
                gift_code, guild_targets, subset, finish=finish, expires_at=expires_at, locale=locale
            )
            try:
                await self._post_or_update_announcement(
                    gift_code, settings.gift_code_channel_id, channel, embed,
                    view=announcement_view(gift_code, channel, locale),
                )
                if self._is_settled(subset, guild_targets):
                    settled.add(settings.guild_id)
            except Exception as e:
                logger.error("Failed to post live gift code announcement to guild %s: %s", settings.guild_id, describe_error(e))

    # A server where nobody has an account is told of this many codes in a row, then of none
    # until it has one: the channel may be abandoned.
    CODES_WITHOUT_ACCOUNTS = 3

    @staticmethod
    def _code_works(results: Sequence[dict[str, Any]]) -> bool:
        """Whether somebody got the code and the game still gives it."""
        return any(
            result.get("status_category") in (STATUS_SUCCESS, STATUS_ALREADY_REDEEMED) for result in results
        ) and not any(map(is_global_code_rejection, results))

    async def _invite_to_code(
        self,
        gift_code: str,
        settings: Any,
        *,
        works: bool,
        ended: str | None = None,
        expires_at: Any = None,
    ) -> None:
        """Tell a server where nobody has an account of a new code; never raises.

        One post for a code, and the only later change is that the code ended (``ended``, the
        game's answer). ``gift_quiet_codes`` counts these posts, so it also says after a restart
        that a post in this channel is one of them and not the summary of accounts since removed.
        """
        channel_id = settings.gift_code_channel_id
        told = getattr(settings, "gift_quiet_codes", 0)
        try:
            stands = channel_id in await self._load_announcements(gift_code)
            if ended is None and (stands or not works or told >= self.CODES_WITHOUT_ACCOUNTS):
                return
            if ended is not None and not (stands and told):
                return
            channel = self._guild_gift_channel(settings)
            if channel is None:
                return
            if not stands:
                if await self._player_registry_service.list_guild_roster(settings.guild_id):
                    # It has accounts, all with their codes off: nobody to invite.
                    return
                told += 1
            locale = post_locale(settings)
            embed = self._build_invitation_embed(
                gift_code, ended=ended, last=told >= self.CODES_WITHOUT_ACCOUNTS, expires_at=expires_at, locale=locale
            )
            action = await self._post_or_update_announcement(
                gift_code, channel_id, channel, embed, view=invitation_view(locale), update_only=stands
            )
            logger.info("Told guild %s, which has no accounts, of gift code %s (%s)", settings.guild_id, gift_code, action)
        except Exception as e:
            logger.error("Failed to tell guild %s of gift code %s: %s", settings.guild_id, gift_code, describe_error(e))
            return
        if not stands:
            await self._store_quiet_codes(settings.guild_id, told)

    async def _store_quiet_codes(self, guild_id: int, count: int) -> None:
        try:
            await self._guild_configuration_service.update_for_guild(guild_id, gift_quiet_codes=count)
        except Exception:
            logger.warning("Could not store the codes guild %s was told of without accounts", guild_id, exc_info=True)

    async def _invite_every_server(self, gift_code: str, *, expires_at: Any = None) -> None:
        """A new code while nobody on the whole list gets codes: no run tries it, but it is on the
        list of the codes that work. Never raises."""
        try:
            for settings in self._with_gift_channel(await self._all_guild_settings()):
                await self._invite_to_code(gift_code, settings, works=True, expires_at=expires_at)
        except Exception:
            logger.exception("Could not tell the servers of gift code '%s'", gift_code)

    async def _announce_auto_redemption(
        self,
        gift_code: str,
        results: list[dict[str, Any]],
        *,
        final: bool = True,
        expires_at: Any = None,
        expired: bool = False,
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

        ``expired``: the code ran out before the bot could try everyone (``_finish_expired_code``).

        ``players`` (the run's targets) say which server each account belongs to, how many
        accounts there are in all, and their stored kingdoms for the result card's breakdown.

        A ``rerun`` (a finished code run again for accounts added later) only updates
        the summaries that already exist; the servers of a manager who asked for the
        re-run get a fresh one.
        """
        kingdoms = self._kingdoms_of(players)
        try:
            await self._send_auto_redemption_announcement(
                gift_code=gift_code,
                total_players=len(players) if players is not None else len(results),
                results=results,
                final=final,
                expires_at=expires_at,
                expired=expired,
                kingdoms=kingdoms,
                rerun=rerun,
            )
        except Exception:
            logger.exception("Could not post the global gift-code announcement for '%s'", gift_code)
        try:
            await self._announce_to_guild_channels(
                gift_code, results, final=final, expires_at=expires_at, expired=expired, kingdoms=kingdoms,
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
        view: discord.ui.View,
        card_text: str | None = None,
        update_only: bool = False,
    ) -> str:
        """Edit this code's earlier summary in the channel, or post one; returns what happened.

        With ``update_only`` nothing new is posted: a channel without an editable
        summary of this code is left alone ("skipped").

        ``card`` is the result picture and ``card_text`` what a screen reader says instead of
        it: it replaces the counts in the embed where the bot may attach files. Without one, a
        picture left by an earlier summary is removed.
        """
        if card is not None and not bot_can_attach(channel):
            card = None
        if card is not None:
            embed = embed.copy().clear_fields()
            embed.set_image(url=f"attachment://{gift_card_renderer.CARD_FILENAME}")

        def attachments() -> list[discord.File]:
            # A File can be sent once, so each attempt gets its own.
            return card_files(card, gift_card_renderer.CARD_FILENAME, card_text)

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
        expired: bool = False,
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

        channels = [
            (channel_id, channel, locale)
            for channel_id, channel, locale in self._legacy_announcement_channels(await self._all_guild_settings())
            if announce_new or channel_id in existing
        ]
        card = (
            await self._render_auto_card(
                gift_code, results, kingdoms, total=total_players, final=final, expires_at=expires_at
            )
            if channels and len(results) == total_players
            else None
        )
        for channel_id, channel, locale in channels:
            embed = self._build_auto_redemption_embed(
                gift_code, total_players, results, final=final, expires_at=expires_at, expired=expired, locale=locale
            )
            try:
                action = await self._post_or_update_announcement(
                    gift_code, channel_id, channel, embed, card,
                    view=announcement_view(gift_code, channel, locale),
                    card_text=self._card_text(gift_code, results, total_players, locale),
                    update_only=rerun,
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
        expired: bool = False,
        kingdoms: dict[str, Any] | None = None,
        servers: dict[str, Any] | None = None,
        rerun: bool = False,
    ) -> None:
        """Post each configured server a summary of its own accounts' results, and one where
        nobody has an account the new code itself (``_invite_to_code``)."""
        settings_list = self._with_gift_channel(await self._all_guild_settings())
        if not settings_list:
            return
        existing = await self._load_announcements(gift_code)
        # Servers whose manager asked for this re-run: they get a summary whatever it found.
        fresh_guilds = self._rerun_guilds.get(CodeJobGuard.key(gift_code), set()) if rerun else set()
        # A code that is run again is no news.
        works = not rerun and self._code_works(results)
        announce_new = not rerun and has_success(results)
        if not (works or announce_new or existing or fresh_guilds):
            return
        if servers is None:
            # A caller without the run's targets: read the accounts from the list.
            entries = await self._player_registry_service.get_entries(
                [str(result["player_id"]) for result in results if result.get("player_id") is not None]
            )
            servers = self._servers_of(entries.values())
            kingdoms = kingdoms or self._kingdoms_of(entries.values())
        rejection = self._code_rejection(results)
        ended = CODE_EXPIRED if expired else str(rejection.get("error_code") or "") if rejection else None
        for settings in settings_list:
            subset = self._of_server(results, servers, settings.guild_id)
            total = sum(1 for guild_id in servers.values() if guild_id == settings.guild_id)
            # A pass that goes on for other servers' accounts can be over for this one's.
            settled = final or self._is_settled(subset, total)
            fresh = settings.guild_id in fresh_guilds
            told_without_accounts = getattr(settings, "gift_quiet_codes", 0)
            if total and told_without_accounts:
                await self._store_quiet_codes(settings.guild_id, 0)
            elif not total and not fresh and (told_without_accounts or settings.gift_code_channel_id not in existing):
                if not rerun:
                    await self._invite_to_code(gift_code, settings, works=works, ended=ended, expires_at=expires_at)
                continue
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
            locale = post_locale(settings)
            embed = self._build_auto_redemption_embed(
                gift_code, total, subset, final=settled, expires_at=expires_at,
                expired=expired, rejection=rejection, run_again=fresh, locale=locale,
            )
            card = None
            if len(subset) == total:
                # The picture counts the answers only: with accounts still missing, it would
                # contradict the sentence above it.
                card = await self._render_auto_card(
                    gift_code, subset, kingdoms, total=total, final=settled, expires_at=expires_at, rejection=rejection
                )
            try:
                action = await self._post_or_update_announcement(
                    gift_code, settings.gift_code_channel_id, channel, embed, card,
                    view=announcement_view(gift_code, channel, locale),
                    card_text=self._card_text(gift_code, subset, total, locale),
                    update_only=rerun and not fresh,
                )
                logger.info("Announced gift code %s to guild %s (%s)", gift_code, settings.guild_id, action)
            except Exception as e:
                logger.error("Failed to announce gift code %s to guild %s: %s", gift_code, settings.guild_id, describe_error(e))
