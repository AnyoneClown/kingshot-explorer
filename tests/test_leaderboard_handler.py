import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import handlers.leaderboard_handler as leaderboard_handler
from handlers.leaderboard_handler import (
    PAGE_SIZE,
    LeaderboardHandler,
    LeaderboardView,
    entry_name,
    event_days,
    event_note,
)
from services.event_boards_service import EventBoard, EventBoards, EventEntry
from services.leaderboard_service import BOARDS, BOARDS_BY_TYPE, BoardEntry, BoardSnapshot


READ_AT = datetime(2026, 12, 23, 20, 5, tzinfo=UTC)


class FakeLeaderboardService:
    """Boards of 40 players, or of 3 alliances of which only the first has a name."""

    def __init__(self, **answer):
        self.answer = answer
        self.requests = []

    async def get_board(self, board, kingdom):
        self.requests.append((board.type, kingdom))
        if self.answer:
            return BoardSnapshot(board=board, kingdom=kingdom, **self.answer)
        values = [float(1000 - index) for index in range(3 if board.alliance else 40)]
        if board.alliance:
            entries = [
                BoardEntry(index + 1, value, board.text(value), alliance_id=83900004 + index)
                for index, value in enumerate(values)
            ]
            entries[0].tag, entries[0].name = "FFL", "FireLeague"
            return BoardSnapshot(board=board, kingdom=kingdom, entries=entries)
        entries = [
            BoardEntry(index + 1, value, board.text(value), f"Player {index + 1}", "KOR", str(125276803 + index))
            for index, value in enumerate(values)
        ]
        return BoardSnapshot(board=board, kingdom=kingdom, entries=entries, fetched_at=READ_AT)


def interaction(guild_id=5):
    return SimpleNamespace(
        user=SimpleNamespace(id=1),
        guild_id=guild_id,
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(edit=AsyncMock()))),
        edit_original_response=AsyncMock(),
        delete_original_response=AsyncMock(),
    )


def handler(service=None, kingdom=None, events=None):
    settings = SimpleNamespace(get_settings=AsyncMock(return_value=SimpleNamespace(kingdom_id=kingdom)))
    return LeaderboardHandler(
        service or FakeLeaderboardService(), object(), guild_configuration_service=settings, event_boards_service=events
    )


async def choose(view, ctx, board_type):
    view.board_select._values = [str(board_type)]
    await view.board_select.callback(ctx)


@pytest.mark.asyncio
async def test_leaderboard_posts_a_public_card_and_pages_through_the_board():
    service = FakeLeaderboardService()
    ctx = interaction()

    await handler(service)._handle_leaderboard(ctx, None, 830)

    ctx.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
    ctx.delete_original_response.assert_awaited_once()
    sent = ctx.followup.send.call_args.kwargs
    view = sent["view"]
    assert service.requests == [(3, 830)]
    assert sent["embed"].title == "Kingdom 830 · Personal Power"
    # The picture has no heading of its own, so its description says what it is.
    assert [(file.filename, file.description) for file in sent["files"]] == [("leaderboard.png", sent["embed"].title)]
    assert sent["embed"].image.url == "attachment://leaderboard.png"
    # Discord writes the time the game was read after the footer: it may be hours ago.
    assert sent["embed"].footer.text == f"Ranks 1–{PAGE_SIZE} of 40 · Updated"
    assert sent["embed"].timestamp == READ_AT
    assert view.message is ctx.followup.send.return_value
    assert view.previous_button.disabled and not view.next_button.disabled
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
    assert edited["embed"].footer.text == f"Ranks {last}–40 of 40 · Updated"
    assert [file.filename for file in edited["attachments"]] == ["leaderboard.png"]
    assert [row.rank for row in view.rows()] == list(range(last, 41))
    assert view.next_button.disabled and not view.previous_button.disabled

    await view.previous_button.callback(ctx)
    assert view.page == view.page_count - 2 and len(view.rows()) == PAGE_SIZE


