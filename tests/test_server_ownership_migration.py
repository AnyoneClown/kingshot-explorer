"""Migrations 20261206180000 and 20261206190000: what the web site's server ownership and
its manager pages need in the database."""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

from db.models import DiscordChannel, DiscordMember, DiscordRole, GiftCodeRerun

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"
NEW_TABLES = ("discord_roles", "discord_members", "site_jobs")
# Added by the second migration, to tables the first one made or that were there before.
LATER_COLUMNS = (("site_jobs", "progress"), ("discord_members", "manages_server"))
# ... and its table: when each server's manager last ran a finished code again.
RERUNS = "gift_code_reruns"
# The jobs moved to Redis (migration 20261209120000 drops the table); what these two made.
SITE_JOBS_COLUMNS = {
    "id", "kind", "guild_id", "requested_by_user_id", "payload", "status", "result", "progress", "error",
    "message", "created_at", "started_at", "finished_at",
}


def _load(name: str = "20261206180000_add_server_ownership"):
    spec = importlib.util.spec_from_file_location(name, VERSIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_later():
    return _load("20261206190000_add_site_manager_features")


def _run(engine, step):
    """As ``alembic upgrade`` runs a step on CockroachDB: inside the migration context's
    transaction (SQLite is told its DDL is transactional, as CockroachDB's is)."""
    with engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"transactional_ddl": True})
        with context.begin_transaction(), Operations.context(context):
            step()
        connection.commit()


def _old_schema(engine):
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE discord_channels (channel_id BIGINT PRIMARY KEY, guild_id BIGINT NOT NULL, "
            "name VARCHAR(100) NOT NULL, kind VARCHAR(20) NOT NULL, category_id BIGINT, position INTEGER NOT NULL)"
        ))
        connection.execute(text(
            "CREATE TABLE registered_players (id INTEGER PRIMARY KEY, player_id VARCHAR(255), "
            "added_by_user_id BIGINT, added_in_guild_id BIGINT)"
        ))
        connection.execute(text("CREATE TABLE gift_codes (id BIGINT PRIMARY KEY, code VARCHAR(255) NOT NULL)"))
        connection.execute(text("INSERT INTO gift_codes VALUES (1, 'WINTER')"))
        connection.execute(text("INSERT INTO discord_channels VALUES (1, 10, 'general', 'text', NULL, 0)"))
        connection.execute(text(
            "INSERT INTO registered_players (player_id, added_by_user_id, added_in_guild_id) VALUES "
            "('a', 1, 10), ('b', 1, NULL)"
        ))


def _columns(engine, table):
    return {column["name"]: column for column in inspect(engine).get_columns(table)}


def test_it_follows_the_previous_migration():
    migration, later = _load(), _load_later()
    assert (migration.revision, migration.down_revision) == ("20261206180000", "20261206150000")
    assert (later.revision, later.down_revision) == ("20261206190000", "20261206180000")


