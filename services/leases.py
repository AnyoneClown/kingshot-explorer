"""Redis for the bot, the worker and the site: the connection, and a lease that lets one
process at a time run the scheduled work.

The worker (``worker.py``) runs the gift-code polling and redemption, the reminders, the
daily calendar post and the update news. Two workers at once (a second container, an
old one that has not stopped yet) would post every reminder twice, so the worker holds
``Lease("worker")`` while it runs them: a Redis key with its own token that expires
unless it is renewed. A worker that cannot take it waits; one that loses it stops.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
import uuid
from collections.abc import Awaitable, Callable

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

KEY_PREFIX = "ds:lease:"


def connect(url: str) -> Redis:
    """A client for ``url`` that reads and writes text. It connects on first use."""
    return Redis.from_url(url, decode_responses=True, health_check_interval=30, socket_timeout=10)


class Lease:
    """At most one holder at a time, for at most ``ttl_seconds`` without a renewal."""

    def __init__(self, redis, name: str, *, ttl_seconds: float = 60.0, token: str | None = None):
        self._redis = redis
        self.name = name
        self.key = f"{KEY_PREFIX}{name}"
        self.ttl_seconds = ttl_seconds
        # Says who holds it to whoever looks at the key: host, process, and a random part.
        self.token = token or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self._held_until: float | None = None

    @property
    def _ttl_ms(self) -> int:
        return int(self.ttl_seconds * 1000)

    async def acquire(self) -> bool:
        """Take the lease when nobody holds it (or this holder does already)."""
        started = time.monotonic()
        if await self._redis.set(self.key, self.token, nx=True, px=self._ttl_ms):
            self._held_until = started + self.ttl_seconds
            return True
        return await self.renew()

    async def renew(self) -> bool:
        """Extend the lease; False when another holder has it (or nobody does any more)."""
        started = time.monotonic()

        async def operation(pipe) -> bool:
            if await pipe.get(self.key) != self.token:
                return False
            pipe.multi()
            pipe.pexpire(self.key, self._ttl_ms)
            return True

        renewed = bool(await self._redis.transaction(operation, self.key, value_from_callable=True))
        self._held_until = started + self.ttl_seconds if renewed else None
        return renewed

    async def release(self) -> None:
        """Give the lease up at once, if this holder has it, so the next worker need not wait."""

        async def operation(pipe) -> None:
            if await pipe.get(self.key) == self.token:
                pipe.multi()
                pipe.delete(self.key)

        try:
            await self._redis.transaction(operation, self.key)
        except (RedisError, OSError):
            logger.warning("Could not give up the lease %s; it expires by itself", self.name, exc_info=True)
        self._held_until = None

    async def wait(self, *, retry_seconds: float = 5.0) -> None:
        """Take the lease, waiting for as long as another holder keeps it."""
        told = False
        while True:
            try:
                if await self.acquire():
                    logger.info("Holding the lease %s", self.name)
                    return
                holder = await self._redis.get(self.key)
                if not told:
                    logger.warning("The lease %s is held by %s; waiting for it", self.name, holder)
                    told = True
            except (RedisError, OSError) as error:
                logger.warning("Redis is not answering (%s); trying again for the lease %s", error, self.name)
            await asyncio.sleep(retry_seconds)

    async def keep(self, on_lost: Callable[[], Awaitable[None]], *, every_seconds: float | None = None) -> None:
        """Renew the lease until it is lost, then await ``on_lost()`` and return.

        It is lost when another holder has it, or when no renewal succeeded for the
        whole time to live (Redis was away that long, so the key may have expired and
        another worker may hold it now).
        """
        every = every_seconds or self.ttl_seconds / 4
        while True:
            await asyncio.sleep(every)
            try:
                if await self.renew():
                    continue
                logger.error("The lease %s was taken by another process", self.name)
            except (RedisError, OSError) as error:
                held_until = self._held_until
                if held_until is not None and time.monotonic() < held_until - every:
                    logger.warning("Could not renew the lease %s (%s); trying again", self.name, error)
                    continue
                logger.error("Could not renew the lease %s before it ran out: %s", self.name, error)
            await on_lost()
            return
