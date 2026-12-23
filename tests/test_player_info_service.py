import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from handlers.player_info_handler import PlayerInfoHandler
from services.player_enrollment_service import LOOKUPS_SECONDS, add_players_by_id
from services.player_info_service import PlayerInfoService, PlayerLookupUnavailable
from services.player_registry_service import RegistrationOutcome

PHOTO = "https://jeabslist.com/avatars/10a7bd51e48d3513e4767fc2fe964af5.png"


def profile(**changes):
    """A profile as ``/players/{id}`` answers it for a player whose heroes are not stored."""
    values = {
        "id": "277720981", "name": "Moonberry", "avatar_url": PHOTO, "frame_id": 0, "frame_url": "", "decorations": [],
        "decorations_fetched_at": None, "kingdom": 7, "town_hall_level": 55, "power": 940162, "level": 1, "vip": 0,
        "kills": 0, "mystic_trial_score": 0, "transfer_score": 0,
        "alliance": {"id": 1600001, "abbr": "AQM", "name": "Aquarium"}, "active": True,
        "updated_at": "2026-12-22T23:16:59Z",
    }  # fmt: skip
    return {**values, **changes}


def answer(data):
    return {"success": True, "status_code": 200, "data": data}


NOT_FOUND = {"success": False, "status_code": 404, "error_code": "NOT_FOUND", "error_message": "not_found"}


class FakeDataService:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def get_player(self, player_id, *, bulk=False):
        self.calls.append(player_id)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def look_up(result, player_id="277720981"):
    return asyncio.run(PlayerInfoService(FakeDataService(result)).get_player_info(player_id))


def test_a_player_is_looked_up_by_governor_id_and_described_in_the_bots_own_names():
    data = FakeDataService(answer(profile()))

    player = asyncio.run(PlayerInfoService(data).get_player_info(" 277720981 "))

    assert data.calls == ["277720981"]
    assert player == {
        "name": "Moonberry",
        "playerId": "277720981",
        # The API sends no internal uid with a profile, and the lookup does not need one.
        "playerUid": None,
        # The Town Center level; the API's own ``level`` is 1 for everyone.
        "level": 55,
        "kingdom": 7,
        "power": 940162,
        "allianceTag": "AQM",
        "profilePhoto": PHOTO,
        "_profile": profile(),
    }


def test_what_was_not_collected_yet_is_unknown_and_not_zero():
    player = look_up(
        answer(profile(name="", kingdom=0, town_hall_level=0, power=0, alliance={"id": 5, "abbr": "", "name": ""}, avatar_url=""))
    )

    assert player["playerId"] == "277720981"
    assert {key: player[key] for key in ("name", "kingdom", "level", "power", "allianceTag", "profilePhoto")} == dict.fromkeys(
        ("name", "kingdom", "level", "power", "allianceTag", "profilePhoto")
    )
    assert look_up(answer(profile(alliance=None)))["allianceTag"] is None


def test_only_a_404_means_that_there_is_no_such_player():
    assert look_up(NOT_FOUND, "1") is None


@pytest.mark.parametrize(
    "result",
    [
        {"success": False, "status_code": None, "error_code": "NETWORK_ERROR", "error_message": "down"},
        {"success": False, "status_code": None, "error_code": "MISSING_API_KEY", "error_message": "no token"},
        {"success": False, "status_code": 401, "error_code": "AUTH_ERROR", "error_message": "bad token"},
        {"success": False, "status_code": 402, "error_code": "PREMIUM_REQUIRED", "error_message": "premium_required"},
        {"success": False, "status_code": 429, "error_code": "DAILY_LIMIT", "error_message": "used up"},
        {"success": False, "status_code": 503, "error_code": "GATEWAY_ERROR", "error_message": "busy"},
        {"success": False, "status_code": 200, "error_code": "BAD_ANSWER", "error_message": "not JSON"},
        answer(None),
        answer([]),
        answer({"name": "Nobody"}),
        RuntimeError("boom"),
    ],
)
def test_a_lookup_that_could_not_be_answered_is_never_taken_for_an_unknown_player(result):
    with pytest.raises(PlayerLookupUnavailable):
        look_up(result)


def test_get_player_info_rejects_non_numeric_ids_without_calling_api():
    data = FakeDataService(answer(profile()))

    assert asyncio.run(PlayerInfoService(data).get_player_info("abc")) is None
    assert data.calls == []


def test_get_player_info_without_data_service_is_unavailable():
    with pytest.raises(PlayerLookupUnavailable):
        asyncio.run(PlayerInfoService().get_player_info("123"))


def _player_command(result):
    """The /player command over one answer of the API: the handler, an interaction, the fakes."""
    api = FakeDataService(result)
    tracking = SimpleNamespace(track_player_lookup=AsyncMock(return_value=None))
    handler = PlayerInfoHandler(
        player_info_service=PlayerInfoService(api), bot=object(),
        interaction_tracking_service=tracking, kingshot_data_service=api,
    )
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=111, name="tester", discriminator="0", display_name="Tester"),
        guild=None, response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()),
        edit_original_response=AsyncMock(), delete_original_response=AsyncMock(),
    )
    return handler, interaction, api, tracking


