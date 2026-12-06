"""Migration 20261206140000: each account gets the server it belongs to."""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

MIGRATION = (
    Path(__file__).resolve().parents[1] / "alembic" / "versions" / "20261206140000_add_registered_player_guild.py"
)


def _load():
    spec = importlib.util.spec_from_file_location("add_registered_player_guild", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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
        connection.execute(text("CREATE TABLE guild_configurations (guild_id BIGINT PRIMARY KEY, kingdom_id INTEGER)"))
        connection.execute(text(
            "CREATE TABLE registered_players (id INTEGER PRIMARY KEY, player_id VARCHAR(255), "
            "kingdom VARCHAR(100), added_by_user_id BIGINT)"
        ))
        connection.execute(text("CREATE TABLE translation_logs (id INTEGER PRIMARY KEY, guild_id BIGINT)"))
        connection.execute(text(
            "INSERT INTO guild_configurations VALUES (1, 830), (2, 795), (3, 795), (4, NULL)"
        ))
        connection.execute(text(
            "INSERT INTO registered_players (player_id, kingdom, added_by_user_id) VALUES "
            "('a', '830', 1), ('b', '795', 1), ('c', '111', 1), ('d', NULL, 1)"
        ))


def test_accounts_get_the_one_server_set_to_their_kingdom():
    engine = create_engine("sqlite://")
    _old_schema(engine)
    migration = _load()

    _run(engine, migration.upgrade)

    with engine.connect() as connection:
        rows = dict(connection.execute(text("SELECT player_id, added_in_guild_id FROM registered_players")).all())
    # 830 has one server; 795 two (ambiguous), 111 none, and "d" no kingdom: those stay empty.
    assert rows == {"a": 1, "b": None, "c": None, "d": None}
    indexes = {index["name"] for index in inspect(engine).get_indexes("registered_players")}
    assert {
        "ix_registered_players_added_in_guild_id",
        "ix_registered_players_added_by_user_id",
        "ix_registered_players_kingdom",
    } <= indexes
    assert "ix_translation_logs_guild_id" in {index["name"] for index in inspect(engine).get_indexes("translation_logs")}

    # Running it again changes nothing; downgrade removes the column and the indexes.
    _run(engine, migration.upgrade)
    _run(engine, migration.downgrade)
    assert "added_in_guild_id" not in {column["name"] for column in inspect(engine).get_columns("registered_players")}
