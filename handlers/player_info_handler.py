import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from services import player_card_renderer as card_renderer
from services import scout_card_renderer
from services.card_drawing import compact_number
from services.leaderboard_service import (
    BOARDS_BY_TYPE,
    BoardEntry,
    LeaderboardService,
    town_center_label,
    town_center_name,
)
from services.player_info_service import IPlayerInfoService, PlayerInfoUnavailableError, uploaded_photo
from services.interaction_tracking_service import InteractionTrackingService
from services.jeabslist_service import JeabslistService
from services.hero_lineup import lineup_from_heroes
from services.text_utils import positive_int
from handlers.i18n import tr
from handlers.kingdom_default import PublicReply, defer_for_kingdom
from handlers.ui import EmbedColors, card_file, render_card
from config.logging_config import describe_error

logger = logging.getLogger(__name__)

MAX_KINGDOM_NUMBER = 99999
# The ranking behind /scout, and behind the player's place on /player.
MYSTIC_TRIAL = BOARDS_BY_TYPE[20]
# /scout shows this many players unless the command asks for another number.
SCOUT_DEFAULT_PLAYERS = scout_card_renderer.DEFAULT_SCOUT_PLAYERS
SCOUT_MAX_PLAYERS = scout_card_renderer.MAX_SCOUT_PLAYERS
# What the numbers without a name on a scout card mean; shown above the first picture.
SCOUT_CARD_LEGEND = "Right: power. Gold: exclusive weapon level. Below it: gear enhancement, red past +100."


def _plain(text: Any) -> str:
    """A name from the game, shown as it is written there and not read as Discord formatting."""
    return discord.utils.escape_markdown(str(text))


def _facts(*facts: str | None) -> str:
    """The known ones of the facts that share a line."""
    return " · ".join(fact for fact in facts if fact)


def _part(profile: Any, name: str) -> dict[str, Any]:
    """A block of a profile (``alliance``, ``hero_gear``, its ``extras``), empty when there is none."""
    value = profile.get(name) if isinstance(profile, dict) else None
    return value if isinstance(value, dict) else {}


def _heroes_stored_at(profile: dict[str, Any] | None) -> datetime | None:
    """When the heroes of a profile were read in the game; None when they never were."""
    try:
        moment = datetime.fromisoformat(_part(profile, "hero_gear").get("fetched_at"))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _day(moment: datetime) -> str:
    """The date as Discord writes it in each reader's own language."""
    return f"<t:{int(moment.timestamp())}:D>"


@dataclass
class PlayerCard:
    """The ``/player`` message of one player, and what was looked up for it."""

    embed: discord.Embed
    file: discord.File | None
    player_name: str
    player_data: dict[str, Any]


