"""add_discord_names_and_avatars

Server and channel names as Discord gives them (``discord_guilds``,
``discord_channels``), the Discord avatar hash of a user and the uploaded in-game
photo of a player, so the web site can show names and pictures instead of ids.

Revision ID: 20261206120000
Revises: 20261119120000
Create Date: 2026-12-06 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261206120000"
down_revision: Union[str, None] = "20261119120000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = {
    "users": (lambda: sa.Column("avatar_hash", sa.String(length=64), nullable=True),),
    "registered_players": (
        lambda: sa.Column("avatar_url", sa.String(length=512), nullable=True),
        lambda: sa.Column("avatar_checked_at", sa.DateTime(timezone=True), nullable=True),
    ),
}


def _columns(inspector, table: str) -> set[str]:
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table, builds in _COLUMNS.items():
        if not inspector.has_table(table):
            continue
        existing = _columns(inspector, table)
        for build in builds:
            column = build()
            if column.name not in existing:
                op.add_column(table, column)

    if not inspector.has_table("discord_guilds"):
        op.create_table(
            "discord_guilds",
            sa.Column("guild_id", sa.BigInteger(), primary_key=True),
            sa.Column("name", sa.String(length=100), nullable=False),
            sa.Column("icon_hash", sa.String(length=64), nullable=True),
            sa.Column("member_count", sa.Integer(), nullable=True),
            sa.Column("bot_present", sa.Boolean(), server_default=sa.text("true"), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
    if not inspector.has_table("discord_channels"):
        op.create_table(
            "discord_channels",
            sa.Column("channel_id", sa.BigInteger(), primary_key=True),
            sa.Column("guild_id", sa.BigInteger(), nullable=False),
            sa.Column("name", sa.String(length=100), nullable=False),
            sa.Column("kind", sa.String(length=20), nullable=False),
            sa.Column("category_id", sa.BigInteger(), nullable=True),
            sa.Column("position", sa.Integer(), server_default=sa.text("0"), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
        op.create_index("ix_discord_channels_guild_id", "discord_channels", ["guild_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("discord_channels"):
        op.drop_table("discord_channels")
    if inspector.has_table("discord_guilds"):
        op.drop_table("discord_guilds")
    for table, builds in _COLUMNS.items():
        if not inspector.has_table(table):
            continue
        existing = _columns(inspector, table)
        for build in reversed(builds):
            name = build().name
            if name in existing:
                op.drop_column(table, name)
