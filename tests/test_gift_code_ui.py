from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from handlers.gift_code_handler import GiftCodeHandler
from handlers.gift_members import MyAccountsView
from handlers.gift_roster import PlayerSearchModal, RosterView


def make_handler():
    stats = SimpleNamespace(callback=AsyncMock())
    return GiftCodeHandler(
        gift_code_service=SimpleNamespace(
            get_redeemed_players=AsyncMock(return_value=set()),
            redeem_gift_code_remote=AsyncMock(return_value={"success": True, "message": "OK"}),
        ),
        player_info_service=SimpleNamespace(),
        bot=SimpleNamespace(tree=SimpleNamespace(get_command=lambda name: stats if name == "player" else None)),
        config=SimpleNamespace(admin_user_ids=[123]),
        interaction_tracking_service=AsyncMock(),
        player_registry_service=AsyncMock(),
    )


def interaction(user_id=123):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        response=SimpleNamespace(
            edit_message=AsyncMock(), send_message=AsyncMock(), send_modal=AsyncMock(),
            defer=AsyncMock(), is_done=Mock(return_value=True),
        ),
        followup=SimpleNamespace(send=AsyncMock()),
    )


GUILD = 1001


def player(index):
    return SimpleNamespace(
        player_id=str(index), player_name=f"Player {index}", enabled=index % 2 == 0,
        kingdom="830", castle_level=None, added_by_user_id=7, added_in_guild_id=GUILD,
    )


async def open_roster(entries, *, failing=(), **scope):
    """The list of accounts a manager opens, with these accounts in it."""
    handler = make_handler()
    registry = handler._player_registry_service
    registry.server_limit = None
    registry.list_guild_roster.return_value = registry.list_kingdom_roster.return_value = entries
    handler._redemption.build_roster_health = AsyncMock(return_value=SimpleNamespace(failing_players=list(failing)))
    view = RosterView(handler, 123, **(scope or {"guild_id": GUILD}))
    await view.load()
    view.build()
    return view


def account_ids(view):
    """The accounts that have buttons in the message now."""
    prefix = "roster:toggle:"
    return [custom_id.removeprefix(prefix) for custom_id in button_ids(view) if custom_id.startswith(prefix)]


async def search(view, query):
    action = interaction()
    action.edit_original_response = AsyncMock()
    modal = PlayerSearchModal(view)
    modal.query._value = query
    await modal.on_submit(action)
    action.edit_original_response.assert_awaited_once_with(view=view)


@pytest.mark.asyncio
async def test_roster_opens_with_what_needs_attention_and_searches_the_rest():
    view = await open_roster([player(i) for i in range(24)])
    text = accounts_text(view)
    assert text.startswith(
        "### Gift-code accounts of this server\n**24 accounts**, codes are on for 12.\n"
        "**Codes are off, page 1 of 2**\nPlayer 1 `1`, added by <@7>\n"
    )
    assert "Player 2 " not in text  # its codes are on: nothing to do about it
    assert button_ids(view) == ["roster:previous", "roster:next", "roster:find"]
    link = next(item for item in view.walk_children() if getattr(item, "url", None))
    assert link.label == "All accounts" and link.url.endswith(f"/s/{GUILD}/players")

    action = interaction()
    action.edit_original_response = AsyncMock()
    await press_account_button(view, "roster:next", action)
    assert "page 2 of 2**\nPlayer 7 `7`" in accounts_text(view)
    assert account_button(view, "roster:next").disabled and not account_button(view, "roster:previous").disabled

    # A match has its own two buttons, like an account of "My accounts".
    await search(view, " PLAYER 21")
    assert account_ids(view) == ["21"]
    assert button_ids(view) == ["roster:toggle:21", "roster:remove:21", "roster:find", "roster:back"]
    # What is not known (the Town Center here) is left out.
    assert accounts_text(view).endswith(
        "1 account for “PLAYER 21”.\n**Player 21**\n`21`, kingdom 830, added by <@7>\nCodes are off."
    )

    await search(view, "no-match")
    assert account_ids(view) == [] and "No account matches “no-match”." in accounts_text(view)

    # An empty search reaches every account, page by page, also for a manager who does not use the site.
    await search(view, "")
    listed = account_ids(view)
    assert "All accounts: 24. Page 1 of 4." in accounts_text(view)
    for _ in range(3):
        await press_account_button(view, "roster:next", interaction())
        listed += account_ids(view)
    assert sorted(listed, key=int) == [str(i) for i in range(24)]
    assert account_button(view, "roster:next").disabled

    await press_account_button(view, "roster:back", interaction())
    assert "**Codes are off, page 1 of 2**" in accounts_text(view) and account_ids(view) == []


