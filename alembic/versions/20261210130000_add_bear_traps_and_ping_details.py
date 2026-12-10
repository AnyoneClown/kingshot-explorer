"""add_bear_traps_and_ping_details

Two columns for the event pings (``services/calendar_ping_service.py``):

- ``calendar_ping_settings.bear_traps_json``: when the alliance's two Bear Traps open. The
  game opens each one when an R4/R5 starts it, and kingshot.net does not list them, so a
  manager gives one opening per trap and the bot repeats it every two days.
- ``scheduled_reminders.calendar_details``: what a calendar ping shows (each event's name,
  category, artwork, start and end), so the post can carry a picture without asking the
  calendar again when it is sent.

Nothing is backfilled: a ping written before this step is posted as text, as before.

Revision ID: 20261210130000
Revises: 20261210120000
Create Date: 2026-12-10 13:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261210130000"
down_revision: Union[str, None] = "20261210120000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = (
    ("calendar_ping_settings", lambda: sa.Column("bear_traps_json", sa.Text(), nullable=True)),
    ("scheduled_reminders", lambda: sa.Column("calendar_details", sa.Text(), nullable=True)),
)


def _has_column(inspector, table: str, column: str) -> bool:
    return inspector.has_table(table) and column in {found["name"] for found in inspector.get_columns(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table, make in COLUMNS:
        column = make()
        if inspector.has_table(table) and not _has_column(inspector, table, column.name):
            op.add_column(table, column)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table, make in COLUMNS:
        column = make()
        if _has_column(inspector, table, column.name):
            with op.batch_alter_table(table) as batch:
                batch.drop_column(column.name)
