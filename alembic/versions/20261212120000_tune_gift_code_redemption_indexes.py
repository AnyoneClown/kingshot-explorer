"""tune_gift_code_redemption_indexes

``gift_code_redemptions`` is the largest table and the one written most: every
redemption run adds a row per account, and every index is written with it.

- ``ix_gift_code_redemptions_player_created`` (player_id, created_at): an account's
  redemptions, newest first (the account's page on the site, the bot's "redeemed already"
  check), read straight from the index instead of every redemption of the account sorted.
  It also answers every lookup by ``player_id`` alone, so
- ``ix_gift_code_redemptions_player_id`` is dropped, and
- ``ix_gift_code_redemptions_gift_code`` is dropped: ``ix_gift_code_redemptions_code_status_player``
  starts with ``gift_code`` and answers every lookup by code.

Both steps check what is there first, so a second run changes nothing.

Revision ID: 20261212120000
Revises: 20261211160000
Create Date: 2026-12-12 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261212120000"
down_revision: Union[str, None] = "20261211160000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "gift_code_redemptions"
NEW = ("ix_gift_code_redemptions_player_created", ["player_id", "created_at"])
REDUNDANT = (
    ("ix_gift_code_redemptions_player_id", ["player_id"]),
    ("ix_gift_code_redemptions_gift_code", ["gift_code"]),
)


def _indexes() -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(TABLE):
        return set()
    return {index["name"] for index in inspector.get_indexes(TABLE)}


def upgrade() -> None:
    present = _indexes()
    name, columns = NEW
    if name not in present:
        op.create_index(name, TABLE, columns, unique=False)
    for name, _columns in REDUNDANT:
        if name in present:
            op.drop_index(name, table_name=TABLE)


def downgrade() -> None:
    present = _indexes()
    for name, columns in REDUNDANT:
        if name not in present:
            op.create_index(name, TABLE, columns, unique=False)
    name, _columns = NEW
    if name in present:
        op.drop_index(name, table_name=TABLE)
