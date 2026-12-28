"""The gift-code list, server rosters and limits, permissions, resumable auto-redemption and job guards
via the handler."""

import asyncio
import time
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import GiftCode, GiftCodeRedemption, GiftCodeRerun, RegisteredPlayer, User
from handlers.gift_code_handler import GiftCodeHandler
from handlers.gift_common import bounded_join
from handlers.gift_roster import RemovePlayerConfirmView, RosterView
from handlers.ui import site_url
from services.gift_code_service import GiftCodeService
from services.gift_redemption_service import FailingPlayer, RedemptionJob
from services.interaction_tracking_service import InteractionTrackingService
from services.player_info_service import PlayerLookupUnavailable
from services.player_registry_service import PlayerRegistryService
from tests.sqlite_helpers import SqliteDb

GUILD, OTHER_GUILD, NO_KINGDOM_GUILD = 1001, 2002, 3003
KINGDOM, OTHER_KINGDOM = 830, 795
# The kingdom each server chose in /settings. It decides nothing about the roster or the
# summaries: those cover the accounts added in the server.
SERVER_KINGDOMS = {GUILD: KINGDOM, OTHER_GUILD: OTHER_KINGDOM}
OPERATOR, MEMBER, OTHER_MEMBER, MANAGER = 900, 1, 2, 3
BOT_ID = 99


class FakeGiftCodeService(GiftCodeService):
    """Real persistence on SQLite, scripted upstream API."""

    def __init__(self, db, responses=None):
        super().__init__(db)
        self.responses = responses or {}
        self.calls = []
        self.completed = []
        # Codes the upstream list offers right now.
        self.active = []

    async def get_available_gift_codes(self):
        return {"success": True, "data": [{"id": index + 1, "code": code} for index, code in enumerate(self.active)]}

    async def redeem_gift_code_remote(self, player_id, gift_code, kingdom_id=None):
        self.calls.append((player_id, gift_code))
        response = self.responses.get(player_id, {"success": True, "message": "OK"})
        return await response() if callable(response) else response

    async def mark_gift_code_completed(self, code_id):
        self.completed.append(code_id)
        return await super().mark_gift_code_completed(code_id)

    async def close(self):
        return None


class FakePlayerInfo:
    def __init__(self, missing=(), unreadable=()):
        self.missing = set(missing)
        self.unreadable = set(unreadable)
        self.calls = []

    async def get_player_info(self, player_id, *, bulk=False):
        self.calls.append(player_id)
        if player_id in self.unreadable:
            raise PlayerLookupUnavailable("down")
        if player_id in self.missing:
            return None
        return {"playerId": player_id, "name": f"Gov {player_id}", "kingdom": 830, "level": 30}


class Response:
    def __init__(self):
        self.done = False
        self.deferred = None
        self.sent = []
        self.edits = []

    async def defer(self, **kwargs):
        self.done, self.deferred = True, kwargs

    async def send_message(self, content=None, **kwargs):
        self.done = True
        self.sent.append({"content": content, **kwargs})

    async def edit_message(self, **kwargs):
        self.done = True
        self.edits.append(kwargs)

    async def send_modal(self, modal):
        self.done = True

    def is_done(self):
        return self.done


class Followup:
    def __init__(self):
        self.sent = []

    async def send(self, content=None, **kwargs):
        self.sent.append({"content": content, **kwargs})
        return SimpleNamespace(id=len(self.sent), edit=AsyncMock())


class Channel:
    def __init__(self, channel_id=789, guild_id=GUILD):
        self.id = channel_id
        self.guild = SimpleNamespace(id=guild_id)
        self.sent = []

    async def send(self, **kwargs):
        self.sent.append(kwargs)
        return SimpleNamespace(edit=AsyncMock(), jump_url="https://discord.test/m")


def interaction(user_id, *, guild_id=GUILD, manage=False):
    user = SimpleNamespace(
        id=user_id, name=f"user{user_id}", discriminator="0", display_name=f"User {user_id}",
        guild_permissions=SimpleNamespace(manage_guild=manage, administrator=False), roles=[],
    )
    return SimpleNamespace(
        id=5, created_at=None, user=user, guild_id=guild_id,
        guild=SimpleNamespace(id=guild_id, name="Guild") if guild_id else None,
        response=Response(), followup=Followup(), channel=Channel(),
        edit_original_response=AsyncMock(), original_response=AsyncMock(),
    )


@pytest.fixture
def db():
    database = SqliteDb()
    with Session(database.engine) as session, session.begin():
        session.add_all([User(id=uid, username=f"u{uid}") for uid in (OPERATOR, MEMBER, OTHER_MEMBER, MANAGER, BOT_ID)])
    return database


def make_handler(
    db, *, info=None, responses=None, guild_settings=(), auto_channels=(), channels=None, kingdoms=None,
    server_limit=None,
):
    """``kingdoms`` is ``{guild_id: kingdom}`` (default ``SERVER_KINGDOMS``); it is read on
    every lookup, so a test can change a server's kingdom by changing the dict."""
    channels = channels or {}
    kingdoms = SERVER_KINGDOMS if kingdoms is None else kingdoms

    gift_channels = {settings.guild_id: settings.gift_code_channel_id for settings in guild_settings}

    async def get_settings(guild_id):
        return SimpleNamespace(
            manager_role_id=None, kingdom_id=kingdoms.get(guild_id),
            gift_code_channel_id=gift_channels.get(guild_id),
        )

    bot = SimpleNamespace(
        tree=SimpleNamespace(get_command=lambda name: None),
        user=SimpleNamespace(id=BOT_ID, name="bot", discriminator="0", display_name="Bot"),
        get_channel=lambda channel_id: channels.get(channel_id),
    )
    config = SimpleNamespace(
        admin_user_ids={OPERATOR}, max_self_registered_players=2,
        auto_redeem_channels=set(auto_channels),
    )
    async def update_for_guild(guild_id, **changes):
        for settings in guild_settings:
            if settings.guild_id == guild_id:
                vars(settings).update(changes)

    guild_config = SimpleNamespace(
        list_all=AsyncMock(return_value=list(guild_settings)),
        get_settings=AsyncMock(side_effect=get_settings),
        update_for_guild=AsyncMock(side_effect=update_for_guild),
    )
    return GiftCodeHandler(
        gift_code_service=FakeGiftCodeService(db, responses),
        player_info_service=info or FakePlayerInfo(),
        bot=bot,
        config=config,
        interaction_tracking_service=InteractionTrackingService(db),
        player_registry_service=PlayerRegistryService(db, operator_ids={OPERATOR}, server_limit=server_limit),
        guild_configuration_service=guild_config,
    )


_SERVER_KINGDOM = object()


async def register(handler, guild_id, owner, *player_ids, kingdom=_SERVER_KINGDOM):
    """Put accounts on the shared list as added in ``guild_id``, of that server's kingdom.

    ``kingdom`` overrides the stored kingdom (``None`` stores none).
    """
    if kingdom is _SERVER_KINGDOM:
        kingdom = SERVER_KINGDOMS.get(guild_id)
    stored = str(kingdom) if kingdom is not None else None
    return await handler._player_registry_service.register_players(
        [{"player_id": pid, "player_name": f"Gov {pid}", "kingdom": stored} for pid in player_ids],
        added_by_user_id=owner,
        added_in_guild_id=guild_id,
    )


def gift_server(guild_id, channel_id):
    """A server's settings row: its gift-code channel and its kingdom, if it chose one."""
    return SimpleNamespace(
        guild_id=guild_id, gift_code_channel_id=channel_id, kingdom_id=SERVER_KINGDOMS.get(guild_id),
    )


async def enabled_ids(handler):
    """Who a gift code is redeemed for."""
    return [player.player_id for player in await handler._player_registry_service.get_auto_redeem_targets()]


async def roster_ids(handler, kingdom):
    return [entry.player_id for entry in await handler._player_registry_service.list_kingdom_roster(kingdom)]


def field(embed, prefix):
    return next(f for f in embed.fields if f.name.startswith(prefix))


def roster_text(view):
    """Everything a server's list of accounts says, one text under another."""
    return "\n".join(item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay))


def roster_button(view, custom_id):
    """A button of the list, by what it does and to which account: ``toggle:401``. None when it is not there."""
    return next(
        (item for item in view.walk_children() if getattr(item, "custom_id", None) == f"roster:{custom_id}"), None
    )


def searched(view, query=""):
    """The open list after a search; an empty one shows every account."""
    view.query, view.page = query, 0
    return view.build()


async def ask_remove(handler, action, player_id):
    """Press Remove on an account (in "My accounts" or the roster); returns the bot's reply."""
    entry = await handler._player_registry_service.get_entry(player_id)
    await handler._request_remove(action, entry)
    return action.response.sent[0]


# ----------------------------------------------------------------- add accounts


