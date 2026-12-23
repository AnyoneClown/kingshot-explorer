import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from handlers.player_info_handler import PlayerInfoHandler
from services.player_enrollment_service import add_players_by_id
from services.player_info_service import (
    EmptyPlayerProfile,
    PlayerInfoService,
    PlayerInfoUnavailableError,
    PlayerLookupUnavailable,
)
from services.player_registry_service import RegistrationOutcome


class FakeDataService:
    def __init__(self, result):
        self.result = result
        self.calls = []

    async def get_player_by_fid(self, fid):
        self.calls.append(fid)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_get_player_info_uses_data_api_by_fid_and_normalizes_profile():
    data = FakeDataService(
        {
            "success": True,
            "status_code": 200,
            "data": {
                "uid": 85826384,
                "fid": 277720981,
                "name": "Moonberry",
                "kid": 7,
                "stove_lv": 30,
                "power": 940162,
                "alliance": {"aid": 1, "abbr": "AQM", "name": "Aquarium"},
            },
        }
    )

    player = asyncio.run(PlayerInfoService(data).get_player_info(" 277720981 "))

    assert data.calls == ["277720981"]
    profile = player.pop("_profile")
    assert profile["uid"] == 85826384
    assert player == {
        "name": "Moonberry",
        "playerId": "277720981",
        "playerUid": "85826384",
        "level": 30,
        "kingdom": 7,
        "power": 940162,
        "allianceTag": "AQM",
        "profilePhoto": None,
    }


def test_get_player_info_returns_none_for_unknown_players():
    data = FakeDataService({"success": True, "status_code": 200, "data": {"fid": 1, "error": "fid not found"}})

    assert asyncio.run(PlayerInfoService(data).get_player_info("1")) is None


def test_get_player_info_treats_incomplete_profiles_as_unavailable():
    data = FakeDataService({"success": True, "status_code": 200, "data": {"uid": None, "name": None, "kid": None}})

    with pytest.raises(PlayerLookupUnavailable):
        asyncio.run(PlayerInfoService(data).get_player_info("1"))


def test_get_player_info_rejects_non_numeric_ids_without_calling_api():
    data = FakeDataService({"success": True, "data": {}})

    assert asyncio.run(PlayerInfoService(data).get_player_info("abc")) is None
    assert data.calls == []


@pytest.mark.parametrize(
    "result",
    [
        {"success": False, "status_code": None, "error_code": "NETWORK_ERROR", "error_message": "down"},
        {"success": False, "status_code": 401, "error_code": "AUTH_ERROR", "error_message": "bad key"},
        RuntimeError("boom"),
    ],
)
def test_get_player_info_raises_when_lookup_is_unavailable(result):
    with pytest.raises(PlayerLookupUnavailable):
        asyncio.run(PlayerInfoService(FakeDataService(result)).get_player_info("123"))


def test_get_player_info_without_data_service_is_unavailable():
    with pytest.raises(PlayerLookupUnavailable):
        asyncio.run(PlayerInfoService().get_player_info("123"))


@pytest.mark.asyncio
async def test_player_info_uses_modern_governor_profile():
    profile = {
        "uid": 30679898,
        "fid": 123949113,
        "name": "Governor",
        "kid": 830,
        "stove_lv": 30,
        "power": 123456789,
    }
    api = SimpleNamespace(get_player_by_fid=AsyncMock(return_value={"success": True, "data": profile}))
    service = PlayerInfoService(api)

    player = await service.get_player_info("123949113")

    assert player == {
        "name": "Governor",
        "playerId": "123949113",
        "playerUid": "30679898",
        "level": 30,
        "kingdom": 830,
        "power": 123456789,
        "allianceTag": None,
        "profilePhoto": None,
        "_profile": profile,
    }
    api.get_player_by_fid.assert_awaited_once_with("123949113")


@pytest.mark.asyncio
async def test_unknown_governor_is_distinct_from_api_failure():
    api = SimpleNamespace(get_player_by_fid=AsyncMock(return_value={
        "success": True, "data": {"fid": 123949113, "error": "fid not found"},
    }))
    assert await PlayerInfoService(api).get_player_info("123949113") is None

    api.get_player_by_fid.return_value = {"success": False, "error_message": "gateway unavailable"}
    with pytest.raises(PlayerInfoUnavailableError):
        await PlayerInfoService(api).get_player_info("123949113")


