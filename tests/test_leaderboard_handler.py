from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from handlers.leaderboard_handler import PAGE_SIZE, LeaderboardHandler, LeaderboardView, entry_name
from services.leaderboard_service import BOARDS, BOARDS_BY_TYPE, BoardEntry, BoardSnapshot


class FakeLeaderboardService:
    """Boards of 40 players or 3 alliances; alliances are named on request."""

    def __init__(self, error=""):
        self.error = error
        self.requests = []
        self.named = []

    async def get_board(self, board, kingdom):
        self.requests.append((board.type, kingdom))
        if self.error:
            return BoardSnapshot(board=board, kingdom=kingdom, error=self.error)
        count = 3 if board.alliance else 40
        entries = [
            BoardEntry(
                rank=index + 1,
                id=1000 + index,
                value=float(1000 - index),
                text=board.text(float(1000 - index)),
                name="" if board.alliance else f"Player {index + 1}",
                tag="" if board.alliance else "KOR",
            )
            for index in range(count)
        ]
        return BoardSnapshot(board=board, kingdom=kingdom, entries=entries)

    async def name_alliances(self, snapshot, entries):
        self.named.append([entry.rank for entry in entries])
        if snapshot.board.alliance:
            entries[0].tag, entries[0].name = "FFL", "FireLeague"


def interaction(guild_id=5):
    return SimpleNamespace(
        user=SimpleNamespace(id=1),
        guild_id=guild_id,
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(edit=AsyncMock()))),
        edit_original_response=AsyncMock(),
        delete_original_response=AsyncMock(),
    )


def handler(service=None, kingdom=None):
    settings = SimpleNamespace(get_settings=AsyncMock(return_value=SimpleNamespace(kingdom_id=kingdom)))
    return LeaderboardHandler(service or FakeLeaderboardService(), object(), guild_configuration_service=settings)


async def choose(view, ctx, board_type):
    view.board_select._values = [str(board_type)]
    await view.board_select.callback(ctx)


@pytest.mark.asyncio
async def test_leaderboard_posts_a_public_card_and_pages_through_the_board():
    service = FakeLeaderboardService()
    ctx = interaction()

    await handler(service)._handle_leaderboard(ctx, None, 830, None)

    ctx.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
    ctx.delete_original_response.assert_awaited_once()
    sent = ctx.followup.send.call_args.kwargs
    view = sent["view"]
    assert service.requests == [(3, 830)]
    assert sent["embed"].title == "Kingdom 830 · Personal Power"
    # The picture has no heading of its own, so its description says what it is.
    assert [(file.filename, file.description) for file in sent["files"]] == [("leaderboard.png", sent["embed"].title)]
    assert sent["embed"].image.url == "attachment://leaderboard.png"
    assert sent["embed"].footer.text == f"Ranks 1–{PAGE_SIZE} of 40"
    assert view.message is ctx.followup.send.return_value
    assert view.previous_button.disabled and not view.next_button.disabled
    assert view.scope_button.label == "All kingdoms" and not view.scope_button.disabled
    assert [option.value for option in view.board_select.options] == [str(board.type) for board in BOARDS]
    assert [option.label for option in view.board_select.options if option.default] == ["Personal Power"]
    first = view.rows()[0]
    assert (first.rank, first.tag, first.name, first.text) == (1, "KOR", "Player 1", "1K")

    while not view.next_button.disabled:
        await view.next_button.callback(ctx)

    # Paging draws the next ranks without asking the API again.
    assert service.requests == [(3, 830)]
    edited = ctx.edit_original_response.call_args.kwargs
    last = 40 - (40 % PAGE_SIZE or PAGE_SIZE) + 1
    assert edited["embed"].footer.text == f"Ranks {last}–40 of 40"
    assert [file.filename for file in edited["attachments"]] == ["leaderboard.png"]
    assert [row.rank for row in view.rows()] == list(range(last, 41))
    assert view.next_button.disabled and not view.previous_button.disabled

    await view.previous_button.callback(ctx)
    assert view.page == view.page_count - 2 and len(view.rows()) == PAGE_SIZE


@pytest.mark.asyncio
async def test_board_and_scope_can_be_switched_in_the_panel():
    service = FakeLeaderboardService()
    ctx = interaction()
    await handler(service)._handle_leaderboard(ctx, 20, 830, None)
    view = ctx.followup.send.call_args.kwargs["view"]
    await view.next_button.callback(ctx)

    await choose(view, ctx, 1)

    # A new board starts on its first page, and its alliances are named.
    assert service.requests[-1] == (1, 830) and view.page == 0
    assert service.named[-1] == [1, 2, 3]
    assert [(row.tag, row.name) for row in view.rows()] == [
        ("FFL", "FireLeague"), ("", "Alliance 1001"), ("", "Alliance 1002"),
    ]
    assert ctx.edit_original_response.call_args.kwargs["embed"].title == "Kingdom 830 · Alliance Power"
    assert view.previous_button.disabled and view.next_button.disabled

    await view.scope_button.callback(ctx)

    assert service.requests[-1] == (1, None)
    assert ctx.edit_original_response.call_args.kwargs["embed"].title == "All kingdoms · Alliance Power"
    assert view.scope_button.label == "Kingdom 830"

    await view.scope_button.callback(ctx)
    assert service.requests[-1] == (1, 830) and view.scope_button.label == "All kingdoms"


