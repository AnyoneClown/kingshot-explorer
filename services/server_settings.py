"""Changing a server's settings: one set of rules for ``/settings`` in Discord and the web site.

``/settings`` changes one thing per click and the site sends a form, but what a value may
be, who may change the manager role and what follows a change (the kingdom is checked
against the event calendar, today's calendar is posted once the daily post is complete, the
gift-code panel moves to the new gift-code channel) is decided here for both, and for the
setup form a new server starts with.

A channel setting is on while it names a channel and off while it names none.

``plan_settings_change`` is pure: it needs only what is known about the server (its text
channels, its roles), so the site can run it on the rows the bot wrote and the bot can run
it again on what Discord says now. ``apply_settings_change`` does the rest and needs the
bot: it talks to the calendar and saves through ``GuildConfigurationService``, which
refreshes the bot's in-memory copy of the settings and tells its listeners.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from collections.abc import Awaitable, Callable, Iterable

from services.guild_configuration_service import (
    DEFAULT_TIME_ZONE,
    GuildSettings,
    canonical_time_zone,
    format_channel_ids,
    parse_channel_ids,
)
from services.kingshot_calendar_service import MAX_KINGDOM_NUMBER, CalendarError, KingdomNotTrackedError
from services.server_roles import is_server_manager
from services.translation_languages import (
    MAX_SERVER_LANGUAGES,
    language_by_code,
    languages_from_setting,
    setting_from_codes,
)

logger = logging.getLogger(__name__)

# Kinds of channel (``discord.ChannelType`` names) a setting may point at.
TEXT_CHANNEL_KINDS = frozenset({"text", "news"})
# One Discord menu picks at most this many.
MAX_SKIP_CHANNELS = 25

# What a change may name. ``kingdom`` and ``ai_replies`` are stored as ``kingdom_id`` and
# ``use_random_replies``.
SETTING_NAMES = frozenset(
    {
        "kingdom",
        "gift_code_channel_id",
        "calendar_channel_id",
        "update_news_channel_id",
        "update_news_enabled",
        "alliance_notice_aid",
        "alliance_notice_channel_id",
        "kvk_post_channel_id",
        "translation_languages",
        "translation_skip_channel_ids",
        "time_zone",
        "manager_role_id",
        "ai_replies",
    }
)

# The same names as the web site writes them (``api/schemas.py``: ``SettingsValues``).
SETTING_FIELDS = {
    "kingdom": "kingdom",
    "gift_code_channel_id": "giftCodeChannelId",
    "calendar_channel_id": "calendarChannelId",
    "update_news_channel_id": "updateNewsChannelId",
    "update_news_enabled": "updateNewsEnabled",
    "alliance_notice_aid": "allianceNoticeAid",
    "alliance_notice_channel_id": "allianceNoticeChannelId",
    "kvk_post_channel_id": "kvkPostChannelId",
    "translation_languages": "translationLanguages",
    "translation_skip_channel_ids": "translationSkipChannelIds",
    "time_zone": "timeZone",
    "manager_role_id": "managerRoleId",
    "ai_replies": "aiReplies",
}

MANAGER_ROLE_DENIED = "Only members with Manage Server can change the bot manager role."
ROLE_NOT_ASSIGNABLE = "Pick a regular role (not @everyone or a bot/integration role)."
ALLIANCE_UNKNOWN = "Pick an alliance from the list of this server's kingdom."
ALLIANCES_UNAVAILABLE = "The kingdom's alliances could not be loaded, so the choice was not checked. Try again in a minute."
PANEL_NOT_POSTED = "The gift-code panel could not be posted in its channel. Post it from /settings in Discord."
PANEL_NOT_PINNED = "Pin the gift-code panel in its channel so that members can always find it."
ALLIANCE_NOTICE_OFF = (
    "Alliance notices are off: the alliance was in the old kingdom. Pick one of the new kingdom."
)


@dataclass(frozen=True)
class Problem:
    """Why one requested value was not accepted."""

    field: str
    code: str
    message: str


@dataclass(frozen=True)
class ServerFacts:
    """What a change is checked against: the server's own channels and roles."""

    # Channels a setting may point at (text and announcement channels).
    text_channel_ids: frozenset[int]
    # Every role of the server but @everyone; True for one a manager can be given
    # (not owned by a bot or an integration).
    roles: dict[int, bool]
    # Whether whoever asks has Manage Server itself (or is a bot operator).
    may_change_manager_role: bool


