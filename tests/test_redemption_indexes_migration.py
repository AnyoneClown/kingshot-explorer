"""Migration 20261212120000: the indexes of gift_code_redemptions."""

import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Column, Index, Integer, MetaData, String, Table, create_engine, inspect

from db.models import GiftCodeRedemption

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"
NAME = "20261212120000_tune_gift_code_redemption_indexes"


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


def _indexes(engine) -> dict[str, list[str]]:
    return {index["name"]: index["column_names"] for index in inspect(engine).get_indexes("gift_code_redemptions")}


def _table_before(engine) -> None:
    """The table as the earlier migrations left it."""
    metadata = MetaData()
    Table(
        "gift_code_redemptions",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("player_id", String(255), nullable=False, index=True),
        Column("gift_code", String(255), nullable=False, index=True),
        Column("success", Integer),
        Column("error_code", String(100)),
        Column("created_at", String, index=True),
        Index("ix_gift_code_redemptions_code_status_player", "gift_code", "success", "error_code", "player_id"),
    )
    metadata.create_all(engine)


def test_the_migration_swaps_the_indexes_runs_twice_and_goes_back(tmp_path):
    migration = _load()
    assert (migration.revision, migration.down_revision) == ("20261212120000", "20261211160000")
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
    _table_before(engine)
    before = _indexes(engine)

    _run(engine, migration.upgrade)
    _run(engine, migration.upgrade)  # a second run finds the new index and changes nothing

    after = _indexes(engine)
    assert after["ix_gift_code_redemptions_player_created"] == ["player_id", "created_at"]
    assert "ix_gift_code_redemptions_player_id" not in after and "ix_gift_code_redemptions_gift_code" not in after
    # What the migration leaves is what the model declares.
    declared = {index.name: [column.name for column in index.columns] for index in GiftCodeRedemption.__table__.indexes}
    for name in ("ix_gift_code_redemptions_player_created", "ix_gift_code_redemptions_code_status_player"):
        assert after[name] == declared[name]
    assert "ix_gift_code_redemptions_player_id" not in declared and "ix_gift_code_redemptions_gift_code" not in declared

    _run(engine, migration.downgrade)
    assert _indexes(engine) == before
