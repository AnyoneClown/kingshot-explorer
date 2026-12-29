import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from discord.ext import commands

import handlers.leaderboard_handler as leaderboard_handler
from handlers.i18n import COMMAND_TEXTS_UK, GAME_NAMES
from handlers.leaderboard_handler import (
    PAGE_SIZE,
    LeaderboardHandler,
    LeaderboardView,
    entry_name,
    event_days,
    event_note,
)
from services.event_boards_service import EventBoard, EventBoards, EventEntry
from handlers.ui import EmbedColors
from services.leaderboard_service import (
    BOARDS,
    BOARDS_BY_TYPE,
    COULD_NOT_LOAD,
    NOT_COLLECTED,
    UNKNOWN_KINGDOM,
    BoardEntry,
    BoardSnapshot,
)
from services.player_registry_service import RosterEntry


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


def interaction(guild_id=5, locale=None, **options):
    return SimpleNamespace(
        locale=locale,
        namespace=SimpleNamespace(**options),
        user=SimpleNamespace(id=1),
        guild_id=guild_id,
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(edit=AsyncMock()))),
        edit_original_response=AsyncMock(),
        delete_original_response=AsyncMock(),
    )


def handler(service=None, kingdom=None, events=None, accounts=None):
    settings = SimpleNamespace(get_settings=AsyncMock(return_value=SimpleNamespace(kingdom_id=kingdom)))
    return LeaderboardHandler(
        service or FakeLeaderboardService(),
        object(),
        guild_configuration_service=settings,
        event_boards_service=events,
        player_registry_service=accounts,
    )


