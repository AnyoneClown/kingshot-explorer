import asyncio
import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest
from PIL import Image

from handlers.player_info_handler import PlayerInfoHandler
from handlers.ui import EmbedColors
from services import player_card_renderer as card_renderer
from services.leaderboard_service import BOARDS_BY_TYPE, BoardEntry, BoardSnapshot
from services.player_info_service import PlayerLookupUnavailable

STORED_AT = "2026-11-25T19:18:53Z"
STORED = int(datetime(2026, 11, 25, 19, 18, 53, tzinfo=UTC).timestamp())


def _hero_gear(hero_id=50024, *, fetched_at=STORED_AT, **extras):
    """The block a profile has once the player's heroes are stored."""
    return {
        "heroes": [
            {"slot": 1, "id": hero_id, "lv": 80, "star": 30, "pos": 1, "skills": [{"id": 500241, "level": 5}],
             "exclusive_equip": 1050024, "exclusive_equip_lv": 10,
             "equipment": [{"eid": 1011501, "slv": 200, "exp": 0, "rlv": 20, "sid": 1}]},
        ],
        "extras": {"frame_id": 0, "image": 1029, "gear_read": False, "skins": [], **extras},
        "stats": None, "battle_record": None, "fetched_at": fetched_at,
    }  # fmt: skip


def _lord_equipment(level, *charms):
    """Governor gear of one level in all six slots, as the API sends it."""
    return [
        {"decoded": {"slot": slot, "level": level, "rarity": "gold", "tier": 0, "stars": 1, "charms": []}, "e_pid": slot,
         "lords_equipment": {"equipid": slot * 1000 + level, "gems": [{"k": k, "v": v} for k, v in enumerate(charms, 1)]}}
        for slot in range(1, 7)
    ]


def _profile(player_id="117248174", **changes):
    values = {
        "id": player_id, "name": "Resolved Player", "avatar_url": "", "kingdom": 830, "town_hall_level": 70,
        "power": 773_164_098, "level": 1, "vip": 0, "kills": 0, "mystic_trial_score": 0, "transfer_score": 0,
        "alliance": {"id": 83900009, "abbr": "FKA", "name": "FateKillsAll"}, "active": True,
        "updated_at": "2026-12-22T23:16:59Z",
    }  # fmt: skip
    return {**values, **changes}


def _player(profile, **changes):
    """What ``PlayerInfoService`` makes of a profile."""
    values = {
        "name": profile["name"], "playerId": profile["id"], "playerUid": None, "level": profile["town_hall_level"],
        "kingdom": profile["kingdom"], "power": profile["power"], "allianceTag": None, "profilePhoto": None,
        "_profile": profile,
    }  # fmt: skip
    return {**values, **changes}


def _lines(profile, mystic_trial=None, **changes):
    player = _player(profile, **changes)
    embed = PlayerInfoHandler._build_stats_embed(player_name="Amoeba", player_data=player, mystic_trial=mystic_trial)
    assert embed.fields == [] and embed.footer.text is None
    return embed.description.split("\n")


def test_the_player_card_says_what_is_known_in_a_few_lines():
    place = BoardEntry(rank=93, value=1239, text="1,239", player_id="121704562")
    profile = _profile("121704562", kills=41_299_084, mystic_trial_score=1200, town_hall_level=55, hero_gear=_hero_gear())

    # The VIP level is hidden in the game (it sends 0), so nothing is said about it. The place and
    # the stages both come from the ranking. The heroes are as old as their snapshot.
    assert _lines(profile, place) == [
        "[FKA] FateKillsAll, kingdom 830",
        "Power **773.16M**, kills 41.3M",
        "Town Center TG5",
        "Mystic Trial #93, 1,239 stages",
        "Governor ID `121704562`",
        f"Heroes as of <t:{STORED}:D>",
    ]
    # Outside the top 100, or when the ranking did not load, the profile still has the stages.
    assert _lines(profile)[3] == "Mystic Trial 1,200 stages"


