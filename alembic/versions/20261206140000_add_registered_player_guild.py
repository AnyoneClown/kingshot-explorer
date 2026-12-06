"""add_registered_player_guild

``registered_players.added_in_guild_id``: the Discord server an account was added
from. Its managers manage the account and it counts toward that server's limit, instead
of every server that set the same kingdom in ``/settings`` (anyone can type any kingdom).

Existing accounts get the one server set to their kingdom; when several servers share a
kingdom (or none is set to it) the column stays empty and only bot operators and the
account's owner manage the account.

Also indexes the columns the roster, "My accounts" and the web site filter on.

Revision ID: 20261206140000
Revises: 20261206120000
Create Date: 2026-12-06 14:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261206140000"
down_revision: Union[str, None] = "20261206120000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INDEXES = (
    ("ix_registered_players_added_in_guild_id", "registered_players", "added_in_guild_id"),
    ("ix_registered_players_added_by_user_id", "registered_players", "added_by_user_id"),
    ("ix_registered_players_kingdom", "registered_players", "kingdom"),
    ("ix_translation_logs_guild_id", "translation_logs", "guild_id"),
)

# Accounts of a kingdom exactly one server is set to belong to that server.
_BACKFILL = sa.text(
    """
    UPDATE registered_players
    SET added_in_guild_id = sole.guild_id
    FROM (
        SELECT CAST(kingdom_id AS VARCHAR) AS kingdom, MIN(guild_id) AS guild_id
        FROM guild_configurations
        WHERE kingdom_id IS NOT NULL
        GROUP BY kingdom_id
        HAVING COUNT(*) = 1
    ) AS sole
    WHERE registered_players.added_in_guild_id IS NULL
      AND TRIM(registered_players.kingdom) = sole.kingdom
    """
)


def _indexes(inspector, table: str) -> set[str]:
    return {index["name"] for index in inspector.get_indexes(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "added_in_guild_id" not in {column["name"] for column in inspector.get_columns("registered_players")}:
        # CockroachDB cannot write a column added earlier in the same transaction, so the
        # column is committed before the backfill below.
        with op.get_context().autocommit_block():
            op.add_column("registered_players", sa.Column("added_in_guild_id", sa.BigInteger(), nullable=True))
    if inspector.has_table("guild_configurations"):
        op.execute(_BACKFILL)
    missing = [
        (name, table, column)
        for name, table, column in _INDEXES
        if inspector.has_table(table) and name not in _indexes(inspector, table)
    ]
    if missing:
        # Built as online schema changes, after the backfill is committed.
        with op.get_context().autocommit_block():
            for name, table, column in missing:
                op.create_index(name, table, [column])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for name, table, _column in reversed(_INDEXES):
        if inspector.has_table(table) and name in _indexes(inspector, table):
            op.drop_index(name, table_name=table)
    if "added_in_guild_id" in {column["name"] for column in inspector.get_columns("registered_players")}:
        op.drop_column("registered_players", "added_in_guild_id")
