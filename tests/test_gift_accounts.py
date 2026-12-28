"""What members see of their gift-code accounts and of those somebody else added, the form for
Governor IDs, old panels that become today's, and the managers' list of accounts."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest
from discord.ui.view import ViewStore
from sqlalchemy.orm import Session

from db.models import AccountViewer, GiftCodeRedemption
from handlers.gift_alliances import GiftAlliancesMixin
from handlers.gift_members import MyAccountsView
from handlers.gift_panel import (
    PANEL_ADD_ID,
    PANEL_CODES_ID,
    PANEL_MINE_ID,
    PANEL_SUBMIT_ID,
    AddPlayerModal,
    GiftPanelView,
    SubmitCodeModal,
    build_panel_embed,
    panel_buttons,
    refresh_panel,
)
from handlers.gift_roster import RosterView
from services.gift_redemption_service import FailingPlayer
from services.guild_configuration_service import GuildSettings
from services.player_enrollment_service import Enrollment
from tests.test_gift_code_rosters import (  # noqa: F401
    BOT_ID,
    GUILD,
    MANAGER,
    MEMBER,
    NO_KINGDOM_GUILD,
    OTHER_GUILD,
    OTHER_MEMBER,
    FakePlayerInfo,
    add_code,
    db,
    field,
    interaction,
    make_handler,
    register,
    roster_button,
    roster_text,
    searched,
)
from tests.test_gift_code_ui import account_button, accounts_text, button_ids

UK, EN = discord.Locale.ukrainian, discord.Locale.american_english


def press(user_id=MEMBER, *, locale=EN, **more):
    """An interaction whose forms can be looked at."""
    action = interaction(user_id, **more)
    action.locale = locale
    action.response.send_modal = AsyncMock()
    return action


def results(database, player_id, *received):
    """What came of the codes: ``received`` reached the account."""
    with Session(database.engine) as session, session.begin():
        session.add_all(
            GiftCodeRedemption(user_id=BOT_ID, player_id=player_id, gift_code=code, success=True) for code in received
        )


async def add_id(handler, player_ids, user_id=MEMBER, **more):
    """Type IDs into the form; returns the bot's answer."""
    action = press(user_id, **more)
    await handler._handle_add_player_slash(action, player_ids)
    (reply,) = action.followup.sent
    assert reply["ephemeral"] is True
    return reply


async def my_accounts(handler, user_id=MEMBER, **more):
    action = press(user_id, **more)
    await handler._handle_my_accounts(action)
    return action.followup.sent[0]["view"]


def in_servers(handler, **members):
    """The bot is in these servers, with these members: ``in_servers(handler, s2002={1, 2})``."""
    guilds = {
        int(name[1:]): SimpleNamespace(get_member=lambda user_id, ids=ids: object() if user_id in ids else None)
        for name, ids in members.items()
    }
    handler._bot.get_guild = guilds.get


# ------------------------------------------------- an ID that is on the list already


@pytest.mark.asyncio
async def test_an_imported_player_learns_that_the_codes_come_and_sees_the_account_from_then_on(db):  # noqa: F811
    info = FakePlayerInfo()
    handler = make_handler(db, info=info)
    await register(handler, GUILD, MANAGER, "601", "602")
    add_code(db, 1, "WINTER1220", status="completed")
    add_code(db, 2, "KINGSHOTXMAS")
    results(db, "601", "WINTER1220")

    before = await my_accounts(handler)
    assert "You have not added an account yet. If a manager imported your alliance" in accounts_text(before)

    reply = await add_id(handler, "601")
    assert reply["embed"].title == "Gov 601 already gets gift codes"
    assert reply["embed"].description == (
        "This account is on this server's list, so the codes come automatically.\n"
        "Received: `WINTER1220`\nNo result yet: `KINGSHOTXMAS`"
    )
    assert [item.label for item in reply["view"].children] == ["My accounts"]
    assert info.calls == []

    view = await my_accounts(handler)
    assert accounts_text(view) == (
        "### My accounts\nYou have not added an account yet. Results of the last 2 codes.\n"
        "**Gov 601**\n`601`, kingdom 830\nReceived: `WINTER1220`\nNo result yet: `KINGSHOTXMAS`\n"
        "Somebody else added this account, so only a server manager can change it."
    )
    # To look at: who may change it stays the same.
    assert button_ids(view) == ["mine:hide:601", PANEL_ADD_ID]
    entry = await handler._player_registry_service.get_entry("601")
    assert entry.added_by_user_id == MANAGER
    assert not await handler._may_manage_entry(press(), entry)
    # Somebody else's "My accounts" is as it was.
    assert "Gov 601" not in accounts_text(await my_accounts(handler, OTHER_MEMBER))