def test_the_player_card_leaves_out_what_is_not_known():
    bare = _profile(alliance=None, town_hall_level=0)
    not_collected = "No heroes on record for this player yet."

    # A zero is a number that was not collected yet: neither kills nor the Mystic Trial is "0".
    assert _lines(bare, level=None, kingdom=None, power=None) == ["Governor ID `117248174`", not_collected]
    assert _lines(_profile(alliance={"id": 83900004, "abbr": "", "name": ""}))[0] == "Kingdom 830"
    assert _lines(_profile(alliance={"id": 1, "abbr": "AQ_M", "name": ""}, vip=10))[::2][:2] == [
        "[AQ\\_M], kingdom 830", "Town Center TG8, VIP 10",
    ]
    assert _lines(_profile(power=0, kills=5_000), power=None)[1] == "Kills 5K"
    # The hero-gear address answers so for a player without a snapshot.
    assert _lines(_profile(hero_gear={"heroes": None, "extras": None, "fetched_at": None}))[-1] == not_collected


def test_hidden_governor_gear_is_told_apart_from_gear_that_was_not_read():
    hidden = "Governor gear is hidden in the game."

    assert _lines(_profile(hero_gear=_hero_gear(lords_equip_show=False)))[-1] == hidden
    for extras in ({"gear_read": False}, {"lords_equip_show": True, "lord_equipment": _lord_equipment(16, 205)}):
        assert hidden not in _lines(_profile(hero_gear=_hero_gear(**extras)))


def _rankings(entries=(), *, error=None):
    async def get_board(board, kingdom):
        if error is not None:
            raise error
        return BoardSnapshot(board=board, kingdom=kingdom, entries=list(entries))

    return SimpleNamespace(get_board=AsyncMock(side_effect=get_board))


def test_the_place_in_the_mystic_trial_is_found_by_governor_id_in_the_kingdoms_ranking():
    async def place(rankings, **changes):
        handler = PlayerInfoHandler(object(), object(), object(), object(), leaderboard_service=rankings)
        handler.RANKING_SECONDS = 0.05
        return await handler._get_mystic_trial(_player(_profile(), **changes))

    async def check():
        mine = BoardEntry(rank=2, value=3024, text="3,024", player_id="117248174")
        # A row the source has not linked to a player has no ID; it is nobody's.
        rankings = _rankings([BoardEntry(rank=1, value=3100, text="3,100"), mine])
        assert await place(rankings) is mine
        rankings.get_board.assert_awaited_once_with(BOARDS_BY_TYPE[20], 830)

        assert await place(_rankings()) is None
        assert await place(_rankings(error=RuntimeError("boom"))) is None
        assert await place(None) is None

        # A slow ranking does not hold up the card.
        async def slow(board, kingdom):
            await asyncio.sleep(60)

        assert await place(SimpleNamespace(get_board=slow)) is None

        unknown = _rankings([mine])
        assert await place(unknown, kingdom=None) is None
        unknown.get_board.assert_not_awaited()

    asyncio.run(check())


def test_the_player_card_is_drawn_from_the_configured_artwork(tmp_path):
    heroes, items = tmp_path / "heroes", tmp_path / "items"
    heroes.mkdir()
    items.mkdir()
    Image.new("RGB", (137, 241), (255, 0, 0)).save(heroes / "50024.png")
    Image.new("RGB", (64, 64), (0, 255, 0)).save(items / "1050024.png")
    handler = PlayerInfoHandler(object(), object(), object(), object())
    handler.ASSET_DIRS = card_renderer.AssetDirs(heroes=heroes, hero_gear=items, governor_gear=tmp_path, charms=tmp_path)
    embed = discord.Embed(title="Mila")

    file = asyncio.run(handler._attach_player_card(embed, "Mila", _profile(hero_gear=_hero_gear())))

    assert embed.image.url == "attachment://player_card.png" and embed.fields == []
    assert (file.filename, file.description) == ("player_card.png", "Heroes and gear of Mila")
    colors = {color for _, color in Image.open(file.fp).convert("RGB").getcolors(1 << 20)}
    assert {(255, 0, 0), (0, 255, 0)} <= colors

    # Nothing to draw: the text stands alone.
    alone = discord.Embed(title="Mila", description="Kingdom 830")
    assert asyncio.run(handler._attach_player_card(alone, "Mila", _profile())) is None
    assert alone.image.url is None and alone.description == "Kingdom 830"


