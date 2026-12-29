"""Guild-level bot configuration service."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, fields
from datetime import date
from functools import lru_cache
from typing import NamedTuple
from collections.abc import Awaitable, Callable, Iterable
from zoneinfo import ZoneInfo, available_timezones

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from db.models import GuildConfiguration
from db.session import DatabaseManager, get_db
from repositories.discord_repositories import GuildConfigurationRepository
from services.time_zones import menu_city, zone_of_offset

logger = logging.getLogger(__name__)

# Settings that can be changed through ``update_for_guild``.
EDITABLE_GUILD_SETTINGS = frozenset(
    {
        "use_random_replies",
        "manager_role_id",
        "gift_code_channel_id",
        "calendar_channel_id",
        "kingdom_id",
        "calendar_last_posted_on",
        "time_zone",
        "translation_languages",
        "update_news_enabled",
        "update_news_channel_id",
        "update_news_last_id",
        "alliance_notice_aid",
        "alliance_notice_name",
        "alliance_notice_channel_id",
        "alliance_notice_last",
        "kvk_post_channel_id",
        "kvk_post_last",
        "translation_skip_channel_ids",
        "gift_panel_channel_id",
        "gift_panel_message_id",
        "gift_quiet_codes",
        "calendar_post_channel_id",
        "calendar_post_message_id",
    }
)

# Timezone of a server that has not chosen one.
DEFAULT_TIME_ZONE = "UTC"


@lru_cache(maxsize=1)
def _time_zone_names() -> dict[str, str]:
    """Every known IANA timezone by its lower-case name."""
    return {name.casefold(): name for name in available_timezones()}


def known_time_zones() -> list[str]:
    """Every timezone name a server can choose, sorted: what a form offers."""
    return sorted(_time_zone_names().values())


def canonical_time_zone(raw: str | None) -> str | None:
    """The IANA name for what a manager typed (``europe/kyiv``, ``New York``, ``Київ``), or None.

    Matching ignores case and treats spaces as underscores; a city alone
    (``Kyiv``) is accepted when exactly one timezone ends with it. ``UTC+2`` and ``GMT+2``
    are two hours ahead of UTC, as whoever types them means (``services.time_zones``).
    """
    text = "_".join(str(raw or "").split()).casefold()
    if not text:
        return None
    names = _time_zone_names()

    def by_city(folded_city: str) -> str | None:
        found = [
            full
            for folded, full in names.items()
            if folded.rsplit("/", 1)[-1] == folded_city and not folded.startswith("etc/")
        ]
        return found[0] if len(found) == 1 else None

    name = names.get(text)
    if name is None and "/" not in text:
        name = by_city(text) or zone_of_offset(str(raw))
    if name is None and (known := menu_city(str(raw))) is not None:
        # The city's own zone where it has one: Seoul, not the Tokyo it shares a clock with.
        name = by_city(known[0].replace(" ", "_").casefold()) or known[1]
    if name is None:
        return None
    try:
        ZoneInfo(name)
    except Exception:
        return None
    return name


def parse_channel_ids(raw: str | None) -> frozenset[int]:
    """The channel ids stored as "123,456"; anything else in the text is left out."""
    return frozenset(int(part) for part in str(raw or "").split(",") if part.strip().isdecimal())


def format_channel_ids(ids: Iterable[int]) -> str | None:
    """Channel ids as they are stored (``parse_channel_ids``); None for no channel."""
    return ",".join(str(channel_id) for channel_id in sorted(set(ids))) or None


class ChannelPost(NamedTuple):
    """Where a message of the bot is."""

    channel_id: int
    message_id: int


@dataclass(frozen=True)
class GuildSettings:
    """Immutable, cache-safe snapshot of a guild's configuration row."""

    guild_id: int
    use_random_replies: bool = False
    manager_role_id: int | None = None
    gift_code_channel_id: int | None = None
    calendar_channel_id: int | None = None
    kingdom_id: int | None = None
    calendar_last_posted_on: date | None = None
    # IANA name the server's reminder times are entered in; None means UTC.
    time_zone: str | None = None
    # Codes of the languages chat is translated between ("en,uk", see
    # ``services.translation_languages``); "" is off, None means never chosen.
    translation_languages: str | None = None
    # Update news (``services.update_news``): posted unless switched off, in the chosen
    # channel or, when none is chosen, the one ``update_news_handler.news_channel`` names.
    update_news_enabled: bool = True
    update_news_channel_id: int | None = None
    # Id of the newest update note this server was given; None before the first one.
    update_news_last_id: str | None = None
    # The alliance whose in-game notice is posted in the server, translated
    # (``handlers.alliance_notices``): its game id and "[TAG] Name", the channel, and the
    # notice posted last.
    alliance_notice_aid: int | None = None
    alliance_notice_name: str | None = None
    alliance_notice_channel_id: int | None = None
    alliance_notice_last: str | None = None
    # Where the news of the server's KvK is posted (``handlers.kvk_posts``), and what was
    # posted last.
    kvk_post_channel_id: int | None = None
    kvk_post_last: str | None = None
    # Channels chat is not translated in ("123,456"); read it as ``translation_skip_channels``.
    translation_skip_channel_ids: str | None = None
    # The gift-code panel in the server (``post_panel`` of ``handlers.gift_members``).
    gift_panel_channel_id: int | None = None
    gift_panel_message_id: int | None = None
    # Codes posted in a row while the server had no account.
    gift_quiet_codes: int = 0
    # The last calendar post, removed when the next one is there.
    calendar_post_channel_id: int | None = None
    calendar_post_message_id: int | None = None

    @property
    def translation_skip_channels(self) -> frozenset[int]:
        """Ids of the channels chat is not translated in."""
        return parse_channel_ids(self.translation_skip_channel_ids)

    @classmethod
    def from_model(cls, model) -> GuildSettings:
        values = {}
        for field in fields(cls):
            values[field.name] = getattr(model, field.name, field.default)
        return cls(**values)