@pytest.mark.asyncio
async def test_the_answer_about_a_listed_account_in_ukrainian_and_with_its_codes_off(db):  # noqa: F811
    handler = make_handler(db)
    await register(handler, GUILD, MANAGER, "601")

    reply = await add_id(handler, "601", locale=UK)
    assert reply["embed"].title == "Gov 601 уже отримує подарункові коди"
    assert reply["embed"].description == "Цей акаунт уже є на сервері, тож коди надходять самі."
    view = await my_accounts(handler, locale=UK)
    assert "Цей акаунт додали не ви, тож змінити його може лише менеджер сервера." in accounts_text(view)
    assert account_button(view, "mine:hide:601").label == "Не показувати"

    await handler._player_registry_service.set_players_enabled(["601"], False)
    reply = await add_id(handler, "601")
    assert (reply["embed"].title, reply["embed"].description) == (
        "Codes are off for Gov 601", "Ask a server manager to switch them on.",
    )
    assert "ask a server manager to switch them on" in accounts_text(await my_accounts(handler))
    uk = (await add_id(handler, "601", locale=UK))["embed"]
    assert (uk.title, uk.description) == (
        "Для Gov 601 коди вимкнено", "Попросіть менеджера сервера їх увімкнути.",
    )
    # Whoever can switch them on is told where.
    own = (await add_id(handler, "601", MANAGER, manage=True))["embed"].description
    assert own == "You can switch them on in **My accounts**."
    other_manager = (await add_id(handler, "601", OTHER_MEMBER, manage=True))["embed"].description
    assert other_manager == "Find the player in `/giftadmin roster` to switch them on."


@pytest.mark.asyncio
async def test_nobody_is_promised_codes_for_an_account_the_game_refuses(db):  # noqa: F811
    handler = make_handler(db)
    await register(handler, GUILD, MANAGER, "601")
    for age, code in enumerate(("WINTER1220", "FROST2026"), start=1):
        add_code(db, age, code, status="completed")
    with Session(db.engine) as session, session.begin():
        session.add_all(
            GiftCodeRedemption(
                user_id=BOT_ID, player_id="601", gift_code=code, success=False, error_code="KINGDOM_MISMATCH"
            )
            for code in ("WINTER1220", "FROST2026")
        )

    embed = (await add_id(handler, "601"))["embed"]
    assert embed.title == "The game refuses Gov 601"
    assert embed.description.startswith("Ask a server manager to check this account.\nNot received: ")
    assert "(kingdom does not match)" in embed.description
    own = (await add_id(handler, "601", MANAGER, manage=True, locale=UK))["embed"]
    assert own.title == "Гра відмовляє акаунту Gov 601"
    assert own.description.startswith("Перевірте ID правителя в грі.")

    # Not knowing is no reason to leave the question unanswered.
    handler._redemption.build_roster_health = AsyncMock(side_effect=RuntimeError("down"))
    assert (await add_id(handler, "601"))["embed"].title == "Gov 601 already gets gift codes"


@pytest.mark.asyncio
async def test_an_account_the_person_added_is_theirs_in_every_server(db):  # noqa: F811
    handler = make_handler(db)
    await register(handler, OTHER_GUILD, MEMBER, "601")

    reply = await add_id(handler, "601")
    assert reply["embed"].title == "Gov 601 already gets gift codes"
    assert reply["embed"].description == "You have already added this account, so the codes come automatically."
    assert await handler._player_registry_service.list_viewed_entries(MEMBER) == []


@pytest.mark.asyncio
async def test_results_or_a_note_that_cannot_be_read_or_kept_do_not_cost_the_answer(db):  # noqa: F811
    handler = make_handler(db)
    await register(handler, GUILD, MANAGER, "601")
    handler._gift_code_service.get_recent_gift_codes = AsyncMock(side_effect=RuntimeError("down"))
    handler._player_registry_service.remember_viewer = AsyncMock(side_effect=RuntimeError("down"))

    reply = await add_id(handler, "601")
    assert reply["embed"].title == "Gov 601 already gets gift codes"
    assert reply["embed"].description == "This account is on this server's list, so the codes come automatically."


@pytest.mark.asyncio
async def test_several_listed_accounts_are_named_and_a_pasted_alliance_is_not_remembered(db):  # noqa: F811
    handler = make_handler(db)
    await register(handler, GUILD, MANAGER, "601", "602", "603", "604")
    await register(handler, OTHER_GUILD, MANAGER, "700")
    await handler._player_registry_service.set_players_enabled(["602"], False)

    reply = await add_id(handler, "601, 602, 603, 604")
    assert (reply["embed"].title, reply["embed"].description) == (
        "Already added", "Gov 601 (`601`)\nGov 602 (`602`), codes are off\nGov 603 (`603`)\nGov 604 (`604`)",
    )
    assert await handler._player_registry_service.list_viewed_entries(MEMBER) == []

    # Together with other IDs each group has its own field.
    embed = (await add_id(handler, "601, 700, 605"))["embed"]
    assert embed.title == "Added Gov 605"
    assert field(embed, "Already added").value == "Gov 601 (`601`)"
    elsewhere = field(embed, "This account is already added somewhere else").value
    assert "`700`" in elsewhere and "Gov 700" not in elsewhere
    assert [entry.player_id for entry in await handler._player_registry_service.list_viewed_entries(MEMBER)] == ["601"]


