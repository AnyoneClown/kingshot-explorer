"""The alliances ``/giftadmin import`` offers, and which one a typed ID or tag means."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import httpx
import pytest
from discord.ext import commands

from handlers.gift_alliances import (
    ALLIANCE_NOT_IN_LIST,
    ALLIANCES_FOUND,
    ALLIANCES_NONE,
    ALLIANCES_NOT_CONFIGURED,
    ALLIANCES_UNAVAILABLE,
)
from handlers.gift_code_handler import GiftCodeHandler
from handlers.gift_common import ALLIANCE_LOADING_VALUE, ALLIANCE_NO_KINGDOM_VALUE
from services.jeabslist_service import JeabslistService

LOADING = discord.app_commands.Choice(
    name="The alliances are still loading, type again in a few seconds",
    value=ALLIANCE_LOADING_VALUE,
)
NOT_LOADED = discord.app_commands.Choice(
    name="The alliances could not be loaded, try again in a minute",
    value=ALLIANCE_LOADING_VALUE,
)


class FakeResponse:
    def __init__(self):
        self.defer_kwargs = None
        self.sent = []

    async def defer(self, **kwargs):
        self.defer_kwargs = kwargs

    async def send_message(self, content=None, **kwargs):
        self.sent.append({"content": content, **kwargs})

    def is_done(self):
        return self.defer_kwargs is not None


class FakeFollowup:
    def __init__(self):
        self.messages = []

    async def send(self, content=None, **kwargs):
        self.messages.append({"content": content, **kwargs})


class FakeInteraction:
    def __init__(self, *, kingdom=None, manage_guild=True):
        self.namespace = SimpleNamespace(kingdom=kingdom)
        self.guild_id = 999
        self.user = SimpleNamespace(
            id=111,
            name="tester",
            discriminator="0",
            display_name="Tester",
            guild_permissions=SimpleNamespace(manage_guild=manage_guild, administrator=False),
            roles=[],
        )
        self.response = FakeResponse()
        self.followup = FakeFollowup()
        self.edits = []

    async def edit_original_response(self, **kwargs):
        self.edits.append(kwargs)


class FakeRankedAllianceService:
    configured = True

    def __init__(self, result):
        self.result = result
        self.calls = []

    async def get_ranked_alliances(self, kid):
        self.calls.append(kid)
        return self.result


class BlockingRankedAllianceService(FakeRankedAllianceService):
    def __init__(self, result):
        super().__init__(result)
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def get_ranked_alliances(self, kid):
        self.calls.append(kid)
        self.started.set()
        await self.release.wait()
        return self.result


def _row(aid, abbr=None, name=None, *, power=100, rank=1, member_count=None):
    """A row of ``JeabslistService.get_ranked_alliances``: None is what was not read yet."""
    return {"aid": aid, "abbr": abbr, "name": name, "power": power, "rank": rank, "member_count": member_count}


def _result(*alliances):
    return {"success": True, "status_code": 200, "data": {"alliances": list(alliances)}}


def _failure(error_code, status_code=None):
    return {"success": False, "status_code": status_code, "error_code": error_code, "error_message": "no"}


def _cache(handler, *alliances, stale=False):
    age = handler.ALLIANCE_CACHE_TTL_SECONDS + 1 if stale else 0
    handler._alliance_cache[830] = (time.monotonic() - age, handler._directory_rows(list(alliances)))


def _label(tag, name="Unknown Alliance", member_count="?"):
    return f"[{tag}] {name} - {member_count} members"


def _build_handler(service, *, bot=None):
    return GiftCodeHandler(
        gift_code_service=SimpleNamespace(),
        player_info_service=SimpleNamespace(),
        bot=bot or SimpleNamespace(),
        config=SimpleNamespace(admin_user_ids=[]),
        interaction_tracking_service=SimpleNamespace(),
        player_registry_service=SimpleNamespace(),
        kingshot_data_service=service,
    )


@pytest.mark.asyncio
async def test_command_autocompletes_kingdom_and_alliance_and_prefetches_selected_kingdom():
    service = FakeRankedAllianceService(_result(_row(83900009, "FKA", "Fate Kills All", member_count=88)))
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    handler = _build_handler(service, bot=bot)
    handler.ALLIANCE_KID_PREWARM_DEBOUNCE_SECONDS = 0

    try:
        handler.register_commands()
        command = bot.tree.get_command("giftadmin").get_command("import")
        assert command is not None
        # The kingdom may be left empty: it is the server's own then.
        assert [(parameter.name, parameter.required) for parameter in command.parameters] == [
            ("alliance", True), ("kingdom", False),
        ]
        assert command.parameters[0].type is discord.AppCommandOptionType.string
        assert command.parameters[0].autocomplete is True
        assert command.parameters[1].type is discord.AppCommandOptionType.integer
        assert command.parameters[1].autocomplete is True

        interaction = FakeInteraction(kingdom=830)
        kid_callback = command._params["kingdom"].autocomplete
        assert kid_callback is not None
        kid_choices = await kid_callback(interaction, 830)
        assert [(choice.name, choice.value) for choice in kid_choices] == [("830", 830)]

        _, prewarm = handler._alliance_prewarm_tasks[interaction.user.id]
        await prewarm
        refresh = handler._alliance_refresh_tasks.get(830)
        if refresh is not None:
            await refresh

        alliance_callback = command._params["alliance"].autocomplete
        assert alliance_callback is not None
        choices = await alliance_callback(interaction, "")
        assert [(choice.name, choice.value) for choice in choices] == [
            (_label("FKA", "Fate Kills All", 88), "83900009")
        ]
        assert service.calls == [830]
    finally:
        await bot.close()


@pytest.mark.asyncio
async def test_kid_autocomplete_debounces_intermediate_kingdoms_per_user():
    service = BlockingRankedAllianceService(
        _result(_row(83900009, "FKA"))
    )
    handler = _build_handler(service)
    handler.ALLIANCE_KID_PREWARM_DEBOUNCE_SECONDS = 0.01
    interaction = FakeInteraction()

    for current in (8, 83, 830):
        choices = await handler._get_kid_autocomplete_choices(interaction, current)
        assert choices[0].value == current

    await asyncio.wait_for(service.started.wait(), timeout=0.5)
    assert service.calls == [830]

    service.release.set()
    refresh = handler._alliance_refresh_tasks[830]
    await refresh


@pytest.mark.asyncio
async def test_autocomplete_requires_positive_kingdom_without_api_call():
    service = FakeRankedAllianceService(_result())
    handler = _build_handler(service)

    for kid in (None, 0, -1, True, "bad"):
        assert await handler._get_alliance_autocomplete_choices(kid, "") == []
    assert service.calls == []


@pytest.mark.asyncio
async def test_autocomplete_keeps_the_strongest_first_filters_and_hides_the_ids():
    handler = _build_handler(FakeRankedAllianceService(_result(
        _row(83900001, "FKA", "Fate Kills All", power=900, rank=1, member_count=88),
        _row(83900002, "aBc", "Alpha Beta Coalition", power=500, rank=2, member_count=64),
        _row(83900003, "car", "Carpathian Guard", power=100, rank=3, member_count=73),
    )))

    choices = await handler._get_alliance_autocomplete_choices(830, "")
    assert [(choice.name, choice.value) for choice in choices] == [
        (_label("FKA", "Fate Kills All", 88), "83900001"),
        (_label("aBc", "Alpha Beta Coalition", 64), "83900002"),
        (_label("car", "Carpathian Guard", 73), "83900003"),
    ]
    assert all(choice.value not in choice.name for choice in choices)

    for typed in ("KILLS", "ABC"):
        (found,) = await handler._get_alliance_autocomplete_choices(830, typed)
        assert found.value == {"KILLS": "83900001", "ABC": "83900002"}[typed]


@pytest.mark.asyncio
async def test_the_tag_exactly_as_typed_comes_first():
    handler = _build_handler(FakeRankedAllianceService(_result(
        _row(83900004, "KOR", "Serendipity", power=900),
        _row(83900060, "kor", "Quiet", power=500),
        _row(83900031, "Kor", "Small Folk", power=100),
        _row(83900077, "BHU", "Bear Hunters", power=50),
    )))

    async def offered(typed):
        return [choice.value for choice in await handler._get_alliance_autocomplete_choices(830, typed)]

    assert await offered("KOR") == ["83900004", "83900060", "83900031"]
    assert await offered("Kor") == ["83900031", "83900004", "83900060"]
    assert await offered("ko") == ["83900004", "83900060", "83900031"]


@pytest.mark.asyncio
async def test_an_alliance_nobody_has_read_is_left_out_but_found_by_its_id():
    service = FakeRankedAllianceService(_result(
        _row(83900004, "KOR", "Serendipity", power=900, member_count=92),
        _row(83900155, power=500),
        # Only one of the two is known: it is shown with what there is.
        _row(83900160, "WPN", power=400),
        _row(83900161, None, "Nameless Tag", power=300),
    ))
    handler = _build_handler(service)

    named = await handler._get_alliance_autocomplete_choices(830, "")
    assert [choice.name for choice in named] == [
        "[KOR] Serendipity - 92 members", _label("WPN"), "Nameless Tag (AID 83900161) - ? members",
    ]
    assert [alliance["aid"] for alliance in (await handler.look_up_alliances(830)).alliances] == [
        "83900004", "83900160", "83900161",
    ]

    (found,) = await handler._get_alliance_autocomplete_choices(830, "900155")
    assert (found.name, found.value) == ("Alliance 83900155 - ? members", "83900155")
    lookup = await handler.look_up_alliances(830, "83900155")
    assert lookup.status == ALLIANCES_FOUND and lookup.selected["aid"] == "83900155"
    handler._handle_add_alliance_slash = AsyncMock()
    interaction = FakeInteraction()
    await handler._handle_add_alliance_choice_slash(interaction, 830, "83900155")
    handler._handle_add_alliance_slash.assert_awaited_once_with(
        interaction, aid="83900155", kid=830, defer_response=False, alliance_label="Alliance 83900155",
    )
    assert service.calls == [830]


@pytest.mark.asyncio
async def test_a_kingdom_where_no_alliance_was_read_offers_their_ids_not_an_empty_list():
    handler = _build_handler(FakeRankedAllianceService(_result(_row(121000021, power=9), _row(121000807, power=5))))

    choices = await handler._get_alliance_autocomplete_choices(830, "")
    assert [choice.name for choice in choices] == ["Alliance 121000021 - ? members", "Alliance 121000807 - ? members"]
    lookup = await handler.look_up_alliances(830)
    assert lookup.status == ALLIANCES_FOUND and len(lookup.alliances) == 2


@pytest.mark.asyncio
async def test_the_directory_is_one_request_for_the_kingdom():
    """With the API's own answer: ids are numbers, "" and 0 are what was not read yet."""
    requests = []

    def answer(request):
        requests.append(request.url.path)
        return httpx.Response(200, json={"kid": 1201, "tracked_players": 966, "alliances": [
            {"abbr": "EGE", "id": 121000100, "member_count": 98, "name": "EastGloryEmpire", "power": 29323458716},
            {"abbr": "LGD", "id": 121000011, "member_count": 0, "name": "LEGENDS", "power": 760582079},
            {"abbr": "", "id": 121000021, "member_count": 0, "name": "", "power": 441370124},
        ]})

    service = JeabslistService(api_token="t", transport=httpx.MockTransport(answer))
    handler = _build_handler(service)
    try:
        choices = await handler._get_alliance_autocomplete_choices(1201, "")
        lookup = await handler.look_up_alliances(1201, "121000021")
    finally:
        await service.close()

    assert [(choice.name, choice.value) for choice in choices] == [
        ("[EGE] EastGloryEmpire - 98 members", "121000100"), ("[LGD] LEGENDS - ? members", "121000011"),
    ]
    assert lookup.selected == {
        "aid": "121000021", "abbr": None, "name": None, "power": 441370124, "rank": 3, "member_count": None,
    }
    assert requests == ["/api/v1/kingdoms/1201"]