@pytest.mark.asyncio
async def test_member_self_registration_cap_and_lookup_results(db):
    info = FakePlayerInfo(missing={"102"})
    handler = make_handler(db, info=info)
    action = interaction(MEMBER)

    await handler._handle_add_player_slash(action, "101, 102 103 abc")

    assert action.response.deferred["ephemeral"] is True
    assert info.calls == ["101", "102"]  # 103 is over the personal cap: no lookup
    embed = action.followup.sent[0]["embed"]
    assert action.followup.sent[0]["ephemeral"] is True
    # One account is named in the title and said once; a count of one says nothing.
    assert embed.title == "Added Gov 101" and "Governor ID `101`" in embed.description
    assert field(embed, "No player has this ID").value == "`102`"
    over = field(embed, "Over your limit").value
    assert "up to 2 accounts" in over and "`103`" in over
    assert "`abc`" in field(embed, "This is not a Governor ID").value
    assert not any("(1)" in f.name or f.name.startswith("Added") for f in embed.fields)
    # A member is not pointed to a roster they cannot open.
    assert "giftadmin" not in embed.description and "kingdom" not in embed.description
    # The button under the reply opens their own accounts.
    view = action.followup.sent[0]["view"]
    handler._handle_my_accounts = AsyncMock()
    retry, mine = view.children
    assert retry.label == "Try again" and view.retry == "102, abc"
    assert mine.label == "My accounts" and view.author_id == MEMBER and view.message is not None
    await mine.callback(action)
    handler._handle_my_accounts.assert_awaited_once_with(action)
    # The account is redeemed for and belongs to the server it was added from: it is on
    # that server's roster and on no other.
    roster = await handler._player_registry_service.list_guild_roster(GUILD)
    assert [(e.player_id, e.added_by_user_id, e.added_in_guild_id, e.enabled) for e in roster] == [
        ("101", MEMBER, GUILD, True)
    ]
    assert await handler._player_registry_service.list_guild_roster(OTHER_GUILD) == []
    assert await enabled_ids(handler) == ["101"]


@pytest.mark.asyncio
async def test_member_limit_counts_accounts_added_from_any_server_and_managers_have_none(db):
    info = FakePlayerInfo()
    handler = make_handler(db, info=info)
    await handler._handle_add_player_slash(interaction(MEMBER), "111")
    await handler._handle_add_player_slash(interaction(MEMBER, guild_id=OTHER_GUILD), "112")

    third = interaction(MEMBER, guild_id=NO_KINGDOM_GUILD)
    await handler._handle_add_player_slash(third, "113")

    embed = third.followup.sent[0]["embed"]
    # The only thing to say is the message itself, not a field of it.
    assert embed.title == "Over your limit" and embed.fields == []
    assert "`113`" in embed.description and "You can add up to 2 accounts. Remove one first" in embed.description
    assert info.calls == ["111", "112"]
    assert await handler._player_registry_service.count_owned(MEMBER) == 2

    # A manager adds a whole alliance: no personal limit, and no cap on a server's roster.
    manager = interaction(MANAGER, manage=True)
    await handler._handle_add_player_slash(manager, "121 122 123 124 125 126")

    embed = manager.followup.sent[0]["embed"]
    assert embed.title == "Added 6 accounts"
    assert "Everyone's accounts in this server: `/giftadmin roster`." in embed.description
    assert embed.fields == [] and "You can add" not in embed.description
    assert await handler._player_registry_service.count_owned(MANAGER) == 6


@pytest.mark.asyncio
async def test_account_someone_else_added_is_already_on_the_list_and_keeps_its_owner(db):
    info = FakePlayerInfo()
    handler = make_handler(db, info=info)
    await register(handler, GUILD, MEMBER, "131")

    action = interaction(OTHER_MEMBER, guild_id=OTHER_GUILD)
    await handler._handle_add_player_slash(action, "131")

    embed = action.followup.sent[0]["embed"]
    # Another server is told that much and no more: not whose it is, where, or whether its codes are on.
    assert embed.title == "This account is already added somewhere else"
    assert embed.description == (
        "`131`\nIt gets gift codes if they are switched on there. "
        "Whoever added it can check that in **My accounts**."
    )
    assert "view" not in action.followup.sent[0]
    assert info.calls == []  # a listed account is not looked up again
    entry = await handler._player_registry_service.get_entry("131")
    assert (entry.added_by_user_id, entry.added_in_guild_id) == (MEMBER, GUILD)
    assert await handler._player_registry_service.count_owned(OTHER_MEMBER) == 0
    assert await enabled_ids(handler) == ["131"]

    # In the server it belongs to, its members may see what comes of its codes.
    here = interaction(OTHER_MEMBER, guild_id=GUILD)
    await handler._handle_add_player_slash(here, "131")
    assert here.followup.sent[0]["embed"].title == "Gov 131 already gets gift codes"


@pytest.mark.asyncio
async def test_lookup_outage_is_reported_as_retry_later_not_as_not_found(db):
    info = FakePlayerInfo(unreadable={"205", "206", "207", "208"})
    handler = make_handler(db, info=info)
    action = interaction(MANAGER, manage=True)

    await handler._handle_add_player_slash(action, "201,202,203,204,205,206,207,208,209")

    embed = action.followup.sent[0]["embed"]
    # Four are asked for at a time; the rest of the list is not tried once nobody of them is answered.
    assert info.calls == ["201", "202", "203", "204", "205", "206", "207", "208"]
    assert not any(f.name.startswith("No player") for f in embed.fields)
    unchecked = field(embed, "The player search does not answer").value
    assert "Try again in a minute" in unchecked
    assert all(f"`{player_id}`" in unchecked for player_id in ("205", "208", "209"))
    assert await enabled_ids(handler) == ["201", "202", "203", "204"]


@pytest.mark.asyncio
async def test_long_result_lists_are_truncated_within_embed_limits(db):
    ids = [f"{index:025d}" for index in range(1, 61)]
    handler = make_handler(db, info=FakePlayerInfo(missing=set(ids)))
    player_ids = ",".join(ids + [f"bad{i}" * 10 for i in range(40)])

    member = interaction(MEMBER)
    await handler._handle_add_player_slash(member, player_ids)

    embed = member.followup.sent[0]["embed"]
    assert len(embed) < 6000
    assert all(len(f.value) <= 1024 for f in embed.fields)
    not_found = field(embed, "No player has these IDs")  # the personal limit of 2 limits lookups
    assert not_found.value.count("`") == 4 and "more" not in not_found.value
    over = field(embed, "Over your limit").value
    assert "more\nYou can add up to 2 accounts" in over and "…and" in over
    assert field(embed, "These are not Governor IDs")
    assert field(embed, "Too many IDs at once")

    # A manager has no limit: every ID one command accepts is looked up.
    manager = interaction(MANAGER, manage=True)
    await handler._handle_add_player_slash(manager, player_ids)

    embed = manager.followup.sent[0]["embed"]
    assert len(embed) < 6000
    assert all(len(f.value) <= 1024 for f in embed.fields)
    assert "…and" in field(embed, "No player has these IDs").value
    assert not any(f.name.startswith("Over") for f in embed.fields)
    assert field(embed, "Too many IDs at once")


@pytest.mark.asyncio
async def test_addplayer_outside_a_server_is_denied(db):
    action = interaction(MEMBER, guild_id=None)
    await make_handler(db)._handle_add_player_slash(action, "101")
    assert action.response.sent[0]["embed"].title == "Not allowed"
    assert action.response.sent[0]["ephemeral"] is True


# ------------------------------------------------------------ remove an account


@pytest.mark.asyncio
async def test_remove_is_denied_to_strangers_and_to_managers_of_other_servers(db):
    # The third server typed the same kingdom in /settings: that is not enough.
    handler = make_handler(db, kingdoms={GUILD: KINGDOM, OTHER_GUILD: OTHER_KINGDOM, NO_KINGDOM_GUILD: KINGDOM})
    await register(handler, GUILD, MEMBER, "301")
    await register(handler, GUILD, MEMBER, "302", kingdom=None)

    refused = [
        (interaction(OTHER_MEMBER), "301"),  # a member of the account's server who did not add it
        (interaction(MANAGER, guild_id=OTHER_GUILD, manage=True), "301"),  # manages another server
        (interaction(MANAGER, guild_id=NO_KINGDOM_GUILD, manage=True), "301"),  # same kingdom, other server
        (interaction(MANAGER, guild_id=NO_KINGDOM_GUILD, manage=True), "302"),
    ]
    for action, player_id in refused:
        reply = await ask_remove(handler, action, player_id)
        assert reply["embed"].title == "Not allowed" and reply["ephemeral"] is True
        assert "added in that server" in reply["embed"].description
        assert "view" not in reply
    assert await enabled_ids(handler) == ["301", "302"]

    # The server it was added from manages it, with or without a stored kingdom.
    prompt = await ask_remove(handler, interaction(MANAGER, manage=True), "302")
    assert isinstance(prompt["view"], RemovePlayerConfirmView)


