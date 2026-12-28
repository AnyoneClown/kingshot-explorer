"""add_ux_state

What the bot has to remember to keep its channels tidy:

* ``guild_configurations``: where the gift-code panel and the last calendar post are, so the
  next one replaces them; the channels chat is not translated in; how many codes in a row were
  posted while nobody had added an account;
* ``scheduled_reminders``: the message a calendar ping was posted as and when to remove it;
* ``account_viewers``: whose accounts, added by somebody else, a member looks at in
  **My accounts**;
* ``alliance_notice_originals``: the text behind the **Original** button of a translated notice.

It checks what is there first, so a second run changes nothing.

Revision ID: 20261228210000
Revises: 20261223200000
Create Date: 2026-12-28 21:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "20261228210000"
down_revision: Union[str, None] = "20261223200000"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

DELETE_AT_INDEX = "ix_scheduled_reminders_delete_post_at"


def _columns() -> dict[str, list[sa.Column]]:
    return {
        "guild_configurations": [
            sa.Column("translation_skip_channel_ids", sa.Text(), nullable=True),
            sa.Column("gift_panel_channel_id", sa.BigInteger(), nullable=True),
            sa.Column("gift_panel_message_id", sa.BigInteger(), nullable=True),
            sa.Column("gift_quiet_codes", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("calendar_post_channel_id", sa.BigInteger(), nullable=True),
            sa.Column("calendar_post_message_id", sa.BigInteger(), nullable=True),
        ],
        "scheduled_reminders": [
            sa.Column("post_message_id", sa.BigInteger(), nullable=True),
            sa.Column("delete_post_at", sa.DateTime(timezone=True), nullable=True),
        ],
    }


def _tables() -> dict[str, list[sa.Column]]:
    return {
        "account_viewers": [
            sa.Column("discord_user_id", sa.BigInteger(), primary_key=True, autoincrement=False),
            sa.Column("player_id", sa.String(255), primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        ],
        "alliance_notice_originals": [
            sa.Column("key", sa.String(64), primary_key=True),
            sa.Column("language", sa.String(64), nullable=True),
            sa.Column("text", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        ],
    }


def _present(table: str) -> set[str] | None:
    """The table's columns, or None when there is no such table."""
    inspector = sa.inspect(op.get_bind())
    return {column["name"] for column in inspector.get_columns(table)} if inspector.has_table(table) else None


def _has_index() -> bool:
    inspector = sa.inspect(op.get_bind())
    return any(index["name"] == DELETE_AT_INDEX for index in inspector.get_indexes("scheduled_reminders"))


def upgrade() -> None:
    for table, columns in _columns().items():
        present = _present(table)
        for column in columns:
            if present is not None and column.name not in present:
                op.add_column(table, column)
    if _present("scheduled_reminders") is not None and not _has_index():
        op.create_index(DELETE_AT_INDEX, "scheduled_reminders", ["delete_post_at"])
    for table, columns in _tables().items():
        if _present(table) is None:
            op.create_table(table, *columns)


def downgrade() -> None:
    for table in _tables():
        if _present(table) is not None:
            op.drop_table(table)
    if _present("scheduled_reminders") is not None and _has_index():
        op.drop_index(DELETE_AT_INDEX, table_name="scheduled_reminders")
    for table, columns in _columns().items():
        present = _present(table) or set()
        for column in columns:
            if column.name in present:
                with op.batch_alter_table(table) as batch:
                    batch.drop_column(column.name)
