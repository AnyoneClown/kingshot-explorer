"""Pings before the kingdom's calendar events: what a server chose, and the reminders it makes.

A server manager picks events of the kingdom calendar (**Event pings** under ``/reminders``
in Discord, the Reminders page on the web site), a channel, how many minutes before the start
the ping comes, and whom it mentions. That choice is one row of
``calendar_ping_settings``.

The pings themselves are ordinary rows of ``scheduled_reminders``: ``sync`` is a *feeder*
of ``EventSchedulerService`` (``add_feeder``), run at the start of every scheduler pass, and
writes a one-time reminder for each start within the next day. The scheduler then delivers
them like any reminder (the same mentions, retries, missed handling and delivery record),
whoever runs it: there is no second loop. A calendar reminder carries

- ``calendar_events``: the occurrences it announces (``<event>@<start>``). An occurrence
  that already has a finished reminder (posted, missed or cancelled by a manager in
  ``/reminders``) never gets another one, so nothing is announced twice, across restarts too;
- ``expires_at``: the start itself. A ping the bot could not post before its event began is
  dropped (``EventSchedulerService.claim_due_events``), not posted late.

Events that start at the same moment share one message, so a reset with five chosen events
is one ping, not five. A reminder not yet due is rewritten when the choice changes (a new
lead time, channel or role) and deleted when it is no longer wanted; one that is due is
left alone, so a ping on its way is not posted twice.

The alliance's two **Bear Traps** are not on kingshot.net (an R4/R5 opens each one), so a
manager gives one opening per trap (game time, UTC) and the bot repeats it every two days.
They are picked like the other events (``bear-trap-1``, ``bear-trap-2``) and share the
lead time, channel and role.

Each reminder also stores what its post shows (``calendar_details``: names, categories,
artwork, start and end), so the post can carry the events' picture
(``handlers/calendar_ping_post.py``) without asking the calendar again.

Who may ping whom follows the reminder rules (``services/reminder_rules.py``): the person
who saves the choice must be able to post in the channel, and pings only what they may
mention there; without a role the ping is ``@everyone`` when they may, and nobody otherwise.

The scheduler removes the post again when its events are over (``post_removal_time``): it
says "starts in 10 min", which is no news then.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, UTC
from typing import Any
from collections.abc import Callable, Iterable, Sequence
from zoneinfo import ZoneInfo

from sqlalchemy import and_, delete, or_, select

from db.models import CalendarPingSetting, DiscordRole, GuildConfiguration, ScheduledReminder
from services.guild_configuration_service import DEFAULT_TIME_ZONE, canonical_time_zone
from services.kingshot_calendar_service import (
    CATEGORIES,
    CATEGORY_ALLIANCE,
    CalendarError,
    CalendarEvent,
    KingdomCalendar,
)
from services.reminder_rules import (
    EVERYONE_NAMES,
    NO_PING,
    author_targets,
    bot_permission_problems,
    find_role,
    read_typed_time,
)
from services.left_guilds import bot_has_left
from services.transactions import run_db_operation

logger = logging.getLogger(__name__)

# Minutes before the start a ping may come.
LEAD_CHOICES = (5, 10, 15, 30, 60)
DEFAULT_LEAD = 10
# Discord's menus hold 25 options.
MAX_EVENTS = 25
# Reminders are written for starts this far ahead; the calendar keeps two weeks.
HORIZON = timedelta(hours=24)
# Each server's reminders are written again at least this often (and at once after a change).
SYNC_EVERY = timedelta(minutes=5)
# Finished calendar reminders are kept this long (what was sent), then deleted.
KEEP_FINISHED = timedelta(days=30)
SLOT_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,63}(:[a-z]{1,20})?")
_CATEGORY_ORDER = {name: index for index, name in enumerate(CATEGORIES)}


# ------------------------------------------------------------------ Bear Trap

BEAR_TRAPS = (1, 2)
# The artwork of both traps (``images/events/bear-trap.png`` when bundled).
BEAR_TRAP_KEY = "bear-trap"
# A trap opens again this long after it opened, and the hunt lasts BEAR_TRAP_LENGTH.
BEAR_TRAP_EVERY = timedelta(days=2)
BEAR_TRAP_LENGTH = timedelta(minutes=30)
_BEAR_SLOT = re.compile(r"bear-trap-([12])")
_CLOCK = re.compile(r"(\d{1,2})[:.](\d{2})")


def bear_trap_slot(trap: int) -> str:
    return f"{BEAR_TRAP_KEY}-{trap}"


def bear_trap_of(slot: str) -> int | None:
    """The trap a slot names (``bear-trap-2`` -> 2), or None for a calendar event."""
    found = _BEAR_SLOT.fullmatch(slot)
    return int(found.group(1)) if found else None


@dataclass(frozen=True)
class BearTrap:
    trap: int
    # One opening, UTC; the trap opens again every BEAR_TRAP_EVERY before and after it.
    start: datetime

    @property
    def slot(self) -> str:
        return bear_trap_slot(self.trap)

    @property
    def title(self) -> str:
        return f"Bear Trap {self.trap}"

    def next_start(self, now: datetime) -> datetime:
        """The first opening after ``now``."""
        steps = (now - self.start) // BEAR_TRAP_EVERY + 1
        return self.start + BEAR_TRAP_EVERY * steps

    def openings(self, after: datetime, until: datetime) -> list[datetime]:
        """Openings in (``after``, ``until``]."""
        found, start = [], self.next_start(after)
        while start <= until:
            found.append(start)
            start += BEAR_TRAP_EVERY
        return found

    def event(self, start: datetime) -> CalendarEvent:
        return CalendarEvent(
            key=self.slot, title=self.title, category=CATEGORY_ALLIANCE, start=start, end=start + BEAR_TRAP_LENGTH
        )


def parse_bear_traps(text: str | None) -> tuple[BearTrap, ...]:
    """The stored traps; anything unreadable is left out."""
    try:
        value = json.loads(text or "[]")
    except ValueError:
        return ()
    traps: dict[int, BearTrap] = {}
    for item in value if isinstance(value, list) else ():
        if not isinstance(item, dict) or item.get("trap") not in BEAR_TRAPS:
            continue
        try:
            start = _utc(datetime.fromisoformat(str(item.get("start"))))
        except ValueError:
            continue
        if start is not None:
            traps[item["trap"]] = BearTrap(item["trap"], start)
    return tuple(traps[trap] for trap in sorted(traps))


def bear_traps_json(traps: Iterable[BearTrap]) -> str | None:
    rows = [{"trap": trap.trap, "start": trap.start.astimezone(UTC).isoformat()} for trap in traps]
    return json.dumps(sorted(rows, key=lambda row: row["trap"])) if rows else None


class BearTrapTooFar(ValueError):
    """A trap time that reads fine but is more than 60 days away: the form says so in its
    own words, not as a wrong format."""


def parse_bear_trap_time(text: str, now: datetime) -> datetime | None:
    """A trap's opening as a manager types it, in game time (UTC): ``19:30`` (the next
    19:30), ``11.12 19:30`` or ``2026-12-11 19:30``. Empty means the trap is not set. Raises
    ValueError with a sentence for the manager (BearTrapTooFar for a time too far away)."""
    text = (text or "").strip()
    if not text:
        return None
    clock = _CLOCK.fullmatch(text)
    if clock:
        hour, minute = int(clock.group(1)), int(clock.group(2))
        if hour > 23 or minute > 59:
            raise ValueError("Use HH:MM for the time, for example 19:30.")
        start = now.astimezone(UTC).replace(hour=hour, minute=minute, second=0, microsecond=0)
        return start if start > now else start + timedelta(days=1)
    # Any opening will do, the last one too: a day without a year is the nearest such day.
    typed = read_typed_time(text, now.astimezone(UTC).replace(tzinfo=None), recent=timedelta(days=183))
    if typed is None:
        raise ValueError("Use HH:MM (the next one) or YYYY-MM-DD HH:MM, in game time (UTC).")
    start = typed.replace(tzinfo=UTC)
    if abs(start - now) > timedelta(days=60):
        raise BearTrapTooFar("Give an opening within the next few days.")
    return start


# ------------------------------------------------------------------ what a server chose


@dataclass(frozen=True)
class PingSettings:
    guild_id: int
    channel_id: int
    lead_minutes: int
    # The role asked for; None means @everyone (when the author may ping it).
    role_id: int | None
    # Whom the pings mention, as a reminder stores it: a role id, "everyone" or "nobody".
    # Nobody without a role: it was chosen so, or who saved it may not mention @everyone there.
    targets: tuple[str, ...]
    events: tuple[str, ...]
    created_by_user_id: int | None = None
    updated_at: datetime | None = None
    bear_traps: tuple[BearTrap, ...] = ()

    @property
    def enabled(self) -> bool:
        return bool(self.events)

    @property
    def lead(self) -> timedelta:
        return timedelta(minutes=self.lead_minutes)

    @property
    def mentions_nobody(self) -> bool:
        return self.targets == (NO_PING,)

    @classmethod
    def from_model(cls, row: CalendarPingSetting) -> PingSettings:
        return cls(
            guild_id=int(row.guild_id),
            channel_id=int(row.channel_id),
            lead_minutes=int(row.lead_minutes),
            role_id=int(row.role_id) if row.role_id is not None else None,
            targets=tuple(_json_list(row.role_names_json)) or (NO_PING,),
            events=tuple(slot for slot in _json_list(row.events_json) if SLOT_PATTERN.fullmatch(slot)),
            created_by_user_id=row.created_by_user_id,
            updated_at=_utc(row.updated_at),
            bear_traps=parse_bear_traps(getattr(row, "bear_traps_json", None)),
        )


def _json_list(text: str | None) -> list[str]:
    try:
        value = json.loads(text or "[]")
    except ValueError:
        return []
    return [str(item) for item in value] if isinstance(value, list) else []


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


# ------------------------------------------------------------------ events and occurrences


def slot_of(event: CalendarEvent) -> str:
    """The id a server picks: the event, or its fighting window (``kingdom-of-power:battle``)."""
    return event.key if event.phase == "event" else f"{event.key}:{event.phase}"


def title_of_slot(slot: str) -> str:
    """A readable name for a slot the calendar does not show right now."""
    trap = bear_trap_of(slot)
    if trap is not None:
        return f"Bear Trap {trap}"
    key, _, phase = slot.partition(":")
    title = key.replace("-", " ").title()
    return f"{title} {phase}" if phase else title


@dataclass(frozen=True)
class EventChoice:
    slot: str
    title: str
    category: str
    next_start: datetime | None = None
    estimated: bool = False
    # On the calendar and started already.
    running: bool = False


def event_choices(
    calendar: KingdomCalendar | None,
    now: datetime,
    keep: Iterable[str] = (),
    bear_traps: Iterable[BearTrap] = (),
) -> list[EventChoice]:
    """Events a server may be pinged about: the Bear Traps that have a time, those on the
    calendar that have not ended (packs left out), most important category first, and the
    ones already chosen."""
    traps = [
        EventChoice(trap.slot, trap.title, CATEGORY_ALLIANCE, trap.next_start(now)) for trap in bear_traps
    ]
    found: dict[str, EventChoice] = {}
    events = calendar.events if calendar is not None else ()
    for event in sorted(events, key=lambda item: item.start):
        if event.is_pack or event.has_ended(now):
            continue
        slot = slot_of(event)
        if not SLOT_PATTERN.fullmatch(slot):
            continue
        upcoming = event.start if event.start > now else None
        known = found.get(slot)
        if known is None or (known.next_start is None and upcoming is not None):
            found[slot] = EventChoice(
                slot, event.display_title, event.category, upcoming, event.estimated, event.is_active(now)
            )
    choices = sorted(
        found.values(),
        key=lambda choice: (_CATEGORY_ORDER.get(choice.category, len(CATEGORIES)), choice.title.casefold()),
    )
    for slot in keep:
        # A trap without a time is not offered: there is nothing to ping before.
        if slot not in found and SLOT_PATTERN.fullmatch(slot) and bear_trap_of(slot) is None:
            choices.append(EventChoice(slot, title_of_slot(slot), "SPECIAL"))
    choices = traps + choices
    if len(choices) > MAX_EVENTS:
        # The menu has no room for all: what is chosen stays, or the next save would drop it.
        kept = set(keep)
        first = sorted(choices, key=lambda choice: choice.slot not in kept)[:MAX_EVENTS]
        choices = [choice for choice in choices if choice in first]
    return choices


@dataclass(frozen=True)
class Occurrence:
    slot: str
    title: str
    start: datetime
    day_precision: bool = False
    estimated: bool = False
    category: str = "SPECIAL"
    end: datetime | None = None

    @property
    def key(self) -> str:
        return f"{self.slot}@{self.start.astimezone(UTC).strftime('%Y-%m-%dT%H:%MZ')}"

    @property
    def artwork(self) -> str:
        """The name of its picture under ``images/events/``."""
        return BEAR_TRAP_KEY if bear_trap_of(self.slot) is not None else self.slot.partition(":")[0]

    @classmethod
    def of(cls, event: CalendarEvent) -> Occurrence:
        return cls(
            slot_of(event), event.display_title, event.start, event.day_precision, event.estimated,
            event.category, event.end,
        )


def upcoming_occurrences(
    calendar: KingdomCalendar | None,
    slots: Iterable[str],
    now: datetime,
    lead: timedelta,
    horizon: timedelta = HORIZON,
    bear_traps: Iterable[BearTrap] = (),
) -> list[Occurrence]:
    """Starts of the chosen events that are still ahead and whose ping falls within ``horizon``."""
    wanted = set(slots)
    events = list(calendar.events) if calendar is not None else []
    for trap in bear_traps:
        if trap.slot in wanted:
            events.extend(trap.event(start) for start in trap.openings(now, now + horizon + lead))
    found: dict[str, Occurrence] = {}
    for event in events:
        slot = slot_of(event)
        if slot not in wanted or event.start <= now or event.start - lead > now + horizon:
            continue
        occurrence = Occurrence.of(event)
        found.setdefault(occurrence.key, occurrence)
    return sorted(found.values(), key=lambda item: (item.start, item.title))


@dataclass(frozen=True)
class PlannedPing:
    """One reminder to write: the events starting at ``start``."""

    start: datetime
    reminder_time: datetime
    occurrences: tuple[Occurrence, ...]
    message: str
    details: str = ""

    @property
    def keys(self) -> list[str]:
        return [occurrence.key for occurrence in self.occurrences]


def ping_details(occurrences: Sequence[Occurrence], time_zone: str) -> str:
    """What the post of a ping shows, stored with its reminder (``calendar_details``)."""

    def stamp(value: datetime | None) -> str | None:
        return value.astimezone(UTC).isoformat() if value is not None else None

    return json.dumps(
        {
            "tz": time_zone,
            "events": [
                {
                    "slot": item.slot,
                    "title": item.title,
                    "category": item.category,
                    "art": item.artwork,
                    "start": stamp(item.start),
                    "end": stamp(item.end),
                    "est": item.estimated,
                    "day": item.day_precision,
                }
                for item in occurrences
            ],
        },
        separators=(",", ":"),
    )


def ping_message(occurrences: Sequence[Occurrence], time_zone: str) -> str:
    """The text under the mention. The clock is the server's; ``<t:…:R>`` counts down in
    each reader's Discord."""
    start = occurrences[0].start
    zone = _zone(time_zone)
    clock = start.astimezone(zone).strftime("%H:%M")
    names = []
    for occurrence in occurrences:
        name = occurrence.title
        if occurrence.estimated:
            name += " (est.)"
        if occurrence.day_precision:
            name += " (the hour is not announced)"
        names.append(name)
    stamp = f"<t:{int(start.timestamp())}:R>"
    if len(names) == 1:
        return f"⏰ {names[0]} starts at {clock} ({time_zone}) · {stamp}"
    return f"⏰ Starting at {clock} ({time_zone}): {', '.join(names)} · {stamp}"