@pytest.mark.asyncio
async def test_owner_removes_an_account_from_any_server_and_it_leaves_the_list(db):
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "311", "312")

    # The owner's right follows the account, not the server the command is run in.
    owner = interaction(MEMBER, guild_id=OTHER_GUILD)
    prompt = await ask_remove(handler, owner, "311")
    assert prompt["ephemeral"] is True and isinstance(prompt["view"], RemovePlayerConfirmView)
    assert "will get no more gift codes" in prompt["embed"].description
    assert await roster_ids(handler, KINGDOM) == ["311", "312"]  # nothing yet

    click = interaction(MEMBER, guild_id=OTHER_GUILD)
    await prompt["view"].confirm_button.callback(click)
    assert click.response.deferred == {}  # acknowledged before the database write
    result = click.edit_original_response.call_args.kwargs
    assert result["embed"].title == "Account removed" and result["view"] is None
    assert result["embed"].description == "Gov 311 (`311`) gets no more gift codes."

    # The account itself is gone: off its server's roster, no longer redeemed for.
    assert await handler._player_registry_service.get_entry("311") is None
    assert await roster_ids(handler, KINGDOM) == ["312"]
    assert await enabled_ids(handler) == ["312"]
    with Session(db.engine) as session:
        assert session.scalars(select(RegisteredPlayer.player_id)).all() == ["312"]

    # A confirm prompt that outlived the account says so instead of failing.
    stale = interaction(MEMBER)
    await RemovePlayerConfirmView(handler, MEMBER, prompt["view"].entry).confirm_button.callback(stale)
    assert stale.edit_original_response.call_args.kwargs["embed"].title == "Already removed"


@pytest.mark.asyncio
async def test_server_managers_and_operators_remove_accounts_they_did_not_add(db):
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "321", "322", "323")

    manager = interaction(MANAGER, manage=True)
    prompt = await ask_remove(handler, manager, "321")
    click = interaction(MANAGER, manage=True)
    await prompt["view"].confirm_button.callback(click)
    assert click.edit_original_response.call_args.kwargs["embed"].title == "Account removed"
    assert await enabled_ids(handler) == ["322", "323"]

    # An operator needs neither Manage Server nor the account's server.
    operator = interaction(OPERATOR, guild_id=OTHER_GUILD)
    prompt = await ask_remove(handler, operator, "322")
    click = interaction(OPERATOR, guild_id=OTHER_GUILD)
    await prompt["view"].confirm_button.callback(click)
    assert click.edit_original_response.call_args.kwargs["embed"].title == "Account removed"
    assert await enabled_ids(handler) == ["323"]

    # The confirm click checks again: the manager lost Manage Server in between.
    manager = interaction(MANAGER, manage=True)
    prompt = await ask_remove(handler, manager, "323")
    click = interaction(MANAGER, manage=False)
    await prompt["view"].confirm_button.callback(click)
    assert click.response.sent[0]["embed"].title == "Not allowed"
    click.edit_original_response.assert_not_called()
    assert await enabled_ids(handler) == ["323"]


# ----------------------------------------------------------- /giftadmin roster


@pytest.mark.asyncio
async def test_roster_is_for_managers_who_switch_the_accounts_of_their_server(db):
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "401")
    await register(handler, GUILD, OTHER_MEMBER, "402")
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "999")

    # Members manage their own accounts under "My accounts"; the roster is the managers' tool.
    member = interaction(MEMBER)
    await handler._handle_list_players_slash(member)
    assert member.response.sent[0]["embed"].title == "Not allowed" and member.followup.sent == []

    manager = interaction(MANAGER, manage=True)
    await handler._handle_list_players_slash(manager)
    reply = manager.followup.sent[0]
    view = reply["view"]
    assert reply["ephemeral"] is True and isinstance(view, RosterView)
    assert [e.player_id for e in view.roster] == ["401", "402"]  # this server's accounts only
    # Nothing is chosen for the manager: an account's buttons are under it, once it was looked for.
    assert "No account needs your attention." in roster_text(view)
    assert roster_button(view, "toggle:401") is None and roster_button(view, "find").label == "Find a player"

    toggle = roster_button(searched(view, "401"), "toggle:401")
    assert toggle.label == "Switch codes off" and roster_button(view, "toggle:402") is None
    await toggle.callback(interaction(MANAGER, manage=True))
    assert roster_button(view, "toggle:401").label == "Switch codes on" and "Codes are off." in roster_text(view)
    assert await enabled_ids(handler) == ["402", "999"]

    # A click by somebody who may not manage the account changes nothing.
    denied = interaction(OTHER_MEMBER)
    await toggle.callback(denied)
    assert denied.response.sent[0]["embed"].title == "Not allowed"
    assert await enabled_ids(handler) == ["402", "999"]

    # An account with codes off is on the first screen when the list is opened again.
    again = interaction(MANAGER, manage=True)
    await handler._handle_list_players_slash(again)
    assert f"**Codes are off**\nGov 401 `401`, added by <@{MEMBER}>" in roster_text(again.followup.sent[0]["view"])


@pytest.mark.asyncio
async def test_an_open_roster_checks_the_managers_rights_on_every_click(db):
    kingdoms = {GUILD: KINGDOM}
    handler = make_handler(db, kingdoms=kingdoms)
    await register(handler, GUILD, MEMBER, "421", "422")

    manager = interaction(MANAGER, manage=True)
    await handler._handle_list_players_slash(manager)
    view = manager.followup.sent[0]["view"]
    # The server's kingdom does not decide who manages an account: its server does.
    kingdoms[GUILD] = OTHER_KINGDOM

    # The manager lost Manage Server after opening the panel.
    toggle = roster_button(searched(view), "toggle:421")
    denied = interaction(MANAGER, manage=False)
    await toggle.callback(denied)
    assert denied.response.sent[0]["embed"].title == "Not allowed"

    view.failing = [FailingPlayer(player_id, None, 2, "INVALID_PLAYER_ID") for player_id in ("421", "422")]
    denied = interaction(MANAGER, manage=False)
    await handler._ask_switch_off(denied, view)
    assert denied.response.sent[0]["embed"].title == "Not allowed"
    ask = interaction(MANAGER, manage=True)
    await handler._ask_switch_off(ask, view)
    elsewhere = interaction(MANAGER, guild_id=OTHER_GUILD, manage=True)
    await ask.response.sent[0]["view"].confirm_button.callback(elsewhere)
    assert elsewhere.edit_original_response.call_args.kwargs["embed"].title == "Nothing changed"
    assert await enabled_ids(handler) == ["421", "422"]

    # The owner of an account may always switch it.
    await toggle.callback(interaction(MEMBER))
    assert await enabled_ids(handler) == ["422"]


@pytest.mark.asyncio
async def test_roster_lists_only_the_accounts_added_in_the_server(db):
    # A third server follows the same kingdom as the first: that gives it nothing of the first's.
    handler = make_handler(db, kingdoms={GUILD: KINGDOM, OTHER_GUILD: OTHER_KINGDOM, NO_KINGDOM_GUILD: KINGDOM})
    await register(handler, GUILD, MEMBER, "411")
    await register(handler, GUILD, MANAGER, "412")
    await register(handler, OTHER_GUILD, MEMBER, "413")
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "414")

    async def roster_of(guild_id):
        action = interaction(MANAGER, guild_id=guild_id, manage=True)
        await handler._handle_list_players_slash(action)
        reply = action.followup.sent[0]
        assert reply["ephemeral"] is True
        return reply

    view = (await roster_of(GUILD))["view"]
    assert (view.guild_id, view.kingdom) == (GUILD, None)
    assert [(e.player_id, e.added_by_user_id) for e in view.roster] == [("411", MEMBER), ("412", MANAGER)]
    assert roster_text(view) == (
        "### Gift-code accounts of this server\n**2 accounts**, codes are on for 2.\nNo account needs your attention."
    )
    # The site's table of the same accounts is one tap away.
    assert site_url(f"/s/{GUILD}/players") in [getattr(item, "url", None) for item in view.walk_children()]
    # Without the site, an empty search shows every account, and its manager may switch and remove each.
    assert f"**Gov 411**\n`411`, kingdom 830, added by <@{MEMBER}>" in roster_text(searched(view))
    for button in ("toggle:411", "remove:411", "toggle:412", "remove:412"):
        assert not roster_button(view, button).disabled

    # A server set to the same kingdom sees none of them, not even read-only.
    same_kingdom = await roster_of(NO_KINGDOM_GUILD)
    assert same_kingdom["embed"].title == "No accounts in this server yet" and "view" not in same_kingdom
    for hidden in ("411", "412", f"<@{MEMBER}>"):
        assert hidden not in same_kingdom["embed"].description

    other = (await roster_of(OTHER_GUILD))["view"]
    assert [(e.player_id, e.added_by_user_id) for e in other.roster] == [("413", MEMBER), ("414", OTHER_MEMBER)]


@pytest.mark.asyncio
async def test_an_operator_opens_every_account_of_a_kingdom_and_a_manager_cannot(db):
    handler = make_handler(db, kingdoms={GUILD: KINGDOM, OTHER_GUILD: KINGDOM})
    await register(handler, GUILD, MEMBER, "415")
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "416", kingdom=KINGDOM)

    operator = interaction(OPERATOR, guild_id=GUILD)
    await handler._handle_list_players_slash(operator, KINGDOM)
    view = operator.followup.sent[0]["view"]
    assert (view.guild_id, view.kingdom) == (None, "830")
    assert [e.player_id for e in view.roster] == ["415", "416"]
    assert roster_text(view).startswith("### Gift-code accounts of kingdom 830, from every server\n**2 accounts**")
    # The site has a table of a server's accounts, not of a kingdom's.
    assert not any(getattr(item, "url", None) for item in view.walk_children())
    assert roster_button(searched(view), "toggle:415") and roster_button(view, "toggle:416")

    manager = interaction(MANAGER, guild_id=GUILD, manage=True)
    await handler._handle_list_players_slash(manager, KINGDOM)
    assert "Only the bot owners" in manager.response.sent[0]["embed"].description
    assert manager.followup.sent == []


