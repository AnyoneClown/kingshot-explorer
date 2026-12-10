"""Migration 20261209130000: event pings and the site's game data copies."""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

from db.models import CalendarPingSetting, GameDataSnapshot, ScheduledReminder

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"
NAME = "20261209130000_add_calendar_pings_and_game_data"
TABLES = ("calendar_ping_settings", "game_data_snapshots")
REMINDER_COLUMNS = ("calendar_events", "expires_at")
# Added by a later migration (20261210130000).
LATER_COLUMNS = {"calendar_ping_settings": {"bear_traps_json"}}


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
    assert (migration.revision, migration.down_revision) == ("20261209130000", "20261209120000")
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE scheduled_reminders (id INTEGER PRIMARY KEY, channel_id BIGINT, message TEXT)"
        ))
        connection.execute(text("INSERT INTO scheduled_reminders VALUES (1, 10, 'kept')"))

    _run(engine, migration.upgrade)
    _run(engine, migration.upgrade)  # a second run finds everything there and changes nothing

    assert set(TABLES) <= set(inspect(engine).get_table_names())
    for model in (CalendarPingSetting, GameDataSnapshot):
        later = LATER_COLUMNS.get(model.__tablename__, set())
        assert _columns(engine, model.__tablename__) == {column.name for column in model.__table__.columns} - later
    assert set(REMINDER_COLUMNS) <= _columns(engine, "scheduled_reminders")
    assert set(REMINDER_COLUMNS) <= {column.name for column in ScheduledReminder.__table__.columns}
    indexes = {index["name"] for table in TABLES for index in inspect(engine).get_indexes(table)}
    assert "ix_game_data_snapshots_checked_at" in indexes
    with engine.connect() as connection:
        assert connection.execute(text("SELECT message FROM scheduled_reminders")).scalar_one() == "kept"

    _run(engine, migration.downgrade)
    assert not set(TABLES) & set(inspect(engine).get_table_names())
    assert not set(REMINDER_COLUMNS) & _columns(engine, "scheduled_reminders")


def _load_named(name):
    spec = importlib.util.spec_from_file_location(name, VERSIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_bear_trap_migration_adds_two_columns_runs_twice_and_goes_back(tmp_path):
    migration = _load_named("20261210130000_add_bear_traps_and_ping_details")
    assert (migration.revision, migration.down_revision) == ("20261210130000", "20261210120000")
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE scheduled_reminders (id INTEGER PRIMARY KEY, message TEXT)"))
        connection.execute(text("CREATE TABLE calendar_ping_settings (guild_id BIGINT PRIMARY KEY, events_json TEXT)"))
        connection.execute(text("INSERT INTO scheduled_reminders VALUES (1, 'kept')"))

    _run(engine, migration.upgrade)
    _run(engine, migration.upgrade)

    assert "calendar_details" in _columns(engine, "scheduled_reminders")
    assert "bear_traps_json" in _columns(engine, "calendar_ping_settings")
    assert {"calendar_details"} <= {column.name for column in ScheduledReminder.__table__.columns}
    assert {"bear_traps_json"} <= {column.name for column in CalendarPingSetting.__table__.columns}

    _run(engine, migration.downgrade)
    assert "calendar_details" not in _columns(engine, "scheduled_reminders")
    assert "bear_traps_json" not in _columns(engine, "calendar_ping_settings")
    with engine.connect() as connection:
        assert connection.execute(text("SELECT message FROM scheduled_reminders")).scalar_one() == "kept"
