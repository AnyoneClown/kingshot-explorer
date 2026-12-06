"""add_player_avatar_wanted_at

``registered_players.avatar_wanted_at``: set by the web site when someone opens a player,
so the bot checks that player's in-game photo within minutes instead of in its weekly turn.

Revision ID: 20261206150000
Revises: 20261206140000
Create Date: 2026-12-06 15:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261206150000"
down_revision: Union[str, None] = "20261206140000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(inspector) -> set[str]:
    return {column["name"] for column in inspector.get_columns("registered_players")}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("registered_players") and "avatar_wanted_at" not in _columns(inspector):
        op.add_column("registered_players", sa.Column("avatar_wanted_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("registered_players") and "avatar_wanted_at" in _columns(inspector):
        op.drop_column("registered_players", "avatar_wanted_at")
