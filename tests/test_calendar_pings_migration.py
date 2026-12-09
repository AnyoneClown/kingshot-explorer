"""Migration 20261209120000: event pings, the site's game data copies and the power history."""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

from db.models import CalendarPingSetting, GameDataSnapshot, PlayerSnapshot, ScheduledReminder

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"
NAME = "20261209120000_add_calendar_pings_game_data_player_history"
TABLES = ("calendar_ping_settings", "game_data_snapshots", "player_snapshots")
REMINDER_COLUMNS = ("calendar_events", "expires_at")


def _load():
    spec = importlib.util.spec_from_file_location(NAME, VERSIONS / f"{NAME}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(engine, step):
    with engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"transactional_ddl": True})
        with context.begin_transaction(), Operations.context(context):
            step()
        connection.commit()


def _columns(engine, table):
    return {column["name"] for column in inspect(engine).get_columns(table)}


def test_the_migration_adds_what_the_models_use_runs_twice_and_goes_back(tmp_path):
    migration = _load()
    assert (migration.revision, migration.down_revision) == ("20261209120000", "20261206190000")
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE scheduled_reminders (id INTEGER PRIMARY KEY, channel_id BIGINT, message TEXT)"
        ))
        connection.execute(text("INSERT INTO scheduled_reminders VALUES (1, 10, 'kept')"))

    _run(engine, migration.upgrade)
    _run(engine, migration.upgrade)  # a second run finds everything there and changes nothing

    assert set(TABLES) <= set(inspect(engine).get_table_names())
    for model in (CalendarPingSetting, GameDataSnapshot, PlayerSnapshot):
        assert _columns(engine, model.__tablename__) == {column.name for column in model.__table__.columns}
    assert set(REMINDER_COLUMNS) <= _columns(engine, "scheduled_reminders")
    assert set(REMINDER_COLUMNS) <= {column.name for column in ScheduledReminder.__table__.columns}
    indexes = {index["name"] for table in TABLES for index in inspect(engine).get_indexes(table)}
    assert {"ix_game_data_snapshots_checked_at", "ix_player_snapshots_day"} <= indexes
    with engine.connect() as connection:
        assert connection.execute(text("SELECT message FROM scheduled_reminders")).scalar_one() == "kept"

    _run(engine, migration.downgrade)
    assert not set(TABLES) & set(inspect(engine).get_table_names())
    assert not set(REMINDER_COLUMNS) & _columns(engine, "scheduled_reminders")