@dataclass
class SettingsPlan:
    """A checked change: what to save, or why not."""

    # Column values for ``GuildConfigurationService.update_for_guild``.
    changes: dict[str, Any] = field(default_factory=dict)
    problems: list[Problem] = field(default_factory=list)
    # A new kingdom, to be checked against the event calendar before saving.
    kingdom_to_check: int | None = None
    # The daily calendar's kingdom or channel changed: post today's calendar afterwards.
    post_calendar: bool = False
    # (kingdom, alliance) picked for its notices: looked up in the game's list before
    # saving, which also gives its name.
    alliance_to_check: tuple[int, int] | None = None
    # The new kingdom took the chosen alliance away, and no other one was picked.
    alliance_dropped: bool = False


@dataclass
class SettingsOutcome:
    saved: bool
    settings: GuildSettings | None = None
    problems: list[Problem] = field(default_factory=list)
    # (code, sentence) pairs: things that are saved but need a look.
    warnings: list[tuple[str, str]] = field(default_factory=list)
    # None: the calendar was not due to be posted. Otherwise whether it was, and what
    # the calendar said about it.
    calendar_posted: bool | None = None
    calendar_message: str | None = None
    # None: the gift-code channel did not change, or was cleared. Otherwise whether the
    # gift-code panel is in the new one.
    panel_posted: bool | None = None
    # Names of the settings that changed (as in ``SETTING_NAMES``).
    changed: list[str] = field(default_factory=list)


def settings_values(settings: Any) -> dict[str, Any]:
    """A server's settings as the web site shows them (``api/schemas.py``: ``SettingsValues``).

    Ids are strings: they do not fit a JavaScript number.
    """

    def text(value: Any) -> str | None:
        return None if value is None else str(value)

    return {
        "kingdom": getattr(settings, "kingdom_id", None),
        "giftCodeChannelId": text(getattr(settings, "gift_code_channel_id", None)),
        "calendarChannelId": text(getattr(settings, "calendar_channel_id", None)),
        "updateNewsChannelId": text(getattr(settings, "update_news_channel_id", None)),
        "updateNewsEnabled": bool(getattr(settings, "update_news_enabled", True)),
        "allianceNoticeAid": text(getattr(settings, "alliance_notice_aid", None)),
        # Read only: "[TAG] Name" as it was when the alliance was picked.
        "allianceNoticeName": getattr(settings, "alliance_notice_name", None),
        "allianceNoticeChannelId": text(getattr(settings, "alliance_notice_channel_id", None)),
        "kvkPostChannelId": text(getattr(settings, "kvk_post_channel_id", None)),
        "translationLanguages": [
            language.code for language in languages_from_setting(getattr(settings, "translation_languages", None))
        ],
        "translationSkipChannelIds": [
            str(channel_id)
            for channel_id in sorted(parse_channel_ids(getattr(settings, "translation_skip_channel_ids", None)))
        ],
        "timeZone": canonical_time_zone(getattr(settings, "time_zone", None)) or DEFAULT_TIME_ZONE,
        "managerRoleId": text(getattr(settings, "manager_role_id", None)),
        "aiReplies": bool(getattr(settings, "use_random_replies", False)),
    }


def server_facts(guild: Any, *, may_change_manager_role: bool) -> ServerFacts:
    """A server as Discord shows it now: what a settings change is checked against."""
    return ServerFacts(
        text_channel_ids=frozenset(
            int(channel.id)
            for channel in getattr(guild, "channels", None) or ()
            if getattr(getattr(channel, "type", None), "name", None) in TEXT_CHANNEL_KINDS
        ),
        roles={
            int(role.id): role_is_assignable(role)
            for role in getattr(guild, "roles", None) or ()
            if not getattr(role, "is_default", lambda: False)()
        },
        may_change_manager_role=may_change_manager_role,
    )