@pytest.mark.asyncio
async def test_where_members_cannot_add_accounts_they_can_still_ask_about_one(db):  # noqa: F811
    handler = make_handler(db)
    handler._config.max_self_registered_players = 0
    await register(handler, GUILD, MANAGER, "601")

    assert (await add_id(handler, "601"))["embed"].title == "Gov 601 already gets gift codes"
    refused = await add_id(handler, "602")
    assert refused["embed"].title == "Members cannot add accounts in this bot"
    ukrainian = await add_id(handler, "602", locale=UK)
    assert ukrainian["embed"].title == "У цьому боті учасники не додають акаунти самі"
    assert refused["embed"].description == "`602`\nAsk a server manager to add your Governor ID."
    assert "view" not in refused
    assert await handler._player_registry_service.get_entry("602") is None


@pytest.mark.asyncio
async def test_the_last_three_accounts_somebody_asked_about_are_kept(db):  # noqa: F811
    handler = make_handler(db)
    registry = handler._player_registry_service
    await register(handler, GUILD, MANAGER, "601", "602", "603", "604")

    for player_id in ("601", "602", "603", "601", "604"):
        await registry.remember_viewer(MEMBER, [player_id], keep=3)
        await asyncio.sleep(0.001)
    assert [entry.player_id for entry in await registry.list_viewed_entries(MEMBER)] == ["603", "601", "604"]

    # What is no longer on the list, or was added by the member since, is not "somebody else's".
    await registry.remove_player("603")
    await registry.remove_player("604")
    await register(handler, GUILD, MEMBER, "604")
    assert [entry.player_id for entry in await registry.list_viewed_entries(MEMBER)] == ["601"]


@pytest.mark.asyncio
async def test_an_account_is_shown_only_to_members_of_its_server(db):  # noqa: F811
    handler = make_handler(db)
    await register(handler, GUILD, MANAGER, "601")
    await add_id(handler, "601")

    # Asked in another server of theirs: they are still a member of the account's.
    in_servers(handler, s1001={MEMBER})
    assert "Gov 601" in accounts_text(await my_accounts(handler, guild_id=OTHER_GUILD))
    # They left it, or the bot did.
    in_servers(handler, s1001=set())
    assert "Gov 601" not in accounts_text(await my_accounts(handler, guild_id=OTHER_GUILD))
    in_servers(handler)
    assert "Gov 601" not in accounts_text(await my_accounts(handler, guild_id=OTHER_GUILD))


@pytest.mark.asyncio
async def test_an_account_of_somebody_else_can_be_taken_out_of_my_accounts(db):  # noqa: F811
    handler = make_handler(db)
    await register(handler, GUILD, MANAGER, "601")
    await add_id(handler, "601")
    view = await my_accounts(handler)

    action = press()
    await account_button(view, "mine:hide:601").callback(action)

    assert action.response.deferred == {}  # acknowledged before the database
    action.edit_original_response.assert_awaited_once_with(view=view)
    assert "Gov 601" not in accounts_text(view) and button_ids(view) == [PANEL_ADD_ID]
    with Session(db.engine) as session:
        assert session.query(AccountViewer).count() == 0
    # It is still on the server's list.
    assert await handler._player_registry_service.get_entry("601") is not None


# --------------------------------------------------------------- the form and "Try again"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("locale", "title", "button"),
    [(EN, "No player has this ID", "Try again"), (UK, "Гравця з таким ID немає", "Спробувати ще раз")],
)
async def test_a_mistyped_id_can_be_corrected_without_typing_it_again(db, locale, title, button):  # noqa: F811
    handler = make_handler(db, info=FakePlayerInfo(missing={"12527680"}))
    reply = await add_id(handler, "12527680", locale=locale)
    assert (reply["embed"].title, reply["embed"].description) == (title, "`12527680`")
    (retry,) = reply["view"].children
    assert retry.label == button and retry.style is discord.ButtonStyle.primary

    action = press(locale=locale)
    await retry.callback(action)
    form = action.response.send_modal.await_args.args[0]
    assert isinstance(form, AddPlayerModal) and form.player_ids.default == "12527680"