def test_a_player_card_that_cannot_be_drawn_is_said_under_the_text(monkeypatch):
    handler = PlayerInfoHandler(object(), object(), object(), object())
    monkeypatch.setattr(card_renderer, "render_player_card", Mock(side_effect=OSError("no font")))
    embed = discord.Embed(title="Mila", description="Kingdom 830")

    assert asyncio.run(handler._attach_player_card(embed, "Mila", _profile(hero_gear=_hero_gear()))) is None

    assert embed.description == "Kingdom 830\n\nThe picture of the heroes and gear could not be drawn."


def _scout_interaction(guild_id=None):
    return SimpleNamespace(
        user=SimpleNamespace(id=1, name="Tester", discriminator="0"),
        guild=SimpleNamespace(id=guild_id) if guild_id else None,
        guild_id=guild_id,
        response=SimpleNamespace(defer=AsyncMock(), edit_message=AsyncMock(), send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(edit=AsyncMock()))),
        edit_original_response=AsyncMock(),
        delete_original_response=AsyncMock(),
    )


def _settings(kingdom):
    return SimpleNamespace(get_settings=AsyncMock(return_value=SimpleNamespace(kingdom_id=kingdom)))


def _row(index, **changes):
    """A row of the kingdom's ranking. Its ``uid`` may well be somebody else's Governor ID."""
    values = {
        "kingdom_id": 830, "rank": index + 1, "player_id": str(index + 100), "uid": index + 200, "name": f"Board {index}",
        "alliance": "KOR", "alliance_name": "Serendipity", "power": 802_722_734, "score": 3000 - index,
        "fetched_at": "2026-12-23T20:05:52Z",
    }  # fmt: skip
    return {**values, **changes}


def _board(count):
    return [_row(index) for index in range(count)]


def _answer(data):
    return {"success": True, "status_code": 200, "data": data}


def _ranking(entries):
    return _answer({
        "kingdom_id": 830, "board_type": 20, "label": "Mystic Trial", "fetched_at": "2026-12-23T20:05:52Z",
        "refreshed": True, "count": len(entries), "entries": entries,
    })


BUSY = {"success": False, "status_code": 503, "error_code": "GATEWAY_ERROR", "error_message": "busy"}


def _scout_service(entries, *, get_player=None):
    return SimpleNamespace(
        get_kingdom_board=AsyncMock(return_value=_ranking(entries)),
        get_player=AsyncMock(side_effect=get_player) if get_player else AsyncMock(return_value=BUSY),
    )


def test_scout_posts_the_top_five_in_one_message_without_controls():
    async def check():
        active, peak = 0, 0

        async def get_player(player_id):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1
            day = 10 + int(player_id) - 100
            return _answer(_profile(player_id, hero_gear=_hero_gear(fetched_at=f"2026-12-{day}T10:00:00Z")))

        # The ranking always comes whole: the report still has five.
        service = _scout_service(_board(100), get_player=get_player)
        handler = PlayerInfoHandler(object(), object(), object(), service)
        interaction = _scout_interaction()
        await handler._handle_scout_slash(interaction, 830)

        service.get_kingdom_board.assert_awaited_once_with(20, 830)
        # One request per shown player, all at once, by Governor ID; nothing for the rows beyond the fifth.
        assert [call.args for call in service.get_player.await_args_list] == [(str(number),) for number in range(100, 105)]
        assert peak == 5
        # Acknowledged privately even with a typed kingdom; the report is the one public post.
        interaction.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
        interaction.followup.send.assert_awaited_once()
        sent = interaction.followup.send.call_args.kwargs
        assert "view" not in sent and "ephemeral" not in sent
        assert [file.filename for file in sent["files"]] == ["scout_1.png", "scout_2.png"]
        assert all(file.fp.read(8) == b"\x89PNG\r\n\x1a\n" for file in sent["files"])
        assert sent["files"][0].description == "Scout report for kingdom 830"
        embed = sent["embeds"][0]
        assert embed.title == "Scout report for kingdom 830"
        # Whose top this is stands in the picture. The heroes are stored on different days: the
        # oldest is named.
        oldest = int(datetime(2026, 12, 10, 10, tzinfo=UTC).timestamp())
        assert embed.description == f"Heroes as they were on <t:{oldest}:D> or later."
        assert embed.image.url == "attachment://scout_1.png"
        # The rank and its ID stay on one line when the list wraps.
        assert embed.fields[0].name == "Governor IDs"
        ids = ", ".join(f"#{rank}\u00a0`{rank + 99}`" for rank in range(1, 6))
        assert embed.fields[0].value == f"{ids}\nOpen a profile with `/player`."
        assert embed.footer.text is None

    asyncio.run(check())