@pytest.mark.asyncio
async def test_a_player_card_needs_one_request_and_records_the_lookup_by_governor_id():
    handler, interaction, api, tracking = _player_command(answer(profile(kills=41299084, mystic_trial_score=1810)))

    await handler._handle_player_stats_slash(interaction, "277720981")

    # Heroes that are not in the profile are not stored: they are not asked for a second time.
    assert api.calls == ["277720981"]
    embed = interaction.followup.send.await_args.kwargs["embed"]
    assert embed.title == "Moonberry" and embed.thumbnail.url == PHOTO
    assert embed.description.split("\n") == [
        "[AQM] Aquarium · Kingdom 7",
        "Power **940,162** · Kills 41,299,084",
        "Town Center TG5",
        "Mystic Trial 1,810 stages",
        "Governor ID `277720981`",
        "The heroes of this player have not been collected yet.",
    ]
    recorded = tracking.track_player_lookup.await_args.kwargs
    assert recorded["success"] is True and recorded["player_id"] == "277720981"
    assert (recorded["player_name"], recorded["kingdom"], recorded["castle_level"]) == ("Moonberry", "7", "55")
    assert recorded["avatar_url"] == PHOTO and "player_uid" not in recorded


@pytest.mark.asyncio
async def test_numbers_that_are_not_known_are_not_written_over_the_stored_ones():
    handler, interaction, _, tracking = _player_command(answer(profile(name="", kingdom=0, town_hall_level=0, avatar_url="")))

    await handler._handle_player_stats_slash(interaction, "277720981")

    recorded = tracking.track_player_lookup.await_args.kwargs
    assert [recorded[key] for key in ("player_name", "kingdom", "castle_level", "avatar_url")] == [None] * 4


@pytest.mark.asyncio
@pytest.mark.parametrize("result, title, recorded", [
    (NOT_FOUND, "Player not found", True),
    ({"success": False, "status_code": 503, "error_code": "GATEWAY_ERROR", "error_message": "busy"},
     "Player lookup unavailable", False),
    ({"success": False, "status_code": 401, "error_code": "AUTH_ERROR", "error_message": "bad token"},
     "Player lookup unavailable", False),
])
async def test_a_failed_lookup_is_said_privately_and_only_an_unknown_player_is_recorded(result, title, recorded):
    handler, interaction, api, tracking = _player_command(result)

    # The number may be somebody's internal uid: it is asked for once, as a Governor ID.
    await handler._handle_player_stats_slash(interaction, "100404437")

    assert api.calls == ["100404437"]
    interaction.followup.send.assert_not_awaited()
    assert interaction.edit_original_response.await_args.kwargs["embed"].title == title
    if recorded:
        assert tracking.track_player_lookup.await_args.kwargs["success"] is False
    else:
        tracking.track_player_lookup.assert_not_awaited()


@pytest.mark.asyncio
async def test_one_player_that_cannot_be_read_leaves_the_rest_alone_and_a_whole_group_stops_the_list():
    asked, broken = [], {"2"}

    async def lookup(player_id, *, bulk):
        assert bulk  # More than four take the slower line.
        asked.append(player_id)
        if player_id in broken:
            raise PlayerLookupUnavailable("busy")
        if player_id == "3":
            return None
        return {"playerId": player_id, "playerUid": None, "name": f"Gov {player_id}", "kingdom": 830, "level": 30}

    registry = SimpleNamespace(
        get_entries=AsyncMock(return_value={}),
        count_owned=AsyncMock(return_value=0),
        server_room=AsyncMock(return_value=None),
        register_players=AsyncMock(side_effect=lambda profiles, **_: RegistrationOutcome(
            added=[profile["player_id"] for profile in profiles]
        )),
    )

    async def add():
        asked.clear()
        return await add_players_by_id(
            "1 2 3 4 5 6", registry=registry, player_info_service=SimpleNamespace(get_player_info=lookup),
            user_id=1, guild_id=2, is_manager=True, max_self_registered=0,
        )

    result = await add()
    assert asked == ["1", "2", "3", "4", "5", "6"]
    assert result.added == ["1", "4", "5", "6"] and result.not_found == ["3"] and result.unchecked == ["2"]

    broken.update("1234")
    result = await add()
    assert asked == ["1", "2", "3", "4"]
    assert result.added == [] and result.unchecked == ["1", "2", "3", "4", "5", "6"]


@pytest.mark.asyncio
async def test_a_list_that_takes_too_long_keeps_what_was_looked_up(monkeypatch):
    """Lists of several people share one slow line, and the site's job has an end."""
    now = [0.0]

    async def lookup(player_id, *, bulk):
        now[0] += 60.0
        return {"playerId": player_id, "playerUid": None, "name": None, "kingdom": 830, "level": 30}

    monkeypatch.setattr("services.player_enrollment_service.time", SimpleNamespace(monotonic=lambda: now[0]))
    registry = SimpleNamespace(
        get_entries=AsyncMock(return_value={}), count_owned=AsyncMock(return_value=0), server_room=AsyncMock(return_value=None),
        register_players=AsyncMock(side_effect=lambda profiles, **_: RegistrationOutcome(
            added=[profile["player_id"] for profile in profiles]
        )),
    )
    result = await add_players_by_id(
        " ".join(str(number) for number in range(1, 21)), registry=registry,
        player_info_service=SimpleNamespace(get_player_info=lookup), user_id=1, guild_id=2, is_manager=True, max_self_registered=0,
    )
    assert LOOKUPS_SECONDS == 420 and len(result.added) == 8 and len(result.unchecked) == 12


def test_numbers_pasted_together_are_no_governor_id_and_cost_no_request():
    data = FakeDataService(answer(profile()))
    assert asyncio.run(PlayerInfoService(data).get_player_info("277720981277720982277720983")) is None
    assert data.calls == []