@pytest.mark.asyncio
async def test_choice_labels_sanitize_metadata_use_fallbacks_and_cap_at_100_chars():
    handler = _build_handler(FakeRankedAllianceService(_result(
        _row(83900001, "FKA", "  Fate\n\x00Kills\tAll  ", member_count=88),
        _row(83900002, "LNG", "A" * 200, member_count=83),
        _row(83900003, "UNK", " \n\t "),
    )))

    choices = await handler._get_alliance_autocomplete_choices(830, "")

    assert choices[0].name == _label("FKA", "Fate Kills All", 88)
    assert len(choices[1].name) == 100
    assert choices[1].name.startswith("[LNG] AAAAA")
    assert choices[1].name.endswith("… - 83 members")
    assert choices[2].name == _label("UNK")


@pytest.mark.asyncio
async def test_autocomplete_offers_fifteen_but_finds_any_and_reuses_the_fresh_list():
    service = FakeRankedAllianceService(_result(*(
        _row(83900000 + index, f"A{index:02d}", power=10_000 - index, rank=index + 1) for index in range(100)
    )))
    handler = _build_handler(service)

    first = await handler._get_alliance_autocomplete_choices(830, "")
    assert [choice.value for choice in first] == [str(83900000 + index) for index in range(15)]
    # The weakest of the hundred is not in the menu, but typing finds it.
    assert [choice.value for choice in await handler._get_alliance_autocomplete_choices(830, "A99")] == ["83900099"]
    assert len((await handler.look_up_alliances(830)).alliances) == 100
    assert service.calls == [830]


