"""DatabaseManager.run_in_transaction isolation handling."""

from contextlib import asynccontextmanager

import pytest

from db.session import DatabaseManager


class RecordingSession:
    def __init__(self, events):
        self.events = events

    async def execute(self, statement):
        self.events.append(str(statement))


def manager_with(events):
    manager = DatabaseManager("postgresql+asyncpg://user:pass@localhost/db")

    @asynccontextmanager
    async def session():
        yield RecordingSession(events)

    manager.session = session
    return manager


@pytest.mark.asyncio
async def test_isolation_level_is_set_before_the_first_statement():
    events = []
    manager = manager_with(events)

    async def operation(session):
        await session.execute("select 1")
        return "done"

    assert await manager.run_in_transaction(operation, isolation_level="SERIALIZABLE") == "done"
    assert events == ["SET TRANSACTION ISOLATION LEVEL SERIALIZABLE", "select 1"]


@pytest.mark.asyncio
async def test_default_transactions_keep_the_driver_isolation_level():
    events = []
    manager = manager_with(events)

    async def operation(session):
        await session.execute("select 1")

    await manager.run_in_transaction(operation)
    assert events == ["select 1"]


@pytest.mark.asyncio
async def test_unknown_isolation_level_is_rejected_before_connecting():
    events = []
    manager = manager_with(events)

    async def operation(session):
        raise AssertionError("must not run")

    with pytest.raises(ValueError):
        await manager.run_in_transaction(operation, isolation_level="SERIALIZABLE; DROP TABLE users")
    assert events == []


class _ConnectCaptured(Exception):
    pass


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    ["cockroachdb+asyncpg://user:pass@localhost:26257/db", "postgresql+asyncpg://user:pass@localhost/db"],
)
async def test_asyncpg_connections_get_connect_and_statement_timeouts(monkeypatch, url):
    import asyncpg

    from db.session import DB_COMMAND_TIMEOUT_SECONDS, DB_CONNECT_TIMEOUT_SECONDS

    captured = {}

    async def fake_connect(*args, **kwargs):
        captured.update(kwargs)
        raise _ConnectCaptured()

    monkeypatch.setattr(asyncpg, "connect", fake_connect)
    manager = DatabaseManager(url)
    try:
        with pytest.raises(_ConnectCaptured):
            async with manager.engine.connect():
                pass
    finally:
        await manager.engine.dispose()

    # A half-open connection must fail the statement, not stall its caller for ~15 minutes.
    assert captured["timeout"] == DB_CONNECT_TIMEOUT_SECONDS
    assert captured["command_timeout"] == DB_COMMAND_TIMEOUT_SECONDS


def test_cloud_connections_verify_the_certificate_and_local_ones_stay_plain():
    import ssl

    from db.session import tls_context

    cloud = tls_context("cockroachdb+asyncpg://bot:pw@free-tier.aws-eu-central-1.cockroachlabs.cloud:26257/db")
    assert cloud.verify_mode == ssl.CERT_REQUIRED and cloud.check_hostname
    assert tls_context("cockroachdb+asyncpg://bot:pw@localhost:26257/db") is None
    # A URL that says how to connect is left alone.
    assert tls_context("cockroachdb+asyncpg://bot:pw@db.example:26257/db?ssl=disable") is None


@pytest.mark.asyncio
async def test_asyncpg_gets_the_verifying_tls_context_for_a_cloud_database(monkeypatch):
    import asyncpg

    captured = {}

    async def fake_connect(*args, **kwargs):
        captured.update(kwargs)
        raise _ConnectCaptured()

    monkeypatch.setattr(asyncpg, "connect", fake_connect)
    manager = DatabaseManager("cockroachdb+asyncpg://bot:pw@cluster.cockroachlabs.cloud:26257/db")
    try:
        for engine in (manager.engine, manager.read_engine):
            captured.clear()
            with pytest.raises(_ConnectCaptured):
                async with engine.connect():
                    pass
            assert captured["ssl"].check_hostname
    finally:
        await manager.close()


def _dead_connection():
    from sqlalchemy.exc import DBAPIError

    return DBAPIError("SELECT 1", None, ConnectionResetError("gone"), connection_invalidated=True)


@pytest.mark.asyncio
async def test_a_connection_found_dead_is_retried_but_a_lost_commit_is_not(monkeypatch):
    from sqlalchemy.exc import DBAPIError

    monkeypatch.setattr("db.session.asyncio.sleep", lambda delay: _no_wait())
    manager = DatabaseManager("postgresql+asyncpg://user:pass@localhost/db")
    calls = []

    async def operation(session):
        calls.append("run")
        if len(calls) == 1:
            raise _dead_connection()
        return "saved"

    @asynccontextmanager
    async def session():
        yield RecordingSession([])

    manager.session = session
    assert await manager.run_in_transaction(operation) == "saved" and calls == ["run", "run"]

    @asynccontextmanager
    async def commit_fails():
        yield RecordingSession([])
        raise _dead_connection()

    manager.session = commit_fails
    calls.clear()
    with pytest.raises(DBAPIError):
        await manager.run_in_transaction(lambda session: _record(calls))
    assert calls == ["run"]


async def _no_wait():
    return None


async def _record(calls):
    calls.append("run")
