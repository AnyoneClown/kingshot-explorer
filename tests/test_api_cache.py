"""The site's short-lived memory (api/cache.py) and its reads run at once (api/queries.together)."""

import asyncio
from contextlib import asynccontextmanager

import pytest

from api import queries
from api.cache import Kept


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


@pytest.mark.asyncio
async def test_an_answer_is_kept_for_as_long_as_it_says():
    clock, loads = Clock(), []
    kept = Kept(clock=clock)

    async def load():
        loads.append(1)
        return len(loads)

    assert await kept.get("k", load, lambda _: 30) == 1
    clock.now += 29
    assert await kept.get("k", load, lambda _: 30) == 1
    clock.now += 2
    assert await kept.get("k", load, lambda _: 30) == 2
    assert len(loads) == 2


@pytest.mark.asyncio
async def test_an_answer_that_should_not_be_kept_is_loaded_every_time():
    kept, loads = Kept(), []

    async def load():
        loads.append(1)
        return "stale copy"

    for _ in range(3):
        assert await kept.get("k", load, lambda _: 0) == "stale copy"
    assert len(loads) == 3 and len(kept) == 0


@pytest.mark.asyncio
async def test_requests_at_the_same_moment_share_one_load():
    kept, loads, gate = Kept(), [], asyncio.Event()

    async def load():
        loads.append(1)
        await gate.wait()
        return "answer"

    waiting = [asyncio.ensure_future(kept.get("k", load, lambda _: 30)) for _ in range(5)]
    await asyncio.sleep(0)
    gate.set()
    assert await asyncio.gather(*waiting) == ["answer"] * 5
    assert len(loads) == 1


@pytest.mark.asyncio
async def test_a_failed_load_is_not_kept():
    kept, calls = Kept(), []

    async def load():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database down")
        return "ok"

    with pytest.raises(RuntimeError):
        await kept.get("k", load, lambda _: 30)
    assert await kept.get("k", load, lambda _: 30) == "ok"


@pytest.mark.asyncio
async def test_forget_drops_an_answer_and_a_load_begun_before_it():
    kept, gate, began, version = Kept(), asyncio.Event(), asyncio.Event(), {"n": 1}

    async def load():
        seen = version["n"]  # what the database said when the read began
        began.set()
        await gate.wait()
        return seen

    running = asyncio.ensure_future(kept.get("k", load, lambda _: 30))
    await began.wait()
    kept.forget("k")
    version["n"] = 2
    gate.set()
    assert await running == 1  # whoever asked still gets an answer
    assert await kept.get("k", load, lambda _: 30) == 2  # but it was not kept


@pytest.mark.asyncio
async def test_the_least_recently_used_answer_goes_first():
    kept = Kept(max_entries=2)

    async def value(name):
        return name

    for key in ("a", "b"):
        await kept.get(key, lambda key=key: value(key), lambda _: 30)
    await kept.get("a", lambda: value("a"), lambda _: 30)  # used again
    await kept.get("c", lambda: value("c"), lambda _: 30)
    assert await kept.get("b", lambda: value("b again"), lambda _: 30) == "b again"


class Session:
    def __init__(self, db, name):
        self.db, self.name, self.info = db, name, {}

    async def run(self, answer):
        self.db.running += 1
        self.db.most = max(self.db.most, self.db.running)
        await asyncio.sleep(0.01)
        self.db.running -= 1
        return (self.name, answer)

    async def commit(self):
        """Gives its connection back, before it waits for others."""


class ParallelDb:
    def __init__(self):
        self.running = self.most = self.opened = 0

    @asynccontextmanager
    async def read_session(self):
        self.opened += 1
        yield Session(self, f"own-{self.opened}")


@pytest.mark.asyncio
async def test_reads_run_at_once_on_sessions_of_their_own_when_allowed():
    db = ParallelDb()
    outer = Session(db, "outer")
    outer.info[queries.PARALLEL] = db

    answers = await queries.together(outer, *(lambda s, n=n: s.run(n) for n in range(4)))

    assert [answer for _, answer in answers] == [0, 1, 2, 3]  # in order
    assert all(name.startswith("own-") for name, _ in answers)
    assert db.most == 4 and db.opened == 4


@pytest.mark.asyncio
async def test_reads_run_one_by_one_on_the_session_otherwise():
    db = ParallelDb()
    outer = Session(db, "outer")

    answers = await queries.together(outer, *(lambda s, n=n: s.run(n) for n in range(3)))

    assert answers == [("outer", 0), ("outer", 1), ("outer", 2)]
    assert db.most == 1 and db.opened == 0


@pytest.mark.asyncio
async def test_a_read_made_of_reads_runs_its_own_at_once_too():
    db = ParallelDb()
    outer = Session(db, "outer")
    outer.info[queries.PARALLEL] = db

    async def nested(session):
        return await queries.together(session, lambda s: s.run("a"), lambda s: s.run("b"))

    first, second = await queries.together(outer, nested, lambda s: s.run("c"))

    assert [answer for _, answer in first] == ["a", "b"] and second[1] == "c"
    assert db.most == 3
