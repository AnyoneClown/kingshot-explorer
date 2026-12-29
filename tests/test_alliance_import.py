"""Importing an alliance's members into the gift-code list: what is read, how long the import
waits for Governor IDs, and what the manager is told. The answers have the live API's shapes."""

import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest

from handlers.gift_alliances import (
    IMPORT_DONE,
    IMPORT_FETCH_FAILED,
    IMPORT_NO_MEMBERS,
    IMPORT_NOT_CONFIGURED,
    IMPORT_WRONG_ALLIANCE,
    import_progress,
    read_roster,
)
from handlers.gift_code_handler import GiftCodeHandler
from services.alliances import alliance_label
from services.jeabslist_service import JeabslistService
from services.player_registry_service import RegistrationOutcome

AID, KINGDOM = "83900009", 830
UNLINKED = {"id": "", "name": "", "power": 0, "town_hall_level": 0, "rank": 1}


def member(player_id, name, town_center=30, **more):
    return {"id": player_id, "name": name, "power": 185000000, "town_hall_level": town_center, "rank": 3, **more}


def alliance(*members, **changed):
    """``GET /alliances/{aid}?kid=``: ``level``, ``member_max`` and ``leader`` are never filled in."""
    return {
        "id": int(AID), "abbr": "FKA", "name": "FateKillsAll", "kingdom": KINGDOM, "level": 0,
        "power": 22019735100, "kills": 0, "member_count": len(members), "member_max": 0, "leader": "",
        "members": list(members), "updated_at": "2026-12-23T20:07:32Z", **changed,
    }


def failure(error_code, status_code=None):
    return {"success": False, "status_code": status_code, "error_code": error_code, "error_message": "in its own words"}


NOT_FOUND = failure("NOT_FOUND", 404)
NEVER_READ = alliance(updated_at="0001-01-01T00:00:00Z")


class GameData:
    """Gives its answers in turn, the last one again and again."""

    configured = True

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    async def get_alliance(self, aid, kid=None):
        self.calls.append((aid, kid))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return answer if "success" in answer else {"success": True, "status_code": 200, "data": answer}


class FakeResponse:
    def __init__(self):
        self.deferred = None

    async def defer(self, *, thinking=False, ephemeral=False):
        self.deferred = (thinking, ephemeral)


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append({"content": content, **kwargs})


class FakeInteraction:
    def __init__(self):
        self.guild_id = 999
        self.user = SimpleNamespace(id=111, name="tester", discriminator="0", display_name="Tester")
        self.response = FakeResponse()
        self.followup = FakeFollowup()
        # The private reply: progress lines, then the result or the refusal.
        self.edits = []
        self.shown_embed = None

    async def edit_original_response(self, **kwargs):
        self.edits.append(kwargs)
        if "embed" in kwargs:
            self.shown_embed = kwargs["embed"]


class FakeRegistry:
    """The gift-code list: ``listed`` are the accounts on it, by Governor ID."""

    def __init__(self, **listed):
        self.listed = {player_id.lstrip("p"): account for player_id, account in listed.items()}
        self.batches = []

    @property
    def rows(self):
        return [row for batch in self.batches for row in batch]

    async def register_players(self, profiles, **kwargs):
        # An import has no personal cap; the accounts belong to the server it ran in,
        # whose limit the registry applies.
        assert kwargs == {"added_by_user_id": 111, "added_in_guild_id": 999, "enable_existing": True}
        self.batches.append(profiles)
        outcome = RegistrationOutcome()
        for profile in profiles:
            player_id = profile["player_id"]
            account = self.listed.get(player_id)
            if account is None:
                outcome.added.append(player_id)
                continue
            outcome.already_registered.append(player_id)
            if account.get("here", True):
                outcome.already_here.append(player_id)
            if not account.get("enabled", True):
                outcome.reenabled.append(player_id)
        return outcome


async def nothing(*args, **kwargs):
    return {"success": True, "data": []}