@pytest.mark.asyncio
async def test_an_empty_roster_says_how_to_fill_it(db):
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "421")

    manager = interaction(MANAGER, guild_id=NO_KINGDOM_GUILD, manage=True)
    await handler._handle_list_players_slash(manager)
    reply = manager.followup.sent[0]
    assert reply["embed"].title == "No accounts in this server yet"
    assert reply["ephemeral"] is True and "view" not in reply
    assert "`/giftadmin import`" in reply["embed"].description and "**Add my ID**" in reply["embed"].description

    await register(handler, NO_KINGDOM_GUILD, MEMBER, "422", kingdom=KINGDOM)
    again = interaction(MANAGER, guild_id=NO_KINGDOM_GUILD, manage=True)
    await handler._handle_list_players_slash(again)
    assert [e.player_id for e in again.followup.sent[0]["view"].roster] == ["422"]


@pytest.mark.asyncio
async def test_roster_kingdom_parameter_is_for_bot_operators_only(db):
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "431")
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "432")

    for action, reason in (
        (interaction(MEMBER), "manage the server's accounts"),
        (interaction(MANAGER, manage=True), "Only the bot owners"),
    ):
        await handler._handle_list_players_slash(action, kingdom=OTHER_KINGDOM)
        denial = action.response.sent[0]
        assert denial["embed"].title == "Not allowed" and denial["ephemeral"] is True
        assert reason in denial["embed"].description
        assert action.followup.sent == []

    # The operator is in a server of kingdom 830 and holds no Manage Server there.
    operator = interaction(OPERATOR)
    await handler._handle_list_players_slash(operator, kingdom=OTHER_KINGDOM)
    view = operator.followup.sent[0]["view"]
    assert view.kingdom == "795" and [e.player_id for e in view.roster] == ["432"]
    await roster_button(searched(view), "toggle:432").callback(interaction(OPERATOR))
    assert await enabled_ids(handler) == ["431"]

    # In a server without a kingdom the parameter is the operator's way in.
    elsewhere = interaction(OPERATOR, guild_id=NO_KINGDOM_GUILD)
    await handler._handle_list_players_slash(elsewhere, kingdom=KINGDOM)
    assert [e.player_id for e in elsewhere.followup.sent[0]["view"].roster] == ["431"]


@pytest.mark.asyncio
async def test_accounts_without_a_server_are_on_no_servers_roster(db):
    # Rows as an older bot left them: no server recorded, only the stored kingdom.
    with Session(db.engine) as session, session.begin():
        session.add_all([
            RegisteredPlayer(player_id="501", player_name="Legacy", kingdom="830", enabled=True, added_by_user_id=MEMBER),
            RegisteredPlayer(player_id="502", player_name="Lookup", kingdom="830", enabled=False, added_by_user_id=MEMBER),
            RegisteredPlayer(player_id="503", player_name="Nowhere", enabled=True, added_by_user_id=MEMBER),
        ])
    handler = make_handler(db)

    # The server set to their kingdom does not get them: they belong to no server.
    action = interaction(MANAGER, manage=True)
    await handler._handle_list_players_slash(action)
    assert action.followup.sent[0]["embed"].title == "No accounts in this server yet"

    # An operator still opens them by kingdom and manages them.
    operator = interaction(OPERATOR)
    await handler._handle_list_players_slash(operator, KINGDOM)
    view = operator.followup.sent[0]["view"]
    assert [e.player_id for e in view.roster] == ["501", "502"]
    assert "**2 accounts**, codes are on for 1." in roster_text(view)
    assert f"**Codes are off**\nLookup `502`, added by <@{MEMBER}>" in roster_text(view)
    assert roster_button(searched(view, "lookup"), "toggle:502").label == "Switch codes on"

    # A manager of the server set to their kingdom may not switch them either.
    manager = interaction(MANAGER, manage=True)
    assert not await handler._may_manage_entry(manager, view.roster[1])

    # An account without a stored kingdom or server is on no roster, but codes are
    # redeemed for it and its owner still has it.
    assert await roster_ids(handler, None) == []
    assert await enabled_ids(handler) == ["501", "503"]
    owned = await handler._player_registry_service.list_owned_entries(MEMBER)
    assert [(e.player_id, e.kingdom) for e in owned] == [("501", "830"), ("502", "830"), ("503", None)]


@pytest.mark.asyncio
async def test_the_roster_opens_with_the_accounts_the_game_refuses_and_switches_them_off_together(db):
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "601", "602")
    await register(handler, OTHER_GUILD, MEMBER, "699")  # fails the same way in another kingdom
    with Session(db.engine) as session, session.begin():
        for index, code in enumerate(("NEW", "OLD")):
            session.add(GiftCode(id=index + 1, code=code, created_at_api=datetime(2026, 11, 2 - index, tzinfo=UTC),
                                 auto_redeem_status="completed"))
            session.add(GiftCodeRedemption(user_id=BOT_ID, player_id="601", gift_code=code, success=True))
            for player_id in ("602", "699"):
                session.add(GiftCodeRedemption(user_id=BOT_ID, player_id=player_id, gift_code=code, success=False,
                                               error_code="INVALID_PLAYER_ID"))

    manager = interaction(MANAGER, manage=True)
    await handler._handle_list_players_slash(manager)
    view = manager.followup.sent[0]["view"]
    # The other server's account fails the same way, and is not this manager's to know of.
    assert "**The game refuses this one**\nGov 602 `602`: ID not found" in roster_text(view)
    assert "699" not in roster_text(view) and "Codes are off" not in roster_text(view)
    switch_off = roster_button(view, "off")
    assert switch_off.label == "Switch its codes off"

    # One question first, and nothing happens before it is answered.
    click = interaction(MANAGER, manage=True)
    await switch_off.callback(click)
    question = click.response.sent[0]
    assert question["ephemeral"] is True and question["embed"].title == "Switch codes off for 1 account?"
    assert "Gov 602 (`602`)" in question["embed"].description
    assert await enabled_ids(handler) == ["601", "602", "699"]

    confirm = interaction(MANAGER, manage=True)
    view.message = SimpleNamespace(edit=AsyncMock())
    await question["view"].confirm_button.callback(confirm)
    done = confirm.edit_original_response.call_args.kwargs
    assert done["embed"].title == "Codes are off for 1 account" and done["view"] is None
    assert await enabled_ids(handler) == ["601", "699"]
    # The open list shows it at once: the account has moved from one block to the other.
    view.message.edit.assert_awaited_once_with(view=view)
    assert "The game refuses" not in roster_text(view) and roster_button(view, "off") is None
    assert f"**Codes are off**\nGov 602 `602`, added by <@{MEMBER}>" in roster_text(view)


# ------------------------------------------------- entering a code the bot knows


@pytest.mark.asyncio
async def test_entering_a_code_that_is_being_redeemed_right_now_says_so(db):
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "701")
    handler._jobs.claim(RedemptionJob(gift_code="SUMMER", kind="auto"))

    action = interaction(MANAGER, manage=True)
    await handler._handle_enter_code(action, "summer")

    embed = action.followup.sent[0]["embed"]
    assert embed.title == "Already in progress"
    assert "being redeemed for every account" in embed.description
    assert handler._gift_code_service.calls == []