@dataclass(frozen=True)
class PingItem:
    """One event of a ping, as ``calendar_ping_service.ping_details`` stored it."""

    slot: str
    title: str
    category: str
    art: str
    start: datetime
    end: datetime | None = None
    estimated: bool = False
    day_precision: bool = False


@dataclass(frozen=True)
class PingDetails:
    time_zone: str
    items: tuple[PingItem, ...]

    @property
    def start(self) -> datetime:
        return self.items[0].start

    @property
    def names(self) -> str:
        """The events of the ping: what it is called in lists."""
        return ", ".join(item.title for item in self.items)


# A posted ping stays at most this long after the start: an event of several days is no news then.
POST_KEPT_AT_MOST = timedelta(hours=24)


def post_removal_time(details: str | None, start: datetime) -> datetime:
    """When a posted ping is removed: after the last of its events ended, ``POST_KEPT_AT_MOST``
    after the start at the latest (also for an event without a known end). ``start`` is for a
    ping whose ``details`` are missing."""
    stored = parse_details(details)
    if stored is None:
        return start + POST_KEPT_AT_MOST
    latest = stored.start + POST_KEPT_AT_MOST
    return min(latest, max(item.end or latest for item in stored.items))


def _moment(value) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def parse_details(text: str | None) -> PingDetails | None:
    """The stored details, or None when there are none or they cannot be read."""
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        return None
    if not isinstance(value, dict) or not isinstance(value.get("events"), list):
        return None
    items = []
    for raw in value["events"]:
        if not isinstance(raw, dict):
            continue
        start = _moment(raw.get("start"))
        title = str(raw.get("title") or "").strip()
        if start is None or not title:
            continue
        slot = str(raw.get("slot") or "")
        items.append(
            PingItem(
                slot=slot,
                title=title[:100],
                category=str(raw.get("category") or "SPECIAL"),
                art=str(raw.get("art") or slot.partition(":")[0]),
                start=start,
                end=_moment(raw.get("end")),
                estimated=bool(raw.get("est")),
                day_precision=bool(raw.get("day")),
            )
        )
    if not items:
        return None
    return PingDetails(str(value.get("tz") or "UTC"), tuple(items))