@pytest.mark.parametrize("top, pictures", [(1, 1), (3, 1), (5, 2), (6, 2), (10, 4)])
def test_scout_shows_the_asked_number_of_players_three_to_a_picture(monkeypatch, top, pictures):
    async def check():
        drawn = []

        def recording_render(title, players, *, note, count, assets):
            drawn.append([player.rank for player in players])
            assert (title, note) == ("Kingdom 830 · Scout report", f"Mystic Trial top {top}")
            # The header counts the players, or says which of them this picture has.
            assert count == (top if pictures == 1 else f"{drawn[-1][0]}–{drawn[-1][-1]}")
            return b"\x89PNG\r\n\x1a\n" + bytes([len(drawn)])

        monkeypatch.setattr("handlers.player_info_handler.scout_card_renderer.render_scout_card", recording_render)
        service = _scout_service(_board(100))
        handler = PlayerInfoHandler(object(), object(), object(), service)
        interaction = _scout_interaction()
        await handler._handle_scout_slash(interaction, 830, top)

        service.get_kingdom_board.assert_awaited_once_with(20, 830)
        assert service.get_player.await_count == top
        assert len(drawn) == pictures
        assert [rank for ranks in drawn for rank in ranks] == list(range(1, top + 1))
        sent = interaction.followup.send.call_args.kwargs
        names = [f"scout_{index + 1}.png" for index in range(pictures)]
        assert [file.filename for file in sent["files"]] == names
        assert [file.description for file in sent["files"]] == [
            "Scout report for kingdom 830" + (f", picture {index + 1} of {pictures}" if pictures > 1 else "")
            for index in range(pictures)
        ]
        embeds = sent["embeds"]
        assert [embed.image.url for embed in embeds] == [f"attachment://{name}" for name in names]
        # The first embed says everything once; the others only carry their picture.
        assert embeds[0].title and embeds[0].description is None
        assert embeds[0].fields[0].value.count("\u00a0`") == top
        assert all(embed.title is None and embed.description is None and not embed.fields for embed in embeds[1:])

    asyncio.run(check())


def test_scout_rows_take_rank_and_score_from_the_ranking_and_the_rest_from_the_profile():
    entry = _row(0, player_id="117248174", uid=28584855, name="Old Name", alliance="OLD", score=2846)

    def scout(profile, entry=entry, index=0):
        return PlayerInfoHandler._scout_player(entry, profile, index)

    player = scout(_profile(hero_gear=_hero_gear()))
    row = player["row"]
    assert (row.rank, row.name, row.tag) == (1, "Resolved Player", "FKA")
    assert (row.town_center, row.power, row.score) == ("TG8", "773.16M", "2,846")
    (hero,) = row.heroes
    assert (hero.hero_id, hero.level, hero.stars, hero.weapon_id, hero.weapon_level) == (50024, 80, 30, 1050024, 10)
    assert [(item.item_id, item.level, item.mastery) for item in hero.gear] == [(1011501, 200, 20)]
    assert int(player["stored_at"].timestamp()) == STORED
    assert player["player_id"] == "117248174"

    # Without a profile the ranking still gives a full row, minus the Town Center and the heroes.
    bare = scout(None)["row"]
    assert (bare.name, bare.tag, bare.town_center, bare.power, bare.score) == ("Old Name", "OLD", "", "802.72M", "2,846")
    # A profile that did not load says nothing about the heroes; one without them has none stored yet.
    assert bare.heroes is None and scout(None)["stored_at"] is None
    assert scout(_profile())["row"].heroes == () and scout(_profile())["stored_at"] is None
    # A player who left the alliance has no tag, whatever the older ranking says.
    assert scout(_profile(alliance=None))["row"].tag == ""
    assert scout(_profile(alliance={"id": 5, "abbr": "", "name": ""}))["row"].tag == "OLD"
    # A row nobody is linked to: a labeled place in the ranking, without an ID to show.
    unlinked = scout(None, {"kingdom_id": 830, "player_id": "", "uid": 5, "name": "", "alliance": ""}, 3)
    assert (unlinked["row"].rank, unlinked["row"].name, unlinked["row"].score) == (4, "Unknown player", "")
    assert unlinked["player_id"] is None
    # Values that are not known are not printed as "0".
    unknown = scout(_profile(power=0, town_hall_level=0), dict(entry, power=0))["row"]
    assert (unknown.town_center, unknown.power) == ("", "")
    assert scout(_profile(town_hall_level=28))["row"].town_center == "28"