@pytest.mark.asyncio
async def test_the_board_can_be_switched_in_the_panel():
    service = FakeLeaderboardService()
    ctx = interaction()
    await handler(service)._handle_leaderboard(ctx, 20, 830)
    view = ctx.followup.send.call_args.kwargs["view"]
    await view.next_button.callback(ctx)

    await choose(view, ctx, 1)

    # A new board starts on its first page; an alliance without a name shows its ID.
    assert service.requests == [(20, 830), (1, 830)] and view.page == 0
    assert [(row.tag, row.name) for row in view.rows()] == [
        ("FFL", "FireLeague"), ("", "Alliance 83900005"), ("", "Alliance 83900006"),
    ]
    embed = ctx.edit_original_response.call_args.kwargs["embed"]
    assert embed.title == "Kingdom 830 · Alliance Power"
    # The source does not say how old this list is, so neither does the panel.
    assert embed.footer.text == "Ranks 1–3 of 3" and embed.timestamp is None
    assert view.previous_button.disabled and view.next_button.disabled
    # One kingdom only: there is nothing to switch to.
    assert [getattr(item, "label", None) for item in view.children] == [None, "Previous", "Next"]


@pytest.mark.asyncio
async def test_kingdom_defaults_to_the_server_setting_and_is_asked_for_without_one():
    service = FakeLeaderboardService()
    ctx = interaction()
    await handler(service, kingdom=795)._handle_leaderboard(ctx)
    assert service.requests == [(3, 795)]

    for ctx in (interaction(), interaction(guild_id=None)):
        await handler(service)._handle_leaderboard(ctx, 4)
        ctx.followup.send.assert_not_awaited()
        asked = ctx.edit_original_response.call_args.kwargs["embed"]
        assert asked.title == "Which kingdom?" and "kingdom:830" in asked.description
        assert ("/settings" in asked.description) is (ctx.guild_id is not None)
        assert "scope" not in asked.description
    assert service.requests == [(3, 795)]


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ({"error": "The ranking could not be loaded."}, "The ranking could not be loaded."),
        (
            {"empty": True, "fetched_at": READ_AT},
            "This ranking is empty right now. Seasonal rankings are empty between seasons.",
        ),
    ],
)
@pytest.mark.asyncio
async def test_a_board_that_cannot_be_shown_says_why_and_keeps_the_menu(answer, said):
    service = FakeLeaderboardService(**answer)
    ctx = interaction()

    await handler(service)._handle_leaderboard(ctx, 26, 830)

    sent = ctx.followup.send.call_args.kwargs
    assert sent["files"] == []
    assert sent["embed"].description == said and sent["embed"].footer.text is None
    view = sent["view"]
    assert view.previous_button.disabled and view.next_button.disabled
    assert len(view.board_select.options) == len(BOARDS)


@pytest.mark.asyncio
async def test_the_ranking_is_text_when_the_card_cannot_be_drawn(monkeypatch):
    async def no_card(*args, **kwargs):
        return None

    monkeypatch.setattr("handlers.leaderboard_handler.render_card", no_card)
    ctx = interaction()

    await handler()._handle_leaderboard(ctx, 3, 830)

    sent = ctx.followup.send.call_args.kwargs
    assert sent["files"] == []
    lines = sent["embed"].description.splitlines()
    assert lines[0] == "**#1** `[KOR]` Player 1 · 1K" and len(lines) == PAGE_SIZE


@pytest.mark.asyncio
async def test_only_the_requester_controls_the_panel_and_not_while_it_loads():
    service = FakeLeaderboardService()
    view = LeaderboardView(handler(service), 1, board=BOARDS_BY_TYPE[3], kingdom=830)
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

    # Not in the middle of a load: the copy would mix the old choice with the new one.
    view._loading = True
    stranger.response.send_message.reset_mock()
    assert not await view.interaction_check(stranger)
    refused = stranger.response.send_message.call_args
    assert "loading" in refused.args[0].lower() and "view" not in refused.kwargs

    owner = interaction()
    assert not await view.interaction_check(owner)
    assert "loading" in owner.response.send_message.call_args.args[0].lower()
    view._loading = False
    assert await view.interaction_check(owner)


