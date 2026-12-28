import asyncio
import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, UTC
from itertools import count
from typing import TypeVar
from collections.abc import Awaitable, Callable, Collection

from sqlalchemy import and_, select, update

from db.models import ScheduledReminder
from db.session import DatabaseManager
from services.left_guilds import bot_has_left

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Reminders that could not be delivered within this window are reported as missed
# instead of firing late (for example after the bot was offline).
DEFAULT_GRACE_PERIOD = timedelta(minutes=30)
MAX_ERROR_LENGTH = 500
FEED_TIMEOUT_SECONDS = 30
# A pass waits this long for the feeders, then posts what is due while they go on.
FEED_WAIT_SECONDS = 3.0
EXPIRED_REASON = "Missed: its event had already started when it could be posted."

# Something that writes reminders before a pass picks the due ones (the calendar pings):
# called with the moment of the pass. Its errors are logged and never stop the pass.
Feeder = Callable[[datetime], Awaitable[object]]


@dataclass(frozen=True)
class ScheduledEvent:
    """A Discord reminder; event_time is its trigger time, not the original event time."""

    id: int | None
    event_time: datetime
    role_names: list[str]
    message: str
    repeat_every_days: int | None = None
    channel_id: int | None = None
    guild_id: int | None = None
    created_by_user_id: int | None = None
    last_sent_at: datetime | None = None
    last_error: str | None = None
    # Not posted at or after this moment: a calendar ping is useless once its event started.
    expires_at: datetime | None = None
    # A ping the bot made from the server's calendar pings (``calendar_ping_service``).
    from_calendar: bool = False
    # What a calendar ping's post shows (JSON, ``calendar_ping_service.ping_details``).
    calendar_details: str | None = None

    @property
    def is_recurring(self) -> bool:
        """Return whether this reminder repeats after it fires."""
        return self.repeat_every_days is not None


@dataclass(frozen=True)
class DueReminders:
    """Result of one scheduler pickup.

    ``due`` must be delivered and then reported with ``record_delivery``. ``missed``
    reminders were already deactivated (one-time) or advanced (recurring) because
    they were overdue by more than the grace window; they must not be posted.
    """

    due: list[ScheduledEvent] = field(default_factory=list)
    missed: list[ScheduledEvent] = field(default_factory=list)


@dataclass(frozen=True)
class PostedPing:
    """An event ping still in its channel although its events are over (``posts_to_remove``)."""

    reminder_id: int
    channel_id: int
    message_id: int
    # When it should have been removed.
    due_at: datetime


class IEventSchedulerService(ABC):
    """Interface for event scheduling - Interface Segregation Principle."""

    @abstractmethod
    async def schedule_event(
        self,
        channel_id: int,
        event_time: datetime,
        role_names: list[str],
        message: str,
        repeat_every_days: int | None = None,
        *,
        guild_id: int | None = None,
        created_by_user_id: int | None = None,
    ) -> bool:
        """Schedule a new event."""
        pass

    @abstractmethod
    async def get_events_for_channel(self, channel_id: int) -> list[ScheduledEvent]:
        """Get all events for a specific channel."""
        pass

    @abstractmethod
    async def claim_due_events(
        self,
        grace: timedelta = DEFAULT_GRACE_PERIOD,
        delivered: Collection[tuple[int, datetime]] = (),
    ) -> DueReminders:
        """Return reminders that should be sent now; overdue ones are marked missed. The
        ``delivered`` occurrences (id, time) are neither."""
        pass

    @abstractmethod
    async def record_delivery(
        self,
        event: ScheduledEvent,
        *,
        delivered: bool,
        error: str | None = None,
        retry: bool = False,
        deactivate: bool = False,
        message_id: int | None = None,
        remove_at: datetime | None = None,
    ) -> bool:
        """Record one delivery attempt for a claimed occurrence."""
        pass

    @abstractmethod
    async def posts_to_remove(self, limit: int) -> list[PostedPing]:
        """Event pings whose posts should be gone by now, the oldest first."""
        pass

    @abstractmethod
    async def forget_post(self, post: PostedPing) -> None:
        """The post is removed, or cannot be: do not try it again."""
        pass

    @abstractmethod
    async def cancel_event(self, channel_id: int, event_id: int) -> bool:
        """Cancel an active reminder by its stable ID within the channel."""
        pass

    @abstractmethod
    async def update_event(
        self,
        channel_id: int,
        event_id: int,
        event_time: datetime,
        message: str,
        repeat_every_days: int | None = None,
        *,
        role_names: list[str] | None = None,
    ) -> bool:
        """Update an active reminder without changing its ID; its targets change only when given."""
        pass