def test_scout_never_asks_about_a_player_by_the_internal_uid():
    async def check():
        service = _scout_service([])
        handler = PlayerInfoHandler(object(), object(), object(), service)

        assert await handler._scout_profiles([_row(0, player_id="")]) == [None]

        service.get_player.assert_not_awaited()

    asyncio.run(check())


def test_scout_is_not_held_up_by_failed_or_slow_lookups():
    async def check():
        async def get_player(player_id):
            if player_id == "100":
                return BUSY
            if player_id == "101":
                raise RuntimeError("boom")
            if player_id == "102":
                await asyncio.sleep(60)
            return _answer(_profile(player_id, name="Quick"))

        entries = _board(4)
        service = _scout_service(entries, get_player=get_player)
        handler = PlayerInfoHandler(object(), object(), object(), service)
        handler.SCOUT_LOOKUP_SECONDS = 0.05
        profiles = await handler._scout_profiles(entries)
        assert [profile and profile["name"] for profile in profiles] == [None, None, None, "Quick"]
        assert await handler._scout_profiles([]) == []

        interaction = _scout_interaction()
        await handler._handle_scout_slash(interaction, 830)
        sent = interaction.followup.send.call_args.kwargs
        assert [file.filename for file in sent["files"]] == ["scout_1.png", "scout_2.png"]
        # Everyone keeps the Governor ID of the ranking, and no date is given for heroes nobody has.
        assert sent["embeds"][0].fields[0].value.count("\u00a0`") == 4
        assert sent["embeds"][0].description is None

    asyncio.run(check())


def test_scout_text_fallback_lists_the_same_columns(monkeypatch):
    async def check():
        async def get_player(player_id):
            if player_id != "100":
                return BUSY
            return _answer(_profile("100", name="Mila_*", power=1_500_000, town_hall_level=35, hero_gear=_hero_gear(),
                                    alliance={"id": 1, "abbr": "AQM", "name": "Aquarium"}))

        entries = [_row(0, score=2846), _row(1, player_id="", name="Bare", alliance="", power=0, score=12)]
        handler = PlayerInfoHandler(object(), object(), object(), _scout_service(entries, get_player=get_player))

        def broken(*args, **kwargs):
            raise RuntimeError("no fonts")

        monkeypatch.setattr("handlers.player_info_handler.scout_card_renderer.render_scout_card", broken)
        interaction = _scout_interaction()
        await handler._handle_scout_slash(interaction, 830)
        sent = interaction.followup.send.call_args.kwargs
        assert sent["files"] == []
        (embed,) = sent["embeds"]
        assert embed.image.url is None
        # What is not known about a player is left out, and so are the heroes: the text does not show them.
        assert embed.description.split("\n") == [
            "Top 2 of the Mystic Trial.",
            "**1. [AQM] Mila\\_\\***",
            "Town Center TG1, power 1.5M, 2,846 stages",
            "**2. Bare**",
            "12 stages",
        ]
        assert embed.fields[0].value.splitlines()[0] == "#1\u00a0`100`"

    asyncio.run(check())


