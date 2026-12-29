"""``/player`` by name, by ID and for oneself: what the option suggests and what each text opens."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from discord.ext import commands

from handlers import player_info_handler
from handlers.player_info_handler import PlayerInfoHandler
from handlers.ui import EmbedColors
from services.event_boards_service import EventEntry
from services.leaderboard_service import BoardEntry, BoardSnapshot
from services.player_registry_service import RosterEntry

MINE = [RosterEntry("118234560", "Мила", kingdom="830"), RosterEntry("218234561", "Farm", kingdom="795")]
RANKED = [
    BoardEntry(1, 5, "5", "gixx", "KOR", "300000001"),
    BoardEntry(2, 4, "4", "Fury", "WAR", "300000002"),
    BoardEntry(3, 3, "3", "Fury II", "WAR", "300000003"),
    BoardEntry(4, 2, "2", "Мила", "UKR", "118234560"),
]


class Rankings:
    """``LeaderboardService`` with what it has in memory; a request would be a mistake here."""

    def known_players(self, kingdom):
        return RANKED if kingdom == 830 else []

    async def get_board(self, board, kingdom):
        return BoardSnapshot(board=board, kingdom=kingdom)


def events(kingdom):
    return (SimpleNamespace(entries=(EventEntry(1, 5, "Fisher", "KOR", "300000009"),)),) if kingdom == 830 else ()


def handler(*, accounts=MINE, viewed=(), kingdom=830, bot=None):
    """The command over a game that knows every ID; the asked ones are in ``handler.asked``."""
    asked = []

    async def get_player_info(player_id, *, bulk=False):
        asked.append(player_id)
        return {
            "name": f"Player {player_id}", "playerId": player_id, "level": None, "kingdom": None, "power": None,
            "profilePhoto": None, "_profile": {},
        }  # fmt: skip

    failing = isinstance(accounts, Exception)
    command = PlayerInfoHandler(
        SimpleNamespace(get_player_info=get_player_info),
        bot or object(),
        SimpleNamespace(track_player_lookup=AsyncMock(return_value=None)),
        guild_configuration_service=SimpleNamespace(
            get_settings=AsyncMock(return_value=SimpleNamespace(kingdom_id=kingdom))
        ),
        leaderboard_service=Rankings(),
        event_boards_service=SimpleNamespace(kept_boards=events),
        player_registry_service=SimpleNamespace(
            list_owned_entries=AsyncMock(
                return_value=None if failing else accounts, side_effect=accounts if failing else None
            ),
            list_viewed_entries=AsyncMock(return_value=list(viewed)),
        ),
    )
    command.asked = asked
    return command


def interaction(locale=None, guild_id=5):
    return SimpleNamespace(
        locale=locale,
        user=SimpleNamespace(id=1, name="Tester", discriminator="0", display_name="Tester"),
        guild=None,
        guild_id=guild_id,
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
        edit_original_response=AsyncMock(),
        delete_original_response=AsyncMock(),
    )


async def run(command, typed, **more):
    ctx = interaction(**more)
    await command._handle_player_stats_slash(ctx, typed)
    ctx.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
    return ctx


def told(ctx):
    """The private problem, with nothing posted in the channel."""
    ctx.followup.send.assert_not_awaited()
    ctx.delete_original_response.assert_not_awaited()
    return ctx.edit_original_response.await_args.kwargs["embed"]


@pytest.mark.parametrize(
    ("typed", "opened"),
    [
        (None, "118234560"),
        ("  ", "118234560"),
        ("277720981", "277720981"),
        (" 277 720 981", "277720981"),
        ("GIXX", "300000001"),
        ("[WAR] fury", "300000002"),
        ("farm", "218234561"),
        ("Fisher", "300000009"),
        # The caller's account and the ranked player of this name are the same person.
        ("мила", "118234560"),
    ],
)
@pytest.mark.asyncio
async def test_a_card_opens_for_an_id_a_name_and_the_caller(typed, opened):
    command = handler()
    ctx = await run(command, typed)
    assert command.asked == [opened]
    assert ctx.followup.send.await_args.kwargs["embed"].title == f"Player {opened}"
    ctx.delete_original_response.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_member_whose_account_a_manager_imported_is_known_too():
    # Somebody else added it in this server, and the member asked about it with "Add my ID".
    imported = RosterEntry("300000001", "gixx", kingdom="830", added_by_user_id=2, added_in_guild_id=5)
    command = handler(accounts=[], viewed=[imported])
    await run(command, None)
    assert command.asked == ["300000001"]
    assert [choice.name for choice in await command._suggest_players(interaction(), "")][0] == "gixx, kingdom 830"


@pytest.mark.asyncio
async def test_somebody_without_an_account_is_told_how_to_get_a_card():
    command = handler(accounts=[])
    embed = told(await run(command, None))
    assert embed.title == "Which player?" and embed.color == EmbedColors.WARNING
    assert embed.description == (
        "Pick a name from the list or type a Governor ID. Once your account is added in `/gift`, `/player` alone shows you."
    )
    ukrainian = told(await run(command, None, locale="uk"))
    assert ukrainian.title == "Який гравець?"
    assert ukrainian.description == (
        "Оберіть ім'я зі списку або введіть ID правителя. "
        "Коли ваш акаунт додано в `/gift`, команда `/player` без ID покаже вас."
    )
    assert command.asked == []


@pytest.mark.asyncio
async def test_a_name_that_fits_nobody_or_several_opens_nothing():
    command = handler()
    nobody = told(await run(command, "Nobody_*"))
    assert nobody.title == "Player not found" and "**Nobody\\_\\***" in nobody.description
    assert "Type the Governor ID" in nobody.description
    assert told(await run(command, "Ніхто", locale="uk")).title == "Гравця не знайдено"

    several = told(await run(command, "fur"))
    assert several.title == "Which player?"
    assert "[WAR] Fury `300000002`, [WAR] Fury II `300000003`" in several.description
    assert "Підходять кілька гравців" in told(await run(command, "fur", locale="uk")).description
    assert command.asked == []


@pytest.mark.asyncio
async def test_accounts_that_did_not_load_are_no_reason_to_add_one():
    command = handler(accounts=OSError("down"))
    embed = told(await run(command, ""))
    assert embed.title == "Your accounts did not load" and embed.color == EmbedColors.ERROR
    # The name may well be one of those accounts.
    assert told(await run(command, "Farm", locale="uk")).title == "Ваші акаунти не завантажилися"
    # An ID and the names of the rankings need no list of accounts.
    await run(command, "277720981")
    await run(command, "gixx")
    assert command.asked == ["277720981", "300000001"]


@pytest.mark.asyncio
async def test_the_option_is_optional_and_suggests_own_accounts_then_the_kingdoms_players():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    command = handler(bot=bot)
    command.register_commands()
    slash = bot.tree.get_command("player")
    (option,) = slash.parameters
    assert (option.name, option.required, option.autocomplete) == ("governor_id", False, True)
    suggest = slash._params["governor_id"].autocomplete

    choices = await suggest(interaction(), "")
    assert [(choice.name, choice.value) for choice in choices] == [
        ("Мила, kingdom 830", "118234560"),
        ("Farm, kingdom 795", "218234561"),
        ("[KOR] gixx, kingdom 830", "300000001"),
        ("[WAR] Fury, kingdom 830", "300000002"),
        ("[WAR] Fury II, kingdom 830", "300000003"),
        ("[KOR] Fisher, kingdom 830", "300000009"),
    ]
    assert [choice.name for choice in await suggest(interaction(locale="uk"), "gix")] == ["[KOR] gixx, королівство 830"]
    # In a direct message there is no kingdom whose rankings could help.
    in_dm = await suggest(interaction(guild_id=None), "")
    assert [choice.value for choice in in_dm] == ["118234560", "218234561"]
    assert command.asked == []


@pytest.mark.asyncio
async def test_a_slow_database_does_not_keep_discord_waiting_for_suggestions(monkeypatch):
    command = handler()
    command.SUGGEST_SECONDS = 0.01

    async def slow(user_id):
        await asyncio.sleep(60)

    command._player_registry_service.list_owned_entries = slow
    assert PlayerInfoHandler.SUGGEST_SECONDS <= 2.5
    assert await command._suggest_players(interaction(), "gixx") == []
    assert [choice.value for choice in await command._suggest_players(interaction(), "277720981")] == ["277720981"]


@pytest.mark.asyncio
async def test_scout_runs_again_with_its_number_of_players_once_a_kingdom_is_set(monkeypatch):
    asked = {}

    async def no_kingdom(interaction, kingdom, settings, *, command, receipt, rerun):
        asked.update(command=command, rerun=rerun)
        return None, None

    monkeypatch.setattr(player_info_handler, "defer_for_kingdom", no_kingdom)
    command = handler()
    command._kingshot_data_service = object()
    await command._handle_scout_slash(interaction(), None, 7)
    assert asked["command"] == "scout"

    again = AsyncMock()
    monkeypatch.setattr(command, "_handle_scout_slash", again)
    submitted = interaction()
    await asked["rerun"](submitted, 830)
    again.assert_awaited_once_with(submitted, 830, 7)
