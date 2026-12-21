import asyncio
import logging
from dataclasses import dataclass
from io import BytesIO
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from services import player_card_renderer as card_renderer
from services import scout_card_renderer
from services.card_drawing import as_number, compact_number
from services.leaderboard_service import town_center_label, town_center_name
from services.player_info_service import (
    IPlayerInfoService,
    PlayerInfoUnavailableError,
    is_null_profile,
    uploaded_photo,
)
from services.interaction_tracking_service import InteractionTrackingService
from services.kingshot_data_service import KingshotDataService
from handlers.i18n import tr
from handlers.kingdom_default import PublicReply, defer_for_kingdom
from handlers.ui import EmbedColors, card_file, render_card
from config.logging_config import describe_error

logger = logging.getLogger(__name__)

MAX_KINGDOM_NUMBER = 99999
# /scout shows this many players unless the command asks for another number.
SCOUT_DEFAULT_PLAYERS = scout_card_renderer.DEFAULT_SCOUT_PLAYERS
SCOUT_MAX_PLAYERS = scout_card_renderer.MAX_SCOUT_PLAYERS
# What the badges on a scout card mean; shown above the first picture.
SCOUT_CARD_LEGEND = (
    "Under each player is the Arena defense: hero level and stars, exclusive weapon, hero gear "
    "(`+` is enhancement, red once past +100; the corner number is mastery)."
)


@dataclass
class PlayerCard:
    """The ``/player`` message of one player, and what was looked up for it."""

    embed: discord.Embed
    file: discord.File | None
    player_name: str
    player_data: dict[str, Any]
    ks_data: dict[str, Any] | None


