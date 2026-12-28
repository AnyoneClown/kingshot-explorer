"""What the bot remembers to keep its channels tidy, and the helpers every handler shares."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

from db.models import AccountViewer, AllianceNoticeOriginal, GuildConfiguration, ScheduledReminder
from handlers import command_mentions
from handlers.gift_panel import PANEL_ADD_ID, PANEL_MINE_ID, GiftPanelView, panel_buttons, pin_panel, remove_panel
from handlers.setup_prompts import channel_problem
from handlers.ui import OwnedView, site_button
from services.guild_configuration_service import (
    EDITABLE_GUILD_SETTINGS,
    GuildSettings,
    format_channel_ids,
    parse_channel_ids,
)
from services.translation_languages import post_locale
from tests.settings_fakes import synced

PATH = Path(__file__).parents[1] / "alembic/versions/20261228210000_add_ux_state.py"
SETTINGS = {
    "translation_skip_channel_ids", "gift_panel_channel_id", "gift_panel_message_id", "gift_quiet_codes",
    "calendar_post_channel_id", "calendar_post_message_id",
}


def test_the_migration_adds_what_the_models_use_runs_twice_and_goes_back(tmp_path):
    spec = importlib.util.spec_from_file_location("add_ux_state", PATH)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")

    def run(step):
        with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            step()
        found = inspect(engine)
        return {name: {column["name"] for column in found.get_columns(name)} for name in found.get_table_names()}

    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE guild_configurations (guild_id BIGINT PRIMARY KEY)"))
        connection.execute(text("CREATE TABLE scheduled_reminders (id INTEGER PRIMARY KEY, message TEXT)"))
        connection.execute(text("INSERT INTO guild_configurations VALUES (1)"))
    before = {"guild_configurations": {"guild_id"}, "scheduled_reminders": {"id", "message"}}
    after = run(migration.upgrade)
    assert after == run(migration.upgrade)
    assert after["guild_configurations"] == {"guild_id"} | SETTINGS
    assert after["scheduled_reminders"] == {"id", "message", "post_message_id", "delete_post_at"}
    for model in (AccountViewer, AllianceNoticeOriginal):
        assert after[model.__tablename__] == {column.name for column in model.__table__.columns}
    for model in (GuildConfiguration, ScheduledReminder):
        columns = {column.name for column in model.__table__.columns}
        assert after[model.__tablename__] - before[model.__tablename__] <= columns
    with engine.connect() as connection:
        assert connection.execute(text("SELECT gift_quiet_codes FROM guild_configurations")).scalar_one() == 0
    assert run(migration.downgrade) == before


def test_the_settings_can_be_saved_and_channels_are_stored_as_text():
    assert SETTINGS <= EDITABLE_GUILD_SETTINGS
    assert format_channel_ids([30, 4, 30]) == "4,30" and format_channel_ids([]) is None
    assert parse_channel_ids("4,30, x,") == {4, 30} and parse_channel_ids(None) == frozenset()
    assert GuildSettings(1, translation_skip_channel_ids="4,30").translation_skip_channels == {4, 30}


@pytest.mark.parametrize(
    "languages, expected", [(None, "en"), ("", "en"), ("en", "en"), ("uk", "uk"), ("en,uk", "en"), ("uk,ko", "uk"), ("ko", "en")]
)
def test_the_bots_own_posts_are_ukrainian_only_where_english_was_not_chosen(languages, expected):
    assert post_locale(SimpleNamespace(translation_languages=languages)) == expected
    assert post_locale(None) == "en"


def test_commands_are_named_as_links_once_their_ids_are_known():
    assert command_mentions.mention("giftadmin import") == "`/giftadmin import`"
    command_mentions.remember([synced("giftadmin", 7, "import", "roster"), synced("gift", 8)])
    assert command_mentions.mention("giftadmin import") == "</giftadmin import:7>"
    # Discord opens a subcommand, not the group.
    assert command_mentions.mention("giftadmin") == "`/giftadmin`" and command_mentions.mention("gift") == "</gift:8>"


def test_the_panels_buttons_under_another_post_are_answered_by_the_panel():
    ids = {item.custom_id for item in GiftPanelView(None).children}
    buttons = panel_buttons("uk")
    assert [button.custom_id for button in buttons] == [PANEL_ADD_ID, PANEL_MINE_ID]
    assert {button.custom_id for button in buttons} <= ids
    assert [button.label for button in buttons] == ["Додати свій ID", "Мої акаунти"]
    assert [button.style for button in buttons] == [discord.ButtonStyle.primary, discord.ButtonStyle.secondary]


@pytest.mark.asyncio
async def test_a_public_panel_leaves_only_its_links_when_it_expires():
    view = OwnedView(1)
    view.add_item(discord.ui.Button(label="Next", custom_id="next"))
    view.add_item(site_button("Open on the site", "/x"))
    view.message = SimpleNamespace(edit=AsyncMock())
    view.remove_when_expired = True
    await view.on_timeout()
    assert [item.label for item in view.children] == ["Open on the site"]
    view.message.edit.assert_awaited_once_with(view=view)


@pytest.mark.asyncio
async def test_a_panel_is_pinned_where_the_bot_may_and_the_old_one_is_removed():
    message = MagicMock(pin=AsyncMock())
    message.channel.permissions_for.return_value = discord.Permissions(pin_messages=True)
    assert await pin_panel(message) is True
    message.channel.permissions_for.return_value = discord.Permissions.none()
    assert await pin_panel(message) is False and message.pin.await_count == 1

    old = SimpleNamespace(delete=AsyncMock())
    channel = SimpleNamespace(get_partial_message=lambda message_id: old if message_id == 9 else None)
    guild = SimpleNamespace(get_channel=lambda channel_id: channel if channel_id == 5 else None)
    await remove_panel(guild, GuildSettings(1, gift_panel_channel_id=5, gift_panel_message_id=9))
    old.delete.assert_awaited_once_with()
    await remove_panel(guild, GuildSettings(1))  # nothing posted yet
    await remove_panel(guild, GuildSettings(1, gift_panel_channel_id=6, gift_panel_message_id=9))  # channel deleted
    old.delete.assert_awaited_once_with()


def test_a_closed_channel_is_described_by_what_is_missing():
    def guild(**permissions):
        channel = MagicMock()
        channel.permissions_for.return_value = discord.Permissions(**permissions)
        return SimpleNamespace(get_channel=lambda channel_id: channel if channel_id == 5 else None)

    assert channel_problem(guild(), None) is None
    assert channel_problem(guild(), 6) == "The channel was deleted."
    assert channel_problem(guild(view_channel=True, send_messages=True), 5) == "I can't post in <#5>. Missing: Embed Links."
    may = {"view_channel": True, "send_messages": True, "embed_links": True}
    assert channel_problem(guild(**may), 5) is None
    assert "Прикріплювати файли" in channel_problem(guild(**may), 5, pictures=True, locale="uk")
    assert channel_problem(guild(**may, attach_files=True), 5, pictures=True) is None