@pytest.mark.asyncio
async def test_roster_remove_asks_first_and_redraws_the_roster_afterwards():
    entries = [player(2), player(4)]
    view = await open_roster(entries, kingdom="830")
    registry = view.handler._player_registry_service
    await search(view, "")
    view.message = SimpleNamespace(edit=AsyncMock())
    registry.remove_player.return_value = SimpleNamespace(removed=True)

    click = interaction()
    click.original_response = AsyncMock()
    await press_account_button(view, "roster:remove:2", click)
    prompt = click.response.send_message.call_args.kwargs
    assert prompt["ephemeral"] is True and "Remove" in prompt["embed"].title
    registry.remove_player.assert_not_awaited()  # nothing happens before the confirm

    confirm = interaction()
    confirm.edit_original_response = AsyncMock()
    registry.list_kingdom_roster.return_value = [entries[1]]
    await prompt["view"].confirm_button.callback(confirm)
    registry.remove_player.assert_awaited_once_with("2")
    assert "removed" in confirm.edit_original_response.call_args.kwargs["embed"].title
    assert account_ids(view) == ["4"]
    view.message.edit.assert_awaited_once_with(view=view)


def account(player_id, *, enabled=True, owner=123):
    return SimpleNamespace(
        player_id=str(player_id), player_name=f"Player {player_id}", enabled=enabled,
        kingdom="830", castle_level=None, added_by_user_id=owner,
    )


def accounts_handler(entries):
    handler = make_handler()
    handler._gift_code_service.get_recent_gift_codes = AsyncMock(return_value=[SimpleNamespace(code="CODE1")])
    handler._gift_code_service.get_redemption_rows = AsyncMock(return_value=[])
    handler._gift_code_service.get_available_gift_codes = AsyncMock(return_value={"success": True, "data": []})
    registry = handler._player_registry_service
    registry.list_owned_entries.return_value = entries
    registry.list_viewed_entries.return_value = []
    registry.get_entry.side_effect = lambda player_id: next(
        (entry for entry in entries if entry.player_id == str(player_id)), None
    )
    return handler


def accounts_text(view):
    """Everything "My accounts" says, one text under another."""
    return "\n".join(item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay))


def account_button(view, custom_id):
    return next(item for item in view.walk_children() if getattr(item, "custom_id", None) == custom_id)


def button_ids(view):
    return [item.custom_id for item in view.walk_children() if isinstance(item, discord.ui.Button) and item.custom_id]


async def press_account_button(view, custom_id, action):
    if not hasattr(action, "edit_original_response"):
        action.edit_original_response = AsyncMock()
    await account_button(view, custom_id).callback(action)


async def open_accounts(handler, locale=None):
    action = interaction()
    if locale is not None:
        action.locale = locale
    await handler._handle_my_accounts(action)
    sent = action.followup.send.call_args.kwargs
    # A layout message has no embed or content, and stays a layout however it changes later.
    assert sent["ephemeral"] is True and "embed" not in sent and "content" not in sent
    assert isinstance(sent["view"], MyAccountsView)
    return sent["view"]


@pytest.mark.asyncio
async def test_my_accounts_has_each_accounts_buttons_under_it():
    entries = [account(1), account(2, enabled=False)]
    handler = accounts_handler(entries)
    view = await open_accounts(handler)
    assert button_ids(view) == ["mine:toggle:1", "mine:remove:1", "mine:toggle:2", "mine:remove:2", "giftpanel:add"]
    assert account_button(view, "mine:toggle:1").label == "Switch codes off"
    assert account_button(view, "mine:toggle:2").label == "Switch codes on"
    link = next(item for item in view.walk_children() if getattr(item, "url", None))
    assert link.url.endswith("/me/players")
    # Codes that are on are not worth a line; codes that are off say what to do.
    assert accounts_text(view).count("Codes are off. If you did not switch them off, check the Governor ID in the game.") == 1

    resume = interaction()
    pressed = account_button(view, "mine:toggle:2")
    await press_account_button(view, "mine:toggle:2", resume)
    # The same control as before: Discord may deliver a press of it while the message is redrawn.
    assert account_button(view, "mine:toggle:2") is pressed and pressed.view is view
    handler._player_registry_service.set_players_enabled.assert_awaited_once_with(["2"], True)
    assert entries[1].enabled is True
    assert resume.edit_original_response.call_args.kwargs == {"view": view}
    assert account_button(view, "mine:toggle:2").label == "Switch codes off"
    assert "Codes are off" not in accounts_text(view)