@pytest.mark.asyncio
async def test_stats_renders_modern_profile_without_second_profile_request():
    profile = {
        "uid": 30679898,
        "fid": 123949113,
        "name": "Governor",
        "kid": 830,
        "stove_lv": 30,
        "power": 123456789,
        "alliance": {"aid": 83900004, "abbr": None, "name": None},
    }
    api = SimpleNamespace(
        get_player_by_fid=AsyncMock(return_value={"success": True, "data": profile}),
        get_player=AsyncMock(),
        search_leaderboard=AsyncMock(return_value={"success": False}),
        get_arena=AsyncMock(return_value={"success": False}),
    )
    sent = []

    async def send(**kwargs):
        sent.append(kwargs)

    handler = PlayerInfoHandler(
        player_info_service=PlayerInfoService(api),
        bot=object(),
        interaction_tracking_service=SimpleNamespace(track_player_lookup=AsyncMock()),
        kingshot_data_service=api,
    )
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=111, name="tester", discriminator="0", display_name="Tester"),
        guild=None,
        response=SimpleNamespace(defer=AsyncMock()),
        followup=SimpleNamespace(send=send),
        edit_original_response=AsyncMock(),
        delete_original_response=AsyncMock(),
    )

    await handler._handle_player_stats_slash(interaction, "123949113")

    assert len(sent) == 1
    embed = sent[0]["embed"]
    assert embed.title == "Governor"
    assert embed.description.split("\n") == [
        "Kingdom 830",
        "Power **123,456,789**",
        "Town Center 30",
        "Governor ID `123949113`",
        "",
        "Mystic Trial and Arena heroes could not be loaded. Try again in a few minutes.",
    ]
    api.get_player_by_fid.assert_awaited_once_with("123949113")
    api.get_player.assert_not_awaited()


@pytest.mark.asyncio
async def test_stats_accepts_uid_and_tracks_canonical_governor_id():
    profile = {
        "uid": 100404437,
        "fid": 402436144,
        "name": "Chikawa",
        "kid": 830,
        "stove_lv": 30,
        "power": 123456789,
    }
    api = SimpleNamespace(
        get_player_by_fid=AsyncMock(return_value={
            "success": True, "data": {"fid": 100404437, "error": "fid not found"},
        }),
        get_player=AsyncMock(return_value={"success": True, "data": profile}),
        search_leaderboard=AsyncMock(return_value={"success": False}),
        get_arena=AsyncMock(return_value={"success": False}),
    )
    tracking = SimpleNamespace(track_player_lookup=AsyncMock(), sync_player_metadata=AsyncMock())
    send = AsyncMock()
    handler = PlayerInfoHandler(
        player_info_service=PlayerInfoService(api), bot=object(),
        interaction_tracking_service=tracking, kingshot_data_service=api,
    )
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=111, name="tester", discriminator="0", display_name="Tester"),
        guild=None, response=SimpleNamespace(defer=AsyncMock()),
        followup=SimpleNamespace(send=send),
        edit_original_response=AsyncMock(), delete_original_response=AsyncMock(),
    )

    await handler._handle_player_stats_slash(interaction, "100404437")

    send.assert_awaited_once()
    embed = send.await_args.kwargs["embed"]
    assert embed.title == "Chikawa"
    assert "Governor ID `402436144`" in embed.description
    api.get_player_by_fid.assert_awaited_once_with("100404437")
    api.get_player.assert_awaited_once_with("100404437")
    api.search_leaderboard.assert_awaited_once_with(20, "100404437", "830")
    api.get_arena.assert_awaited_once_with("100404437")
    assert tracking.track_player_lookup.await_args.kwargs["player_id"] == "402436144"
    assert tracking.track_player_lookup.await_args.kwargs["player_uid"] == "100404437"
    assert tracking.track_player_lookup.await_args.kwargs["success"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("uid_result, expected_title, tracks_failure", [
    ({"success": True, "data": {"uid": 999999999999, "fid": None, "name": None}},
     "Player not found", True),
    ({"success": True, "data": {"error": "uid not found"}}, "Player not found", True),
    ({"success": False, "error_message": "gateway unavailable"},
     "Player lookup unavailable", False),
    ({"success": True, "data": None}, "Player lookup unavailable", False),
])
async def test_stats_distinguishes_unknown_uids_from_uid_lookup_failures(
    uid_result, expected_title, tracks_failure,
):
    api = SimpleNamespace(
        get_player_by_fid=AsyncMock(return_value={
            "success": True, "data": {"error": "fid not found"},
        }),
        get_player=AsyncMock(return_value=uid_result),
    )
    tracking = SimpleNamespace(track_player_lookup=AsyncMock())
    send = AsyncMock()
    handler = PlayerInfoHandler(
        player_info_service=PlayerInfoService(api), bot=object(),
        interaction_tracking_service=tracking, kingshot_data_service=api,
    )
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=111, name="tester", discriminator="0", display_name="Tester"),
        guild=None, response=SimpleNamespace(defer=AsyncMock()),
        followup=SimpleNamespace(send=send),
        edit_original_response=AsyncMock(), delete_original_response=AsyncMock(),
    )

    await handler._handle_player_stats_slash(interaction, "999999999999")

    # A failed lookup is said privately, in place of the private receipt.
    send.assert_not_awaited()
    assert interaction.edit_original_response.await_args.kwargs["embed"].title == expected_title
    if tracks_failure:
        assert tracking.track_player_lookup.await_args.kwargs["success"] is False
    else:
        tracking.track_player_lookup.assert_not_awaited()