def is_set_up(settings: Any) -> bool:
    """Whether the bot does something here by itself: it knows the kingdom and has a channel."""
    return bool(
        getattr(settings, "kingdom_id", None)
        and (getattr(settings, "gift_code_channel_id", None) or getattr(settings, "calendar_channel_id", None))
    )


def parse_kingdom(raw: Any) -> int | None:
    """The kingdom number in what a manager typed or a page sent, or None."""
    if isinstance(raw, bool):
        return None
    text = str(raw if raw is not None else "").strip().lstrip("#")
    if not (text.isascii() and text.isdecimal()) or not 1 <= int(text) <= MAX_KINGDOM_NUMBER:
        return None
    return int(text)


def may_change_manager_role(member: Any, *, is_operator: bool) -> bool:
    """Holders of the manager role must not be able to hand it to another role: only
    members with Manage Server or Administrator, and bot operators, choose it."""
    return is_operator or is_server_manager(member, None)


def role_is_assignable(role: Any) -> bool:
    """Whether a role can be the manager role: not @everyone, not a bot's or an integration's."""
    return not (getattr(role, "is_default", lambda: False)() or getattr(role, "managed", False))


def update_news_channel_changes(channel_id: int | None) -> dict[str, Any]:
    """Picking a channel for the bot news switches them on, clearing it switches them off.

    A server that never chose has them on without a channel of its own; the menus show the
    one they go to (``handlers.update_news_handler.news_channel``).
    """
    return {"update_news_channel_id": channel_id, "update_news_enabled": bool(channel_id)}


def kingdom_changes(kingdom: int, current: Any) -> dict[str, Any]:
    """What saving a server's kingdom changes. The daily calendar is due again; the alliance
    whose notices are posted belongs to the old kingdom, so a new one has to be picked."""
    changes: dict[str, Any] = {"kingdom_id": kingdom, "calendar_last_posted_on": None}
    if kingdom != getattr(current, "kingdom_id", None) and getattr(current, "alliance_notice_aid", None):
        changes.update(alliance_notice_changes(None, None))
    return changes


def alliance_notice_changes(aid: int | None, name: str | None) -> dict[str, Any]:
    """Picking the alliance whose notices are posted (None: no alliance, nothing is posted)."""
    return {"alliance_notice_aid": aid, "alliance_notice_name": name, "alliance_notice_last": None}


def alliance_notice_channel_changes(channel_id: int | None) -> dict[str, Any]:
    """The current notice is due in a new channel at once: it shows that it works."""
    return {"alliance_notice_channel_id": channel_id, "alliance_notice_last": None}


def kvk_post_channel_changes(channel_id: int | None) -> dict[str, Any]:
    """During a KvK its latest news is due in a new channel at once, for the same reason."""
    return {"kvk_post_channel_id": channel_id, "kvk_post_last": None}


def _channel(plan: SettingsPlan, name: str, value: Any, facts: ServerFacts) -> tuple[bool, int | None]:
    """(acceptable, channel id) for a channel setting; a problem is noted when it is not."""
    if value is None:
        return True, None
    if isinstance(value, bool) or not isinstance(value, int) or value not in facts.text_channel_ids:
        plan.problems.append(Problem(name, "unknown_channel", "Pick a text channel of this server."))
        return False, None
    return True, value


