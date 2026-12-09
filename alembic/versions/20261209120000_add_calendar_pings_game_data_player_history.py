"""add_calendar_pings_game_data_player_history

Three features in one step:

- ``calendar_ping_settings``: which kingdom calendar events a server is pinged about, in
  which channel, how many minutes before, and whom it pings. The reminder scheduler
  turns it into ordinary reminders; ``scheduled_reminders.calendar_events`` marks those
  (the occurrences each one announces, so one is never announced twice) and
  ``scheduled_reminders.expires_at`` stops a ping that would come after its event started.
- ``game_data_snapshots``: the calendar, KvK history and rankings the bot fetched for the
  web site, which never asks the game itself.
- ``player_snapshots``: a player's power and Town Center once a day, from the profiles the
  bot fetches anyway, for the growth chart and the "+X power in 7 days" line.

Nothing is backfilled.

Revision ID: 20261209120000
Revises: 20261206190000
Create Date: 2026-12-09 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261209120000"
down_revision: Union[str, None] = "20261206190000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

REMINDERS = "scheduled_reminders"
COLUMNS = (
    lambda: sa.Column("calendar_events", sa.Text(), nullable=True),
    lambda: sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
)


def _has_column(inspector, table: str, column: str) -> bool:
    return inspector.has_table(table) and column in {found["name"] for found in inspector.get_columns(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for make in COLUMNS:
        column = make()
        if inspector.has_table(REMINDERS) and not _has_column(inspector, REMINDERS, column.name):
            op.add_column(REMINDERS, column)

    if not inspector.has_table("calendar_ping_settings"):
        op.create_table(
            "calendar_ping_settings",
            sa.Column("guild_id", sa.BigInteger(), nullable=False),
            sa.Column("channel_id", sa.BigInteger(), nullable=False),
            sa.Column("lead_minutes", sa.Integer(), nullable=False),
            sa.Column("role_id", sa.BigInteger(), nullable=True),
            sa.Column("role_names_json", sa.Text(), nullable=False),
            sa.Column("events_json", sa.Text(), nullable=False),
            sa.Column("created_by_user_id", sa.BigInteger(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.PrimaryKeyConstraint("guild_id"),
        )

    if not inspector.has_table("game_data_snapshots"):
        op.create_table(
            "game_data_snapshots",
            sa.Column("key", sa.String(length=120), nullable=False),
            sa.Column("payload", sa.Text(), nullable=True),
            sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("error", sa.String(length=50), nullable=True),
            sa.PrimaryKeyConstraint("key"),
        )
        op.create_index("ix_game_data_snapshots_checked_at", "game_data_snapshots", ["checked_at"])

    if not inspector.has_table("player_snapshots"):
        op.create_table(
            "player_snapshots",
            sa.Column("player_id", sa.String(length=32), nullable=False),
            sa.Column("day", sa.Date(), nullable=False),
            sa.Column("power", sa.BigInteger(), nullable=True),
            sa.Column("town_center", sa.Integer(), nullable=True),
            sa.Column("kingdom", sa.Integer(), nullable=True),
            sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("player_id", "day"),
        )
        op.create_index("ix_player_snapshots_day", "player_snapshots", ["day"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table in ("player_snapshots", "game_data_snapshots", "calendar_ping_settings"):
        if inspector.has_table(table):
            op.drop_table(table)
    for make in COLUMNS:
        column = make()
        if _has_column(inspector, REMINDERS, column.name):
            op.drop_column(REMINDERS, column.name)