class PlayerInfoHandler:
    """Handles player info Discord commands."""

    # Static artwork used by the player card; tests point this at temporary folders.
    ASSET_DIRS = card_renderer.AssetDirs()
    PLAYER_CARD_FILENAME = "player_card.png"
    # Drawing takes a processor core in a worker thread; keep it from piling up.
    RENDER_CONCURRENCY = 2
    SCOUT_DEFAULT_PLAYERS = SCOUT_DEFAULT_PLAYERS
    SCOUT_MAX_PLAYERS = SCOUT_MAX_PLAYERS
    # The report is posted after this long, with or without the players' profiles. The client
    # starts five requests a second, so ten profiles take two seconds before the last one leaves.
    SCOUT_LOOKUP_SECONDS = 8.0
    # A player card waits this long for the kingdom's ranking, then goes without the place in it.
    RANKING_SECONDS = 8.0

    def __init__(
        self,
        player_info_service: IPlayerInfoService,
        bot: commands.Bot,
        interaction_tracking_service: InteractionTrackingService | None = None,
        kingshot_data_service: JeabslistService | None = None,
        guild_configuration_service=None,
        player_avatar_service=None,
        leaderboard_service: LeaderboardService | None = None,
    ):
        """
        Initialize player info handler.

        Args:
            player_info_service: Service for fetching player information
            bot: Discord bot instance
            guild_configuration_service: Server settings; gives ``/scout`` the
                server's kingdom when the command names none.
            leaderboard_service: Rankings; gives ``/player`` the place in the Mystic Trial.
        """
        self._player_info_service = player_info_service
        self._bot = bot
        self._interaction_tracking_service = interaction_tracking_service or InteractionTrackingService()
        self._kingshot_data_service = kingshot_data_service
        self._guild_configuration_service = guild_configuration_service
        # Downloads the photo of a listed player at once, for the web site.
        self._player_avatar_service = player_avatar_service
        self._leaderboard_service = leaderboard_service
        self._render_semaphore = asyncio.Semaphore(self.RENDER_CONCURRENCY)
        logger.info("PlayerInfoHandler initialized")

    def register_commands(self):
        """Register all player info commands with the bot."""

        @self._bot.tree.command(name="player", description="Player profile: power, kills, Mystic Trial and heroes")
        @app_commands.describe(player_id="Governor ID, from the in-game profile")
        async def get_player_stats(interaction: discord.Interaction, player_id: str):
            """Fetch and display player statistics."""
            await self._handle_player_stats_slash(interaction, player_id)

        @self._bot.tree.command(
            name="scout",
            description="Top Mystic Trial players of a kingdom: power, heroes and their gear",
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
                    title=tr(interaction, "Invalid Governor ID", "Неправильний ID правителя"),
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
            # An outage raises PlayerInfoUnavailableError, handled below without "not found" tracking.
            card = await self.build_player_card(player_id)

            if card is None:
                logger.warning(f"Player {player_id} not found for request by {user_info}")
                not_found_embed = discord.Embed(
                    title=tr(interaction, "Player not found", "Гравця не знайдено"),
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
                    title=tr(interaction, "Player lookup unavailable", "Пошук гравців недоступний"),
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
                    title=tr(interaction, "Something went wrong", "Щось пішло не так"),
                    description=tr(
                        interaction,
                        "The player's stats could not be loaded. Try again later.",
                        "Не вдалося завантажити статистику гравця. Спробуйте пізніше.",
                    ),
                    color=EmbedColors.ERROR,
                )
            )

    async def build_player_card(self, player_id: str) -> "PlayerCard | None":
        """The ``/player`` message of a Governor ID; ``None`` when nobody has it.

        Raises ``PlayerInfoUnavailableError`` when the lookup service is down.
        """
        player_data = await self._player_info_service.get_player_info(player_id)
        if player_data is None:
            return None
        player_name = player_data.get("name") or f"Player {player_id}"
        # The lookup's profile has everything but the place in the kingdom's Mystic Trial.
        profile = player_data.get("_profile") or {}
        embed = self._build_stats_embed(
            player_name=player_name,
            player_data=player_data,
            mystic_trial=await self._get_mystic_trial(player_data),
        )
        file = await self._attach_player_card(embed, player_name, profile)
        return PlayerCard(embed, file, player_name, player_data)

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
            player_data = card.player_data
            resolved_player_id = str(player_data.get("playerId") or player_id)
            kingdom, level = player_data.get("kingdom"), player_data.get("level")
            photo = uploaded_photo(player_data.get("_profile"))
            listed = await self._interaction_tracking_service.track_player_lookup(
                player_id=resolved_player_id,
                # Not the "Player 123" shown for a player whose name is not known.
                player_name=player_data.get("name"),
                kingdom=str(kingdom) if kingdom is not None else None,
                castle_level=str(level) if level is not None else None,
                avatar_url=photo,
                success=True,
                **identity,
            )

            # Only a listed player has a photo on the site.
            if listed is not None and self._player_avatar_service is not None:
                await self._player_avatar_service.save_photo(resolved_player_id, photo)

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
                tr(interaction, "Invalid kingdom number", "Неправильний номер королівства"),
                tr(
                    interaction,
                    f"The kingdom number must be between 1 and {MAX_KINGDOM_NUMBER}.",
                    f"Номер королівства має бути від 1 до {MAX_KINGDOM_NUMBER}.",
                ),
            )
        elif not 1 <= top <= self.SCOUT_MAX_PLAYERS:
            problem = (
                tr(interaction, "Invalid number of players", "Неправильна кількість гравців"),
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
                    title=tr(interaction, "Scout unavailable", "Розвідка недоступна"),
                    description=tr(
                        interaction,
                        "Scout needs the game data of Jeabslist, which this bot does not have set up.",
                        "Розвідці потрібні дані гри від Jeabslist, а цей бот їх не має.",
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
            board = await self._kingshot_data_service.get_kingdom_board(MYSTIC_TRIAL.type, kingdom_number)
            rows = _part(board, "data").get("entries")
            if not board.get("success") or not isinstance(rows, list):
                unknown = board.get("error_code") == "NOT_FOUND"
                await reply.fail(
                    discord.Embed(
                        title=tr(
                            interaction,
                            f"Could not scout kingdom {kingdom_number}",
                            f"Не вдалося розвідати королівство {kingdom_number}",
                        ),
                        description=tr(
                            interaction,
                            f"There is no data about kingdom {kingdom_number}. Check the kingdom number.",
                            f"Про королівство {kingdom_number} немає даних. Перевірте номер королівства.",
                        )
                        if unknown
                        else tr(
                            interaction,
                            "The ranking could not be loaded from the game data service. Try again in a minute.",
                            "Не вдалося завантажити рейтинг із сервісу даних гри. Спробуйте ще раз за хвилину.",
                        ),
                        color=EmbedColors.ERROR,
                    )
                )
                return

            # The ranking is always the whole top 100.
            entries = [row for row in rows if isinstance(row, dict)][:top]
            if not entries:
                await reply.fail(
                    discord.Embed(
                        title=tr(
                            interaction,
                            f"Nobody to scout in kingdom {kingdom_number}",
                            f"У королівстві {kingdom_number} нікого розвідувати",
                        ),
                        description=tr(
                            interaction,
                            "Its Mystic Trial ranking is empty right now.",
                            "Його рейтинг Mystic Trial зараз порожній.",
                        ),
                        color=EmbedColors.WARNING,
                    )
                )
                return

            profiles = await self._scout_profiles(entries)
            players = [
                self._scout_player(entry, profile, index)
                for index, (entry, profile) in enumerate(zip(entries, profiles, strict=True))
            ]
            cards = await self._render_scout_cards([player["row"] for player in players])
            embeds = self._build_scout_embeds(kingdom_number, players, pictures=len(cards))
            await reply.send(
                embeds=embeds,
                files=[
                    card_file(card, scout_card_renderer.card_filename(index), f"{embeds[0].title}, picture {index + 1}")
                    for index, card in enumerate(cards)
                ],
            )
            logger.info("Successfully sent scout report for kingdom %s", kingdom_number)

        except Exception as e:
            logger.error("Error handling scout command for kingdom %s: %s", kingdom_number, e, exc_info=True)
            await reply.fail(
                discord.Embed(
                    title=tr(interaction, "Something went wrong", "Щось пішло не так"),
                    description=tr(
                        interaction,
                        "The kingdom could not be scouted. Try again later.",
                        "Не вдалося розвідати королівство. Спробуйте пізніше.",
                    ),
                    color=EmbedColors.ERROR,
                )
            )

    async def _scout_profiles(self, entries: list[dict[str, Any]]) -> list[dict[str, Any] | None]:
        """The profile of each row of the ranking; None where one did not load in time.

        A row names the player, the alliance and the power, but not the Town Center level or
        the heroes, so each player costs one request. They all start together, and the report
        is not held up by a slow one: that player is then drawn from the row alone.
        """
        tasks = [asyncio.create_task(self._scout_profile(entry)) for entry in entries]
        if not tasks:
            return []
        try:
            await asyncio.wait(tasks, timeout=self.SCOUT_LOOKUP_SECONDS)
            return [task.result() if task.done() else None for task in tasks]
        finally:
            for task in tasks:
                task.cancel()  # does nothing to one that is done

    async def _scout_profile(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        player_id = self._entry_player_id(entry)
        # A row without a Governor ID still has an internal ``uid``. It may be the Governor ID of
        # somebody else, so nothing is asked by it.
        if player_id is None:
            return None
        try:
            result = await self._kingshot_data_service.get_player(player_id)
        except Exception:
            logger.warning("Scout lookup of player %s failed", player_id, exc_info=True)
            return None
        profile = result.get("data") if result.get("success") else None
        if not isinstance(profile, dict):
            logger.warning(
                "Scout lookup of player %s failed: %s", player_id, result.get("error_message") or result.get("error_code")
            )
            return None
        return profile

    async def _render_scout_cards(self, rows: list[scout_card_renderer.ScoutPlayer]) -> list[bytes]:
        """The report's pictures, or none at all when one of them cannot be drawn."""
        cards: list[bytes] = []
        for chunk in scout_card_renderer.split_players(rows):
            async with self._render_semaphore:
                card = await render_card(
                    scout_card_renderer.render_scout_card,
                    chunk,
                    assets=self.ASSET_DIRS,
                )
            if card is None:
                return []
            cards.append(card)
        return cards

    @staticmethod
    def _entry_player_id(entry: dict[str, Any]) -> str | None:
        """The Governor ID of a row; None for a player the source has not linked to one."""
        player_id = positive_int(entry.get("player_id"))
        return str(player_id) if player_id is not None else None

    @classmethod
    def _scout_player(cls, entry: dict[str, Any], profile: dict[str, Any] | None, index: int) -> dict[str, Any]:
        """One player of the report: the card row, the Governor ID and when the heroes were stored.

        Rank and score are the ranking's. The rest comes from the profile, which is newer than
        the ranking (that is read once a day), or from the row when the profile did not load.
        """
        known = profile or {}
        # A player who left the alliance has none in the profile, and the old tag in the ranking.
        left = profile is not None and profile.get("alliance") is None
        tag = "" if left else _part(profile, "alliance").get("abbr") or entry.get("alliance")
        level = positive_int(known.get("town_hall_level"))
        power = positive_int(known.get("power")) or positive_int(entry.get("power"))
        score = positive_int(entry.get("score"))
        player_id = cls._entry_player_id(entry)
        heroes = lineup_from_heroes(_part(profile, "hero_gear").get("heroes")) or ()
        row = scout_card_renderer.ScoutPlayer(
            name=str(known.get("name") or entry.get("name") or "Unknown player"),
            rank=positive_int(entry.get("rank")) or index + 1,
            tag=str(tag or ""),
            town_center=town_center_label(level) if level else "",
            power=compact_number(power) if power else "",
            score=f"{score:,}" if score else "",
            heroes=heroes if profile is not None else None,
            # For a name in a script the card cannot draw.
            stand_in=f"ID {player_id}" if player_id else "",
        )
        return {"row": row, "player_id": player_id, "stored_at": _heroes_stored_at(profile) if heroes else None}

    @staticmethod
    def _build_scout_embeds(kingdom_number: int, players: list[dict[str, Any]], *, pictures: int) -> list[discord.Embed]:
        """The report's embeds: one per picture, or a single one that lists the players as text.

        The first embed carries the title and the Governor IDs. The heroes are stored
        snapshots of different days, so it also says how old the oldest of them is.
        """
        embed = discord.Embed(
            title=f"Scout report for kingdom {kingdom_number}",
            description=f"Top {len(players)} of the Mystic Trial.",
            color=EmbedColors.INFO,
        )
        embeds = [embed]
        if pictures:
            stored = [player["stored_at"] for player in players if player["stored_at"]]
            if stored:
                embed.description += f" Heroes as of {_day(min(stored))}" + (" or later." if len(stored) > 1 else ".")
            embed.description += f"\n{SCOUT_CARD_LEGEND}"
            embed.set_image(url=f"attachment://{scout_card_renderer.card_filename(0)}")
            for index in range(1, pictures):
                more = discord.Embed(color=EmbedColors.INFO)
                more.set_image(url=f"attachment://{scout_card_renderer.card_filename(index)}")
                embeds.append(more)
        else:
            for player in players:
                row = player["row"]
                name = _plain(f"[{row.tag[:10]}] {row.name[:80]}" if row.tag else row.name[:80])
                known = [
                    f"Town Center {row.town_center}" if row.town_center else "",
                    f"power {row.power}" if row.power else "",
                    f"{row.score} stages" if row.score else "",
                ]
                details = ", ".join(part for part in known if part)
                embed.description += f"\n**{row.rank}. {name}**" + (f"\n{details}" if details else "")
        # The rank stays on the line of its ID when Discord wraps the list.
        ids = [f"#{player['row'].rank}\u00a0`{player['player_id']}`" for player in players if player["player_id"]]
        if ids:
            embed.add_field(name="Governor IDs, for /player", value=", ".join(ids)[:1024], inline=False)
        return embeds

    async def _get_mystic_trial(self, player_data: dict[str, Any]) -> BoardEntry | None:
        """The player's row in the kingdom's Mystic Trial ranking.

        None when the player is not in its top 100, and also when it could not be read: the
        stages passed are in the profile, so only the place is missing then.
        """
        kingdom = positive_int(player_data.get("kingdom"))
        if self._leaderboard_service is None or kingdom is None:
            return None
        try:
            async with asyncio.timeout(self.RANKING_SECONDS):
                snapshot = await self._leaderboard_service.get_board(MYSTIC_TRIAL, kingdom)
        except Exception as error:
            logger.warning("No Mystic Trial ranking of kingdom %s for a player card: %s", kingdom, describe_error(error))
            return None
        return next((entry for entry in snapshot.entries if entry.player_id == player_data["playerId"]), None)

    @classmethod
    def _build_stats_embed(
        cls,
        *,
        player_name: str,
        player_data: dict[str, Any],
        mystic_trial: BoardEntry | None = None,
    ) -> discord.Embed:
        """What is known about the player, in a few lines above the picture.

        A value nobody knows (a hidden VIP level, no alliance) is left out. The heroes are not
        read when the card is made: the line about them says when they were, or that they never were.
        """
        profile = player_data.get("_profile") or {}
        kingdom, power = player_data.get("kingdom"), player_data.get("power")
        kills, vip = positive_int(profile.get("kills")), positive_int(profile.get("vip"))
        town_center = town_center_name(player_data.get("level"))
        stored_at = _heroes_stored_at(profile)
        if not _part(profile, "hero_gear").get("heroes"):
            heroes = "The heroes of this player have not been collected yet."
        else:
            heroes = f"Heroes as of {_day(stored_at)}" if stored_at else ""
        lines = [
            _facts(cls._format_alliance(profile), f"Kingdom {kingdom}" if kingdom is not None else None),
            _facts(f"Power **{power:,}**" if power is not None else None, f"Kills {kills:,}" if kills else None),
            _facts(f"Town Center {town_center}" if town_center else None, f"VIP {vip}" if vip else None),
            cls._format_mystic_trial(mystic_trial, positive_int(profile.get("mystic_trial_score"))),
            f"Governor ID `{player_data['playerId']}`",
            heroes,
            # Said only for a player who hides it: most profiles come without the gear, which is no choice of theirs.
            "Governor gear is hidden in the game."
            if _part(_part(profile, "hero_gear"), "extras").get("lords_equip_show") is False
            else "",
        ]
        embed = discord.Embed(
            title=_plain(player_name)[:256],
            description="\n".join(line for line in lines if line),
            color=EmbedColors.INFO,
        )

        photo = player_data.get("profilePhoto")
        # Discord rejects the whole message when a thumbnail URL is malformed.
        if isinstance(photo, str) and photo.startswith(("https://", "http://")):
            embed.set_thumbnail(url=photo)
        return embed

    async def _render_player_card(
        self,
        heroes: list[Any] | None,
        gear: list[Any] | None,
    ) -> card_renderer.PlayerCard | None:
        """Render off the event loop; decoded artwork is cached by the renderer.

        A card without a picture has nothing to show; None is a picture that could not be drawn.
        """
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
                return None

    async def _attach_player_card(
        self,
        embed: discord.Embed,
        name: str,
        profile: dict[str, Any],
    ) -> discord.File | None:
        """Put the picture of the heroes and the gear under the text; its attachment, if any."""
        stored = _part(profile, "hero_gear")
        card = await self._render_player_card(stored.get("heroes"), card_renderer.worn_gear(stored.get("extras")))
        if card is None:
            embed.description = f"{embed.description}\n\nThe picture of the heroes and gear could not be drawn."
            return None
        if card.png is None:
            return None
        embed.set_image(url=f"attachment://{self.PLAYER_CARD_FILENAME}")
        return card_file(card.png, self.PLAYER_CARD_FILENAME, f"Heroes and gear of {name}")

    @staticmethod
    def _format_alliance(profile: dict[str, Any]) -> str | None:
        """``[FKA] FateKillsAll``. An alliance known only by its internal number is left out:
        nobody can look that number up."""
        alliance = _part(profile, "alliance")
        tag = f"[{_plain(alliance['abbr'])}]" if alliance.get("abbr") else ""
        name = _plain(alliance["name"]) if alliance.get("name") else ""
        return f"{tag} {name}".strip() or None

    @staticmethod
    def _format_mystic_trial(entry: BoardEntry | None, score: int | None) -> str:
        """The player's place in the kingdom's Mystic Trial and the stages passed.

        Without a place, the stages alone (``score``, from the profile). Both numbers are taken
        from the ranking when it has the player, so that they agree.
        """
        if entry is not None:
            return f"Mystic Trial #{entry.rank} · {entry.text} stages"
        return f"Mystic Trial {score:,} stages" if score else ""
