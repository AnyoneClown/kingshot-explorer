"""What a reminder may be and whom it may ping: one set of rules for ``/reminders`` in
Discord and for the web site.

The bot posts a reminder and pings with its own permissions, so whoever saves one is
checked instead: someone who cannot write in a channel cannot schedule posts there, and
someone who cannot mention @everyone cannot have the bot do it for them. Both places ask
these functions with the author's permissions in the reminder's channel, taken from
Discord at that moment.
"""

from __future__ import annotations

from datetime import datetime, UTC
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

EVERYONE_NAMES = frozenset({"everyone", "@everyone"})
HERE_NAMES = frozenset({"here", "@here"})
# Stored as a reminder's only target when it is posted without a ping. An empty list
# is not used for that: reminders saved with no targets have always pinged @everyone.
NO_PING = "nobody"

MAX_MESSAGE_LENGTH = 1900
MAX_REPEAT_DAYS = 365

AUTHOR_CANNOT_POST = (
    "You can't post in this channel, so you can't schedule reminders here. "
    "Create the reminder in a channel you can write to."
)
BOT_CANNOT_POST = (
    "I can't post in this channel. Give me **View Channel** and **Send Messages** here, "
    "or create the reminder in a channel I can write to."
)
BOT_CANNOT_PING = (
    "I don't have **Mention @everyone, @here and All Roles** in this channel, so the reminder "
    "will be posted without notifying anyone. Grant the permission to get a real ping."
)


class ReminderProblem(ValueError):
    """Why a reminder cannot be saved: a sentence for the author, and a short ``code``
    for a page that says it in its own words."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def parse_event_time(date: str, time: str, time_zone: str) -> datetime:
    """Resolve a local time without silently accepting DST gaps or overlaps."""
    try:
        local = datetime.strptime(f"{date.strip()} {time.strip()}", "%Y-%m-%d %H:%M")
    except ValueError:
        raise ReminderProblem("invalid_time", "Use YYYY-MM-DD for the date and HH:MM for the time.") from None
    try:
        zone = ZoneInfo(time_zone.strip())
    except (ZoneInfoNotFoundError, ValueError):
        raise ReminderProblem(
            "invalid_time_zone",
            "The server's timezone is not valid. A server manager can set it in /settings, "
            "for example Europe/Kyiv or America/New_York.",
        ) from None
    candidates = set()
    try:
        for fold in (0, 1):
            candidate = local.replace(tzinfo=zone, fold=fold).astimezone(UTC)
            if candidate.astimezone(zone).replace(tzinfo=None) == local:
                candidates.add(candidate)
    except OverflowError:
        # The first or last day a date can have: in UTC it is out of range.
        raise ReminderProblem("invalid_time", "Use YYYY-MM-DD for the date and HH:MM for the time.") from None
    if not candidates:
        raise ReminderProblem(
            "time_does_not_exist",
            "That local time does not exist because the clocks move forward. Choose another time.",
        )
    if len(candidates) > 1:
        raise ReminderProblem(
            "time_is_ambiguous",
            "That local time occurs twice when the clocks move back. Choose a time outside that hour.",
        )
    return candidates.pop()


def split_when(when: str | None) -> tuple[str, str]:
    """("YYYY-MM-DD", "HH:MM") of a moment a form sends in one piece.

    A browser's date-and-time field puts a ``T`` between the two.
    """
    date, _, clock = str(when or "").strip().replace("T", " ", 1).partition(" ")
    return date, clock.strip()


def check_reminder(
    message: str,
    repeat_every_days: int | None,
    *,
    date: str,
    time: str,
    time_zone: str,
    keep_time: datetime | None = None,
    now: datetime | None = None,
) -> tuple[str, datetime]:
    """(the message as stored, when it is posted in UTC), or ``ReminderProblem``.

    ``date`` and ``time`` are in ``time_zone``, the server's. ``keep_time`` is the stored
    moment of a reminder whose time was not touched: a local time inside a clock-change
    hour could not be entered again.
    """
    message = message.strip()
    if not message or len(message) > MAX_MESSAGE_LENGTH:
        raise ReminderProblem(
            "invalid_message", f"Provide a reminder message between 1 and {MAX_MESSAGE_LENGTH} characters."
        )
    if repeat_every_days is not None and not 1 <= repeat_every_days <= MAX_REPEAT_DAYS:
        raise ReminderProblem(
            "invalid_repeat",
            f"Repeat interval must be between 1 and {MAX_REPEAT_DAYS} days, or blank for a one-time reminder.",
        )
    reminder_time = keep_time or parse_event_time(date, time, time_zone)
    if reminder_time <= (now or datetime.now(UTC)):
        raise ReminderProblem("time_in_past", "The reminder must be in the future. Choose a later date or time.")
    return message, reminder_time


def find_role(guild: Any, name: str) -> Any:
    """The server's role a stored target means: an id, a mention or a name."""
    roles = list(getattr(guild, "roles", None) or ())
    bare = name.strip()
    if bare.startswith("<@&") and bare.endswith(">"):
        bare = bare[3:-1]
    if bare.isdigit():
        match = next((role for role in roles if getattr(role, "id", None) == int(bare)), None)
        if match is not None:
            return match
    bare = bare.lstrip("@")
    exact = next((role for role in roles if getattr(role, "name", None) == bare), None)
    if exact is not None:
        return exact
    folded = bare.casefold()
    return next((role for role in roles if str(getattr(role, "name", "")).casefold() == folded), None)


