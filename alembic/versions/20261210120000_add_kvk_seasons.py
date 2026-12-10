"""add_kvk_seasons

``kvk_seasons``: each KvK of a kingdom some server plays in, with what the KingShot Data
API knows and kingshot.net does not: the pairing's stage times, the preparation points per
day and the personal top of each preparation day. The worker fills it
(``services/kvk_tracker.py``); nothing is backfilled here.

Revision ID: 20261210120000
Revises: 20261209130000
Create Date: 2026-12-10 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261210120000"
down_revision: Union[str, None] = "20261209130000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "kvk_seasons"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("kingdom", sa.Integer(), nullable=False),
        sa.Column("season", sa.Integer(), nullable=False),
        sa.Column("opponent", sa.Integer(), nullable=True),
        sa.Column("group_id", sa.Integer(), nullable=True),
        sa.Column("attack_side", sa.Integer(), nullable=True),
        sa.Column("winner", sa.Integer(), nullable=True),
        sa.Column("stage_times", sa.Text(), nullable=True),
        sa.Column("battle_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("prep", sa.Text(), nullable=True),
        sa.Column("prep_observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("boards", sa.Text(), nullable=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("kingdom", "season"),
    )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)