@pytest.mark.asyncio
async def test_my_accounts_groups_the_latest_codes_by_what_came_of_them():
    handler = accounts_handler([account(1), account(2, enabled=False)])
    codes = ("NEW", "MIDDLE", "OLD", "ODD", "OTHER")
    handler._gift_code_service.get_recent_gift_codes.return_value = [SimpleNamespace(code=code) for code in codes]

    def row(player_id, code, *, success=False, error=None):
        return SimpleNamespace(player_id=player_id, gift_code=code, success=success, error_code=error)

    handler._gift_code_service.get_redemption_rows.return_value = [
        # Got it at last: the failure before it does not matter.
        row("1", "NEW", error="CASTLE_LEVEL_TOO_LOW"), row("1", "NEW", success=True),
        row("1", "MIDDLE", error="ALREADY_REDEEMED"),
        row("1", "OLD", error="CASTLE_LEVEL_TOO_LOW"), row("1", "ODD", error="SOMETHING_NEW"),
    ]
    text = accounts_text(await open_accounts(handler))
    assert text == (
        "### My accounts\nResults of the last 5 codes.\n"
        "**Player 1**\n`1`, kingdom 830\nReceived: `NEW`, `MIDDLE`\n"
        "Not received: `OLD` (Town Center level too low); `ODD`\nNo result yet: `OTHER`\n"
        # No code is on its way to an account whose codes are off.
        "**Player 2**\n`2`, kingdom 830\n"
        "Codes are off. If you did not switch them off, check the Governor ID in the game."
    )
    text = accounts_text(await open_accounts(handler, discord.Locale.ukrainian))
    assert "Отримано: `NEW`, `MIDDLE`\nНе отримано: `OLD` (замалий рівень Ратуші); `ODD`\nЩе немає результату: `OTHER`" in text


@pytest.mark.asyncio
async def test_a_long_list_of_accounts_shares_one_pair_of_buttons_within_discords_limits():
    entries = [account(number) for number in range(1, 15)]
    for entry in entries:
        entry.player_name = "*" * 80
    handler = accounts_handler(entries)
    handler._gift_code_service.get_recent_gift_codes.return_value = [
        SimpleNamespace(code=letter * 64) for letter in "ABC"
    ]
    view = await open_accounts(handler)
    assert view.total_children_count <= 40 and view.content_length() <= 4000
    assert button_ids(view) == ["mine:toggle:1", "mine:remove:1", "giftpanel:add"]
    assert "The first 10 of 14. The site shows them all." in accounts_text(view)

    # The menu has every account, also the ones the message has no room for.
    menu = account_button(view, "mine:choose")
    assert [option.value for option in menu.options] == [str(number) for number in range(1, 15)]
    menu._values = ["12"]
    await press_account_button(view, "mine:choose", interaction())
    assert button_ids(view) == ["mine:toggle:12", "mine:remove:12", "giftpanel:add"]
    assert [option.value for option in account_button(view, "mine:choose").options if option.default] == ["12"]


@pytest.mark.asyncio
async def test_my_accounts_without_an_account_offers_to_add_one():
    view = await open_accounts(accounts_handler([]))
    assert "press **Add my ID** to check" in accounts_text(view) and button_ids(view) == ["giftpanel:add"]
    action = interaction()
    await press_account_button(view, "giftpanel:add", action)
    action.response.send_modal.assert_awaited_once()