def plan_settings_change(requested: dict[str, Any], *, current: GuildSettings, facts: ServerFacts) -> SettingsPlan:
    """Check a requested change against the server and the settings it has now.

    ``requested`` holds only the settings to change, by the names in ``SETTING_NAMES``. A
    value equal to the stored one is not a change: a page may send its whole form, and
    the calendar must not be posted again because the kingdom was sent unchanged.
    """
    unknown = set(requested) - SETTING_NAMES
    if unknown:
        raise ValueError(f"Unknown settings: {', '.join(sorted(unknown))}")
    plan = SettingsPlan()

    kingdom = current.kingdom_id
    # A server without a kingdom whose form sends none asks for nothing. A kingdom, once
    # set, can be changed but not taken away, as in /settings.
    if "kingdom" in requested and not (requested["kingdom"] is None and current.kingdom_id is None):
        parsed = parse_kingdom(requested["kingdom"])
        if parsed is None:
            plan.problems.append(Problem("kingdom", "invalid_kingdom", "Enter the kingdom number, for example 795."))
        elif parsed != current.kingdom_id:
            kingdom = parsed
            plan.changes.update(kingdom_changes(parsed, current))
            plan.kingdom_to_check = parsed
            plan.post_calendar = True
            plan.alliance_dropped = "alliance_notice_aid" in plan.changes

    if "gift_code_channel_id" in requested:
        accepted, channel_id = _channel(plan, "gift_code_channel_id", requested["gift_code_channel_id"], facts)
        if accepted and channel_id != current.gift_code_channel_id:
            plan.changes["gift_code_channel_id"] = channel_id

    if "calendar_channel_id" in requested:
        accepted, channel_id = _channel(plan, "calendar_channel_id", requested["calendar_channel_id"], facts)
        if accepted and channel_id != current.calendar_channel_id:
            if channel_id is None:
                plan.changes["calendar_channel_id"] = None
            elif not kingdom:
                # The daily post needs a kingdom: /settings asks for both together.
                plan.problems.append(
                    Problem(
                        "calendar_channel_id",
                        "kingdom_required",
                        "Set the server's kingdom too: the daily calendar is posted for it.",
                    )
                )
            else:
                plan.changes.update(calendar_channel_id=channel_id, calendar_last_posted_on=None)
                plan.post_calendar = True

    if "update_news_channel_id" in requested:
        accepted, channel_id = _channel(plan, "update_news_channel_id", requested["update_news_channel_id"], facts)
        if accepted and channel_id != current.update_news_channel_id:
            plan.changes.update(update_news_channel_changes(channel_id))
    if "update_news_enabled" in requested:
        # Said outright, it wins over what the channel says.
        plan.changes["update_news_enabled"] = requested["update_news_enabled"] is True
    if plan.changes.get("update_news_enabled") == current.update_news_enabled:
        del plan.changes["update_news_enabled"]

    # The alliance that is stored, sent again with a new kingdom, is no choice: it goes with the old one.
    if "alliance_notice_aid" in requested and requested["alliance_notice_aid"] != current.alliance_notice_aid:
        aid = requested["alliance_notice_aid"]
        plan.alliance_dropped = False
        if aid is None:
            plan.changes.update(alliance_notice_changes(None, None))
        elif isinstance(aid, bool) or not isinstance(aid, int) or aid <= 0:
            plan.problems.append(Problem("alliance_notice_aid", "unknown_alliance", ALLIANCE_UNKNOWN))
        elif not kingdom:
            plan.problems.append(
                Problem("alliance_notice_aid", "kingdom_required", "Set the server's kingdom first, then pick its alliance.")
            )
        else:
            plan.changes.update(alliance_notice_changes(aid, None))
            plan.alliance_to_check = (kingdom, aid)
    if "alliance_notice_channel_id" in requested:
        accepted, channel_id = _channel(
            plan, "alliance_notice_channel_id", requested["alliance_notice_channel_id"], facts
        )
        if accepted and channel_id != current.alliance_notice_channel_id:
            plan.changes.update(alliance_notice_channel_changes(channel_id))
    if "kvk_post_channel_id" in requested:
        accepted, channel_id = _channel(plan, "kvk_post_channel_id", requested["kvk_post_channel_id"], facts)
        if accepted and channel_id != current.kvk_post_channel_id:
            plan.changes.update(kvk_post_channel_changes(channel_id))

    if "translation_languages" in requested:
        codes = _codes(requested["translation_languages"])
        unknown_codes = [code for code in codes if language_by_code(code) is None]
        if unknown_codes:
            plan.problems.append(
                Problem("translation_languages", "unknown_language", "Pick languages from the list.")
            )
        elif len({language_by_code(code).code for code in codes}) > MAX_SERVER_LANGUAGES:
            plan.problems.append(
                Problem(
                    "translation_languages",
                    "too_many_languages",
                    f"Pick up to {MAX_SERVER_LANGUAGES} languages.",
                )
            )
        else:
            setting = setting_from_codes(codes)
            # A server that never chose (None) and "none" sent by a page are the same
            # picture on the form; only a real choice is written.
            if setting != setting_from_codes(_codes(current.translation_languages or "")):
                plan.changes["translation_languages"] = setting

    if "translation_skip_channel_ids" in requested:
        wanted = requested["translation_skip_channel_ids"]
        stored = parse_channel_ids(getattr(current, "translation_skip_channel_ids", None))
        # A stored channel that was deleted since may come back with the page's whole form.
        known = facts.text_channel_ids | stored
        if not isinstance(wanted, (list, tuple)) or any(
            isinstance(channel_id, bool) or channel_id not in known for channel_id in wanted
        ):
            plan.problems.append(
                Problem("translation_skip_channel_ids", "unknown_channel", "Pick text channels of this server.")
            )
        elif len(set(wanted)) > MAX_SKIP_CHANNELS:
            plan.problems.append(
                Problem("translation_skip_channel_ids", "too_many_channels", f"Pick up to {MAX_SKIP_CHANNELS} channels.")
            )
        elif set(wanted) != stored:
            plan.changes["translation_skip_channel_ids"] = format_channel_ids(wanted)

    if "time_zone" in requested:
        time_zone = canonical_time_zone(requested["time_zone"])
        if time_zone is None:
            plan.problems.append(
                Problem(
                    "time_zone",
                    "unknown_time_zone",
                    "Write a city, such as Kyiv or New York, or an offset, such as UTC+2.",
                )
            )
        elif time_zone != (canonical_time_zone(current.time_zone) or DEFAULT_TIME_ZONE):
            plan.changes["time_zone"] = time_zone

    if "manager_role_id" in requested and requested["manager_role_id"] != current.manager_role_id:
        role_id = requested["manager_role_id"]
        if not facts.may_change_manager_role:
            plan.problems.append(Problem("manager_role_id", "manager_role_denied", MANAGER_ROLE_DENIED))
        elif role_id is None:
            plan.changes["manager_role_id"] = None
        elif isinstance(role_id, bool) or not isinstance(role_id, int) or role_id not in facts.roles:
            plan.problems.append(Problem("manager_role_id", "unknown_role", "Pick a role of this server."))
        elif not facts.roles[role_id]:
            plan.problems.append(Problem("manager_role_id", "role_not_assignable", ROLE_NOT_ASSIGNABLE))
        else:
            plan.changes["manager_role_id"] = role_id

    if "ai_replies" in requested and (requested["ai_replies"] is True) != current.use_random_replies:
        plan.changes["use_random_replies"] = requested["ai_replies"] is True

    if plan.problems:
        # All or nothing: a form with one wrong field saves none of the others.
        plan.changes, plan.kingdom_to_check, plan.post_calendar = {}, None, False
        plan.alliance_to_check, plan.alliance_dropped = None, False
    return plan