@pytest.mark.asyncio
async def test_stale_cache_is_served_while_single_refresh_runs():
    service = BlockingRankedAllianceService(
        _result(_row(83900002, "NEW"))
    )
    handler = _build_handler(service)
    _cache(handler, _row(83900001, "OLD"), stale=True)

    stale = await handler._get_alliance_autocomplete_choices(830, "")
    again = await handler._get_alliance_autocomplete_choices(830, "")
    assert [(c.name, c.value) for c in stale] == [
        (_label("OLD"), "83900001")
    ]
    assert [(c.name, c.value) for c in again] == [
        (_label("OLD"), "83900001")
    ]
    await service.started.wait()
    assert service.calls == [830]

    refresh = handler._alliance_refresh_tasks[830]
    service.release.set()
    await refresh
    fresh = await handler._get_alliance_autocomplete_choices(830, "")
    assert [(c.name, c.value) for c in fresh] == [
        (_label("NEW"), "83900002")
    ]


@pytest.mark.asyncio
async def test_concurrent_cold_autocomplete_requests_are_single_flight():
    service = BlockingRankedAllianceService(
        _result(_row(83900009, "FKA"))
    )
    handler = _build_handler(service)

    first = asyncio.create_task(handler._get_alliance_autocomplete_choices(830, ""))
    await service.started.wait()
    second = asyncio.create_task(handler._get_alliance_autocomplete_choices(830, ""))
    await asyncio.sleep(0)
    service.release.set()

    first_choices, second_choices = await asyncio.gather(first, second)
    assert [(c.name, c.value) for c in first_choices] == [
        (_label("FKA"), "83900009")
    ]
    assert [(c.name, c.value) for c in second_choices] == [
        (_label("FKA"), "83900009")
    ]
    assert service.calls == [830]


