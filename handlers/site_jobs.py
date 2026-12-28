"""The work the web site hands to the bot (``services/site_jobs.py``).

These are the kinds that need Discord's gateway (a member's roles, their permissions in a
channel, the server's live channels), so the bot takes them from Redis. What reaches the
gift-code runs goes on to the worker (``handlers/gift_runs.py``): ``codes.catch_up`` is
queued for it directly, and the bot asks it for a re-run after checking the manager.

Each function here is one job kind. It runs the same service code as the slash command or
button that does the same thing in Discord, and checks the visitor again against the live
server: the site decided from what the bot wrote down a moment ago, the bot decides from
what Discord says now.

What a job returns is shown on the page that asked, so it says nothing about another
server: an account listed elsewhere is only "already on another list". The shapes are in
``api/schemas.py`` (``AddPlayersResult``, ``SettingsResult``, ``ReminderResult``,
``ReminderCancelled``, ``AllianceList``, ``AllianceImportResult``, ``RerunResult``).
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta, UTC
from typing import Any
from zoneinfo import ZoneInfo

import discord

from handlers import gift_alliances as alliances
from handlers.gift_channel import Panel, move_panel
from handlers.gift_members import RERUN_QUEUED, RERUN_TOO_SOON, RERUN_UNKNOWN
from handlers.settings_texts import allowed
from handlers.setup_prompts import missing_permissions
from services.alliances import alliance_label
from services.guild_configuration_service import DEFAULT_TIME_ZONE, canonical_time_zone
from services.player_enrollment_service import Enrollment, add_players_by_id
from services.public_signup import PublicSignupRules
from services.reminder_rules import (
    EVERYONE_NAMES,
    NO_PING,
    ReminderProblem,
    author_targets,
    bot_permission_problems,
    check_reminder,
    find_role,
    ping_labels,
    role_target,
    split_when,
)
from services.server_settings import (
    SETTING_FIELDS,
    SettingsOutcome,
    apply_settings_change,
    may_change_manager_role,
    plan_settings_change,
    server_facts,
    settings_values,
)
from services.site_jobs import (
    ADD_PLAYERS,
    ADD_PUBLIC_PLAYERS,
    CANCEL_REMINDER,
    IMPORT_ALLIANCE,
    LIST_ALLIANCES,
    RERUN_CODE,
    SAVE_REMINDER,
    UPDATE_SETTINGS,
    Job,
    JobFailed,
    SiteJobQueue,
    SiteJobRunner,
)

logger = logging.getLogger(__name__)

# One sentence for "no such server" and "you are not in it", so the answer does not tell
# which servers the bot is in.
NOT_IN_SERVER = "You are not in this server any more."
NOT_A_MANAGER = "Only this server's managers can do this."
SIGNUP_CLOSED = "The public sign-up is closed right now. Try again later."
# A running job says how far it is at most this often (each time is a database write).
PROGRESS_EVERY_SECONDS = 1.0

# The settings that name a channel the bot posts in.
CHANNEL_SETTINGS = (
    "gift_code_channel_id", "calendar_channel_id", "update_news_channel_id", "alliance_notice_channel_id",
    "kvk_post_channel_id",
)

# As long as the column that keeps the name.
ALLIANCE_NAME_CHARS = 100

# Why a kingdom's alliances could not be shown or one of them picked, in words for the page.
ALLIANCE_REFUSALS = {
    alliances.ALLIANCES_INVALID_KINGDOM: "Enter a positive kingdom number.",
    alliances.ALLIANCES_NOT_CONFIGURED: "Alliance import is not set up on this bot.",
    alliances.ALLIANCES_LOADING: "The alliance list is still loading. Try again in a few seconds.",
    alliances.ALLIANCES_UNAVAILABLE: "The alliances could not be loaded. Try again in a minute.",
    alliances.ALLIANCES_NONE: "No alliances were found in this kingdom.",
    alliances.ALLIANCE_NOT_IN_LIST: "Choose an alliance from this kingdom's list, or enter its exact 3-character tag or its ID.",
    alliances.ALLIANCE_WITHOUT_ID: "This alliance cannot be imported. Pick another one from the list.",
    alliances.IMPORT_FETCH_FAILED: "The alliance's members could not be loaded. Try again in a minute.",
    alliances.IMPORT_WRONG_ALLIANCE: "The game data came for a different alliance. Try again in a minute.",
    alliances.IMPORT_NO_MEMBERS: "There is no member list of this alliance yet. Try again in a few minutes.",
}


def _text(value: Any) -> str | None:
    """An id as the site carries it (a string: it does not fit a JavaScript number)."""
    return None if value is None else str(value)


def enrollment_result(
    enrollment: Enrollment,
    *,
    server_limit: int | None,
    catching_up: bool,
    min_castle_level: int | None = None,
) -> dict[str, Any]:
    """The answer of ``players.add`` as the site shows it (``api/schemas.py``: ``AddPlayersResult``)."""
    return {
        "added": [
            {"playerId": player_id, "name": enrollment.names.get(player_id), "kingdom": enrollment.kingdoms.get(player_id)}
            for player_id in enrollment.added
        ],
        "alreadyHere": enrollment.already_here,
        "alreadyElsewhere": enrollment.already_elsewhere,
        "overLimit": enrollment.over_limit,
        "overServerLimit": enrollment.over_server_limit,
        "notFound": enrollment.not_found,
        "castleTooLow": enrollment.castle_too_low,
        "minCastleLevel": min_castle_level,
        "unchecked": enrollment.unchecked,
        "invalid": enrollment.invalid,
        "ignored": enrollment.ignored,
        "ownedAfter": enrollment.owned_after,
        "maxOwned": enrollment.max_owned,
        "serverLimit": server_limit,
        "selfRegistrationOff": enrollment.self_registration_off,
        "catchingUp": catching_up,
    }


def alliance_view(alliance: dict[str, Any], label: str) -> dict[str, Any]:
    return {
        "aid": str(alliance["aid"]),
        "tag": alliance.get("abbr"),
        "name": alliance.get("name"),
        "power": alliance.get("power"),
        "rank": alliance.get("rank"),
        "memberCount": alliance.get("member_count"),
        "label": label,
    }


class SiteJobs:
    """The job kinds: adding accounts, a server's settings, reminders, alliance import,
    running a code again."""

    def __init__(
        self,
        bot,
        *,
        access_policy,
        player_registry_service,
        player_info_service,
        interaction_tracking_service,
        gift_code_handler,
        max_self_registered: int,
        guild_configuration_service=None,
        calendar_handler=None,
        scheduler_service=None,
        queue: SiteJobQueue | None = None,
        public_signup_rules: PublicSignupRules | None = None,
    ):
        self._bot = bot
        self._access = access_policy
        self._registry = player_registry_service
        self._player_info = player_info_service
        self._tracking = interaction_tracking_service
        self._gift = gift_code_handler
        self._max_self_registered = max_self_registered
        self._settings = guild_configuration_service
        # Checks a kingdom and posts the first daily calendar, as for ``/settings``.
        self._calendar = calendar_handler
        self._scheduler = scheduler_service
        # Where a long job says how far it is.
        self._queue = queue
        # The public sign-up's rules, read from the same variables as the site's.
        self._public = public_signup_rules or PublicSignupRules.from_env(os.environ)

    def register(self, runner: SiteJobRunner) -> None:
        # Long lists wait for each other (BULK_REQUESTS_PER_MINUTE of services/jeabslist_service.py);
        # after LOOKUPS_SECONDS those looked up so far are saved.
        runner.register(ADD_PLAYERS, self.add_players, timeout=600)
        # At most a few IDs (the public sign-up's per-person limit), looked up the same way.
        runner.register(ADD_PUBLIC_PLAYERS, self.add_public_players, timeout=600)
        # A kingdom is checked with the event calendar and today's calendar may be posted.
        runner.register(UPDATE_SETTINGS, self.update_settings, timeout=90)
        runner.register(SAVE_REMINDER, self.save_reminder, timeout=30)
        runner.register(CANCEL_REMINDER, self.cancel_reminder, timeout=30)
        runner.register(LIST_ALLIANCES, self.list_alliances, timeout=90)
        # The Governor IDs of an alliance nobody asked about before arrive over minutes: the longest job.
        runner.register(IMPORT_ALLIANCE, self.import_alliance)
        runner.register(RERUN_CODE, self.rerun_code, timeout=60)

    # --- who asks -----------------------------------------------------------------------

    async def _visitor(self, job: Job) -> tuple[Any, bool]:
        """The visitor as a member of the job's server now, and whether they manage it.

        An owner needs no membership. Anyone else must still be in the server.
        """
        user_id = job.requested_by_user_id
        if self._access.is_banned(user_id):
            raise JobFailed("forbidden", "You can't use this bot.")
        guild = self._bot.get_guild(job.guild_id) if job.guild_id is not None else None
        member = guild.get_member(user_id) if guild is not None else None
        if self._access.is_super_admin(user_id):
            if guild is None:
                raise JobFailed("not_found", "The bot is not in this server.")
            return member or self._bot.get_user(user_id), True
        if member is None or getattr(member, "bot", False):
            raise JobFailed("not_member", NOT_IN_SERVER)
        return member, await self._access.is_guild_manager(member, job.guild_id)

    async def _manager(self, job: Job) -> tuple[Any, Any, bool]:
        """(the server, the visitor in it, whether they are a bot operator) for a job only
        the server's managers may ask for."""
        person, is_manager = await self._visitor(job)
        if not is_manager:
            raise JobFailed("not_manager", NOT_A_MANAGER)
        return self._bot.get_guild(job.guild_id), person, self._access.is_super_admin(job.requested_by_user_id)

    async def _track(self, job: Job, person: Any) -> None:
        """Make sure the visitor has a row in ``users``: what they add points at it.

        An owner the bot shares no server with is known only by the name the site signed
        them in with.
        """
        name = getattr(person, "name", None) or str(job.payload.get("visitorName") or job.requested_by_user_id)
        await self._tracking.track_user(
            session=None,
            user_id=job.requested_by_user_id,
            username=name[:100],
            discriminator=getattr(person, "discriminator", None),
            display_name=getattr(person, "display_name", None),
        )

    # --- accounts -----------------------------------------------------------------------

    async def add_players(self, job: Job) -> dict[str, Any]:
        """Add Governor IDs to the server's list: the site's **Add my ID**.

        Payload: ``{"playerIds": [...], "visitorName": "..."}``.
        """
        person, is_manager = await self._visitor(job)
        await self._track(job, person)
        enrollment = await add_players_by_id(
            job.payload.get("playerIds") or [],
            registry=self._registry,
            player_info_service=self._player_info,
            user_id=job.requested_by_user_id,
            guild_id=job.guild_id,
            is_manager=is_manager,
            max_self_registered=self._max_self_registered,
        )
        catching_up = bool(enrollment.added) and await self._gift.catch_up_new_accounts() > 0
        logger.info(
            "User %s added %s players to the gift-code list from the web site (guild %s)",
            job.requested_by_user_id, len(enrollment.added), job.guild_id,
        )
        return enrollment_result(enrollment, server_limit=self._registry.server_limit, catching_up=catching_up)

    async def add_public_players(self, job: Job) -> dict[str, Any]:
        """Add someone's own Governor IDs without a server: the public sign-up
        (``services/public_signup.py``). Payload as ``players.add``.

        The site checked the switch and the Discord account's age; both are checked again
        here, as they are when the bot takes the job. An owner is held to neither rule.
        """
        user_id = job.requested_by_user_id
        if self._access.is_banned(user_id):
            raise JobFailed("forbidden", "You can't use this bot.")
        is_owner = self._access.is_super_admin(user_id)
        if not is_owner:
            state = await self._registry.get_public_signup_state()
            if not state.open:
                raise JobFailed("signup_closed", SIGNUP_CLOSED)
            if not self._public.account_old_enough(user_id):
                raise JobFailed(
                    "account_too_new",
                    f"Your Discord account must be at least {self._public.min_account_days} days old to sign up.",
                )
        person = self._bot.get_user(user_id)
        await self._track(job, person)
        enrollment = await add_players_by_id(
            job.payload.get("playerIds") or [],
            registry=self._registry,
            player_info_service=self._player_info,
            user_id=user_id,
            guild_id=None,
            is_manager=is_owner,
            max_self_registered=self._public.max_accounts,
            public=self._public,
        )
        catching_up = bool(enrollment.added) and await self._gift.catch_up_new_accounts() > 0
        logger.info(
            "User %s added %s players to the gift-code list through the public sign-up (%s too low)",
            user_id, len(enrollment.added), len(enrollment.castle_too_low),
        )
        return enrollment_result(
            enrollment, server_limit=None, catching_up=catching_up, min_castle_level=self._public.min_castle_level
        )

    # --- settings -----------------------------------------------------------------------

    async def update_settings(self, job: Job) -> dict[str, Any]:
        """Change the server's settings: what ``/settings`` does, for a form.

        Payload: ``{"changes": {...}}`` with the names of
        ``services.server_settings.SETTING_NAMES``. Saved through
        ``GuildConfigurationService.update_for_guild``, so the bot's own copy of the
        settings and what follows them (the member list after a new manager role) are
        current at once.
        """
        guild, person, is_operator = await self._manager(job)
        changes = job.payload.get("changes")
        if not isinstance(changes, dict):
            raise JobFailed("invalid", "The request is not valid.")
        current = await self._settings.get_or_create_for_guild(job.guild_id)
        facts = server_facts(guild, may_change_manager_role=may_change_manager_role(person, is_operator=is_operator))
        try:
            plan = plan_settings_change(changes, current=current, facts=facts)
        except ValueError:
            raise JobFailed("invalid", "The request is not valid.") from None

        async def follow(channel_id: int | None) -> tuple[bool, bool]:
            placed = await move_panel(guild, self._settings, self._gift, channel_id)
            return placed is not Panel.FAILED, placed is not Panel.UNPINNED

        outcome = await apply_settings_change(
            job.guild_id,
            plan,
            service=self._settings,
            calendar=self._calendar,
            find_alliance=self._alliance_name,
            move_panel=follow,
        )
        if outcome.saved and outcome.changed:
            logger.info(
                "User %s changed settings of guild %s from the web site: %s",
                job.requested_by_user_id, job.guild_id, ", ".join(outcome.changed),
            )
        return self._settings_result(outcome, guild, current)

    async def _alliance_name(self, kingdom: int, aid: int) -> str | None:
        """An alliance of the kingdom's list as managers see it (``find_alliance`` of a settings change)."""
        lookup = await self._gift.look_up_alliances(kingdom, str(aid))
        if lookup.selected is not None:
            return alliance_label(lookup.selected.get("abbr"), lookup.selected.get("name"), aid)[:ALLIANCE_NAME_CHARS]
        if lookup.status in (alliances.ALLIANCE_NOT_IN_LIST, alliances.ALLIANCES_NONE):
            return None
        raise LookupError(lookup.status)

    @staticmethod
    def _settings_result(outcome: SettingsOutcome, guild: Any, before: Any) -> dict[str, Any]:
        settings = outcome.settings or before
        warnings = []
        for name in CHANNEL_SETTINGS:
            channel_id = getattr(settings, name, None)
            if name not in outcome.changed or not channel_id:
                continue
            channel = guild.get_channel(channel_id) if guild is not None else None
            missing = missing_permissions(channel) if channel is not None else []
            if missing:
                warnings.append(
                    {
                        "code": "bot_cannot_post",
                        "message": f"I can't post in #{channel.name}. Allow me {allowed(missing)} there.",
                        "field": SETTING_FIELDS[name],
                    }
                )
        closed = {warning["field"] for warning in warnings}
        warnings = [
            {"code": code, "message": message, "field": None}
            for code, message in outcome.warnings
            # A closed channel has said why the panel is not there.
            if not (code == "panel_not_posted" and SETTING_FIELDS["gift_code_channel_id"] in closed)
        ] + warnings
        calendar = None
        if outcome.calendar_posted is not None:
            calendar = {"posted": outcome.calendar_posted, "message": outcome.calendar_message}
        return {
            "saved": outcome.saved,
            "problems": [
                {"field": SETTING_FIELDS.get(problem.field, problem.field), "code": problem.code, "message": problem.message}
                for problem in outcome.problems
            ],
            "changed": [SETTING_FIELDS.get(name, name) for name in outcome.changed],
            "settings": settings_values(settings),
            "warnings": warnings,
            "calendar": calendar,
            "panelPosted": outcome.panel_posted,
        }

    # --- reminders ----------------------------------------------------------------------

    async def _time_zone(self, guild_id: int) -> str:
        settings = await self._settings.get_or_create_for_guild(guild_id)
        return canonical_time_zone(getattr(settings, "time_zone", None)) or DEFAULT_TIME_ZONE

    async def save_reminder(self, job: Job) -> dict[str, Any]:
        """Create or change a reminder: the form and the preview of ``/reminders``.

        Payload: ``{"reminderId": id or None, "channelId": id, "when": "YYYY-MM-DD HH:MM"
        or None, "message": "...", "repeatEveryDays": n or None, "mentions": ["everyone" or a
        role's id] or None, "preview": bool}``. ``when`` is in the server's timezone; None keeps
        a reminder's stored moment. ``mentions`` empty mentions nobody, None keeps whom a
        reminder mentions. With ``preview`` everything is checked and nothing is saved.

        The author's permissions in the reminder's channel are taken from Discord now:
        who cannot write there cannot schedule posts there, and a mention they may not
        use there is left out.
        """
        guild, _, is_operator = await self._manager(job)
        payload = job.payload
        reminder_id = payload.get("reminderId")
        channel = self._reminder_channel(guild, payload.get("channelId"))
        event = await self._active_reminder(guild, channel, reminder_id) if reminder_id is not None else None
        if event is not None and event.from_calendar:
            # Its text and time are written again from the calendar: an edit would not last.
            raise JobFailed("calendar_ping", "This ping follows the calendar: change it under Event pings.")

        time_zone = await self._time_zone(job.guild_id)
        date, clock = split_when(payload.get("when"))
        keep_time = event.event_time if event is not None and not date else None
        repeat = payload.get("repeatEveryDays")
        try:
            if isinstance(repeat, bool) or (repeat is not None and not isinstance(repeat, int)):
                raise ReminderProblem("invalid_repeat", "Repeat must be a whole number of days.")
            message, reminder_time = check_reminder(
                str(payload.get("message") or ""),
                repeat,
                date=date,
                time=clock,
                time_zone=time_zone,
                keep_time=keep_time,
            )
        except ReminderProblem as problem:
            raise JobFailed(problem.code, str(problem)) from None

        in_thread = isinstance(channel, discord.Thread)
        problem, targets, dropped = author_targets(
            self._permissions_in(guild, channel, job.requested_by_user_id, is_operator),
            guild,
            self._wanted_mentions(guild, payload.get("mentions"), event),
            in_thread=in_thread,
        )
        if problem:
            raise JobFailed("cannot_post", "You can't post in this channel, so you can't schedule reminders there.")
        blocked, bot_warning = bot_permission_problems(
            channel, getattr(guild, "me", None), targets, guild=guild, in_thread=in_thread
        )
        if blocked:
            raise JobFailed("bot_cannot_post", "The bot can't post in this channel.")

        warnings = []
        if bot_warning:
            warnings.append(
                {
                    "code": "bot_cannot_ping",
                    "message": "The bot may not mention that in this channel: the reminder is posted "
                    "without notifying anyone.",
                }
            )
        if dropped:
            warnings.append(
                {
                    "code": "ping_dropped",
                    "message": "You can't mention " + ", ".join(ping_labels(dropped, guild)) + " in this channel, "
                    "so the reminder is saved without that mention.",
                }
            )

        preview = payload.get("preview") is True
        saved_id = event.id if event is not None else None
        if not preview:
            if event is None:
                saved = await self._scheduler.schedule_event(
                    int(channel.id), reminder_time, targets, message, repeat,
                    guild_id=guild.id, created_by_user_id=job.requested_by_user_id,
                )
            else:
                saved = await self._scheduler.update_event(
                    int(channel.id), event.id, reminder_time, message, repeat, role_names=targets
                )
            if not saved:
                raise JobFailed("reminder_gone", "This reminder is no longer active or its time has passed.")
            if event is None:
                saved_id = await self._new_reminder_id(int(channel.id), reminder_time, message, job.requested_by_user_id)
            logger.info(
                "User %s %s a reminder in channel %s of guild %s from the web site",
                job.requested_by_user_id, "changed" if event is not None else "created", channel.id, guild.id,
            )
        return {
            "saved": not preview,
            "reminderId": _text(saved_id),
            "channelId": str(channel.id),
            "time": reminder_time.astimezone(UTC).isoformat(),
            "localTime": reminder_time.astimezone(ZoneInfo(time_zone)).strftime("%Y-%m-%d %H:%M"),
            "timeZone": time_zone,
            "message": message,
            "repeatEveryDays": repeat,
            "pings": ping_labels(targets, guild),
            "droppedPings": ping_labels(dropped, guild) if dropped else [],
            "warnings": warnings,
        }

    async def cancel_reminder(self, job: Job) -> dict[str, Any]:
        """Stop a reminder for good: **Cancel** of ``/reminders``.

        Payload: ``{"reminderId": id, "channelId": id}``. Discord takes that button only
        in the reminder's own channel, so only from someone who can be there; here the
        same is asked of the manager's permissions in that channel now, exactly as for a
        change (``save_reminder``). A manager who cannot write in a channel does not stop
        what is posted there.
        """
        guild, _, is_operator = await self._manager(job)
        channel = self._reminder_channel(guild, job.payload.get("channelId"))
        reminder_id = job.payload.get("reminderId")
        if reminder_id is None:
            raise JobFailed("reminder_gone", "This reminder is no longer active.")
        event = await self._active_reminder(guild, channel, reminder_id)
        problem, _, _ = author_targets(
            self._permissions_in(guild, channel, job.requested_by_user_id, is_operator),
            guild,
            event.role_names,
            in_thread=isinstance(channel, discord.Thread),
        )
        if problem:
            raise JobFailed("cannot_post", "You can't post in this channel, so you can't cancel reminders there.")
        if not await self._scheduler.cancel_event(int(channel.id), event.id):
            # Someone cancelled it, or it was posted for the last time, a moment ago.
            raise JobFailed("reminder_gone", "This reminder is no longer active.")
        logger.info(
            "User %s cancelled reminder %s in channel %s of guild %s from the web site",
            job.requested_by_user_id, event.id, channel.id, guild.id,
        )
        return {"cancelled": True, "reminderId": str(event.id), "channelId": str(channel.id)}

    @staticmethod
    def _wanted_mentions(guild: Any, picked: Any, event: Any) -> list[str]:
        """Whom the author wants to mention, as a reminder stores it."""
        if picked is None:
            return list(event.role_names) if event is not None else [NO_PING]
        targets = []
        for value in map(str, picked):
            if value in EVERYONE_NAMES:
                targets.append("everyone")
                continue
            role = find_role(guild, value) if value.isdigit() else None
            if role is None:
                raise JobFailed("unknown_role", "Pick a role of this server.")
            targets.append(role_target(role))
        return targets or [NO_PING]

    @staticmethod
    def _reminder_channel(guild: Any, channel_id: Any) -> Any:
        find = getattr(guild, "get_channel_or_thread", None) or guild.get_channel
        channel = find(int(channel_id)) if channel_id is not None else None
        if channel is None:
            # Also what a channel of another server looks like from here.
            raise JobFailed("channel_gone", "This channel is not in the server any more.")
        return channel

    async def _active_reminder(self, guild: Any, channel: Any, reminder_id: Any) -> Any:
        """The reminder as the scheduler has it now; one that ended, or is not this server's, is gone."""
        active = await self._scheduler.get_events_for_channel(int(channel.id))
        event = next((found for found in active if found.id == int(reminder_id)), None)
        if event is None or event.guild_id not in (None, guild.id):
            raise JobFailed("reminder_gone", "This reminder is no longer active.")
        return event

    @staticmethod
    def _permissions_in(guild: Any, channel: Any, user_id: int, is_operator: bool) -> Any:
        """What the person may do in the channel, asked of Discord now."""
        member = guild.get_member(user_id)
        if member is not None:
            return channel.permissions_for(member)
        # A bot operator who is not in the server: nobody's permissions to ask about.
        return discord.Permissions.all() if is_operator else discord.Permissions.none()

    async def _new_reminder_id(self, channel_id: int, when: datetime, message: str, user_id: int) -> int | None:
        """The id of the reminder just created, so the page can open it: scheduling answers
        only that it worked."""
        made = [
            event.id
            for event in await self._scheduler.get_events_for_channel(channel_id)
            if event.event_time == when and event.message == message and event.created_by_user_id == user_id
        ]
        return max(made) if made else None

    # --- alliance import ----------------------------------------------------------------

    def _reporter(self, job: Job):
        """``progress(step, done, total)`` for a long job: written for the page that waits, each
        step at once and the counts within it not more often than it can use."""
        last_step, last = "", 0.0

        async def report(step: str, done: int = 0, total: int = 0) -> None:
            nonlocal last_step, last
            now = time.monotonic()
            if self._queue is None or (step == last_step and now - last < PROGRESS_EVERY_SECONDS):
                return
            last_step, last = step, now
            try:
                await self._queue.report(job.id, {"step": step, "done": done, "total": total})
            except Exception:
                logger.debug("Could not report the progress of job %s", job.id, exc_info=True)

        return report

    async def list_alliances(self, job: Job) -> dict[str, Any]:
        """The alliances of a kingdom the import offers: the autocomplete of ``/giftadmin import``.

        Discord narrows them as the manager types; a page gets all of them and narrows them itself.
        Payload: ``{"kingdom": n}``.
        """
        await self._manager(job)
        kingdom = job.payload.get("kingdom")
        lookup = await self._gift.look_up_alliances(kingdom)
        if lookup.status not in (alliances.ALLIANCES_FOUND, alliances.ALLIANCES_NONE):
            raise JobFailed(lookup.status, ALLIANCE_REFUSALS.get(lookup.status, "Try again in a minute."))
        return {
            "kingdom": kingdom,
            "alliances": [
                alliance_view(alliance, self._gift._format_alliance_choice_name(alliance))
                for alliance in lookup.alliances
            ],
        }

    async def import_alliance(self, job: Job) -> dict[str, Any]:
        """Put an alliance's members on the server's list: ``/giftadmin import``.

        Payload: ``{"kingdom": n, "alliance": "<alliance ID, or its 3-character tag>"}``.
        """
        _, person, _ = await self._manager(job)
        kingdom = job.payload.get("kingdom")
        selection = str(job.payload.get("alliance") or "").strip()
        lookup = await self._gift.look_up_alliances(kingdom, selection)
        if lookup.status != alliances.ALLIANCES_FOUND or lookup.selected is None:
            raise JobFailed(lookup.status, ALLIANCE_REFUSALS.get(lookup.status, "Try again in a minute."))
        selected = lookup.selected
        aid = str(selected["aid"]).strip()
        await self._track(job, person)
        done = await self._gift.import_alliance(
            aid,
            kingdom,
            user_id=job.requested_by_user_id,
            guild_id=job.guild_id,
            alliance_label=selected.get("abbr") or selected.get("name") or f"Alliance {aid}",
            progress=self._reporter(job),
        )
        if done.status != alliances.IMPORT_DONE:
            raise JobFailed(done.status, ALLIANCE_REFUSALS.get(done.status, "Try again in a minute."))
        roster, outcome = done.roster, done.outcome
        here = set(outcome.already_here)
        logger.info(
            "User %s imported alliance %s of kingdom %s from the web site (guild %s): %s added",
            job.requested_by_user_id, aid, kingdom, job.guild_id, len(outcome.added),
        )
        return {
            "alliance": {"aid": aid, "tag": done.tag or selected.get("abbr"), "name": done.name, "kingdom": kingdom},
            "added": [{"playerId": fid, "name": roster.names.get(fid)} for fid in outcome.added],
            "alreadyHere": [fid for fid in outcome.already_registered if fid in here],
            "alreadyElsewhere": [fid for fid in outcome.already_registered if fid not in here],
            "reenabled": list(outcome.reenabled),
            "overServerLimit": list(outcome.over_server_limit),
            # How many members have no Governor ID yet; they have no name either.
            "unlinked": roster.unlinked,
            # A page opened before 2026-12-23 reads a list here, and breaks without one.
            "skipped": [],
            "serverLimit": self._registry.server_limit,
            "catchingUp": done.catching_up,
        }

    # --- running a code again -----------------------------------------------------------

    async def rerun_code(self, job: Job) -> dict[str, Any]:
        """Run a code the bot has again for this server's accounts: a manager's
        ``/giftadmin redeem`` with a known code.

        Payload: ``{"code": "..."}``. The run is the ordinary one; the summary goes to
        the server's gift-code channel as after the command.
        """
        _, _, is_operator = await self._manager(job)
        rerun = await self._gift.request_rerun(
            str(job.payload.get("code") or ""), job.guild_id, is_operator=is_operator
        )
        if rerun.status == RERUN_UNKNOWN:
            raise JobFailed("unknown_code", "The bot does not have this code.")
        next_rerun_at = None
        if rerun.status == RERUN_TOO_SOON:
            next_rerun_at = (datetime.now(UTC) + timedelta(seconds=rerun.wait_seconds)).isoformat()
        settings = await self._settings.get_or_create_for_guild(job.guild_id)
        return {
            "status": rerun.status,
            # Enabled accounts of this server (an owner: of every server) without the code, and all of them.
            "missing": rerun.missing,
            "total": rerun.total,
            "minutes": rerun.minutes if rerun.status == RERUN_QUEUED else None,
            "nextRerunAt": next_rerun_at,
            "summaryChannelId": _text(getattr(settings, "gift_code_channel_id", None)),
        }
