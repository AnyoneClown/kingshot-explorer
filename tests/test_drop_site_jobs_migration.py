"""Migration 20261209120000: the site's jobs moved to Redis, so the table ``site_jobs`` goes."""

import importlib.util
from pathlib import Path

from sqlalchemy import create_engine, inspect

from tests.test_server_ownership_migration import SITE_JOBS_COLUMNS, _columns, _load, _load_later, _run

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"


def _drop():
    name = "20261209120000_drop_site_jobs"
    spec = importlib.util.spec_from_file_location(name, VERSIONS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_migrations_have_one_head():
    assert _drop().revision == "20261209120000"
    revisions, parents = set(), set()
    for path in VERSIONS.glob("*.py"):
        spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        revisions.add(module.revision)
        down = module.down_revision
        parents.update(down if isinstance(down, (tuple, list)) else [down])
    assert len(revisions - parents) == 1


def test_it_drops_the_table_once_and_downgrade_makes_it_again_as_it_was():
    engine = create_engine("sqlite://")
    _run(engine, _load().upgrade)
    _run(engine, _load_later().upgrade)
    migration = _drop()

    _run(engine, migration.upgrade)
    assert not inspect(engine).has_table("site_jobs")
    _run(engine, migration.upgrade)  # nothing left to drop
    # Only the jobs' table: the members and roles of the same release stay.
    assert inspect(engine).has_table("discord_members") and inspect(engine).has_table("discord_roles")

    _run(engine, migration.downgrade)
    assert set(_columns(engine, "site_jobs")) == SITE_JOBS_COLUMNS
    assert {index["name"] for index in inspect(engine).get_indexes("site_jobs")} == {
        "ix_site_jobs_status_created_at", "ix_site_jobs_requested_by_user_id",
    }
    _run(engine, migration.downgrade)  # already there