@pytest.mark.asyncio
async def test_autocomplete_timeout_does_not_cancel_shared_lookup(caplog):
    service = BlockingRankedAllianceService(
        _result(_row(83900009, "FKA"))
    )
    handler = _build_handler(service)
    handler.ALLIANCE_AUTOCOMPLETE_WAIT_SECONDS = 0.01

    # A timeout must not look like "this kingdom has no alliances".
    assert await handler._get_alliance_autocomplete_choices(830, "") == [LOADING]
    refresh = handler._alliance_refresh_tasks[830]
    assert not refresh.done()
    assert not refresh.cancelled()
    assert "timed out for kingdom 830" in caplog.text
    assert "lookup continues=True" in caplog.text

    service.release.set()
    await refresh
    cached = await handler._get_alliance_autocomplete_choices(830, "")
    assert [(c.name, c.value) for c in cached] == [
        (_label("FKA"), "83900009")
    ]
    assert service.calls == [830]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "choices", "status"),
    [
        (_failure("NOT_FOUND", 404), [], ALLIANCES_NONE),
        (_result(), [], ALLIANCES_NONE),
        # Anything but a 404 says nothing about the kingdom, so it is not shown as an empty one.
        (_failure("NETWORK_ERROR"), [NOT_LOADED], ALLIANCES_UNAVAILABLE),
        (_failure("DAILY_LIMIT", 429), [NOT_LOADED], ALLIANCES_UNAVAILABLE),
        (_failure("PREMIUM_REQUIRED", 402), [NOT_LOADED], ALLIANCES_UNAVAILABLE),
        ({"success": True, "status_code": 200, "data": None}, [NOT_LOADED], ALLIANCES_UNAVAILABLE),
    ],
)
async def test_a_list_that_did_not_load_rests_before_it_is_asked_for_again(result, choices, status):
    service = FakeRankedAllianceService(result)
    handler = _build_handler(service)

    # Each key typed asks for the list; only the first of them is a request.
    for typed in ("", "k", "ko", "kor"):
        assert await handler._get_alliance_autocomplete_choices(830, typed) == choices
    assert (await handler.look_up_alliances(830, "KOR")).status == status
    assert (await handler.look_up_alliances(830)).status == status
    assert service.calls == [830] and 830 not in handler._alliance_cache
    # Another kingdom does not wait for this one.
    await handler._get_alliance_autocomplete_choices(831, "")
    assert service.calls == [830, 831]

    handler._alliance_retry_at[830] = time.monotonic() - 1
    service.result = _result(_row(83900009, "FKA"))
    assert [choice.value for choice in await handler._get_alliance_autocomplete_choices(830, "")] == ["83900009"]
    assert service.calls == [830, 831, 830] and GiftCodeHandler.ALLIANCE_RETRY_SECONDS == 30.0


