"""add_public_signup

The public sign-up on the web site (``services/public_signup.py``): anyone who signs in
with Discord, in a server with the bot or not, may add their own KingShot accounts to the
gift-code list.

- ``registered_players.public_signup``: the account was added that way. It has no server;
  false for every account added before this step and for every account added in a server.
- ``site_settings``: settings of the whole bot that the owners change on the site, one row
  per key. A key without a row has its default in the code (both switches of the public
  sign-up are on), so nothing is inserted here.

Revision ID: 20261211160000
Revises: 20261210130000
Create Date: 2026-12-11 16:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261211160000"
down_revision: Union[str, None] = "20261210130000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PLAYERS = "registered_players"
COLUMN = "public_signup"
SETTINGS = "site_settings"


def _has_column(inspector, table: str, column: str) -> bool:
    return inspector.has_table(table) and column in {found["name"] for found in inspector.get_columns(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table(PLAYERS) and not _has_column(inspector, PLAYERS, COLUMN):
        op.add_column(PLAYERS, sa.Column(COLUMN, sa.Boolean(), server_default=sa.false(), nullable=False))
    if not inspector.has_table(SETTINGS):
        op.create_table(
            SETTINGS,
            sa.Column("key", sa.String(length=64), nullable=False),
            sa.Column("value", sa.String(length=256), nullable=False),
            sa.Column("updated_by_user_id", sa.BigInteger(), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.PrimaryKeyConstraint("key"),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table(SETTINGS):
        op.drop_table(SETTINGS)
    if _has_column(inspector, PLAYERS, COLUMN):
        with op.batch_alter_table(PLAYERS) as batch:
            batch.drop_column(COLUMN)