def stored_occurrences(details: str | None) -> list[Occurrence]:
    """The events a waiting ping was written for (``ping_details``)."""
    stored = parse_details(details)
    if stored is None:
        return []
    return [
        Occurrence(item.slot, item.title, item.start, item.day_precision, item.estimated, item.category, item.end)
        for item in stored.items
    ]


def plan_pings(
    occurrences: Iterable[Occurrence], lead: timedelta, now: datetime, time_zone: str
) -> list[PlannedPing]:
    """Group occurrences by their start: one message per moment."""
    by_start: dict[datetime, list[Occurrence]] = {}
    for occurrence in occurrences:
        by_start.setdefault(occurrence.start, []).append(occurrence)
    planned = []
    for start, group in sorted(by_start.items()):
        group.sort(key=lambda item: item.title)
        # A ping whose moment passed (a choice saved five minutes before a start) goes now.
        when = max(start - lead, now)
        planned.append(
            PlannedPing(start, when, tuple(group), ping_message(group, time_zone), ping_details(group, time_zone))
        )
    return planned


def first_ping(
    calendar: KingdomCalendar | None,
    slots: Iterable[str],
    now: datetime,
    time_zone: str,
    bear_traps: Iterable[BearTrap] = (),
    *,
    lead: timedelta = timedelta(0),
    settled: Iterable[str] = (),
    within: timedelta = timedelta(days=14),
) -> PlannedPing | None:
    """The next ping these events get, ``lead`` before the start: what the panel says and
    **Preview** shows a manager. ``settled`` starts (``Occurrence.key``) have had theirs."""
    settled = set(settled)
    found = upcoming_occurrences(calendar, slots, now, lead, within, bear_traps)
    planned = plan_pings([item for item in found if item.key not in settled], lead, now, time_zone)
    return planned[0] if planned else None


