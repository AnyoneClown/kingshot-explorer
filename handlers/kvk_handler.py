import asyncio
import logging
import time
from datetime import date, datetime, timedelta, UTC
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from services import kvk_card_renderer, ranking_card_renderer
from services.card_drawing import as_number, compact_number
from services.kvk_forecast_service import KvkForecast
from services.kvk_service import IKVKService
from services.kvk_tracker import KvkRecord, add_prep_points, fill_result, latest_played
from services.ranking_card_renderer import RankedRow, VersusSection
from handlers.i18n import plural, tr
from handlers.kingdom_default import PublicReply, defer_for_kingdom, server_kingdom
from handlers.permissions import interaction_guild_id
from handlers.ui import EmbedColors, OwnedView, build_status_embed, card_files, render_card, site_button, site_view

logger = logging.getLogger(__name__)

MAX_KINGDOM_NUMBER = 99999
# Public panels stay usable for a typical channel discussion.
BROWSE_PANEL_TIMEOUT_SECONDS = 900
EMBED_TOTAL_LIMIT = 6000
EMBED_FIELD_LIMIT = 1024
# Matches listed as text when the history card cannot be drawn.
HISTORY_TEXT_MATCHES = 10
HISTORY_TEXT_MATCHES_PER_FIELD = 5
# A finished KvK's details stay under the history this long.
DETAILS_SHOWN_AFTER_END_DAYS = 21
DETAILS_TOP_PLAYERS = 3
# Phases of a KvK whose opponent is drawn and which is not over yet.
UNDER_WAY = {"matchmaking", "preparation", "battle"}


OUTCOMES = {"win": "won", "loss": "lost"}


def _listed(items: list[str]) -> str:
    """``1``, ``1 and 2``, ``1, 2 and 3``."""
    return " and ".join(part for part in (", ".join(items[:-1]), *items[-1:]) if part)


def _day(value: Any) -> str:
    """A KvK's date as people write it (``5 Dec 2026``); what is no date stays as it is."""
    try:
        day = date.fromisoformat(str(value))
    except ValueError:
        return str(value or "")
    return f"{day.day} {day:%b %Y}"


def _went_wrong(interaction) -> str:
    return tr(interaction, "Something went wrong", "Щось пішло не так")