def test_the_tables_match_the_models_and_nothing_stored_is_touched():
    engine = create_engine("sqlite://")
    _old_schema(engine)
    migration = _load()

    _run(engine, migration.upgrade)
    _run(engine, _load_later().upgrade)

    assert set(_columns(engine, "site_jobs")) == SITE_JOBS_COLUMNS
    for model in (DiscordRole, DiscordMember, GiftCodeRerun):
        created = _columns(engine, model.__tablename__)
        assert set(created) == {column.name for column in model.__table__.columns}, model.__tablename__
        for column in model.__table__.columns:
            assert created[column.name]["nullable"] == column.nullable, f"{model.__tablename__}.{column.name}"
    assert _columns(engine, "discord_channels")["bot_can_post"]["nullable"] is True
    assert "bot_can_post" in {column.name for column in DiscordChannel.__table__.columns}
    inspector = inspect(engine)
    assert inspector.get_pk_constraint("discord_members")["constrained_columns"] == ["guild_id", "user_id"]
    # One row per code and server: a server's hour is its own.
    assert inspector.get_pk_constraint(RERUNS)["constrained_columns"] == ["gift_code", "guild_id"]
    assert "manager_rerun_at" not in _columns(engine, "gift_codes")
    assert {index["name"] for index in inspector.get_indexes("discord_members")} == {"ix_discord_members_user_id"}
    assert {index["name"] for index in inspector.get_indexes("discord_roles")} == {"ix_discord_roles_guild_id"}
    assert {index["name"] for index in inspector.get_indexes("site_jobs")} == {
        "ix_site_jobs_status_created_at", "ix_site_jobs_requested_by_user_id",
    }

    with engine.connect() as connection:
        # Nothing is backfilled: accounts keep the server they had, or none.
        accounts = dict(connection.execute(text("SELECT player_id, added_in_guild_id FROM registered_players")).all())
        channel = connection.execute(text("SELECT name, bot_can_post FROM discord_channels")).one()
        # A job written with only what the site gives gets the rest from the defaults.
        connection.execute(text("INSERT INTO site_jobs (kind, requested_by_user_id) VALUES ('players.add', 1)"))
        job = connection.execute(text("SELECT payload, status, created_at, guild_id FROM site_jobs")).one()
        connection.execute(text("INSERT INTO discord_members (guild_id, user_id) VALUES (10, 1)"))
        member = connection.execute(text("SELECT is_manager, manages_server FROM discord_members")).one()
        code = connection.execute(text("SELECT code FROM gift_codes")).one()
        reruns = connection.execute(text(f"SELECT count(*) FROM {RERUNS}")).scalar_one()
        progress = connection.execute(text("SELECT progress FROM site_jobs")).scalar_one()
    assert accounts == {"a": 10, "b": None}
    assert tuple(channel) == ("general", None)
    assert (job.payload, job.status, job.guild_id) == ("{}", "pending", None) and job.created_at is not None
    assert not member.is_manager and not member.manages_server
    assert tuple(code) == ("WINTER",) and progress is None and reruns == 0


def test_running_it_twice_changes_nothing_and_downgrade_takes_it_all_back():
    engine = create_engine("sqlite://")
    _old_schema(engine)
    migration = _load()

    _run(engine, migration.upgrade)
    _run(engine, migration.upgrade)
    assert all(inspect(engine).has_table(table) for table in NEW_TABLES)

    _run(engine, migration.downgrade)
    assert not any(inspect(engine).has_table(table) for table in NEW_TABLES)
    assert "bot_can_post" not in _columns(engine, "discord_channels")
    _run(engine, migration.downgrade)  # nothing left to remove


def test_it_also_runs_on_a_database_that_never_had_the_channel_table():
    engine = create_engine("sqlite://")
    migration = _load()

    _run(engine, migration.upgrade)

    assert all(inspect(engine).has_table(table) for table in NEW_TABLES)
    assert not inspect(engine).has_table("discord_channels")


def test_the_later_columns_and_table_are_added_once_and_taken_back():
    engine = create_engine("sqlite://")
    _old_schema(engine)
    _run(engine, _load().upgrade)
    later = _load_later()

    _run(engine, later.upgrade)
    with engine.begin() as connection:
        connection.execute(text(f"INSERT INTO {RERUNS} VALUES ('WINTER', 10, '2026-12-06 12:00:00')"))
    _run(engine, later.upgrade)
    assert all(column in _columns(engine, table) for table, column in LATER_COLUMNS)
    with engine.connect() as connection:
        # The second run left the table, and what the bot wrote in it, alone.
        assert connection.execute(text(f"SELECT gift_code, guild_id FROM {RERUNS}")).all() == [("WINTER", 10)]

    _run(engine, later.downgrade)
    assert not any(column in _columns(engine, table) for table, column in LATER_COLUMNS)
    assert not inspect(engine).has_table(RERUNS)
    _run(engine, later.downgrade)  # nothing left to remove
    assert all(inspect(engine).has_table(table) for table in NEW_TABLES)


def test_the_later_migration_skips_tables_that_are_not_there():
    engine = create_engine("sqlite://")

    _run(engine, _load_later().upgrade)

    # Only its own table is made: it stands on no other.
    assert inspect(engine).get_table_names() == [RERUNS]
