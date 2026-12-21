"""index_wanted_player_photos

``ix_registered_players_avatar_wanted``: the players whose photo someone asked for on the
site. The bot looks for them every minute and nearly always finds none; without an index
each look reads the whole table.

It checks what is there first, so a second run changes nothing.

Revision ID: 20261221200000
Revises: 20261212120000
Create Date: 2026-12-21 20:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261221200000"
down_revision: Union[str, None] = "20261212120000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "registered_players"
NAME = "ix_registered_players_avatar_wanted"


def _present() -> bool:
    inspector = sa.inspect(op.get_bind())
    return inspector.has_table(TABLE) and NAME in {index["name"] for index in inspector.get_indexes(TABLE)}


def upgrade() -> None:
    if not _present():
        op.create_index(
            NAME, TABLE, ["avatar_wanted_at", "id"], unique=False,
            postgresql_where=sa.text("avatar_wanted_at IS NOT NULL"),
        )


def downgrade() -> None:
    if _present():
        op.drop_index(NAME, table_name=TABLE)
