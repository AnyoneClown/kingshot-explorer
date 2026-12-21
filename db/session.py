"""Database session management and configuration."""

import asyncio
import logging
import random
import ssl
from contextlib import asynccontextmanager
from typing import TypeVar
from collections.abc import AsyncGenerator, Awaitable, Callable

import certifi
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from config.logging_config import describe_error


logger = logging.getLogger(__name__)

T = TypeVar("T")

# CockroachDB reports transaction contention as SQLSTATE 40001 and expects the
# client to retry the whole transaction.
_RETRYABLE_SQLSTATES = {"40001"}
_TRANSACTION_ISOLATION_LEVELS = {"SERIALIZABLE", "REPEATABLE READ", "READ COMMITTED"}
# Generous next to the bot's queries (small rows, at most a few thousand), short next to a
# dead TCP connection.
DB_CONNECT_TIMEOUT_SECONDS = 15
DB_COMMAND_TIMEOUT_SECONDS = 60
# Connections are replaced after five minutes, before a cloud load balancer drops an idle
# one (AWS closes idle TCP flows after 350 s): the pool hands out no dead connections without
# a test query on every checkout.
DB_POOL_RECYCLE_SECONDS = 300
# A new connection to CockroachDB Cloud costs about a second (TLS and sign-in, measured from
# the Pi), a query on an open one ~40 ms. A long-running process (bot, worker, site) keeps
# its connections open instead: it touches every idle one each ``KEEP_WARM_SECONDS``, well
# inside the load balancer's 350 s, and replaces it only after ``KEPT_WARM_RECYCLE_SECONDS``.
# Mostly the background touch is what replaces it then, not a command or a page.
KEEP_WARM_SECONDS = 120
KEPT_WARM_RECYCLE_SECONDS = 3600
LOCAL_DATABASE_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def tls_context(database_url: str) -> ssl.SSLContext | None:
    """The TLS settings for asyncpg: verify the server's certificate and name.

    Without them asyncpg encrypts but accepts any certificate, so whoever sits on the path
    could read the bot's password and data. CockroachDB Cloud's certificates are signed by
    a public authority (Let's Encrypt), found in certifi's list. A database on this machine
    gets None (plain connection), and so does a URL that sets ``ssl`` or ``sslmode`` itself.
    """
    if not verifies_tls(database_url):
        return None
    return ssl.create_default_context(cafile=certifi.where())


def verifies_tls(database_url: str) -> bool:
    """True when connections to this database must verify its certificate (see ``tls_context``)."""
    url = make_url(database_url)
    return bool(url.host) and url.host not in LOCAL_DATABASE_HOSTS and not {"ssl", "sslmode"} & set(url.query)


def is_retryable_db_error(error: BaseException) -> bool:
    """Return True for CockroachDB serialization failures that should be retried."""
    if not isinstance(error, DBAPIError):
        return False
    candidates = [error.orig, getattr(error.orig, "__cause__", None)]
    for candidate in candidates:
        if candidate is None:
            continue
        code = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if code in _RETRYABLE_SQLSTATES:
            return True
    message = str(error).lower()
    return "restart transaction" in message or "40001" in message


async def read_with_retry(db, load: Callable[[AsyncSession], Awaitable[T]]) -> T:
    """``load(session)`` in a read session of ``db``, once more when its connection is dead.

    The pool tests no connection on checkout. When one turns out to be dead (a restart of the
    database, a network blip) it drops all of them, so the second try gets a new one.
    """
    try:
        async with db.read_session() as session:
            return await load(session)
    except DBAPIError as error:
        if not error.connection_invalidated:
            raise
    async with db.read_session() as session:
        return await load(session)