@pytest.mark.asyncio
async def test_the_form_opens_again_after_a_failure_and_after_nothing_was_typed(db):  # noqa: F811
    handler = make_handler(db)
    handler._tracking_service.track_user = AsyncMock(side_effect=RuntimeError("database down"))
    reply = await add_id(handler, "601, 602")
    assert reply["embed"].title == "Could not add the accounts"
    assert reply["embed"].description == "Try again in a minute." and reply["view"].retry == "601, 602"

    empty = await add_id(make_handler(db), " , ")
    assert empty["embed"].title == "No Governor ID entered" and empty["view"].retry == ""
    action = press()
    await empty["view"].retry_button.callback(action)
    assert action.response.send_modal.await_args.args[0].player_ids.default is None


@pytest.mark.asyncio
async def test_ids_over_the_number_of_one_form_are_offered_next_only_when_there_is_room(db):  # noqa: F811
    typed = " ".join(str(number) for number in range(1000, 1052))
    handler = make_handler(db)
    assert (await add_id(handler, typed, MANAGER, manage=True))["view"].retry == "1050,1051"
    full = await add_id(handler, typed.replace("10", "20"))
    assert field(full["embed"], "Over your limit") and full["view"].retry is None


@pytest.mark.asyncio
async def test_a_full_form_comes_back_whole_when_the_player_search_did_not_answer(db):  # noqa: F811
    ids = [str(123456000 + number) for number in range(60)]
    info = FakePlayerInfo(unreadable=ids)
    handler = make_handler(db, info=info)
    reply = await add_id(handler, ",".join(ids), MANAGER, manage=True)

    action = press(MANAGER, manage=True)
    await reply["view"].retry_button.callback(action)
    typed = action.response.send_modal.await_args.args[0].player_ids.default
    assert typed.split(",") == ids

    # The search answers again: these accounts are added, and nobody else's.
    info.unreadable.clear()
    rest = await add_id(handler, typed, MANAGER, manage=True)
    await add_id(handler, rest["view"].retry, MANAGER, manage=True)
    added = await handler._player_registry_service.list_guild_roster(GUILD)
    assert sorted(entry.player_id for entry in added) == ids


@pytest.mark.asyncio
async def test_an_account_that_became_somebody_elses_cannot_be_switched_from_an_old_message(db):  # noqa: F811
    handler = make_handler(db)
    registry = handler._player_registry_service
    await register(handler, GUILD, MEMBER, "501", "502")
    view = await my_accounts(handler)
    view.message = SimpleNamespace(edit=AsyncMock())
    button = account_button(view, "mine:toggle:501")
    await registry.remove_player("501")
    await register(handler, OTHER_GUILD, OTHER_MEMBER, "501")

    click = press()
    await button.callback(click)

    (refusal,) = click.followup.sent
    assert refusal["ephemeral"] is True and refusal["embed"].title == "Not allowed"
    entry = await registry.get_entry("501")
    assert entry.enabled and entry.added_by_user_id == OTHER_MEMBER
    # The message no longer has the account.
    view.message.edit.assert_awaited_once_with(view=view)
    assert "501" not in accounts_text(view) and "502" in accounts_text(view)


@pytest.mark.asyncio
async def test_the_form_opened_from_my_accounts_redraws_it_also_after_a_second_try(db):  # noqa: F811
    handler = make_handler(db, info=FakePlayerInfo(missing={"600"}))
    view = await my_accounts(handler)
    view.message = SimpleNamespace(edit=AsyncMock())
    action = press()
    await account_button(view, PANEL_ADD_ID).callback(action)
    form = action.response.send_modal.await_args.args[0]

    form.player_ids._value = "600"
    first = press()
    await form.on_submit(first)
    view.message.edit.assert_awaited_once_with(view=view)
    # "My accounts" is right there, so the reply does not offer it.
    (retry,) = first.followup.sent[0]["view"].children
    again = press()
    await retry.callback(again)
    form = again.response.send_modal.await_args.args[0]
    form.player_ids._value = "601"
    await form.on_submit(press())

    assert "**Gov 601**" in accounts_text(view) and "1 of 2 accounts." in accounts_text(view)


@pytest.mark.asyncio
async def test_what_is_typed_fits_the_form_when_it_is_put_back():
    ids = [str(123456000 + number) for number in range(80)]
    form = AddPlayerModal(handler=None, typed=",".join(ids))
    # Never a part of an ID: that is somebody else's ID.
    assert form.player_ids.default.split(",") == ids[:60]
    assert len(form.player_ids.default) <= form.player_ids.max_length == 600
    label = form.to_dict()["components"][0]
    assert label["description"] == "In the game, tap your avatar: the ID is under your name."
    assert len(label["description"]) <= 100 and len(form.player_ids.placeholder) <= 100


# -------------------------------------------------------------------- /gift, the limit


