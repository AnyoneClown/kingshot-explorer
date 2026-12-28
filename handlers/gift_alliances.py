"""Gift codes: importing an alliance into the gift-code list (``/giftadmin import``).

Covers the kingdom's alliance directory behind the autocomplete (cached, refreshed in
the background) and the import itself. Both come from the game data API
(``services/jeabslist_service.py``): one read of the kingdom, one of the alliance. Part of
``GiftCodeHandler`` (see ``handlers.gift_code_handler``).
"""

import asyncio
import logging
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any
from collections.abc import Callable

import discord
from discord import app_commands

from handlers.command_mentions import mention
from handlers.i18n import plural, tr, tr_count
from handlers.kingdom_default import answer_no_kingdom, server_kingdom
from handlers.permissions import interaction_guild_id
from handlers.ui import EmbedColors, site_view
from services.player_registry_service import RegistrationOutcome
from services.text_utils import positive_int
from handlers.gift_common import (
    ALLIANCE_LOADING_VALUE,
    ALLIANCE_NO_KINGDOM_VALUE,
)

logger = logging.getLogger(__name__)


@dataclass
class AllianceRoster:
    """The accounts found in an alliance's member list."""

    profiles: list[dict[str, Any]] = field(default_factory=list)
    names: dict[str, str | None] = field(default_factory=dict)
    # Members without a Governor ID. The API leaves their name empty too, so there is only a count.
    unlinked: int = 0


def read_roster(members: list[Any], kid: int) -> AllianceRoster:
    """Turn an alliance's member rows into accounts for the gift-code list.

    ``town_hall_level`` 0 means "not collected": it must not replace a level that is stored.
    """
    roster = AllianceRoster()
    for member in members:
        if not isinstance(member, dict):
            continue
        number = positive_int(member.get("id"))
        if number is None:
            roster.unlinked += 1
            continue
        fid = str(number)
        if fid in roster.names:
            continue
        level = positive_int(member.get("town_hall_level"))
        name = str(member.get("name") or "").strip() or None
        roster.names[fid] = name
        roster.profiles.append(
            {
                "player_id": fid,
                "player_name": name,
                # The member is in this kingdom's alliance now, whatever was stored before a transfer.
                "kingdom": str(kid),
                "castle_level": str(level) if level is not None else None,
            }
        )
    return roster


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
                f"Waiting for the members' Governor IDs: {done} of {total} so far. This can take five minutes…",
                f"Чекаю на ID правителів учасників: уже є {done} з {total}. Це може зайняти п'ять хвилин…",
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
    tag: str | None = None
    roster: AllianceRoster = field(default_factory=AllianceRoster)
    outcome: RegistrationOutcome = field(default_factory=RegistrationOutcome)
    catching_up: bool = False
    # The data service's own words when the roster could not be fetched.
    error_message: str | None = None


