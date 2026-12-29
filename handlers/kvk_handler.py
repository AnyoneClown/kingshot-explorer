"""``/kvk``: how a kingdom's KvK goes, the next one and the record, or two kingdoms compared.

The answers are public and in English; problems, and what somebody else's press on a posted
button brings, are private and in that person's language.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import date, datetime, timedelta, UTC
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from services import kvk_card_renderer, ranking_card_renderer
from services.kvk_forecast_service import KvkForecast
from services.kvk_service import IKVKService
from services.kvk_tracker import KvkRecord, add_prep_points, fill_result, latest_played
from services.ranking_card_renderer import VersusSection
from handlers.i18n import is_ukrainian, plural, tr
from handlers.kingdom_default import PublicReply, defer_for_kingdom, server_kingdom
from handlers.kvk_text import (
    compact,
    direct_matchups,
    dossier_meetings,
    escape,
    fit_embed,
    has_both,
    is_ahead,
    listed,
    preparation_winner,
    ranked_rows,
    record_lines,
    result_lines,
    score_line,
    shown_name,
    stamp,
)
from handlers.permissions import RefusesBanned, interaction_guild_id
from handlers.ui import (
    EmbedColors,
    card_files,
    failure_embed,
    open_on_site,
    problem_embed,
    render_card,
    send_ui_error,
    site_button,
    site_view,
)

logger = logging.getLogger(__name__)

MAX_KINGDOM_NUMBER = 99999
# Matches listed as text when the history card cannot be drawn.
HISTORY_TEXT_MATCHES = 10
HISTORY_TEXT_MATCHES_PER_FIELD = 5
# A finished KvK's details stay under the history this long.
DETAILS_SHOWN_AFTER_END_DAYS = 21
DETAILS_TOP_PLAYERS = 3
# Phases of a KvK whose opponent is drawn and which is not over yet.
UNDER_WAY = {"matchmaking", "preparation", "battle"}
# How old the pairs behind the suggestions of ``opponent`` may get before they are read again.
PAIRS_EVERY = timedelta(minutes=10)


def _day(value: Any, locale=None) -> str:
    """A KvK's date as people write it (``5 Dec 2026``); what is no date stays as it is."""
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        return str(value or "")
    return f"{day:%d.%m.%Y}" if is_ukrainian(locale) else f"{day.day} {day:%b %Y}"


def _capitalized(text: str) -> str:
    """The text with a capital first letter, and the rest (names, #13) as it is."""
    return text[:1].upper() + text[1:]


def _again_in_a_minute(interaction) -> str:
    return tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину.")


