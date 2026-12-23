"""Reads that count only the rows a page shows give the same numbers as counting everything."""

import pytest
from sqlalchemy import update

from api import queries
from api.access import MANAGER, OWNER, View
from db.models import GiftCode
from tests.test_api import ANNA, BORYS, FKA_SERVER, NOBODY, ago, database, redemption, seed

OWNER_VIEW = View(ANNA, OWNER)
SERVER_VIEW = View(ANNA, MANAGER, guild_id=FKA_SERVER)


async def _seeded():
    db = database()
    await seed(db)
    async with db.session() as session:
        # More codes than an overview shows, so the six it counts are a real choice.
        session.add_all(
            GiftCode(
                id=10 + number, code=f"WEEK{number}", created_at_api=ago(days=10 + number),
                discovered_at=ago(days=10 + number), auto_redeem_status="completed",
            )
            for number in range(8)
        )
        session.add_all(
            [redemption("WEEK0", "1001"), redemption("WEEK0", "1003", user=BORYS, ok=False, error="40014"),
             redemption("WEEK7", "1002")]
        )
    return db


async def _all(db, statement):
    async with db.session() as session:
        return [dict(row._mapping) for row in await session.execute(statement)]


@pytest.mark.asyncio
@pytest.mark.parametrize("view", [OWNER_VIEW, SERVER_VIEW], ids=["owner", "server"])
async def test_the_recent_codes_are_counted_as_in_the_list_of_all(view):
    db = await _seeded()
    everything = await _all(db, queries._code_select(view).order_by(*queries._CODE_ORDER))

    recent = await _all(db, queries._recent_codes(view, 6))

    assert recent == everything[:6]
    assert [row["code"] for row in recent] == ["FRESH2026", "WEEK0", "WEEK1", "WEEK2", "WEEK3", "WEEK4"]
    assert (recent[1]["ok"], recent[1]["failed"]) == ((1, 1) if view is OWNER_VIEW else (1, 0))


@pytest.mark.asyncio
async def test_an_overview_gets_the_codes_that_still_work_before_newer_ones_that_do_not():
    db = await _seeded()
    async with db.session() as session:
        # The newest seven are over; the oldest of the eight has no end and still works.
        for number in range(7):
            await session.execute(update(GiftCode).where(GiftCode.code == f"WEEK{number}").values(expires_at=ago(hours=1)))
        await session.execute(update(GiftCode).where(GiftCode.code == "FRESH2026").values(auto_redeem_status="rejected"))

    shown = [row["code"] for row in await _all(db, queries._recent_codes(OWNER_VIEW, 3, ago()))]

    assert shown == ["FRESH2026", "WEEK0", "WEEK7"]


@pytest.mark.asyncio
@pytest.mark.parametrize("view", [OWNER_VIEW, SERVER_VIEW], ids=["owner", "server"])
async def test_one_code_is_counted_as_in_the_list_of_all(view):
    db = await _seeded()
    everything = {row["code"]: row for row in await _all(db, queries._code_select(view))}

    for code in ("FRESH2026", "OLDCODE", "WEEK7", "WEEK5"):
        assert await _all(db, queries._code_select(view, codes=[code])) == [everything[code]]


@pytest.mark.asyncio
async def test_people_are_counted_as_in_the_list_of_everyone():
    db = await _seeded()
    everyone = {row["id"]: row for row in await _all(db, queries._user_select())}

    for person in (ANNA, BORYS, NOBODY):
        assert await _all(db, queries._user_select(users=[person])) == [everyone[person]]
    latest = await _all(db, queries._user_select(users=queries._latest_users(2)).order_by(queries.User.last_seen.desc()))
    assert [row["id"] for row in latest] == [ANNA, NOBODY]
    assert latest == [everyone[ANNA], everyone[NOBODY]]
