import asyncio
import logging
from abc import ABC, abstractmethod
from typing import Any

logger = logging.getLogger(__name__)


# What a profile of a real player always has some of.
_PROFILE_KEYS = ("name", "fid", "power", "kid", "avatar_url", "avatar_image", "image")


def is_null_profile(profile: dict[str, Any]) -> bool:
    """The gateway's intermittent answer to a valid ID with only the uid filled in: it says
    nothing about the player, so it is asked for again and never stored."""
    return all(profile.get(key) in (None, "") for key in _PROFILE_KEYS)


def uploaded_photo(profile: Any) -> str | None:
    """The photo a player uploaded in the game, from a KingShot Data API profile.

    A URL, or ``""`` when the profile has none (the player uses one of the game's own
    portraits); ``None`` when there is no profile to tell, so stored data is kept.
    """
    if not isinstance(profile, dict) or is_null_profile(profile):
        return None
    url = profile.get("avatar_url") or profile.get("avatar_image")
    return url if isinstance(url, str) and url.startswith("https://") else ""


class PlayerLookupUnavailable(RuntimeError):
    """The player lookup service could not answer (outage, auth, bad payload).

    Distinct from "player not found" (``get_player_info`` returns ``None``), so
    callers can tell users to retry later instead of telling them the ID is wrong.
    """


class EmptyPlayerProfile(PlayerLookupUnavailable):
    """The service works, but keeps sending this one player's profile with nothing in it."""


# Name used by the /player UID fallback; both names refer to the same exception.
PlayerInfoUnavailableError = PlayerLookupUnavailable


class IPlayerInfoService(ABC):
    """Interface for player info service - Interface Segregation Principle."""

    @abstractmethod
    async def get_player_info(self, player_id: str) -> dict[str, Any] | None:
        """Fetch player information by Governor ID.

        Returns the normalized profile, ``None`` when the player does not exist, and
        raises ``PlayerLookupUnavailable`` when the lookup service is unavailable.
        """
        pass


class PlayerInfoService(IPlayerInfoService):
    """Validates Governor IDs and fetches profiles through the KingShot Data API.

    The original gift-code API is reserved for redemptions (it is rate limited to
    30 requests/minute), so lookups go through ``/v1/players/by-fid/{fid}``. The raw
    profile is returned under ``_profile`` so /player needs no second profile call.
    """

    # A profile that came back empty is asked for this many times in all.
    EMPTY_PROFILE_ATTEMPTS = 3
    EMPTY_PROFILE_RETRY_SECONDS = 0.5

    def __init__(self, kingshot_data_service=None):
        self._kingshot_data_service = kingshot_data_service
        logger.info("PlayerInfoService initialized using the KingShot Data API")

    @staticmethod
    def _normalize(profile: dict[str, Any], player_id: str) -> dict[str, Any]:
        alliance = profile.get("alliance") if isinstance(profile.get("alliance"), dict) else {}
        avatar = profile.get("avatar_image") or profile.get("avatar_url")
        level = profile.get("stove_lv") if profile.get("stove_lv") is not None else profile.get("lv")
        return {
            # None when the game has none: what is shown instead must not be stored.
            "name": profile.get("name") or None,
            "playerId": str(profile.get("fid") or player_id),
            "playerUid": str(profile["uid"]),
            "level": level,
            "kingdom": profile.get("kid"),
            "power": profile.get("power"),
            "allianceTag": alliance.get("abbr"),
            "profilePhoto": avatar if isinstance(avatar, str) and avatar.startswith(("https://", "http://")) else None,
            "_profile": profile,
        }

    async def _ask_again(self, player_id: str, uid: Any) -> dict[str, Any]:
        """The profile whose by-ID answer came back empty, by the uid it did give."""
        for _ in range(self.EMPTY_PROFILE_ATTEMPTS - 1):
            await asyncio.sleep(self.EMPTY_PROFILE_RETRY_SECONDS)
            result = await self._kingshot_data_service.get_player(uid)
            profile = result.get("data") if result.get("success") else None
            if isinstance(profile, dict) and not profile.get("error") and not is_null_profile(profile):
                return {"uid": uid, **profile}
        logger.warning("KingShot Data returned an empty profile for Governor ID %s", player_id)
        raise EmptyPlayerProfile("KingShot Data API returned an empty player profile")

    async def get_player_info(self, player_id: str) -> dict[str, Any] | None:
        player_id = str(player_id).strip()
        logger.info("Fetching player info for Governor ID %s", player_id)
        if not player_id.isdigit():
            return None
        if self._kingshot_data_service is None:
            raise PlayerLookupUnavailable("KingShot Data API is not configured.")

        try:
            result = await self._kingshot_data_service.get_player_by_fid(player_id)
        except Exception as exc:  # network stack errors are already mapped, but be safe
            logger.error("Player lookup failed for %s: %s", player_id, exc, exc_info=True)
            raise PlayerLookupUnavailable(str(exc)) from exc

        if not result.get("success"):
            if result.get("status_code") == 404:
                return None
            logger.warning(
                "Player lookup unavailable for %s: %s %s",
                player_id,
                result.get("error_code"),
                result.get("error_message"),
            )
            raise PlayerLookupUnavailable(result.get("error_message") or "KingShot Data API request failed")

        profile = result.get("data")
        if not isinstance(profile, dict):
            raise PlayerLookupUnavailable("KingShot Data API returned an invalid player profile")
        if profile.get("error") == "fid not found":
            logger.info("Player not found: %s", player_id)
            return None
        if profile.get("error"):
            raise PlayerLookupUnavailable(str(profile["error"]))
        if not profile.get("uid"):
            raise PlayerLookupUnavailable("KingShot Data API returned an incomplete player profile")
        if is_null_profile(profile):
            profile = await self._ask_again(player_id, profile["uid"])

        player_data = self._normalize(profile, player_id)
        logger.info("Resolved Governor ID %s in kingdom %s", player_id, player_data["kingdom"])
        return player_data
