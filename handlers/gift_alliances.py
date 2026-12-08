"""Gift codes: importing an alliance into the gift-code list (``/giftadmin import``).

Covers the kingdom's alliance directory behind the autocomplete (cached, refreshed in
the background) and the import itself. Part of ``GiftCodeHandler``
(see ``handlers.gift_code_handler``).
"""

import asyncio
import logging
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

import discord
from discord import app_commands

from handlers.permissions import interaction_guild_id
from handlers.ui import EmbedColors
from services.mightpulse_service import (
    MightPulseUnavailableError,
)
from services.player_info_service import uploaded_photo
from services.player_registry_service import RegistrationOutcome
from handlers.gift_common import (
    ALLIANCE_LOADING_VALUE,
    EMBED_LIST_LIMIT,
    _player_label,
    bounded_join,
)
from config.logging_config import describe_error

logger = logging.getLogger(__name__)


# ------------------------------------------------------------ reading API payloads
#
# The two roster sources and the player lookup name the same things differently, and
# some rows keep the player's fields in a nested ``player`` object.

_FID_KEYS = ("fid", "player_fid", "playerFid", "governorId", "governor_id", "playerId")
_UID_KEYS = ("uid", "player_uid", "playerUid", "internalUid", "internal_uid")
_NAME_KEYS = ("name", "nickname", "nick_name", "playerName", "player_name")
_CASTLE_KEYS = ("castleLevel", "castle", "stove_lv", "town_center_level", "level", "lv")
_KINGDOM_KEYS = ("kid", "kingdom", "serverid", "server_id")
_WRAPPER_KEYS = ("data", "result", "payload")


def _field(row: Dict[str, Any], keys: Sequence[str], accept: Callable[[Any], bool]) -> Optional[str]:
    """The first accepted value under ``keys``: in the row itself, then in its nested ``player``."""
    for source in (row, row.get("player")):
        if isinstance(source, dict):
            for key in keys:
                value = source.get(key)
                if accept(value):
                    return str(value)
    return None


def _is_id(value: Any) -> bool:
    return value not in (None, "", 0, "0")


def _is_given(value: Any) -> bool:
    return value is not None


def row_fid(row: Dict[str, Any]) -> Optional[str]:
    """The Governor ID in a roster row or a player profile."""
    return _field(row, _FID_KEYS, _is_id)


def row_uid(row: Dict[str, Any]) -> Optional[str]:
    """The game's internal player ID in a roster row or a player profile."""
    return _field(row, _UID_KEYS, _is_id)


def row_name(row: Dict[str, Any]) -> Optional[str]:
    return _field(row, _NAME_KEYS, bool)


def row_castle_level(row: Dict[str, Any]) -> Optional[str]:
    return _field(row, _CASTLE_KEYS, _is_given)


def row_kingdom(row: Dict[str, Any]) -> Optional[str]:
    return _field(row, _KINGDOM_KEYS, _is_given)


def alliance_members(payload: Any) -> List[Dict[str, Any]]:
    """The member rows of an alliance response, whichever of the known shapes it has."""
    if isinstance(payload, list):
        return [member for member in payload if isinstance(member, dict)]
    if not isinstance(payload, dict):
        return []
    for key in ("members", "roster", "memberList", "players"):
        value = payload.get(key)
        if isinstance(value, list):
            return [member for member in value if isinstance(member, dict)]
        if isinstance(value, dict):
            nested = alliance_members(value)
            if nested:
                return nested
    for key in ("alliance", *_WRAPPER_KEYS):
        nested = alliance_members(payload.get(key))
        if nested:
            return nested
    return []


def player_profile(payload: Any) -> Optional[Dict[str, Any]]:
    """The player object of a lookup response, unwrapped from its envelope."""
    if not isinstance(payload, dict):
        return None
    if any(key in payload for key in ("fid", "uid", "name", "nickname")):
        return payload
    for key in ("player", *_WRAPPER_KEYS):
        nested = player_profile(payload.get(key))
        if nested:
            return nested
    return None


def alliance_name(payload: Any) -> Optional[str]:
    if not isinstance(payload, dict):
        return None
    for key in ("name", "allianceName", "alliance_name", "tag", "abbr"):
        value = payload.get(key)
        if value:
            return str(value)
    for key in ("alliance", *_WRAPPER_KEYS):
        value = alliance_name(payload.get(key))
        if value:
            return value
    return None


@dataclass
class AllianceRoster:
    """The accounts found in an alliance roster, and where their Governor IDs came from."""

    profiles: List[Dict[str, Any]] = field(default_factory=list)
    names: Dict[str, Optional[str]] = field(default_factory=dict)
    # Members no source could give a Governor ID for.
    skipped: List[str] = field(default_factory=list)
    from_cache: int = 0
    from_lookup: int = 0
    from_roster_source: int = 0
    # The alliance's name according to the second roster source.
    alliance_name: Optional[str] = None


# What became of a look at a kingdom's alliances (``look_up_alliances``).
ALLIANCES_FOUND = "ok"
ALLIANCES_INVALID_KINGDOM = "invalid_kingdom"
ALLIANCES_NOT_CONFIGURED = "not_configured"
ALLIANCES_LOADING = "loading"
ALLIANCES_NONE = "none_found"
ALLIANCES_UNAVAILABLE = "lookup_failed"
ALLIANCE_NOT_IN_LIST = "invalid_alliance"
ALLIANCE_WITHOUT_ID = "invalid_alliance_id"

