"""add_kvk_posts

Two columns of ``guild_configurations`` for the KvK news the worker posts
(``handlers/kvk_posts.py``): the channel, and what was posted last. Both start empty,
which is "off".

It checks what is there first, so a second run changes nothing.

Revision ID: 20261223200000
Revises: 20261223120000
Create Date: 2026-12-23 20:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261223200000"
down_revision: Union[str, None] = "20261223120000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "guild_configurations"


def _columns() -> list[sa.Column]:
    return [
        sa.Column("kvk_post_channel_id", sa.BigInteger(), nullable=True),
        sa.Column("kvk_post_last", sa.String(40), nullable=True),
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