@pytest.mark.asyncio
async def test_gift_opens_the_accounts_of_whoever_has_some_with_the_panels_buttons_below(db):  # noqa: F811
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "601")
    await register(handler, GUILD, MANAGER, "602")
    await add_id(handler, "602", OTHER_MEMBER)

    for user_id in (MEMBER, OTHER_MEMBER):  # added one, and looked one up
        action = press(user_id)
        await handler._handle_gift(action)
        assert action.response.deferred == {"thinking": True, "ephemeral": True}
        (reply,) = action.followup.sent
        assert isinstance(reply["view"], MyAccountsView) and reply["ephemeral"] is True and "embed" not in reply
        rows = [row for row in reply["view"].children if isinstance(row, discord.ui.ActionRow)]
        assert [[item.label for item in row.children] for row in rows] == [
            ["Add my ID", "Active codes"], ["Submit a code", "Open on the site"],
        ]
        # One coloured button: the step most people come for.
        colored = [
            item.label for item in reply["view"].walk_children()
            if isinstance(item, discord.ui.Button) and item.style.value in (1, 3, 4)
        ]
        assert colored == ["Add my ID"]

    view = action.followup.sent[0]["view"]
    submit = press(OTHER_MEMBER)
    await account_button(view, PANEL_SUBMIT_ID).callback(submit)
    assert isinstance(submit.response.send_modal.await_args.args[0], SubmitCodeModal)
    codes = press(OTHER_MEMBER)
    await account_button(view, PANEL_CODES_ID).callback(codes)
    assert codes.followup.sent[0]["embed"].title == "No active codes right now"
    # Opened from a panel, that panel has the other two buttons.
    assert button_ids(await my_accounts(handler)) == ["mine:toggle:601", "mine:remove:601", PANEL_ADD_ID]


@pytest.mark.asyncio
async def test_gift_shows_the_panel_when_the_accounts_cannot_be_read(db):  # noqa: F811
    handler = make_handler(db)
    handler._player_registry_service.list_owned_entries = AsyncMock(side_effect=RuntimeError("down"))
    action = press(locale=UK)
    await handler._handle_gift(action)
    (reply,) = action.followup.sent
    assert reply["embed"].title == "Подарункові коди" and isinstance(reply["view"], GiftPanelView)


@pytest.mark.asyncio
async def test_the_bottom_row_of_my_accounts_works_after_it_expired_and_after_a_restart(db):  # noqa: F811
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "601")
    action = press()
    await handler._handle_gift(action)
    view = action.followup.sent[0]["view"]
    view.message = SimpleNamespace(edit=AsyncMock())
    store = ViewStore(Mock())
    store.add_view(GiftPanelView(handler))
    store.add_view(view, message_id=55)

    async def pressed(custom_id):
        click = press()
        click.message, click.data = SimpleNamespace(id=55), {}
        store.dispatch_view(discord.ComponentType.button.value, custom_id, click)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return click

    assert (await pressed(PANEL_ADD_ID)).response.send_modal.await_args.args[0]._after == view.reload
    store.remove_view(view)
    await view.on_timeout()
    view.message.edit.assert_awaited_once_with(view=view)
    assert account_button(view, "mine:toggle:601").disabled and account_button(view, "mine:remove:601").disabled
    for custom_id, form in ((PANEL_ADD_ID, AddPlayerModal), (PANEL_SUBMIT_ID, SubmitCodeModal)):
        assert not account_button(view, custom_id).disabled
        # Nobody but the registered panel is left to answer.
        assert isinstance((await pressed(custom_id)).response.send_modal.await_args.args[0], form)


