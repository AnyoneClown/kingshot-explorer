"""add_site_manager_features

What the web site's manager pages need the bot to write down:

- ``site_jobs.progress``: how far a long job is (an alliance import), for the page that
  waits for it;
- ``gift_code_reruns``: when a server's manager last ran a finished code again, a row per
  code and server, so the hourly limit survives a restart and the site can say when that
  server's next run is allowed (one server's time is never another's);
- ``discord_members.manages_server``: Administrator or Manage Server itself. Only those
  members may choose the manager role, in Discord and on the site.

Nothing is backfilled: ``manages_server`` is false until the bot's next pass over its
servers, which runs when it starts.

Revision ID: 20261206190000
Revises: 20261206180000
Create Date: 2026-12-06 19:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261206190000"
down_revision: Union[str, None] = "20261206180000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

RERUNS = "gift_code_reruns"
COLUMNS = (
    ("site_jobs", lambda: sa.Column("progress", sa.Text(), nullable=True)),
    (
        "discord_members",
        lambda: sa.Column("manages_server", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    ),
)


def _has_column(inspector, table: str, column: str) -> bool:
    return inspector.has_table(table) and column in {found["name"] for found in inspector.get_columns(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table, make in COLUMNS:
        column = make()
        if inspector.has_table(table) and not _has_column(inspector, table, column.name):
            op.add_column(table, column)
    if not inspector.has_table(RERUNS):
        op.create_table(
            RERUNS,
            sa.Column("gift_code", sa.String(length=255), nullable=False),
            sa.Column("guild_id", sa.BigInteger(), nullable=False),
            sa.Column("rerun_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("gift_code", "guild_id"),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table(RERUNS):
        op.drop_table(RERUNS)
    for table, make in COLUMNS:
        column = make()
        if _has_column(inspector, table, column.name):
            op.drop_column(table, column.name)