@pytest.mark.asyncio
async def test_a_manager_runs_a_known_code_again_for_the_accounts_without_it(db, gift_cards):
    channel, other_channel = Channel(789, GUILD), Channel(790, OTHER_GUILD)
    handler = make_handler(
        db,
        guild_settings=[gift_server(GUILD, 789), gift_server(OTHER_GUILD, 790)],
        channels={789: channel, 790: other_channel},
    )
    handler._ensure_pending_worker = lambda: None
    await register(handler, GUILD, MEMBER, "801", "803", "805")
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "802", "804")
    await handler._player_registry_service.set_players_enabled(["804"], False)
    add_code(db, 4, "CODE", status="completed")
    await handler._gift_code_service.mark_gift_code_completed(4)
    with Session(db.engine) as session, session.begin():
        session.add(GiftCodeRedemption(user_id=BOT_ID, player_id="801", gift_code="CODE", success=True))
        # Failures that looked final when the code first ran: one in each server.
        for player_id in ("802", "805"):
            session.add(GiftCodeRedemption(user_id=BOT_ID, player_id=player_id, gift_code="CODE", success=False,
                                           error_code="CASTLE_LEVEL_TOO_LOW"))

    # A member is told the bot has the code; nothing is queued.
    member = interaction(MEMBER)
    await handler._handle_enter_code(member, "CODE")
    assert member.followup.sent[0]["embed"].title == "The bot already has this code"
    assert "**My accounts**" in member.followup.sent[0]["embed"].description
    assert pending_codes(db) == []

    manager = interaction(MANAGER, manage=True)
    await handler._handle_enter_code(manager, "CODE")
    reply = manager.followup.sent[0]
    assert reply["ephemeral"] is True and reply["embed"].title == "Running the code again"
    # The manager is told about the server's own accounts, not the list's.
    assert reply["embed"].description == (
        "2 of 3 accounts do not have `CODE` yet. The bot is redeeming it for them, about 1 minute. "
        "The result will be in <#789>."
    )
    assert pending_codes(db) == ["CODE"]

    await handler._process_pending_codes()

    # The server's accounts without the code are tried, its earlier "final" failure
    # included. Another server's final failure is not this manager's to try again.
    assert handler._gift_code_service.calls == [(803, "CODE"), (805, "CODE")]
    assert pending_codes(db) == []
    # The manager's server gets a fresh summary; other servers hear nothing new.
    assert len(channel.sent) == 1 and other_channel.sent == []
    assert channel.sent[0]["embed"].title == "Gift code run again"
    assert handler._rerun_guilds == {} and handler._retry_failed == {}

    done = interaction(MANAGER, manage=True)
    await handler._handle_enter_code(done, "CODE")
    assert done.followup.sent[0]["embed"].title == "Everyone already has this code"
    assert "All 3 accounts of this server with codes on" in done.followup.sent[0]["embed"].description
    assert pending_codes(db) == []

    # An operator's re-run is for the whole list, the other server's final failure too.
    operator = interaction(OPERATOR)
    await handler._handle_enter_code(operator, "CODE")
    assert operator.followup.sent[0]["embed"].description.startswith(
        "1 of 4 accounts on the gift-code list does not have `CODE` yet. The bot is redeeming it for that account, "
    )
    await handler._process_pending_codes()
    assert handler._gift_code_service.calls[2:] == [(802, "CODE")]

    # A server with no account of its own has nothing to run a code for.
    empty = interaction(MANAGER, guild_id=NO_KINGDOM_GUILD, manage=True)
    await handler._handle_enter_code(empty, "CODE")
    assert empty.followup.sent[0]["embed"].title == "No accounts to redeem for"
    assert pending_codes(db) == []


@pytest.mark.asyncio
async def test_a_member_entering_a_code_the_game_refuses_is_told_it_no_longer_works(db):
    handler = make_handler(db)
    handler._ensure_pending_worker = lambda: None
    await register(handler, GUILD, MEMBER, "811")
    add_code(db, 6, "GONE", status="rejected")

    member = interaction(MEMBER)
    await handler._handle_enter_code(member, "GONE")

    embed = member.followup.sent[0]["embed"]
    assert embed.title == "This code is no longer valid"
    assert "already redeemed" not in embed.description and "**My accounts**" in embed.description
    assert pending_codes(db) == [] and handler._gift_code_service.calls == []


@pytest.mark.asyncio
async def test_a_manager_without_a_gift_channel_is_told_where_results_are(db):
    handler = make_handler(db)
    handler._ensure_pending_worker = lambda: None
    await register(handler, GUILD, MEMBER, "811")
    add_code(db, 5, "CODE", status="completed")
    await handler._gift_code_service.mark_gift_code_completed(5)

    manager = interaction(MANAGER, manage=True)
    await handler._handle_enter_code(manager, "CODE")
    description = manager.followup.sent[0]["embed"].description
    assert "no gift-code channel" in description and "`/settings`" in description


# --------------------------------------------------------------- auto-redemption


def add_code(db, code_id, code, *, expires_in_days=3, status="pending"):
    with Session(db.engine) as session, session.begin():
        session.add(GiftCode(
            id=code_id, code=code, created_at_api=datetime(2026, 11, 1, code_id, tzinfo=UTC),
            expires_at=datetime.now(UTC) + timedelta(days=expires_in_days), auto_redeem_status=status,
        ))


def pending_codes(db):
    with Session(db.engine) as session:
        return [c.code for c in session.scalars(select(GiftCode).where(GiftCode.auto_redeem_status == "pending"))]


@pytest.mark.asyncio
async def test_poll_resumes_pending_codes_completes_expired_ones_and_skips_busy_codes(db, monkeypatch, gift_cards):
    monkeypatch.setattr("discord.TextChannel", Channel)
    legacy, server_a, server_b = Channel(555, guild_id=None), Channel(777, GUILD), Channel(888, OTHER_GUILD)
    handler = make_handler(
        db,
        responses={902: {"success": False, "error_code": "INVALID_PLAYER_ID", "message": "Player ID does not exist."}},
        guild_settings=[gift_server(GUILD, 777), gift_server(OTHER_GUILD, 888)],
        auto_channels={555},
        channels={555: legacy, 777: server_a, 888: server_b},
    )
    await register(handler, GUILD, MEMBER, "901", "903")
    await register(handler, OTHER_GUILD, MEMBER, "902")
    add_code(db, 1, "RESUME")
    add_code(db, 2, "EXPIRED", expires_in_days=-1)
    add_code(db, 3, "BUSY")
    add_code(db, 4, "DONE", status="completed")
    handler._jobs.claim(RedemptionJob(gift_code="BUSY", kind="manual", guild_id=GUILD))
    # 901 got RESUME before a restart; it must not be requested again.
    with Session(db.engine) as session, session.begin():
        session.add(GiftCodeRedemption(user_id=BOT_ID, player_id="901", gift_code="RESUME", success=True))
    handler._gift_code_service.get_available_gift_codes = AsyncMock(return_value={"success": False, "message": "down"})

    await handler._poll_gift_codes_once()

    assert handler._gift_code_service.calls == [(902, "RESUME"), (903, "RESUME")]
    assert pending_codes(db) == ["BUSY"]
    with Session(db.engine) as session:
        logged = session.scalars(select(GiftCodeRedemption.player_id).where(GiftCodeRedemption.gift_code == "RESUME")).all()
    assert sorted(logged) == ["901", "902", "903"]

    # Global summary for the legacy channel; a server gets the summary of its own accounts,
    # and only where one of them succeeded.
    global_card, server_card = gift_cards
    assert len(legacy.sent) == 1 and global_card.stats.total == 3 and global_card.stats.counts["success"] == 2
    assert len(server_a.sent) == 1
    assert server_a.sent[0]["embed"].description.endswith("\n**All 2 accounts** have the reward. Look in your in-game mail.")
    assert server_card.stats.total == 2
    assert server_b.sent == []  # its only account failed


@pytest.mark.asyncio
async def test_each_poll_writes_only_the_codes_that_are_new_or_changed(db):
    handler = make_handler(db)
    service = handler._gift_code_service
    stores = []
    store = service.add_or_update_gift_code

    async def counted(**kwargs):
        stores.append(kwargs["code"])
        return await store(**kwargs)

    service.add_or_update_gift_code = counted
    listed = [
        {"id": 11, "code": "SPRING", "createdAt": "2026-12-01T10:00:00Z", "expiresAt": "2026-12-20T00:00:00Z"},
        {"id": 12, "code": "SUMMER", "createdAt": "2026-12-02T10:00:00Z", "expiresAt": None},
    ]

    assert await handler._record_discovered_codes(listed) == ["SPRING", "SUMMER"]
    assert await handler._record_discovered_codes(listed) == []
    assert stores == ["SPRING", "SUMMER"]

    # A new expiry is written; a code that left the list and came back is stored again.
    moved = [{**listed[0], "expiresAt": "2026-12-25T00:00:00Z"}]
    assert await handler._record_discovered_codes(moved) == []
    assert await handler._record_discovered_codes(listed) == []
    assert stores == ["SPRING", "SUMMER", "SPRING", "SPRING", "SUMMER"]
    with Session(db.engine) as session:
        spring = session.scalars(select(GiftCode).where(GiftCode.code == "SPRING")).one()
    assert spring.expires_at.replace(tzinfo=UTC) == datetime(2026, 12, 20, tzinfo=UTC)


def three_servers():
    """Gift channels of two servers with accounts and of one without any."""
    channels = {777: Channel(777, GUILD), 888: Channel(888, OTHER_GUILD), 999: Channel(999, NO_KINGDOM_GUILD)}
    settings = [gift_server(GUILD, 777), gift_server(OTHER_GUILD, 888), gift_server(NO_KINGDOM_GUILD, 999)]
    return channels, settings