def test_rows_without_a_name_show_what_is_known():
    power, alliances = BOARDS_BY_TYPE[3], BOARDS_BY_TYPE[1]
    assert entry_name(power, BoardEntry(1, 1.0, "1", player_id="125276803")) == "ID 125276803"
    assert entry_name(power, BoardEntry(1, 1.0, "1")) == "No name"
    assert entry_name(alliances, BoardEntry(1, 1.0, "1", alliance_id=83900004)) == "Alliance 83900004"
    assert entry_name(alliances, BoardEntry(1, 1.0, "1", tag="KOR", alliance_id=83900004)) == "Alliance"
    assert entry_name(alliances, BoardEntry(1, 1.0, "1", "Serendipity", "KOR", alliance_id=83900004)) == "Serendipity"
    # Every row brings its stand-in along: only the card knows which names its fonts lack.
    view = LeaderboardView(handler(), 1, board=power, kingdom=830)
    view.snapshot = BoardSnapshot(board=power, kingdom=830, entries=[BoardEntry(1, 1.0, "1", "ღ", "KOR", "125276803")])
    assert [(row.name, row.stand_in) for row in view.rows()] == [("ღ", "ID 125276803")]


@pytest.mark.asyncio
async def test_a_private_copy_turns_its_buttons_off_through_its_last_press():
    view = LeaderboardView(handler(), 1, board=BOARDS_BY_TYPE[3], kingdom=830)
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


# --- the events of the second menu ------------------------------------------------------------

TODAY = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


def event(event_id=2400013, name="Officer Project", *, first=0, days=2, read=None, players=30, **more):
    """An event that began ``first`` days from today and was last read ``read`` (its second hour)."""
    start = TODAY + timedelta(days=first)
    entries = tuple(
        EventEntry(rank, 3_000_000 - rank, f"Gov {rank}", "kor", str(120479316 + rank)) for rank in range(1, players + 1)
    )
    return EventBoard(
        event_id, name, start, start + timedelta(days=days), read or start + timedelta(hours=1), entries, **more
    )


class FakeEvents:
    """``EventBoardsService``: what it has, and whether that is here in time."""

    def __init__(self, *boards, error=""):
        self.found, self.late, self.waits = EventBoards(830, boards, error), False, []

    async def get_boards(self, kingdom, *, wait=None):
        self.waits.append((kingdom, wait))
        return EventBoards(kingdom, error="unavailable") if self.late else self.found


def menus(view):
    """The rows of the panel as Discord gets them: a menu's placeholder, or the buttons' labels."""
    return [[part.get("placeholder") or part["label"] for part in row["components"]] for row in view.to_components()]


async def choose_event(view, ctx, board):
    view.event_select._values = [board.key]
    await view.event_select.callback(ctx)


@pytest.mark.asyncio
async def test_the_events_have_a_menu_of_their_own_under_the_rankings():
    running, ended = event(top_200=94671), event(2304001, "Strongest Governor", first=-9, days=7)
    ctx = interaction()

    await handler(kingdom=830, events=FakeEvents(running, ended))._handle_leaderboard(ctx)

    sent = ctx.followup.send.call_args.kwargs
    view = sent["view"]
    # What was asked for is shown; the events only wait in their menu.
    assert sent["embed"].title == "Kingdom 830 · Personal Power"
    assert menus(view) == [["Pick a board"], ["Events"], ["Previous", "Next", "This board on the site"]]
    assert [(option.label, option.value, option.default) for option in view.event_select.options] == [
        ("Officer Project", running.key, False), ("Strongest Governor", ended.key, False),
    ]
    assert [option.description for option in view.event_select.options] == [
        f"Running, {event_days(running)}", f"Ended, {event_days(ended)}",
    ]


