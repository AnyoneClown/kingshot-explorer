"""Answers the site keeps in memory for a short time.

The database is CockroachDB Cloud, ~40 ms away for every read. Some answers are the same
for every visitor of a server and change rarely: the server's kingdom and time zone (every
game page starts from them) and the game data the bot saved (``game_data_snapshots``). One
process serves the site, so a dictionary is enough; nothing here is a visitor's own data.

A key that nobody has loaded is loaded once even when many requests ask for it at the same
moment; they all get that one answer. How long an answer is kept is decided per answer
(``keep_for``): a copy of game data is kept only while it is fresh, so a page that is
waiting for a new one reads the database again on every poll.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import Any
from collections.abc import Awaitable, Callable, Hashable


class Kept:
    def __init__(self, max_entries: int = 512, *, clock: Callable[[], float] = time.monotonic):
        self._max = max_entries
        self._clock = clock
        self._entries: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()
        self._loading: dict[Hashable, asyncio.Future] = {}
        self._generation = 0  # moved on by ``forget``: a load begun before it is not kept

    def __len__(self) -> int:
        return len(self._entries)

    async def get(
        self,
        key: Hashable,
        load: Callable[[], Awaitable[Any]],
        keep_for: Callable[[Any], float],
    ) -> Any:
        """The kept answer for ``key``, or ``load()``'s, kept for ``keep_for(answer)`` seconds."""
        entry = self._entries.get(key)
        if entry is not None:
            if entry[0] > self._clock():
                self._entries.move_to_end(key)
                return entry[1]
            del self._entries[key]

        running = self._loading.get(key)
        if running is None:
            generation = self._generation

            async def work():
                value = await load()
                seconds = keep_for(value)
                if seconds > 0 and generation == self._generation:
                    self._entries[key] = (self._clock() + seconds, value)
                    self._entries.move_to_end(key)
                    while len(self._entries) > self._max:
                        self._entries.popitem(last=False)
                return value

            running = self._loading[key] = asyncio.ensure_future(work())

            def done(task: asyncio.Future) -> None:
                if self._loading.get(key) is task:
                    del self._loading[key]
                if not task.cancelled():
                    task.exception()  # read, so a failure nobody waits for is not reported as lost

            running.add_done_callback(done)
        # A request that goes away does not cancel the load the others wait for.
        return await asyncio.shield(running)

    def forget(self, key: Hashable | None = None) -> None:
        """Drop one answer (the next request loads it again), or with no key every answer."""
        self._generation += 1
        if key is None:
            self._entries.clear()
            self._loading.clear()
        else:
            self._entries.pop(key, None)
            self._loading.pop(key, None)