def registry(*player_ids, viewed=(), error=None):
    """The gift-code list: the accounts of whoever asks, and those somebody else added for them."""
    entries = [RosterEntry(player_id, f"Mine {player_id}") for player_id in player_ids]
    imported = [RosterEntry(player_id, added_by_user_id=2, added_in_guild_id=5) for player_id in viewed]
    return SimpleNamespace(
        list_owned_entries=AsyncMock(return_value=entries, side_effect=error),
        list_viewed_entries=AsyncMock(return_value=imported),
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
    assert sent["embed"].title == "Personal Power, kingdom 830"
    assert [(file.filename, file.description) for file in sent["files"]] == [("leaderboard.png", sent["embed"].title)]
    assert sent["embed"].image.url == "attachment://leaderboard.png"
    # Discord writes the time the game was read after the footer: it may be hours ago.
    assert sent["embed"].footer.text == f"Ranks 1–{PAGE_SIZE} of 40, updated"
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
    assert edited["embed"].footer.text == f"Ranks {last}–40 of 40, updated"
    assert [file.filename for file in edited["attachments"]] == ["leaderboard.png"]
    assert [row.rank for row in view.rows()] == list(range(last, 41))
    assert view.next_button.disabled and not view.previous_button.disabled

    await view.previous_button.callback(ctx)
    assert view.page == view.page_count - 2 and len(view.rows()) == PAGE_SIZE


@pytest.mark.asyncio
async def test_the_board_can_be_switched_in_the_panel():
    service = FakeLeaderboardService()
    ctx = interaction()
    await handler(service)._handle_leaderboard(ctx, "Mystic Trial", 830)
    view = ctx.followup.send.call_args.kwargs["view"]
    await view.next_button.callback(ctx)

    await choose(view, ctx, 1)

    # A new board starts on its first page; an alliance without a name shows its ID.
    assert service.requests == [(20, 830), (1, 830)] and view.page == 0
    assert [(row.tag, row.name) for row in view.rows()] == [
        ("FFL", "FireLeague"), ("", "Alliance 83900005"), ("", "Alliance 83900006"),
    ]
    embed = ctx.edit_original_response.call_args.kwargs["embed"]
    assert embed.title == "Alliance Power, kingdom 830"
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
        await handler(service)._handle_leaderboard(ctx, "Kill Count")
        ctx.followup.send.assert_not_awaited()
        asked = ctx.edit_original_response.call_args.kwargs["embed"]
        assert asked.title == "Which kingdom?" and "kingdom:830" in asked.description
        assert "scope" not in asked.description
    assert service.requests == [(3, 795)]


UNREADABLE = {"error": COULD_NOT_LOAD}
UNKNOWN = {"error": UNKNOWN_KINGDOM, "unknown_kingdom": True}
EMPTY = {"empty": True, "fetched_at": READ_AT}


@pytest.mark.parametrize(
    ("answer", "locale", "title", "text", "color"),
    [
        (UNREADABLE, None, "The ranking did not load", "Try again in a minute.", EmbedColors.ERROR),
        (UNREADABLE, "uk", "Рейтинг не завантажився", "Спробуйте ще раз за хвилину.", EmbedColors.ERROR),
        (UNKNOWN, None, "No data about kingdom 830", "Check the kingdom number.", EmbedColors.WARNING),
        (UNKNOWN, "uk", "Про королівство 830 немає даних", "Перевірте номер королівства.", EmbedColors.WARNING),
        (
            EMPTY, None, "Radiant Spire has no results in kingdom 830 right now",
            "Seasonal rankings are empty between seasons.", EmbedColors.WARNING,
        ),
        (
            EMPTY, "uk", "Radiant Spire: у королівстві 830 зараз немає результатів",
            "Сезонні рейтинги порожні між сезонами.", EmbedColors.WARNING,
        ),
        (
            {"error": NOT_COLLECTED}, None, "No Radiant Spire ranking for kingdom 830 yet",
            "This ranking has not been read from the game so far. Choose another one.", EmbedColors.WARNING,
        ),
    ],
)  # fmt: skip
@pytest.mark.asyncio
async def test_a_ranking_that_cannot_be_shown_is_told_to_the_caller_only(answer, locale, title, text, color):
    ctx = interaction(locale=locale)

    await handler(FakeLeaderboardService(**answer), events=FakeEvents(event()))._handle_leaderboard(ctx, "Radiant Spire", 830)

    # Nothing in the channel, and no controls that lead nowhere.
    ctx.followup.send.assert_not_awaited()
    ctx.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
    said = ctx.edit_original_response.call_args.kwargs
    assert set(said) == {"embed"}
    assert (said["embed"].title, said["embed"].description, said["embed"].color) == (title, text, color)


@pytest.mark.asyncio
async def test_a_wrong_kingdom_of_the_settings_is_not_blamed_on_the_caller():
    ctx = interaction()
    await handler(FakeLeaderboardService(**UNKNOWN), kingdom=99998)._handle_leaderboard(ctx)
    embed = ctx.edit_original_response.call_args.kwargs["embed"]
    assert embed.title == "No data about kingdom 99998"
    assert embed.description == "This kingdom is set in `/settings`. A server manager can change it."


@pytest.mark.asyncio
async def test_a_ranking_that_fails_in_the_open_panel_keeps_the_menu_and_can_be_tried_again():
    service, ctx = FakeLeaderboardService(), interaction()
    await handler(service)._handle_leaderboard(ctx, None, 830)
    view = ctx.followup.send.call_args.kwargs["view"]

    service.answer = UNREADABLE
    await choose(view, ctx, 26)

    edited = ctx.edit_original_response.call_args.kwargs
    assert edited["attachments"] == [] and edited["view"] is view
    assert edited["embed"].title == "Radiant Spire, kingdom 830"
    assert edited["embed"].description == "The ranking did not load. Try again in a minute."
    assert view.previous_button.disabled and view.next_button.disabled
    # Discord sends nothing when the chosen option is picked again, so it is not left chosen.
    assert not any(option.default for option in view.board_select.options)

    service.answer = {}
    await choose(view, ctx, 26)
    assert ctx.edit_original_response.call_args.kwargs["attachments"]
    assert [option.label for option in view.board_select.options if option.default] == ["Radiant Spire"]


@pytest.mark.asyncio
async def test_the_ranking_is_text_when_the_card_cannot_be_drawn(monkeypatch):
    async def no_card(*args, **kwargs):
        return None

    monkeypatch.setattr("handlers.leaderboard_handler.render_card", no_card)
    ctx = interaction()

    await handler()._handle_leaderboard(ctx, None, 830)

    sent = ctx.followup.send.call_args.kwargs
    assert sent["files"] == []
    lines = sent["embed"].description.splitlines()
    assert lines[0] == "**#1** `[KOR]` Player 1, 1K" and len(lines) == PAGE_SIZE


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
    assert "loading" in refused.kwargs["embed"].title.lower() and "view" not in refused.kwargs
    assert refused.kwargs["ephemeral"] is True

    owner = interaction()
    assert not await view.interaction_check(owner)
    assert "loading" in owner.response.send_message.call_args.kwargs["embed"].title.lower()
    view._loading = False
    assert await view.interaction_check(owner)


def test_rows_without_a_name_show_what_is_known():
    power, alliances = BOARDS_BY_TYPE[3], BOARDS_BY_TYPE[1]
    assert entry_name(power, BoardEntry(1, 1.0, "1", player_id="125276803")) == "ID 125276803"
    assert entry_name(power, BoardEntry(1, 1.0, "1")) == "No name"
    assert entry_name(alliances, BoardEntry(1, 1.0, "1", alliance_id=83900004)) == "Alliance 83900004"
    assert entry_name(alliances, BoardEntry(1, 1.0, "1", tag="KOR", alliance_id=83900004)) == "Alliance"
    assert entry_name(alliances, BoardEntry(1, 1.0, "1", "Serendipity", "KOR", alliance_id=83900004)) == "Serendipity"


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
    assert sent["embed"].title == "Personal Power, kingdom 830"
    assert menus(view) == [["Choose a ranking"], ["Choose an event"], ["Previous", "Next", "Open on the site"]]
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
    assert embed.title == "Officer Project, kingdom 830"
    assert [(file.filename, file.description) for file in edited["attachments"]] == [("leaderboard.png", embed.title)]
    assert embed.description == event_note(running, 830, datetime.now(UTC))
    # How old it is stands above the card, not under it a second time.
    assert embed.footer.text == f"Ranks 1–{PAGE_SIZE} of 30" and embed.timestamp is None
    first = view.rows()[0]
    assert (first.rank, first.tag, first.name, first.text) == (1, "kor", "Gov 1", "3M")
    assert [option.default for option in view.event_select.options] == [True]
    # Discord does not answer a second pick of a menu's default, and the ranking must stay reachable.
    assert not any(option.default for option in view.board_select.options)
    assert view.site_path() == f"/s/5/rankings?event={running.key}"

    await view.next_button.callback(ctx)
    assert [row.rank for row in view.rows()] == list(range(PAGE_SIZE + 1, 31)) and view.next_button.disabled
    # The events came with one answer: nothing was asked for since the first ranking.
    assert service.requests == [(3, 830)]

    await choose(view, ctx, 3)
    assert service.requests == [(3, 830), (3, 830)] and view.event is None and view.page == 0
    embed = ctx.edit_original_response.call_args.kwargs["embed"]
    assert embed.title == "Personal Power, kingdom 830" and embed.description is None
    assert view.site_path() == "/s/5/rankings?board=3"


@pytest.mark.parametrize("events", [None, FakeEvents(), FakeEvents(error="unavailable"), FakeEvents(error="not_tracked")])
@pytest.mark.asyncio
async def test_a_kingdom_without_event_rankings_has_no_second_menu(events):
    ctx = interaction()
    await handler(events=events)._handle_leaderboard(ctx, None, 830)
    view = ctx.followup.send.call_args.kwargs["view"]
    assert menus(view) == [["Choose a ranking"], ["Previous", "Next"]]


@pytest.mark.asyncio
async def test_late_events_do_not_hold_the_ranking_up_and_come_with_the_next_press():
    ctx, events = interaction(), FakeEvents(event())
    events.late = True
    await handler(events=events)._handle_leaderboard(ctx, None, 830)
    view = ctx.followup.send.call_args.kwargs["view"]
    assert len(menus(view)) == 2
    assert events.waits == [(830, leaderboard_handler.EVENTS_WAIT_SECONDS)] and leaderboard_handler.EVENTS_WAIT_SECONDS <= 3

    events.late = False
    await view.next_button.callback(ctx)
    # A press waits for nothing: it takes what is there.
    assert events.waits[-1] == (830, 0)
    assert menus(view)[1] == ["Choose an event"]
    # Once they are in the panel a later failure does not take them away.
    events.late = True
    await view.previous_button.callback(ctx)
    assert menus(view)[1] == ["Choose an event"]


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
    await handler(Slow(), events=Events(event()))._handle_leaderboard(ctx, None, 830)
    sent = ctx.followup.send.call_args.kwargs
    assert sent["files"] and menus(sent["view"])[1] == ["Choose an event"]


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
    assert rows.splitlines()[0] == "**#1** `[kor]` Gov 1, 3M"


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
        "Only players of kingdom 830, ranked among themselves."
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


# --- which ranking the command means ----------------------------------------------------------


@pytest.mark.asyncio
async def test_the_board_option_suggests_the_running_events_and_then_the_rankings():
    running, ended = event(), event(2304001, "Strongest Governor", first=-9, days=7)
    command = handler(kingdom=830, events=FakeEvents(running, ended))

    choices = await command._suggest_rankings(interaction(), "")

    assert choices[0].name == f"Officer Project, event {event_days(running)}" and choices[0].value == running.key
    assert [choice.name for choice in choices[1:]] == [board.name for board in BOARDS]
    ukrainian = await command._suggest_rankings(interaction(locale="uk"), "")
    assert ukrainian[0].name == f"Officer Project, подія {event_days(running, 'uk')}"
    assert [choice.name for choice in ukrainian[1:3]] == ["Особиста сила", "Убивства"]
    # Whatever the language, the command gets the same value.
    assert [choice.value for choice in ukrainian] == [choice.value for choice in choices]

    # An ended event is found by its name, and a ranking in both languages.
    assert [choice.value for choice in await command._suggest_rankings(interaction(), "strongest gov")] == [ended.key]
    for typed in ("kills", "УБИВСТВ"):
        assert [choice.value for choice in await command._suggest_rankings(interaction(), typed)] == ["Kill Count"]
    assert await command._suggest_rankings(interaction(), "nonsense") == []


@pytest.mark.asyncio
async def test_suggestions_keep_to_discords_limits():
    many = [event(number, "Подія " * 40) for number in range(1, 9)]
    choices = await handler(kingdom=830, events=FakeEvents(*many))._suggest_rankings(interaction(locale="uk"), "")
    # The rest of the rankings are found by typing.
    assert len(choices) == 25 and [choice.value for choice in choices[8:10]] == ["Personal Power", "Kill Count"]
    assert all(len(choice.name) <= 100 and len(choice.value) <= 100 for choice in choices)


@pytest.mark.asyncio
async def test_suggestions_are_for_the_kingdom_typed_in_the_command_and_never_late(monkeypatch):
    events = FakeEvents(event())
    command = handler(kingdom=830, events=events)
    await command._suggest_rankings(interaction(kingdom=795), "")
    await command._suggest_rankings(interaction(), "")
    assert [kingdom for kingdom, _ in events.waits] == [795, 830]
    # Without a kingdom, or with one that cannot be, nothing is asked for.
    assert len(await handler(events=events)._suggest_rankings(interaction(), "")) == len(BOARDS)
    assert len(await command._suggest_rankings(interaction(kingdom=1234567), "")) == len(BOARDS)
    assert len(events.waits) == 2

    async def slow(kingdom, *, wait=None):
        await asyncio.sleep(60)

    monkeypatch.setattr(events, "get_boards", slow)
    assert leaderboard_handler.SUGGEST_SECONDS <= 2.5
    monkeypatch.setattr(leaderboard_handler, "SUGGEST_SECONDS", 0.01)
    assert len(await command._suggest_rankings(interaction(), "")) == len(BOARDS)


def test_every_ranking_has_a_ukrainian_name_or_is_called_as_in_the_game():
    assert [board.name for board in BOARDS if board.name not in COMMAND_TEXTS_UK and board.name not in GAME_NAMES] == []


@pytest.mark.parametrize(
    ("typed", "board_type"),
    [
        (None, 3), ("Personal Power", 3), ("особиста сила", 3), ("hero power", 7), ("heroes total", 8), ("kills", 4),
        ("mystic", 20), ("ратуші", 5), ("  Coliseum ", 21),
    ],
)  # fmt: skip
@pytest.mark.asyncio
async def test_text_that_fits_one_ranking_opens_it(typed, board_type):
    service, ctx = FakeLeaderboardService(), interaction()
    await handler(service, events=FakeEvents(event()))._handle_leaderboard(ctx, typed, 830)
    assert service.requests == [(board_type, 830)] and ctx.followup.send.await_count == 1


@pytest.mark.asyncio
async def test_an_event_opens_at_once_by_its_suggestion_or_its_name():
    running, last_run = event(), event(2400014, first=-7)
    for typed in (running.key, "officer project", "Officer"):
        service, ctx = FakeLeaderboardService(), interaction()
        await handler(service, kingdom=830, events=FakeEvents(running, last_run))._handle_leaderboard(ctx, typed)
        sent = ctx.followup.send.call_args.kwargs
        # Nothing else is read or posted first.
        assert service.requests == [] and sent["embed"].title == "Officer Project, kingdom 830"
        view = sent["view"]
        assert view.event is running and [option.default for option in view.event_select.options] == [True, False]
        assert not any(option.default for option in view.board_select.options)
        assert view.site_path() == f"/s/5/rankings?event={running.key}"


async def problem(typed, *, events=None, locale=None, kingdom=830):
    service, ctx = FakeLeaderboardService(), interaction(locale=locale)
    await handler(service, kingdom=830, events=events)._handle_leaderboard(ctx, typed, kingdom)
    ctx.followup.send.assert_not_awaited()
    assert service.requests == []
    return ctx.edit_original_response.call_args.kwargs["embed"]


@pytest.mark.asyncio
async def test_text_that_fits_no_ranking_or_several_names_a_few():
    several = await problem("gear")
    assert several.title == "Which ranking?" and several.color == EmbedColors.WARNING
    assert several.description == "Several fit: Hero Gear Power, Governor Gear Power. Pick one from the list."
    ukrainian = await problem("gear", locale="uk")
    assert ukrainian.description == (
        "Підходять кілька: Сила спорядження героїв, Сила спорядження правителя. Оберіть один зі списку."
    )
    none = await problem("fishing", events=FakeEvents(event()))
    assert none.title == "There is no such ranking"
    assert none.description == (
        "Pick one from the list, for example: Officer Project, Personal Power, Kill Count, Alliance Power."
    )
    assert (await problem("fishing", locale="uk")).title == "Такого рейтингу немає"


@pytest.mark.asyncio
async def test_an_event_that_is_not_here_says_why():
    key = event().key
    assert (await problem(key, events=FakeEvents())).title == "This event has no ranking in kingdom 830"
    assert (await problem(key, events=FakeEvents(), locale="uk")).title == "Для цієї події немає рейтингу в королівстві 830"
    failed = await problem(key, events=FakeEvents(error="unavailable"))
    assert failed.title == "The ranking did not load" and failed.color == EmbedColors.ERROR
    assert (await problem(key, events=FakeEvents(error="not_tracked"))).title == "No data about kingdom 830"


@pytest.mark.asyncio
async def test_the_command_registers_an_optional_text_with_suggestions():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    LeaderboardHandler(FakeLeaderboardService(), bot).register_commands()
    board, kingdom = bot.tree.get_command("leaderboard").parameters
    assert (board.name, board.type, board.required) == ("board", discord.AppCommandOptionType.string, False)
    assert board.autocomplete and not board.choices
    assert (kingdom.name, kingdom.min_value, kingdom.max_value, kingdom.required) == ("kingdom", 1, 99999, False)


@pytest.mark.asyncio
async def test_the_command_runs_again_with_its_ranking_once_a_kingdom_is_set(monkeypatch):
    asked = AsyncMock()
    monkeypatch.setattr(leaderboard_handler, "answer_no_kingdom", asked)
    service, ctx = FakeLeaderboardService(), interaction()
    command = handler(service)
    await command._handle_leaderboard(ctx, "Kill Count")
    asked.assert_awaited_once()
    assert asked.await_args.args == (ctx,) and asked.await_args.kwargs["command"] == "leaderboard"

    submitted = interaction()
    await asked.await_args.kwargs["rerun"](submitted, 795)
    submitted.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
    assert service.requests == [(4, 795)] and submitted.followup.send.await_count == 1


# --- where the caller stands ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_caller_is_told_the_places_of_their_own_accounts_and_the_line_stays():
    # The fifth, the first and three more of the ranking, and one that is not in it.
    accounts = registry(*(str(125276803 + index) for index in (4, 0, 38, 20, 30)), "999")
    ctx = interaction()

    await handler(accounts=accounts)._handle_leaderboard(ctx, None, 830)

    ctx.edit_original_response.assert_awaited_once_with(
        content="Player 1 is #1 in Personal Power with 1K.\n"
        "Player 5 is #5 in Personal Power with 996.\n"
        "Player 21 is #21 in Personal Power with 980."
    )
    ctx.delete_original_response.assert_not_awaited()
    # The channel gets the panel and nothing about it.
    assert "content" not in ctx.followup.send.call_args.kwargs

    ukrainian = interaction(locale="uk")
    await handler(accounts=registry("125276807"))._handle_leaderboard(ukrainian, None, 830)
    ukrainian.edit_original_response.assert_awaited_once_with(
        content="Player 5: місце 5 у рейтингу «Особиста сила», 996."
    )

    # Somebody whose account a manager imported has a place too.
    ctx = interaction()
    await handler(accounts=registry(viewed=["125276807"]))._handle_leaderboard(ctx, None, 830)
    ctx.edit_original_response.assert_awaited_once_with(content="Player 5 is #5 in Personal Power with 996.")


@pytest.mark.parametrize("accounts", [None, registry(), registry("999"), registry(error=OSError("down"))])
@pytest.mark.asyncio
async def test_without_an_own_account_in_the_ranking_the_receipt_goes(accounts):
    ctx = interaction()
    await handler(accounts=accounts)._handle_leaderboard(ctx, None, 830)
    ctx.edit_original_response.assert_awaited_once_with(content="Leaderboard ready.")
    ctx.delete_original_response.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_place_in_an_event_is_told_too():
    running = event()
    ctx = interaction()
    await handler(kingdom=830, events=FakeEvents(running), accounts=registry("120479318"))._handle_leaderboard(ctx, running.key)
    ctx.edit_original_response.assert_awaited_once_with(content="Gov 2 is #2 in Officer Project with 3M.")

    # Among the kingdom's own players, where the game ranks several kingdoms together.
    shared = event(own_players_only=True)
    shared = replace(shared, entries=(EventEntry(1, None, "Gov_1", "", "7"), *shared.entries[1:]))
    for locale, said in (
        (None, "Gov\\_1 is #1 of kingdom 830 in Officer Project.\nGov 2 is #2 of kingdom 830 in Officer Project with 3M."),
        (
            "uk",
            "Gov\\_1: місце 1 серед гравців королівства 830 у рейтингу «Officer Project».\n"
            "Gov 2: місце 2 серед гравців королівства 830 у рейтингу «Officer Project», 3M.",
        ),
    ):
        ctx = interaction(locale=locale)
        mine = registry("7", "120479318")
        await handler(kingdom=830, events=FakeEvents(shared), accounts=mine)._handle_leaderboard(ctx, shared.key)
        ctx.edit_original_response.assert_awaited_once_with(content=said)


@pytest.mark.asyncio
async def test_a_panel_that_discord_refuses_does_not_leave_a_ready_line():
    ctx = interaction()
    refusal = discord.HTTPException(SimpleNamespace(status=500, reason="Server Error"), "no")
    ctx.followup.send = AsyncMock(side_effect=refusal)
    await handler(accounts=registry("125276803"))._handle_leaderboard(ctx, None, 830)
    said = ctx.edit_original_response.call_args.kwargs
    assert said["content"] is None and said["embed"].title == "The ranking was not posted"
    ctx.delete_original_response.assert_not_awaited()


# --- one person's language, and the end of a panel --------------------------------------------


async def private_copy(view, locale):
    stranger = interaction(locale=locale)
    stranger.user.id = 2
    stranger.original_response = AsyncMock(return_value=SimpleNamespace(edit=AsyncMock()))
    assert not await view.interaction_check(stranger)
    return stranger.response.send_message.call_args.kwargs


@pytest.mark.asyncio
async def test_a_private_copy_is_in_the_language_of_whoever_pressed():
    running = event(top_200=94671, own_players_only=True)
    ctx = interaction(locale="uk")
    await handler(kingdom=830, events=FakeEvents(running))._handle_leaderboard(ctx)
    public = ctx.followup.send.call_args.kwargs
    # The channel's panel is in English, whoever opened it.
    assert public["embed"].title == "Personal Power, kingdom 830"
    assert menus(public["view"])[0] == ["Choose a ranking"]

    sent = await private_copy(public["view"], "uk")
    copy, embed = sent["view"], sent["embed"]
    assert menus(copy) == [["Оберіть рейтинг"], ["Оберіть подію"], ["Назад", "Далі", "Відкрити на сайті"]]
    assert embed.title == "Особиста сила, королівство 830"
    assert embed.footer.text == f"Місця 1–{PAGE_SIZE} з 40, оновлено"
    assert [file.description for file in sent["files"]] == [embed.title]
    notes = {option.label: option.description for option in copy.board_select.options if option.description}
    assert notes == {
        "Сила альянсу": "Рейтинг альянсів", "Сила героя": "Найсильніший герой", "Сила всіх героїв": "Усі герої разом",
    }
    assert copy.event_select.options[0].description == f"Триває, {event_days(running, 'uk')}"

    press = interaction(locale="uk")
    await choose_event(copy, press, running)
    embed = press.edit_original_response.call_args.kwargs["embed"]
    assert embed.title == "Officer Project, королівство 830" and embed.footer.text == f"Місця 1–{PAGE_SIZE} з 30"
    assert embed.description == event_note(running, 830, datetime.now(UTC), "uk")

    english = await private_copy(public["view"], "en-US")
    assert menus(english["view"]) == menus(public["view"]) and english["embed"].title == public["embed"].title


def test_the_rankings_say_only_what_their_names_do_not():
    assert {leaderboard_handler.BOARDS_BY_TYPE[key].name: note[0] for key, note in leaderboard_handler.RANKING_NOTES.items()} == {
        "Alliance Power": "Ranks alliances", "Hero Power": "The strongest hero", "Heroes' Total Power": "All heroes together",
    }


def test_the_ukrainian_note_of_an_event():
    def stamp(moment):
        return f"<t:{int(moment.timestamp())}:f>"

    now = datetime.now(UTC)
    running = event(top_200=94671)
    assert event_note(running, 830, now, "uk") == (
        f"Станом на {stamp(running.captured_at)}. Подія триває до {stamp(running.end)}.\nПотрібно очок для топ-200: 94,671."
    )
    early = event(first=-3, own_players_only=True)
    assert event_note(early, 830, now, "uk") == (
        f"Станом на {stamp(early.captured_at)}. Подія завершилася {stamp(early.end)}. "
        "Остаточні місця можуть відрізнятися.\nЛише гравці королівства 830 та їхні місця між собою."
    )
    final = event(first=-3, read=TODAY - timedelta(hours=23))
    assert event_note(final, 830, now, "uk") == f"Остаточні результати. Подія завершилася {stamp(final.end)}."
    new_year = EventBoard(1, "Any", datetime(2026, 12, 30, tzinfo=UTC), datetime(2027, 1, 3, tzinfo=UTC), None, ())
    assert event_days(new_year, "uk") == "30 груд. – 2 січ."


@pytest.mark.asyncio
async def test_an_expired_public_panel_keeps_only_the_link_and_a_private_one_its_grey_buttons():
    ctx = interaction()
    await handler(kingdom=830, events=FakeEvents(event()))._handle_leaderboard(ctx)
    view = ctx.followup.send.call_args.kwargs["view"]
    copy = (await private_copy(view, None))["view"]

    await view.on_timeout()
    assert menus(view) == [["Open on the site"]]
    view.message.edit.assert_awaited_once_with(view=view)

    await copy.on_timeout()
    assert len(menus(copy)) == 3
    assert copy.previous_button.disabled and copy.next_button.disabled and copy.board_select.disabled

    # Another kingdom has no page on the site: nothing is left under its picture.
    ctx = interaction()
    await handler(kingdom=795)._handle_leaderboard(ctx, None, 830)
    view = ctx.followup.send.call_args.kwargs["view"]
    await view.on_timeout()
    assert view.to_components() == []