@pytest.mark.asyncio
async def test_auto_summaries_cover_each_servers_own_accounts_and_nobody_elses(db, gift_cards):
    channels, settings = three_servers()
    handler = make_handler(
        db,
        responses={952: {"success": False, "error_code": "INVALID_PLAYER_ID", "message": "Player ID does not exist."}},
        guild_settings=settings,
        channels=channels,
    )
    await register(handler, GUILD, MEMBER, "951", "952")
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "953")
    # An account of another kingdom is still its server's, whatever kingdom the server follows.
    await register(handler, GUILD, MANAGER, "954", kingdom=111)
    # An account that belongs to no server: redeemed for, in no server's summary.
    await register(handler, None, OPERATOR, "955", kingdom=KINGDOM)
    add_code(db, 1, "SPLIT")
    code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]

    assert await handler._run_auto_redemption(code_row) is True

    # The code went to everyone, whichever server the account was added from.
    assert sorted(str(player_id) for player_id, _ in handler._gift_code_service.calls) == [
        "951", "952", "953", "954", "955",
    ]
    summaries = {channel_id: channel.sent for channel_id, channel in channels.items()}
    # The third server has no account of its own: it gets the code, and nobody's results.
    assert [len(sent) for sent in summaries.values()] == [1, 1, 1]
    assert "Nobody in this server gets codes from the bot yet." in summaries[999][0]["embed"].description
    assert "**2 of 3** accounts have the reward." in summaries[777][0]["embed"].description
    assert "**1 account** has the reward." in summaries[888][0]["embed"].description
    # No legacy channel is configured, so the cards are the two servers' in settings order.
    assert [(card.stats.total, card.stats.counts["success"]) for card in gift_cards] == [(3, 2), (1, 1)]


@pytest.mark.asyncio
async def test_live_announcement_counts_each_servers_own_accounts(db):
    channels, settings = three_servers()
    channels[666] = Channel(666, 4004)
    settings.append(SimpleNamespace(guild_id=4004, gift_code_channel_id=666, kingdom_id=111))
    handler = make_handler(db, guild_settings=settings, channels=channels)
    await register(handler, GUILD, MEMBER, "961", "962")
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "963")
    targets = await handler._player_registry_service.get_auto_redeem_targets()

    await handler._announce_auto_progress("LIVE", targets, [{"player_id": "961", "status_category": "success"}])

    def live(channel_id):
        (message,) = channels[channel_id].sent
        return message["embed"]

    assert live(777).description == "`LIVE`\n**1 of 2** accounts done."
    assert live(888).description == "`LIVE`\nThe bot is redeeming it for **1 account**."
    # Servers with no account of their own on the list are told of the code only.
    for channel_id in (999, 666):
        assert "Nobody in this server gets codes" in live(channel_id).description


@pytest.mark.asyncio
async def test_paused_accounts_are_reported_to_the_server_they_belong_to(db):
    channels, settings = three_servers()
    handler = make_handler(db, guild_settings=settings, channels=channels)
    operator_dm = SimpleNamespace(send=AsyncMock())
    handler._bot.get_user = lambda user_id: operator_dm if user_id == OPERATOR else None
    await register(handler, GUILD, MEMBER, "971")
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "972")
    targets = await handler._player_registry_service.get_auto_redeem_targets()
    failing = [
        FailingPlayer("971", "Gov 971", 3, "INVALID_PLAYER_ID"),
        FailingPlayer("972", "Gov 972", 3, "KINGDOM_MISMATCH"),
    ]

    await handler._notify_disabled_accounts(failing, handler._servers_of(targets))

    def notice(channel_id):
        (message,) = channels[channel_id].sent
        return message["embed"].description

    assert "`971`" in notice(777) and "`972`" not in notice(777)
    assert "`972`" in notice(888) and "`971`" not in notice(888)
    assert channels[999].sent == []  # none of them is this server's
    report = operator_dm.send.await_args.kwargs["embed"].description
    assert "accounts of every server" in report and "`971`" in report and "`972`" in report


@pytest.mark.asyncio
async def test_whoever_added_a_paused_account_is_told(db):
    channels, settings = three_servers()
    handler = make_handler(db, guild_settings=settings, channels=channels)
    dms = {user_id: SimpleNamespace(send=AsyncMock()) for user_id in (OPERATOR, MEMBER, OTHER_MEMBER)}
    handler._bot.get_user = lambda user_id: dms.get(user_id)
    await register(handler, GUILD, MEMBER, "981")
    # Accounts with no server (the public sign-up): no channel can be told about them.
    await handler._player_registry_service.register_players(
        [{"player_id": "982", "player_name": "Gov 982"}], added_by_user_id=OTHER_MEMBER, public_signup=True
    )
    await handler._player_registry_service.register_players(
        [{"player_id": "983", "player_name": "Gov 983"}], added_by_user_id=OPERATOR, public_signup=True
    )
    targets = await handler._player_registry_service.get_auto_redeem_targets()
    failing = [FailingPlayer(pid, f"Gov {pid}", 3, "INVALID_PLAYER_ID") for pid in ("981", "982", "983")]

    await handler._notify_disabled_accounts(failing, handler._servers_of(targets), handler._owners_of(targets))

    # The server's channel mentions whoever added its account, and the mention pings.
    (notice,) = channels[777].sent
    assert notice["content"] == f"<@{MEMBER}>"
    assert notice["allowed_mentions"].users is True and notice["allowed_mentions"].everyone is False
    assert notice["embed"].title == "1 account stopped getting gift codes"
    assert notice["embed"].description == (
        "The game refused it on the latest codes: the Governor ID is wrong or the player changed kingdom.\n\n"
        f"Gov 981 (`981`): ID not found, <@{MEMBER}>\n\n"
        "In **My accounts**, remove a wrong ID and add the right one, or switch the codes on again. "
        "A manager can do it in `/giftadmin roster`."
    )
    # The panel's own button, which the bot answers whichever process posted it.
    (mine,) = notice["view"].children
    assert (mine.label, mine.custom_id, mine.style) == (
        "My accounts", "giftpanel:mine", discord.ButtonStyle.secondary,
    )
    dms[MEMBER].send.assert_not_awaited()  # told in the channel already
    # The account with no server: its owner gets a DM with a link to their accounts.
    sent = dms[OTHER_MEMBER].send.await_args.kwargs
    assert "`982`" in sent["embed"].description and "`981`" not in sent["embed"].description
    assert "giftadmin" not in sent["embed"].description
    (button,) = sent["view"].children
    assert button.url.endswith("/me/players")
    # An operator who added one hears once, in the report about every account.
    (operator_dm,) = dms[OPERATOR].send.await_args_list
    assert "accounts of every server" in operator_dm.kwargs["embed"].description


@pytest.mark.asyncio
async def test_new_codes_are_discovered_as_pending_and_redeemed(db):
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "911")
    handler._gift_code_service.get_available_gift_codes = AsyncMock(return_value={"success": True, "data": [
        {"id": 50, "code": "FRESH", "createdAt": "2026-11-05T10:00:00Z", "expiresAt": "2099-01-01T00:00:00Z"},
        {"id": 51, "code": "BROKEN", "createdAt": "not-a-date"},
    ]})

    await handler._poll_gift_codes_once()

    assert handler._gift_code_service.calls == [(911, "FRESH")]
    assert pending_codes(db) == []


@pytest.mark.asyncio
async def test_shutdown_keeps_interrupted_auto_code_pending_with_results_saved(db):
    release = asyncio.Event()
    started = asyncio.Event()

    async def blocked():
        started.set()
        await release.wait()
        return {"success": True, "message": "OK"}

    handler = make_handler(db, responses={922: blocked})
    handler.SHUTDOWN_GRACE_SECONDS = 0.05
    await register(handler, GUILD, MEMBER, "921", "922", "923")
    add_code(db, 1, "LONG")
    code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]

    run = asyncio.create_task(handler._run_auto_redemption(code_row))
    await asyncio.wait_for(started.wait(), timeout=1)
    await handler.shutdown()

    assert await asyncio.wait_for(run, timeout=1) is False
    assert pending_codes(db) == ["LONG"]
    assert handler._gift_code_service.completed == []
    with Session(db.engine) as session:
        # The probe and the finished batch peer are saved; the hung player is retried later.
        assert sorted(session.scalars(select(GiftCodeRedemption.player_id)).all()) == ["921", "923"]
    assert handler._jobs.get("LONG") is None
    calls_before = list(handler._gift_code_service.calls)
    await handler._poll_gift_codes_once()  # closing: no new work
    assert handler._gift_code_service.calls == calls_before


def test_shutdown_cleanup_is_registered_with_the_bot(db):
    names = []
    bot = SimpleNamespace(add_cleanup=lambda name, callback: names.append(name))
    GiftCodeHandler(FakeGiftCodeService(db), FakePlayerInfo(), bot, SimpleNamespace(admin_user_ids=set()))
    assert names == ["gift-code API client", "gift-code redemption jobs"]


def test_bounded_join_marks_the_rest():
    assert bounded_join([]) == "None"
    assert bounded_join(["a", "b"], separator=", ") == "a, b"
    joined = bounded_join([f"item-{i:03d}" for i in range(200)], limit=100)
    assert len(joined) <= 100 and joined.endswith("more") and "…and" in joined
    assert len(bounded_join(["x" * 5000], limit=50)) <= 50
    # A private reply ends in the reader's language.
    ukrainian = bounded_join([f"item-{i:03d}" for i in range(200)], limit=100, locale=discord.Locale.ukrainian)
    assert len(ukrainian) <= 100 and "…і ще " in ukrainian and "more" not in ukrainian
    assert discord  # module used for the TextChannel patch target


# ------------------------------------------------------------- review fixes


@pytest.mark.asyncio
async def test_entering_a_code_is_refused_while_shutting_down(db):
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "921")
    handler._closing = True

    action = interaction(MANAGER, manage=True)
    await handler._handle_enter_code(action, "CODE")

    assert action.followup.sent[0]["embed"].title == "The bot is restarting"
    assert handler._gift_code_service.calls == [] and handler._jobs.active_jobs() == []