class GuildConfigurationService:
    """Read and update persisted bot configuration for a guild.

    Settings are read on every guild message (translation and AI reply gates), so
    reads are served from a short in-memory cache that is refreshed on every write.
    """

    def __init__(
        self,
        default_use_random_replies: bool = False,
        db_manager: DatabaseManager | None = None,
        cache_ttl_seconds: float = 300.0,
    ):
        self._default_use_random_replies = default_use_random_replies
        self._db_manager = db_manager
        self._cache_ttl_seconds = cache_ttl_seconds
        self._cache: dict[int, tuple[float, GuildSettings]] = {}
        # Bumped by every update: a read that started before an update finished must
        # not put its (old) row back into the cache afterwards.
        self._generations: dict[int, int] = {}
        # (guild, generation) -> the load running for it: callers that miss the cache at
        # the same time (a message's translation and chat gates) share one database read.
        self._loading: dict[tuple[int, int], asyncio.Future] = {}
        self._listeners: list[Callable[[int, set[str]], Awaitable[None]]] = []

    def add_listener(self, listener: Callable[[int, set[str]], Awaitable[None]]) -> None:
        """Call ``listener(guild_id, changed_names)`` after every saved update.

        For what has to follow a setting at once (the web site's member list depends on
        the manager role). A failing listener is logged; the setting stays saved.
        """
        self._listeners.append(listener)

    async def _notify(self, guild_id: int, changed: set[str]) -> None:
        for listener in self._listeners:
            try:
                await listener(guild_id, changed)
            except Exception:
                logger.exception("A settings listener failed for guild %s", guild_id)

    async def _get_db_manager(self):
        return self._db_manager or get_db()

    @staticmethod
    async def get_or_create_guild_configuration(
        session,
        guild_id: int,
        default_use_random_replies: bool = False,
    ):
        repo = GuildConfigurationRepository(session)
        return await repo.get_or_create(guild_id, default_use_random_replies)

    @staticmethod
    async def set_use_random_replies(
        session,
        guild_id: int,
        use_random_replies: bool,
        default_use_random_replies: bool = False,
    ):
        repo = GuildConfigurationRepository(session)
        return await repo.set_random_replies(guild_id, use_random_replies, default_use_random_replies)

    def _cached(self, guild_id: int) -> GuildSettings | None:
        entry = self._cache.get(guild_id)
        if entry is None:
            return None
        stored_at, settings = entry
        if time.monotonic() - stored_at > self._cache_ttl_seconds:
            self._cache.pop(guild_id, None)
            return None
        return settings

    def _remember(self, settings: GuildSettings) -> GuildSettings:
        self._cache[settings.guild_id] = (time.monotonic(), settings)
        return settings

    def invalidate(self, guild_id: int | None = None) -> None:
        """Drop cached settings for one guild, or for all guilds."""
        if guild_id is None:
            self._cache.clear()
        else:
            self._cache.pop(guild_id, None)

    async def _run(self, operation, *, retry_on_integrity_error: bool = False):
        db = await self._get_db_manager()
        runner = getattr(db, "run_in_transaction", None)
        if runner is not None:
            return await runner(operation, retry_on_integrity_error=retry_on_integrity_error)
        async with db.session() as session:
            return await operation(session)

    async def _read(self, operation):
        """Run a read in the autocommit pool: one round trip, no BEGIN or COMMIT.

        Tried once more when the connection turns out to be dead, like the web API's
        reads. A manager without that pool (a test double) runs it as ``_run`` does.
        """
        db = await self._get_db_manager()
        reader = getattr(db, "read_session", None)
        if reader is None:
            return await self._run(operation)
        for last_try in (False, True):
            try:
                async with reader() as session:
                    return await operation(session)
            except DBAPIError as error:
                if last_try or not error.connection_invalidated:
                    raise

    async def _load(self, guild_id: int) -> GuildSettings:
        """Read a guild's row; write one only for a guild that has none yet."""

        async def read(session):
            model = await GuildConfigurationRepository(session).get(guild_id)
            return None if model is None else GuildSettings.from_model(model)

        async def create(session):
            model = await self.get_or_create_guild_configuration(
                session,
                guild_id,
                self._default_use_random_replies,
            )
            return GuildSettings.from_model(model)

        settings = await self._read(read)
        if settings is None:
            # A concurrent first message in the same guild can race the insert.
            settings = await self._run(create, retry_on_integrity_error=True)
        return settings

    async def get_or_create_for_guild(self, guild_id: int) -> GuildSettings:
        cached = self._cached(guild_id)
        if cached is not None:
            return cached

        generation = self._generations.get(guild_id, 0)
        # Keyed by generation too: a caller that comes after an update must not be
        # handed the row a load read before it.
        key = (guild_id, generation)
        running = self._loading.get(key)
        if running is None:

            async def load() -> GuildSettings:
                settings = await self._load(guild_id)
                if self._generations.get(guild_id, 0) == generation:
                    self._remember(settings)
                return settings

            def finished(task: asyncio.Future) -> None:
                self._loading.pop(key, None)
                if not task.cancelled():
                    # Its callers got the error; nobody else is waiting for it.
                    task.exception()

            running = self._loading[key] = asyncio.ensure_future(load())
            running.add_done_callback(finished)
        # One caller giving up (its message handler cancelled) does not stop the others' load.
        return await asyncio.shield(running)

    async def get_settings(self, guild_id: int) -> GuildSettings:
        """Alias of ``get_or_create_for_guild`` for readability at call sites."""
        return await self.get_or_create_for_guild(guild_id)

    async def update_for_guild(self, guild_id: int, **changes) -> GuildSettings:
        """Update one or more editable settings and refresh the cache."""
        unknown = set(changes) - EDITABLE_GUILD_SETTINGS
        if unknown:
            raise ValueError(f"Unknown guild settings: {', '.join(sorted(unknown))}")

        async def operation(session):
            model = await self.get_or_create_guild_configuration(
                session,
                guild_id,
                self._default_use_random_replies,
            )
            for name, value in changes.items():
                setattr(model, name, value)
            await session.flush()
            return GuildSettings.from_model(model)

        generation = self._generations.get(guild_id, 0) + 1
        self._generations[guild_id] = generation
        self.invalidate(guild_id)
        try:
            settings = await self._run(operation, retry_on_integrity_error=True)
        finally:
            # Another update of this guild ran meanwhile: under READ COMMITTED our row
            # can miss the column it changed, so no result of the two is safe to cache.
            overlapped = self._generations.get(guild_id, 0) != generation
            # Again after the write: reads that began during it carry the old row.
            self._generations[guild_id] = self._generations.get(guild_id, 0) + 1
        if overlapped:
            self.invalidate(guild_id)
        else:
            self._remember(settings)
        await self._notify(guild_id, set(changes))
        return settings

    async def claim_update_news(self, guild_id: int, seen_id: str | None, new_id: str | None) -> bool:
        """Move a guild's update-news marker from ``seen_id`` to ``new_id``.

        False when the marker is no longer ``seen_id``: another instance of the bot
        moved it first, and the news it claimed must not be posted twice.
        """
        return await self._claim(guild_id, "update_news_last_id", seen_id, new_id)

    async def claim_alliance_notice(self, guild_id: int, seen: str | None, new: str | None) -> bool:
        """The same for the marker of the alliance notice posted last."""
        return await self._claim(guild_id, "alliance_notice_last", seen, new)

    async def claim_kvk_post(self, guild_id: int, seen: str | None, new: str | None) -> bool:
        """The same for the marker of the KvK news posted last."""
        return await self._claim(guild_id, "kvk_post_last", seen, new)

    async def _claim(self, guild_id: int, marker: str, seen: str | None, new: str | None) -> bool:
        async def operation(session):
            await self.get_or_create_guild_configuration(session, guild_id, self._default_use_random_replies)
            return await GuildConfigurationRepository(session).move_marker(guild_id, marker, seen, new)

        return bool(await self._write_uncached(guild_id, operation))

    async def record_calendar_post(
        self, guild_id: int, *, post: ChannelPost, replaces: ChannelPost | None, day: date, kingdom: int
    ) -> ChannelPost | None:
        """Remember the calendar ``post`` of ``day`` in the place of ``replaces``, the one the
        caller has just read; returns the post that is remembered now.

        When that is another one, the caller deletes its own. The bot posts when the settings
        change and the worker every day, so the other process may have saved a post since the
        read, a newer one (then ``post``, saved late, may have been replaced and deleted
        already), or the day's post for settings that changed while ``post`` was on its way.
        A post for such older settings is otherwise remembered, so that the next one takes its
        place, but the day is not done with it.
        """

        async def operation(session):
            row = await GuildConfigurationRepository(session).get(guild_id, for_update=True)
            if row is None:
                row = await self.get_or_create_guild_configuration(session, guild_id, self._default_use_random_replies)
            remembered = None
            if row.calendar_post_channel_id and row.calendar_post_message_id:
                remembered = ChannelPost(row.calendar_post_channel_id, row.calendar_post_message_id)
            current = (row.calendar_channel_id, row.kingdom_id) == (post.channel_id, kingdom)
            done = row.calendar_last_posted_on is not None and row.calendar_last_posted_on >= day
            if remembered not in (post, replaces):
                return remembered
            # Discord's ids grow with time.
            if remembered is not None and (remembered.message_id > post.message_id or (done and not current)):
                return remembered
            row.calendar_post_channel_id, row.calendar_post_message_id = post
            if current:
                row.calendar_last_posted_on = day
            await session.flush()
            return post

        return await self._write_uncached(guild_id, operation)

    async def _write_uncached(self, guild_id: int, operation):
        """Run a write whose result is no whole row: the next read goes to the database."""
        self._generations[guild_id] = self._generations.get(guild_id, 0) + 1
        self.invalidate(guild_id)
        try:
            return await self._run(operation, retry_on_integrity_error=True)
        finally:
            self._generations[guild_id] = self._generations.get(guild_id, 0) + 1
            self.invalidate(guild_id)

    async def set_use_random_replies_for_guild(self, guild_id: int, use_random_replies: bool) -> GuildSettings:
        return await self.update_for_guild(guild_id, use_random_replies=use_random_replies)

    async def list_all(self) -> list[GuildSettings]:
        """Return every stored guild configuration, read fresh; the cache is refilled
        from it (background jobs, and the bot's start)."""

        async def operation(session):
            result = await session.execute(select(GuildConfiguration))
            return [GuildSettings.from_model(model) for model in result.scalars().all()]

        generations = dict(self._generations)
        settings = await self._read(operation)
        for item in settings:
            if self._generations.get(item.guild_id, 0) == generations.get(item.guild_id, 0):
                self._remember(item)
        return settings