def test_scout_uses_the_servers_kingdom_and_asks_privately_when_there_is_none():
    async def check():
        service = _scout_service(_board(1))
        handler = PlayerInfoHandler(object(), object(), object(), service, guild_configuration_service=_settings(795))
        interaction = _scout_interaction(guild_id=10)
        await handler._handle_scout_slash(interaction)
        # The lookup is acknowledged privately; the report itself is a public follow-up.
        interaction.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
        assert service.get_kingdom_board.await_args.args == (20, 795)
        sent = interaction.followup.send.call_args.kwargs
        assert sent["embeds"][0].title == "Scout report for kingdom 795" and "ephemeral" not in sent
        interaction.edit_original_response.assert_awaited_once_with(content="Scout report ready.")
        interaction.delete_original_response.assert_awaited_once()

        for handler, guild_id, hinted in (
            (PlayerInfoHandler(object(), object(), object(), service, guild_configuration_service=_settings(None)), 10, True),
            (PlayerInfoHandler(object(), object(), object(), service), None, False),
        ):
            service.get_kingdom_board.reset_mock()
            asked = _scout_interaction(guild_id=guild_id)
            await handler._handle_scout_slash(asked)
            asked.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
            embed = asked.edit_original_response.call_args.kwargs["embed"]
            assert embed.title == "Which kingdom?" and "`/scout kingdom:830`" in embed.description
            assert ("`/settings`" in embed.description) is hinted
            asked.followup.send.assert_not_awaited()
            service.get_kingdom_board.assert_not_awaited()

    asyncio.run(check())


def test_scout_reports_problems_with_the_ranking_privately():
    async def check():
        async def scout(result, *, typed=True):
            service = SimpleNamespace(get_kingdom_board=AsyncMock(return_value=result), get_player=AsyncMock())
            handler = PlayerInfoHandler(
                object(), object(), object(), service, guild_configuration_service=_settings(795)
            )
            interaction = _scout_interaction(guild_id=None if typed else 10)
            await handler._handle_scout_slash(interaction, 830 if typed else None)
            # A problem always replaces the private receipt, so it never reaches the channel,
            # whether the kingdom was typed or came from the server's settings.
            interaction.followup.send.assert_not_awaited()
            service.get_player.assert_not_awaited()
            return interaction.edit_original_response.call_args.kwargs["embed"]

        failed = await scout(BUSY)
        assert (failed.title, failed.description) == ("The ranking did not load", "Try again in a minute.")
        assert failed.color == EmbedColors.ERROR and failed.footer.text is None
        # A refused token or an answer without rows says nothing about the kingdom.
        refused = {"success": False, "status_code": 401, "error_code": "AUTH_ERROR", "error_message": "bad token"}
        assert (await scout(refused)).title == failed.title
        assert (await scout(_answer({"kingdom_id": 830}))).title == failed.title

        not_found = {"success": False, "status_code": 404, "error_code": "NOT_FOUND", "error_message": "not_found"}
        unknown = await scout(not_found)
        assert (unknown.title, unknown.description) == ("No data about kingdom 830", "Check the kingdom number.")
        assert unknown.color == EmbedColors.WARNING
        # The caller typed nothing here: the wrong number is in the settings.
        from_settings = await scout(not_found, typed=False)
        assert from_settings.title == "No data about kingdom 795" and "`/settings`" in from_settings.description

        nobody = await scout(_ranking([]))
        assert nobody.title == "Nobody to scout in kingdom 830"
        assert nobody.description == "Its Mystic Trial ranking is empty right now."

    asyncio.run(check())


def _stats_interaction():
    return SimpleNamespace(
        user=SimpleNamespace(id=1, name="Tester", discriminator="0", display_name="Tester"),
        guild=None,
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
        edit_original_response=AsyncMock(),
        delete_original_response=AsyncMock(),
    )


class _PlayerInfo:
    def __init__(self, result):
        self.result = result

    async def get_player_info(self, player_id, *, bulk=False):
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_stats_reports_lookup_outage_instead_of_not_found():
    tracking = SimpleNamespace(track_player_lookup=AsyncMock())
    handler = PlayerInfoHandler(_PlayerInfo(PlayerLookupUnavailable("down")), object(), tracking, None)
    interaction = _stats_interaction()

    asyncio.run(handler._handle_player_stats_slash(interaction, "277720981"))

    # Problems stay private: they replace the private receipt instead of being posted.
    interaction.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
    interaction.followup.send.assert_not_awaited()
    embed = interaction.edit_original_response.call_args.kwargs["embed"]
    assert embed.title == "The profile did not load" and embed.color == EmbedColors.ERROR
    assert "`277720981` was not checked" in embed.description and "Try again in a minute." in embed.description
    tracking.track_player_lookup.assert_not_awaited()


