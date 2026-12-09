"""Redis in tests: fakeredis in memory, never a real server."""

import fakeredis

from services.site_jobs import KEY_PREFIX, Job, SiteJobQueue


def fake_redis() -> fakeredis.FakeAsyncRedis:
    """An empty Redis of its own, answering text as the real client is set up to."""
    return fakeredis.FakeAsyncRedis(decode_responses=True)


def queue_for(db) -> SiteJobQueue:
    """One job queue per test database: every app a test makes over that database shares it."""
    queue = getattr(db, "site_job_queue", None)
    if queue is None:
        queue = db.site_job_queue = SiteJobQueue(fake_redis())
    return queue


async def all_jobs(queue: SiteJobQueue) -> list[Job]:
    """Every job the queue holds, oldest first."""
    redis = queue._redis
    ids = sorted([int(key.rsplit(":", 1)[1]) async for key in redis.scan_iter(f"{KEY_PREFIX}job:*")])
    return [job for job in [await queue.get(job_id) for job_id in ids] if job is not None]


async def backdate(queue: SiteJobQueue, job_id, **moments) -> None:
    """Move a job's ``created_at`` / ``started_at`` into the past (``moments``: name -> datetime)."""
    await queue._redis.hset(
        f"{KEY_PREFIX}job:{job_id}", mapping={name: value.isoformat() for name, value in moments.items()}
    )