@pytest.mark.asyncio
async def test_my_accounts_says_how_many_places_are_used(db):  # noqa: F811
    handler = make_handler(db)
    handler._config.max_self_registered_players = 3
    add_code(db, 1, "ONE", status="completed")
    add_code(db, 2, "TWO", status="completed")

    async def heading(user_id=MEMBER, **more):
        view = await my_accounts(handler, user_id, **more)
        return accounts_text(view).split("\n")[1], account_button(view, PANEL_ADD_ID).disabled

    await register(handler, GUILD, MEMBER, "601", "602")
    assert await heading() == ("2 of 3 accounts. Results of the last 2 codes.", False)
    assert await heading(locale=UK) == ("2 з 3 акаунтів. Результати останніх 2 кодів.", False)
    await register(handler, GUILD, MEMBER, "603")
    assert await heading() == ("3 of 3 accounts. To add another, remove one or ask a server manager.", True)
    assert await heading(locale=UK) == (
        "3 з 3 акаунтів. Щоб додати інший, вилучіть один або зверніться до менеджера сервера.", True,
    )
    # A manager has no limit of their own.
    assert await heading(manage=True) == ("Results of the last 2 codes.", False)
    # Added as a manager, or before the limit was lowered.
    handler._config.max_self_registered_players = 1
    assert await heading() == ("3 accounts, and the limit is 1. To add another, ask a server manager.", True)
    assert await heading(locale=UK) == (
        "3 акаунти, а ліміт 1. Щоб додати ще один, зверніться до менеджера сервера.", True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("own", [0, 4, 12])
async def test_my_accounts_with_every_kind_of_account_fits_one_message(db, own):  # noqa: F811
    handler = make_handler(db)
    registry = handler._player_registry_service
    for number in range(3):
        add_code(db, number + 1, "ABC"[number] * 64)

    async def long_named(owner, ids):
        await registry.register_players(
            [{"player_id": pid, "player_name": "*" * 80, "kingdom": "830"} for pid in ids],
            added_by_user_id=owner, added_in_guild_id=GUILD,
        )

    await long_named(MANAGER, ["901", "902", "903"])
    await long_named(MEMBER, [str(100 + number) for number in range(own)])
    await registry.remember_viewer(MEMBER, ["901", "902", "903"], keep=3)
    for locale in (EN, UK):
        action = press(locale=locale)
        await handler._handle_gift(action)
        view = action.followup.sent[0]["view"]
        assert view.total_children_count <= 40 and view.content_length() <= 4000
        assert sum(custom_id.startswith("mine:hide:") for custom_id in button_ids(view)) == 3
    assert ("Перші 7 з 12." in accounts_text(view)) == (own == 12)


# ----------------------------------------------------------- panels posted long ago


def posted(embed, view, *, author=BOT_ID, ephemeral=False):
    """A message in a channel as Discord gives it with a press, with what the bot sent in it."""
    state = Mock(
        _get_guild=lambda guild_id: None,
        store_user=lambda data, **_: SimpleNamespace(id=int(data["id"])),
    )
    message = discord.Message(
        state=state,
        channel=SimpleNamespace(id=5, guild=None, type=discord.ChannelType.text),
        data={
            "id": 77, "type": 0, "content": "", "author": {"id": author, "username": "bot", "discriminator": "0", "avatar": None},
            "attachments": [], "edited_timestamp": None, "pinned": True, "mention_everyone": False, "tts": False,
            "mentions": [], "mention_roles": [], "flags": 64 if ephemeral else 0,
            "embeds": [embed.to_dict()], "components": view.to_components(),
        },
    )
    return PostedMessage(message)


class PostedMessage:
    """A ``discord.Message`` whose edits are recorded instead of sent."""

    def __init__(self, message):
        self._message = message
        self.edit = AsyncMock()

    def __getattr__(self, name):
        return getattr(self._message, name)


def old_panel(title="🎁 Gift codes"):
    view = discord.ui.View(timeout=None)
    for label, custom_id in (("Add my ID", PANEL_ADD_ID), ("My accounts", PANEL_MINE_ID), ("Active codes", PANEL_CODES_ID)):
        view.add_item(discord.ui.Button(label=label, custom_id=custom_id, style=discord.ButtonStyle.success, row=0))
    return discord.Embed(title=title, description="Words of an older bot."), view


def panel_handler(*, languages="en", **settings):
    settings = GuildSettings(GUILD, translation_languages=languages, **settings)
    return SimpleNamespace(
        _max_self_registered=3,
        _reject_banned=AsyncMock(return_value=False),
        _handle_my_accounts=AsyncMock(),
        _guild_configuration_service=SimpleNamespace(
            get_or_create_for_guild=AsyncMock(return_value=settings), update_for_guild=AsyncMock()
        ),
    )


def pressed_on(message):
    action = press()
    action.message, action.client = message, SimpleNamespace(user=SimpleNamespace(id=BOT_ID))
    return action


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("title", ["🎁 Gift codes", "Gift codes", "🎁 Подарункові коди"])
async def test_a_press_on_an_old_panel_makes_it_todays_after_the_answer(title):
    handler = panel_handler(languages="uk")
    message = posted(*old_panel(title))
    order = []
    handler._handle_my_accounts.side_effect = lambda interaction: order.append("answer")
    message.edit.side_effect = lambda **_: order.append("edit")

    await GiftPanelView(handler).mine_button.callback(pressed_on(message))
    assert order == ["answer"]
    await settle()

    assert order == ["answer", "edit"]
    edited = message.edit.await_args.kwargs
    # In the server's language, whoever pressed the button.
    assert edited["embed"].title == "Подарункові коди" and "Можна додати до 3 акаунтів." in edited["embed"].description
    assert [item.label for item in edited["view"].children] == [
        "Додати свій ID", "Мої акаунти", "Активні коди", "Надіслати код",
    ]
    # Posted before the bot remembered its panel: the next one can now replace it.
    handler._guild_configuration_service.update_for_guild.assert_awaited_once_with(
        GUILD, gift_panel_channel_id=5, gift_panel_message_id=77
    )


@pytest.mark.asyncio
async def test_todays_panel_is_left_alone():
    handler = panel_handler(gift_panel_channel_id=5, gift_panel_message_id=77)
    locale = discord.Locale.american_english
    message = posted(build_panel_embed(3, locale), GiftPanelView(handler, locale=locale))
    for press_button in ("add_button", "mine_button"):
        await getattr(GiftPanelView(handler), press_button).callback(pressed_on(message))
        await settle()
    message.edit.assert_not_awaited()
    handler._guild_configuration_service.update_for_guild.assert_not_awaited()

    # The number of accounts a member may add is part of the text.
    handler._max_self_registered = 5
    refresh_panel(handler, pressed_on(message))
    await settle()
    assert "up to 5 accounts" in message.edit.await_args.kwargs["embed"].description


@pytest.mark.asyncio
async def test_a_code_post_a_private_copy_and_another_bots_message_never_become_a_panel():
    handler = panel_handler()
    post = discord.ui.View(timeout=None)
    for button in panel_buttons():
        post.add_item(button)
    embed, view = old_panel()
    for message in (
        posted(discord.Embed(title="New gift code", description="`KINGSHOTXMAS`"), post),
        posted(discord.Embed(title="🎁 New Gift Code KINGSHOTXMAS"), post),
        posted(embed, view, ephemeral=True),
        posted(embed, view, author=BOT_ID + 1),
    ):
        refresh_panel(handler, pressed_on(message))
        await settle()
        message.edit.assert_not_awaited()
    # A message without an embed at all, such as "My accounts".
    refresh_panel(handler, pressed_on(SimpleNamespace(id=1, embeds=[], flags=SimpleNamespace(ephemeral=False))))
    handler._guild_configuration_service.get_or_create_for_guild.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_panel_that_cannot_be_edited_does_not_fail_the_press():
    handler = panel_handler()
    message = posted(*old_panel())
    message.edit.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")
    action = pressed_on(message)
    await GiftPanelView(handler).add_button.callback(action)
    await settle()
    action.response.send_modal.assert_awaited_once()
    message.edit.assert_awaited_once()
    handler._guild_configuration_service.update_for_guild.assert_not_awaited()

    # Nothing is written over it when the server's language is not known.
    message = posted(*old_panel())
    handler._guild_configuration_service.get_or_create_for_guild.side_effect = RuntimeError("down")
    await GiftPanelView(handler).add_button.callback(pressed_on(message))
    await settle()
    message.edit.assert_not_awaited()


@pytest.mark.asyncio
async def test_many_presses_at_once_edit_the_panel_once():
    handler = panel_handler()
    message = posted(*old_panel())
    for _ in range(5):
        refresh_panel(handler, pressed_on(message))
    await settle()
    message.edit.assert_awaited_once()


# -------------------------------------------------------------- the managers' list


@pytest.mark.asyncio
async def test_the_managers_list_in_ukrainian_names_what_the_game_refuses(db):  # noqa: F811
    handler = make_handler(db, server_limit=500)
    await register(handler, GUILD, MEMBER, "601", "602", "603")
    await handler._player_registry_service.set_players_enabled(["603"], False)
    handler._redemption.build_roster_health = AsyncMock(
        return_value=SimpleNamespace(
            failing_players=[
                FailingPlayer("601", "Gov 601", 2, "INVALID_PLAYER_ID"), FailingPlayer("602", "Gov 602", 2, "KINGDOM_MISMATCH"),
            ]
        )
    )
    action = press(MANAGER, manage=True, locale=UK)
    await handler._handle_list_players_slash(action)
    view = action.followup.sent[0]["view"]

    assert roster_text(view) == (
        "### Акаунти сервера для подарункових кодів\n**3 з 500**, коди увімкнено для 2.\n"
        "**Гра відмовляє цим акаунтам**\nGov 601 `601`: ID не знайдено\nGov 602 `602`: інше королівство\n"
        f"**Коди вимкнено**\nGov 603 `603`, додав <@{MEMBER}>"
    )
    row = view.children[-1]
    assert [item.label for item in row.children] == ["Знайти гравця", "Вимкнути коди цим 2", "Усі акаунти"]
    assert "Гра відмовляє: інше королівство." in roster_text(searched(view, "602"))
    view.query = None

    view.build()
    ask = press(MANAGER, manage=True, locale=UK)
    await roster_button(view, "off").callback(ask)
    question = ask.response.sent[0]
    assert question["embed"].title == "Вимкнути коди для 2 акаунтів?"
    assert [item.label for item in question["view"].children] == ["Вимкнути коди", "Не вимикати"]
    keep = press(MANAGER, manage=True, locale=UK)
    await question["view"].cancel_button.callback(keep)
    assert keep.response.edits[0]["embed"].title == "Нічого не змінено"
    assert sum(entry.enabled for entry in await handler._player_registry_service.list_guild_roster(GUILD)) == 2


@pytest.mark.asyncio
async def test_a_stale_press_with_nobody_left_to_switch_off_redraws_the_list(db):  # noqa: F811
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "601")
    action = press(MANAGER, manage=True)
    await handler._handle_list_players_slash(action)
    view = action.followup.sent[0]["view"]
    click = press(MANAGER, manage=True)
    await handler._ask_switch_off(click, view)
    assert click.response.sent == []
    click.edit_original_response.assert_awaited_once_with(view=view)