@pytest.mark.asyncio
async def test_temporary_failures_keep_the_auto_code_pending_and_retry_only_those_players(db):
    outage = {"success": False, "error_code": "API_ERROR", "message": "Service unavailable"}
    responses = {932: outage}
    handler = make_handler(db, responses=responses)
    handler._redemption.REDEEM_RETRY_DELAY_SECONDS = 0
    handler._redemption.REDEEM_RETRY_MAX_DELAY_SECONDS = 0
    await register(handler, GUILD, MEMBER, "931", "932")
    add_code(db, 7, "FLAKY")
    code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]

    assert await handler._run_auto_redemption(code_row) is False
    assert pending_codes(db) == ["FLAKY"]
    assert handler._auto_retry_after.get("flaky") or handler._auto_retry_after.get("FLAKY")

    # The outage is over: the next pass retries only the unsettled player and completes.
    responses.pop(932)
    handler._gift_code_service.calls.clear()
    code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]
    assert await handler._run_auto_redemption(code_row) is True
    assert [str(player_id) for player_id, _ in handler._gift_code_service.calls] == ["932"]
    assert pending_codes(db) == []


@pytest.mark.asyncio
async def test_retry_pass_edits_the_first_announcement_instead_of_posting_again(db, gift_cards):
    outage = {"success": False, "error_code": "API_ERROR", "message": "Service unavailable"}
    responses = {942: outage}
    channel = Channel(channel_id=789, guild_id=GUILD)
    handler = make_handler(
        db,
        responses=responses,
        guild_settings=[gift_server(GUILD, 789)],
        channels={789: channel},
    )
    handler._redemption.REDEEM_RETRY_DELAY_SECONDS = 0
    handler._redemption.REDEEM_RETRY_MAX_DELAY_SECONDS = 0
    await register(handler, GUILD, MEMBER, "941", "942")
    add_code(db, 8, "WOBBLY")
    posted = SimpleNamespace(edit=AsyncMock())

    async def send(**kwargs):
        channel.sent.append(kwargs)
        return posted

    channel.send = send

    code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]
    assert await handler._run_auto_redemption(code_row) is False

    # The first pass posts at once and says what is still to come.
    assert len(channel.sent) == 1
    first = channel.sent[0]["embed"]
    assert first.description.endswith("The game has not answered for 1 yet, the bot keeps trying.")
    assert gift_cards[0].stats.counts["success"] == 1 and gift_cards[0].title == "Redeeming · retrying 1"

    responses.pop(942)
    code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]
    assert await handler._run_auto_redemption(code_row) is True

    # The final pass edits that message rather than posting a second summary.
    assert len(channel.sent) == 1
    posted.edit.assert_awaited_once()
    final = posted.edit.await_args.kwargs["embed"]
    assert final.description.endswith("\n**All 2 accounts** have the reward. Look in your in-game mail.")
    assert gift_cards[-1].stats.counts["success"] == 2 and gift_cards[-1].title == "Gift code redeemed"
    assert handler._auto_announcements == {}


# ------------------------------------------------- active codes for new accounts


def announcing_channel(channel_id, guild_id):
    """A channel whose announcement can be found again by its message ID, like after a restart."""
    channel = Channel(channel_id, guild_id)
    posted = SimpleNamespace(id=555, edit=AsyncMock())

    async def send(**kwargs):
        channel.sent.append(kwargs)
        return posted

    channel.send = send
    channel.get_partial_message = lambda message_id: posted
    channel.posted = posted
    return channel


@pytest.mark.asyncio
async def test_a_new_account_gets_the_active_codes_and_no_new_announcement(db, gift_cards):
    channel, other_channel = announcing_channel(789, GUILD), announcing_channel(790, OTHER_GUILD)
    handler = make_handler(
        db,
        guild_settings=[gift_server(GUILD, 789), gift_server(OTHER_GUILD, 790)],
        channels={789: channel, 790: other_channel},
    )
    handler._ensure_pending_worker = lambda: None
    await register(handler, GUILD, MEMBER, "951")
    add_code(db, 9, "LIVE")
    add_code(db, 10, "GONE", status="completed")  # finished and no longer offered
    await handler._process_pending_codes()
    assert handler._gift_code_service.calls == [(951, "LIVE")]
    # The other server has no accounts: it is told of the code once.
    assert len(channel.sent) == 1 and len(other_channel.sent) == 1

    # Somebody signs up while LIVE still works.
    handler._gift_code_service.active = ["LIVE", "UNSEEN"]
    newcomer = interaction(OTHER_MEMBER)
    await handler._handle_add_player_slash(newcomer, "952")
    assert "The codes active now arrive in a few minutes" in newcomer.followup.sent[0]["embed"].description
    # Only the active code the bot knows is queued again.
    assert pending_codes(db) == ["LIVE"]

    await handler._process_pending_codes()

    # One request: the new account. Everyone with a stored result is skipped.
    assert handler._gift_code_service.calls == [(951, "LIVE"), (952, "LIVE")]
    assert pending_codes(db) == []
    # The summary that exists is brought up to date; nothing new is posted anywhere.
    assert len(channel.sent) == 1 and len(other_channel.sent) == 1
    channel.posted.edit.assert_awaited_once()
    other_channel.posted.edit.assert_not_awaited()
    assert gift_cards[-1].stats.counts["success"] == 2


@pytest.mark.asyncio
async def test_accounts_added_while_a_code_is_running_get_another_pass(db, gift_cards):
    handler = make_handler(db)
    handler._ensure_pending_worker = lambda: None
    handler._gift_code_service.active = ["LIVE"]
    await register(handler, GUILD, MEMBER, "961")
    add_code(db, 11, "LIVE")
    queued = []

    async def added_mid_run():
        # The run already took its list of accounts when this one is registered.
        await register(handler, GUILD, OTHER_MEMBER, "962")
        queued.append(await handler._catch_up_new_accounts())
        return {"success": True, "message": "OK"}

    handler._gift_code_service.responses[961] = added_mid_run

    await handler._process_pending_codes()
    assert queued == [1]
    assert handler._gift_code_service.calls == [(961, "LIVE")]
    assert pending_codes(db) == ["LIVE"] and handler._reopen_after_run == set()

    await handler._process_pending_codes()
    assert handler._gift_code_service.calls == [(961, "LIVE"), (962, "LIVE")]
    assert pending_codes(db) == []


@pytest.mark.asyncio
async def test_a_quiet_re_run_leaves_the_summary_alone_when_the_code_stopped_working(db, gift_cards):
    channel = announcing_channel(789, GUILD)
    handler = make_handler(db, guild_settings=[gift_server(GUILD, 789)], channels={789: channel})
    handler._ensure_pending_worker = lambda: None
    handler._gift_code_service.active = ["LIMITED"]
    await register(handler, GUILD, MEMBER, "971")
    add_code(db, 12, "LIMITED")
    await handler._process_pending_codes()
    assert len(channel.sent) == 1

    # The claim limit was reached before the next member signed up.
    handler._gift_code_service.responses[972] = {
        "success": False, "error_code": "GIFT_CODE_CLAIM_LIMIT_REACHED", "message": "Gift code claim limit has been reached.",
    }
    await register(handler, GUILD, OTHER_MEMBER, "972")
    assert await handler._catch_up_new_accounts() == 1
    await handler._process_pending_codes()

    assert pending_codes(db) == []
    channel.posted.edit.assert_not_awaited()
    assert len(channel.sent) == 1


@pytest.mark.asyncio
async def test_a_queued_re_run_whose_code_expired_is_closed_without_touching_its_summary(db, gift_cards):
    channel = announcing_channel(789, GUILD)
    handler = make_handler(db, guild_settings=[gift_server(GUILD, 789)], channels={789: channel})
    handler._ensure_pending_worker = lambda: None
    handler._gift_code_service.active = ["SHORT"]
    await register(handler, GUILD, MEMBER, "981")
    add_code(db, 13, "SHORT")
    await handler._process_pending_codes()
    await register(handler, GUILD, OTHER_MEMBER, "982")
    assert await handler._catch_up_new_accounts() == 1

    with Session(db.engine) as session, session.begin():
        session.get(GiftCode, 13).expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await handler._process_pending_codes()

    assert pending_codes(db) == []
    assert handler._gift_code_service.calls == [(981, "SHORT")]
    assert len(channel.sent) == 1
    channel.posted.edit.assert_not_awaited()


# ------------------------------------------------------------ server limit