@pytest.mark.asyncio
async def test_kingdom_defaults_to_the_server_setting_and_is_asked_for_without_one():
    service = FakeLeaderboardService()
    ctx = interaction()
    await handler(service, kingdom=795)._handle_leaderboard(ctx)
    assert service.requests == [(3, 795)]

    # The global board needs no kingdom; without one its panel cannot switch to a kingdom.
    ctx = interaction(guild_id=None)
    await handler(service)._handle_leaderboard(ctx, 4, None, "global")
    view = ctx.followup.send.call_args.kwargs["view"]
    assert service.requests[-1] == (4, None)
    assert view.scope_button.disabled and view.scope_button.label == "Kingdom"

    # With the server's kingdom known, the global panel can switch to it.
    ctx = interaction()
    await handler(service, kingdom=795)._handle_leaderboard(ctx, 4, None, "global")
    view = ctx.followup.send.call_args.kwargs["view"]
    assert service.requests[-1] == (4, None)
    assert view.scope_button.label == "Kingdom 795" and not view.scope_button.disabled

    ctx = interaction()
    await handler(service)._handle_leaderboard(ctx)
    ctx.followup.send.assert_not_awaited()
    asked = ctx.edit_original_response.call_args.kwargs["embed"]
    assert asked.title == "Which kingdom?" and "/settings" in asked.description


@pytest.mark.asyncio
async def test_a_board_that_cannot_be_shown_says_why_and_keeps_the_menu():
    service = FakeLeaderboardService(error="This board has no entries right now.")
    ctx = interaction()

    await handler(service)._handle_leaderboard(ctx, 26, 830, None)

    sent = ctx.followup.send.call_args.kwargs
    assert sent["files"] == []
    assert sent["embed"].description == "This board has no entries right now." and sent["embed"].footer.text is None
    view = sent["view"]
    assert view.previous_button.disabled and view.next_button.disabled
    assert len(view.board_select.options) == len(BOARDS)


@pytest.mark.asyncio
async def test_the_ranking_is_text_when_the_card_cannot_be_drawn(monkeypatch):
    async def no_card(*args, **kwargs):
        return None

    monkeypatch.setattr("handlers.leaderboard_handler.render_card", no_card)
    ctx = interaction()

    await handler()._handle_leaderboard(ctx, 3, 830, None)

    sent = ctx.followup.send.call_args.kwargs
    assert sent["files"] == []
    lines = sent["embed"].description.splitlines()
    assert lines[0] == "**#1** `[KOR]` Player 1 · 1K" and len(lines) == PAGE_SIZE


@pytest.mark.asyncio
async def test_only_the_requester_controls_the_panel_and_not_while_it_loads():
    service = FakeLeaderboardService()
    view = LeaderboardView(handler(service), 1, board=BOARDS_BY_TYPE[3], kingdom=830, global_scope=False)
    await view.load()
    view.page = 1
    view._update_controls()
    stranger = interaction()
    stranger.user.id = 2
    stranger.original_response = AsyncMock(return_value=SimpleNamespace(edit=AsyncMock()))
    assert not await view.interaction_check(stranger)
    # Anyone else gets their own private copy at the same board and page, not a refusal,
    # without the board being fetched again.
    sent = stranger.response.send_message.call_args.kwargs
    assert sent["ephemeral"] is True
    copy = sent["view"]
    assert isinstance(copy, LeaderboardView) and copy is not view
    assert copy.author_id == 2 and copy.page == 1 and copy.board is view.board
    assert copy.message is stranger.original_response.return_value
    assert sent["embed"].footer.text == view.build_embed().footer.text
    assert len(service.requests) == 1

    owner = interaction()
    view._loading = True
    assert not await view.interaction_check(owner)
    assert "loading" in owner.response.send_message.call_args.args[0].lower()
    view._loading = False
    assert await view.interaction_check(owner)


def test_rows_without_a_name_show_what_is_known():
    power, alliances = BOARDS_BY_TYPE[3], BOARDS_BY_TYPE[1]
    assert entry_name(power, BoardEntry(1, 77, 1.0, "1")) == "Player 77"
    assert entry_name(power, BoardEntry(1, None, 1.0, "1")) == "Unknown player"
    assert entry_name(alliances, BoardEntry(1, 83900004, 1.0, "1")) == "Alliance 83900004"
    assert entry_name(alliances, BoardEntry(1, 83900004, 1.0, "1", tag="KOR")) == "Alliance"
    assert entry_name(alliances, BoardEntry(1, 83900004, 1.0, "1", name="Serendipity", tag="KOR")) == "Serendipity"
    # Every row brings its stand-in along: only the card knows which names its fonts lack.
    view = LeaderboardView(handler(), 1, board=power, kingdom=830, global_scope=False)
    view.snapshot = BoardSnapshot(board=power, kingdom=830, entries=[BoardEntry(1, 77, 1.0, "1", name="ღ", tag="KOR")])
    assert [(row.name, row.stand_in) for row in view.rows()] == [("ღ", "Player 77")]


@pytest.mark.asyncio
async def test_a_private_copy_turns_its_buttons_off_through_its_last_press():
    view = LeaderboardView(handler(), 1, board=BOARDS_BY_TYPE[3], kingdom=830, global_scope=False)
    await view.load()
    stranger = interaction()
    stranger.user.id = 2
    first = SimpleNamespace(edit=AsyncMock())
    stranger.original_response = AsyncMock(return_value=first)
    await view.interaction_check(stranger)
    copy = stranger.response.send_message.call_args.kwargs["view"]
    # Discord takes edits of a private message for 15 minutes after the press they answer.
    assert copy.timeout < 15 * 60

    press = interaction()
    latest = SimpleNamespace(edit=AsyncMock())
    press.edit_original_response = AsyncMock(return_value=latest)
    await copy.next_button.callback(press)
    await copy.on_timeout()

    latest.edit.assert_awaited_once()
    first.edit.assert_not_awaited()
