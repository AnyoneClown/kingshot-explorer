import logging
from abc import ABC, abstractmethod
from typing import Any
from urllib.parse import urlsplit

from services.picture_store import player_photo_url
from services.text_utils import positive_int

logger = logging.getLogger(__name__)

# Longer numbers are no Governor IDs (several pasted together); the API answers them with an error.
MAX_ID_DIGITS = 15

# The game's own portraits, which a player without an uploaded photo uses.
_GAME_PORTRAITS = "/assets/preset_avatars/"


def uploaded_photo(profile: Any) -> str | None:
    """The photo a player uploaded in the game, from a Jeabslist profile.

    A URL, or ``""`` when the player uses one of the game's own portraits. ``None`` when
    the profile does not tell (there is none, its address is empty or of an unknown kind),
    so stored data is kept.
    """
    url = profile.get("avatar_url") if isinstance(profile, dict) else None
    if not isinstance(url, str):
        return None
    if urlsplit(url).path.startswith(_GAME_PORTRAITS):
        return ""
    return player_photo_url(url)


class PlayerLookupUnavailable(RuntimeError):
    """The player lookup service could not answer (outage, auth, bad payload).

    Distinct from "player not found" (``get_player_info`` returns ``None``), so
    callers can tell users to retry later instead of telling them the ID is wrong.
    """


# The name the commands that show a player card use; both refer to the same exception.
PlayerInfoUnavailableError = PlayerLookupUnavailable


class IPlayerInfoService(ABC):
    """Interface for player info service - Interface Segregation Principle."""

    @abstractmethod
    async def get_player_info(self, player_id: str, *, bulk: bool = False) -> dict[str, Any] | None:
        """Fetch player information by Governor ID.

        Returns the normalized player data, or ``None`` when the player does not
        exist. Raises ``PlayerLookupUnavailable`` when the lookup cannot be answered.
        ``bulk`` is for one of a long list: such lookups leave room for people's commands.
        """

    def has_spare_budget(self) -> bool:
        """Whether today's requests are enough for lookups that nobody manages."""
        return True


class PlayerInfoService(IPlayerInfoService):
    """Validates Governor IDs and fetches profiles through the Jeabslist API.

    The original gift-code API is reserved for redemptions (it is rate limited to
    30 requests/minute), so lookups go through ``/players/{Governor ID}``. The raw
    profile is returned under ``_profile`` so /player needs no second profile call.
    """

    def __init__(self, kingshot_data_service=None):
        self._kingshot_data_service = kingshot_data_service
        logger.info("PlayerInfoService initialized using the Jeabslist API")

    @staticmethod
    def _normalize(profile: dict[str, Any]) -> dict[str, Any]:
        """The profile under the bot's own names. A 0 and an empty text are what the API sends
        for a value it has not collected yet: they become None, so neither is shown or stored."""
        alliance = profile.get("alliance") if isinstance(profile.get("alliance"), dict) else {}
        avatar = profile.get("avatar_url")
        return {
            # None when the game has none: what is shown instead must not be stored.
            "name": profile.get("name") or None,
            "playerId": str(profile["id"]),
            # Profiles carry no internal uid, and nothing may be asked by one.
            "playerUid": None,
            # Not ``level``: that is 1 for everyone.
            "level": positive_int(profile.get("town_hall_level")),
            "kingdom": positive_int(profile.get("kingdom")),
            "power": positive_int(profile.get("power")),
            "allianceTag": alliance.get("abbr") or None,
            "profilePhoto": avatar if isinstance(avatar, str) and avatar.startswith("https://") else None,
            "_profile": profile,
        }

    def has_spare_budget(self) -> bool:
        return self._kingshot_data_service is None or self._kingshot_data_service.has_spare_budget("/players")

    async def get_player_info(self, player_id: str, *, bulk: bool = False) -> dict[str, Any] | None:
        player_id = str(player_id).strip()
        logger.info("Fetching player info for Governor ID %s", player_id)
        if not player_id.isdigit() or len(player_id) > MAX_ID_DIGITS:
            return None
        if self._kingshot_data_service is None:
            raise PlayerLookupUnavailable("The Jeabslist API is not configured.")

        try:
            result = await self._kingshot_data_service.get_player(player_id, bulk=bulk)
        except Exception as exc:  # network stack errors are already mapped, but be safe
            logger.error("Player lookup failed for %s: %s", player_id, exc, exc_info=True)
            raise PlayerLookupUnavailable(str(exc)) from exc

        if not result.get("success"):
            if result.get("status_code") == 404:
                logger.info("Player not found: %s", player_id)
                return None
            logger.warning(
                "Player lookup unavailable for %s: %s %s",
                player_id,
                result.get("error_code"),
                result.get("error_message"),
            )
            raise PlayerLookupUnavailable(result.get("error_message") or "The Jeabslist API request failed")

        profile = result.get("data")
        if not isinstance(profile, dict) or not profile.get("id"):
            raise PlayerLookupUnavailable("The Jeabslist API returned an unreadable player profile")

        player_data = self._normalize(profile)
        logger.info("Resolved Governor ID %s in kingdom %s", player_id, player_data["kingdom"])
        return player_data