def build_handler(game, registry=None):
    handler = GiftCodeHandler(
        gift_code_service=SimpleNamespace(get_available_gift_codes=nothing),
        player_info_service=SimpleNamespace(),
        bot=SimpleNamespace(),
        config=SimpleNamespace(),
        interaction_tracking_service=SimpleNamespace(track_user=nothing),
        player_registry_service=registry or FakeRegistry(),
        kingshot_data_service=game,
    )
    handler.ALLIANCE_IDS_RETRY_SECONDS = 0.01
    handler.ALLIANCE_IDS_WAIT_SECONDS = 2.0
    return handler


def bring(handler, **more):
    return asyncio.run(handler.import_alliance(AID, KINGDOM, user_id=111, guild_id=999, **more))


def command(handler):
    interaction = FakeInteraction()
    asyncio.run(handler._handle_add_alliance_slash(interaction, aid=AID, kid=KINGDOM))
    return interaction


def fields(interaction):
    return [(field.name, field.value) for field in interaction.shown_embed.fields]


# --- the member list ----------------------------------------------------------------------


def test_a_members_id_is_the_governor_id_and_the_town_center_is_not_the_players_level():
    roster = read_roster(
        [
            member("117248174", "어신짱", 70, level=1, uid=28584855),
            member("125276803", " ", 0),
            member("117248174", "Twice"),
            UNLINKED,
            {**UNLINKED, "id": "0"},
            {**UNLINKED, "id": None},
            "not a member",
        ],
        KINGDOM,
    )

    # No uid in what is stored: an account that already has one keeps it.
    assert roster.profiles == [
        {"player_id": "117248174", "player_name": "어신짱", "kingdom": "830", "castle_level": "70"},
        # 0 is "not collected": a level that is stored stays.
        {"player_id": "125276803", "player_name": None, "kingdom": "830", "castle_level": None},
    ]
    assert roster.names == {"117248174": "어신짱", "125276803": None}
    assert roster.unlinked == 3


def test_an_alliance_with_all_its_governor_ids_is_one_request():
    game = GameData(alliance(member("123456789", "Governor"), member("987654321", "Other", 29)))
    registry = FakeRegistry()
    interaction = command(build_handler(game, registry))

    assert game.calls == [(AID, KINGDOM)]
    assert [(row["player_id"], row["castle_level"]) for row in registry.rows] == [("123456789", "30"), ("987654321", "29")]
    embed = interaction.shown_embed
    # Who was added is in the server's table, one tap away, not in a wall of IDs.
    assert embed.title == "Added 2 accounts" and embed.fields == []
    assert embed.description == "**FateKillsAll**, kingdom 830."
    (link,) = interaction.edits[-1]["view"].children
    assert link.url.endswith("/s/999/players")
    # The private reply showed each step before the result, and the result carries no counters.
    assert interaction.response.deferred == (True, True)
    assert [edit["content"] for edit in interaction.edits if edit.get("content")] == [
        "Reading the alliance's member list…", "Saving the accounts…",
    ]
    assert interaction.edits[-1]["content"] is None and embed.footer.text is None
    # Only one public line, without names or IDs.
    (note,) = interaction.followup.messages
    assert note["content"] == (
        "The bot now redeems every new gift code for **2 players of FateKillsAll**. "
        "The rewards come to the in-game mail."
    )
    assert "ephemeral" not in note and "123456789" not in note["content"]


# --- an alliance that was never read ------------------------------------------------------


def test_an_import_waits_until_the_governor_ids_have_arrived():
    first, second, third = member("1001", "One"), member("1002", "Two"), member("1003", "Three")
    game = GameData(
        alliance(UNLINKED, UNLINKED, UNLINKED),
        alliance(first, UNLINKED, UNLINKED),
        # Nothing new, and a read that fails: neither ends the wait or loses what was read.
        alliance(first, UNLINKED, UNLINKED),
        failure("NETWORK_ERROR"),
        alliance(first, second, third),
    )
    registry, steps = FakeRegistry(), []

    async def progress(*step):
        steps.append(step)

    done = bring(build_handler(game, registry), progress=progress)

    assert done.status == IMPORT_DONE and done.roster.unlinked == 0
    # Each is saved as soon as the ID is there, and only once: a restart loses only the rest.
    assert [[row["player_id"] for row in batch] for batch in registry.batches] == [["1001"], ["1002", "1003"]]
    assert done.outcome.added == ["1001", "1002", "1003"] and done.outcome.already_registered == []
    assert len(game.calls) == 5
    assert steps == [
        ("roster", 0, 0), ("ids", 0, 3), ("ids", 1, 3), ("ids", 1, 3), ("ids", 1, 3), ("saving", 3, 3),
    ]