@pytest.mark.asyncio
async def test_my_accounts_refuses_someone_elses_account_and_reloads_after_a_removal():
    entries = [account(1), account(2)]
    handler = accounts_handler(entries)
    handler._access = SimpleNamespace(
        is_super_admin=lambda user_id: False, can_manage=AsyncMock(return_value=False)
    )
    view = await open_accounts(handler)
    view.message = SimpleNamespace(edit=AsyncMock())
    entries[0].added_by_user_id = 999  # no longer theirs
    await press_account_button(view, "mine:toggle:1", interaction())
    handler._player_registry_service.set_players_enabled.assert_not_awaited()

    handler._player_registry_service.list_owned_entries.return_value = [entries[1]]
    await view.reload()
    assert button_ids(view) == ["mine:toggle:2", "mine:remove:2", "giftpanel:add"]
    view.message.edit.assert_awaited_once_with(view=view)


@pytest.mark.asyncio
async def test_my_accounts_belongs_to_whoever_opened_it_and_expires_visibly():
    view = await open_accounts(accounts_handler([account(1)]))
    stranger = interaction(7)
    assert await view.interaction_check(stranger) is False
    assert "Only the person who opened this panel" in stranger.response.send_message.call_args.args[0]
    assert await view.interaction_check(interaction()) is True

    view.message = SimpleNamespace(edit=AsyncMock())
    await view.on_timeout()
    view.message.edit.assert_awaited_once_with(view=view)
    # What the registered panel answers after this message has expired stays, and so does the link.
    assert {item.label: item.disabled for item in view.walk_children() if isinstance(item, discord.ui.Button)} == {
        "Switch codes off": True, "Remove": True, "Add my ID": False, "Open on the site": False,
    }


@pytest.mark.asyncio
async def test_bulk_reports_cached_results_rate_limit_wait_and_persistence(monkeypatch):
    handler = make_handler()
    handler._gift_code_service.get_redeemed_players.return_value = {"0"}
    handler._gift_code_service.redeem_gift_code_remote.side_effect = [
        {"success": False, "error_code": "RATE_LIMITED", "message": "Too frequent"},
        {"success": True, "message": "OK"},
    ]
    monkeypatch.setattr("services.gift_redemption_service.asyncio.sleep", AsyncMock())
    monkeypatch.setattr("services.gift_redemption_service.random.uniform", lambda *args: 0)
    updates = []

    async def progress(results, phase):
        updates.append((len(results), phase))

    results = await handler._redemption.run_bulk(
        gift_code="CODE", players=[player(0), player(2)], actor_user_id=123,
        guild_id=456, channel_id=789, progress=progress,
    )
    assert updates[0] == (1, "Redeeming players")
    assert any("Rate limited" in phase and "1 waiting" in phase for _, phase in updates)
    assert updates[-1] == (2, "Finishing")
    assert [row["status_category"] for row in results] == ["already_redeemed", "success"]
    assert handler._gift_code_service.redeem_gift_code_remote.await_count == 2
    handler._tracking_service.log_gift_code_redemptions_many.assert_awaited_once()


@pytest.mark.asyncio
async def test_expired_player_list_cannot_be_reopened_by_search_modal():
    view = await open_roster([player(2)])
    modal = PlayerSearchModal(view)
    view.stop()
    action = interaction()
    await modal.on_submit(action)
    action.response.defer.assert_not_awaited()
    assert "expired" in action.response.send_message.call_args.kwargs["embed"].title


@pytest.mark.asyncio
async def test_progress_reports_finished_players_while_a_batch_peer_waits():
    import asyncio

    handler = make_handler()
    waiting = asyncio.Event()
    finished = asyncio.Event()
    release = asyncio.Event()
    updates = []

    async def redeem(player_id, gift_code, kingdom_id=None):
        if player_id == 2:
            waiting.set()
            await release.wait()
        if player_id == 4:
            await waiting.wait()
        return {"success": True, "message": "OK"}

    async def progress(results, phase):
        updates.append((len(results), phase))
        if len(results) == 2:
            finished.set()

    handler._gift_code_service.redeem_gift_code_remote.side_effect = redeem
    task = asyncio.create_task(handler._redemption.run_bulk(
        gift_code="CODE", players=[player(0), player(2), player(4)], actor_user_id=123,
        guild_id=456, channel_id=789, progress=progress,
    ))
    try:
        await asyncio.wait_for(finished.wait(), timeout=1)
        assert not task.done()
        assert updates[-1][0] == 2
    finally:
        release.set()
        await task
