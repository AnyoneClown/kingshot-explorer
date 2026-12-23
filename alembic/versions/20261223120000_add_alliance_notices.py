"""add_alliance_notices

Four columns of ``guild_configurations`` for the alliance notices the worker posts
(``handlers/alliance_notices.py``): the alliance's game id and its name as managers see it,
the channel, and which notice was posted last. All of them start empty, which is "off".

It checks what is there first, so a second run changes nothing.

Revision ID: 20261223120000
Revises: 20261221200000
Create Date: 2026-12-23 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261223120000"
down_revision: Union[str, None] = "20261221200000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "guild_configurations"


def _columns() -> list[sa.Column]:
    return [
        sa.Column("alliance_notice_aid", sa.BigInteger(), nullable=True),
        sa.Column("alliance_notice_name", sa.String(100), nullable=True),
        sa.Column("alliance_notice_channel_id", sa.BigInteger(), nullable=True),
        sa.Column("alliance_notice_last", sa.String(40), nullable=True),
    ]


def _present() -> set[str] | None:
    """The table's columns, or None when there is no such table."""
    inspector = sa.inspect(op.get_bind())
    return {column["name"] for column in inspector.get_columns(TABLE)} if inspector.has_table(TABLE) else None


def upgrade() -> None:
    present = _present()
    for column in _columns():
        if present is not None and column.name not in present:
            op.add_column(TABLE, column)


def downgrade() -> None:
    present = _present() or set()
    for column in _columns():
        if column.name in present:
            with op.batch_alter_table(TABLE) as batch:
                batch.drop_column(column.name)