class KVKCompareView(OwnedView):
    """The one control under a comparison: the prep dossier of the two kingdoms.

    The caller's press posts the dossier in the channel; anyone else's press gets the
    same dossier privately instead of a refusal.
    """

    def __init__(self, handler, kingdom_number: int, opponent: int, author_id: int, site_path: str | None = None):
        super().__init__(author_id, timeout=BROWSE_PANEL_TIMEOUT_SECONDS)
        self.handler = handler
        self.kingdom_number = kingdom_number
        self.opponent = opponent
        if site_path is not None:
            self.add_item(site_button("KvK on the site", site_path))

    async def _dossier(self, interaction: discord.Interaction, *, private: bool) -> None:
        # Each click builds a dossier from several lookups, so it has a per-user limit.
        retry_after = self.handler._dossier_button_retry_after(interaction.user.id)
        if retry_after:
            await interaction.response.send_message(
                tr(
                    interaction,
                    f"Slow down. Try again in {retry_after:.0f} s.",
                    f"Не так швидко. Спробуйте ще раз за {retry_after:.0f} с.",
                ),
                ephemeral=True,
            )
            return
        await self.handler._handle_kvk_prep(interaction, self.kingdom_number, self.opponent, private=private)

    async def send_private_copy(self, interaction: discord.Interaction) -> bool:
        await self._dossier(interaction, private=True)
        return True

    @discord.ui.button(label="Prep dossier", style=discord.ButtonStyle.success)
    async def dossier_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        del button
        await self._dossier(interaction, private=False)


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
            dossier_service: Optional ``KvKDossierService``; enables the "Prep dossier"
                button on comparisons.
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
        """Register ``/kvk``: one kingdom shows its history, two kingdoms a comparison."""

        @self._bot.tree.command(
            name="kvk",
            description="KvK history of a kingdom, or a comparison of two kingdoms",
        )
        @app_commands.describe(
            kingdom="Kingdom number. Leave empty to use this server's kingdom",
            opponent="A second kingdom: compares the two instead of showing the history",
        )
        async def kvk(
            interaction: discord.Interaction,
            kingdom: app_commands.Range[int, 1, MAX_KINGDOM_NUMBER] | None = None,
            opponent: app_commands.Range[int, 1, MAX_KINGDOM_NUMBER] | None = None,
        ):
            await self._handle_kvk(interaction, kingdom, opponent)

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
            embed=self._build_status_embed(title=problem[0], description=problem[1], color=EmbedColors.WARNING),
            ephemeral=True,
        )
        return True

    async def _handle_kvk(
        self,
        interaction: discord.Interaction,
        kingdom: int | None = None,
        opponent: int | None = None,
    ) -> None:
        """``/kvk``: the history of one kingdom, or a comparison when an opponent is named.

        Without a kingdom the server's kingdom is used, also as the first side of a
        comparison (``/kvk opponent:831``).
        """
        given = [number for number in (kingdom, opponent) if number is not None]
        if given and await self._reject_invalid_kingdoms(interaction, *given):
            return

        kingdom, reply = await defer_for_kingdom(
            interaction,
            kingdom,
            self._guild_configuration_service,
            command="kvk",
            receipt=tr(interaction, "KvK report ready.", "Звіт KvK готовий."),
        )
        if reply is None:
            return

        if opponent is None:
            await self._send_history(interaction, reply, kingdom, site_path=await self._site_path(interaction, reply, kingdom))
            return
        # Checked again: the first kingdom may have come from the server's settings.
        problem = self._kingdom_problem(kingdom, opponent, locale=interaction)
        if problem is not None:
            if reply.from_settings:
                description = problem[1] + tr(
                    interaction,
                    f" This server's kingdom is {kingdom}: name another opponent.",
                    f" Королівство цього сервера — {kingdom}: вкажіть іншого суперника.",
                )
            else:
                description = problem[1]
            await reply.fail(
                self._build_status_embed(title=problem[0], description=description, color=EmbedColors.WARNING)
            )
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
        """Post a kingdom's KvK history: the card, or the same record as text."""
        logger.info("KVK history requested for kingdom %s by %s", kingdom_number, interaction.user.id)

        try:
            result = await self._kvk_service.get_kingdom_stats(kingdom_number)

            if not result.get("success"):
                embed = self._build_status_embed(
                    title=tr(
                        interaction,
                        f"Could not load kingdom {kingdom_number}",
                        f"Не вдалося завантажити королівство {kingdom_number}",
                    ),
                    description=tr(
                        interaction,
                        "Its match history did not load. Check the kingdom number and try again in a minute.",
                        "Його історія матчів не завантажилася. Перевірте номер і спробуйте ще раз за хвилину.",
                    ),
                    color=EmbedColors.ERROR,
                )
                await reply.fail(embed)
                logger.warning(f"Failed to fetch KVK stats for kingdom {kingdom_number}: {result.get('message')}")
                return

            stats = result.get("data", {})
            details, forecast = await asyncio.gather(
                self._latest_details(kingdom_number, stats), self._next_kvk(kingdom_number)
            )
            # A kingdom without matches gets a sentence, not a picture of dashes.
            card = (
                await render_card(kvk_card_renderer.render_kvk_history_card, kingdom_number, stats)
                if stats.get("history")
                else None
            )
            embed = self._build_history_embed(
                kingdom_number, stats, pictures=bool(card), details=details, forecast=forecast
            )
            if card:
                embed.set_image(url=f"attachment://{kvk_card_renderer.HISTORY_FILENAME}")
            sent: dict[str, Any] = {
                "embed": embed,
                "files": card_files(card, kvk_card_renderer.HISTORY_FILENAME, embed.title),
            }
            if site_path is not None:
                sent["view"] = site_view("KvK on the site", site_path)
            await reply.send(**sent)
            logger.info(f"Successfully sent KVK stats for kingdom {kingdom_number}")

        except Exception as e:
            logger.error(f"Error fetching KVK stats for kingdom {kingdom_number}: {e}", exc_info=True)
            await reply.fail(
                self._build_status_embed(
                    title=_went_wrong(interaction),
                    description=tr(
                        interaction,
                        "The KvK history could not be loaded. Try again later.",
                        "Не вдалося завантажити історію KvK. Спробуйте пізніше.",
                    ),
                    color=EmbedColors.ERROR,
                )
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
        """Post the comparison of two kingdoms, with the prep dossier as its only button."""
        logger.info(f"KVK comparison requested for kingdoms {kingdom_a} vs {kingdom_b}")

        try:
            result = await self._kvk_service.compare_kingdoms(kingdom_a, kingdom_b)
            if not result.get("success"):
                await reply.fail(
                    self._build_status_embed(
                        title=tr(interaction, "Comparison failed", "Порівняння не вдалося"),
                        description=tr(
                            interaction,
                            "These kingdoms could not be compared. Try again later.",
                            "Не вдалося порівняти ці королівства. Спробуйте пізніше.",
                        ),
                        color=EmbedColors.ERROR,
                    )
                )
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
                description = self._build_direct_matchups(kingdom_a, kingdom_b, h2h)

            embed = discord.Embed(
                title=f"KvK: kingdom {kingdom_a} vs {kingdom_b}",
                description=description,
                color=EmbedColors.INFO,
            )
            card = None
            if len(new) < 2:
                card = await render_card(
                    kvk_card_renderer.render_kvk_compare_card, kingdom_a, kingdom_b, stats_a, stats_b
                )
                if card is None:
                    for kingdom, stats in ((kingdom_a, stats_a), (kingdom_b, stats_b)):
                        embed.add_field(name=f"Kingdom {kingdom}", value=self._record_text(stats), inline=True)
                else:
                    embed.set_image(url=f"attachment://{kvk_card_renderer.COMPARE_FILENAME}")
            view: discord.ui.View | None = None
            if self.has_dossier:
                view = KVKCompareView(self, kingdom_a, kingdom_b, interaction.user.id, site_path)
            elif site_path is not None:
                view = site_view("KvK on the site", site_path)
            sent: dict[str, Any] = {
                "embed": self._fit_embed(embed),
                "files": card_files(card, kvk_card_renderer.COMPARE_FILENAME, embed.title),
            }
            if view is not None:
                sent.update(view=view, wait=True)
            message = await reply.send(**sent)
            if view is not None:
                view.message = message
            logger.info(f"Successfully compared kingdoms {kingdom_a} and {kingdom_b}")
        except Exception as e:
            logger.error(f"Error comparing kingdoms {kingdom_a} vs {kingdom_b}: {e}", exc_info=True)
            await reply.fail(
                self._build_status_embed(
                    title=_went_wrong(interaction),
                    description=tr(
                        interaction,
                        "The kingdoms could not be compared. Try again later.",
                        "Не вдалося порівняти королівства. Спробуйте пізніше.",
                    ),
                    color=EmbedColors.ERROR,
                )
            )

    def _build_direct_matchups(self, kingdom_a: int, kingdom_b: int, h2h: dict[str, Any]) -> str:
        """How often two kingdoms met, who won what, and how the last meeting ended."""
        summary = h2h.get("kingdom_a") or {}
        count = summary.get("matchCount") if h2h.get("available") else None
        if count is None:
            return "Their direct matches did not load."
        if not count:
            return "They have not met in a KvK yet."
        latest = (h2h.get("matches") or [{}])[0]
        season = latest.get("season_id")
        ending = self._winners(kingdom_a, kingdom_b, latest)
        if count == 1:
            return f"They met once, in KvK #{season if season is not None else '?'}: {ending}."
        lines = [f"They met {count} times."]
        # Each match has one winner, so what one kingdom lost the other one won.
        for label, wins, losses in (("Castle", "wins", "losses"), ("Preparation", "prepWins", "prepLosses")):
            if summary.get(wins) is not None and summary.get(losses) is not None:
                lines.append(f"{label}: K{kingdom_a} won {summary[wins]}, K{kingdom_b} won {summary[losses]}")
        if season is not None:
            lines.append(f"The last was KvK #{season}: {ending}.")
        return "\n".join(lines)

    @staticmethod
    def _winners(kingdom_a: int, kingdom_b: int, match: dict[str, Any]) -> str:
        """Who won what in one meeting of the two (``match`` is told from the first one's side)."""
        sides = {"win": f"K{kingdom_a}", "loss": f"K{kingdom_b}"}
        castle, prep = sides.get(match.get("castleResult")), sides.get(match.get("prepResult"))
        if castle and castle == prep:
            return f"{castle} won both the castle battle and preparation"
        known = [f"{winner} won {what}" for winner, what in ((castle, "the castle battle"), (prep, "preparation")) if winner]
        return ", ".join(known) or "no result yet"

    async def _handle_kvk_prep(
        self, interaction: discord.Interaction, kingdom_a: int, kingdom_b: int, *, private: bool = False
    ):
        """The **Prep dossier** button: a KvK prep dossier for two kingdoms.

        Posted in the channel, or only to whoever pressed with ``private``. A failure is
        always said privately.
        """
        if await self._reject_invalid_kingdoms(interaction, kingdom_a, kingdom_b):
            return
        if self._dossier_service is None:
            await interaction.response.send_message(
                embed=self._build_status_embed(
                    title=tr(interaction, "Prep dossier unavailable", "Досьє підготовки недоступне"),
                    description=tr(
                        interaction,
                        "The prep dossier needs data from Jeabslist, which this bot does not have set up.",
                        "Для досьє підготовки потрібні дані Jeabslist, а в цьому боті їх не налаштовано.",
                    ),
                    color=EmbedColors.ERROR,
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(thinking=True, ephemeral=True)
        reply = PublicReply(
            interaction, private=True, receipt=tr(interaction, "Prep dossier ready.", "Досьє підготовки готове.")
        )
        logger.info("KvK prep dossier requested for %s vs %s by %s", kingdom_a, kingdom_b, interaction.user.id)

        try:
            dossier = await self._dossier_service.build_dossier(kingdom_a, kingdom_b)
            embeds, files = await self._build_dossier_message(kingdom_a, kingdom_b, dossier)
            if private:
                await interaction.followup.send(embeds=embeds, files=files, ephemeral=True)
            else:
                await reply.send(embeds=embeds, files=files)
        except Exception as e:
            logger.error("Error building KvK prep dossier for %s vs %s: %s", kingdom_a, kingdom_b, e, exc_info=True)
            await reply.fail(
                self._build_status_embed(
                    title=_went_wrong(interaction),
                    description=tr(
                        interaction,
                        "The prep dossier could not be built. Try again later.",
                        "Не вдалося зібрати досьє підготовки. Спробуйте пізніше.",
                    ),
                    color=EmbedColors.ERROR,
                )
            )

    # ------------------------------------------------------------ prep dossier

    DOSSIER_ALLIANCES_FILENAME = "kvk-prep-alliances.png"
    DOSSIER_PLAYERS_FILENAME = "kvk-prep-players.png"

    @staticmethod
    def _ranked_rows(section: dict[str, Any] | None, value_key: str) -> list[RankedRow] | None:
        """Rows of a dossier ranking for a card; None when the source did not respond."""
        if not section or not section.get("ok"):
            return None
        rows = []
        for index, row in enumerate(section["data"] or [], 1):
            try:
                value = float(row.get(value_key))
            except (TypeError, ValueError):
                value = None
            rank = row.get("rank") if isinstance(row.get("rank"), int) else index
            rows.append(
                RankedRow(
                    name=KVKHandler._shown_name(row.get("name"), row.get("player_id")),
                    value=value,
                    rank=rank,
                    tag=str(row.get("abbr") or ""),
                    stand_in=f"ID {row['player_id']}" if row.get("player_id") else "",
                )
            )
        return rows

    @staticmethod
    def _shown_name(name: Any, player_id: Any = None) -> str:
        """A name; without one the Governor ID, which ``/player`` finds. The game's internal
        number is never shown: people would read it as a Governor ID."""
        return str(name or (f"ID {player_id}" if player_id else "No name"))

    async def _build_dossier_message(
        self, kingdom_a: int, kingdom_b: int, dossier: dict[str, Any]
    ) -> tuple[list[discord.Embed], list[discord.File]]:
        """The dossier with its rankings as picture cards, or as one text embed when they cannot be drawn."""
        intel_a = dossier.get("kingdom_a") or {}
        intel_b = dossier.get("kingdom_b") or {}
        names = (f"Kingdom {kingdom_a}", f"Kingdom {kingdom_b}")
        alliances = await render_card(
            ranking_card_renderer.render_versus_card,
            *names,
            [
                VersusSection(
                    "Top alliances by power",
                    rows_a=self._ranked_rows(intel_a.get("alliances"), "power"),
                    rows_b=self._ranked_rows(intel_b.get("alliances"), "power"),
                )
            ],
        )
        players = await render_card(
            ranking_card_renderer.render_versus_card,
            *names,
            [
                VersusSection(
                    "Top players by power",
                    rows_a=self._ranked_rows(intel_a.get("top_power"), "score"),
                    rows_b=self._ranked_rows(intel_b.get("top_power"), "score"),
                ),
                VersusSection(
                    "Top players by kills",
                    rows_a=self._ranked_rows(intel_a.get("top_kills"), "score"),
                    rows_b=self._ranked_rows(intel_b.get("top_kills"), "score"),
                ),
            ],
            # The first picture of the message has them.
            lights=False,
        )
        if alliances is None or players is None:
            return [self._build_dossier_embed(kingdom_a, kingdom_b, dossier)], []
        embed = self._build_dossier_embed(kingdom_a, kingdom_b, dossier, pictures=True)
        embed.set_image(url=f"attachment://{self.DOSSIER_ALLIANCES_FILENAME}")
        second = discord.Embed(color=embed.color)
        second.set_image(url=f"attachment://{self.DOSSIER_PLAYERS_FILENAME}")
        files = [
            *card_files(alliances, self.DOSSIER_ALLIANCES_FILENAME, f"{embed.title}, top alliances"),
            *card_files(players, self.DOSSIER_PLAYERS_FILENAME, f"{embed.title}, top players"),
        ]
        return [embed, second], files

    def _build_dossier_embed(
        self, kingdom_a: int, kingdom_b: int, dossier: dict[str, Any], *, pictures: bool = False
    ) -> discord.Embed:
        """The two kingdoms' meetings, then a short block for each: its grade, castles and KvK record.

        With ``pictures`` the rankings are left out: they are on the attached cards.
        """
        head_to_head = dossier.get("head_to_head") or {}
        meetings = head_to_head.get("data") or {}
        embed = discord.Embed(
            title=f"KvK prep: kingdom {kingdom_a} vs {kingdom_b}",
            description=self._build_direct_matchups(
                kingdom_a,
                kingdom_b,
                {
                    "available": bool(head_to_head.get("ok")),
                    "kingdom_a": {**(meetings.get("kingdom_a") or {}), "matchCount": meetings.get("match_count") or 0},
                    "matches": meetings.get("recent"),
                },
            ),
            color=EmbedColors.INFO,
        )
        for kid, intel in ((kingdom_a, dossier.get("kingdom_a") or {}), (kingdom_b, dossier.get("kingdom_b") or {})):
            lines = [*self._castle_lines(intel.get("castle")), *self._history_lines(intel.get("kvk_history"))]
            if intel.get("grade"):
                grade = self._escape(str(intel["grade"]), 4)
                lines.insert(0, f"Grade {grade} on Jeabslist, among kingdoms of a similar age")
            embed.add_field(name=f"Kingdom {kid}", value="\n".join(lines), inline=False)
            if pictures:
                continue
            embed.add_field(
                name=f"K{kid} top alliances",
                value=self._format_ranked_alliances(intel.get("alliances")),
                inline=True,
            )
            embed.add_field(name=f"K{kid} top power", value=self._format_ranked_players(intel.get("top_power")), inline=True)
            embed.add_field(name=f"K{kid} top kills", value=self._format_ranked_players(intel.get("top_kills")), inline=True)
        return self._fit_embed(embed)

    def _castle_lines(self, section: dict[str, Any] | None) -> list[str]:
        """Castles taken and lost in KvK. Told as history: who holds a castle now is not known."""
        if not section or not section.get("ok"):
            return ["Castle history did not load."]
        data = section["data"]
        lines = []
        if data.get("taken") is not None and data.get("lost") is not None:
            lines.append(f"Castles in KvK: {data['taken']} taken, {data['lost']} lost")
        last = data.get("last")
        if last:
            did = "Took the castle of" if last["taken"] else "Lost its castle to"
            when = "in the last KvK" if last["latest_kvk"] else f"on {_day(last['date'])}" if last["date"] else "in a KvK"
            king = f", **{self._escape(last['king'], 18)}** became king" if last.get("king") else ""
            lines.append(f"{did} K{last['opponent']} {when}{king}")
        return lines

    def _history_lines(self, section: dict[str, Any] | None) -> list[str]:
        """The kingdom's KvK record and its last match."""
        if not section or not section.get("ok"):
            return ["Match history did not load."]
        summary = section["data"]
        if not summary.get("matchCount"):
            return ["No recorded KvK matches yet"]
        lines = self._record_lines(summary)
        for match in summary.get("recent") or []:
            lines.append(f"Last match: {self._match_name(match)}, {self._results(match)}")
        return lines

    def _format_ranked_alliances(self, section: dict[str, Any] | None) -> str:
        if not section or not section.get("ok"):
            return "Did not load."
        rows = section["data"] or []
        if not rows:
            return "The ranking is empty."
        lines = []
        for index, row in enumerate(rows, 1):
            tag = f"[{row['abbr']}] " if row.get("abbr") else ""
            name = self._escape(f"{tag}{self._shown_name(row.get('name'))}", 20)
            lines.append(f"{index}. {name} · {self._compact_number(row.get('power'))}")
        return "\n".join(lines)

    def _format_ranked_players(self, section: dict[str, Any] | None) -> str:
        if not section or not section.get("ok"):
            return "Did not load."
        rows = section["data"] or []
        if not rows:
            return "The ranking is empty."
        lines = []
        for index, row in enumerate(rows, 1):
            tag = f"[{row['abbr']}] " if row.get("abbr") else ""
            name = self._escape(f"{tag}{self._shown_name(row.get('name'), row.get('player_id'))}", 20)
            lines.append(f"{row.get('rank') or index}. {name} · {self._compact_number(row.get('score'))}")
        return "\n".join(lines)

    @staticmethod
    def _match_name(match: dict[str, Any]) -> str:
        season, opponent = match.get("season_id"), match.get("opponent")
        return f"#{season if season is not None else '?'} against K{opponent if opponent is not None else '?'}"

    @staticmethod
    def _results(match: dict[str, Any]) -> str:
        """``castle won, preparation lost``: the results that are known."""
        castle, prep = OUTCOMES.get(match.get("castleResult")), OUTCOMES.get(match.get("prepResult"))
        known = [f"{what} {outcome}" for what, outcome in (("castle", castle), ("preparation", prep)) if outcome]
        return ", ".join(known) or "no result yet"

    @staticmethod
    def _escape(text: str, limit: int) -> str:
        text = text.strip()
        if len(text) > limit:
            text = text[: limit - 1] + "…"
        return discord.utils.escape_markdown(discord.utils.escape_mentions(text))

    @staticmethod
    def _compact_number(value: Any) -> str:
        return "?" if as_number(value) is None else compact_number(value)

    @staticmethod
    def _fit_embed(embed: discord.Embed) -> discord.Embed:
        """Keep every field and the total inside Discord's embed limits."""
        for index, field in enumerate(embed.fields):
            value = str(field.value) or "–"
            if len(value) > EMBED_FIELD_LIMIT:
                value = value[: EMBED_FIELD_LIMIT - 1] + "…"
            embed.set_field_at(index, name=str(field.name)[:256], value=value, inline=field.inline)
        while len(embed) > EMBED_TOTAL_LIMIT and embed.fields:
            index, field = max(enumerate(embed.fields), key=lambda item: len(str(item[1].value)))
            value = str(field.value)
            if len(value) <= 1:
                break
            keep = max(1, len(value) - (len(embed) - EMBED_TOTAL_LIMIT) - 1)
            embed.set_field_at(index, name=field.name, value=value[:keep] + "…", inline=field.inline)
        return embed

    # ------------------------------------------------------------ match history

    @staticmethod
    def _build_status_embed(title: str, description: str, color: discord.Color) -> discord.Embed:
        """Build consistent response embeds for KVK commands."""
        return build_status_embed(title=title, description=description, color=color)

    def _build_latest_match_summary(self, latest: dict[str, Any]) -> str:
        """The most recent match in two sentences."""
        when = f" on {_day(latest['season_date'])}" if latest.get("season_date") else ""
        results = self._results(latest)
        return f"Last match: {self._match_name(latest)}{when}. {results[0].upper()}{results[1:]}."

    def _format_history_line(self, entry: dict[str, Any]) -> str:
        """One match of the text history, in two short lines."""
        when = f", {_day(entry['season_date'])}" if entry.get("season_date") else ""
        side = {"attacker": ", attacking", "defender": ", defending"}.get(entry.get("side"), "")
        results = self._results(entry)
        return f"**{self._match_name(entry)}**{when}{side}\n{results[0].upper()}{results[1:]}{self._prep_points(entry)}"

    def _prep_points(self, entry: dict[str, Any]) -> str:
        points, theirs = entry.get("prepPoints"), entry.get("opponentPrepPoints")
        if points is None or theirs is None:
            return ""
        return f", {self._compact_number(points)} to {self._compact_number(theirs)}"

    async def _latest_details(self, kingdom: int, stats: dict[str, Any]) -> KvkRecord | None:
        """The kingdom's KvK details: preparation points join its history rows, and the
        running or just finished KvK is returned for its own field."""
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
        """The record of a kingdom.

        With ``pictures`` the numbers and the last seasons are on the attached card, and
        the text only names the last match; without it the numbers are text, with the last
        matches listed. The running or last KvK's details (``details``) are a field of
        their own in both, and take the place of that sentence. Between two KvKs the next
        one (``forecast``) is a field too.
        """
        history = stats.get("history") or []
        lines = []
        if stats.get("matchCount") is None:
            lines.append("Match history did not load.")
        elif not history:
            lines.append(f"No KvK matches recorded for kingdom {kingdom_number} yet.")
        elif not pictures:
            lines.append(self._record_text(stats))
        elif details is None:
            lines.append(self._build_latest_match_summary(history[0]))
        embed = discord.Embed(
            title=f"KvK history of kingdom {kingdom_number}",
            description="\n".join(lines) or None,
            color=EmbedColors.INFO,
        )
        if details is not None:
            name, value = self._details_field(kingdom_number, details)
            embed.add_field(name=name, value=value, inline=False)
        # A kept forecast may be older than the draw: a drawn opponent wins over it.
        if forecast is not None and (details is None or details.phase(datetime.now(UTC)) not in UNDER_WAY):
            embed.add_field(name="Next KvK", value=self._forecast_text(forecast), inline=False)
        if pictures:
            return self._fit_embed(embed)
        # Newest first, as the service returns them.
        lines = [self._format_history_line(entry)[:200] for entry in history[:HISTORY_TEXT_MATCHES]]
        for start in range(0, len(lines), HISTORY_TEXT_MATCHES_PER_FIELD):
            embed.add_field(
                name="Last matches" if start == 0 else "Last matches (continued)",
                value="\n".join(lines[start:start + HISTORY_TEXT_MATCHES_PER_FIELD]),
                inline=False,
            )
        return self._fit_embed(embed)

    @staticmethod
    def _forecast_text(forecast: KvkForecast) -> str:
        """When the draw, the preparation and the battle are, and where the opponent comes from."""
        draw = int(forecast.draw_at.timestamp())
        lines = [
            f"Draw expected <t:{draw}:f>, <t:{draw}:R>",
            f"Preparation from <t:{int(forecast.prep_start.timestamp())}:f>",
            f"Castle battle <t:{int(forecast.battle_at.timestamp())}:f>",
            f"The draw decides the opponent. It should be one of kingdoms {forecast.lowest} to {forecast.highest}.",
        ]
        if forecast.closest:
            lines.append("Closest in strength: " + ", ".join(f"K{kingdom}" for kingdom in forecast.closest))
        return "\n".join(lines)

    def _details_field(self, kingdom: int, record: KvkRecord) -> tuple[str, str]:
        """The running or last KvK: the battle's time and sides, preparation by day, the top."""
        now = datetime.now(UTC)
        phase = record.phase(now)
        over = phase not in UNDER_WAY
        opponent = f"K{record.opponent}" if record.opponent else "an unknown kingdom"
        which = "Last KvK" if over else "Next KvK" if phase == "matchmaking" else "KvK now"
        if record.winner is not None:
            state = f", castle {'won' if record.winner == kingdom else 'lost'}"
        elif phase == "preparation":
            state = f", preparation day {record.prep_day(now) or '?'}"
        else:
            state = ", castle battle" if phase == "battle" else ""
        heading = f"{which} against {opponent}{state}"

        lines = []
        role = ""
        if record.attack_side is not None:
            verb = "attack" if record.attack_side == kingdom else "defend"
            role = f"K{kingdom} {verb}{'ed' if over else 's'}"
        battle = record.battle_at
        when = f"Castle battle <t:{int(battle.timestamp())}:f>" if battle is not None else ""
        if when or role:
            lines.append(", ".join(part for part in (when, role) if part))
        prep = record.prep or {}
        points, theirs = prep.get("points"), prep.get("opponentPoints")
        if points is not None and theirs is not None:
            lines.append(f"Preparation **{self._compact_number(points)}** to {self._compact_number(theirs)}")
        # A day still running, or level, has no leader: it is neither won nor lost.
        decided = [day for day in prep.get("days") or [] if day.get("leader") is not None and day.get("points") is not None]
        won = [str(day.get("day")) for day in decided if day["leader"] == kingdom]
        lost = [str(day.get("day")) for day in decided if day["leader"] != kingdom]
        if won:
            lines.append(f"Days won: {_listed(won)}" + (f". Lost: {_listed(lost)}" if lost else ""))
        elif lost:
            lines.append(f"Days lost: {_listed(lost)}")
        top = self._top_of_last_day(kingdom, record)
        if top:
            lines.append(top)
        return heading, "\n".join(lines) or "No details yet."

    def _top_of_last_day(self, kingdom: int, record: KvkRecord) -> str:
        """The kingdom's first players on the last preparation day on record."""
        days = sorted(
            (int(day), board)
            for day, board in (record.boards or {}).items()
            if str(day).isdigit() and isinstance(board, dict) and board.get("entries")
        )
        if not days:
            return ""
        day, board = days[-1]
        ours = [entry for entry in board["entries"] if entry.get("kingdom") == kingdom][:DETAILS_TOP_PLAYERS]
        names = []
        for entry in ours:
            tag = f"[{entry['tag']}] " if entry.get("tag") else ""
            name = self._escape(f"{tag}{self._shown_name(entry.get('name'), entry.get('playerId'))}", 32)
            names.append(f"{name} {self._compact_number(entry.get('score'))}")
        return f"Top of day {day}: " + ", ".join(names) if names else ""

    @staticmethod
    def _record_lines(stats: dict[str, Any]) -> list[str]:
        """``Castle 8-4, won the last 2`` and ``Preparation 6-6``; a count nobody knows is left out."""
        streak = str(stats.get("currentStreak") or "")
        run = ""
        if streak[:1] in {"W", "L"} and streak[1:].isdigit():
            run = f", {'won' if streak[0] == 'W' else 'lost'} the last {'one' if streak[1:] == '1' else streak[1:]}"
        lines = []
        for label, wins, losses, tail in (("Castle", "wins", "losses", run), ("Preparation", "prepWins", "prepLosses", "")):
            if stats.get(wins) is not None and stats.get(losses) is not None:
                lines.append(f"{label} {stats[wins]}-{stats[losses]}{tail}")
        return lines

    def _record_text(self, stats: dict[str, Any]) -> str:
        """A kingdom's whole record as text, for when its card cannot be drawn."""
        lines = self._record_lines(stats)
        for did, count, ended, held in (
            ("Attacked", "attacks", "took the castle", "castleCaptures"),
            ("Defended", "defenses", "held it", "defensesHeld"),
        ):
            if stats.get(count) is not None and stats.get(held) is not None:
                lines.append(f"{did} {plural(stats[count], 'time')}, {ended} {plural(stats[held], 'time')}")
        return "\n".join(lines) or "The record did not load."
