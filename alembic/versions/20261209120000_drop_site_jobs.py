"""drop_site_jobs

The web site's jobs moved from the table ``site_jobs`` to Redis (``services/site_jobs.py``,
docs/web.md "Work the bot does for the site"): the API queues them there, the bot and the
worker take them from there, and nothing reads the table any more. A job lived minutes
and its result a week; none is carried over. A page still polling a job of the table
when the release goes out gets "not found" and is asked to try again.

Downgrade makes the table again, empty, as migrations 20261206180000 and 20261206190000
left it (for the code of before this release).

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

TABLE = "site_jobs"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        op.drop_table(TABLE)


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(TABLE):
        return
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("kind", sa.String(length=50), nullable=False),
        sa.Column("guild_id", sa.BigInteger(), nullable=True),
        sa.Column("requested_by_user_id", sa.BigInteger(), nullable=False),
        sa.Column("payload", sa.Text(), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("status", sa.String(length=20), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("result", sa.Text(), nullable=True),
        sa.Column("progress", sa.Text(), nullable=True),
        sa.Column("error", sa.String(length=50), nullable=True),
        sa.Column("message", sa.String(length=500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_site_jobs_status_created_at", TABLE, ["status", "created_at"])
    op.create_index("ix_site_jobs_requested_by_user_id", TABLE, ["requested_by_user_id"])