# What became of an import (``import_alliance``).
IMPORT_DONE = "ok"
IMPORT_NOT_CONFIGURED = "not_configured"
IMPORT_FETCH_FAILED = "fetch_failed"
IMPORT_WRONG_ALLIANCE = "wrong_alliance"
IMPORT_NO_MEMBERS = "no_members"
# How long a list of alliances for a page waits for the names still being resolved.
ALLIANCE_LIST_WAIT_SECONDS = 20.0


@dataclass
class AllianceLookup:
    """A kingdom's alliances as the import offers them, and the one that was picked."""

    status: str
    alliances: List[Dict[str, Any]] = field(default_factory=list)
    selected: Optional[Dict[str, Any]] = None


@dataclass
class AllianceImport:
    """What an import did, for the Discord embed and for the web site's answer."""

    status: str
    name: str = ""
    roster: AllianceRoster = field(default_factory=AllianceRoster)
    outcome: RegistrationOutcome = field(default_factory=RegistrationOutcome)
    catching_up: bool = False
    # The data service's own words when the roster could not be fetched.
    error_message: Optional[str] = None


class GiftAlliancesMixin:
    """The alliance directory for autocomplete and the alliance import."""

    ALLIANCE_CACHE_TTL_SECONDS = 10 * 60
    ALLIANCE_AUTOCOMPLETE_WAIT_SECONDS = 2.4
    ALLIANCE_AUTOCOMPLETE_MAX_CHOICES = 15
    ALLIANCE_KID_PREWARM_DEBOUNCE_SECONDS = 0.35
    ALLIANCE_CHOICE_NAME_MAX_LENGTH = 100
    ALLIANCE_COMPLETION_RETRY_SECONDS = 30.0

    @staticmethod
    def _normalize_ranked_alliances(payload: Any) -> List[Dict[str, Any]]:
        """Validate and consistently order ranked-alliance API rows."""
        if not isinstance(payload, list):
            return []

        alliances_by_aid: Dict[str, Dict[str, Any]] = {}
        for row in payload:
            if not isinstance(row, dict):
                continue

            aid = str(row.get("aid", "")).strip()
            if not aid.isdigit() or int(aid) <= 0:
                continue
            abbr = row.get("abbr")
            if not isinstance(abbr, str) or len(abbr.strip()) != 3 or not abbr.strip().isalnum():
                abbr = None
            else:
                abbr = abbr.strip()

            power: Optional[int]
            rank: Optional[int]
            try:
                power = int(row["power"]) if row.get("power") is not None else None
            except (TypeError, ValueError):
                power = None
            try:
                rank = int(row["rank"]) if row.get("rank") is not None else None
            except (TypeError, ValueError):
                rank = None

            name: Optional[str] = None
            raw_name = row.get("name")
            if isinstance(raw_name, str):
                printable_name = "".join(
                    " " if unicodedata.category(character) == "Cc" else character
                    for character in raw_name
                )
                normalized_name = " ".join(printable_name.split())
                if normalized_name:
                    name = normalized_name

            member_count: Optional[int] = None
            raw_member_count = row.get("member_count")
            if not isinstance(raw_member_count, bool):
                try:
                    normalized_member_count = int(raw_member_count)
                except (TypeError, ValueError):
                    normalized_member_count = -1
                if 0 <= normalized_member_count <= 10_000:
                    member_count = normalized_member_count

            alliances_by_aid.setdefault(
                aid,
                {
                    "aid": aid,
                    "abbr": abbr,
                    "power": power,
                    "rank": rank,
                    "name": name,
                    "member_count": member_count,
                },
            )

        return sorted(
            alliances_by_aid.values(),
            key=lambda alliance: (
                alliance["power"] is None,
                -(alliance["power"] or 0),
                alliance["rank"] is None,
                alliance["rank"] or 0,
                (alliance["abbr"] or "").casefold(),
                int(alliance["aid"]),
            ),
        )

    def _get_cached_alliances(
        self,
        kid: int,
    ) -> tuple[Optional[List[Dict[str, Any]]], bool, bool]:
        """Return a cached snapshot plus its freshness and resolution state."""
        cached = self._alliance_cache.get(kid)
        if cached is None:
            return None, False, False

        cached_at, alliances, resolution_complete = cached
        is_fresh = time.monotonic() - cached_at < self.ALLIANCE_CACHE_TTL_SECONDS
        return alliances, is_fresh, resolution_complete

    def _cancel_alliance_prewarm(self, user_id: int) -> None:
        """Cancel a user's pending debounce before it starts an API lookup."""
        pending = self._alliance_prewarm_tasks.pop(user_id, None)
        if pending is not None and not pending[1].done():
            pending[1].cancel()

    def _schedule_alliance_prewarm(self, user_id: int, kid: int) -> None:
        """Debounce KID typing and warm only the user's latest kingdom."""
        cached, is_fresh, resolution_complete = self._get_cached_alliances(kid)
        if cached is not None:
            if not resolution_complete or not is_fresh:
                self._start_alliance_completion(kid)
            self._cancel_alliance_prewarm(user_id)
            return

        pending = self._alliance_prewarm_tasks.get(user_id)
        if pending is not None:
            pending_kid, pending_task = pending
            if pending_kid == kid and not pending_task.done():
                return
            if not pending_task.done():
                pending_task.cancel()

        async def prewarm() -> None:
            await asyncio.sleep(self.ALLIANCE_KID_PREWARM_DEBOUNCE_SECONDS)
            cached_after_delay, fresh_after_delay, complete_after_delay = (
                self._get_cached_alliances(kid)
            )
            if cached_after_delay is None:
                self._start_alliance_refresh(kid)
            elif not complete_after_delay or not fresh_after_delay:
                self._start_alliance_completion(kid)

        task = asyncio.create_task(
            prewarm(),
            name=f"alliance-prewarm-{user_id}-{kid}",
        )
        self._alliance_prewarm_tasks[user_id] = (kid, task)

        def cleanup(finished: asyncio.Task[None]) -> None:
            current = self._alliance_prewarm_tasks.get(user_id)
            if current is not None and current[1] is finished:
                self._alliance_prewarm_tasks.pop(user_id, None)

        task.add_done_callback(cleanup)

    def _start_alliance_refresh(
        self,
        kid: int,
    ) -> asyncio.Task[Optional[List[Dict[str, Any]]]]:
        """Return the one in-flight bounded alliance lookup for a kingdom."""
        existing = self._alliance_refresh_tasks.get(kid)
        if existing is not None and not existing.done():
            return existing

        completion = self._alliance_completion_tasks.get(kid)
        if completion is not None and not completion.done():
            return completion

        task = asyncio.create_task(
            self._refresh_alliance_cache(kid, exhaustive=False),
            name=f"alliance-autocomplete-{kid}",
        )
        self._alliance_refresh_tasks[kid] = task
        return task

    def _start_alliance_completion(
        self,
        kid: int,
    ) -> Optional[asyncio.Task[Optional[List[Dict[str, Any]]]]]:
        """Continue one kingdom's retained service batch without duplicate requests."""
        existing = self._alliance_completion_tasks.get(kid)
        if existing is not None and not existing.done():
            return existing

        retry_after = self._alliance_completion_retry_after.get(kid, 0.0)
        if time.monotonic() < retry_after:
            return None

        self._alliance_completion_retry_after.pop(kid, None)
        task = asyncio.create_task(
            self._refresh_alliance_cache(kid, exhaustive=True),
            name=f"alliance-autocomplete-completion-{kid}",
        )
        self._alliance_completion_tasks[kid] = task
        return task

    async def _refresh_alliance_cache(
        self,
        kid: int,
        *,
        exhaustive: bool,
    ) -> Optional[List[Dict[str, Any]]]:
        """Fetch and cache one bounded or exhaustive ranked-alliance snapshot."""
        current_task = asyncio.current_task()
        task_registry = (
            self._alliance_completion_tasks if exhaustive else self._alliance_refresh_tasks
        )
        try:
            if self._alliance_directory_service is not None:
                try:
                    directory_result = await self._alliance_directory_service.get_ranked_alliances(
                        kid,
                        limit=self.ALLIANCE_AUTOCOMPLETE_MAX_CHOICES,
                    )
                    directory_choices = self._normalize_ranked_alliances(
                        directory_result.get("data")
                    )
                    if directory_choices:
                        self._alliance_cache[kid] = (
                            time.monotonic(),
                            directory_choices,
                            True,
                        )
                        self._alliance_completion_retry_after.pop(kid, None)
                        logger.info(
                            "Cached %s named alliance choices for kingdom %s from public directory",
                            len(directory_choices),
                            kid,
                        )
                        return directory_choices
                except MightPulseUnavailableError as exc:
                    logger.warning(
                        "Named alliance directory unavailable for kingdom %s: %s; "
                        "trying KingShot leaderboard",
                        kid,
                        exc,
                    )

            if self._kingshot_data_service is None:
                return None

            result = await self._kingshot_data_service.get_ranked_alliances(
                kid,
                limit=self.ALLIANCE_AUTOCOMPLETE_MAX_CHOICES,
                exhaustive=exhaustive,
            )
            if not result.get("success"):
                logger.warning(
                    "Could not %s ranked alliances for kingdom %s: %s",
                    "finish loading" if exhaustive else "load",
                    kid,
                    result.get("error_message", "KingShot Data API request failed."),
                )
                if exhaustive:
                    self._alliance_completion_retry_after[kid] = (
                        time.monotonic() + self.ALLIANCE_COMPLETION_RETRY_SECONDS
                    )
                return None

            payload = result.get("data")
            if not isinstance(payload, list):
                logger.warning("Ranked alliances for kingdom %s were not a list", kid)
                if exhaustive:
                    self._alliance_completion_retry_after[kid] = (
                        time.monotonic() + self.ALLIANCE_COMPLETION_RETRY_SECONDS
                    )
                return None

            alliances = self._normalize_ranked_alliances(payload)
            resolution_complete = result.get("resolution_complete", True) is True
            if not alliances:
                logger.warning(
                    "Ranked alliance lookup returned no usable choices for kingdom %s; "
                    "leaving the cache empty",
                    kid,
                )
            else:
                self._alliance_cache[kid] = (
                    time.monotonic(),
                    alliances,
                    resolution_complete,
                )
                logger.info(
                    "Cached %s alliance choices for kingdom %s (metadata complete=%s)",
                    len(alliances),
                    kid,
                    resolution_complete,
                )

            if resolution_complete:
                self._alliance_completion_retry_after.pop(kid, None)
            elif not exhaustive:
                self._start_alliance_completion(kid)
            else:
                self._alliance_completion_retry_after[kid] = (
                    time.monotonic() + self.ALLIANCE_COMPLETION_RETRY_SECONDS
                )
            return alliances
        except Exception as exc:
            logger.error(
                "Error loading ranked alliances for kingdom %s: %s",
                kid,
                exc,
                exc_info=True,
            )
            if exhaustive:
                self._alliance_completion_retry_after[kid] = (
                    time.monotonic() + self.ALLIANCE_COMPLETION_RETRY_SECONDS
                )
            return None
        finally:
            if task_registry.get(kid) is current_task:
                task_registry.pop(kid, None)

    async def _get_alliances_for_autocomplete(
        self,
        kid: int,
    ) -> List[Dict[str, Any]]:
        """Serve fresh/stale cache data without exceeding Discord's response window."""
        started_at = time.monotonic()
        cached, is_fresh, resolution_complete = self._get_cached_alliances(kid)
        if cached is not None:
            if not resolution_complete or not is_fresh:
                self._start_alliance_completion(kid)
            return cached

        refresh = self._alliance_completion_tasks.get(kid)
        if refresh is None or refresh.done():
            refresh = self._start_alliance_refresh(kid)
        try:
            alliances = await asyncio.wait_for(
                asyncio.shield(refresh),
                timeout=self.ALLIANCE_AUTOCOMPLETE_WAIT_SECONDS,
            )
        except asyncio.TimeoutError:
            elapsed = time.monotonic() - started_at
            logger.warning(
                "Alliance autocomplete timed out for kingdom %s after %.2fs "
                "(budget %.2fs, cache miss, lookup continues=%s)",
                kid,
                elapsed,
                self.ALLIANCE_AUTOCOMPLETE_WAIT_SECONDS,
                not refresh.done(),
            )
            return []

        cached, _, _ = self._get_cached_alliances(kid)
        if cached is not None:
            return cached
        if alliances:
            return alliances

        completion = self._alliance_completion_tasks.get(kid)
        remaining = self.ALLIANCE_AUTOCOMPLETE_WAIT_SECONDS - (
            time.monotonic() - started_at
        )
        if completion is not None and not completion.done() and remaining > 0:
            try:
                await asyncio.wait_for(asyncio.shield(completion), timeout=remaining)
            except asyncio.TimeoutError:
                logger.debug(
                    "Serving %s partial alliance choices for kingdom %s while exhaustive "
                    "resolution continues",
                    len(cached or alliances or []),
                    kid,
                )

        latest, _, _ = self._get_cached_alliances(kid)
        return latest if latest is not None else alliances or []

    async def _get_alliance_autocomplete_choices(
        self,
        kid: Any,
        current: str,
    ) -> List[app_commands.Choice[str]]:
        """Build Discord autocomplete choices for a valid kingdom option."""
        if isinstance(kid, bool):
            return []
        try:
            normalized_kid = int(kid)
        except (TypeError, ValueError):
            return []
        if normalized_kid <= 0:
            return []

        alliances = await self._get_alliances_for_autocomplete(normalized_kid)
        if not alliances:
            # A shared refresh can finish between its timeout and this check.
            cached, _, _ = self._get_cached_alliances(normalized_kid)
            if cached:
                alliances = cached
        if not alliances and self._alliance_lookup_in_flight(normalized_kid):
            # An empty list would read as "this kingdom has no alliances".
            return [
                app_commands.Choice(
                    name="Still loading alliances — type again in a few seconds",
                    value=ALLIANCE_LOADING_VALUE,
                )
            ]
        needle = str(current or "").strip().casefold()
        if needle:
            alliances = [
                alliance
                for alliance in alliances
                if needle in (alliance.get("abbr") or "").casefold()
                or needle in alliance["aid"]
                or (
                    isinstance(alliance.get("name"), str)
                    and needle in alliance["name"].casefold()
                )
            ]

        return [
            app_commands.Choice(
                name=self._format_alliance_choice_name(alliance),
                value=alliance["aid"],
            )
            for alliance in alliances[: self.ALLIANCE_AUTOCOMPLETE_MAX_CHOICES]
        ]

    def _alliance_lookup_in_flight(self, kid: int) -> bool:
        return any(
            task is not None and not task.done()
            for task in (self._alliance_refresh_tasks.get(kid), self._alliance_completion_tasks.get(kid))
        )

    @classmethod
    def _format_alliance_choice_name(cls, alliance: Dict[str, Any]) -> str:
        """Render one safe Discord choice label while preserving its suffix."""
        tag = alliance.get("abbr")
        full_name = alliance.get("name")
        if not isinstance(full_name, str) or not full_name:
            full_name = "Unknown Alliance" if tag else f"Alliance {alliance['aid']}"
        elif not tag:
            full_name = f"{full_name} (AID {alliance['aid']})"

        member_count = alliance.get("member_count")
        count_text = (
            str(member_count)
            if isinstance(member_count, int) and not isinstance(member_count, bool)
            else "?"
        )
        prefix = f"[{tag}] " if tag else ""
        suffix = f" - {count_text} members"
        available_name_length = cls.ALLIANCE_CHOICE_NAME_MAX_LENGTH - len(prefix) - len(suffix)
        if len(full_name) > available_name_length:
            full_name = full_name[: max(1, available_name_length - 1)].rstrip() + "…"

        return f"{prefix}{full_name}{suffix}"

    async def _get_kid_autocomplete_choices(
        self,
        interaction: discord.Interaction,
        current: Any,
    ) -> List[app_commands.Choice[int]]:
        """Echo a positive KID immediately and debounce its cache prewarm."""
        user_id = getattr(getattr(interaction, "user", None), "id", None)
        if isinstance(current, bool):
            if isinstance(user_id, int):
                self._cancel_alliance_prewarm(user_id)
            return []

        try:
            kid = int(current)
        except (TypeError, ValueError):
            if isinstance(user_id, int):
                self._cancel_alliance_prewarm(user_id)
            return []

        if kid <= 0:
            if isinstance(user_id, int):
                self._cancel_alliance_prewarm(user_id)
            return []

        if isinstance(user_id, int):
            self._schedule_alliance_prewarm(user_id, kid)
        return [app_commands.Choice(name=str(kid), value=kid)]

    @staticmethod
    def _find_alliance_selection(
        alliances: List[Dict[str, Any]],
        selection: str,
    ) -> Optional[Dict[str, Any]]:
        """Resolve a hidden autocomplete ID or an exact manually entered tag."""
        value = selection.strip()
        # Three characters are always a typed tag (tags such as "777" are digits too);
        # alliance IDs from the autocomplete list are much longer.
        if value.isdigit() and len(value) != 3:
            if int(value) <= 0:
                return None
            matches = [alliance for alliance in alliances if alliance["aid"] == value]
        elif len(value) == 3:
            normalized_tag = value.casefold()
            matches = [
                alliance
                for alliance in alliances
                if isinstance(alliance.get("abbr"), str)
                and alliance["abbr"].casefold() == normalized_tag
            ]
        else:
            return None

        return matches[0] if len(matches) == 1 else None

    # ----------------------------------------------------------- /giftadmin import

    async def look_up_alliances(self, kid: Any, selection: Optional[str] = None) -> AllianceLookup:
        """The alliances of a kingdom, and with ``selection`` the one it names.

        ``selection`` is an alliance ID from the list or an exact 3-character tag. Used by
        ``/giftadmin import`` and by the web site, which first shows the list
        (``selection`` None) and then imports one of it.
        """
        if isinstance(kid, bool) or not isinstance(kid, int) or kid <= 0:
            return AllianceLookup(ALLIANCES_INVALID_KINGDOM)
        if self._kingshot_data_service is None:
            return AllianceLookup(ALLIANCES_NOT_CONFIGURED)
        if selection is not None and selection in (ALLIANCE_LOADING_VALUE, f"loading:{kid}"):
            return AllianceLookup(ALLIANCES_LOADING)

        cached, is_fresh, resolution_complete = self._get_cached_alliances(kid)
        refresh: Optional[asyncio.Task[Optional[List[Dict[str, Any]]]]] = None
        if cached is None:
            refresh = self._alliance_completion_tasks.get(kid)
            if refresh is None or refresh.done():
                refresh = self._start_alliance_refresh(kid)
            loaded = await refresh
            cached, is_fresh, resolution_complete = self._get_cached_alliances(kid)
            completion = self._alliance_completion_tasks.get(kid)
            if cached is None and completion is not None and not completion.done():
                loaded = await completion
                cached, is_fresh, resolution_complete = self._get_cached_alliances(kid)
            if cached is None:
                return AllianceLookup(ALLIANCES_NONE if loaded == [] else ALLIANCES_UNAVAILABLE)

        alliances = cached
        refresh = self._alliance_completion_tasks.get(kid)
        if not resolution_complete or not is_fresh:
            refresh = self._start_alliance_completion(kid)

        if selection is None:
            if refresh is not None and not resolution_complete:
                # A page shows names, not IDs: give the names a moment to arrive.
                try:
                    refreshed = await asyncio.wait_for(asyncio.shield(refresh), timeout=ALLIANCE_LIST_WAIT_SECONDS)
                except asyncio.TimeoutError:
                    refreshed = None
                alliances = refreshed or alliances
            return AllianceLookup(ALLIANCES_FOUND if alliances else ALLIANCES_NONE, list(alliances))

        selected = self._find_alliance_selection(alliances, selection)
        if selected is None and refresh is not None:
            refreshed = await refresh
            if refreshed:
                alliances = refreshed
                selected = self._find_alliance_selection(alliances, selection)
        if not alliances:
            return AllianceLookup(ALLIANCES_NONE)
        if selected is None:
            return AllianceLookup(ALLIANCE_NOT_IN_LIST, list(alliances))
        aid = str(selected.get("aid", "")).strip()
        if not aid.isdigit() or int(aid) <= 0:
            return AllianceLookup(ALLIANCE_WITHOUT_ID, list(alliances))
        return AllianceLookup(ALLIANCES_FOUND, list(alliances), selected)

    async def _handle_add_alliance_choice_slash(
        self,
        interaction: discord.Interaction,
        kid: int,
        alliance: str,
    ) -> None:
        """Validate a native autocomplete selection, then import its roster."""
        if not await self._access.require_manager(interaction, action="import alliances"):
            return
        await interaction.response.defer(thinking=True)

        selection = alliance.strip() if isinstance(alliance, str) else ""
        lookup = await self.look_up_alliances(kid, selection)
        refusals = {
            ALLIANCES_INVALID_KINGDOM: ("❌ Invalid Kingdom", "Enter a positive kingdom ID.", EmbedColors.ERROR),
            ALLIANCES_NOT_CONFIGURED: (
                "❌ KingShot Data API Not Configured",
                "Alliance discovery requires the KingShot Data API service. Ask the bot operator to configure it.",
                EmbedColors.ERROR,
            ),
            ALLIANCES_LOADING: (
                "⏳ Alliances Still Loading",
                f"The alliance list for kingdom `{kid}` was still loading. Run `/giftadmin import` again in a "
                "few seconds and choose from the list, or type the exact 3-character tag.",
                EmbedColors.WARNING,
            ),
            ALLIANCES_NONE: (
                "No Alliances Found",
                f"No alliance leaderboard entries were found in kingdom `{kid}`.",
                EmbedColors.WARNING,
            ),
            ALLIANCES_UNAVAILABLE: (
                "❌ Could Not Inspect Kingdom",
                "Could not load alliances from the KingShot Data API. Try again in a minute.",
                EmbedColors.ERROR,
            ),
            ALLIANCE_NOT_IN_LIST: (
                "❌ Invalid Alliance",
                "Choose an alliance from the autocomplete list for this kingdom, "
                "or enter its exact 3-character tag.",
                EmbedColors.ERROR,
            ),
            ALLIANCE_WITHOUT_ID: (
                "❌ Invalid Alliance",
                "The selected alliance does not have a valid internal ID. Pick another entry from the list.",
                EmbedColors.ERROR,
            ),
        }
        if lookup.status in refusals:
            title, description, color = refusals[lookup.status]
            await interaction.followup.send(
                embed=self._build_status_embed(title=title, description=description, color=color)
            )
            return

        selected = lookup.selected
        aid = str(selected.get("aid", "")).strip()
        await self._handle_add_alliance_slash(
            interaction,
            aid=aid,
            kid=kid,
            defer_response=False,
            alliance_label=selected.get("abbr") or selected.get("name") or f"Alliance {aid}",
        )

    async def import_alliance(
        self,
        aid: str,
        kid: int,
        *,
        user_id: int,
        guild_id: int,
        alliance_label: Optional[str] = None,
        progress: Optional[Callable[[str, int, int], Any]] = None,
    ) -> AllianceImport:
        """Put an alliance's members on ``guild_id``'s gift-code list.

        The one import behind ``/giftadmin import`` and the web site. The caller has
        checked that ``user_id`` manages the server and has a ``users`` row.
        ``progress(step, done, total)`` is told how far it is: ``roster`` (fetching the
        member list), ``ids`` (looking up Governor IDs, one call per finished lookup),
        ``saving``.
        """
        if self._kingshot_data_service is None:
            return AllianceImport(IMPORT_NOT_CONFIGURED)

        async def tell(step: str, done: int = 0, total: int = 0) -> None:
            if progress is not None:
                await progress(step, done, total)

        await tell("roster")
        result = await self._kingshot_data_service.get_alliance(aid=aid, kid=kid)
        if not result.get("success"):
            return AllianceImport(
                IMPORT_FETCH_FAILED,
                error_message=str(result.get("error_message") or "KingShot Data API request failed."),
            )
        payload = result.get("data")
        if isinstance(payload, dict) and payload.get("aid") is not None and str(payload["aid"]) != str(aid):
            return AllianceImport(IMPORT_WRONG_ALLIANCE)
        members = alliance_members(payload)
        if not members:
            return AllianceImport(IMPORT_NO_MEMBERS)

        roster = await self._read_alliance_roster(members, aid, kid, progress=tell)
        await tell("saving", len(roster.profiles), len(roster.profiles))
        outcome = RegistrationOutcome()
        if roster.profiles:
            outcome = await self._player_registry_service.register_players(
                roster.profiles,
                added_by_user_id=user_id,
                added_in_guild_id=guild_id,
                enable_existing=True,
            )
        name = alliance_name(payload) or roster.alliance_name or alliance_label or f"Alliance {aid}"
        catching_up = bool(outcome.added) and await self._catch_up_new_accounts() > 0
        return AllianceImport(IMPORT_DONE, name=name, roster=roster, outcome=outcome, catching_up=catching_up)

    async def _handle_add_alliance_slash(
        self,
        interaction: discord.Interaction,
        aid: str,
        kid: int,
        *,
        defer_response: bool = True,
        alliance_label: Optional[str] = None,
    ):
        """Import all fid-bearing alliance members into the gift-code list (managers)."""
        if defer_response:
            await interaction.response.defer(thinking=True)

        async def refuse(title: str, description: str, color=EmbedColors.ERROR) -> None:
            await interaction.followup.send(
                embed=self._build_status_embed(title=title, description=description, color=color)
            )

        guild_id = interaction_guild_id(interaction)
        if guild_id is None:
            await refuse("❌ Server Required", "Run `/giftadmin import` in a server.")
            return
        if not aid or kid <= 0:
            await refuse("❌ Invalid Input", "`aid` and positive `kid` are required.")
            return
        if self._kingshot_data_service is None:
            await refuse(
                "❌ KingShot Data API Not Configured",
                "Alliance import requires the KingShot Data API service. Ask the bot operator to configure it.",
            )
            return

        try:
            await self._tracking_service.track_user(
                session=None,
                user_id=interaction.user.id,
                username=interaction.user.name,
                discriminator=interaction.user.discriminator,
                display_name=interaction.user.display_name,
            )
            done = await self.import_alliance(
                aid, kid, user_id=interaction.user.id, guild_id=guild_id, alliance_label=alliance_label
            )
            if done.status == IMPORT_FETCH_FAILED:
                await refuse("❌ Could Not Fetch Alliance", (done.error_message or "")[:1000] + "\nTry again in a minute.")
            elif done.status == IMPORT_WRONG_ALLIANCE:
                await refuse(
                    "❌ Could Not Fetch Alliance", "The alliance response does not match the selected alliance ID."
                )
            elif done.status == IMPORT_NO_MEMBERS:
                await refuse(
                    "No Alliance Members Found",
                    "The alliance response did not include a readable member roster.",
                    EmbedColors.WARNING,
                )
            else:
                await interaction.followup.send(
                    embed=self._build_alliance_import_embed(
                        done.roster,
                        done.outcome,
                        name=done.name,
                        kid=kid,
                        catching_up=done.catching_up,
                        server_limit=getattr(self._player_registry_service, "server_limit", None),
                    )
                )

        except Exception as e:
            logger.error("Error adding alliance %s in kingdom %s: %s", aid, kid, e, exc_info=True)
            await refuse(
                "❌ Could Not Add Alliance",
                "The alliance roster could not be imported. Try again in a minute; if it keeps failing, "
                "check `/status` for KingShot Data API and database health.",
            )

    async def _read_alliance_roster(
        self, members: List[Dict[str, Any]], aid: str, kid: int, *, progress: Optional[Callable[..., Any]] = None
    ) -> AllianceRoster:
        """Turn roster rows into accounts for the gift-code list.

        A row may carry only the game's internal ID. Its Governor ID is then taken from
        an account already on the list, else from the second roster source, else from a
        player lookup, in that order (cheapest first). ``progress("ids", done, total)``
        is awaited as the lookups finish.
        """
        roster = AllianceRoster()
        member_uids = list(dict.fromkeys(uid for member in members if (uid := row_uid(member))))
        known_by_uid = await self._player_registry_service.get_registered_players_by_uids(member_uids)
        missing_uids = {
            uid
            for member in members
            if (uid := row_uid(member)) and not row_fid(member) and uid not in known_by_uid
        }

        other_source_by_uid: dict[str, Dict[str, Any]] = {}
        if missing_uids and self._mightpulse_service is not None:
            try:
                other_roster = await self._mightpulse_service.get_alliance_roster_by_aid(kid, aid)
                other_source_by_uid = other_roster["members_by_uid"]
                roster.alliance_name = other_roster.get("name")
                missing_uids.difference_update(uid for uid, member in other_source_by_uid.items() if row_fid(member))
            except MightPulseUnavailableError as exc:
                logger.warning("Could not resolve Governor IDs for alliance %s: %s", aid, describe_error(exc))

        looked_up_by_uid = await self._look_up_profiles(sorted(missing_uids), progress=progress)

        seen_fids: set[str] = set()
        for member in members:
            uid = row_uid(member)
            fid = row_fid(member)
            name = row_name(member)
            castle_level = row_castle_level(member)
            kingdom = str(kid)
            avatar_url = None

            if not fid and uid:
                known = known_by_uid.get(uid)
                if known is not None:
                    fid = known.player_id
                    name = name or known.player_name
                    castle_level = castle_level or known.castle_level
                    # The member is in this kingdom's alliance now: a stored kingdom
                    # from before a transfer would keep the account in the old roster.
                    roster.from_cache += 1
                else:
                    other = other_source_by_uid.get(uid)
                    if other:
                        fid = row_fid(other)
                        name = name or row_name(other)
                        castle_level = castle_level or row_castle_level(other)
                        if fid:
                            roster.from_roster_source += 1
                    profile = None if fid else looked_up_by_uid.get(uid)
                    if profile:
                        fid = row_fid(profile)
                        uid = row_uid(profile) or uid
                        name = name or row_name(profile)
                        castle_level = castle_level or row_castle_level(profile)
                        kingdom = row_kingdom(profile) or kingdom
                        avatar_url = uploaded_photo(profile)
                        if fid:
                            roster.from_lookup += 1

            if not fid:
                roster.skipped.append(name or str(uid or member.get("id") or "unknown"))
                continue
            if fid in seen_fids:
                continue
            seen_fids.add(fid)
            roster.names[fid] = name
            profile_row = {
                "player_id": fid,
                "player_uid": uid,
                "player_name": name,
                "kingdom": kingdom,
                "castle_level": castle_level,
            }
            if avatar_url is not None:
                profile_row["avatar_url"] = avatar_url  # the profile was looked up: its photo is current
            roster.profiles.append(profile_row)
        return roster

    async def _look_up_profiles(
        self, uids: Sequence[str], *, progress: Optional[Callable[..., Any]] = None
    ) -> dict[str, Dict[str, Any]]:
        """Player profiles for internal IDs, five lookups at a time; failed ones are left out."""
        if not uids:
            return {}
        semaphore = asyncio.Semaphore(5)
        finished = 0

        async def look_up(uid: str) -> Optional[Dict[str, Any]]:
            nonlocal finished
            async with semaphore:
                result = await self._kingshot_data_service.get_player(uid)
            finished += 1
            if progress is not None:
                try:
                    await progress("ids", finished, len(uids))
                except Exception:
                    # How far it is matters less than the import itself.
                    logger.debug("Could not report import progress", exc_info=True)
            if not result.get("success"):
                logger.warning(
                    "Could not resolve alliance member uid %s to fid: %s",
                    uid,
                    result.get("error_message", "KingShot Data API request failed."),
                )
                return None
            profile = player_profile(result.get("data"))
            if profile and row_uid(profile) != uid:
                logger.warning("Player profile uid did not match requested uid %s", uid)
                return None
            return profile

        profiles = await asyncio.gather(*(look_up(uid) for uid in uids))
        return {uid: profile for uid, profile in zip(uids, profiles) if profile}

    @staticmethod
    def _build_alliance_import_embed(
        roster: AllianceRoster,
        outcome: RegistrationOutcome,
        *,
        name: str,
        kid: int,
        catching_up: bool,
        server_limit: int | None = None,
    ) -> discord.Embed:
        """The result of ``/giftadmin import``: who was added, who was there, who was skipped."""
        safe_name = discord.utils.escape_markdown(str(name))[:100]
        description = (
            f"Roster imported from **{safe_name}** in kingdom `{kid}`.\n"
            "The new accounts belong to this server: its managers manage them in `/giftadmin roster`."
        )
        if catching_up:
            description += "\nThe codes active right now are being redeemed for the new accounts too."
        if outcome.added:
            title, color = f"✅ Added {len(outcome.added)} Alliance Member(s)", EmbedColors.SUCCESS
        elif outcome.already_registered:
            title, color = "ℹ️ Alliance Already on the Gift-Code List", EmbedColors.INFO
        elif not roster.profiles and roster.skipped:
            title, color = "⚠️ No Governor IDs Available", EmbedColors.WARNING
            description = (
                f"The roster for **{safe_name}** in kingdom `{kid}` contains internal IDs, "
                "but no connected source supplied Governor IDs. Ask a bot operator to enable "
                "the alliance roster source, or add Governor IDs with **Add my ID** in `/gift`."
            )
        else:
            title, color = "⚠️ No Alliance Members Added", EmbedColors.WARNING

        embed = discord.Embed(title=title, description=description, color=color)
        if outcome.added:
            embed.add_field(
                name=f"Added ({len(outcome.added)})",
                value=bounded_join(
                    [_player_label(fid, roster.names.get(fid)) for fid in outcome.added], limit=EMBED_LIST_LIMIT * 2
                ),
                inline=False,
            )
        here = set(getattr(outcome, "already_here", None) or ())
        elsewhere = [fid for fid in outcome.already_registered if fid not in here]
        if here:
            reenabled = f" ({len(outcome.reenabled)} re-enabled)" if outcome.reenabled else ""
            embed.add_field(
                name=f"Already on this server's list ({len(here)})",
                value=f"Kept as they are{reenabled}.",
                inline=False,
            )
        if elsewhere:
            # Nothing more is said about those: whose they are is not this server's business.
            embed.add_field(
                name=f"Already on another list ({len(elsewhere)})",
                value="Gift codes are redeemed for these accounts already; they are managed where they were added.",
                inline=False,
            )
        over_server_limit = getattr(outcome, "over_server_limit", None) or []
        if over_server_limit:
            embed.add_field(
                name=f"Not added — server limit reached ({len(over_server_limit)})",
                value=(
                    f"A server can hold {server_limit} accounts added by its members. "
                    "Remove accounts in `/giftadmin roster` to make room, then import again."
                ),
                inline=False,
            )
        if roster.skipped:
            preview = bounded_join(
                [f"`{discord.utils.escape_markdown(str(value))[:40]}`" for value in roster.skipped],
                separator=", ",
                limit=EMBED_LIST_LIMIT,
            )
            embed.add_field(
                name=f"Skipped ({len(roster.skipped)})",
                value=(
                    "These members could not be mapped to a Governor ID (`fid`), "
                    f"so they cannot be added for gift redemption.\n{preview}"
                ),
                inline=False,
            )
        embed.set_footer(
            text=(
                f"UID cache hits: {roster.from_cache} | UID API resolves: {roster.from_lookup} | "
                f"Roster source resolves: {roster.from_roster_source} | "
                "Gift redemption uses Governor ID (fid)"
            )
        )
        return embed
