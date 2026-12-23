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
from typing import Any
from collections.abc import Callable, Sequence

import discord
from discord import app_commands

from handlers.i18n import plural, tr, tr_count
from handlers.kingdom_default import server_kingdom, which_kingdom_embed
from handlers.permissions import interaction_guild_id
from handlers.ui import EmbedColors, site_view
from services.kingshot_data_service import PROFILES_PER_REQUEST, DataUnavailable
from services.mightpulse_service import (
    MightPulseUnavailableError,
)
from services.player_info_service import uploaded_photo
from services.player_registry_service import RegistrationOutcome
from handlers.gift_common import (
    ALLIANCE_LOADING_VALUE,
    ALLIANCE_NO_KINGDOM_VALUE,
    EMBED_LIST_LIMIT,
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


def _field(row: dict[str, Any], keys: Sequence[str], accept: Callable[[Any], bool]) -> str | None:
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


def row_fid(row: dict[str, Any]) -> str | None:
    """The Governor ID in a roster row or a player profile."""
    return _field(row, _FID_KEYS, _is_id)


def row_uid(row: dict[str, Any]) -> str | None:
    """The game's internal player ID in a roster row or a player profile."""
    return _field(row, _UID_KEYS, _is_id)


def row_name(row: dict[str, Any]) -> str | None:
    return _field(row, _NAME_KEYS, bool)


def row_castle_level(row: dict[str, Any]) -> str | None:
    return _field(row, _CASTLE_KEYS, _is_given)


def row_kingdom(row: dict[str, Any]) -> str | None:
    return _field(row, _KINGDOM_KEYS, _is_given)


def alliance_members(payload: Any) -> list[dict[str, Any]]:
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


def alliance_name(payload: Any) -> str | None:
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

    profiles: list[dict[str, Any]] = field(default_factory=list)
    names: dict[str, str | None] = field(default_factory=dict)
    # Members no source could give a Governor ID for.
    skipped: list[str] = field(default_factory=list)
    from_cache: int = 0
    from_lookup: int = 0
    from_roster_source: int = 0
    # The alliance's name according to the second roster source.
    alliance_name: str | None = None


# How often a running import may edit its private reply: often enough to show it moves,
# rarely enough to stay well inside Discord's rate limit for webhook edits.
IMPORT_PROGRESS_SECONDS = 3.0


def import_progress(interaction: discord.Interaction, *, every: float = IMPORT_PROGRESS_SECONDS):
    """A ``progress(step, done, total)`` for ``import_alliance`` that edits the private reply.

    A new step is always shown; counts within a step at most every ``every`` seconds.
    A failed edit only costs that update, never the import.
    """
    shown = {"step": None, "at": 0.0}

    async def progress(step: str, done: int = 0, total: int = 0) -> None:
        now = time.monotonic()
        if step == shown["step"] and now - shown["at"] < every:
            return
        if step == "roster":
            text = tr(interaction, "Reading the alliance's member list…", "Читаю список учасників альянсу…")
        elif step == "ids":
            text = tr(
                interaction,
                f"Finding Governor IDs: {done} of {total} members looked up…",
                f"Шукаю ID правителів: перевірено {done} з {total} учасників…",
            )
        elif step == "saving":
            text = tr(interaction, "Saving the accounts…", "Зберігаю акаунти…")
        else:
            return
        shown.update(step=step, at=now)
        try:
            await interaction.edit_original_response(content=text)
        except discord.HTTPException:
            logger.debug("Could not show import progress", exc_info=True)

    return progress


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
    alliances: list[dict[str, Any]] = field(default_factory=list)
    selected: dict[str, Any] | None = None


@dataclass
class AllianceImport:
    """What an import did, for the Discord embed and for the web site's answer."""

    status: str
    name: str = ""
    roster: AllianceRoster = field(default_factory=AllianceRoster)
    outcome: RegistrationOutcome = field(default_factory=RegistrationOutcome)
    catching_up: bool = False
    # The data service's own words when the roster could not be fetched.
    error_message: str | None = None


class GiftAlliancesMixin:
    """The alliance directory for autocomplete and the alliance import."""

    ALLIANCE_CACHE_TTL_SECONDS = 10 * 60
    ALLIANCE_AUTOCOMPLETE_WAIT_SECONDS = 2.4
    ALLIANCE_AUTOCOMPLETE_MAX_CHOICES = 15
    ALLIANCE_KID_PREWARM_DEBOUNCE_SECONDS = 0.35
    ALLIANCE_CHOICE_NAME_MAX_LENGTH = 100
    ALLIANCE_COMPLETION_RETRY_SECONDS = 30.0

    @staticmethod
    def _normalize_ranked_alliances(payload: Any) -> list[dict[str, Any]]:
        """Validate and consistently order ranked-alliance API rows."""
        if not isinstance(payload, list):
            return []

        alliances_by_aid: dict[str, dict[str, Any]] = {}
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

            power: int | None
            rank: int | None
            try:
                power = int(row["power"]) if row.get("power") is not None else None
            except (TypeError, ValueError):
                power = None
            try:
                rank = int(row["rank"]) if row.get("rank") is not None else None
            except (TypeError, ValueError):
                rank = None

            name: str | None = None
            raw_name = row.get("name")
            if isinstance(raw_name, str):
                printable_name = "".join(
                    " " if unicodedata.category(character) == "Cc" else character
                    for character in raw_name
                )
                normalized_name = " ".join(printable_name.split())
                if normalized_name:
                    name = normalized_name

            member_count: int | None = None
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
    ) -> tuple[list[dict[str, Any]] | None, bool, bool]:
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
    ) -> asyncio.Task[list[dict[str, Any]] | None]:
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
    ) -> asyncio.Task[list[dict[str, Any]] | None] | None:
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
    ) -> list[dict[str, Any]] | None:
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
    ) -> list[dict[str, Any]]:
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
        except TimeoutError:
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
            except TimeoutError:
                logger.debug(
                    "Serving %s partial alliance choices for kingdom %s while exhaustive "
                    "resolution continues",
                    len(cached or alliances or []),
                    kid,
                )

        latest, _, _ = self._get_cached_alliances(kid)
        return latest if latest is not None else alliances or []

    async def _suggest_alliances(
        self, interaction: discord.Interaction, kingdom: Any, current: str
    ) -> list[app_commands.Choice[str]]:
        """The alliances to choose from: of the kingdom typed in the command, else of the server's."""
        if kingdom is None:
            kingdom = await server_kingdom(self._guild_configuration_service, interaction_guild_id(interaction))
        if kingdom is None:
            # An empty list would read as "there are no alliances".
            return [
                app_commands.Choice(
                    name=tr(
                        interaction,
                        "Fill in kingdom first, or set this server's kingdom in /settings",
                        "Спершу заповніть kingdom або вкажіть королівство сервера в /settings",
                    ),
                    value=ALLIANCE_NO_KINGDOM_VALUE,
                )
            ]
        return await self._get_alliance_autocomplete_choices(kingdom, current, locale=interaction)

    async def _get_alliance_autocomplete_choices(
        self,
        kid: Any,
        current: str,
        locale=None,
    ) -> list[app_commands.Choice[str]]:
        """Build Discord autocomplete choices for a valid kingdom option (``locale``: the typist's)."""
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
                    name=tr(
                        locale,
                        "The alliances are still loading, type again in a few seconds",
                        "Альянси ще завантажуються, введіть знову за кілька секунд",
                    ),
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
    def _format_alliance_choice_name(cls, alliance: dict[str, Any]) -> str:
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
    ) -> list[app_commands.Choice[int]]:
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
        alliances: list[dict[str, Any]],
        selection: str,
    ) -> dict[str, Any] | None:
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

    async def look_up_alliances(self, kid: Any, selection: str | None = None) -> AllianceLookup:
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
        refresh: asyncio.Task[list[dict[str, Any]] | None] | None = None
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
                except TimeoutError:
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
        kid: int | None,
        alliance: str,
    ) -> None:
        """Validate a native autocomplete selection, then import its roster.

        ``kid`` None: the kingdom was left empty, so it is the server's from ``/settings``.
        """
        if not await self._access.require_manager(
            interaction, action="import alliances", action_uk="імпортувати альянси"
        ):
            return
        # Private: the progress, the refusals and the names are for the manager who runs
        # the import, not for everyone in the channel.
        await interaction.response.defer(thinking=True, ephemeral=True)

        if kid is None:
            kid = await server_kingdom(self._guild_configuration_service, interaction_guild_id(interaction))
        selection = alliance.strip() if isinstance(alliance, str) else ""
        if kid is None:
            await interaction.edit_original_response(
                embed=which_kingdom_embed(
                    interaction, "`/giftadmin import kingdom:830`", "giftadmin import", in_guild=True
                )
            )
            return
        if selection == ALLIANCE_NO_KINGDOM_VALUE:
            # The hint was sent instead of an alliance, with the kingdom filled in since.
            lookup = AllianceLookup(ALLIANCE_NOT_IN_LIST)
        else:
            lookup = await self.look_up_alliances(kid, selection)
        loc = interaction
        refusals = {
            ALLIANCES_INVALID_KINGDOM: (
                tr(loc, "No such kingdom", "Немає такого королівства"),
                tr(loc, "Type a kingdom number, for example 830.", "Введіть номер королівства, наприклад 830."),
                EmbedColors.ERROR,
            ),
            ALLIANCES_NOT_CONFIGURED: self._import_off(loc),
            ALLIANCES_LOADING: (
                tr(loc, "The alliances are still loading", "Альянси ще завантажуються"),
                tr(
                    loc,
                    f"The list of kingdom {kid} was not ready yet. Run `/giftadmin import` again in a few seconds.",
                    f"Список королівства {kid} ще не був готовий. Запустіть `/giftadmin import` знову за кілька секунд.",
                ),
                EmbedColors.WARNING,
            ),
            ALLIANCES_NONE: (
                tr(loc, "No alliances found", "Альянсів не знайдено"),
                tr(
                    loc,
                    f"The game's alliance ranking has nobody from kingdom {kid}. Check the number.",
                    f"У рейтингу альянсів гри немає нікого з королівства {kid}. Перевірте номер.",
                ),
                EmbedColors.WARNING,
            ),
            ALLIANCES_UNAVAILABLE: (
                tr(loc, "Could not load the alliances", "Не вдалося завантажити альянси"),
                tr(loc, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
                EmbedColors.ERROR,
            ),
            ALLIANCE_NOT_IN_LIST: (
                tr(loc, "Which alliance?", "Який альянс?"),
                tr(
                    loc,
                    f"Choose one of kingdom {kid}'s top 15 from the suggestions, or type its 3-character tag.",
                    f"Оберіть у підказках один із топ-15 королівства {kid} або введіть його тег із 3 символів.",
                ),
                EmbedColors.INFO,
            ),
            ALLIANCE_WITHOUT_ID: (
                tr(loc, "This alliance cannot be imported", "Цей альянс не можна імпортувати"),
                tr(
                    loc,
                    "The game gave no ID for it. Choose another alliance.",
                    "Гра не дала його ID. Оберіть інший альянс.",
                ),
                EmbedColors.ERROR,
            ),
        }
        if lookup.status in refusals:
            title, description, color = refusals[lookup.status]
            await interaction.edit_original_response(
                content=None, embed=self._build_status_embed(title=title, description=description, color=color)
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
        alliance_label: str | None = None,
        progress: Callable[[str, int, int], Any] | None = None,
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
        catching_up = bool(outcome.added or outcome.reenabled) and await self._catch_up_new_accounts() > 0
        return AllianceImport(IMPORT_DONE, name=name, roster=roster, outcome=outcome, catching_up=catching_up)

    async def _handle_add_alliance_slash(
        self,
        interaction: discord.Interaction,
        aid: str,
        kid: int,
        *,
        defer_response: bool = True,
        alliance_label: str | None = None,
    ):
        """Import all fid-bearing alliance members into the gift-code list (managers).

        Everything is said privately in the command's own reply, which shows how far the
        import is while it runs. Only a one-line note of what was added is public.
        """
        if defer_response:
            await interaction.response.defer(thinking=True, ephemeral=True)
        again = tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину.")

        async def refuse(title: str, description: str, color=EmbedColors.ERROR) -> None:
            await interaction.edit_original_response(
                content=None, embed=self._build_status_embed(title=title, description=description, color=color)
            )

        loc = interaction
        guild_id = interaction_guild_id(interaction)
        if guild_id is None:
            await refuse(
                tr(loc, "Only in a server", "Лише на сервері"),
                tr(loc, "Run `/giftadmin import` in a server.", "Запустіть `/giftadmin import` на сервері."),
            )
            return
        if not aid or kid <= 0:
            await refuse(
                tr(loc, "Alliance or kingdom missing", "Бракує альянсу чи королівства"),
                tr(loc, "Choose an alliance and its kingdom.", "Оберіть альянс і його королівство."),
            )
            return
        if self._kingshot_data_service is None:
            await refuse(*self._import_off(loc))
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
                aid,
                kid,
                user_id=interaction.user.id,
                guild_id=guild_id,
                alliance_label=alliance_label,
                progress=import_progress(interaction),
            )
            not_fetched = tr(loc, "Could not load the alliance", "Не вдалося завантажити альянс")
            if done.status == IMPORT_FETCH_FAILED:
                logger.warning("Could not fetch alliance %s of kingdom %s: %s", aid, kid, done.error_message)
                await refuse(not_fetched, again)
            elif done.status == IMPORT_WRONG_ALLIANCE:
                await refuse(
                    not_fetched,
                    tr(
                        loc,
                        "The game answered with a different alliance. ",
                        "Гра відповіла даними іншого альянсу. ",
                    )
                    + again,
                )
            elif done.status == IMPORT_NO_MEMBERS:
                await refuse(
                    tr(loc, "No members found", "Учасників не знайдено"),
                    tr(
                        loc,
                        "The game gave no member list for this alliance. ",
                        "Гра не дала списку учасників цього альянсу. ",
                    )
                    + again,
                    EmbedColors.WARNING,
                )
            else:
                roster = done.roster
                logger.info(
                    "Imported alliance %s in kingdom %s for guild %s: %s added, Governor IDs from "
                    "%s stored accounts, %s lookups, %s roster-source rows, %s skipped",
                    aid,
                    kid,
                    guild_id,
                    len(done.outcome.added),
                    roster.from_cache,
                    roster.from_lookup,
                    roster.from_roster_source,
                    len(roster.skipped),
                )
                await interaction.edit_original_response(
                    content=None,
                    embed=self._build_alliance_import_embed(
                        roster,
                        done.outcome,
                        name=done.name,
                        kid=kid,
                        catching_up=done.catching_up,
                        server_limit=getattr(self._player_registry_service, "server_limit", None),
                        locale=interaction,
                    ),
                    # The table with every account: who was added is there, not in the reply.
                    view=site_view(tr(loc, "Accounts on the site", "Акаунти на сайті"), f"/s/{guild_id}/players"),
                )
                if done.outcome.added:
                    await self._announce_import(interaction, len(done.outcome.added), done.name)

        except Exception as e:
            logger.error("Error adding alliance %s in kingdom %s: %s", aid, kid, e, exc_info=True)
            await refuse(
                tr(loc, "Could not import the alliance", "Не вдалося імпортувати альянс"),
                again,
            )

    async def _read_alliance_roster(
        self, members: list[dict[str, Any]], aid: str, kid: int, *, progress: Callable[..., Any] | None = None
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

        other_source_by_uid: dict[str, dict[str, Any]] = {}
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
        self, uids: Sequence[str], *, progress: Callable[..., Any] | None = None
    ) -> dict[str, dict[str, Any]]:
        """Player profiles for internal IDs, fifty per request; the ones not found are left out."""
        profiles: dict[str, dict[str, Any]] = {}
        for start in range(0, len(uids), PROFILES_PER_REQUEST):
            page = uids[start : start + PROFILES_PER_REQUEST]
            try:
                profiles.update(await self._kingshot_data_service.resolve_players(page))
            except DataUnavailable as error:
                logger.warning("Could not look up %s alliance members: %s", len(page), error)
            if progress is not None:
                try:
                    await progress("ids", start + len(page), len(uids))
                except Exception:
                    # How far it is matters less than the import itself.
                    logger.debug("Could not report import progress", exc_info=True)
        missing = [uid for uid in uids if uid not in profiles]
        if missing:
            logger.warning("Could not resolve %s alliance member(s) to a Governor ID: %s", len(missing), ", ".join(missing))
        return profiles

    @staticmethod
    def _import_off(locale) -> tuple[str, str, discord.Color]:
        """Title, text and color of the refusal on a bot without the game-data service."""
        return (
            tr(locale, "The alliance list is not available", "Список альянсів недоступний"),
            tr(
                locale,
                "The bot owners have not set it up. You can still add Governor IDs with **Add my ID** in `/gift`.",
                "Власники бота його не налаштували. ID правителя можна додати кнопкою **Додати свій ID** у `/gift`.",
            ),
            EmbedColors.ERROR,
        )

    @staticmethod
    def _build_alliance_import_embed(
        roster: AllianceRoster,
        outcome: RegistrationOutcome,
        *,
        name: str,
        kid: int,
        catching_up: bool,
        server_limit: int | None = None,
        locale=None,
    ) -> discord.Embed:
        """The result of ``/giftadmin import``: how many were added, and what the manager may
        have to do about the rest. The accounts themselves are in the table the button opens."""
        safe_name = discord.utils.escape_markdown(str(name))[:100]
        description = tr(
            locale, f"**{safe_name}**, kingdom {kid}.", f"**{safe_name}**, королівство {kid}."
        )
        forms = ("account", "accounts"), ("акаунт", "акаунти", "акаунтів")
        if outcome.added:
            count = tr_count(locale, len(outcome.added), *forms)
            title, color = tr(locale, f"Added {count}", f"Додано {count}"), EmbedColors.SUCCESS
        elif outcome.already_registered:
            title = tr(locale, "Nobody new to add", "Додавати нікого")
            color = EmbedColors.INFO
        elif not roster.profiles and roster.skipped:
            title = tr(locale, "No Governor IDs found", "ID правителів не знайдено")
            color = EmbedColors.WARNING
            description += tr(
                locale,
                " The game's member list has no Governor IDs, and gift codes need them. "
                "Add them with **Add my ID** in `/gift`.",
                " У списку учасників від гри немає ID правителів, а без них коди не активувати. "
                "Додайте їх кнопкою **Додати свій ID** у `/gift`.",
            )
        else:
            title = tr(locale, "Nobody was added", "Нікого не додано")
            color = EmbedColors.WARNING
        if catching_up:
            description += tr(
                locale,
                " The bot is redeeming the codes active now, which takes a few minutes.",
                " Чинні коди вже активуються, це займе кілька хвилин.",
            )

        embed = discord.Embed(title=title, description=description, color=color)

        def add_group(name: str, count: int, text: str) -> None:
            embed.add_field(name=f"{name}: {count}", value=text, inline=False)

        here = set(getattr(outcome, "already_here", None) or ())
        elsewhere = [fid for fid in outcome.already_registered if fid not in here]
        if here:
            reenabled = len(outcome.reenabled)
            add_group(
                tr(locale, "Already on this server's list", "Уже в списку цього сервера"),
                len(here),
                tr(
                    locale,
                    f"Codes are switched on again for {reenabled} of them.",
                    f"Коди знову ввімкнено для {reenabled} з них.",
                )
                if reenabled else tr(locale, "Nothing changed for them.", "Для них нічого не змінилося."),
            )
        if elsewhere:
            # Nothing more is said about those: whose they are is not this server's business.
            add_group(
                tr(locale, "Already on another list", "Уже в іншому списку"),
                len(elsewhere),
                tr(
                    locale,
                    "They get gift codes already and are managed where they were added.",
                    "Вони вже отримують коди, а керують ними там, де їх додали.",
                ),
            )
        over_server_limit = getattr(outcome, "over_server_limit", None) or []
        if over_server_limit:
            add_group(
                tr(locale, "Over the server's limit", "Понад ліміт сервера"),
                len(over_server_limit),
                tr(
                    locale,
                    f"A server can hold {server_limit} accounts added by its members. Remove some in "
                    "`/giftadmin roster`, then import again.",
                    f"На сервері може бути {server_limit} акаунтів, доданих учасниками. Вилучіть зайві в "
                    "`/giftadmin roster` та імпортуйте знову.",
                ),
            )
        if roster.skipped:
            add_group(
                tr(locale, "No Governor ID", "Без ID правителя"),
                len(roster.skipped),
                bounded_join(
                    [discord.utils.escape_markdown(str(value)[:40]) for value in roster.skipped],
                    separator=", ",
                    limit=EMBED_LIST_LIMIT,
                    locale=locale,
                ),
            )
        return embed

    @staticmethod
    async def _announce_import(interaction: discord.Interaction, added: int, name: str) -> None:
        """One public line that the server's list grew, without the names and IDs."""
        safe_name = discord.utils.escape_markdown(str(name))[:100]
        verb = "is" if added == 1 else "are"
        try:
            await interaction.followup.send(
                content=f"{plural(added, 'account')} of **{safe_name}** {verb} now on this server's gift-code list.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            logger.debug("Could not post the import note", exc_info=True)
