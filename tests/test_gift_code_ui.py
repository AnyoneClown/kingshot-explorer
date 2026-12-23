from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from handlers.gift_code_handler import GiftCodeHandler
from handlers.gift_members import MyAccountsView
from handlers.gift_roster import PlayerListPaginationView, PlayerSearchModal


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


@pytest.mark.asyncio
async def test_roster_pages_filters_and_searches():
    handler = make_handler()
    view = PlayerListPaginationView(handler, [player(i) for i in range(24)], 123, guild_id=GUILD)
    action = interaction()
    assert view.page_count == 3
    text = view.build_embed().description
    assert text.startswith("Accounts: 24, codes are on for 12.\n\n")
    # What is not known (the Town Center here) is left out, and so are codes that are on.
    assert "**Player 0** `0`\nKingdom 830, added by <@7>\n**Player 1** `1` · codes off\n" in text
    # The dead "View player" and the separate "Clear search" buttons are gone.
    assert sorted(item.label for item in view.children if hasattr(item, "label")) == [
        "Next", "Previous", "Remove", "Roster health", "Search", "Switch codes off", "Table on the site",
    ]
    link = next(item for item in view.children if getattr(item, "url", None))
    assert link.url.endswith(f"/s/{GUILD}/players")
    await view.next_button.callback(action)
    assert view.build_embed().footer.text == "Page 2 of 3"
    view.player_select._values = ["2"]
    await view.player_select.callback(action)
    assert view.selected_player.player_id == "12"
    assert view.toggle_button.label == "Switch codes off" and not view.remove_button.disabled

    view.status_select._values = ["disabled"]
    await view.status_select.callback(action)
    assert view.current_page == 0
    assert len(view.filtered_players) == 12
    assert all(not value.enabled for value in view.filtered_players)

    modal = PlayerSearchModal(view)
    modal.query._value = "PLAYER 21"
    await modal.on_submit(action)
    assert [value.player_id for value in view.filtered_players] == ["21"]
    assert view.prev_button.disabled and view.next_button.disabled
    found = view.build_embed()
    assert "Found: 1 (“PLAYER 21”, codes off)" in found.description and not found.footer

    modal.query._value = "no-match"
    await modal.on_submit(action)
    assert view.player_select.disabled and view.toggle_button.disabled and view.remove_button.disabled
    assert "No players match" in view.build_embed().description
    # An empty search shows everyone again.
    modal.query._value = ""
    await modal.on_submit(action)
    assert len(view.filtered_players) == 12
    view.status_select._values = ["enabled"]
    await view.status_select.callback(action)
    view.query = "22"
    view.refresh()
    assert [value.player_id for value in view.filtered_players] == ["22"]


@pytest.mark.asyncio
async def test_roster_remove_asks_first_and_redraws_the_roster_afterwards():
    handler = make_handler()
    entries = [player(2), player(4)]
    view = PlayerListPaginationView(handler, entries, 123, kingdom="830")
    view.message = SimpleNamespace(edit=AsyncMock())
    handler._player_registry_service.remove_player.return_value = SimpleNamespace(removed=True)

    click = interaction()
    click.original_response = AsyncMock()
    await view.remove_button.callback(click)
    prompt = click.response.send_message.call_args.kwargs
    assert prompt["ephemeral"] is True and "Remove" in prompt["embed"].title
    handler._player_registry_service.remove_player.assert_not_awaited()  # nothing happens before the confirm

    confirm = interaction()
    confirm.edit_original_response = AsyncMock()
    await prompt["view"].confirm_button.callback(confirm)
    handler._player_registry_service.remove_player.assert_awaited_once_with("2")
    assert "removed" in confirm.edit_original_response.call_args.kwargs["embed"].title
    assert [entry.player_id for entry in view.roster] == ["4"]
    view.message.edit.assert_awaited_once()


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
    assert button_ids(view) == ["mine:toggle:1", "mine:remove:1", "mine:toggle:2", "mine:remove:2", "mine:add"]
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
        "**Player 1**\n`1` · Kingdom 830\nReceived: `NEW`, `MIDDLE`\n"
        "Not received: `OLD` (Town Center level too low); `ODD`\nNo result yet: `OTHER`\n"
        # No code is on its way to an account whose codes are off.
        "**Player 2**\n`2` · Kingdom 830\n"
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
    assert button_ids(view) == ["mine:toggle:1", "mine:remove:1", "mine:add"]
    assert "The first 10 of 14. The site shows them all." in accounts_text(view)

    # The menu has every account, also the ones the message has no room for.
    menu = account_button(view, "mine:choose")
    assert [option.value for option in menu.options] == [str(number) for number in range(1, 15)]
    menu._values = ["12"]
    await press_account_button(view, "mine:choose", interaction())
    assert button_ids(view) == ["mine:toggle:12", "mine:remove:12", "mine:add"]
    assert [option.value for option in account_button(view, "mine:choose").options if option.default] == ["12"]


@pytest.mark.asyncio
async def test_my_accounts_without_an_account_offers_to_add_one():
    view = await open_accounts(accounts_handler([]))
    assert "Press **Add my ID**" in accounts_text(view) and button_ids(view) == ["mine:add"]
    action = interaction()
    await press_account_button(view, "mine:add", action)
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
    assert button_ids(view) == ["mine:toggle:2", "mine:remove:2", "mine:add"]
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
    buttons = [item for item in view.walk_children() if isinstance(item, discord.ui.Button)]
    # The link to the site still works without the bot.
    assert [button.disabled for button in buttons] == [button.url is None for button in buttons]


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
    view = PlayerListPaginationView(make_handler(), [player(2)], 123)
    modal = PlayerSearchModal(view)
    view.stop()
    action = interaction()
    await modal.on_submit(action)
    action.response.edit_message.assert_not_awaited()
    assert "expired" in action.response.send_message.call_args.args[0]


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