@pytest.mark.asyncio
async def test_an_old_list_stays_in_use_while_a_new_one_does_not_load():
    service = FakeRankedAllianceService(_failure("GATEWAY_ERROR", 503))
    handler = _build_handler(service)
    _cache(handler, _row(83900001, "OLD"), stale=True)

    for _ in range(3):
        assert [choice.value for choice in await handler._get_alliance_autocomplete_choices(830, "")] == ["83900001"]
        await asyncio.sleep(0)
    assert (await handler.look_up_alliances(830, "OLD")).selected["aid"] == "83900001"
    assert (await handler.look_up_alliances(830, "NEW")).status == ALLIANCE_NOT_IN_LIST
    assert service.calls == [830]


@pytest.mark.asyncio
async def test_someone_who_stops_waiting_does_not_stop_the_shared_read():
    service = BlockingRankedAllianceService(_result(_row(83900009, "FKA")))
    handler = _build_handler(service)
    patient = asyncio.create_task(handler.look_up_alliances(830))

    # The settings panel waits only so long for the menu (handlers/guild_config_handler.py).
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(handler.look_up_alliances(830), 0.01)
    service.release.set()

    assert (await patient).status == ALLIANCES_FOUND and service.calls == [830]


@pytest.mark.asyncio
async def test_without_a_token_the_list_is_off_and_asks_nothing():
    service = FakeRankedAllianceService(_result(_row(83900009, "FKA")))
    service.configured = False
    assert (await _build_handler(service).look_up_alliances(830)).status == ALLIANCES_NOT_CONFIGURED
    assert (await _build_handler(None).look_up_alliances(830)).status == ALLIANCES_NOT_CONFIGURED
    assert service.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", ["83900009", "FKA"])