def test_members_saved_during_the_wait_keep_their_names_and_get_their_codes():
    game = GameData(alliance(member("1001", "One"), UNLINKED), alliance(member("1002", "Two")))
    handler, caught_up = build_handler(game), []

    async def catch_up():
        caught_up.append(len(handler._player_registry_service.rows))
        return 1

    handler._catch_up_new_accounts = catch_up
    done = bring(handler)

    # One left the alliance between the two readings, but is on the list.
    assert done.outcome.added == ["1001", "1002"] and done.roster.names == {"1001": "One", "1002": "Two"}
    assert caught_up == [1, 2] and done.catching_up


def test_when_the_time_is_up_those_with_an_id_are_imported_and_the_rest_are_counted():
    game = GameData(alliance(member("1001", "One"), UNLINKED, UNLINKED))
    handler = build_handler(game)
    handler.ALLIANCE_IDS_WAIT_SECONDS = 0.05

    interaction = command(handler)

    assert 1 < len(game.calls) <= 6
    assert interaction.shown_embed.title == "Added 1 account"
    assert fields(interaction) == [("No Governor ID yet: 2", "Import the alliance again in a few minutes to add them.")]


def test_an_alliance_without_any_governor_id_is_not_called_a_success():
    registry = FakeRegistry()
    handler = build_handler(GameData(alliance(UNLINKED, UNLINKED)), registry)
    handler.ALLIANCE_IDS_WAIT_SECONDS = 0.0

    interaction = command(handler)

    assert registry.batches == [] and interaction.followup.messages == []
    assert interaction.shown_embed.title == "No Governor IDs yet"
    assert "not known yet" in interaction.shown_embed.description
    assert [name for name, _ in fields(interaction)] == ["No Governor ID yet: 2"]


def test_the_wait_fits_into_the_sites_job_and_discords_private_reply():
    wait, pause = GiftCodeHandler.ALLIANCE_IDS_WAIT_SECONDS, GiftCodeHandler.ALLIANCE_IDS_RETRY_SECONDS
    # Ten minutes for the job (handlers/site_jobs.py), with room for slow answers at both ends.
    assert (wait, pause) == (300.0, 20.0) and wait + 2 * 100 < 600


# --- what cannot be imported --------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (NEVER_READ, IMPORT_NO_MEMBERS),
        (NOT_FOUND, IMPORT_NO_MEMBERS),
        (failure("AUTH_ERROR", 401), IMPORT_FETCH_FAILED),
        (failure("PREMIUM_REQUIRED", 402), IMPORT_FETCH_FAILED),
        (failure("DAILY_LIMIT", 429), IMPORT_FETCH_FAILED),
        (failure("NETWORK_ERROR"), IMPORT_FETCH_FAILED),
        (alliance(member("1001", "One"), id=83900010), IMPORT_WRONG_ALLIANCE),
        (alliance(member("1001", "One"), kingdom=831), IMPORT_WRONG_ALLIANCE),
        # The kingdom that was not collected is not another kingdom.
        (alliance(member("1001", "One"), kingdom=0), IMPORT_DONE),
    ],
)
def test_nobody_is_added_from_an_answer_that_is_not_this_alliances_member_list(answer, status):
    registry = FakeRegistry()
    game = GameData(answer)

    done = bring(build_handler(game, registry))

    assert done.status == status and len(game.calls) == 1
    assert bool(registry.batches) == (status == IMPORT_DONE)


def test_the_manager_is_told_why_nobody_was_added():
    def told(answer):
        embed = command(build_handler(GameData(answer))).shown_embed
        return embed.title, embed.description

    title, text = told(NEVER_READ)
    assert title == "No members found" and "no member list of this alliance yet" in text and "few minutes" in text
    title, text = told(failure("GATEWAY_ERROR", 503))
    assert (title, text) == ("Could not load the alliance", "Try again in a minute.")
    assert "a different alliance" in told(alliance(member("1001", "One"), id=83900010))[1]


