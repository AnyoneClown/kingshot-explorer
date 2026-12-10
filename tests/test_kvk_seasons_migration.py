"""Migration 20261210120000: the table of KvK details kept by the worker."""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect

from db.models import KvkSeason

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"
NAME = "20261210120000_add_kvk_seasons"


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


def test_the_migration_makes_the_table_the_model_uses_runs_twice_and_goes_back(tmp_path):
    migration = _load()
    assert (migration.revision, migration.down_revision) == ("20261210120000", "20261209130000")
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")

    _run(engine, migration.upgrade)
    _run(engine, migration.upgrade)  # a second run finds the table and changes nothing

    columns = {column["name"] for column in inspect(engine).get_columns("kvk_seasons")}
    assert columns == {column.name for column in KvkSeason.__table__.columns}
    assert inspect(engine).get_pk_constraint("kvk_seasons")["constrained_columns"] == ["kingdom", "season"]

    _run(engine, migration.downgrade)
    assert "kvk_seasons" not in inspect(engine).get_table_names()