def _zone(time_zone: str) -> ZoneInfo:
    try:
        return ZoneInfo(time_zone)
    except Exception:
        return ZoneInfo(DEFAULT_TIME_ZONE)


# ------------------------------------------------------------------ who may save what


@dataclass
class PingCheck:
    """The verdict on a choice before it is saved. ``code``/``message``: why it cannot be."""

    code: str | None = None
    message: str | None = None
    targets: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    warnings: list[tuple[str, str]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.code is None


def check_events(events: Any) -> str | None:
    """Why a list of event ids is not acceptable, or None."""
    if not isinstance(events, (list, tuple)) or len(events) > MAX_EVENTS:
        return f"Pick at most {MAX_EVENTS} events."
    if any(not isinstance(slot, str) or not SLOT_PATTERN.fullmatch(slot) for slot in events):
        return "Pick events from the calendar."
    return None


def check_ping_settings(
    *,
    permissions: Any,
    guild: Any,
    channel: Any,
    me: Any,
    role_id: int | None,
    events: Any,
    lead_minutes: Any,
    nobody: bool = False,
) -> PingCheck:
    """One rule for Discord and the web site, like ``/reminders``: the author must be able to
    post in ``channel`` (``permissions`` are theirs there), and pings only what they may
    mention; the bot must be able to post there too. Without a role the pings mention
    @everyone, or ``nobody`` when that was asked for."""
    if isinstance(lead_minutes, bool) or lead_minutes not in LEAD_CHOICES:
        return PingCheck("invalid_lead", "Pick how many minutes before: " + ", ".join(map(str, LEAD_CHOICES)) + ".")
    problem = check_events(events)
    if problem:
        return PingCheck("invalid_events", problem)
    role = None
    if role_id is not None:
        role = find_role(guild, str(role_id))
        if role is None or getattr(role, "is_default", lambda: False)():
            return PingCheck("unknown_role", "Pick a role of this server.")
    wanted = [str(role_id)] if role is not None else [NO_PING if nobody else "everyone"]
    blocked, targets, dropped = author_targets(permissions, guild, wanted)
    if blocked:
        return PingCheck("cannot_post", "You can't post in this channel, so you can't have pings posted there.")
    stop, bot_warning = bot_permission_problems(channel, me, targets, guild=guild)
    if stop:
        return PingCheck("bot_cannot_post", "The bot can't post in this channel.")
    check = PingCheck(targets=targets, dropped=dropped)
    if dropped:
        check.warnings.append(
            ("ping_dropped", "You can't mention that in this channel, so the pings are posted without a mention.")
        )
    if bot_warning:
        check.warnings.append(
            ("bot_cannot_ping", "The bot may not mention that here: pings are posted without notifying anyone.")
        )
    return check


def target_labels(targets: Iterable[str], role_names: dict[int, str] | None = None) -> list[str]:
    """Whom the pings mention, for people: ``@everyone``, ``@Officers``; [] for nobody."""
    labels = []
    for target in targets:
        lowered = str(target).casefold()
        if lowered == NO_PING:
            continue
        if lowered in EVERYONE_NAMES:
            labels.append("@everyone")
        elif str(target).isdigit():
            labels.append("@" + (role_names or {}).get(int(target), "deleted role"))
        else:
            labels.append(f"@{str(target).lstrip('@')}")
    return labels


# ------------------------------------------------------------------ the service


class CalendarPingService:
    """Stores the servers' choices and keeps their calendar reminders in step with them."""

    def __init__(
        self,
        db_manager,
        calendar_service,
        *,
        sync_every: timedelta = SYNC_EVERY,
        horizon: timedelta = HORIZON,
        clock: Callable[[], datetime] | None = None,
    ):
        self._db = db_manager
        self._calendar = calendar_service
        self._sync_every = sync_every
        self._horizon = horizon
        self._clock = clock or (lambda: datetime.now(UTC))
        # guild id -> (when its reminders were last written, what they were written from)
        self._synced: dict[int, tuple[datetime, tuple]] = {}
        # The same for a write without the whole calendar: not repeated on every pass.
        self._partly: dict[int, tuple[datetime, tuple]] = {}

    def now(self) -> datetime:
        return self._clock()

    async def get(self, guild_id: int) -> PingSettings | None:
        async with self._db.read_session() as session:
            row = (
                await session.execute(select(CalendarPingSetting).where(CalendarPingSetting.guild_id == guild_id))
            ).scalar_one_or_none()
            return PingSettings.from_model(row) if row is not None else None

    async def save(
        self,
        guild_id: int,
        *,
        channel_id: int,
        lead_minutes: int,
        role_id: int | None,
        targets: Sequence[str],
        events: Sequence[str],
        user_id: int | None,
        bear_traps: Sequence[BearTrap] | None = None,
    ) -> PingSettings:
        """Store a checked choice (``check_ping_settings``) and write its reminders now.

        ``events`` empty turns the pings off and keeps the rest for the next time.
        ``bear_traps`` None keeps the traps' times as they are.
        """
        events = list(dict.fromkeys(events))[:MAX_EVENTS]

        async def operation(session) -> None:
            row = (
                await session.execute(
                    select(CalendarPingSetting).where(CalendarPingSetting.guild_id == guild_id).with_for_update()
                )
            ).scalar_one_or_none()
            if row is None:
                row = CalendarPingSetting(guild_id=guild_id)
                session.add(row)
            row.channel_id = channel_id
            row.lead_minutes = lead_minutes
            row.role_id = role_id
            row.role_names_json = json.dumps(list(targets) or [NO_PING])
            row.events_json = json.dumps(events)
            if bear_traps is not None:
                row.bear_traps_json = bear_traps_json(bear_traps)
            row.created_by_user_id = user_id
            row.updated_at = self.now()
            await session.flush()

        await run_db_operation(self._db, operation)
        logger.info("Calendar pings of guild %s: %s events in channel %s", guild_id, len(events), channel_id)
        self._partly.pop(guild_id, None)
        await self.sync_guild(guild_id)
        saved = await self.get(guild_id)
        assert saved is not None
        return saved

    async def turn_off(self, guild_id: int) -> None:
        settings = await self.get(guild_id)
        if settings is None or not settings.enabled:
            return
        await self.save(
            guild_id,
            channel_id=settings.channel_id,
            lead_minutes=settings.lead_minutes,
            role_id=settings.role_id,
            targets=settings.targets,
            events=[],
            user_id=settings.created_by_user_id,
        )

    async def load_artwork(self, keys: Iterable[str]) -> dict[str, bytes]:
        """Pictures of events that are not bundled with the bot, for a ping's post."""
        return await self._calendar.get_event_icons(keys)

    async def calendar_for(self, guild_id: int) -> tuple[int | None, KingdomCalendar | None]:
        """The server's kingdom and its calendar (None when it cannot be loaded)."""
        async with self._db.read_session() as session:
            kingdom = (
                await session.execute(
                    select(GuildConfiguration.kingdom_id).where(GuildConfiguration.guild_id == guild_id)
                )
            ).scalar_one_or_none()
        if kingdom is None:
            return None, None
        try:
            return kingdom, await self._calendar.get_calendar(int(kingdom))
        except CalendarError:
            return kingdom, None

    async def next_ping(
        self, settings: PingSettings, calendar: KingdomCalendar | None, time_zone: str
    ) -> PlannedPing | None:
        """The next ping the server will get, up to two weeks ahead (its reminder is written only
        a day before): not one that went out already or was cancelled in ``/reminders``."""
        now = self.now()
        async with self._db.read_session() as session:
            rows = await session.execute(
                select(ScheduledReminder.calendar_events).where(
                    ScheduledReminder.guild_id == settings.guild_id,
                    ScheduledReminder.calendar_events.is_not(None),
                    ScheduledReminder.is_active.is_(False),
                    ScheduledReminder.expires_at > now,
                )
            )
            settled = [key for row in rows for key in _json_list(row.calendar_events)]
        return first_ping(
            calendar, settings.events, now, time_zone, settings.bear_traps, lead=settings.lead, settled=settled
        )

    # --- the feeder ---------------------------------------------------------------------

    async def sync(self, now: datetime | None = None) -> int:
        """Write the calendar reminders of every server that is due; returns how many servers.

        Registered with ``EventSchedulerService.add_feeder``, so it runs at the start of each
        scheduler pass. A server is written again every ``SYNC_EVERY``, and at once when its
        choice, kingdom or timezone changed (from Discord or the site: read from the table).
        """
        now = now or self.now()
        async with self._db.read_session() as session:
            rows = await session.execute(
                select(
                    CalendarPingSetting.guild_id,
                    CalendarPingSetting.updated_at,
                    CalendarPingSetting.events_json,
                    GuildConfiguration.kingdom_id,
                    GuildConfiguration.time_zone,
                )
                .outerjoin(GuildConfiguration, GuildConfiguration.guild_id == CalendarPingSetting.guild_id)
                .where(~bot_has_left(CalendarPingSetting.guild_id))
            )
            states = {
                int(row.guild_id): ((_utc(row.updated_at), row.kingdom_id, row.time_zone), bool(_json_list(row.events_json)))
                for row in rows
            }
        synced = 0
        for guild_id, (state, enabled) in states.items():
            last = self._synced.get(guild_id)
            # Turned off and cleared: nothing changes until a manager saves again.
            if last is not None and last[1] == state and (not enabled or now - last[0] < self._sync_every):
                continue
            try:
                if await self.sync_guild(guild_id, now=now):
                    synced += 1
            except Exception:
                logger.exception("Could not write the calendar pings of guild %s", guild_id)
        return synced

    async def sync_guild(self, guild_id: int, *, now: datetime | None = None) -> bool:
        """Make the server's calendar reminders match its choice.

        False when that has to be done again on the next pass: the calendar could not be read
        in full (the Bear Traps' pings are written, and those written from it earlier stay),
        or the choice changed meanwhile."""
        now = now or self.now()
        async with self._db.read_session() as session:
            found = (
                await session.execute(
                    select(CalendarPingSetting, GuildConfiguration.kingdom_id, GuildConfiguration.time_zone)
                    .outerjoin(GuildConfiguration, GuildConfiguration.guild_id == CalendarPingSetting.guild_id)
                    .where(CalendarPingSetting.guild_id == guild_id)
                )
            ).one_or_none()
        row, kingdom, zone_name = found if found is not None else (None, None, None)
        settings = PingSettings.from_model(row) if row is not None else None
        time_zone = canonical_time_zone(zone_name) or DEFAULT_TIME_ZONE
        state = (settings.updated_at if settings else None, kingdom, zone_name)

        occurrences: list[Occurrence] = []
        complete = True
        if settings is not None and settings.enabled:
            calendar = None
            # The Bear Traps need no calendar; the other events need the kingdom's.
            if kingdom is not None and any(bear_trap_of(slot) is None for slot in settings.events):
                try:
                    calendar = await self._calendar.get_calendar(int(kingdom))
                    complete = calendar.includes_next_week
                except CalendarError as error:
                    logger.info("Calendar pings of guild %s wait for the calendar: %s", guild_id, error)
                    complete = False
            # Filtered inside the transaction, against what was sent already.
            occurrences = upcoming_occurrences(
                calendar, settings.events, now, settings.lead, self._horizon, settings.bear_traps
            )
        if not complete:
            last = self._partly.get(guild_id)
            if last is not None and last[1] == state and now - last[0] < self._sync_every:
                return False
        written = await run_db_operation(
            self._db, lambda session: self._write(session, guild_id, settings, occurrences, time_zone, now, complete)
        )
        if not written:
            return False
        if not complete:
            self._partly[guild_id] = (now, state)
            return False
        self._partly.pop(guild_id, None)
        self._synced[guild_id] = (now, state)
        return True

    async def _write(
        self,
        session,
        guild_id: int,
        settings: PingSettings | None,
        occurrences: list[Occurrence],
        time_zone: str,
        now: datetime,
        complete: bool,
    ) -> bool:
        """Write the reminders in the caller's transaction. Without a ``complete`` calendar the
        waiting ones it does not show are kept: it may only be their week that is missing.
        False (and nothing written) when the choice is no longer ``settings``."""
        # Locked, so that the bot (a manager pressed Save or Turn off) and the worker's pass,
        # which may have waited for the calendar since it read the choice, take turns.
        chosen_at = (
            await session.execute(
                select(CalendarPingSetting.updated_at)
                .where(CalendarPingSetting.guild_id == guild_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if _utc(chosen_at) != (settings.updated_at if settings is not None else None):
            return False
        calendar_rows = ScheduledReminder.calendar_events.is_not(None)
        rows = list(
            (
                await session.execute(
                    select(ScheduledReminder)
                    .where(
                        ScheduledReminder.guild_id == guild_id,
                        calendar_rows,
                        or_(ScheduledReminder.expires_at.is_(None), ScheduledReminder.expires_at > now),
                    )
                    .with_for_update()
                )
            ).scalars()
        )
        # Announced already, or on its way: never written again.
        settled: set[str] = set()
        waiting: list[ScheduledReminder] = []
        for row in rows:
            keys = _json_list(row.calendar_events)
            if not row.is_active or _utc(row.reminder_time) <= now:
                settled.update(keys)
            else:
                waiting.append(row)

        if not complete and settings is not None:
            known = {occurrence.key for occurrence in occurrences}
            occurrences = occurrences + [
                occurrence
                for row in waiting
                for occurrence in stored_occurrences(row.calendar_details)
                if occurrence.key not in known
                and occurrence.slot in settings.events
                and bear_trap_of(occurrence.slot) is None
            ]
        wanted = [occurrence for occurrence in occurrences if occurrence.key not in settled]
        planned = plan_pings(wanted, settings.lead, now, time_zone) if settings is not None else []
        role_names = await self._targets_with_names(session, guild_id, settings.targets) if settings else []

        by_start = {}
        for row in waiting:
            start = _utc(row.expires_at)
            if start in by_start:
                # Two waiting reminders for one moment (an older bot): keep one.
                await session.delete(row)
            else:
                by_start[start] = row
        for ping in planned:
            values = {
                "channel_id": settings.channel_id,
                "reminder_time": ping.reminder_time,
                "role_names_json": json.dumps(role_names),
                "message": ping.message,
                "calendar_events": json.dumps(ping.keys),
                "calendar_details": ping.details,
                "expires_at": ping.start,
                "repeat_every_days": None,
            }
            row = by_start.pop(ping.start, None)
            if row is None:
                session.add(
                    ScheduledReminder(
                        guild_id=guild_id,
                        is_active=True,
                        created_by_user_id=settings.created_by_user_id,
                        **values,
                    )
                )
                continue
            for name, value in values.items():
                current = getattr(row, name)
                if name in ("reminder_time", "expires_at"):
                    current = _utc(current)
                if current != value:
                    setattr(row, name, value)
        # Waiting reminders nobody wants any more (an event taken off, pings turned off).
        for row in by_start.values():
            await session.delete(row)
        await session.execute(
            delete(ScheduledReminder).where(
                ScheduledReminder.guild_id == guild_id,
                calendar_rows,
                ScheduledReminder.is_active.is_(False),
                ScheduledReminder.reminder_time < now - KEEP_FINISHED,
            )
        )
        await session.flush()
        return True

    @staticmethod
    async def _targets_with_names(session, guild_id: int, targets: Sequence[str]) -> list[str]:
        """Role ids as the role's name now: what ``/reminders`` and the site show. A role the
        bot has not recorded keeps its id, which the delivery still finds."""
        ids = [int(target) for target in targets if str(target).isdigit()]
        names: dict[int, str] = {}
        if ids:
            rows = await session.execute(
                select(DiscordRole.role_id, DiscordRole.name).where(
                    and_(DiscordRole.guild_id == guild_id, DiscordRole.role_id.in_(ids))
                )
            )
            names = {int(row.role_id): row.name for row in rows}
        def stored(target: str) -> str:
            if not str(target).isdigit():
                return str(target)
            name = names.get(int(target))
            # A role called "everyone" or "nobody" must not turn into that target.
            if not name or name.strip().casefold().lstrip("@") in {"everyone", "here", NO_PING}:
                return str(target)
            return name

        return [stored(target) for target in targets]