@pytest.mark.asyncio
async def test_stats_reports_gateway_failure_without_calling_player_not_found():
    api = SimpleNamespace(get_player_by_fid=AsyncMock(return_value={
        "success": False, "error_message": "gateway unavailable",
    }))
    tracking = SimpleNamespace(track_player_lookup=AsyncMock())
    send = AsyncMock()
    handler = PlayerInfoHandler(
        player_info_service=PlayerInfoService(api),
        bot=object(),
        interaction_tracking_service=tracking,
        kingshot_data_service=api,
    )
    interaction = SimpleNamespace(
        user=SimpleNamespace(id=111, name="tester", discriminator="0", display_name="Tester"),
        guild=None,
        response=SimpleNamespace(defer=AsyncMock()),
        followup=SimpleNamespace(send=send),
        edit_original_response=AsyncMock(),
        delete_original_response=AsyncMock(),
    )

    await handler._handle_player_stats_slash(interaction, "123949113")

    send.assert_not_awaited()
    assert interaction.edit_original_response.await_args.kwargs["embed"].title == "Player lookup unavailable"
    tracking.track_player_lookup.assert_not_awaited()


EMPTY = {"uid": 30669644, "fid": None, "name": None, "kid": None, "stove_lv": None, "power": None, "avatar_url": None}
FULL = {"uid": 30669644, "fid": 121704562, "name": "Amoeba", "kid": 830, "stove_lv": 55, "power": 5}


def profile_service(by_uid):
    data = SimpleNamespace(
        get_player_by_fid=AsyncMock(return_value={"success": True, "status_code": 200, "data": EMPTY}),
        get_player=AsyncMock(side_effect=[{"success": True, "status_code": 200, "data": answer} for answer in by_uid]),
    )
    service = PlayerInfoService(data)
    service.EMPTY_PROFILE_RETRY_SECONDS = 0
    return service, data


def test_an_empty_profile_is_asked_for_again_by_its_uid():
    service, data = profile_service([EMPTY, FULL])

    player = asyncio.run(service.get_player_info("121704562"))

    assert (player["name"], player["kingdom"], player["level"]) == ("Amoeba", 830, 55)
    assert [call.args for call in data.get_player.await_args_list] == [(30669644,), (30669644,)]


def test_a_profile_that_stays_empty_is_not_taken_for_a_player_without_a_name():
    service, _ = profile_service([EMPTY, EMPTY])

    with pytest.raises(EmptyPlayerProfile):
        asyncio.run(service.get_player_info("121704562"))


def test_a_player_without_a_name_gets_no_made_up_one():
    data = FakeDataService({"success": True, "status_code": 200, "data": {**FULL, "name": ""}})

    assert asyncio.run(PlayerInfoService(data).get_player_info("121704562"))["name"] is None


@pytest.mark.asyncio
async def test_one_empty_profile_does_not_leave_the_rest_of_a_list_unchecked():
    asked = []

    async def lookup(player_id):
        asked.append(player_id)
        if player_id == "2":
            raise EmptyPlayerProfile("empty")
        return {"playerId": player_id, "name": f"Gov {player_id}", "kingdom": 830, "level": 30}

    registry = SimpleNamespace(
        get_entries=AsyncMock(return_value={}),
        count_owned=AsyncMock(return_value=0),
        server_room=AsyncMock(return_value=None),
        register_players=AsyncMock(side_effect=lambda profiles, **_: RegistrationOutcome(
            added=[profile["player_id"] for profile in profiles]
        )),
    )

    result = await add_players_by_id(
        "1 2 3 4 5 6", registry=registry, player_info_service=SimpleNamespace(get_player_info=lookup),
        user_id=1, guild_id=2, is_manager=True, max_self_registered=0,
    )

    assert asked == ["1", "2", "3", "4", "5", "6"]
    assert result.added == ["1", "3", "4", "5", "6"] and result.unchecked == ["2"]
