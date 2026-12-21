"""Reads against the database for the site's routes, and what an address may ask for."""

from __future__ import annotations

from fastapi import HTTPException, Request

from api import queries
from db.session import read_with_retry

# The deepest page of a list: past it, narrow the list with a filter instead.
MAX_OFFSET = 10_000


async def read(request: Request, load):
    """Run one read against the database; what it does not find is a 404.

    Reads use the autocommit pool (``DatabaseManager.read_session``) and are tried once more
    when the connection they got turns out to be dead.
    """
    db = request.app.state.db

    async def run(session):
        if getattr(db, "parallel_reads", False):
            session.info[queries.PARALLEL] = db
        return await load(session)

    return found(await read_with_retry(db, run))


async def always(awaitable):
    """``read`` answers 404 for None; these reads always answer."""
    return await awaitable


def found(value):
    if value is None:
        raise HTTPException(status_code=404, detail="Not found")
    return value


def id_or_404(value: str) -> int:
    return found(queries.parse_id(value))


def page_size(limit: int) -> int:
    return min(max(limit, 1), 200)


def page_offset(offset: int) -> int:
    return min(max(offset, 0), MAX_OFFSET)
