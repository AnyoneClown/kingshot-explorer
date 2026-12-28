"""The migrations and what SQLite cannot show, on a real CockroachDB.

The other tests build their tables from the models in SQLite, so a migration that does not
run, or forgets a column, passes them all. This file needs an empty CockroachDB and is
skipped without one; CI starts it (``.github/workflows/ci.yml``, job ``database``)::

    cockroach start-single-node --insecure --store=type=mem,size=1GiB --listen-addr=127.0.0.1:26299
    TEST_COCKROACHDB_URL="cockroachdb+asyncpg://root@127.0.0.1:26299/defaultdb" uv run pytest tests/test_cockroachdb.py

It creates a database of its own and drops it, and refuses a server that is not local:
``.env`` names the real one.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import uuid
from datetime import date, datetime, timedelta, UTC
from pathlib import Path

import pytest
from sqlalchemy import create_engine, delete, inspect, select, text
from sqlalchemy.engine import make_url

from api import queries
from db.models import Base, ScheduledReminder
from db.session import DatabaseManager
from services.calendar_ping_service import CalendarPingService
from services.gift_code_service import GiftCodeService
from services.guild_configuration_service import ChannelPost, GuildConfigurationService
from services.kingshot_calendar_service import CalendarEvent, KingdomCalendar

SERVER = os.environ.get("TEST_COCKROACHDB_URL")
ROOT = Path(__file__).resolve().parent.parent

pytestmark = [
    pytest.mark.skipif(not SERVER, reason="TEST_COCKROACHDB_URL is not set"),
    pytest.mark.filterwarnings("ignore:Did not recognize type 'vector'"),
]


def test_many_pages_that_read_before_their_parallel_reads_do_not_wait_for_each_other(database):
    """Each held a connection of the read pool while it waited for two more: from as many
    pages as the pool has connections on, all of them (and every other page) stood still
    until the pool's 30 s timeout."""
    async def check():
        db = DatabaseManager(database, read_pool_size=1)  # and 5 more under load
        db.parallel_reads = True

        async def page():
            async def read(session):
                return (await session.execute(text("SELECT 1"))).scalar_one()

            async with db.read_session() as session:
                session.info[queries.PARALLEL] = db
                first = await read(session)
                # A read made of reads, as on the pages of one server.
                return first, await queries.together(session, read, lambda own: queries.together(own, read, read))

        try:
            async with asyncio.timeout(15):
                assert await asyncio.gather(*(page() for _ in range(30))) == [(1, [1, [1, 1]])] * 30
        finally:
            await db.close()

    asyncio.run(check())


def _alembic(url: str, *arguments: str) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "alembic", *arguments],
        cwd=ROOT, env={**os.environ, "COCKROACHDB_URL": url}, capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr[-3000:]