class DatabaseManager:
    """Manages database connections and sessions."""

    def __init__(self, database_url: str, *, read_pool_size: int = 3, keep_warm: bool = False):
        """
        Initialize database manager.

        Args:
            database_url: Database connection URL
            read_pool_size: Connections of the read pool kept open (the web site runs a
                page's reads at once and keeps more)
            keep_warm: A long-running process that calls ``start_keep_warm``: its connections
                live ``KEPT_WARM_RECYCLE_SECONDS`` instead of ``DB_POOL_RECYCLE_SECONDS``
        """
        self.database_url = database_url
        # Set by the web site: its reads may run at once on several connections (api/queries.py).
        self.parallel_reads = False
        self._keep_warm = keep_warm
        self._keep_warm_task: asyncio.Task | None = None

        # asyncpg waits up to 60 s to connect and has no statement timeout, so a connection
        # left half-open by a Wi-Fi or CockroachDB Cloud blip could stall a query (and the
        # scheduler or gift-code loop awaiting it) until the kernel gives up, ~15 minutes.
        connect_args = {}
        if "+asyncpg" in database_url.split("://", 1)[0]:
            connect_args = {
                "timeout": DB_CONNECT_TIMEOUT_SECONDS,
                "command_timeout": DB_COMMAND_TIMEOUT_SECONDS,
                # What the code is written for (FOR UPDATE where a read decides a write).
                # SQLAlchemy 2.0.59 sends a plain BEGIN (2.0.36 named the level), which
                # CockroachDB takes as SERIALIZABLE: writers of one row then get conflicts.
                "server_settings": {"default_transaction_isolation": "read committed"},
            }
            context = tls_context(database_url)
            if context is not None:
                connect_args["ssl"] = context

        options = {
            "echo": False,  # Set to True for SQL query logging
            # No "SELECT 1" before every checkout (a round trip to the cloud each time): the
            # pool recycles connections before they can go stale, and run_in_transaction
            # retries a transaction whose connection turned out to be dead.
            "pool_pre_ping": False,
            "pool_recycle": KEPT_WARM_RECYCLE_SECONDS if keep_warm else DB_POOL_RECYCLE_SECONDS,
            # Errors and logs never carry the values of a query (player ids, message text).
            "hide_parameters": True,
            "connect_args": connect_args,
        }
        self.engine = create_async_engine(database_url, pool_size=5, max_overflow=10, **options)
        # Reads only: every statement runs on its own (autocommit), one round trip instead of
        # BEGIN, the query and COMMIT. A separate pool, since the cockroachdb dialect cannot
        # reset a shared connection's isolation level when it goes back to the pool.
        self.read_engine = create_async_engine(
            database_url, isolation_level="AUTOCOMMIT", pool_size=read_pool_size, max_overflow=5, **options
        )

        # Create session factory
        self.async_session_maker = async_sessionmaker(
            self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autocommit=False,
            autoflush=False,
        )
        self.read_session_maker = async_sessionmaker(
            self.read_engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )

        logger.info("DatabaseManager initialized")

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[AsyncSession, None]:
        """
        Context manager for database sessions.

        Yields:
            AsyncSession: Database session
        """
        async with self.async_session_maker() as session:
            try:
                yield session
                await session.commit()
            except Exception as e:
                await session.rollback()
                logger.error(f"Database session error: {describe_error(e)}")
                raise
            finally:
                await session.close()

    @asynccontextmanager
    async def read_session(self) -> AsyncGenerator[AsyncSession, None]:
        """A session for reads: each statement is its own transaction, so a read costs one
        round trip. Several reads in it are not one snapshot. Never write in it."""
        async with self.read_session_maker() as session:
            yield session

    async def run_in_transaction(
        self,
        operation: Callable[[AsyncSession], Awaitable[T]],
        *,
        attempts: int = 4,
        retry_on_integrity_error: bool = False,
        isolation_level: str | None = None,
    ) -> T:
        """Run ``operation`` in its own transaction, retrying CockroachDB contention.

        ``operation`` receives a fresh session for every attempt and must not keep
        state between attempts. Set ``retry_on_integrity_error`` for read-then-insert
        upserts, where a concurrent insert of the same key surfaces as a unique
        violation and the retry then finds the existing row.

        Every transaction is READ COMMITTED (``connect_args`` in ``__init__``), and
        CockroachDB honours that once ``sql.txn.read_committed_isolation.enabled`` is
        on. Pass ``isolation_level="SERIALIZABLE"`` when the operation checks a count
        or other invariant before writing, so concurrent callers get a 40001 retry
        instead of both acting on the same stale read.

        The level is set with ``SET TRANSACTION`` as the first statement rather than
        through ``execution_options``: the cockroachdb dialect rejects SQLAlchemy's
        reset to READ COMMITTED when the connection goes back to the pool.

        A connection found dead before the commit (the pool tests none on checkout) is
        retried on a new one: nothing of that transaction was saved. One lost during the
        commit is not retried, since the commit may have gone through.
        """
        isolation_statement = None
        if isolation_level is not None:
            level = isolation_level.replace("_", " ").upper()
            if level not in _TRANSACTION_ISOLATION_LEVELS:
                raise ValueError(f"Unsupported isolation level: {isolation_level!r}")
            isolation_statement = text(f"SET TRANSACTION ISOLATION LEVEL {level}")
        last_error: BaseException | None = None
        for attempt in range(1, attempts + 1):
            committing = False
            try:
                async with self.session() as session:
                    if isolation_statement is not None:
                        await session.execute(isolation_statement)
                    result = await operation(session)
                    committing = True
                return result
            except IntegrityError as error:
                if not retry_on_integrity_error or attempt == attempts:
                    raise
                last_error = error
            except DBAPIError as error:
                dead_connection = error.connection_invalidated and not committing
                if not (is_retryable_db_error(error) or dead_connection) or attempt == attempts:
                    raise
                last_error = error
            delay = min(2.0, 0.05 * (2 ** (attempt - 1))) * (0.5 + random.random())
            logger.warning(
                "Retrying database transaction (attempt %s/%s) after: %s",
                attempt + 1,
                attempts,
                last_error,
            )
            await asyncio.sleep(delay)
        raise RuntimeError("unreachable") from last_error

    def start_keep_warm(self, every_seconds: float = KEEP_WARM_SECONDS) -> None:
        """Touch the idle connections in the background (``keep_warm``); safe to call again."""
        if not self._keep_warm or (self._keep_warm_task is not None and not self._keep_warm_task.done()):
            return
        self._keep_warm_task = asyncio.create_task(self._keep_warm_loop(every_seconds), name="db-keep-warm")

    async def _keep_warm_loop(self, every_seconds: float) -> None:
        while True:
            await asyncio.sleep(every_seconds)
            for engine in (self.engine, self.read_engine):
                await self.touch_idle_connections(engine)

    @staticmethod
    async def touch_idle_connections(engine) -> int:
        """One ``SELECT 1`` on each connection idle in ``engine``'s pool, one at a time, so a
        request arriving meanwhile still finds one free. The pool hands them out oldest
        first, so each is touched once. A dead one is dropped here rather than by a request."""
        touched = 0
        for _ in range(engine.pool.checkedin()):
            try:
                async with engine.connect() as connection:
                    await connection.execute(text("SELECT 1"))
                touched += 1
            except Exception as error:  # the pool has dropped it; the next request opens a new one
                logger.debug("Keeping a database connection open failed: %s", describe_error(error))
        return touched

    async def close(self):
        """Close the database connection pool."""
        if self._keep_warm_task is not None:
            self._keep_warm_task.cancel()
            try:
                await self._keep_warm_task
            except (asyncio.CancelledError, Exception):
                pass
            self._keep_warm_task = None
        logger.info("Closing database connection pool...")
        await self.engine.dispose()
        await self.read_engine.dispose()
        logger.info("Database connection pool closed")


# Global database manager instance
_db_manager: DatabaseManager | None = None


def init_db(database_url: str, **options) -> DatabaseManager:
    """
    Initialize the global database manager.

    Args:
        database_url: Database connection URL
        options: ``DatabaseManager``'s (``keep_warm`` for a long-running process)

    Returns:
        DatabaseManager instance
    """
    global _db_manager
    _db_manager = DatabaseManager(database_url, **options)
    return _db_manager


def get_db() -> DatabaseManager:
    """
    Get the global database manager instance.

    Returns:
        DatabaseManager instance

    Raises:
        RuntimeError: If database manager is not initialized
    """
    if _db_manager is None:
        raise RuntimeError("Database manager not initialized. Call init_db() first.")
    return _db_manager