def _codes(value: Any) -> list[str]:
    if isinstance(value, str):
        value = value.split(",")
    return [str(code).strip() for code in (value if isinstance(value, Iterable) else ()) if str(code).strip()]


# Stored column names by the names a change uses.
_COLUMN_NAMES = {"kingdom_id": "kingdom", "use_random_replies": "ai_replies"}


async def check_kingdom(calendar: Any, kingdom: int) -> tuple[bool, str | None]:
    """(the kingdom may be saved, a warning) after asking the event calendar about it.

    A kingdom the calendar does not know is refused. A calendar that does not answer
    refuses nothing: the kingdom is saved with a warning.
    """
    if calendar is None:
        return True, None
    try:
        await calendar.verify_kingdom(kingdom)
    except KingdomNotTrackedError:
        return False, None
    except CalendarError:
        return True, (
            f"kingshot.net is not answering, so kingdom {kingdom} could not be checked. It is saved anyway."
        )
    return True, None


async def post_calendar_now(calendar: Any, service: Any, guild_id: int) -> tuple[bool, str] | None:
    """Post today's calendar once the daily post is fully set up, as a visible check.

    None when there is nothing to post yet (no channel or no kingdom) or no calendar.
    """
    if calendar is None:
        return None
    try:
        settings = await service.get_or_create_for_guild(guild_id)
        if not getattr(settings, "calendar_channel_id", None) or not getattr(settings, "kingdom_id", None):
            return None
        return await calendar.post_now(guild_id)
    except Exception:
        logger.warning("Could not post the calendar for guild %s", guild_id, exc_info=True)
        return False, "Could not post the calendar right now. I will retry shortly."