@pytest.fixture(scope="module")
def database():
    """URL of a new database with every migration applied to it."""
    server = make_url(SERVER)
    assert server.host in {"127.0.0.1", "localhost"}, "only a local, throwaway CockroachDB"
    name = f"test_{uuid.uuid4().hex[:12]}"
    admin = create_engine(server.set(drivername="cockroachdb+psycopg2"), isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {name}"))
    url = server.set(database=name).render_as_string(hide_password=False)
    try:
        _alembic(url, "upgrade", "head")
        yield url
    finally:
        with admin.connect() as connection:
            connection.execute(text(f"DROP DATABASE {name} CASCADE"))
        admin.dispose()


@pytest.fixture
def run(database):
    """Runs a coroutine function with a ``DatabaseManager`` over the migrated database."""

    def runner(work):
        async def main():
            db = DatabaseManager(database)
            try:
                return await work(db)
            finally:
                await db.close()

        return asyncio.run(main())

    return runner


def test_the_migrated_schema_is_the_models(database):
    engine = create_engine(make_url(database).set(drivername="cockroachdb+psycopg2"))
    schema = inspect(engine)
    try:
        assert set(schema.get_table_names()) - {"alembic_version"} == set(Base.metadata.tables)
        for name, table in Base.metadata.tables.items():
            columns = {column["name"]: column["nullable"] for column in schema.get_columns(name)}
            assert columns == {column.name: column.nullable for column in table.columns}, name
            assert set(schema.get_pk_constraint(name)["constrained_columns"]) == {
                column.name for column in table.primary_key
            }, name
            indexes = {(tuple(index["column_names"]), index["unique"]) for index in schema.get_indexes(name)}
            wanted = {(tuple(column.name for column in index.columns), index.unique) for index in table.indexes}
            if name.startswith("kingshot_"):
                # The knowledge base has vector and JSON indexes the models do not describe.
                assert wanted <= indexes, name
            else:
                assert wanted == indexes, name
    finally:
        engine.dispose()


def test_the_last_migration_can_be_undone_and_applied_again(database):
    _alembic(database, "downgrade", "-1")
    _alembic(database, "upgrade", "head")


def test_transactions_are_read_committed_unless_they_ask_for_more(run):
    async def level(session):
        return (await session.execute(text("SHOW transaction_isolation"))).scalar()

    async def work(db):
        async with db.session() as session:
            plain = await level(session)
        return plain, [
            await db.run_in_transaction(level, isolation_level=wanted) for wanted in (None, "SERIALIZABLE", None)
        ]

    assert run(work) == ("read committed", ["read committed", "serializable", "read committed"])


@pytest.mark.parametrize(("lock", "isolation"), [(" FOR UPDATE", None), ("", "SERIALIZABLE")])
def test_transactions_that_touch_one_row_at_once_are_all_applied(run, lock, isolation):
    """The two ways the services count or change a row they have read; SQLite shows neither."""

    async def work(db):
        settings = GuildConfigurationService(db_manager=db)
        await settings.get_or_create_for_guild(1)
        await settings.update_for_guild(1, kingdom_id=100)

        async def bump(session):
            row = await session.execute(text(f"SELECT kingdom_id FROM guild_configurations WHERE guild_id = 1{lock}"))
            number = row.scalar()
            await asyncio.sleep(0.05)
            await session.execute(
                text("UPDATE guild_configurations SET kingdom_id = :number WHERE guild_id = 1"), {"number": number + 1}
            )

        await asyncio.gather(*(db.run_in_transaction(bump, isolation_level=isolation) for _ in range(4)))
        async with db.read_session_maker() as session:
            row = await session.execute(text("SELECT kingdom_id FROM guild_configurations WHERE guild_id = 1"))
            return row.scalar()

    assert run(work) == 104


def test_the_bot_and_the_worker_write_a_calendar_ping_once(run):
    """A manager saves event pings while the worker's pass writes them."""
    now = datetime.now(UTC)
    starts = now + timedelta(hours=3)
    event = CalendarEvent("castle-battle", "Castle Battle", "WAR", starts, starts + timedelta(hours=1))

    class Calendar:
        async def get_calendar(self, kingdom):
            return KingdomCalendar(kingdom=kingdom, fetched_at=now, current_week=1, events=(event,))

    async def work(db):
        await GuildConfigurationService(db_manager=db).update_for_guild(7, kingdom_id=830)
        bot, worker = CalendarPingService(db, Calendar()), CalendarPingService(db, Calendar())
        counts = []
        for lead in (5, 10, 15, 30) * 3:
            async with db.session() as session:
                await session.execute(delete(ScheduledReminder).where(ScheduledReminder.guild_id == 7))
            await asyncio.gather(
                bot.save(7, channel_id=1, lead_minutes=lead, role_id=None, targets=["everyone"],
                         events=["castle-battle"], user_id=1),
                worker.sync_guild(7), worker.sync_guild(7),
            )
            async with db.session() as session:
                rows = await session.execute(select(ScheduledReminder.id).where(ScheduledReminder.guild_id == 7))
                counts.append(len(rows.all()))
        return counts

    assert run(work) == [1] * 12


def test_two_calendar_posts_saved_at_once_leave_one_remembered(run):
    """The bot posts after a change of the settings while the worker posts the daily one."""
    day = date(2026, 11, 11)

    async def work(db):
        bot, worker = GuildConfigurationService(db_manager=db), GuildConfigurationService(db_manager=db)
        await bot.update_for_guild(9, calendar_channel_id=5, kingdom_id=830)
        left = []
        for number in range(12):
            await bot.update_for_guild(9, calendar_last_posted_on=None)
            settings = await bot.get_settings(9)
            seen = ChannelPost(5, settings.calendar_post_message_id) if settings.calendar_post_message_id else None
            posts = [ChannelPost(5, 1000 + 2 * number), ChannelPost(5, 1001 + 2 * number)]
            saved = await asyncio.gather(
                *(
                    service.record_calendar_post(9, post=post, seen=seen, day=day, kingdom=830)
                    for service, post in zip((bot, worker), posts, strict=True)
                )
            )
            # Each process deletes its post and the one before, whichever is not kept.
            gone = {
                message
                for post, (before, kept) in zip(posts, saved, strict=True)
                for message in (before, post)
                if message != kept
            }
            settings = await bot.get_settings(9)
            left.append({*posts} - gone == {ChannelPost(5, settings.calendar_post_message_id)} and seen in {None, *gone})
        return left

    assert run(work) == [True] * 12


def test_a_code_goes_from_pending_to_done(run):
    async def work(db):
        gifts = GiftCodeService(db)
        added, row = await gifts.add_submitted_gift_code("LOCALTEST")
        pending = [code.code for code in await gifts.list_pending_gift_codes()]
        found = row.discovered_at
        await gifts.save_announcement("LOCALTEST", 5, 6)
        async with db.read_session_maker() as session:
            for mapper in Base.registry.mappers:
                await session.execute(select(mapper.class_).limit(1))
        return added, pending, found

    added, pending, found = run(work)
    assert added and pending == ["LOCALTEST"]
    assert abs(datetime.now(UTC) - found) < timedelta(minutes=5)