async def test_submission_accepts_hidden_aid_or_exact_manual_tag(selection):
    service = FakeRankedAllianceService(_result())
    handler = _build_handler(service)
    _cache(handler, _row(83900009, "FKA"))
    handler._handle_add_alliance_slash = AsyncMock()
    interaction = FakeInteraction()

    await handler._handle_add_alliance_choice_slash(interaction, 830, selection)
    # The import answers privately: progress, refusals and the list of IDs are the manager's.
    assert interaction.response.defer_kwargs == {"thinking": True, "ephemeral": True}
    handler._handle_add_alliance_slash.assert_awaited_once_with(
        interaction,
        aid="83900009",
        kid=830,
        defer_response=False,
        alliance_label="FKA",
    )
    assert service.calls == []


@pytest.mark.asyncio
async def test_submission_of_loading_choice_asks_user_to_reopen_list():
    service = FakeRankedAllianceService(_result())
    handler = _build_handler(service)
    handler._handle_add_alliance_slash = AsyncMock()
    interaction = FakeInteraction()

    await handler._handle_add_alliance_choice_slash(interaction, 830, "loading:830")

    handler._handle_add_alliance_slash.assert_not_awaited()
    assert "still loading" in interaction.edits[0]["embed"].title
    assert service.calls == []


@pytest.mark.asyncio
async def test_submission_refreshes_stale_cache_for_new_exact_tag():
    service = FakeRankedAllianceService(
        _result(_row(83900002, "NEW"))
    )
    handler = _build_handler(service)
    _cache(handler, _row(83900001, "OLD"), stale=True)
    handler._handle_add_alliance_slash = AsyncMock()
    interaction = FakeInteraction()

    await handler._handle_add_alliance_choice_slash(interaction, 830, "NEW")
    handler._handle_add_alliance_slash.assert_awaited_once_with(
        interaction,
        aid="83900002",
        kid=830,
        defer_response=False,
        alliance_label="NEW",
    )
    assert service.calls == [830]


@pytest.mark.parametrize(
    ("selection", "aid"),
    [
        ("KOR", "83900004"), ("kor", "83900060"), ("Kor", "83900031"),
        ("kOr", None),  # none is written so, and three might be meant
        ("fka", None),  # FKA is another alliance, and fka may be too weak for the list or not read yet
        ("830", "83900012"),  # a tag, not an ID
        ("LGD", None),  # two alliances have exactly this tag (seen in kingdom 1201)
        ("83900004", "83900004"), (" KOR ", "83900004"),
        ("8390000", None), ("FateKillsAll", None), ("", None), ("0", None),
    ],
)
def test_a_typed_tag_means_the_alliance_with_exactly_that_tag(selection, aid):
    rows = GiftCodeHandler._directory_rows([
        _row(83900004, "KOR"), _row(83900060, "kor"), _row(83900031, "Kor"), _row(83900009, "FKA"),
        _row(83900012, "830"), _row(83900013, "LGD", "LEGENDS"), _row(83900014, "LGD", "Legends"), _row(83900155),
    ])
    found = GiftCodeHandler._find_alliance_selection(rows, selection)
    assert (found and found["aid"]) == aid


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", ["83900999", "MISS", "0", "-1"])
async def test_submission_rejects_values_outside_kingdom_snapshot(selection):
    service = FakeRankedAllianceService(_result())
    handler = _build_handler(service)
    _cache(handler, _row(83900009, "FKA"))
    handler._handle_add_alliance_slash = AsyncMock()
    interaction = FakeInteraction()

    await handler._handle_add_alliance_choice_slash(interaction, 830, selection)
    handler._handle_add_alliance_slash.assert_not_awaited()
    assert service.calls == []
    assert interaction.edits[0]["embed"].title == "Which alliance?"


@pytest.mark.asyncio
async def test_submitting_the_loading_placeholder_explains_instead_of_failing():
    service = FakeRankedAllianceService(_result())
    handler = _build_handler(service)
    handler._handle_add_alliance_slash = AsyncMock()
    interaction = FakeInteraction()

    await handler._handle_add_alliance_choice_slash(interaction, 830, ALLIANCE_LOADING_VALUE)

    handler._handle_add_alliance_slash.assert_not_awaited()
    assert service.calls == []
    assert interaction.edits[0]["embed"].title == "The alliances are still loading"
    assert "kingdom 830" in interaction.edits[0]["embed"].description