class GiftAlliancesMixin:
    """The alliance directory for autocomplete and the alliance import."""

    ALLIANCE_CACHE_TTL_SECONDS = 10 * 60
    # A kingdom whose list was not read is left alone this long: every key typed asks for it.
    ALLIANCE_RETRY_SECONDS = 30.0
    ALLIANCE_AUTOCOMPLETE_WAIT_SECONDS = 2.4
    ALLIANCE_AUTOCOMPLETE_MAX_CHOICES = 15
    ALLIANCE_KID_PREWARM_DEBOUNCE_SECONDS = 0.35
    ALLIANCE_CHOICE_NAME_MAX_LENGTH = 100
    # The members of an alliance the API never read get their Governor IDs over some minutes.
    # It is read again this often and this long, well within the ten minutes of the site's job
    # and the fifteen Discord gives a private reply.
    ALLIANCE_IDS_RETRY_SECONDS = 20.0
    ALLIANCE_IDS_WAIT_SECONDS = 5 * 60.0

    def _game_data_on(self) -> bool:
        """Whether this bot has a game data service with a token."""
        return bool(getattr(self._kingshot_data_service, "configured", False))

    @staticmethod
    def _directory_rows(alliances: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The service's rows as the menus use them: the ID as text, the name on one line."""
        rows = []
        for alliance in alliances:
            name = "".join(
                " " if unicodedata.category(character) == "Cc" else character for character in alliance.get("name") or ""
            )
            rows.append({**alliance, "aid": str(alliance["aid"]), "name": " ".join(name.split()) or None})
        return rows

    @staticmethod
    def _named(alliances: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The alliances a list offers: those with a tag or a name.

        The rest were never read by the API and would be bare numbers; they are found by alliance
        ID. In a kingdom where nobody was read yet the numbers are all there is to choose from.
        """
        return [alliance for alliance in alliances if alliance.get("abbr") or alliance.get("name")] or alliances

    def _get_cached_alliances(self, kid: int) -> tuple[list[dict[str, Any]] | None, bool]:
        """A kingdom's alliances as last read (None: never), and whether that is recent."""
        cached = self._alliance_cache.get(kid)
        if cached is None:
            return None, False
        cached_at, alliances = cached
        return alliances, time.monotonic() - cached_at < self.ALLIANCE_CACHE_TTL_SECONDS

    def _cancel_alliance_prewarm(self, user_id: int) -> None:
        """Cancel a user's pending debounce before it starts an API lookup."""
        pending = self._alliance_prewarm_tasks.pop(user_id, None)
        if pending is not None and not pending[1].done():
            pending[1].cancel()

    def _schedule_alliance_prewarm(self, user_id: int, kid: int) -> None:
        """Debounce KID typing and warm only the user's latest kingdom."""
        cached, is_fresh = self._get_cached_alliances(kid)
        if cached is not None:
            if not is_fresh:
                self._start_alliance_refresh(kid)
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
            if not self._get_cached_alliances(kid)[1]:
                self._start_alliance_refresh(kid)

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

    def _start_alliance_refresh(self, kid: int) -> asyncio.Task[list[dict[str, Any]] | None]:
        """The one read of a kingdom's alliances: the running one, or the last while a failure rests."""
        last = self._alliance_refresh_tasks.get(kid)
        if last is not None and (not last.done() or time.monotonic() < self._alliance_retry_at.get(kid, 0.0)):
            return last
        task = asyncio.create_task(self._refresh_alliance_cache(kid), name=f"alliances-{kid}")
        self._alliance_refresh_tasks[kid] = task
        return task

    async def _refresh_alliance_cache(self, kid: int) -> list[dict[str, Any]] | None:
        """Read and keep a kingdom's alliances. ``[]``: it has none; None: they could not be read."""
        try:
            alliances = await self._read_alliances(kid)
        except Exception:
            logger.error("Error reading the alliances of kingdom %s", kid, exc_info=True)
            alliances = None
        if alliances:
            self._alliance_cache[kid] = (time.monotonic(), alliances)
            self._alliance_retry_at.pop(kid, None)
            logger.info("Cached %s alliances of kingdom %s", len(alliances), kid)
        else:
            self._alliance_retry_at[kid] = time.monotonic() + self.ALLIANCE_RETRY_SECONDS
        return alliances

    async def _read_alliances(self, kid: int) -> list[dict[str, Any]] | None:
        if not self._game_data_on():
            return None
        result = await self._kingshot_data_service.get_ranked_alliances(kid)
        if result["success"]:
            return self._directory_rows(result["data"]["alliances"])
        logger.warning(
            "Could not read the alliances of kingdom %s: %s %s", kid, result["error_code"], result["error_message"]
        )
        # Only a 404 says that there is no such kingdom.
        return [] if result["status_code"] == 404 else None

    async def _get_alliances_for_autocomplete(self, kid: int) -> list[dict[str, Any]] | None:
        """The alliances within Discord's time for an answer; None when they are not known yet."""
        cached, is_fresh = self._get_cached_alliances(kid)
        if is_fresh:
            return cached
        refresh = self._start_alliance_refresh(kid)
        if cached is not None:
            return cached
        try:
            return await asyncio.wait_for(asyncio.shield(refresh), timeout=self.ALLIANCE_AUTOCOMPLETE_WAIT_SECONDS)
        except TimeoutError:
            logger.warning(
                "Alliance autocomplete timed out for kingdom %s after %.2fs (lookup continues=%s)",
                kid,
                self.ALLIANCE_AUTOCOMPLETE_WAIT_SECONDS,
                not refresh.done(),
            )
            # The read can end between its timeout and this line.
            return self._get_cached_alliances(kid)[0]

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
        if alliances is None:
            # An empty list would read as "this kingdom has no alliances".
            return [
                app_commands.Choice(
                    name=tr(
                        locale,
                        "The alliances are still loading, type again in a few seconds",
                        "Альянси ще завантажуються, введіть знову за кілька секунд",
                    )
                    if self._alliance_lookup_in_flight(normalized_kid)
                    else tr(
                        locale,
                        "The alliances could not be loaded, try again in a minute",
                        "Не вдалося завантажити альянси, спробуйте за хвилину",
                    ),
                    value=ALLIANCE_LOADING_VALUE,
                )
            ]
        typed = str(current or "").strip()
        needle = typed.casefold()
        if needle:
            alliances = [
                alliance
                for alliance in alliances
                if needle in (alliance.get("abbr") or "").casefold()
                or needle in alliance["aid"]
                or needle in (alliance.get("name") or "").casefold()
            ]
            # KOR, kor and Kor are three alliances: the tag exactly as typed comes first.
            alliances.sort(key=lambda alliance: alliance.get("abbr") != typed)
        else:
            alliances = self._named(alliances)

        return [
            app_commands.Choice(
                name=self._format_alliance_choice_name(alliance),
                value=alliance["aid"],
            )
            for alliance in alliances[: self.ALLIANCE_AUTOCOMPLETE_MAX_CHOICES]
        ]

    def _alliance_lookup_in_flight(self, kid: int) -> bool:
        task = self._alliance_refresh_tasks.get(kid)
        return task is not None and not task.done()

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
        """The alliance with this ID or tag; None when there is none, or more than one with the tag.

        Tags are case-sensitive, and the exact one is needed: KOR may be the only one in the list
        because "kor" is weaker than the first hundred, or has not been read yet.
        """
        value = selection.strip()
        # Three characters are always a typed tag (tags such as "777" are digits too);
        # alliance IDs from the autocomplete list are much longer.
        if len(value) != 3:
            matches = [alliance for alliance in alliances if alliance["aid"] == value]
        else:
            matches = [alliance for alliance in alliances if alliance.get("abbr") == value]
        return matches[0] if len(matches) == 1 else None

    # ----------------------------------------------------------- /giftadmin import

    async def look_up_alliances(self, kid: Any, selection: str | None = None) -> AllianceLookup:
        """The alliances of a kingdom, and with ``selection`` the one it names.

        ``selection`` is an alliance ID or an exact 3-character tag. Used by
        ``/giftadmin import``, by the menu of alliance notices in ``/settings`` and by the web
        site, which first shows the list (``selection`` None) and then imports one of it.
        """
        if isinstance(kid, bool) or not isinstance(kid, int) or kid <= 0:
            return AllianceLookup(ALLIANCES_INVALID_KINGDOM)
        if not self._game_data_on():
            return AllianceLookup(ALLIANCES_NOT_CONFIGURED)
        if selection is not None and selection in (ALLIANCE_LOADING_VALUE, f"loading:{kid}"):
            return AllianceLookup(ALLIANCES_LOADING)

        alliances, is_fresh = self._get_cached_alliances(kid)
        refresh = None if is_fresh else self._start_alliance_refresh(kid)
        if alliances is None:
            # Shielded: others wait for the same read, and this caller may give up earlier.
            alliances = await asyncio.shield(refresh)
            refresh = None
            if not alliances:
                return AllianceLookup(ALLIANCES_UNAVAILABLE if alliances is None else ALLIANCES_NONE)

        if selection is None:
            return AllianceLookup(ALLIANCES_FOUND, list(self._named(alliances)))

        selected = self._find_alliance_selection(alliances, selection)
        if selected is None and refresh is not None and (refreshed := await asyncio.shield(refresh)):
            # It may have been founded, renamed or read for the first time since.
            alliances = refreshed
            selected = self._find_alliance_selection(alliances, selection)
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
            await answer_no_kingdom(
                interaction,
                command="giftadmin import",
                rerun=lambda again, kingdom: self._handle_add_alliance_choice_slash(again, kingdom, alliance),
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
                EmbedColors.WARNING,
            ),
            ALLIANCES_NOT_CONFIGURED: self._import_off(loc),
            ALLIANCES_LOADING: (
                tr(loc, "The alliances are still loading", "Альянси ще завантажуються"),
                tr(
                    loc,
                    f"The alliances of kingdom {kid} were not ready yet. Run {mention('giftadmin import')} again in a "
                    "few seconds.",
                    f"Альянси королівства {kid} ще не завантажилися. Запустіть {mention('giftadmin import')} знову "
                    "за кілька секунд.",
                ),
                EmbedColors.WARNING,
            ),
            ALLIANCES_NONE: (
                tr(loc, "No alliances found", "Альянсів не знайдено"),
                tr(
                    loc,
                    f"There are no alliances in kingdom {kid}. Check the number.",
                    f"У королівстві {kid} немає альянсів. Перевірте номер.",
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
                    f"Choose an alliance of kingdom {kid} from the suggestions, or type its exact tag: `KOR` and "
                    "`kor` are different alliances. An alliance ID works too.",
                    f"Оберіть альянс королівства {kid} у підказках або введіть його точний тег: `KOR` і `kor` "
                    "є різними альянсами. Можна ввести й ID альянсу.",
                ),
                EmbedColors.WARNING,
            ),
            ALLIANCE_WITHOUT_ID: (
                tr(loc, "This alliance cannot be imported", "Цей альянс не можна імпортувати"),
                tr(
                    loc,
                    "The game gave no ID for it. Choose another alliance.",
                    "Гра не дала його ID. Оберіть інший альянс.",
                ),
                EmbedColors.WARNING,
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
        member list), ``ids`` (waiting until ``total`` members have a Governor ID),
        ``saving``.

        An alliance the API never read answers with members without IDs, which arrive over the
        next minutes. Those with an ID are saved at once, and it is read again for the rest until
        everyone has one or the time is up. How long nothing changed says nothing: the IDs can
        stand still for minutes and then all come at once.
        """
        if not self._game_data_on():
            return AllianceImport(IMPORT_NOT_CONFIGURED)

        async def tell(step: str, done: int = 0, total: int = 0) -> None:
            if progress is not None:
                await progress(step, done, total)

        await tell("roster")
        alliance = await self._fetch_alliance(aid, kid)
        if isinstance(alliance, AllianceImport):
            return alliance
        roster = read_roster(alliance["members"], kid)
        outcome, saved, catching_up = RegistrationOutcome(), set(), False

        async def save() -> None:
            """Put the members nobody was told about yet on the list, and start their codes."""
            nonlocal catching_up
            profiles = [profile for profile in roster.profiles if profile["player_id"] not in saved]
            if not profiles:
                return
            part = await self._player_registry_service.register_players(
                profiles, added_by_user_id=user_id, added_in_guild_id=guild_id, enable_existing=True
            )
            saved.update(profile["player_id"] for profile in profiles)
            outcome.add(part)
            if part.added or part.reenabled:
                catching_up = await self._catch_up_new_accounts() > 0 or catching_up

        deadline = time.monotonic() + self.ALLIANCE_IDS_WAIT_SECONDS
        while roster.unlinked and time.monotonic() + self.ALLIANCE_IDS_RETRY_SECONDS <= deadline:
            await tell("ids", len(roster.profiles), len(roster.profiles) + roster.unlinked)
            # A restart during the wait then costs only those who have no ID yet.
            await save()
            await asyncio.sleep(self.ALLIANCE_IDS_RETRY_SECONDS)
            again = await self._fetch_alliance(aid, kid)
            # After a failed read the one before stands, and the next may work again.
            if not isinstance(again, AllianceImport):
                names = roster.names
                alliance, roster = again, read_roster(again["members"], kid)
                # Someone saved earlier may have left the alliance since.
                roster.names = {**names, **roster.names}

        await tell("saving", len(roster.profiles), len(roster.profiles))
        await save()
        tag = str(alliance.get("abbr") or "").strip() or None
        name = str(alliance.get("name") or "").strip() or tag or alliance_label or f"Alliance {aid}"
        return AllianceImport(IMPORT_DONE, name=name, tag=tag, roster=roster, outcome=outcome, catching_up=catching_up)

    async def _fetch_alliance(self, aid: str, kid: int) -> dict[str, Any] | AllianceImport:
        """The alliance with its members as they are known now, or why there are none."""
        # Always with the kingdom: alliance IDs repeat across kingdoms.
        result = await self._kingshot_data_service.get_alliance(aid, kid)
        if not result["success"]:
            if result.get("status_code") == 404:
                return AllianceImport(IMPORT_NO_MEMBERS)
            reason = f"{result.get('error_code')} {result.get('error_message')}"
            return AllianceImport(IMPORT_FETCH_FAILED, error_message=reason)
        alliance = result.get("data")
        if not isinstance(alliance, dict):
            return AllianceImport(IMPORT_FETCH_FAILED, error_message="The answer is not an alliance.")
        # A kingdom of 0 is one that was not collected, not another one.
        if str(alliance.get("id")) != str(aid) or positive_int(alliance.get("kingdom")) not in (None, kid):
            return AllianceImport(IMPORT_WRONG_ALLIANCE)
        # An alliance has at least its leader: an empty list is one the API has not read yet
        # (its ``updated_at`` is then in the year 1).
        if not isinstance(alliance.get("members"), list) or not alliance["members"]:
            return AllianceImport(IMPORT_NO_MEMBERS)
        return alliance

    async def _handle_add_alliance_slash(
        self,
        interaction: discord.Interaction,
        aid: str,
        kid: int,
        *,
        defer_response: bool = True,
        alliance_label: str | None = None,
    ):
        """Import the alliance's members with a Governor ID into the gift-code list (managers).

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
                tr(
                    loc,
                    f"Run {mention('giftadmin import')} in a server.",
                    f"Запустіть {mention('giftadmin import')} на сервері.",
                ),
                EmbedColors.WARNING,
            )
            return
        if not aid or kid <= 0:
            await refuse(
                tr(loc, "Alliance or kingdom missing", "Бракує альянсу чи королівства"),
                tr(loc, "Choose an alliance and its kingdom.", "Оберіть альянс і його королівство."),
                EmbedColors.WARNING,
            )
            return
        if not self._game_data_on():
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
                        "The game data came for a different alliance. ",
                        "Надійшли дані іншого альянсу. ",
                    )
                    + again,
                )
            elif done.status == IMPORT_NO_MEMBERS:
                await refuse(
                    tr(loc, "No members found", "Учасників не знайдено"),
                    tr(
                        loc,
                        "There is no member list of this alliance yet. Try again in a few minutes.",
                        "Списку учасників цього альянсу ще немає. Спробуйте ще раз за кілька хвилин.",
                    ),
                    EmbedColors.WARNING,
                )
            else:
                roster = done.roster
                logger.info(
                    "Imported alliance %s in kingdom %s for guild %s: %s added, %s already listed, %s without a "
                    "Governor ID",
                    aid,
                    kid,
                    guild_id,
                    len(done.outcome.added),
                    len(done.outcome.already_registered),
                    roster.unlinked,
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
                    view=site_view(tr(loc, "All accounts", "Усі акаунти"), f"/s/{guild_id}/players"),
                )
                if done.outcome.added:
                    await self._announce_import(interaction, len(done.outcome.added), done.name)

        except Exception as e:
            logger.error("Error adding alliance %s in kingdom %s: %s", aid, kid, e, exc_info=True)
            await refuse(
                tr(loc, "Could not import the alliance", "Не вдалося імпортувати альянс"),
                again,
            )

    @staticmethod
    def _import_off(locale) -> tuple[str, str, discord.Color]:
        """Title, text and color of the refusal on a bot without the game-data service."""
        return (
            tr(locale, "The alliance list is not available", "Список альянсів недоступний"),
            tr(
                locale,
                f"The bot owners have not set it up. You can still add Governor IDs with **Add my ID** in {mention('gift')}.",
                "Власники бота його не налаштували. ID правителя можна додати кнопкою **Додати свій ID** у "
                f"{mention('gift')}.",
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
        elif not roster.profiles and roster.unlinked:
            title = tr(locale, "No Governor IDs yet", "ID правителів ще немає")
            color = EmbedColors.WARNING
            description += tr(
                locale,
                " Its members' Governor IDs are not known yet, and gift codes need them.",
                " ID правителів його учасників ще невідомі, а без них коди не активувати.",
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
                tr(locale, "Already added in this server", "Уже додано на цьому сервері"),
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
                tr(locale, "Already added somewhere else", "Уже додано деінде"),
                len(elsewhere),
                tr(
                    locale,
                    "They get gift codes if they are switched on there.",
                    "Вони отримують коди, якщо їх там увімкнено.",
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
                    f"{mention('giftadmin roster')}, then import again.",
                    f"На сервері може бути {server_limit} акаунтів, доданих учасниками. Вилучіть зайві в "
                    f"{mention('giftadmin roster')} та імпортуйте знову.",
                ),
            )
        if roster.unlinked:
            add_group(
                tr(locale, "No Governor ID yet", "Ще без ID правителя"),
                roster.unlinked,
                tr(
                    locale,
                    "Import the alliance again in a few minutes to add them.",
                    "Щоб додати їх, імпортуйте альянс ще раз за кілька хвилин.",
                ),
            )
        return embed

    @staticmethod
    async def _announce_import(interaction: discord.Interaction, added: int, name: str) -> None:
        """A public note, so that the imported players know they get codes; without names and IDs."""
        safe_name = discord.utils.escape_markdown(str(name))[:100]
        gets = "gets" if added == 1 else "get"
        try:
            await interaction.followup.send(
                content=(
                    f"**{plural(added, 'player')} of {safe_name}** now {gets} every gift code by themselves. "
                    "The rewards come to the in-game mail."
                ),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            logger.debug("Could not post the import note", exc_info=True)