def test_an_id_nobody_has_is_said_privately_and_recorded():
    tracking = SimpleNamespace(track_player_lookup=AsyncMock())
    handler = PlayerInfoHandler(_PlayerInfo(None), object(), tracking, None)
    interaction = _stats_interaction()
    asyncio.run(handler._handle_player_stats_slash(interaction, "123"))
    embed = interaction.edit_original_response.call_args.kwargs["embed"]
    # The caller can put it right, so it is no failure of the bot.
    assert embed.title == "Player not found" and "`123`" in embed.description and embed.color == EmbedColors.WARNING
    interaction.followup.send.assert_not_awaited()
    assert tracking.track_player_lookup.await_args.kwargs["success"] is False


def test_the_player_card_is_drawn_off_the_event_loop_and_posted_publicly(monkeypatch):
    loop_thread = threading.get_ident()
    drawn = []
    original_render = card_renderer.render_player_card

    def recording_render(heroes, gear, assets=None):
        drawn.append((threading.get_ident(), len(heroes), [item["equipid"] for item in gear]))
        return original_render(heroes, gear, assets)

    monkeypatch.setattr(card_renderer, "render_player_card", recording_render)
    gear = _hero_gear(lords_equip_show=True, lord_equipment=_lord_equipment(16, 205, 205, 204))
    profile = _profile("277720981", name="Moonberry", vip=3, hero_gear=gear)
    service = SimpleNamespace(get_player=AsyncMock())
    rankings = _rankings([BoardEntry(rank=4, value=10, text="10", player_id="277720981")])
    tracking = SimpleNamespace(track_player_lookup=AsyncMock())
    handler = PlayerInfoHandler(
        _PlayerInfo(_player(profile, profilePhoto="1234")), object(), tracking, service, leaderboard_service=rankings
    )
    interaction = _stats_interaction()

    asyncio.run(handler._handle_player_stats_slash(interaction, "277720981"))

    ((thread, heroes, items),) = drawn
    assert thread != loop_thread and heroes == 1 and items == [slot * 1000 + 16 for slot in range(1, 7)]
    # Everything but the place in the ranking came with the lookup.
    service.get_player.assert_not_awaited()
    # The card is the public post; the private receipt is removed.
    sent = interaction.followup.send.call_args.kwargs
    assert "ephemeral" not in sent
    interaction.edit_original_response.assert_awaited_once_with(content="Player card ready.")
    interaction.delete_original_response.assert_awaited_once()
    embed = sent["embed"]
    assert sent["file"].filename == "player_card.png"
    assert embed.image.url == "attachment://player_card.png"
    assert embed.thumbnail.url is None  # what is not a URL is not sent to Discord
    assert embed.description.split("\n") == [
        "[FKA] FateKillsAll, kingdom 830",
        "Power **773.16M**",
        "Town Center TG8, VIP 3",
        "Mystic Trial #4, 10 stages",
        "Governor ID `277720981`",
        f"Heroes as of <t:{STORED}:D>",
    ]
    assert embed.fields == []


def test_scout_options_are_optional_and_bad_values_are_rejected_privately():
    from discord.ext import commands

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    handler = PlayerInfoHandler(object(), bot, object(), SimpleNamespace())
    handler.register_commands()
    command = bot.tree.get_command("scout")
    assert bot.tree.get_command("player") is not None and bot.tree.get_command("stats") is None
    assert [parameter.name for parameter in command.parameters] == ["kingdom", "top"]
    kingdom = command.get_parameter("kingdom")
    assert (kingdom.min_value, kingdom.max_value, kingdom.required) == (1, 99999, False)
    top = command.get_parameter("top")
    assert (top.min_value, top.max_value, top.required, top.default) == (1, 10, False, 5)

    for kingdom_number, players in ((0, 5), (100000, 5), (830, 0), (830, 11)):
        interaction = _scout_interaction()
        asyncio.run(handler._handle_scout_slash(interaction, kingdom_number, players))
        interaction.response.defer.assert_not_awaited()
        assert interaction.response.send_message.call_args.kwargs["ephemeral"] is True

    # Without the game data there is nothing to scout: said privately, before any lookup.
    unconfigured = PlayerInfoHandler(object(), object(), object(), None)
    interaction = _scout_interaction()
    asyncio.run(unconfigured._handle_scout_slash(interaction, 830))
    interaction.response.defer.assert_not_awaited()
    assert interaction.response.send_message.call_args.kwargs["embed"].title == "Scouting is not available"