@pytest.mark.asyncio
async def test_a_server_holds_a_limited_number_of_accounts_its_members_add(db):
    info = FakePlayerInfo()
    handler = make_handler(db, info=info, server_limit=3)

    manager = interaction(MANAGER, manage=True)
    await handler._handle_add_player_slash(manager, "1001 1002 1003 1004 1005")

    embed = manager.followup.sent[0]["embed"]
    assert embed.title == "Added 3 accounts"
    over = field(embed, "The server's limit is reached").value
    assert "`1004`" in over and "`1005`" in over and "3 accounts added by its members" in over
    assert info.calls == ["1001", "1002", "1003"]  # no lookups for accounts that cannot be added
    assert await handler._player_registry_service.count_server_accounts(GUILD) == 3

    # Another server has its own room; the bot operator is not limited and not counted.
    elsewhere = interaction(MANAGER, guild_id=OTHER_GUILD, manage=True)
    await handler._handle_add_player_slash(elsewhere, "2001")
    assert elsewhere.followup.sent[0]["embed"].title == "Added Gov 2001"
    operator = interaction(OPERATOR)
    await handler._handle_add_player_slash(operator, "1006 1007")
    assert operator.followup.sent[0]["embed"].title == "Added 2 accounts"
    assert await handler._player_registry_service.count_server_accounts(GUILD) == 3

    # The roster shows how full the server is.
    roster = interaction(MANAGER, manage=True)
    await handler._handle_list_players_slash(roster)
    assert "**5 accounts**, codes are on for 5. Of the server's limit, 3 of 3 are used." in roster_text(
        roster.followup.sent[0]["view"]
    )


@pytest.mark.asyncio
async def test_accounts_over_their_servers_limit_are_not_redeemed(db):
    # Rows from before the limit: four members' accounts in one server, the earliest first.
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with Session(db.engine) as session, session.begin():
        for index, player_id in enumerate(("504", "501", "503", "502")):
            session.add(RegisteredPlayer(
                player_id=player_id, enabled=True, added_by_user_id=MEMBER, added_in_guild_id=GUILD,
                created_at=start + timedelta(days=index),
            ))
        session.add_all([
            # Disabled accounts are not redeemed, so they take no place.
            RegisteredPlayer(player_id="505", enabled=False, added_by_user_id=MEMBER, added_in_guild_id=GUILD,
                             created_at=start - timedelta(days=1)),
            RegisteredPlayer(player_id="600", enabled=True, added_by_user_id=OPERATOR, added_in_guild_id=GUILD,
                             created_at=start + timedelta(days=9)),
            RegisteredPlayer(player_id="700", enabled=True, added_by_user_id=MEMBER, added_in_guild_id=OTHER_GUILD,
                             created_at=start + timedelta(days=9)),
            RegisteredPlayer(player_id="800", enabled=True, added_by_user_id=MEMBER, created_at=start),
        ])
    handler = make_handler(db, server_limit=2)

    # The two earliest enabled accounts fill GUILD's places; the operator's account,
    # another server's and one without a recorded server are not limited.
    assert sorted(await enabled_ids(handler)) == ["501", "504", "600", "700", "800"]
    assert await enabled_ids(make_handler(db)) == ["501", "502", "503", "504", "600", "700", "800"]


@pytest.mark.asyncio
async def test_an_alliance_import_switches_back_on_only_the_accounts_its_server_manages(db):
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "1101")
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "1102")
    await handler._player_registry_service.set_players_enabled(["1101", "1102"], False)

    outcome = await handler._player_registry_service.register_players(
        [{"player_id": "1101"}, {"player_id": "1102"}],
        added_by_user_id=MANAGER,
        added_in_guild_id=GUILD,
        enable_existing=True,
    )

    assert outcome.reenabled == ["1101"]
    assert await enabled_ids(handler) == ["1101"]
    assert (await handler._player_registry_service.get_entry("1102")).added_in_guild_id == OTHER_GUILD


@pytest.mark.asyncio
async def test_a_manager_runs_a_finished_code_again_at_most_once_an_hour(db):
    handler = make_handler(db)
    handler._ensure_pending_worker = lambda: None
    await register(handler, GUILD, MEMBER, "1201")
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "1202")
    add_code(db, 21, "AGAIN", status="completed")
    await handler._gift_code_service.mark_gift_code_completed(21)

    first = interaction(MANAGER, manage=True)
    await handler._handle_enter_code(first, "AGAIN")
    assert first.followup.sent[0]["embed"].title == "Running the code again"
    await handler._gift_code_service.mark_gift_code_completed(21)

    second = interaction(MANAGER, manage=True)
    await handler._handle_enter_code(second, "AGAIN")
    reply = second.followup.sent[0]["embed"]
    assert reply.title == "This code ran less than an hour ago" and "again in about" in reply.description
    assert pending_codes(db) == []

    # The hour is the server's own: another server neither waits for it nor is told of it.
    elsewhere = interaction(MANAGER, guild_id=OTHER_GUILD, manage=True)
    await handler._handle_enter_code(elsewhere, "AGAIN")
    assert elsewhere.followup.sent[0]["embed"].title == "Running the code again"
    await handler._gift_code_service.mark_gift_code_completed(21)
    for guild_id in (GUILD, OTHER_GUILD):
        waiting = interaction(MANAGER, guild_id=guild_id, manage=True)
        await handler._handle_enter_code(waiting, "AGAIN")
        assert waiting.followup.sent[0]["embed"].title == "This code ran less than an hour ago"

    # Operators are not limited.
    operator = interaction(OPERATOR)
    await handler._handle_enter_code(operator, "AGAIN")
    assert operator.followup.sent[0]["embed"].title == "Running the code again"


@pytest.mark.asyncio
async def test_a_re_run_asked_for_by_name_follows_the_same_rule_and_the_hour_survives_a_restart(db):
    # What the web site asks for: no Discord interaction, only the code's name and the server.
    handler = make_handler(db)
    handler._ensure_pending_worker = lambda: None
    await register(handler, GUILD, MEMBER, "1301")
    add_code(db, 22, "LATER", status="completed")
    await handler._gift_code_service.mark_gift_code_completed(22)

    # A code the bot does not have is not handed to it this way, nor is anything that is not a code.
    assert (await handler.request_rerun("NEWCODE", GUILD, is_operator=False)).status == "unknown"
    assert (await handler.request_rerun("not a code!", GUILD, is_operator=False)).status == "unknown"
    # A server with no account without the code has nothing to run.
    assert (await handler.request_rerun("LATER", OTHER_GUILD, is_operator=False)).status == "not_needed"

    queued = await handler.request_rerun(" LATER ", GUILD, is_operator=False)
    assert (queued.status, queued.missing, queued.total) == ("queued", 1, 1)
    assert pending_codes(db) == ["LATER"]
    assert (await handler.request_rerun("LATER", GUILD, is_operator=False)).status == "running"
    with Session(db.engine) as session:
        assert [(row.gift_code, row.guild_id) for row in session.scalars(select(GiftCodeRerun))] == [("LATER", GUILD)]

    # A restarted bot remembers nothing but what it stored: the server's hour still holds,
    # and it is no other server's.
    await handler._gift_code_service.mark_gift_code_completed(22)
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "1302")
    restarted = make_handler(db)
    restarted._ensure_pending_worker = lambda: None
    again = await restarted.request_rerun("LATER", GUILD, is_operator=False)
    assert again.status == "too_soon" and 3500 < again.wait_seconds <= 3600
    assert pending_codes(db) == []
    assert (await restarted.request_rerun("LATER", OTHER_GUILD, is_operator=False)).status == "queued"
    await handler._gift_code_service.mark_gift_code_completed(22)
    assert (await restarted.request_rerun("LATER", GUILD, is_operator=True)).status == "queued"

    restarted._closing = True
    assert (await restarted.request_rerun("LATER", GUILD, is_operator=True)).status == "unavailable"


@pytest.mark.asyncio
async def test_re_run_times_that_limit_nothing_any_more_are_forgotten(db):
    service = FakeGiftCodeService(db)
    await service.mark_manager_rerun("LATER", GUILD)
    with Session(db.engine) as session, session.begin():
        session.add(GiftCodeRerun(gift_code="OLD", guild_id=GUILD, rerun_at=datetime.now(UTC) - timedelta(days=15)))

    assert await service.purge_manager_reruns() == 1

    assert await service.get_manager_rerun("OLD", GUILD) is None
    assert await service.get_manager_rerun("LATER", GUILD) is not None
    assert await service.get_manager_rerun("LATER", OTHER_GUILD) is None


def test_retry_waits_grow_with_each_pass_and_outages_wait_longest():
    delay = GiftCodeHandler._transient_retry_delay
    assert [delay(passes, False) for passes in range(1, 7)] == [120, 300, 600, 900, 900, 900]
    assert delay(1, True) == 900 and delay(0, True) == 900


@pytest.mark.asyncio
async def test_first_pass_with_a_few_temporary_failures_retries_within_minutes(db):
    outage = {"success": False, "error_code": "API_ERROR", "message": "Service unavailable"}
    handler = make_handler(db, responses={932: outage})
    handler._redemption.REDEEM_RETRY_DELAY_SECONDS = 0
    handler._redemption.REDEEM_RETRY_MAX_DELAY_SECONDS = 0
    await register(handler, GUILD, MEMBER, "931", "932")
    add_code(db, 8, "SOON")
    code_row = (await handler._gift_code_service.list_pending_gift_codes())[0]

    before = time.monotonic()
    assert await handler._run_auto_redemption(code_row) is False
    retry_at = handler._auto_retry_after.get("soon") or handler._auto_retry_after.get("SOON")
    assert before + 115 <= retry_at <= time.monotonic() + 120