def _in_server_of(kingdom, *alliances):
    """The handler in a server whose ``/settings`` name ``kingdom`` (None: none chosen)."""
    handler = _build_handler(FakeRankedAllianceService(_result(*alliances)))
    handler._guild_configuration_service = SimpleNamespace(
        get_settings=AsyncMock(return_value=SimpleNamespace(kingdom_id=kingdom))
    )
    handler._handle_add_alliance_slash = AsyncMock()
    return handler


@pytest.mark.asyncio
async def test_an_import_without_a_kingdom_uses_the_servers():
    handler = _in_server_of(830, _row(83900009, "FKA", "Fate Kills All", member_count=88))

    choices = await handler._suggest_alliances(FakeInteraction(), None, "")
    assert [choice.value for choice in choices] == ["83900009"]
    await handler._handle_add_alliance_choice_slash(FakeInteraction(), None, "FKA")
    assert handler._handle_add_alliance_slash.await_args.kwargs["kid"] == 830

    # A kingdom that was typed wins over the server's.
    handler._get_alliance_autocomplete_choices = AsyncMock(return_value=[])
    await handler._suggest_alliances(FakeInteraction(), 795, "")
    assert handler._get_alliance_autocomplete_choices.await_args.args == (795, "")


@pytest.mark.asyncio
async def test_an_import_where_no_kingdom_is_known_says_how_to_give_one():
    handler = _in_server_of(None)

    # The menu says so too: an empty one would read as "there are no alliances".
    (hint,) = await handler._suggest_alliances(FakeInteraction(), None, "")
    assert hint.value == ALLIANCE_NO_KINGDOM_VALUE and "/settings" in hint.name and len(hint.name) <= 100
    unknown = FakeInteraction()
    await handler._handle_add_alliance_choice_slash(unknown, None, hint.value)
    reply = unknown.edits[0]["embed"]
    assert reply.title == "Which kingdom?" and "`/giftadmin import kingdom:830`" in reply.description

    # The hint sent as the alliance, with the kingdom filled in since: only the alliance is missing.
    chosen = FakeInteraction()
    await handler._handle_add_alliance_choice_slash(chosen, 830, hint.value)
    assert chosen.edits[0]["embed"].title == "Which alliance?"
    handler._handle_add_alliance_slash.assert_not_awaited()


@pytest.mark.asyncio
async def test_addalliance_is_manager_only_and_denies_before_loading():
    service = FakeRankedAllianceService(_result())
    handler = _build_handler(service)
    handler._handle_add_alliance_slash = AsyncMock()
    interaction = FakeInteraction(manage_guild=False)

    await handler._handle_add_alliance_choice_slash(interaction, 830, "FKA")

    handler._handle_add_alliance_slash.assert_not_awaited()
    assert interaction.response.defer_kwargs is None
    denial = interaction.response.sent[0]
    assert denial["ephemeral"] is True
    assert denial["embed"].title == "Not allowed"
    assert service.calls == []


def test_addalliance_command_is_hidden_from_members_by_default():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    handler = _build_handler(FakeRankedAllianceService(_result()), bot=bot)
    handler.register_commands()
    # Discord hides per top-level command: the manager actions are a group of their own.
    admin, gift = bot.tree.get_command("giftadmin"), bot.tree.get_command("gift")
    assert admin.default_permissions is not None and admin.default_permissions.manage_guild
    # No "panel": the gift-code panel is posted from one place, /settings.
    assert sorted(command.name for command in admin.commands) == ["import", "redeem", "roster"]
    # Members have one command, which opens the panel: no subcommands and no options.
    assert isinstance(gift, discord.app_commands.Command) and gift.parameters == []
    assert gift.default_permissions is None and gift.guild_only and admin.guild_only
    # One list for all servers: a redeem has no per-server scope to widen.
    redeem_params = [parameter.name for parameter in admin.get_command("redeem").parameters]
    assert redeem_params == ["gift_code"]
    # The roster is this server's kingdom unless an operator names another one.
    roster_params = [(parameter.name, parameter.required) for parameter in admin.get_command("roster").parameters]
    assert roster_params == [("kingdom", False)]