@pytest.mark.asyncio
async def test_an_event_is_shown_and_paged_like_a_ranking():
    service, ctx = FakeLeaderboardService(), interaction()
    running = event(top_200=94671)
    await handler(service, kingdom=830, events=FakeEvents(running))._handle_leaderboard(ctx)
    view = ctx.followup.send.call_args.kwargs["view"]
    await view.next_button.callback(ctx)

    await choose_event(view, ctx, running)

    edited = ctx.edit_original_response.call_args.kwargs
    embed = edited["embed"]
    assert embed.title == "Kingdom 830 · Officer Project"
    assert [(file.filename, file.description) for file in edited["attachments"]] == [("leaderboard.png", embed.title)]
    assert embed.description == event_note(running, 830, datetime.now(UTC))
    # How old it is stands above the card, not under it a second time.
    assert embed.footer.text == f"Ranks 1–{PAGE_SIZE} of 30" and embed.timestamp is None
    first = view.rows()[0]
    assert (first.rank, first.tag, first.name, first.text, first.stand_in) == (1, "kor", "Gov 1", "3M", "ID 120479317")
    assert [option.default for option in view.event_select.options] == [True]
    # Discord does not answer a second pick of a menu's default, and the ranking must stay reachable.
    assert not any(option.default for option in view.board_select.options)
    assert view.site_path() == f"/s/5/rankings?event={running.key}"

    await view.next_button.callback(ctx)
    await view.next_button.callback(ctx)
    assert [row.rank for row in view.rows()] == list(range(25, 31)) and view.next_button.disabled
    # The events came with one answer: nothing was asked for since the first ranking.
    assert service.requests == [(3, 830)]

    await choose(view, ctx, 3)
    assert service.requests == [(3, 830), (3, 830)] and view.event is None and view.page == 0
    embed = ctx.edit_original_response.call_args.kwargs["embed"]
    assert embed.title == "Kingdom 830 · Personal Power" and embed.description is None
    assert view.site_path() == "/s/5/rankings?board=3"


@pytest.mark.parametrize("events", [None, FakeEvents(), FakeEvents(error="unavailable"), FakeEvents(error="not_tracked")])
@pytest.mark.asyncio
async def test_a_kingdom_without_event_rankings_has_no_second_menu(events):
    ctx = interaction()
    await handler(events=events)._handle_leaderboard(ctx, 3, 830)
    view = ctx.followup.send.call_args.kwargs["view"]
    assert menus(view) == [["Pick a board"], ["Previous", "Next"]]


@pytest.mark.asyncio
async def test_late_events_do_not_hold_the_ranking_up_and_come_with_the_next_press():
    ctx, events = interaction(), FakeEvents(event())
    events.late = True
    await handler(events=events)._handle_leaderboard(ctx, 3, 830)
    view = ctx.followup.send.call_args.kwargs["view"]
    assert len(menus(view)) == 2
    assert events.waits == [(830, leaderboard_handler.EVENTS_WAIT_SECONDS)] and leaderboard_handler.EVENTS_WAIT_SECONDS <= 3

    events.late = False
    await view.next_button.callback(ctx)
    # A press waits for nothing: it takes what is there.
    assert events.waits[-1] == (830, 0)
    assert menus(view)[1] == ["Events"]
    # Once they are in the panel a later failure does not take them away.
    events.late = True
    await view.previous_button.callback(ctx)
    assert menus(view)[1] == ["Events"]


@pytest.mark.asyncio
async def test_the_ranking_and_the_events_are_read_at_the_same_time():
    begun = asyncio.Event()

    class Slow(FakeLeaderboardService):
        async def get_board(self, board, kingdom):
            await asyncio.wait_for(begun.wait(), 1)
            return await super().get_board(board, kingdom)

    class Events(FakeEvents):
        async def get_boards(self, kingdom, *, wait=None):
            begun.set()
            return await super().get_boards(kingdom, wait=wait)

    ctx = interaction()
    await handler(Slow(), events=Events(event()))._handle_leaderboard(ctx, 3, 830)
    sent = ctx.followup.send.call_args.kwargs
    assert sent["files"] and menus(sent["view"])[1] == ["Events"]