class PlayerInfoHandler:
    """Handles player info Discord commands."""

    # The Data API gateway intermittently returns a null-filled profile.
    EMPTY_PROFILE_ATTEMPTS = 3
    EMPTY_PROFILE_RETRY_SECONDS = 0.5

    # Static artwork used by the player card; tests point this at temporary folders.
    ASSET_DIRS = card_renderer.AssetDirs()
    PLAYER_CARD_FILENAME = "player_card.png"
    # Rendering is pure-Python CPU work in worker threads; keep it from piling up.
    RENDER_CONCURRENCY = 2
    MYSTIC_TRIAL_BOARD_TYPE = 20
    SCOUT_BOARD_TYPE = MYSTIC_TRIAL_BOARD_TYPE
    SCOUT_DEFAULT_PLAYERS = SCOUT_DEFAULT_PLAYERS
    SCOUT_MAX_PLAYERS = SCOUT_MAX_PLAYERS
    # The report is posted after this long, with or without the players' profiles and lineups.
    SCOUT_LOOKUP_SECONDS = 8.0

    def __init__(
        self,
        player_info_service: IPlayerInfoService,
        bot: commands.Bot,
        interaction_tracking_service: InteractionTrackingService | None = None,
        kingshot_data_service: KingshotDataService | None = None,
        guild_configuration_service=None,
        player_avatar_service=None,
    ):
        """
        Initialize player info handler.

        Args:
            player_info_service: Service for fetching player information
            bot: Discord bot instance
            guild_configuration_service: Server settings; gives ``/scout`` the
                server's kingdom when the command names none.
        """
        self._player_info_service = player_info_service
        self._bot = bot
        self._interaction_tracking_service = interaction_tracking_service or InteractionTrackingService()
        self._kingshot_data_service = kingshot_data_service
        self._guild_configuration_service = guild_configuration_service
        # Downloads the photo of a listed player at once, for the web site.
        self._player_avatar_service = player_avatar_service
        self._render_semaphore = asyncio.Semaphore(self.RENDER_CONCURRENCY)
        logger.info("PlayerInfoHandler initialized")

    def register_commands(self):
        """Register all player info commands with the bot."""

        @self._bot.tree.command(name="player", description="Player profile: stats, heroes and governor gear")
        @app_commands.describe(player_id="Governor ID or internal player UID to look up")
        async def get_player_stats(interaction: discord.Interaction, player_id: str):
            """Fetch and display player statistics."""
            await self._handle_player_stats_slash(interaction, player_id)

        @self._bot.tree.command(
            name="scout",
            description="Top Mystic Trial players of a kingdom: power, Arena heroes and their gear",
        )
        @app_commands.describe(
            kingdom="Kingdom number. Leave empty to use this server's kingdom",
            top=f"How many top players to show, 1 to {SCOUT_MAX_PLAYERS}. Leave empty for {SCOUT_DEFAULT_PLAYERS}",
        )
        async def scout_kingdom(
            interaction: discord.Interaction,
            kingdom: app_commands.Range[int, 1, MAX_KINGDOM_NUMBER] | None = None,
            top: app_commands.Range[int, 1, SCOUT_MAX_PLAYERS] = SCOUT_DEFAULT_PLAYERS,
        ):
            """Scout top Mystic Trial players in a kingdom."""
            await self._handle_scout_slash(interaction, kingdom, top)

    async def _handle_player_stats_slash(self, interaction: discord.Interaction, player_id: str):
        """
        Handle the stats command (slash command).

        Args:
            interaction: Discord interaction
            player_id: The player ID to look up
        """
        player_id = str(player_id).strip()
        if not player_id.isdigit():
            await interaction.response.send_message(
                embed=discord.Embed(
                    title=tr(interaction, "⚠️ Invalid Governor ID", "⚠️ Неправильний ID правителя"),
                    description=tr(
                        interaction,
                        "Enter the numeric Governor ID shown on the in-game profile, for example `123456789`.",
                        "Введіть числовий ID правителя з профілю в грі, наприклад `123456789`.",
                    ),
                    color=EmbedColors.WARNING,
                ),
                ephemeral=True,
            )
            return

        # Acknowledge privately: a typo's "not found" is for the caller only, and the card
        # itself is posted publicly once it is ready.
        await interaction.response.defer(thinking=True, ephemeral=True)
        reply = PublicReply(
            interaction, private=True, receipt=tr(interaction, "Player card ready.", "Картка гравця готова.")
        )

        user_info = f"{interaction.user.name}#{interaction.user.discriminator} (ID: {interaction.user.id})"
        guild_info = f"{interaction.guild.name} (ID: {interaction.guild.id})" if interaction.guild else "DM"

        logger.info(f"Stats command for player {player_id} requested by {user_info} in {guild_info}")

        try:
            # Governor IDs first, then internal player UIDs. Outages raise
            # PlayerInfoUnavailableError, handled below without "not found" tracking.
            card = await self.build_player_card(player_id)

            if card is None:
                logger.warning(f"Player {player_id} not found for request by {user_info}")
                not_found_embed = discord.Embed(
                    title=tr(interaction, "❌ Player not found", "❌ Гравця не знайдено"),
                    description=tr(
                        interaction,
                        f"No player has the ID `{player_id}`.\nCheck the Governor ID in the game and try again.",
                        f"Немає гравця з ID `{player_id}`.\nПеревірте ID правителя в грі й спробуйте ще раз.",
                    ),
                    color=EmbedColors.ERROR,
                )
                await reply.fail(not_found_embed)
                await self.track_player_card(interaction.user, player_id, None)
                return

            if card.file:
                await reply.send(embed=card.embed, file=card.file)
            else:
                await reply.send(embed=card.embed)
            logger.info(f"Successfully displayed stats for {card.player_name} (ID: {player_id}) to {user_info}")
            await self.track_player_card(interaction.user, player_id, card)

        except PlayerInfoUnavailableError as e:
            logger.warning("Player lookup unavailable for ID %s requested by %s: %s", player_id, user_info, describe_error(e))
            await reply.fail(
                discord.Embed(
                    title=tr(interaction, "❌ Player lookup unavailable", "❌ Пошук гравців недоступний"),
                    description=tr(
                        interaction,
                        "The player data service is unavailable right now, so this ID could not be checked. "
                        "Try again in a minute.",
                        "Сервіс даних гравців зараз недоступний, тож цей ID не вдалося перевірити. "
                        "Спробуйте за хвилину.",
                    ),
                    color=EmbedColors.ERROR,
                )
            )
        except Exception as e:
            logger.error(
                f"Error handling stats command for player {player_id} by {user_info}: {e}",
                exc_info=True,
            )
            await reply.fail(
                discord.Embed(
                    title=tr(interaction, "❌ Something went wrong", "❌ Щось пішло не так"),
                    description=tr(
                        interaction,
                        "The player's stats could not be loaded. Try again later.",
                        "Не вдалося завантажити статистику гравця. Спробуйте пізніше.",
                    ),
                    color=EmbedColors.ERROR,
                )
            )

    async def build_player_card(self, player_id: str) -> "PlayerCard | None":
        """The ``/player`` message of a Governor ID or player UID; ``None`` when nobody has it.

        Raises ``PlayerInfoUnavailableError`` when the lookup service is down.
        """
        player_data = await self._get_stats_player_data(player_id)
        if player_data is None:
            return None
        player_name = player_data.get("name") or f"Player {player_id}"
        uid = self._extract_player_uid(player_data, None)
        # The lookup already returns the full profile (gear included); only fetch it
        # again when a lookup source did not provide it.
        known_profile = player_data.get("_profile")
        profile_lookup = (
            self._return_profile(known_profile)
            if isinstance(known_profile, dict)
            else self._get_kingshot_data_player(player_id, uid=uid)
        )
        # The profile (gear), Mystic Trial rank and Arena team are independent lookups.
        ks_data, mystic_trial, heroes = await asyncio.gather(
            profile_lookup,
            self._get_mystic_trial(player_data, None),
            self._fetch_arena_heroes(uid),
        )
        embed = self._build_stats_embed(
            player_id=player_id,
            player_name=player_name,
            player_data=player_data,
            ks_data=ks_data,
            mystic_trial=mystic_trial,
            description=None,
        )
        file = await self._attach_player_card(embed, heroes, ks_data)
        return PlayerCard(embed, file, player_name, player_data, ks_data)

    async def track_player_card(self, user: Any, player_id: str, card: "PlayerCard | None") -> None:
        """Record a lookup by ``user`` (``card`` is ``None`` when the player was not found).

        A found player is listed for the web site and gets its photo. Never raises.
        """
        identity = {
            "user_id": user.id,
            "username": user.name,
            "discriminator": getattr(user, "discriminator", "0"),
            "display_name": getattr(user, "display_name", user.name),
        }
        try:
            if card is None:
                await self._interaction_tracking_service.track_player_lookup(
                    player_id=player_id, success=False, **identity
                )
                return
            player_data, ks_data = card.player_data, card.ks_data
            resolved_player_id = str(player_data.get("playerId") or player_id)
            resolved_kingdom = str(player_data.get("kingdom")) if player_data.get("kingdom") is not None else None
            resolved_castle_level = (
                str(player_data.get("levelRenderedDetailed") or player_data.get("level"))
                if (player_data.get("levelRenderedDetailed") or player_data.get("level") is not None)
                else None
            )

            photo = uploaded_photo(player_data.get("_profile"))
            listed = await self._interaction_tracking_service.track_player_lookup(
                player_id=resolved_player_id,
                player_uid=self._extract_player_uid(player_data, ks_data),
                # Not the "Player 123" shown for a player whose name is not known.
                player_name=player_data.get("name"),
                kingdom=resolved_kingdom,
                castle_level=resolved_castle_level,
                avatar_url=photo,
                success=True,
                **identity,
            )

            # Only a listed player has a photo on the site.
            if listed is not None and self._player_avatar_service is not None:
                await self._player_avatar_service.save_photo(resolved_player_id, photo)

            # Update legacy non-canonical records only if they already exist.
            if resolved_player_id != str(player_id):
                await self._interaction_tracking_service.sync_player_metadata(
                    player_id=str(player_id),
                    player_name=player_data.get("name"),
                    kingdom=resolved_kingdom,
                    castle_level=resolved_castle_level,
                )

            logger.debug(f"Tracked player stats request by user {user.id}")
        except Exception as db_error:
            logger.error(f"Database tracking error: {db_error}", exc_info=True)

    async def _handle_scout_slash(
        self,
        interaction: discord.Interaction,
        kingdom_number: int | None = None,
        top: int = SCOUT_DEFAULT_PLAYERS,
    ):
        """Post the scout report of a kingdom: picture cards, no controls.

        Without a kingdom the server's kingdom is used. Discord enforces the option
        ranges, but the values are validated again before deferring and rejected privately.
        """
        problem = None
        if kingdom_number is not None and not 1 <= kingdom_number <= MAX_KINGDOM_NUMBER:
            problem = (
                tr(interaction, "⚠️ Invalid kingdom number", "⚠️ Неправильний номер королівства"),
                tr(
                    interaction,
                    f"The kingdom number must be between 1 and {MAX_KINGDOM_NUMBER}.",
                    f"Номер королівства має бути від 1 до {MAX_KINGDOM_NUMBER}.",
                ),
            )
        elif not 1 <= top <= self.SCOUT_MAX_PLAYERS:
            problem = (
                tr(interaction, "⚠️ Invalid number of players", "⚠️ Неправильна кількість гравців"),
                tr(
                    interaction,
                    f"`top` must be between 1 and {self.SCOUT_MAX_PLAYERS}.",
                    f"`top` має бути від 1 до {self.SCOUT_MAX_PLAYERS}.",
                ),
            )
        if problem is not None:
            await interaction.response.send_message(
                embed=discord.Embed(title=problem[0], description=problem[1], color=EmbedColors.WARNING),
                ephemeral=True,
            )
            return

        if self._kingshot_data_service is None:
            await interaction.response.send_message(
                embed=discord.Embed(
                    title=tr(interaction, "❌ Scout unavailable", "❌ Розвідка недоступна"),
                    description=tr(
                        interaction,
                        "Scout needs the KingShot Data API, which this bot does not have set up.",
                        "Розвідці потрібен KingShot Data API, а цей бот його не має.",
                    ),
                    color=EmbedColors.ERROR,
                ),
                ephemeral=True,
            )
            return

        kingdom_number, reply = await defer_for_kingdom(
            interaction,
            kingdom_number,
            self._guild_configuration_service,
            command="scout",
            receipt=tr(interaction, "Scout report ready.", "Звіт розвідки готовий."),
        )
        if reply is None:
            return

        logger.info(
            "Scout command for kingdom %s (top %s) requested by %s in guild %s",
            kingdom_number,
            top,
            interaction.user.id,
            getattr(getattr(interaction, "guild", None), "id", None),
        )

        try:
            board_result = await self._kingshot_data_service.get_kingdom_board(
                self.SCOUT_BOARD_TYPE,
                kingdom_number,
                limit=top,
                resolve=True,
            )
            if not board_result.get("success"):
                embed = discord.Embed(
                    title=tr(
                        interaction,
                        f"❌ Could not scout kingdom {kingdom_number}",
                        f"❌ Не вдалося розвідати королівство {kingdom_number}",
                    ),
                    description=tr(
                        interaction,
                        "The game's data service did not answer.",
                        "Сервіс даних гри не відповів.",
                    ),
                    color=EmbedColors.ERROR,
                )
                embed.set_footer(
                    text=tr(
                        interaction,
                        "Try again in a moment or check the kingdom number",
                        "Спробуйте за мить або перевірте номер королівства",
                    )
                )
                await reply.fail(embed)
                return

            entries = self._extract_leaderboard_entries(board_result.get("data"))[:top]
            if not entries:
                await reply.fail(
                    discord.Embed(
                        title=tr(
                            interaction,
                            f"🔎 Scout report · Kingdom {kingdom_number}",
                            f"🔎 Звіт розвідки · Королівство {kingdom_number}",
                        ),
                        description=tr(
                            interaction,
                            "The Mystic Trial ranking of this kingdom came back empty.",
                            "Рейтинг Mystic Trial цього королівства прийшов порожнім.",
                        ),
                        color=EmbedColors.WARNING,
                    )
                )
                return

            profiles, lineups = await self._scout_lookups(entries)
            players = [
                self._scout_player(entry, profile, index, kingdom_number, heroes)
                for index, (entry, profile, heroes) in enumerate(zip(entries, profiles, lineups))
            ]
            cards = await self._render_scout_cards(kingdom_number, [player["row"] for player in players])
            await reply.send(
                embeds=self._build_scout_embeds(kingdom_number, players, pictures=len(cards)),
                files=[card_file(card, scout_card_renderer.card_filename(index)) for index, card in enumerate(cards)],
            )
            logger.info("Successfully sent scout report for kingdom %s", kingdom_number)

        except Exception as e:
            logger.error("Error handling scout command for kingdom %s: %s", kingdom_number, e, exc_info=True)
            await reply.fail(
                discord.Embed(
                    title=tr(interaction, "❌ Something went wrong", "❌ Щось пішло не так"),
                    description=tr(
                        interaction,
                        "The kingdom could not be scouted. Try again later.",
                        "Не вдалося розвідати королівство. Спробуйте пізніше.",
                    ),
                    color=EmbedColors.ERROR,
                )
            )

    async def _scout_lookups(
        self, entries: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any] | None], list[list[Any] | None]]:
        """The profile and the Arena lineup of each board entry; None where one did not load in time.

        The board names the players and their alliances but not their Town Center level,
        power or heroes, so each player needs a profile request and an Arena request.
        They all run together, and the report is not held up by a slow one: that
        player is then drawn without the columns or the lineup it would have filled.
        """
        profile_tasks = [asyncio.create_task(self._scout_profile(entry)) for entry in entries]
        lineup_tasks = [
            asyncio.create_task(self._scout_heroes(entry, profile_task))
            for entry, profile_task in zip(entries, profile_tasks)
        ]
        tasks = [*profile_tasks, *lineup_tasks]
        if not tasks:
            return [], []
        _, unfinished = await asyncio.wait(tasks, timeout=self.SCOUT_LOOKUP_SECONDS)
        results: list[Any] = []
        for task in tasks:
            if task in unfinished:
                task.cancel()
                results.append(None)
            elif task.cancelled():
                results.append(None)
            elif task.exception() is not None:
                logger.warning("Scout lookup failed", exc_info=task.exception())
                results.append(None)
            else:
                results.append(task.result())
        return results[: len(entries)], results[len(entries) :]

    async def _scout_profile(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        profile = entry.get("player")
        if isinstance(profile, dict) and profile and not profile.get("error"):
            return profile
        uid = self._extract_player_uid(entry, None)
        fid = self._extract_entry_fid(entry)
        return await self._get_kingshot_data_player(str(fid) if fid is not None else None, uid=uid)

    async def _scout_heroes(self, entry: dict[str, Any], profile_lookup: "asyncio.Task") -> list[Any] | None:
        """The Arena defense of a board entry. The Arena is keyed by the internal UID:
        the board normally has it, otherwise it is taken from the player's profile."""
        embedded = entry.get("player") if isinstance(entry.get("player"), dict) else None
        uid = self._extract_player_uid(entry, embedded)
        if uid is None:
            try:
                profile = await profile_lookup
            except Exception:
                # The profile lookup reports its own failure.
                return None
            uid = self._extract_player_uid({}, profile)
        return await self._fetch_arena_heroes(uid)

    async def _render_scout_cards(
        self, kingdom_number: int, rows: list[scout_card_renderer.ScoutPlayer]
    ) -> list[bytes]:
        """The report's pictures, or none at all when one of them cannot be drawn."""
        cards: list[bytes] = []
        shown = 0
        chunks = scout_card_renderer.split_players(rows)
        for chunk in chunks:
            async with self._render_semaphore:
                card = await render_card(
                    scout_card_renderer.render_scout_card,
                    f"Kingdom {kingdom_number} · Scout report",
                    chunk,
                    note=f"Mystic Trial top {len(rows)}",
                    count=len(chunk) if len(chunks) == 1 else f"{shown + 1}–{shown + len(chunk)}",
                    assets=self.ASSET_DIRS,
                )
            if card is None:
                return []
            cards.append(card)
            shown += len(chunk)
        return cards

    @classmethod
    def _scout_player(
        cls,
        entry: dict[str, Any],
        profile: dict[str, Any] | None,
        index: int,
        kingdom_number: int,
        heroes: list[Any] | None = None,
    ) -> dict[str, Any]:
        """One player of the report: the card row and the Governor ID.

        Rank and score are the board's; a profile only adds what the board lacks, and
        ``heroes`` is the Arena lineup as the Data API returned it.
        """
        profile = profile or {}
        data = cls._build_player_data_from_kingshot(profile, entry, kingdom_number)
        alliance = next(
            (source["alliance"] for source in (profile, entry) if isinstance(source.get("alliance"), dict)),
            {},
        )
        rank = entry.get("rank")
        level = as_number(data.get("level"))
        power = as_number(profile.get("power"))
        row = scout_card_renderer.ScoutPlayer(
            name=str(data.get("name") or "Unknown player"),
            rank=rank if isinstance(rank, int) and not isinstance(rank, bool) else index + 1,
            tag=str(alliance.get("abbr") or ""),
            town_center=town_center_label(int(level)) if level is not None and level > 0 else "",
            power=compact_number(power) if power is not None and power > 0 else "",
            score=cls._format_number(entry["score"]) if entry.get("score") is not None else "",
            heroes=scout_card_renderer.lineup_from_arena(heroes),
        )
        return {"row": row, "player_id": data["playerId"] if data["playerId"] != "Unavailable" else None}

    @staticmethod
    def _build_scout_embeds(kingdom_number: int, players: list[dict[str, Any]], *, pictures: int) -> list[discord.Embed]:
        """The report's embeds: one per picture, or a single one that lists the players as text.

        The first embed carries the title and the Governor IDs, the last one the footer.
        """
        embed = discord.Embed(
            title=f"🔎 Scout report · Kingdom {kingdom_number}",
            description=f"**Mystic Trial · top {len(players)}**",
            color=EmbedColors.INFO,
        )
        embeds = [embed]
        if pictures:
            embed.description += f"\n{SCOUT_CARD_LEGEND}"
            embed.set_image(url=f"attachment://{scout_card_renderer.card_filename(0)}")
            for index in range(1, pictures):
                more = discord.Embed(color=EmbedColors.INFO)
                more.set_image(url=f"attachment://{scout_card_renderer.card_filename(index)}")
                embeds.append(more)
        else:
            lines = []
            for player in players:
                row = player["row"]
                tag = f"`[{discord.utils.escape_markdown(row.tag[:10])}]` " if row.tag else ""
                name = discord.utils.escape_markdown(row.name[:80])
                lines.append(
                    f"**#{row.rank}** {tag}{name} · Town Center {row.town_center or 'unavailable'} · "
                    f"Power {row.power or 'unavailable'} · Trial stages {row.score or 'unavailable'}"
                )
            embed.description += "\n" + "\n".join(lines)
        ids = [f"#{player['row'].rank} `{player['player_id']}`" for player in players if player["player_id"]]
        if ids:
            embed.add_field(name="Governor IDs", value=" · ".join(ids)[:1024], inline=False)
        embeds[-1].set_footer(text="/player with a Governor ID opens a profile · /leaderboard has the full ranking")
        return embeds

    @staticmethod
    async def _return_profile(profile: dict[str, Any]) -> dict[str, Any]:
        return profile

    async def _get_stats_player_data(self, player_id: str) -> dict[str, Any] | None:
        """Resolve Governor IDs first, then accept internal UIDs for stats."""
        player_data = await self._player_info_service.get_player_info(player_id)
        if player_data is not None or self._kingshot_data_service is None:
            return player_data

        profile: Any = None
        for attempt in range(self.EMPTY_PROFILE_ATTEMPTS):
            result = await self._kingshot_data_service.get_player(player_id)
            if not result.get("success"):
                raise PlayerInfoUnavailableError(
                    result.get("error_message") or "KingShot Data API UID lookup failed"
                )

            profile = result.get("data")
            if not isinstance(profile, dict):
                raise PlayerInfoUnavailableError("KingShot Data API returned an invalid player profile")
            if profile.get("error") == "uid not found":
                return None
            if profile.get("error"):
                raise PlayerInfoUnavailableError(str(profile["error"]))
            if profile.get("fid"):
                break
            # The gateway sometimes answers a valid UID with a null-filled profile, which
            # looks the same as an unknown UID: ask again before saying "not found".
            if attempt + 1 < self.EMPTY_PROFILE_ATTEMPTS:
                await asyncio.sleep(self.EMPTY_PROFILE_RETRY_SECONDS)
        if not profile.get("fid"):
            return None
        if not profile.get("uid"):
            raise PlayerInfoUnavailableError("KingShot Data API returned an incomplete player profile")

        player_data = self._build_player_data_from_kingshot(profile, {}, profile.get("kid"))
        avatar = profile.get("avatar_image") or profile.get("avatar_url")
        player_data["profilePhoto"] = (
            avatar if isinstance(avatar, str) and avatar.startswith(("https://", "http://")) else None
        )
        player_data["_profile"] = profile
        logger.info("Resolved internal UID %s to Governor ID %s", player_id, player_data["playerId"])
        return player_data

    async def _get_kingshot_data_player(
        self, player_id: str | None = None, *, uid: str | None = None,
    ) -> dict[str, Any] | None:
        if self._kingshot_data_service is None or not (uid or player_id):
            return None

        for attempt in range(self.EMPTY_PROFILE_ATTEMPTS):
            try:
                result = (
                    await self._kingshot_data_service.get_player(uid)
                    if uid else await self._kingshot_data_service.get_player_by_fid(player_id)
                )
            except Exception:
                logger.warning("KingShot Data enrichment failed for player %s", uid or player_id, exc_info=True)
                return None
            if not result.get("success"):
                logger.warning(
                    "KingShot Data enrichment failed for player %s: %s",
                    uid or player_id,
                    result.get("error_message") or result.get("error_code"),
                )
                return None

            data = result.get("data")
            if not isinstance(data, dict) or data.get("error"):
                return None
            if not is_null_profile(data):
                return data
            # The gateway's intermittent null-filled answer (only the uid is set). Showing
            # it would print "Unavailable" everywhere, so retry and otherwise report no
            # profile; callers then fall back to what they already know.
            if attempt + 1 < self.EMPTY_PROFILE_ATTEMPTS:
                await asyncio.sleep(self.EMPTY_PROFILE_RETRY_SECONDS)
        logger.warning("KingShot Data returned an empty profile for player %s", uid or player_id)
        return None

    async def _get_mystic_trial(
        self,
        player_data: dict[str, Any],
        ks_data: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        if self._kingshot_data_service is None:
            return None

        uid = self._extract_player_uid(player_data, ks_data)
        kid = self._extract_player_kingdom(player_data, ks_data)
        if uid is None or kid is None:
            return None

        try:
            result = await self._kingshot_data_service.search_leaderboard(self.MYSTIC_TRIAL_BOARD_TYPE, uid, kid)
        except Exception:
            logger.warning("Mystic Trial enrichment failed for uid %s kid %s", uid, kid, exc_info=True)
            return None
        if not result.get("success"):
            logger.warning(
                "Mystic Trial enrichment failed for uid %s kid %s: %s",
                uid,
                kid,
                result.get("error_message") or result.get("error_code"),
            )
            return None

        data = result.get("data")
        return data if isinstance(data, dict) else None

    @classmethod
    def _build_stats_embed(
        cls,
        *,
        player_id: str,
        player_name: str,
        player_data: dict[str, Any],
        ks_data: dict[str, Any] | None,
        description: str | None,
        mystic_trial: dict[str, Any] | None = None,
    ) -> discord.Embed:
        embed = discord.Embed(
            title=f"📊 {player_name}"[:256],
            description=description[:1024] if description else None,
            color=EmbedColors.INFO,
        )

        power_source = ks_data
        if not power_source and player_data.get("power") is not None:
            power_source = {"power": player_data["power"]}
        alliance_text = cls._format_alliance(ks_data)
        if alliance_text == "Unavailable" and player_data.get("allianceTag"):
            alliance_text = f"`[{player_data['allianceTag']}]`"

        embed.add_field(name="Power", value=cls._format_power(power_source), inline=True)
        embed.add_field(
            name="Kingdom",
            value=str(player_data.get("kingdom") if player_data.get("kingdom") is not None else "Unavailable"),
            inline=True,
        )
        embed.add_field(
            name="Town Center",
            value=str(player_data.get("levelRenderedDetailed") or town_center_name(player_data.get("level")) or "Unavailable"),
            inline=True,
        )
        embed.add_field(name="Governor ID", value=f"`{player_data.get('playerId') or player_id}`", inline=True)
        embed.add_field(name="VIP level", value=cls._format_vip(ks_data), inline=True)
        embed.add_field(name="Alliance", value=alliance_text, inline=True)
        embed.add_field(name="Mystic Trial", value=cls._format_mystic_trial(mystic_trial), inline=True)

        photo = player_data.get("profilePhoto")
        # Discord rejects the whole message when a thumbnail URL is malformed.
        if isinstance(photo, str) and photo.startswith(("https://", "http://")):
            embed.set_thumbnail(url=photo)

        for index, field in enumerate(embed.fields):
            embed.set_field_at(index, name=field.name, value=str(field.value)[:512], inline=field.inline)
        return embed

    async def _fetch_arena_heroes(self, uid: str | None) -> list[Any] | None:
        """Arena defense heroes for ``uid``; ``None`` when unavailable."""
        if self._kingshot_data_service is None or uid is None:
            return None

        try:
            result = await self._kingshot_data_service.get_arena(uid)
        except Exception:
            logger.warning("KingShot arena enrichment failed for uid %s", uid, exc_info=True)
            return None
        if not result.get("success"):
            logger.warning(
                "KingShot arena enrichment failed for uid %s: %s",
                uid,
                result.get("error_message") or result.get("error_code"),
            )
            return None

        arena_data = result.get("data")
        if not isinstance(arena_data, dict) or not isinstance(arena_data.get("heroes"), list):
            return None
        return arena_data["heroes"]

    async def _render_player_card(
        self,
        heroes: list[Any] | None,
        gear: list[Any] | None,
    ) -> card_renderer.PlayerCard:
        """Render off the event loop; decoded artwork is cached by the renderer."""
        if not heroes and not gear:
            return card_renderer.PlayerCard(None)
        async with self._render_semaphore:
            try:
                return await asyncio.to_thread(
                    card_renderer.render_player_card,
                    list(heroes or []),
                    list(gear or []),
                    self.ASSET_DIRS,
                )
            except Exception as exc:
                logger.warning("Failed to build player card image: %s", exc, exc_info=True)
                return card_renderer.PlayerCard(None)

    async def _attach_player_card(
        self,
        embed: discord.Embed,
        heroes: list[Any] | None,
        ks_data: dict[str, Any] | None,
    ) -> discord.File | None:
        """Add the gear summary/arena fields and return the card attachment, if any."""
        gear = self._extract_gear(ks_data)
        card = await self._render_player_card(heroes, gear)
        embed.add_field(name="Governor Gear", value=self._format_gear_summary(ks_data, card.gear_drawn), inline=False)
        if not card.heroes_drawn:
            embed.add_field(name="Arena", value="Loadout unavailable", inline=False)
        if card.png is None:
            return None
        embed.set_image(url=f"attachment://{self.PLAYER_CARD_FILENAME}")
        return discord.File(BytesIO(card.png), filename=self.PLAYER_CARD_FILENAME)

    @staticmethod
    def _extract_gear(ks_data: dict[str, Any] | None) -> list[Any] | None:
        if not isinstance(ks_data, dict) or not isinstance(ks_data.get("gear"), list):
            return None
        return ks_data["gear"]

    @staticmethod
    def _format_gear_summary(ks_data: dict[str, Any] | None, gear_drawn: int) -> str:
        """Text companion to the gear strip; also covers hidden or unknown gear."""
        gear = PlayerInfoHandler._extract_gear(ks_data)
        if gear is None:
            return "Unavailable"
        slots = [item for item in gear if isinstance(item, dict)]
        if not slots:
            return "Equipment hidden"

        equipped = {
            item.get("slot")
            for item in slots
            if card_renderer.positive_int(item.get("equipid")) and card_renderer.positive_int(item.get("slot"))
        }
        if not equipped:
            return "No equipment equipped"
        charm_ids = [
            charm
            for item in slots
            if isinstance(item.get("charms"), list)
            for charm in item["charms"]
            if card_renderer.positive_int(charm)
        ]
        parts = [f"{len(equipped)}/{card_renderer.GEAR_SLOTS} slots equipped", f"{len(charm_ids)} charms"]
        levels = [level for level in map(card_renderer.charm_level, charm_ids) if level]
        if levels:
            parts.append(f"avg charm Lv {sum(levels) / len(levels):.1f}")
        text = " · ".join(parts)
        if gear_drawn == 0:
            text += "\nGear icons unavailable for these item IDs"
        return text

    @staticmethod
    def _extract_player_uid(player_data: dict[str, Any], ks_data: dict[str, Any] | None) -> str | None:
        for source in (ks_data, player_data):
            if not isinstance(source, dict):
                continue
            for key in ("uid", "playerUid", "player_uid"):
                value = source.get(key)
                if value not in (None, ""):
                    return str(value)
        return None

    @staticmethod
    def _extract_player_kingdom(player_data: dict[str, Any], ks_data: dict[str, Any] | None) -> str | None:
        for source in (ks_data, player_data):
            if not isinstance(source, dict):
                continue
            for key in ("kid", "kingdom", "kingdomId", "kingdom_id"):
                value = source.get(key)
                if value not in (None, ""):
                    return str(value)
        return None

    @staticmethod
    def _extract_leaderboard_entries(board_data: Any) -> list[dict[str, Any]]:
        if isinstance(board_data, dict) and isinstance(board_data.get("entries"), list):
            return [entry for entry in board_data["entries"] if isinstance(entry, dict)]
        if isinstance(board_data, list):
            return [entry for entry in board_data if isinstance(entry, dict)]
        return []

    @staticmethod
    def _extract_entry_fid(entry: dict[str, Any]) -> Any:
        for key in ("fid", "player_fid", "playerId", "player_id"):
            if entry.get(key) not in (None, ""):
                return entry[key]
        player = entry.get("player")
        if isinstance(player, dict):
            for key in ("fid", "playerId", "player_id"):
                if player.get(key) not in (None, ""):
                    return player[key]
        return None

    @staticmethod
    def _build_player_data_from_kingshot(
        data: dict[str, Any],
        entry: dict[str, Any],
        kingdom_number: int,
    ) -> dict[str, Any]:
        fid = data.get("fid") or PlayerInfoHandler._extract_entry_fid(entry)
        uid = data.get("uid") or entry.get("uid")
        player = entry.get("player")
        if uid is None and isinstance(player, dict):
            uid = player.get("uid")
        return {
            "name": data.get("name") or entry.get("name"),
            "playerId": str(fid) if fid is not None else "Unavailable",
            "playerUid": str(uid) if uid is not None else None,
            "level": next((data[key] for key in ("stove_lv", "castle_level", "lv") if data.get(key) is not None), None),
            "kingdom": data.get("kid") or entry.get("kid") or kingdom_number,
        }

    @classmethod
    def _format_power(cls, ks_data: dict[str, Any] | None) -> str:
        if not ks_data:
            return "Unavailable"
        power = ks_data.get("power")
        if power is None and isinstance(ks_data.get("stats"), dict):
            power = ks_data["stats"].get("8")
        return cls._format_number(power) if power is not None else "Unavailable"

    @staticmethod
    def _format_vip(ks_data: dict[str, Any] | None) -> str:
        if not ks_data:
            return "Unavailable"
        vip = ks_data.get("vip")
        if vip is None:
            return "Unavailable"
        if vip in (0, "0"):
            return "Hidden"
        return str(vip)

    @staticmethod
    def _format_alliance(ks_data: dict[str, Any] | None) -> str:
        if not ks_data or not isinstance(ks_data.get("alliance"), dict):
            return "Unavailable"
        alliance = ks_data["alliance"]
        aid = alliance.get("aid")
        abbr = alliance.get("abbr")
        name = alliance.get("name")
        aid_text = f" (`{aid}`)" if aid is not None else ""
        if abbr and name:
            return f"`[{abbr}]` {name}{aid_text}"
        if abbr:
            return f"`[{abbr}]`{aid_text}"
        if name:
            return f"{name}{aid_text}"
        if aid is not None:
            return f"ID `{aid}`"
        return "Unavailable"

    @classmethod
    def _format_mystic_trial(cls, mystic_trial: dict[str, Any] | None) -> str:
        if not mystic_trial:
            return "Kingdom Rank: Unavailable\nScore: Unavailable"

        entry = mystic_trial.get("entry")
        if not isinstance(entry, dict):
            entry = {}

        rank = entry.get("rank") or mystic_trial.get("rank")
        score = entry.get("score") if entry.get("score") is not None else mystic_trial.get("score")
        rank_text = f"#{cls._format_number(rank)}" if rank is not None else "Unavailable"
        score_text = cls._format_number(score) if score is not None else "Unavailable"
        return f"Kingdom Rank: {rank_text}\nScore: {score_text}"

    @staticmethod
    def _format_number(value: Any) -> str:
        try:
            number = float(str(value).replace(",", ""))
        except (TypeError, ValueError):
            return str(value)
        if number.is_integer():
            return f"{int(number):,}"
        return f"{number:,.2f}"