async def apply_settings_change(
    guild_id: int,
    plan: SettingsPlan,
    *,
    service: Any,
    calendar: Any,
    find_alliance: Callable[[int, int], Awaitable[str | None]] | None = None,
    move_panel: Callable[[int | None], Awaitable[tuple[bool, bool]]] | None = None,
) -> SettingsOutcome:
    """Save a checked change and do what follows it. Runs in the bot.

    ``find_alliance(kingdom, aid)`` gives an alliance's name as managers see it, None when it
    is not in the kingdom's list; it raises ``LookupError`` when the list could not be read.
    ``move_panel(channel_id)`` posts the gift-code panel in the new gift-code channel, or takes
    it away when there is none, and says whether that worked and whether the panel is pinned
    (``handlers.gift_channel``).
    """
    if plan.problems:
        return SettingsOutcome(saved=False, problems=list(plan.problems))
    outcome = SettingsOutcome(saved=True)
    if plan.kingdom_to_check is not None:
        accepted, warning = await check_kingdom(calendar, plan.kingdom_to_check)
        if not accepted:
            return SettingsOutcome(
                saved=False,
                problems=[
                    Problem(
                        "kingdom",
                        "kingdom_not_tracked",
                        f"Kingdom {plan.kingdom_to_check} is not on the kingshot.net calendar. Check the number; "
                        "very new kingdoms appear there a little later.",
                    )
                ],
            )
        if warning:
            outcome.warnings.append(("kingdom_unchecked", warning))
    if plan.alliance_to_check is not None:
        try:
            if find_alliance is None:
                raise LookupError("no list of alliances")
            name = await find_alliance(*plan.alliance_to_check)
        except LookupError:
            refusal = Problem("alliance_notice_aid", "alliances_unavailable", ALLIANCES_UNAVAILABLE)
            return SettingsOutcome(saved=False, problems=[refusal])
        if name is None:
            refusal = Problem("alliance_notice_aid", "unknown_alliance", ALLIANCE_UNKNOWN)
            return SettingsOutcome(saved=False, problems=[refusal])
        plan.changes["alliance_notice_name"] = name
    if plan.changes:
        outcome.settings = await service.update_for_guild(guild_id, **plan.changes)
    else:
        outcome.settings = await service.get_or_create_for_guild(guild_id)
    outcome.changed = sorted({_COLUMN_NAMES.get(name, name) for name in plan.changes} & SETTING_NAMES)
    if plan.alliance_dropped:
        outcome.warnings.append(("alliance_notice_off", ALLIANCE_NOTICE_OFF))
    if "gift_code_channel_id" in plan.changes and move_panel is not None:
        channel_id = plan.changes["gift_code_channel_id"]
        try:
            posted, pinned = await move_panel(channel_id)
        except Exception:
            # The settings are saved: this may not look as if they were not.
            logger.warning("Could not move the gift-code panel of guild %s", guild_id, exc_info=True)
            posted, pinned = False, False
        if channel_id is not None:
            outcome.panel_posted = posted
            if not posted:
                outcome.warnings.append(("panel_not_posted", PANEL_NOT_POSTED))
            elif not pinned:
                outcome.warnings.append(("panel_not_pinned", PANEL_NOT_PINNED))
    if plan.post_calendar:
        posted = await post_calendar_now(calendar, service, guild_id)
        if posted is not None:
            outcome.calendar_posted, outcome.calendar_message = posted
    return outcome