@pytest.mark.asyncio
async def test_the_managers_list_opens_when_the_refusals_cannot_be_checked(db):  # noqa: F811
    handler = make_handler(db)
    await register(handler, GUILD, MEMBER, "601")
    handler._redemption.build_roster_health = AsyncMock(side_effect=RuntimeError("down"))
    action = press(MANAGER, manage=True)
    await handler._handle_list_players_slash(action)
    view = action.followup.sent[0]["view"]
    # It does not say that all is well, and everything else works.
    assert "Could not check which accounts the game refuses" in roster_text(view)
    assert "No account needs your attention" not in roster_text(view)
    assert roster_button(searched(view), "toggle:601") is not None


@pytest.mark.asyncio
async def test_a_failure_to_read_the_accounts_is_said_in_one_form(db):  # noqa: F811
    handler = make_handler(db)
    handler._player_registry_service.list_guild_roster = AsyncMock(side_effect=RuntimeError("down"))
    action = press(MANAGER, manage=True)
    await handler._handle_list_players_slash(action)
    (reply,) = action.followup.sent
    assert (reply["embed"].title, reply["embed"].description) == ("Could not load the accounts", "Try again in a minute.")


@pytest.mark.asyncio
@pytest.mark.parametrize("locale", [EN, UK])
async def test_a_full_servers_list_fits_one_message_on_every_screen(locale):
    entries = [
        SimpleNamespace(
            player_id=str(10**9 + number), player_name="*" * 80, enabled=number % 2 == 0, kingdom="830",
            castle_level="70", added_by_user_id=10**18, added_in_guild_id=GUILD,
        )
        for number in range(500)
    ]
    registry = SimpleNamespace(
        server_limit=400, list_guild_roster=AsyncMock(return_value=entries), count_server_accounts=AsyncMock(return_value=450)
    )
    failing = [FailingPlayer(entry.player_id, entry.player_name, 2, "KINGDOM_MISMATCH") for entry in entries if entry.enabled]
    handler = SimpleNamespace(
        ROSTER_HEALTH_CODES=5, _player_registry_service=registry,
        _redemption=SimpleNamespace(build_roster_health=AsyncMock(return_value=SimpleNamespace(failing_players=failing))),
    )
    view = RosterView(handler, MANAGER, guild_id=GUILD, locale=locale)
    await view.load()
    for screen in (view.build(), searched(view), searched(view, "*" * 80)):
        assert screen.total_children_count <= 40 and screen.content_length() <= 4000
        assert all(len(item.label) <= 80 for item in screen.walk_children() if isinstance(item, discord.ui.Button))
    view.query = None
    text = roster_text(view.build())
    assert ("and 240 more" if locale is EN else "і ще 240") in text
    assert ("Accounts over the limit get no codes." if locale is EN else "Акаунти понад ліміт не отримують кодів.") in text