def test_without_a_token_the_import_is_off_and_asks_nothing():
    game = GameData(alliance(member("1001", "One")))
    game.configured = False
    handler = build_handler(game)

    assert bring(handler).status == IMPORT_NOT_CONFIGURED
    assert command(handler).shown_embed.title == "The alliance list is not available"
    assert game.calls == []


# --- accounts that are listed already -----------------------------------------------------


def test_accounts_on_this_servers_list_are_counted_and_switched_on_again():
    members = [member("123456789", "Governor"), member("987654321", "New")]

    interaction = command(build_handler(GameData(alliance(*members)), FakeRegistry(p123456789={})))
    assert interaction.shown_embed.title == "Added 1 account"
    assert fields(interaction) == [("Already added in this server: 1", "Nothing changed for them.")]

    interaction = command(build_handler(GameData(alliance(members[0])), FakeRegistry(p123456789={"enabled": False})))
    assert interaction.shown_embed.title == "Nobody new to add"
    assert fields(interaction) == [("Already added in this server: 1", "Codes are switched on again for 1 of them.")]


def test_no_more_is_said_of_an_account_on_another_servers_list():
    registry = FakeRegistry(p123456789={"here": False, "enabled": False})

    interaction = command(build_handler(GameData(alliance(member("123456789", "Governor"))), registry))

    ((name, value),) = fields(interaction)
    # Whether its codes are on is not this server's to know, so the text does not claim that they are.
    assert name == "Already added somewhere else: 1"
    assert value == "They get gift codes if they are switched on there."
    assert "123456789" not in value and "Governor" not in value


# --- names and progress -------------------------------------------------------------------


def test_an_alliance_the_list_had_no_name_for_is_named_by_its_own_answer():
    named = bring(build_handler(GameData(alliance(member("1", "One"), abbr="pHu", name="BRASILACIMA"))), alliance_label="Alliance 5")
    assert (named.tag, named.name) == ("pHu", "BRASILACIMA")

    nameless = bring(build_handler(GameData(alliance(member("1", "One"), abbr="", name=""))), alliance_label="FKA")
    assert (nameless.tag, nameless.name) == (None, "FKA")


def test_import_progress_shows_new_steps_and_throttles_counts():
    interaction = FakeInteraction()
    progress = import_progress(interaction, every=3600)

    async def run():
        await progress("roster")
        await progress("ids", 1, 50)
        await progress("ids", 2, 50)
        await progress("saving", 50, 50)

    asyncio.run(run())
    assert [edit["content"] for edit in interaction.edits] == [
        "Reading the alliance's member list…",
        "Waiting for the members' Governor IDs: 1 of 50 so far. This can take five minutes…",
        "Saving the accounts…",
    ]


def test_the_import_reads_the_live_member_list_and_never_only_the_stored_one():
    requests = []

    def answer(request):
        requests.append(request)
        return httpx.Response(200, json=alliance(member("123456789", "Governor")))

    async def run():
        service = JeabslistService(api_token="t", transport=httpx.MockTransport(answer))
        try:
            return await build_handler(service).import_alliance(AID, KINGDOM, user_id=111, guild_id=999)
        finally:
            await service.close()

    started = time.monotonic()
    done = asyncio.run(run())

    assert done.outcome.added == ["123456789"] and time.monotonic() - started < 5
    (request,) = requests
    # The stored copy of an alliance that was never read is a 404: it would look like no alliance.
    assert request.url.path == "/api/v1/alliances/83900009" and dict(request.url.params) == {"kid": "830"}


@pytest.mark.parametrize(
    ("tag", "name", "label"),
    [
        ("KOR", "Serendipity", "[KOR] Serendipity"),
        ("kor", None, "[kor]"),
        (None, "Serendipity", "Serendipity"),
        (None, None, "Alliance 83900004"),
        ("", "", "Alliance 83900004"),
    ],
)
def test_an_alliance_is_shown_by_what_is_known_of_it(tag, name, label):
    assert alliance_label(tag, name, 83900004) == label
