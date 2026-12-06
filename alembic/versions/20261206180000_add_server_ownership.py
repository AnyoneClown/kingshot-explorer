"""add_server_ownership

The web site now revolves around the Discord server: a visitor sees and changes only
what belongs to a server they are in. For that the bot writes down, and the site reads:

- ``discord_members``: who is in each server the bot is in, and whether they manage the
  bot there;
- ``discord_roles``: each server's roles, to pick a manager role or a reminder's pings;
- ``discord_channels.bot_can_post``: whether the bot may post in a channel;
- ``site_jobs``: work the site asks the bot to do (it needs Discord or the game).

Nothing is backfilled: the bot fills the first three on its next start, and accounts
without a server (``registered_players.added_in_guild_id`` empty) stay as they are.

Revision ID: 20261206180000
Revises: 20261206150000
Create Date: 2026-12-06 18:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261206180000"
down_revision: Union[str, None] = "20261206150000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(inspector, table: str) -> set[str]:
    return {column["name"] for column in inspector.get_columns(table)}


def _updated_at() -> sa.Column:
    return sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("discord_channels") and "bot_can_post" not in _columns(inspector, "discord_channels"):
        op.add_column("discord_channels", sa.Column("bot_can_post", sa.Boolean(), nullable=True))

    if not inspector.has_table("discord_roles"):
        op.create_table(
            "discord_roles",
            sa.Column("role_id", sa.BigInteger(), primary_key=True),
            sa.Column("guild_id", sa.BigInteger(), nullable=False),
            sa.Column("name", sa.String(length=100), nullable=False),
            sa.Column("position", sa.Integer(), server_default=sa.text("0"), nullable=False),
            sa.Column("color", sa.Integer(), server_default=sa.text("0"), nullable=False),
            sa.Column("mentionable", sa.Boolean(), server_default=sa.text("false"), nullable=False),
            sa.Column("managed", sa.Boolean(), server_default=sa.text("false"), nullable=False),
            _updated_at(),
        )
        op.create_index("ix_discord_roles_guild_id", "discord_roles", ["guild_id"])

    if not inspector.has_table("discord_members"):
        op.create_table(
            "discord_members",
            sa.Column("guild_id", sa.BigInteger(), nullable=False),
            sa.Column("user_id", sa.BigInteger(), nullable=False),
            sa.Column("is_manager", sa.Boolean(), server_default=sa.text("false"), nullable=False),
            _updated_at(),
            sa.PrimaryKeyConstraint("guild_id", "user_id"),
        )
        # "Which servers is this visitor in" is asked on sign-in and on most requests.
        op.create_index("ix_discord_members_user_id", "discord_members", ["user_id"])

    if not inspector.has_table("site_jobs"):
        op.create_table(
            "site_jobs",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("kind", sa.String(length=50), nullable=False),
            sa.Column("guild_id", sa.BigInteger(), nullable=True),
            sa.Column("requested_by_user_id", sa.BigInteger(), nullable=False),
            sa.Column("payload", sa.Text(), server_default=sa.text("'{}'"), nullable=False),
            sa.Column("status", sa.String(length=20), server_default=sa.text("'pending'"), nullable=False),
            sa.Column("result", sa.Text(), nullable=True),
            sa.Column("error", sa.String(length=50), nullable=True),
            sa.Column("message", sa.String(length=500), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_site_jobs_status_created_at", "site_jobs", ["status", "created_at"])
        op.create_index("ix_site_jobs_requested_by_user_id", "site_jobs", ["requested_by_user_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table in ("site_jobs", "discord_members", "discord_roles"):
        if inspector.has_table(table):
            op.drop_table(table)
    if inspector.has_table("discord_channels") and "bot_can_post" in _columns(inspector, "discord_channels"):
        op.drop_column("discord_channels", "bot_can_post")
