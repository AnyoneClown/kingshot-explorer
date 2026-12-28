"""Names are found the way people type them: any case, script or font, and before the last syllable is ready."""

import unicodedata
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from handlers.player_search import (
    KnownPlayer,
    as_governor_id,
    from_accounts,
    from_rankings,
    matching,
    named,
    own_accounts,
    suggest,
)
from services.leaderboard_service import BoardEntry
from services.player_registry_service import PlayerRegistryService, RosterEntry
from tests.sqlite_helpers import SqliteDb


def ranked(*names):
    return [KnownPlayer(str(200000000 + index), name, "KOR", "830") for index, name in enumerate(names)]


@pytest.mark.parametrize(
    ("typed", "name"),
    [
        ("GIXX", "gixx"),
        ("мила", "Мила"),
        ("вовк", "ВовкUA"),
        ("іван", "Козак Іван"),
        # A phone may send the letter and its accent apart, or none at all.
        (unicodedata.normalize("NFD", "Їжак"), "Їжак"),
        ("nguyen", "Nguyễn Văn"),
        ("한국전사", "한국전사"),
        (unicodedata.normalize("NFD", "한국"), "한국전사"),
        # The last syllable of a Korean name is still being typed.
        ("한국저", "한국전사"),
        ("한국ㅈ", "한국전사"),
        ("龙", "龙之心"),
        ("mila", "𝓜𝓲𝓵𝓪"),
        ("kor gixx", "gixx"),
        ("[KOR] gixx", "gixx"),
    ],
)
def test_a_name_is_found_however_it_is_typed(typed, name):
    players = ranked("Somebody", name, "Zed")
    assert [player.name for player in matching(players, typed)] == [name]


def test_names_that_begin_with_the_text_come_first_and_an_id_by_its_start():
    players = ranked("Camilla", "Mila", "Emil")
    assert [player.name for player in matching(players, "mil")] == ["Mila", "Camilla", "Emil"]
    assert [player.name for player in matching(players, "200000002")] == ["Emil"]
    assert matching(players, "00000002") == []
    # A whole name means that player, although others have it inside theirs.
    assert [player.name for player in named(ranked("Mila", "Mila II"), "mila")] == ["Mila"]
    assert len(named(ranked("Mila", "Mila II"), "mil")) == 2


def test_a_choice_names_the_player_and_the_kingdom_in_the_readers_language():
    own = from_accounts([RosterEntry("118234560", "Мила", kingdom="830"), RosterEntry("118234561")])
    others = from_rankings([BoardEntry(1, 5, "5", "gixx", "KOR", "42"), BoardEntry(2, 4, "4", "", "KOR", "43")], 830)

    english = suggest(own, others, "", None)
    assert [(choice.name, choice.value) for choice in english] == [
        ("Мила, kingdom 830", "118234560"), ("ID 118234561", "118234561"), ("[KOR] gixx, kingdom 830", "42"),
    ]  # fmt: skip
    assert suggest(own, others, "gixx", "uk")[0].name == "[KOR] gixx, королівство 830"


def test_choices_fit_discord_whatever_the_names_are():
    long = from_rankings([BoardEntry(1, 5, "5", "Довге ім'я " * 30, "KOR", "42")], 99999)
    (choice,) = suggest([], long, "", "uk")
    assert len(choice.name) <= 100 and choice.name.endswith("…, королівство 99999")
    # Two choices that look the same are told apart by the ID.
    twins = suggest([], ranked("Mila", "Mila"), "", None)
    assert [choice.name for choice in twins] == [
        "[KOR] Mila, kingdom 830, ID 200000000", "[KOR] Mila, kingdom 830, ID 200000001",
    ]
    longest = suggest([], from_rankings([BoardEntry(n, 5, "5", "М" * 200, "KOR", "9" * 14 + str(n)) for n in (1, 2)], 99999), "", "uk")
    assert all(len(choice.name) <= 100 for choice in longest) and longest[0].name != longest[1].name
    # Discord takes 25, and a name is one line without control characters.
    assert len(suggest(ranked(*"abcdefghijklmnopqrstuvwxyz"), ranked(*"abc"), "", None)) == 25
    assert suggest([], ranked("a\x00b\n c"), "", None)[0].name == "[KOR] a b c, kingdom 830"


def test_own_accounts_come_before_the_rankings_and_only_once():
    own = [KnownPlayer("200000001", "Emil", kingdom="830")]
    choices = suggest(own, ranked("Mila", "Emil", "Camilla"), "mil", None)
    assert [choice.name for choice in choices] == [
        "Emil, kingdom 830", "[KOR] Mila, kingdom 830", "[KOR] Camilla, kingdom 830",
    ]


def test_a_typed_id_is_offered_as_it_is_when_nobody_known_has_it():
    players = ranked("Mila")
    assert [(choice.name, choice.value) for choice in suggest([], players, "277 720 981", None)] == [
        ("Governor ID 277720981", "277720981")
    ]
    assert suggest([], players, "277720981", "uk")[0].name == "ID правителя 277720981"
    # A known player's ID is that player, and a few digits are no ID yet.
    assert [choice.name for choice in suggest([], players, "200000000", None)] == ["[KOR] Mila, kingdom 830"]
    assert suggest([], players, "277", None) == [] and suggest([], players, "9" * 16, None) == []


def test_only_a_plain_number_is_an_id():
    assert as_governor_id(" 277 720 981 ") == "277720981"
    assert [as_governor_id(text) for text in ("", "gixx", "277x", "²³", "-5", "1.5")] == [None] * 6


@pytest.mark.asyncio
async def test_accounts_that_could_not_be_read_are_not_the_same_as_none():
    entry = RosterEntry("1")
    assert await own_accounts(SimpleNamespace(list_owned_entries=AsyncMock(return_value=[entry])), 5, 7, None) == [entry]
    down = AsyncMock(side_effect=OSError("down"))
    assert await own_accounts(SimpleNamespace(list_owned_entries=down), 5, 7, None) is None
    nothing = AsyncMock(return_value=[])
    assert await own_accounts(SimpleNamespace(list_owned_entries=nothing, list_viewed_entries=down), 5, 7, None) is None
    assert await own_accounts(None, 5, 7, None) == []


@pytest.mark.asyncio
async def test_somebody_whose_account_was_imported_has_it_until_they_add_their_own():
    manager, member, server, other_server = 1, 2, 7, 8
    registry = PlayerRegistryService(db_manager=SqliteDb())

    async def add(user_id, guild_id, *player_ids):
        await registry.register_players(
            [{"player_id": player_id, "player_name": f"P{player_id}", "kingdom": "830"} for player_id in player_ids],
            added_by_user_id=user_id, added_in_guild_id=guild_id,
        )

    members = {member}
    guild = SimpleNamespace(get_member=lambda user_id: user_id if user_id in members else None)
    bot = SimpleNamespace(get_guild={other_server: guild}.get)

    async def own(user_id=member, guild_id=server):
        return [entry.player_id for entry in await own_accounts(registry, user_id, guild_id, bot)]

    await add(manager, server, "600000001", "600000002")
    await add(manager, other_server, "600000003")
    assert await own() == []
    # What "Add my ID" remembers when the account is on the list already.
    await registry.remember_viewer(member, ["600000001", "600000003"], keep=3)
    assert await own() == ["600000001", "600000003"]
    assert await own(manager) == ["600000001", "600000002", "600000003"]
    # An account of a server the person has left is not shown to them any more.
    members.clear()
    assert await own() == ["600000001"]

    # One they asked about can be a friend's: never beside, nor before, their own.
    await add(member, server, "600000009")
    assert await own() == ["600000009"]