@pytest.mark.asyncio
async def test_a_private_copy_opens_at_the_same_event():
    running = event()
    view = LeaderboardView(handler(events=FakeEvents(running)), 1, board=BOARDS_BY_TYPE[3], kingdom=830)
    await view.load()
    await view.find_events(0)
    ctx = interaction()
    await choose_event(view, ctx, running)
    await view.next_button.callback(ctx)
    stranger = interaction()
    stranger.user.id = 2
    stranger.original_response = AsyncMock(return_value=SimpleNamespace(edit=AsyncMock()))

    assert not await view.interaction_check(stranger)

    sent = stranger.response.send_message.call_args.kwargs
    copy = sent["view"]
    assert sent["ephemeral"] and sent["embed"].to_dict() == view.build_embed().to_dict()
    assert (copy.event, copy.page) == (running, 1) and menus(copy) == menus(view)


@pytest.mark.asyncio
async def test_an_event_is_text_under_its_note_when_the_card_cannot_be_drawn(monkeypatch):
    async def no_card(*args, **kwargs):
        return None

    monkeypatch.setattr("handlers.leaderboard_handler.render_card", no_card)
    running = event()
    view = LeaderboardView(handler(events=FakeEvents(running)), 1, board=BOARDS_BY_TYPE[3], kingdom=830)
    await view.find_events(0)
    ctx = interaction()
    await choose_event(view, ctx, running)
    note, rows = ctx.edit_original_response.call_args.kwargs["embed"].description.split("\n\n")
    assert note == event_note(running, 830, datetime.now(UTC))
    assert rows.splitlines()[0] == "**#1** `[kor]` Gov 1 · 3M"


def test_the_note_calls_results_final_only_when_they_are():
    def stamp(moment):
        return f"<t:{int(moment.timestamp())}:f>"

    now = datetime.now(UTC)
    running = event(top_200=94671)
    assert event_note(running, 830, now) == (
        f"As of {stamp(running.captured_at)}. The event runs until {stamp(running.end)}.\n"
        "Score needed for the top 200: 94,671."
    )
    # Read an hour after it began, and over since: its places are not the results.
    early = event(first=-3)
    assert event_note(early, 830, now) == (
        f"As of {stamp(early.captured_at)}. The event ended {stamp(early.end)}. The final places may differ."
    )
    final = event(first=-3, read=TODAY - timedelta(hours=23))
    assert event_note(final, 830, now) == f"Final results. The event ended {stamp(final.end)}."
    shared = event(own_players_only=True)
    assert event_note(shared, 830, now).splitlines()[1] == (
        "The game ranks several kingdoms together here. These are the players of kingdom 830 "
        "and their places among themselves."
    )


def test_an_events_days_are_game_days():
    def days(month, day, length):
        start = datetime(2026, month, day, tzinfo=UTC)
        return event_days(EventBoard(1, "Any", start, start + timedelta(days=length), None, ()))

    # An event that ends when the 25th begins had its last day on the 24th.
    assert days(12, 23, 2) == "23–24 Dec"
    assert days(12, 30, 4) == "30 Dec – 2 Jan"
    assert days(12, 23, 1) == "23 Dec"


@pytest.mark.asyncio
async def test_more_events_than_a_menu_holds_are_cut():
    many = [event(number, f"Event {number}") for number in range(1, 31)]
    view = LeaderboardView(handler(events=FakeEvents(*many)), 1, board=BOARDS_BY_TYPE[3], kingdom=830)
    await view.find_events(0)
    assert len(view.event_select.options) == 25


@pytest.mark.asyncio
async def test_an_events_players_are_players_also_after_a_ranking_of_alliances():
    nameless = event(players=1)
    nameless = replace(nameless, entries=(replace(nameless.entries[0], name=""), EventEntry(2, 5)))
    view = LeaderboardView(handler(events=FakeEvents(nameless)), 1, board=BOARDS_BY_TYPE[1], kingdom=830)
    await view.load()
    await view.find_events(0)
    assert view.rows()[1].name.startswith("ID ") or "lliance" in view.rows()[1].name

    await choose_event(view, interaction(), nameless)

    assert [row.name for row in view.rows()] == ["ID 120479317", "No name"]
    assert not any("lliance" in (row.stand_in or "") for row in view.rows())