class KvkTopsButton(
    RefusesBanned,
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"kvk:tops:(?P<first>[0-9]{1,5}):(?P<second>[0-9]{1,5}):(?P<caller>[0-9]{1,20})",
):
    """The button under a comparison: the top alliances and players of its two kingdoms.

    The kingdoms and who ran the command travel in the ``custom_id``, so the button works for
    as long as its message, also after a restart. That person's press posts in the channel;
    anyone else's brings them the same privately.
    """

    handler: KVKHandler | None = None

    def __init__(self, first: int, second: int, caller: int):
        super().__init__(
            discord.ui.Button(
                label="Top alliances and players",
                style=discord.ButtonStyle.secondary,
                custom_id=f"kvk:tops:{first}:{second}:{caller}",
            )
        )
        self.first, self.second, self.caller = first, second, caller

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        del interaction, item
        return cls(int(match["first"]), int(match["second"]), int(match["caller"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        try:
            await self.handler.send_tops(
                interaction, self.first, self.second, private=interaction.user.id != self.caller
            )
        except Exception as error:
            await send_ui_error(interaction, error)


def comparison_view(first: int, second: int, caller: int, site_path: str | None = None) -> discord.ui.View:
    """What is under a comparison; nothing in it expires."""
    view = discord.ui.View(timeout=None)
    view.add_item(KvkTopsButton(first, second, caller))
    if site_path is not None:
        view.add_item(site_button(open_on_site(), site_path))
    return view


class KVKHandler:
    """Handles the KvK (Kingdom vs Kingdom) Discord command."""

    def __init__(
        self,
        kvk_service: IKVKService,
        bot: commands.Bot,
        dossier_service: Any = None,
        guild_configuration_service: Any = None,
        details_service: Any = None,
        forecast_service: Any = None,
    ):
        """
        Initialize KVK handler.

        Args:
            kvk_service: Service for fetching KVK matches
            bot: Discord bot instance
            dossier_service: Optional ``KvKDossierService``; enables the button
                "Top alliances and players" on comparisons.
            guild_configuration_service: Server settings; gives ``/kvk`` the server's
                kingdom when the command names none.
            details_service: Optional ``services.kvk_tracker.KvkDetails``: preparation
                points and each prep day's top from Jeabslist.
            forecast_service: Optional ``KvkForecastService``: when the next KvK is and
                which kingdoms its opponent comes from, until the draw.
        """
        self._kvk_service = kvk_service
        self._details_service = details_service
        self._forecast_service = forecast_service
        self._bot = bot
        self._dossier_service = dossier_service
        self._guild_configuration_service = guild_configuration_service
        # 2 dossiers per 60 s per user.
        self._dossier_button_cooldown = app_commands.Cooldown(2, 60.0)
        self._dossier_button_cooldowns: dict[int, app_commands.Cooldown] = {}
        # For the suggestions of ``opponent``: each server's kingdom, and each kingdom's KvK.
        self._server_kingdoms: dict[int, int] = {}
        self._pairs: dict[int, KvkRecord] = {}
        self._pairs_read_at: datetime | None = None
        self._pairs_task: asyncio.Task | None = None
        logger.info("KVKHandler initialized")

    def _dossier_button_retry_after(self, user_id: int) -> float | None:
        now = time.time()
        # Forget users whose window has reset, or the map grows with every user who
        # ever pressed the button.
        for stale in [
            key for key, cooldown in self._dossier_button_cooldowns.items() if cooldown.get_tokens(now) >= cooldown.rate
        ]:
            del self._dossier_button_cooldowns[stale]
        cooldown = self._dossier_button_cooldowns.get(user_id)
        if cooldown is None:
            cooldown = self._dossier_button_cooldown.copy()
            self._dossier_button_cooldowns[user_id] = cooldown
        return cooldown.update_rate_limit(now)

    @property
    def has_dossier(self) -> bool:
        return self._dossier_service is not None

    def register_commands(self):
        """Register ``/kvk`` (one kingdom shows its KvK and history, two a comparison) and the
        button of the comparisons posted before this start."""
        KvkTopsButton.handler = self
        self._bot.add_dynamic_items(KvkTopsButton)

        @self._bot.tree.command(
            name="kvk",
            description="KvK: the one running now, the next one and past results; add an opponent to compare",
        )
        @app_commands.describe(
            kingdom="Kingdom number. Leave empty to use this server's kingdom",
            opponent="A second kingdom: compares the two instead of showing the history",
        )
        @app_commands.autocomplete(opponent=self._suggest_opponents)
        async def kvk(
            interaction: discord.Interaction,
            kingdom: app_commands.Range[int, 1, MAX_KINGDOM_NUMBER] | None = None,
            opponent: app_commands.Range[int, 1, MAX_KINGDOM_NUMBER] | None = None,
        ):
            await self._handle_kvk(interaction, kingdom, opponent)

    # ------------------------------------------------------------ whom to compare with

    def refresh_pairs(self) -> None:
        """Read again, in the background, which kingdom meets which in the running or next KvK."""
        if self._details_service is None or self._guild_configuration_service is None:
            return
        if self._pairs_task is None or self._pairs_task.done():
            self._pairs_task = asyncio.create_task(self._read_pairs(), name="kvk-pairs")

    async def _read_pairs(self) -> None:
        self._pairs_read_at = datetime.now(UTC)
        try:
            servers = await self._guild_configuration_service.list_all()
            records = await self._details_service.drawn()
        except Exception:
            logger.warning("Could not read the KvK pairs for the suggestions", exc_info=True)
            return
        self._server_kingdoms = {settings.guild_id: settings.kingdom_id for settings in servers if settings.kingdom_id}
        # A pair answers for both of its kingdoms, whichever of them a server follows.
        self._pairs = {kingdom: record for record in records for kingdom in (record.opponent, record.kingdom)}

    async def _suggest_opponents(
        self, interaction: discord.Interaction, current: Any
    ) -> list[app_commands.Choice[int]]:
        """The opponent of the running or next KvK, then the number as it is typed.

        Answered from memory: Discord asks at every key press and does not wait long.
        """
        now = datetime.now(UTC)
        if self._pairs_read_at is None or now - self._pairs_read_at >= PAIRS_EVERY:
            self.refresh_pairs()
        # The list writes "K1012", so people type the letter too, a Latin or a Cyrillic one.
        typed = str(current).strip().lstrip("KkКк").lstrip()
        kingdom = interaction.namespace.kingdom or self._server_kingdoms.get(interaction_guild_id(interaction))
        choices = []
        record = self._pairs.get(kingdom)
        phase = record.phase(now) if record is not None else None
        if phase in UNDER_WAY:
            opponent = record.kingdom if kingdom == record.opponent else record.opponent
            if str(opponent).startswith(typed):
                name = (
                    tr(interaction, f"K{opponent}, the next KvK", f"K{opponent}, наступний KvK")
                    if phase == "matchmaking"
                    else tr(interaction, f"K{opponent}, this KvK", f"K{opponent}, цей KvK")
                )
                choices.append(app_commands.Choice(name=name, value=opponent))
        if typed.isdecimal() and 1 <= int(typed) <= MAX_KINGDOM_NUMBER:
            number = int(typed)
            if all(choice.value != number for choice in choices):
                choices.append(app_commands.Choice(name=f"K{number}", value=number))
        return choices

    @staticmethod
    def _kingdom_problem(*kingdoms: int, locale=None) -> tuple[str, str] | None:
        """Title and text of what is wrong with the kingdom numbers, or None (said privately)."""
        if any(
            not isinstance(kingdom, int) or isinstance(kingdom, bool) or not 1 <= kingdom <= MAX_KINGDOM_NUMBER
            for kingdom in kingdoms
        ):
            title = (
                tr(locale, "Invalid kingdom number", "Неправильний номер королівства")
                if len(kingdoms) == 1
                else tr(locale, "Invalid kingdom numbers", "Неправильні номери королівств")
            )
            return title, tr(
                locale,
                f"Kingdom numbers must be between 1 and {MAX_KINGDOM_NUMBER}.",
                f"Номери королівств мають бути від 1 до {MAX_KINGDOM_NUMBER}.",
            )
        if len(kingdoms) == 2 and kingdoms[0] == kingdoms[1]:
            return (
                tr(locale, "Same kingdom twice", "Те саме королівство двічі"),
                tr(locale, "Name two different kingdoms.", "Вкажіть два різні королівства."),
            )
        return None

    async def _reject_invalid_kingdoms(self, interaction: discord.Interaction, *kingdoms: int) -> bool:
        """Privately reject bad input before deferring (Discord's ranges are not the only way in)."""
        problem = self._kingdom_problem(*kingdoms, locale=interaction)
        if problem is None:
            return False
        await interaction.response.send_message(
            embed=problem_embed(*problem),
            ephemeral=True,
        )
        return True

    async def _handle_kvk(
        self,
        interaction: discord.Interaction,
        kingdom: int | None = None,
        opponent: int | None = None,
    ) -> None:
        """``/kvk``: the KvK and the history of one kingdom, or a comparison when an opponent is named.

        Without a kingdom the server's kingdom is used, also as the first side of a
        comparison (``/kvk opponent:831``).
        """
        given = [number for number in (kingdom, opponent) if number is not None]
        if given and await self._reject_invalid_kingdoms(interaction, *given):
            return

        async def rerun(submitted: discord.Interaction, number: int) -> None:
            await self._handle_kvk(submitted, number, opponent)

        kingdom, reply = await defer_for_kingdom(
            interaction,
            kingdom,
            self._guild_configuration_service,
            command="kvk",
            receipt=tr(interaction, "KvK report ready.", "Звіт KvK готовий."),
            rerun=rerun,
        )
        if reply is None:
            return

        if opponent is None:
            await self._send_history(interaction, reply, kingdom, site_path=await self._site_path(interaction, reply, kingdom))
            return
        # Checked again: the first kingdom may have come from the server's settings.
        problem = self._kingdom_problem(kingdom, opponent, locale=interaction)
        if problem is not None:
            title, description = problem
            if reply.from_settings:
                description = tr(
                    interaction,
                    f"This server's kingdom is {kingdom}. Name another opponent.",
                    f"Королівство цього сервера: {kingdom}. Вкажіть іншого суперника.",
                )
            await reply.fail(problem_embed(title, description))
            return
        site_path = await self._site_path(interaction, reply, kingdom)
        await self._send_comparison(
            interaction, reply, kingdom, opponent, site_path=f"{site_path}?vs={opponent}" if site_path else None
        )

    async def _site_path(self, interaction: discord.Interaction, reply: PublicReply, kingdom: int) -> str | None:
        """The server's KvK page on the site, when ``kingdom`` is the server's own: the site
        shows that kingdom only, so a link for another would show the wrong one."""
        guild_id = interaction_guild_id(interaction)
        if guild_id is None:
            return None
        if not reply.from_settings and kingdom != await server_kingdom(self._guild_configuration_service, guild_id):
            return None
        return f"/s/{guild_id}/kvk"

    async def _send_history(
        self, interaction: discord.Interaction, reply: PublicReply, kingdom_number: int, *, site_path: str | None = None
    ) -> None:
        """Post how the kingdom's KvK goes over the card of its history, or the record as text."""
        logger.info("KVK history requested for kingdom %s by %s", kingdom_number, interaction.user.id)

        try:
            result = await self._kvk_service.get_kingdom_stats(kingdom_number)

            if not result.get("success"):
                logger.warning(f"Failed to fetch KVK stats for kingdom {kingdom_number}: {result.get('message')}")
                await reply.fail(self._history_failed(interaction, kingdom_number))
                return

            stats = result.get("data", {})
            details, forecast = await asyncio.gather(
                self._latest_details(kingdom_number, stats), self._next_kvk(kingdom_number)
            )
            card = await render_card(kvk_card_renderer.render_kvk_history_card, kingdom_number, stats)
            embed = self._build_history_embed(
                kingdom_number, stats, pictures=bool(card), details=details, forecast=forecast
            )
            if card:
                embed.set_image(url=f"attachment://{kvk_card_renderer.HISTORY_FILENAME}")
            sent: dict[str, Any] = {
                "embed": embed,
                "files": card_files(
                    card, kvk_card_renderer.HISTORY_FILENAME, f"KvK history of kingdom {kingdom_number}"
                ),
            }
            if site_path is not None:
                sent["view"] = site_view(open_on_site(), site_path)
            await reply.send(**sent)
            logger.info(f"Successfully sent KVK stats for kingdom {kingdom_number}")

        except Exception as e:
            logger.error(f"Error fetching KVK stats for kingdom {kingdom_number}: {e}", exc_info=True)
            await reply.fail(self._history_failed(interaction, kingdom_number))

    @staticmethod
    def _history_failed(interaction: discord.Interaction, kingdom: int) -> discord.Embed:
        return failure_embed(
            tr(
                interaction,
                f"The KvK history of kingdom {kingdom} did not load",
                f"Історія KvK королівства {kingdom} не завантажилася",
            ),
            _again_in_a_minute(interaction),
        )

    async def _send_comparison(
        self,
        interaction: discord.Interaction,
        reply: PublicReply,
        kingdom_a: int,
        kingdom_b: int,
        *,
        site_path: str | None = None,
    ) -> None:
        """Post the comparison of two kingdoms; its only button brings their top alliances and players."""
        logger.info(f"KVK comparison requested for kingdoms {kingdom_a} vs {kingdom_b}")

        try:
            result = await self._kvk_service.compare_kingdoms(kingdom_a, kingdom_b)
            if not result.get("success"):
                await reply.fail(self._comparison_failed(interaction, kingdom_a, kingdom_b))
                return

            data = result.get("data", {})
            stats_a = data.get("kingdom_a", {})
            stats_b = data.get("kingdom_b", {})
            h2h = data.get("head_to_head", {})
            new = [
                kingdom for kingdom, stats in ((kingdom_a, stats_a), (kingdom_b, stats_b)) if stats.get("matchCount") == 0
            ]
            if len(new) == 2:
                description = "Neither kingdom has a recorded KvK match yet."
            elif new:
                description = f"Kingdom {new[0]} has no recorded KvK matches yet."
            else:
                description = direct_matchups(kingdom_a, kingdom_b, h2h)

            embed = discord.Embed(
                title=f"KvK: kingdom {kingdom_a} vs {kingdom_b}",
                description=description,
                color=EmbedColors.INFO,
            )
            card = await render_card(
                kvk_card_renderer.render_kvk_compare_card, kingdom_a, kingdom_b, stats_a, stats_b, h2h
            )
            if card is not None:
                embed.set_image(url=f"attachment://{kvk_card_renderer.COMPARE_FILENAME}")
            elif len(new) < 2:
                for kingdom, stats in ((kingdom_a, stats_a), (kingdom_b, stats_b)):
                    embed.add_field(name=f"Kingdom {kingdom}", value=self._record_text(stats), inline=True)
            view: discord.ui.View | None = None
            if self.has_dossier:
                view = comparison_view(kingdom_a, kingdom_b, interaction.user.id, site_path)
            elif site_path is not None:
                view = site_view(open_on_site(), site_path)
            sent: dict[str, Any] = {
                "embed": fit_embed(embed),
                "files": card_files(
                    card,
                    kvk_card_renderer.COMPARE_FILENAME,
                    f"KvK records of kingdoms {kingdom_a} and {kingdom_b} side by side",
                ),
            }
            if view is not None:
                sent["view"] = view
            await reply.send(**sent)
            logger.info(f"Successfully compared kingdoms {kingdom_a} and {kingdom_b}")
        except Exception as e:
            logger.error(f"Error comparing kingdoms {kingdom_a} vs {kingdom_b}: {e}", exc_info=True)
            await reply.fail(self._comparison_failed(interaction, kingdom_a, kingdom_b))

    @staticmethod
    def _comparison_failed(interaction: discord.Interaction, kingdom_a: int, kingdom_b: int) -> discord.Embed:
        return failure_embed(
            tr(
                interaction,
                f"Kingdoms {kingdom_a} and {kingdom_b} could not be compared",
                f"Не вдалося порівняти королівства {kingdom_a} і {kingdom_b}",
            ),
            _again_in_a_minute(interaction),
        )

    # ------------------------------------------------------------ top alliances and players

    async def send_tops(
        self, interaction: discord.Interaction, kingdom_a: int, kingdom_b: int, *, private: bool = False
    ) -> None:
        """The button **Top alliances and players**: two pictures for the two kingdoms.

        Posted in the channel in English, or with ``private`` only for whoever pressed, in
        their language. A failure is always said privately.
        """
        if await self._reject_invalid_kingdoms(interaction, kingdom_a, kingdom_b):
            return
        if self._dossier_service is None:
            await interaction.response.send_message(
                embed=failure_embed(
                    tr(interaction, "This does not work here yet", "Тут це ще не працює"),
                    tr(
                        interaction,
                        "The bot owners have not connected the game data.",
                        "Власники бота не підключили дані гри.",
                    ),
                ),
                ephemeral=True,
            )
            return
        # Each press asks for several lookups, so it has a per-user limit.
        retry_after = self._dossier_button_retry_after(interaction.user.id)
        if retry_after:
            seconds = math.ceil(retry_after)
            await interaction.response.send_message(
                embed=problem_embed(
                    tr(interaction, "Slow down", "Не так швидко"),
                    tr(interaction, f"Try again in {seconds} s.", f"Спробуйте ще раз за {seconds} с."),
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(thinking=True, ephemeral=True)
        reply = PublicReply(interaction, private=True, receipt=tr(interaction, "Ready.", "Готово."))
        logger.info("KvK tops requested for %s vs %s by %s", kingdom_a, kingdom_b, interaction.user.id)

        try:
            dossier = await self._dossier_service.build_dossier(kingdom_a, kingdom_b)
            # A source that failed is a part that says so; without any ranking there is nothing to post.
            sides = [dossier.get(side) or {} for side in ("kingdom_a", "kingdom_b")]
            if not any((side.get(name) or {}).get("ok") for side in sides for name in self.RANKINGS):
                logger.warning("No KvK tops loaded for %s vs %s", kingdom_a, kingdom_b)
                await reply.fail(self._tops_failed(interaction))
                return
            embeds, files = await self._build_dossier_message(
                kingdom_a, kingdom_b, dossier, locale=interaction if private else None
            )
            if private:
                await interaction.followup.send(embeds=embeds, files=files, ephemeral=True)
            else:
                await reply.send(embeds=embeds, files=files)
        except Exception as e:
            logger.error("Error building KvK tops for %s vs %s: %s", kingdom_a, kingdom_b, e, exc_info=True)
            await reply.fail(self._tops_failed(interaction))

    @staticmethod
    def _tops_failed(interaction: discord.Interaction) -> discord.Embed:
        return failure_embed(
            tr(
                interaction,
                "The top alliances and players did not load",
                "Найсильніші альянси й гравці не завантажилися",
            ),
            _again_in_a_minute(interaction),
        )

    # The parts of a dossier that the pictures show.
    RANKINGS = ("alliances", "top_power", "top_kills")
    DOSSIER_ALLIANCES_FILENAME = "kvk-prep-alliances.png"
    DOSSIER_PLAYERS_FILENAME = "kvk-prep-players.png"

    async def _build_dossier_message(
        self, kingdom_a: int, kingdom_b: int, dossier: dict[str, Any], *, locale=None
    ) -> tuple[list[discord.Embed], list[discord.File]]:
        """The rankings as two picture cards, or everything known as text when they cannot be drawn."""
        intel_a = dossier.get("kingdom_a") or {}
        intel_b = dossier.get("kingdom_b") or {}
        names = (f"Kingdom {kingdom_a}", f"Kingdom {kingdom_b}")
        alliances = await render_card(
            ranking_card_renderer.render_versus_card,
            *names,
            [
                VersusSection(
                    "Top alliances by power",
                    "",
                    rows_a=ranked_rows(intel_a.get("alliances"), "power"),
                    rows_b=ranked_rows(intel_b.get("alliances"), "power"),
                )
            ],
        )
        players = await render_card(
            ranking_card_renderer.render_versus_card,
            *names,
            [
                VersusSection(
                    "Top players by power",
                    "",
                    rows_a=ranked_rows(intel_a.get("top_power"), "score"),
                    rows_b=ranked_rows(intel_b.get("top_power"), "score"),
                ),
                VersusSection(
                    "Top players by kills",
                    "",
                    rows_a=ranked_rows(intel_a.get("top_kills"), "score"),
                    rows_b=ranked_rows(intel_b.get("top_kills"), "score"),
                ),
            ],
            first=False,
        )
        if alliances is None or players is None:
            return [self._build_dossier_text(kingdom_a, kingdom_b, dossier, locale=locale)], []
        # The comparison above has the meetings and both records: only the castles are new.
        embed = discord.Embed(
            title=self._tops_title(kingdom_a, kingdom_b, locale),
            description=self._castles_text(((kingdom_a, intel_a), (kingdom_b, intel_b)), locale) or None,
            color=EmbedColors.INFO,
        )
        embed.set_image(url=f"attachment://{self.DOSSIER_ALLIANCES_FILENAME}")
        second = discord.Embed(color=embed.color)
        second.set_image(url=f"attachment://{self.DOSSIER_PLAYERS_FILENAME}")
        both = tr(locale, f"K{kingdom_a} and K{kingdom_b}", f"K{kingdom_a} і K{kingdom_b}")
        files = [
            *card_files(
                alliances,
                self.DOSSIER_ALLIANCES_FILENAME,
                tr(locale, f"Top alliances of {both}", f"Найсильніші альянси {both}"),
            ),
            *card_files(
                players, self.DOSSIER_PLAYERS_FILENAME, tr(locale, f"Top players of {both}", f"Найсильніші гравці {both}")
            ),
        ]
        return [embed, second], files

    @staticmethod
    def _tops_title(kingdom_a: int, kingdom_b: int, locale) -> str:
        return tr(
            locale,
            f"Top alliances and players of K{kingdom_a} and K{kingdom_b}",
            f"Найсильніші альянси й гравці K{kingdom_a} і K{kingdom_b}",
        )

    @staticmethod
    def _castles_text(sides: tuple[tuple[int, dict[str, Any]], ...], locale) -> str:
        """The castles each kingdom took and lost in KvK. History: who holds one now is not known."""
        known, lines = [], []
        for kingdom, intel in sides:
            section = intel.get("castle") or {}
            if not section.get("ok"):
                lines.append(
                    tr(
                        locale,
                        f"The castle history of K{kingdom} did not load.",
                        f"Історія замків K{kingdom} не завантажилася.",
                    )
                )
                continue
            taken, lost = section["data"].get("taken"), section["data"].get("lost")
            if taken is not None and lost is not None:
                known.append(
                    tr(
                        locale,
                        f"K{kingdom} took {taken} and lost {lost}",
                        f"K{kingdom} узяло {taken} і втратило {lost}",
                    )
                )
        if known:
            lines.insert(0, tr(locale, "Castles in KvK: ", "Замки в KvK: ") + ", ".join(known))
        return "\n".join(lines)

    def _build_dossier_text(
        self, kingdom_a: int, kingdom_b: int, dossier: dict[str, Any], *, locale=None
    ) -> discord.Embed:
        """Without the pictures: the meetings, each kingdom's castles and record, and the rankings."""
        embed = discord.Embed(
            title=self._tops_title(kingdom_a, kingdom_b, locale),
            description=direct_matchups(kingdom_a, kingdom_b, dossier_meetings(dossier), locale),
            color=EmbedColors.INFO,
        )
        for kid, intel in ((kingdom_a, dossier.get("kingdom_a") or {}), (kingdom_b, dossier.get("kingdom_b") or {})):
            lines = [
                *self._castle_lines(intel.get("castle"), locale),
                *self._history_lines(intel.get("kvk_history"), locale),
            ]
            embed.add_field(
                name=tr(locale, f"Kingdom {kid}", f"Королівство {kid}"), value="\n".join(lines), inline=False
            )
            for name, section, value_key in (
                (tr(locale, f"K{kid} top alliances", f"K{kid}: альянси за силою"), "alliances", "power"),
                (tr(locale, f"K{kid} top power", f"K{kid}: гравці за силою"), "top_power", "score"),
                (tr(locale, f"K{kid} top kills", f"K{kid}: гравці за вбивствами"), "top_kills", "score"),
            ):
                embed.add_field(name=name, value=self._format_ranking(intel.get(section), value_key, locale), inline=True)
        return fit_embed(embed)

    def _castle_lines(self, section: dict[str, Any] | None, locale=None) -> list[str]:
        """Castles taken and lost in KvK, and the last one that changed hands."""
        if not section or not section.get("ok"):
            return [tr(locale, "Castle history did not load.", "Історія замків не завантажилася.")]
        data = section["data"]
        lines = []
        if data.get("taken") is not None and data.get("lost") is not None:
            lines.append(
                tr(
                    locale,
                    f"Castles in KvK: {data['taken']} taken, {data['lost']} lost",
                    f"Замки в KvK: узято {data['taken']}, утрачено {data['lost']}",
                )
            )
        last = data.get("last")
        if last:
            did = (
                tr(locale, "Took the castle of", "Узяло замок")
                if last["taken"]
                else tr(locale, "Lost its castle to", "Віддало свій замок")
            )
            if last["latest_kvk"]:
                when = tr(locale, "in the last KvK", "в останньому KvK")
            elif last["date"]:
                when = tr(locale, "on ", "") + _day(last["date"], locale)
            else:
                when = tr(locale, "in a KvK", "у KvK")
            king = ""
            if last.get("king"):
                name = escape(last["king"], 18)
                king = tr(locale, f", **{name}** became king", f", новий король: **{name}**")
            lines.append(f"{did} K{last['opponent']} {when}{king}")
        return lines

    def _history_lines(self, section: dict[str, Any] | None, locale=None) -> list[str]:
        """The kingdom's KvK record and its last match."""
        if not section or not section.get("ok"):
            return [tr(locale, "Match history did not load.", "Історія матчів не завантажилася.")]
        summary = section["data"]
        if not summary.get("matchCount"):
            return [tr(locale, "No recorded KvK matches yet", "Записаних матчів KvK ще немає")]
        lines = record_lines(summary, locale)
        for match in summary.get("recent") or []:
            last = f"{self._match_name(match, locale)}, {self._results(match, locale)}"
            lines.append(
                self._ahead(match, locale)
                if is_ahead(match)
                else tr(locale, f"Last match: {last}", f"Останній матч: {last}")
            )
        return lines

    def _format_ranking(self, section: dict[str, Any] | None, value_key: str, locale=None) -> str:
        """A ranking of alliances or players, one a line."""
        if not section or not section.get("ok"):
            return tr(locale, "Did not load.", "Не завантажилося.")
        rows = section["data"] or []
        if not rows:
            return tr(locale, "The ranking is empty.", "Рейтинг порожній.")
        lines = []
        for index, row in enumerate(rows, 1):
            tag = f"[{row['abbr']}] " if row.get("abbr") else ""
            name = escape(f"{tag}{shown_name(row.get('name'), row.get('player_id'))}", 20)
            lines.append(f"{row.get('rank') or index}. {name} **{compact(row.get(value_key))}**")
        return "\n".join(lines)

    @staticmethod
    def _match_name(match: dict[str, Any], locale=None) -> str:
        season, opponent = match.get("season_id"), match.get("opponent")
        against = tr(locale, "against", "проти")
        return f"#{season if season is not None else '?'} {against} K{opponent if opponent is not None else '?'}"

    def _ahead(self, match: dict[str, Any], locale=None) -> str:
        """``KvK #22 against K1012, castle battle on 2 Jan 2027``, on the day of the battle also
        ``, preparation won``: a match that ``is_ahead``."""
        told = [f"KvK {self._match_name(match, locale)}"]
        day = _day(match.get("season_date"), locale)
        if day:
            told.append(tr(locale, f"castle battle on {day}", f"битва за замок {day}"))
        if not day or match.get("prepResult") in {"win", "loss"}:
            told.append(self._results(match, locale))
        return ", ".join(told)

    @staticmethod
    def _results(match: dict[str, Any], locale=None) -> str:
        """``castle won, preparation lost``: the results that are known."""
        outcomes = {"win": tr(locale, "won", "виграно"), "loss": tr(locale, "lost", "програно")}
        castle, prep = outcomes.get(match.get("castleResult")), outcomes.get(match.get("prepResult"))
        known = [
            f"{what} {outcome}"
            for what, outcome in (
                (tr(locale, "castle", "замок"), castle),
                (tr(locale, "preparation", "підготовку"), prep),
            )
            if outcome
        ]
        return ", ".join(known) or tr(locale, "no result yet", "результату ще немає")

    # ------------------------------------------------------------ match history

    def _build_latest_match_summary(self, latest: dict[str, Any]) -> str:
        """The most recent match in two sentences."""
        when = f" on {_day(latest['season_date'])}" if latest.get("season_date") else ""
        return f"Last match: {self._match_name(latest)}{when}. {_capitalized(self._results(latest))}."

    def _format_history_line(self, entry: dict[str, Any]) -> str:
        """One match of the text history, in two short lines."""
        when = f", {_day(entry['season_date'])}" if entry.get("season_date") else ""
        side = {"attacker": ", attacking", "defender": ", defending"}.get(entry.get("side"), "")
        results = _capitalized(self._results(entry))
        return f"**{self._match_name(entry)}**{when}{side}\n{results}{self._prep_points(entry)}"

    def _prep_points(self, entry: dict[str, Any]) -> str:
        points, theirs = entry.get("prepPoints"), entry.get("opponentPrepPoints")
        if points is None or theirs is None:
            return ""
        return f", {compact(points)} to {compact(theirs)}"

    async def _latest_details(self, kingdom: int, stats: dict[str, Any]) -> KvkRecord | None:
        """The kingdom's KvK details: preparation points join its history rows, and the
        running or just finished KvK is returned."""
        if self._details_service is None:
            return None
        records = await self._details_service.seasons(kingdom)
        add_prep_points(stats.get("history") or [], records)
        latest = latest_played(records)
        if latest is None:
            return None
        fill_result(latest, stats.get("history") or [])
        ends = latest.ends_at
        if ends is not None and datetime.now(UTC) - ends > timedelta(days=DETAILS_SHOWN_AFTER_END_DAYS):
            return None
        return latest

    async def _next_kvk(self, kingdom: int) -> KvkForecast | None:
        """The next KvK while its opponent is not drawn yet."""
        return await self._forecast_service.next_kvk(kingdom) if self._forecast_service is not None else None

    def _build_history_embed(
        self,
        kingdom_number: int,
        stats: dict[str, Any],
        *,
        pictures: bool = False,
        details: KvkRecord | None = None,
        forecast: KvkForecast | None = None,
    ) -> discord.Embed:
        """What people ask about now, in the title and the text: the running or drawn KvK, else
        when the next one is, else how the last one ended, else the history.

        With ``pictures`` the record and the last matches are on the attached card, without it
        they follow as text. A kept forecast may be older than the draw: a drawn KvK wins over it,
        also one that only kingshot.net lists so far.
        """
        now = datetime.now(UTC)
        history = stats.get("history") or []
        ahead = history[0] if history and is_ahead(history[0], now) else None
        played = history[1:] if ahead is not None else history
        phase = details.phase(now) if details is not None else None
        last_kvk = None
        if phase in UNDER_WAY:
            title, lines = self._running_kvk(kingdom_number, details, now)
        elif ahead is not None and phase in {None, "ended"}:
            # Without its details, or with those of the KvK before it.
            title, lines = f"KvK history of kingdom {kingdom_number}", [f"{self._ahead(ahead)}."]
        elif forecast is not None:
            title, lines = f"Next KvK of kingdom {kingdom_number}", self._forecast_lines(forecast)
            last_kvk = self._last_kvk(kingdom_number, details, history)
        elif details is not None:
            title, lines = self._finished_kvk(kingdom_number, details, now)
        elif stats.get("matchCount") is None:
            title, lines = f"KvK history of kingdom {kingdom_number}", ["Match history did not load."]
        elif not history:
            title, lines = f"Kingdom {kingdom_number} has no recorded KvK matches yet", []
        else:
            title = f"KvK history of kingdom {kingdom_number}"
            # Without the card the last match is the first of the list below.
            lines = [self._build_latest_match_summary(history[0])] if pictures else []
        embed = discord.Embed(title=title, description="\n".join(lines) or None, color=EmbedColors.INFO)
        if last_kvk is not None:
            embed.add_field(name=last_kvk[0], value=last_kvk[1], inline=False)
        if pictures or not history:
            return fit_embed(embed)
        embed.add_field(name="All KvKs", value=self._record_text(stats), inline=False)
        # Newest first, as the service returns them.
        matches = [self._format_history_line(entry)[:200] for entry in played[:HISTORY_TEXT_MATCHES]]
        for start in range(0, len(matches), HISTORY_TEXT_MATCHES_PER_FIELD):
            embed.add_field(
                name="Last matches" if start == 0 else "Last matches (continued)",
                value="\n".join(matches[start:start + HISTORY_TEXT_MATCHES_PER_FIELD]),
                inline=False,
            )
        return fit_embed(embed)

    @staticmethod
    def _forecast_lines(forecast: KvkForecast) -> list[str]:
        """When the draw, the preparation and the battle are, and who is about as strong."""
        lines = [
            f"The opponent is drawn around {stamp(forecast.draw_at, 'f')}, {stamp(forecast.draw_at, 'R')}",
            f"Preparation starts {stamp(forecast.prep_start, 'f')}",
            f"Castle battle {stamp(forecast.battle_at, 'f')}",
        ]
        if forecast.closest:
            lines.append("Closest in strength: " + ", ".join(f"K{kingdom}" for kingdom in forecast.closest))
        return lines

    def _running_kvk(self, kingdom: int, record: KvkRecord, now: datetime) -> tuple[str, list[str]]:
        """Title and text of a KvK that is drawn and not over: whom it is against, who is ahead, when."""
        against, battle = f"KvK against K{record.opponent}", record.battle_at
        phase, prep = record.phase(now), record.prep or {}
        if phase == "matchmaking":
            return f"Next {against}", [
                f"Preparation starts {stamp(record.prep_start, 'f')}, {stamp(record.prep_start, 'R')}",
                f"Castle battle {stamp(battle, 'f')}",
            ]
        score = score_line(record, prep) if has_both(prep) else ""
        if phase == "preparation":
            title = f"{against}, preparation" + (f" day {day}" if (day := record.prep_day(now)) else "")
            lines = [
                score,
                self._days_line(kingdom, record),
                self._best_of_last_day(kingdom, record, now),
                f"Castle battle {stamp(battle, 'f')}, {stamp(battle, 'R')}",
            ]
        else:
            title = f"{against}, castle battle"
            ends = f"{stamp(record.battle_end, 'f')}, {stamp(record.battle_end, 'R')}"
            if record.attack_side is not None:
                defender = record.opponent if record.attack_side == kingdom else kingdom
                ends = f"K{record.attack_side} attacks, K{defender} defends, until {ends}"
            else:
                # Who attacks is known soon after the preparation, not at its last minute.
                ends = f"It ends {ends}"
            lines = [ends, score and f"Preparation: {score}"]
        return title, [line for line in lines if line]

    @staticmethod
    def _finished_kvk(kingdom: int, record: KvkRecord, now: datetime) -> tuple[str, list[str]]:
        """Title and text of the last KvK while nothing is known about the next one."""
        against = f"KvK against K{record.opponent}"
        lines = result_lines(record)
        if record.winner is not None:
            title = f"{against}: K{record.winner} won the castle battle"
        elif record.phase(now) == "unknown":
            title = against
        else:
            title = f"{against} is over"
            lines.insert(0, "The winner of the castle battle is not known yet")
        if record.next_draw is not None and record.next_draw > now:
            lines.append(f"The next opponent is drawn around {stamp(record.next_draw, 'D')}")
        return title, lines

    def _last_kvk(
        self, kingdom: int, record: KvkRecord | None, history: list[dict[str, Any]]
    ) -> tuple[str, str] | None:
        """The last KvK as a field under the next one, or None for a kingdom without any."""
        if record is None:
            if not history:
                return None
            last = history[0]
            day = f"{_day(last['season_date'])}: " if last.get("season_date") else ""
            name = f"Last KvK, against K{last['opponent']}" if last.get("opponent") is not None else "Last KvK"
            return name, _capitalized(day + self._results(last))
        lines = ["The winner of the castle battle is not known yet"]
        if record.winner is not None:
            lines = [f"Castle {'won' if record.winner == kingdom else 'lost'}"]
            if record.attack_side is not None:
                lines[0] += f", K{kingdom} {'attacked' if record.attack_side == kingdom else 'defended'}"
        prep = record.prep or {}
        if has_both(prep):
            winner = preparation_winner(record)
            outcome = "" if winner is None else " won" if winner == kingdom else " lost"
            lines.append(f"Preparation{outcome}: {score_line(record, prep)}")
        return f"Last KvK, against K{record.opponent}", "\n".join(lines)

    @staticmethod
    def _days_line(kingdom: int, record: KvkRecord) -> str:
        """``K830 won day 3, K914 won days 1 and 2``: the numbers of the days, not a count.

        A day still running, or level, has no leader: nobody won it.
        """
        won = []
        for side in (kingdom, record.opponent):
            days = [
                str(day.get("day"))
                for day in (record.prep or {}).get("days") or []
                if day.get("leader") == side and day.get("points") is not None
            ]
            if days:
                won.append(f"K{side} won {'day' if len(days) == 1 else 'days'} {listed(days)}")
        return ", ".join(won)

    @staticmethod
    def _best_of_last_day(kingdom: int, record: KvkRecord, now: datetime) -> str:
        """The kingdom's first players on the last preparation day on record."""
        days = sorted(
            (int(day), board)
            for day, board in (record.boards or {}).items()
            if str(day).isdigit() and isinstance(board, dict) and board.get("entries")
        )
        if not days:
            return ""
        day, board = days[-1]
        names = []
        for entry in [entry for entry in board["entries"] if entry.get("kingdom") == kingdom][:DETAILS_TOP_PLAYERS]:
            tag = f"[{entry['tag']}] " if entry.get("tag") else ""
            name = escape(f"{tag}{shown_name(entry.get('name'), entry.get('playerId'))}", 32)
            names.append(f"{name} {compact(entry.get('score'))}")
        if not names:
            return ""
        when = " so far" if day == record.prep_day(now) else "" if board.get("final") else ", before it ended"
        return f"K{kingdom}'s best on day {day}{when}: " + ", ".join(names)

    def _record_text(self, stats: dict[str, Any]) -> str:
        """A kingdom's whole record as text, for when its card cannot be drawn."""
        lines = record_lines(stats)
        for did, count, ended, held in (
            ("Attacked", "attacks", "took the castle", "castleCaptures"),
            ("Defended", "defenses", "held it", "defensesHeld"),
        ):
            if stats.get(count) is not None and stats.get(held) is not None:
                lines.append(f"{did} {plural(stats[count], 'time')}, {ended} {plural(stats[held], 'time')}")
        return "\n".join(lines) or "The record did not load."