def _send_bit(in_thread: bool) -> str:
    # Posting in a thread needs "Send Messages in Threads" of the parent channel.
    return "send_messages_in_threads" if in_thread else "send_messages"


def author_targets(
    permissions: Any, guild: Any, role_names: Any, *, in_thread: bool = False
) -> tuple[str | None, list[str], list[str]]:
    """(blocking problem, targets the author may ping, targets dropped) for whoever saves a reminder.

    ``permissions`` are the author's in the reminder's channel. Who cannot post there
    cannot schedule posts there, and who cannot mention @everyone cannot have the bot
    ping @everyone, @here or a role that is not mentionable. Without any target left the
    reminder is saved as ``[NO_PING]``.
    """
    if permissions is not None and (
        getattr(permissions, "view_channel", True) is False
        or getattr(permissions, _send_bit(in_thread), True) is False
    ):
        return AUTHOR_CANNOT_POST, [], []
    may_ping_everyone = getattr(permissions, "mention_everyone", False) is True
    kept: list[str] = []
    dropped: list[str] = []
    for name in [str(name).strip() for name in role_names or () if str(name).strip()] or ["everyone"]:
        lowered = name.casefold()
        if lowered == NO_PING:
            continue
        if may_ping_everyone:
            kept.append(name)
            continue
        role = None if lowered in EVERYONE_NAMES or lowered in HERE_NAMES else find_role(guild, name)
        mentionable = role is not None and getattr(role, "mentionable", False) is True
        if mentionable and not getattr(role, "is_default", lambda: False)():
            kept.append(name)
        else:
            dropped.append(name)
    return None, kept or [NO_PING], dropped


def bot_permission_problems(
    channel: Any, me: Any, role_names: Any, *, in_thread: bool = False
) -> tuple[str | None, str | None]:
    """(blocking problem, warning) about the bot's permissions where the reminder will post.

    A reminder must not be saved where it can never be delivered. ``me`` is the bot as a
    member of the server.
    """
    permissions_for = getattr(channel, "permissions_for", None)
    if me is None or not callable(permissions_for):
        return None, None
    try:
        permissions = permissions_for(me)
    except Exception:
        # For example a thread whose parent channel is not cached: do not block.
        return None, None
    if getattr(permissions, "view_channel", True) is False or getattr(permissions, _send_bit(in_thread), True) is False:
        return BOT_CANNOT_POST, None
    pings_everyone = any(
        str(name).strip().casefold() in EVERYONE_NAMES or str(name).strip().casefold() in HERE_NAMES
        for name in role_names or ("everyone",)
    )
    if pings_everyone and getattr(permissions, "mention_everyone", True) is False:
        return None, BOT_CANNOT_PING
    return None, None


def ping_labels(role_names: Any) -> list[str]:
    """Whom a stored reminder pings, as plain labels: ``@everyone``, ``@here``, ``@Role``.

    Empty for a reminder posted without a ping. A reminder stored with no targets at all
    has always pinged @everyone.
    """
    names = [str(name).strip() for name in role_names or () if str(name).strip()]
    if not names:
        return ["@everyone"]
    labels = []
    for name in names:
        lowered = name.casefold()
        if lowered == NO_PING:
            continue
        if lowered in EVERYONE_NAMES:
            labels.append("@everyone")
        elif lowered in HERE_NAMES:
            labels.append("@here")
        else:
            labels.append(f"@{name.lstrip('@')}")
    return list(dict.fromkeys(labels))