# ------------------------------------------------------------------------ the import


@pytest.mark.asyncio
async def test_the_import_goes_on_once_the_kingdom_is_given(db, monkeypatch):  # noqa: F811
    handler = make_handler(db)
    asked = {}

    async def answer(interaction, *, command, rerun):
        asked.update(command=command, rerun=rerun)

    monkeypatch.setattr("handlers.gift_alliances.answer_no_kingdom", answer)
    action = press(MANAGER, guild_id=NO_KINGDOM_GUILD, manage=True)
    await handler._handle_add_alliance_choice_slash(action, None, "KOR")
    assert asked["command"] == "giftadmin import"

    handler.look_up_alliances = AsyncMock(return_value=SimpleNamespace(status="none_found"))
    again = press(MANAGER, guild_id=NO_KINGDOM_GUILD, manage=True)
    await asked["rerun"](again, 830)
    handler.look_up_alliances.assert_awaited_once_with(830, "KOR")
    assert again.edit_original_response.await_args.kwargs["embed"].title == "No alliances found"


@pytest.mark.asyncio
async def test_the_public_note_of_an_import_of_one_player():
    action = press(MANAGER, manage=True)
    await GiftAlliancesMixin._announce_import(action, 1, "Knights of *Rain*")
    assert action.followup.sent[0]["content"].startswith(
        "The bot now redeems every new gift code for **1 player of Knights of \\*Rain\\***. "
    )


def test_an_id_that_is_listed_is_the_whole_answer_only_when_nothing_else_was_typed():
    assert Enrollment(already_here=["1"]).is_only("1")
    assert not Enrollment(already_here=["1", "2"]).is_only("1")
    assert not Enrollment(already_here=["1"], invalid=["x"]).is_only("1")
    assert not Enrollment(already_here=["1"], added=["2"]).is_only("1")