class EventSchedulerService(IEventSchedulerService):
    """Service responsible for scheduling and managing timed events.

    Delivery is two-phase: ``claim_due_events`` selects what is due without
    consuming it, the caller posts the reminder, and ``record_delivery`` advances
    (recurring) or deactivates (one-time) the reminder only after the attempt. A
    transient failure keeps the occurrence due, so it is retried on the next pass
    until the grace window expires and it is recorded as missed.
    """

    def __init__(
        self,
        db_manager: DatabaseManager | None = None,
        now_provider: Callable[[], datetime] | None = None,
    ):
        """Initialize the event scheduler."""
        self._db_manager = db_manager
        self._now_provider = now_provider or (lambda: datetime.now(UTC))
        self._scheduled_events: dict[int, list[ScheduledEvent]] = {}
        self._event_ids = count(1)
        self._feeders: list[Feeder] = []
        self._feeding: asyncio.Task | None = None
        logger.info("EventSchedulerService initialized")

    def add_feeder(self, feeder: Feeder) -> None:
        """Run ``feeder`` with every ``claim_due_events``.

        A feeder writes reminders of its own into the same table (the calendar pings do),
        so whoever runs the scheduler delivers them with every other reminder: one loop,
        one delivery path, one record of what was sent.
        """
        self._feeders.append(feeder)

    async def _feed(self, now: datetime) -> None:
        """Run the feeders, for ``FEED_WAIT_SECONDS`` at most ahead of the due reminders: a
        source that does not answer must not make them late. A run that takes longer goes on
        in the background, and no second one starts beside it."""
        if not self._feeders or (self._feeding is not None and not self._feeding.done()):
            return
        self._feeding = asyncio.create_task(self._run_feeders(now))
        await asyncio.wait({self._feeding}, timeout=FEED_WAIT_SECONDS)

    async def close(self) -> None:
        """Stop a feeders' run that is still going (before the database closes)."""
        if self._feeding is not None and not self._feeding.done():
            self._feeding.cancel()
            await asyncio.wait({self._feeding})

    async def _run_feeders(self, now: datetime) -> None:
        for feeder in list(self._feeders):
            try:
                await asyncio.wait_for(feeder(now), timeout=FEED_TIMEOUT_SECONDS)
            except TimeoutError:
                logger.warning("A reminder feeder took longer than %ss; skipped this pass", FEED_TIMEOUT_SECONDS)
            except Exception:
                logger.exception("A reminder feeder failed; the reminders already saved are still delivered")

    async def _any_due(self, now: datetime) -> bool:
        """Whether a pass has anything to claim: one read, where the claim is a transaction."""
        read_session = getattr(self._db_manager, "read_session", None)
        if read_session is None:
            return True
        async with read_session() as session:
            found = await session.execute(
                select(ScheduledReminder.id)
                .where(
                    ScheduledReminder.is_active.is_(True),
                    ScheduledReminder.reminder_time <= now,
                    ~bot_has_left(ScheduledReminder.guild_id),
                )
                .limit(1)
            )
            return found.first() is not None

    async def _transaction(self, operation: Callable[[object], Awaitable[T]]) -> T:
        """Run ``operation`` in a retried transaction when the manager supports it."""
        run_in_transaction = getattr(self._db_manager, "run_in_transaction", None)
        if run_in_transaction is not None:
            return await run_in_transaction(operation)
        async with self._db_manager.session() as session:
            return await operation(session)

    async def schedule_event(
        self,
        channel_id: int,
        event_time: datetime,
        role_names: list[str],
        message: str,
        repeat_every_days: int | None = None,
        *,
        guild_id: int | None = None,
        created_by_user_id: int | None = None,
    ) -> bool:
        """
        Schedule a new event.

        Args:
            channel_id: Discord channel ID
            event_time: When to trigger the event (UTC)
            role_names: List of role names to ping ("everyone" pings @everyone)
            message: Message to send with the ping
            repeat_every_days: Optional recurrence interval in days
            guild_id: Discord guild that owns the channel
            created_by_user_id: Discord user who created the reminder

        Returns:
            True if scheduled successfully
        """
        event_time = self._ensure_utc(event_time)
        if not self._valid_schedule(event_time, message, repeat_every_days):
            return False

        if self._db_manager:

            async def insert(session) -> None:
                session.add(
                    ScheduledReminder(
                        guild_id=guild_id,
                        channel_id=channel_id,
                        reminder_time=event_time,
                        role_names_json=json.dumps(role_names),
                        message=message,
                        repeat_every_days=repeat_every_days,
                        is_active=True,
                        created_by_user_id=created_by_user_id,
                    )
                )
                await session.flush()

            await self._transaction(insert)
            logger.info(f"Persisted event for channel {channel_id} at {event_time}: {message[:50]}...")
            return True

        self._scheduled_events.setdefault(channel_id, []).append(
            ScheduledEvent(
                id=next(self._event_ids),
                event_time=event_time,
                role_names=list(role_names),
                message=message,
                repeat_every_days=repeat_every_days,
                channel_id=channel_id,
                guild_id=guild_id,
                created_by_user_id=created_by_user_id,
            )
        )
        self._scheduled_events[channel_id].sort(key=lambda event: event.event_time)
        logger.info(f"Event scheduled for channel {channel_id} at {event_time}: {message[:50]}...")
        return True

    async def get_events_for_channel(self, channel_id: int) -> list[ScheduledEvent]:
        """Return the channel's active reminders ordered by their next trigger time."""
        if self._db_manager:

            async def load(session) -> list[ScheduledEvent]:
                result = await session.execute(
                    select(ScheduledReminder)
                    .where(
                        and_(
                            ScheduledReminder.channel_id == channel_id,
                            ScheduledReminder.is_active.is_(True),
                        )
                    )
                    .order_by(ScheduledReminder.reminder_time)
                )
                return [self._event_from_model(reminder) for reminder in result.scalars().all()]

            return await self._transaction(load)

        return self._scheduled_events.get(channel_id, []).copy()

    async def claim_due_events(
        self,
        grace: timedelta = DEFAULT_GRACE_PERIOD,
        delivered: Collection[tuple[int, datetime]] = (),
    ) -> DueReminders:
        """Select due reminders without consuming them.

        Occurrences overdue by more than ``grace`` are not returned for delivery:
        one-time reminders are deactivated and recurring reminders advance to their
        next future occurrence, both with a ``last_error`` explaining the miss. A
        recurring reminder whose latest occurrence is still within ``grace`` is
        returned once for that occurrence; older missed occurrences are skipped.

        ``delivered``: occurrences that were posted while ``record_delivery`` failed. They are
        left as they are until it works: they are not due again, and were not missed.
        """
        now = self._now()
        if self._db_manager:
            await self._feed(now)
            if not await self._any_due(now):
                return DueReminders()

            async def claim(session) -> DueReminders:
                result = await session.execute(
                    select(ScheduledReminder)
                    .where(
                        and_(
                            ScheduledReminder.is_active.is_(True),
                            ScheduledReminder.reminder_time <= now,
                            # They wait for the bot to be added again.
                            ~bot_has_left(ScheduledReminder.guild_id),
                        )
                    )
                    .order_by(ScheduledReminder.reminder_time)
                    # READ COMMITTED: lock the rows this pass may rewrite (missed or
                    # skipped occurrences) so a concurrent edit is not overwritten.
                    .with_for_update()
                )
                due, missed = [], []
                for reminder in result.scalars().all():
                    event = self._event_from_model(reminder)
                    occurrence = self._latest_occurrence(event, now)
                    if (event.id, occurrence) in delivered:
                        continue
                    if event.expires_at is not None and now >= event.expires_at:
                        # Its event started already (the bot was away): a late ping helps nobody.
                        changes = {"is_active": False, "last_error": EXPIRED_REASON}
                        for name, value in changes.items():
                            setattr(reminder, name, value)
                        missed.append(self._apply_changes(event, changes))
                        continue
                    # Until its event starts, a calendar ping is late but still of use.
                    if event.expires_at is None and now - occurrence > grace:
                        changes = self._missed_changes(event, occurrence, now, grace)
                        for name, value in changes.items():
                            setattr(reminder, name, value)
                        missed.append(self._apply_changes(event, changes))
                        continue
                    if occurrence != event.event_time:
                        # Skip earlier missed occurrences; deliver only the latest one.
                        reminder.reminder_time = occurrence
                    due.append(replace(event, event_time=occurrence))
                return DueReminders(due=due, missed=missed)

            return await self._transaction(claim)

        due, missed = [], []
        for channel_id, events in list(self._scheduled_events.items()):
            remaining = []
            for event in events:
                if event.event_time > now:
                    remaining.append(event)
                    continue
                occurrence = self._latest_occurrence(event, now)
                if (event.id, occurrence) in delivered:
                    remaining.append(event)
                    continue
                if now - occurrence > grace:
                    changes = self._missed_changes(event, occurrence, now, grace)
                    updated = self._apply_changes(event, changes)
                    missed.append(updated)
                    if changes.get("is_active", True):
                        remaining.append(updated)
                    continue
                event = replace(event, event_time=occurrence)
                remaining.append(event)
                due.append(event)
            remaining.sort(key=lambda item: item.event_time)
            self._scheduled_events[channel_id] = remaining
            self._cleanup_channel(channel_id)
        return DueReminders(due=due, missed=missed)

    async def record_delivery(
        self,
        event: ScheduledEvent,
        *,
        delivered: bool,
        error: str | None = None,
        retry: bool = False,
        deactivate: bool = False,
        message_id: int | None = None,
        remove_at: datetime | None = None,
    ) -> bool:
        """Record an attempt for the occurrence returned by ``claim_due_events``.

        ``delivered`` sets ``last_sent_at``; ``error`` is stored as ``last_error``
        (it may be a warning for a delivered reminder). A non-retryable outcome
        advances or deactivates the reminder; ``retry=True`` keeps it due, and
        ``deactivate=True`` stops even a recurring reminder (its channel is gone).
        Returns False when the reminder was cancelled or edited meanwhile, in
        which case the newer state is left untouched.

        ``message_id`` and ``remove_at`` are for an event ping: the message it was posted
        as, and when that is removed (``posts_to_remove``). A reminder somebody wrote has
        neither: its post stays.
        """
        if event.id is None:
            return False
        now = self._now()
        error = error[:MAX_ERROR_LENGTH] if error else None
        changes: dict = {"last_error": error}
        if delivered:
            changes["last_sent_at"] = now
        if deactivate:
            changes["is_active"] = False
        elif delivered or not retry:
            if event.is_recurring:
                changes["reminder_time"] = self._next_recurring_time(event, now)
            else:
                changes["is_active"] = False

        if self._db_manager:

            async def record(session) -> bool:
                # FOR UPDATE: under READ COMMITTED an edit or cancel committed between
                # this check and the write below would otherwise be overwritten.
                reminder = (
                    await session.execute(
                        select(ScheduledReminder).where(ScheduledReminder.id == event.id).with_for_update()
                    )
                ).scalar_one_or_none()
                if reminder is not None and reminder.calendar_events is not None and message_id and remove_at:
                    # Also for a ping cancelled while it was being posted: it is in the channel.
                    reminder.post_message_id, reminder.delete_post_at = message_id, remove_at
                if (
                    reminder is None
                    or not reminder.is_active
                    or self._ensure_utc(reminder.reminder_time) != event.event_time
                ):
                    return False
                for name, value in changes.items():
                    setattr(reminder, name, value)
                return True

            return await self._transaction(record)

        channel_id = event.channel_id
        events = self._scheduled_events.get(channel_id, []) if channel_id is not None else []
        for index, current in enumerate(events):
            if current.id == event.id and current.event_time == event.event_time:
                if changes.get("is_active", True):
                    events[index] = self._apply_changes(current, changes)
                else:
                    events.pop(index)
                events.sort(key=lambda item: item.event_time)
                self._cleanup_channel(channel_id)
                return True
        return False

    async def posts_to_remove(self, limit: int) -> list[PostedPing]:
        if not self._db_manager:
            return []
        now = self._now()

        async def load(session) -> list[PostedPing]:
            rows = await session.execute(
                select(
                    ScheduledReminder.id,
                    ScheduledReminder.channel_id,
                    ScheduledReminder.post_message_id,
                    ScheduledReminder.delete_post_at,
                )
                .where(
                    ScheduledReminder.delete_post_at <= now,
                    ScheduledReminder.post_message_id.is_not(None),
                    ScheduledReminder.calendar_events.is_not(None),
                    ~bot_has_left(ScheduledReminder.guild_id),
                )
                .order_by(ScheduledReminder.delete_post_at)
                .limit(limit)
            )
            return [
                PostedPing(row.id, int(row.channel_id), int(row.post_message_id), self._ensure_utc(row.delete_post_at))
                for row in rows
            ]

        read_session = getattr(self._db_manager, "read_session", None)
        if read_session is None:
            return await self._transaction(load)
        async with read_session() as session:
            return await load(session)

    async def forget_post(self, post: PostedPing) -> None:
        if not self._db_manager:
            return

        async def forget(session) -> None:
            await session.execute(
                update(ScheduledReminder)
                .where(ScheduledReminder.id == post.reminder_id, ScheduledReminder.post_message_id == post.message_id)
                .values(post_message_id=None, delete_post_at=None)
            )

        await self._transaction(forget)

    async def cancel_event(self, channel_id: int, event_id: int) -> bool:
        """Cancel by stable ID so reordered or outdated lists cannot target another event."""
        if self._db_manager:

            async def cancel(session) -> bool:
                result = await session.execute(
                    update(ScheduledReminder)
                    .where(
                        ScheduledReminder.id == event_id,
                        ScheduledReminder.channel_id == channel_id,
                        ScheduledReminder.is_active.is_(True),
                    )
                    # Without its error: an ended reminder that has one was given up on.
                    .values(is_active=False, last_error=None)
                    .returning(ScheduledReminder.id)
                )
                return result.scalar_one_or_none() is not None

            return await self._transaction(cancel)

        events = self._scheduled_events.get(channel_id, [])
        for index, event in enumerate(events):
            if event.id == event_id:
                events.pop(index)
                self._cleanup_channel(channel_id)
                return True
        return False

    async def update_event(
        self,
        channel_id: int,
        event_id: int,
        event_time: datetime,
        message: str,
        repeat_every_days: int | None = None,
        *,
        role_names: list[str] | None = None,
    ) -> bool:
        """Update a channel's active reminder, preserving its identity.

        Its mention targets stay unless ``role_names`` is given: an editor who may not
        ping them saves the reminder with fewer targets.
        """
        event_time = self._ensure_utc(event_time)
        if not self._valid_schedule(event_time, message, repeat_every_days):
            return False
        changes = {"reminder_time": event_time, "message": message, "repeat_every_days": repeat_every_days}
        if role_names is not None:
            changes["role_names_json"] = json.dumps(list(role_names))
        if self._db_manager:

            async def edit(session) -> bool:
                result = await session.execute(
                    update(ScheduledReminder)
                    .where(
                        ScheduledReminder.id == event_id,
                        ScheduledReminder.channel_id == channel_id,
                        ScheduledReminder.is_active.is_(True),
                    )
                    .values(**changes)
                    .returning(ScheduledReminder.id)
                )
                return result.scalar_one_or_none() is not None

            return await self._transaction(edit)
        events = self._scheduled_events.get(channel_id, [])
        for index, event in enumerate(events):
            if event.id == event_id:
                events[index] = replace(
                    event,
                    event_time=event_time,
                    message=message,
                    repeat_every_days=repeat_every_days,
                    role_names=list(role_names) if role_names is not None else event.role_names,
                )
                events.sort(key=lambda item: item.event_time)
                return True
        return False

    def _cleanup_channel(self, channel_id: int | None) -> None:
        if channel_id is not None and not self._scheduled_events.get(channel_id, True):
            del self._scheduled_events[channel_id]

    def _valid_schedule(self, event_time: datetime, message: str, repeat_every_days: int | None) -> bool:
        return (
            event_time > self._now()
            and bool(message.strip())
            and len(message) <= 1900
            and (repeat_every_days is None or 1 <= repeat_every_days <= 365)
        )

    def _missed_changes(
        self,
        event: ScheduledEvent,
        occurrence: datetime,
        now: datetime,
        grace: timedelta,
    ) -> dict:
        """Row changes for an occurrence that is too late to post."""
        minutes = int(grace.total_seconds() // 60)
        due = occurrence.strftime("%Y-%m-%d %H:%M UTC")
        reason = (
            f"Missed: not delivered within {minutes} minutes of {due} "
            "(bot offline or Discord unavailable)."
        )
        if event.is_recurring:
            return {"reminder_time": self._next_recurring_time(event, now), "last_error": reason}
        return {"is_active": False, "last_error": reason}

    @staticmethod
    def _apply_changes(event: ScheduledEvent, changes: dict) -> ScheduledEvent:
        """Apply row changes (column names) to the in-memory event shape."""
        public = {key: value for key, value in changes.items() if key != "is_active"}
        if "reminder_time" in public:
            public["event_time"] = public.pop("reminder_time")
        return replace(event, **public)

    @staticmethod
    def _latest_occurrence(event: ScheduledEvent, now: datetime) -> datetime:
        """Latest trigger time that is not in the future (the stored time for one-time events)."""
        if event.repeat_every_days is None or event.event_time > now:
            return event.event_time
        interval = timedelta(days=event.repeat_every_days)
        return event.event_time + interval * ((now - event.event_time) // interval)

    def _next_recurring_time(self, event: ScheduledEvent, current_time: datetime) -> datetime:
        """Calculate the next future trigger time for a recurring event."""
        if event.repeat_every_days is None:
            return event.event_time

        interval = timedelta(days=event.repeat_every_days)
        next_time = event.event_time + interval
        if next_time <= current_time:
            next_time += interval * ((current_time - next_time) // interval + 1)
        return next_time

    def _event_from_model(self, reminder: ScheduledReminder) -> ScheduledEvent:
        """Convert a persisted reminder row into the scheduler event shape."""
        try:
            role_names = json.loads(reminder.role_names_json)
            if not isinstance(role_names, list):
                role_names = ["everyone"]
        except (TypeError, json.JSONDecodeError):
            role_names = ["everyone"]

        from_calendar = getattr(reminder, "calendar_events", None) is not None
        last_sent_at = getattr(reminder, "last_sent_at", None)
        expires_at = getattr(reminder, "expires_at", None)
        return ScheduledEvent(
            id=reminder.id,
            event_time=self._ensure_utc(reminder.reminder_time),
            role_names=[str(role_name) for role_name in role_names],
            message=reminder.message,
            # The ping before one start: a repeat set on it once would ping for good.
            repeat_every_days=None if from_calendar else reminder.repeat_every_days,
            channel_id=reminder.channel_id,
            guild_id=getattr(reminder, "guild_id", None),
            created_by_user_id=getattr(reminder, "created_by_user_id", None),
            last_sent_at=self._ensure_utc(last_sent_at) if last_sent_at else None,
            last_error=getattr(reminder, "last_error", None),
            expires_at=self._ensure_utc(expires_at) if expires_at else None,
            from_calendar=from_calendar,
            calendar_details=getattr(reminder, "calendar_details", None),
        )

    def _now(self) -> datetime:
        """Return timezone-aware UTC now."""
        now = self._now_provider()
        return self._ensure_utc(now)

    @staticmethod
    def _ensure_utc(value: datetime) -> datetime:
        """Return a timezone-aware UTC datetime."""
        now = value
        if now.tzinfo is None:
            return now.replace(tzinfo=UTC)
        return now.astimezone(UTC)
