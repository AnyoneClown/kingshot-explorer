"""Game data for a server's pages: the calendar, KvK and rankings, for every member.

The site does not ask the game: it serves the copy the bot saved and, when that is missing
or old, asks the bot for a new one (a ``game.refresh`` job). The page shows what it got and
asks again while ``refreshing`` is true (services/game_snapshots.py).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from fastapi import Request
from redis.exceptions import RedisError

from api import queries
from api.deps import signed_in
from api.jobs import QueueUnavailable, job_queue
from api.reads import always, read
from api.schemas import GameData
from services import game_snapshots
from services.site_jobs import GAME_REFRESH, JobRefused

logger = logging.getLogger(__name__)

# How long a server's kingdom and time zone are kept in memory (api/cache.py). A change made
# on the site forgets them at once; one made with /settings in Discord shows within this.
GAME_FACTS_SECONDS = 30.0
# The longest a fresh copy of game data is kept in memory; never past the moment it goes stale.
SNAPSHOT_SECONDS = 60.0


async def game_data(request: Request, key: str | None, *, kingdom: int | None, time_zone: str) -> GameData:
    if key is None:
        return GameData(kingdom=kingdom, time_zone=time_zone)
    now = datetime.now(UTC)
    request_payload = game_snapshots.request_for(key) or {}

    async def load(session):
        # In a tuple: ``read`` answers 404 for None, and a missing copy is no 404.
        return (await game_snapshots.read_snapshot(session, key),)

    def keep_for(found) -> float:
        # Only a fresh copy is kept, and not past the moment it goes stale.
        snapshot = found[0]
        if snapshot is None or not snapshot.is_fresh(datetime.now(UTC)):
            return 0.0
        left = (snapshot.fetched_at + game_snapshots.ttl_of(key) - datetime.now(UTC)).total_seconds()
        return min(SNAPSHOT_SECONDS, left)

    (snapshot,) = await request.app.state.kept.get(
        ("snapshot", key), lambda: read(request, lambda session: always(load(session))), keep_for
    )
    answer = GameData(
        kingdom=kingdom,
        time_zone=time_zone,
        data=snapshot.payload if snapshot is not None else None,
        fetched_at=snapshot.fetched_at if snapshot is not None else None,
    )
    if snapshot is not None and snapshot.is_fresh(now):
        return answer
    if snapshot is not None and snapshot.failed_recently(now):
        answer.error = snapshot.error
        return answer
    try:
        jobs = job_queue(request)
        # An open job for the same copy is not asked twice.
        if not await jobs.has_open(GAME_REFRESH, request_payload):
            await jobs.enqueue(
                GAME_REFRESH, user_id=signed_in(request).id, guild_id=request.state.server.id, payload=request_payload
            )
    except JobRefused:
        # Too many requests are waiting for the bot: this one was not added to them.
        answer.error = "busy"
        return answer
    except (QueueUnavailable, RedisError):
        # The copy there is still answers; a new one waits until the bot can be asked. Not
        # "busy": nobody's requests are to blame, and waiting for them would not help.
        logger.warning("Could not ask for fresh game data: the job queue is unavailable")
        answer.error = "queue_down"
        return answer
    answer.refreshing = True
    return answer


async def server_game_facts(request: Request) -> tuple[int | None, str]:
    """The server's kingdom and time zone, kept for ``GAME_FACTS_SECONDS``."""
    guild_id = request.state.server.id
    return await request.app.state.kept.get(
        ("facts", guild_id),
        lambda: read(request, lambda session: always(queries.get_game_facts(session, guild_id))),
        lambda _: GAME_FACTS_SECONDS,
    )
