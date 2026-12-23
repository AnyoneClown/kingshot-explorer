import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from handlers.kvk_handler import KVKCompareView, KVKHandler
from handlers.kvk_text import compact, direct_matchups, ranked_rows
from handlers.ui import EmbedColors
from services.card_drawing import compact_number
from services.kvk_tracker import KvkRecord
from datetime import UTC


def _interaction(guild_id=None):
    return SimpleNamespace(
        user=SimpleNamespace(id=1, name="Tester", discriminator="0"),
        guild=SimpleNamespace(id=guild_id) if guild_id else None,
        guild_id=guild_id,
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock(), edit_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(edit=AsyncMock()))),
        edit_original_response=AsyncMock(),
        delete_original_response=AsyncMock(),
    )


def _settings(kingdom):
    return SimpleNamespace(get_settings=AsyncMock(return_value=SimpleNamespace(kingdom_id=kingdom)))


def _history(count):
    return [
        {"season_id": count - index, "season_date": "2026-09-05", "opponent": 831, "castleResult": "win",
         "prepResult": "loss"}
        for index in range(count)
    ]


def _comparison(history=()):
    history = list(history)
    summary = {"history": history, "matchCount": len(history), "wins": len(history), "losses": 0, "winRate": 100,
               "prepWins": 0, "prepLosses": len(history)}
    return {"success": True, "data": {
        "kingdom_a": summary, "kingdom_b": summary, "score": {"830": 0, "831": 0},
        "head_to_head": {"available": True, "matches": history, "kingdom_a": summary, "kingdom_b": summary},
    }}


def test_history_is_one_card_without_controls():
    async def check():
        history = _history(13)
        stats = {"history": history, "latestMatch": history[0], "matchCount": 13, "wins": 0, "losses": 13, "winRate": 0}
        service = SimpleNamespace(get_kingdom_stats=AsyncMock(return_value={"success": True, "data": stats}))
        handler = KVKHandler(service, object(), dossier_service=SimpleNamespace())
        interaction = _interaction()
        await handler._handle_kvk(interaction, 830)

        service.get_kingdom_stats.assert_awaited_once_with(830)
        # Acknowledged privately even with a typed kingdom: only the card is public.
        interaction.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
        sent = interaction.followup.send.call_args.kwargs
        assert "ephemeral" not in sent
        # The record and the last ten seasons are on the card: no buttons, no paged text.
        assert "view" not in sent
        assert [file.filename for file in sent["files"]] == ["kvk-history.png"]
        assert sent["files"][0].fp.read(8) == b"\x89PNG\r\n\x1a\n"
        embed = sent["embed"]
        assert embed.color == EmbedColors.INFO
        assert embed.title == "KvK history of kingdom 830"
        assert embed.image.url == "attachment://kvk-history.png"
        # The text only says what the picture does not: the date of the last match.
        assert embed.description == "Last match: #13 against K831 on 5 Sep 2026. Castle won, preparation lost."
        assert not embed.fields and embed.footer.text is None

    asyncio.run(check())


def test_history_without_a_card_is_text_with_the_last_ten_matches(monkeypatch):
    async def check():
        history = _history(13)
        stats = {"history": history, "latestMatch": history[0], "matchCount": 13, "wins": 0, "losses": 13, "winRate": 0}
        service = SimpleNamespace(get_kingdom_stats=AsyncMock(return_value={"success": True, "data": stats}))
        handler = KVKHandler(service, object())

        def broken(*args, **kwargs):
            raise RuntimeError("no fonts")

        monkeypatch.setattr("handlers.kvk_handler.kvk_card_renderer.render_kvk_history_card", broken)
        interaction = _interaction()
        await handler._handle_kvk(interaction, 830)
        sent = interaction.followup.send.call_args.kwargs
        assert sent["files"] == [] and "view" not in sent
        embed = sent["embed"]
        assert embed.image.url is None
        # A count nobody knows (preparation here) is left out.
        assert embed.description == "Castle 0-13"
        # Newest first, five matches a field, ten in all.
        assert [field.name for field in embed.fields] == ["Last matches", "Last matches (continued)"]
        first, second = (field.value for field in embed.fields)
        assert first.startswith("**#13 against K831**, 5 Sep 2026\nCastle won, preparation lost\n**#12 against ")
        assert first.count("Castle") == second.count("Castle") == 5
        assert second.startswith("**#8 against ") and "#3 " not in second

        assert handler._build_history_embed(830, {}).description == "Match history did not load."
        oversized = handler._build_history_embed(830, {"history": [{"season_date": "x" * 2000}] * 20, "matchCount": 20})
        assert all(len(field.value) <= 1024 for field in oversized.fields) and len(oversized) <= 6000

    asyncio.run(check())


def test_a_kingdom_without_matches_gets_a_sentence_and_no_picture():
    async def check():
        empty = {"history": [], "matchCount": 0, "wins": 0, "losses": 0}
        service = SimpleNamespace(get_kingdom_stats=AsyncMock(return_value={"success": True, "data": empty}))
        interaction = _interaction()
        await KVKHandler(service, object())._handle_kvk(interaction, 1999)
        sent = interaction.followup.send.call_args.kwargs
        assert sent["files"] == [] and sent["embed"].image.url is None and not sent["embed"].fields
        assert sent["embed"].description == "No KvK matches recorded for kingdom 1999 yet."

        # The same in a comparison: a picture only when one of the two has a record.
        met = _comparison(_history(2))["data"]
        for data, text, files in (
            (dict(met, kingdom_a=empty), "Kingdom 1999 has no recorded KvK matches yet.", 1),
            (dict(met, kingdom_a=empty, kingdom_b=empty), "Neither kingdom has a recorded KvK match yet.", 0),
        ):
            service = SimpleNamespace(compare_kingdoms=AsyncMock(return_value={"success": True, "data": data}))
            interaction = _interaction()
            await KVKHandler(service, object())._handle_kvk(interaction, 1999, 831)
            sent = interaction.followup.send.call_args.kwargs
            assert sent["embed"].description == text and len(sent["files"]) == files and not sent["embed"].fields

    asyncio.run(check())


def test_the_record_as_text_says_the_run_and_both_sides_of_the_castle():
    handler = KVKHandler(SimpleNamespace(), object())
    stats = {"wins": 8, "losses": 4, "prepWins": 6, "prepLosses": 6, "currentStreak": "W2",
             "attacks": 6, "castleCaptures": 1, "defenses": 6, "defensesHeld": 4}
    assert handler._record_text(stats).split("\n") == [
        "Castle 8-4, won the last 2",
        "Preparation 6-6",
        "Attacked 6 times, took the castle 1 time",
        "Defended 6 times, held it 4 times",
    ]
    assert handler._record_text(dict(stats, currentStreak="L1")).startswith("Castle 8-4, lost the last one\n")


def test_comparison_says_how_often_the_two_met_and_who_won():
    async def check():
        service = SimpleNamespace(compare_kingdoms=AsyncMock(return_value=_comparison(_history(12))))
        handler = KVKHandler(service, object())
        interaction = _interaction()
        await handler._handle_kvk(interaction, 830, 831)

        service.compare_kingdoms.assert_awaited_once_with(830, 831)
        sent = interaction.followup.send.call_args.kwargs
        # Without a dossier service there is nothing to press.
        assert "view" not in sent
        assert [file.filename for file in sent["files"]] == ["kvk-compare.png"]
        embed = sent["embed"]
        assert embed.title == "KvK: kingdom 830 vs 831"
        assert embed.image.url == "attachment://kvk-compare.png"
        assert embed.description.split("\n") == [
            "They met 12 times.",
            "Castle: K830 won 12, K831 won 0",
            "Preparation: K830 won 0, K831 won 12",
            "The last was KvK #12: K830 won the castle battle, K831 won preparation.",
        ]
        assert embed.fields == [] and embed.footer.text is None

        def text(count, matches=(), available=True):
            data = {"available": available, "matches": list(matches), "kingdom_a": {"matchCount": count}}
            return direct_matchups(830, 831, data)

        assert text(2, _history(2), available=False) == "Their direct matches did not load."
        assert text(0) == "They have not met in a KvK yet."
        swept = {"season_id": 9, "castleResult": "loss", "prepResult": "loss"}
        assert text(1, [swept]) == "They met once, in KvK #9: K831 won both the castle battle and preparation."
        assert text(1, [{"season_id": 24, "castleResult": "unknown"}]) == "They met once, in KvK #24: no result yet."

    asyncio.run(check())


def test_comparison_without_a_card_keeps_the_numbers_as_text(monkeypatch):
    async def check():
        service = SimpleNamespace(compare_kingdoms=AsyncMock(return_value=_comparison(_history(1))))
        handler = KVKHandler(service, object())

        def broken(*args, **kwargs):
            raise RuntimeError("no fonts")

        monkeypatch.setattr("handlers.kvk_handler.kvk_card_renderer.render_kvk_compare_card", broken)
        interaction = _interaction()
        await handler._handle_kvk(interaction, 830, 831)
        sent = interaction.followup.send.call_args.kwargs
        assert sent["files"] == []
        assert sent["embed"].description.startswith("They met once, in KvK #1: ")
        assert [(field.name, field.value) for field in sent["embed"].fields] == [
            ("Kingdom 830", "Castle 1-0\nPreparation 0-1"), ("Kingdom 831", "Castle 1-0\nPreparation 0-1"),
        ]

        service.compare_kingdoms = AsyncMock(return_value={"success": False})
        failed = _interaction()
        await handler._handle_kvk(failed, 830, 831)
        # The failure replaces the private receipt instead of being posted in the channel.
        assert failed.edit_original_response.call_args.kwargs["embed"].title == "Comparison failed"
        failed.followup.send.assert_not_awaited()

    asyncio.run(check())


def test_a_match_line_says_only_what_is_known():
    handler = KVKHandler(SimpleNamespace(), object())
    line = handler._format_history_line(
        {"season_id": 13, "season_date": "2026-04-25", "opponent": 892, "side": "defender",
         "castleResult": "win", "prepResult": "loss", "prepPoints": 3_000_000_000, "opponentPrepPoints": 2_000_000_000}
    )
    assert line == "**#13 against K892**, 25 Apr 2026, defending\nCastle won, preparation lost, 3B to 2B"
    assert handler._format_history_line({"season_id": None, "castleResult": None}) == "**#? against K?**\nNo result yet"
    assert handler._build_latest_match_summary({"season_id": 13, "opponent": 892, "castleResult": "win"}) == (
        "Last match: #13 against K892. Castle won."
    )


def test_kvk_is_one_command_with_optional_kingdoms_validated_before_deferring():
    from discord import Intents, app_commands
    from discord.ext import commands

    bot = commands.Bot(command_prefix="!", intents=Intents.none())
    KVKHandler(SimpleNamespace(), bot, dossier_service=SimpleNamespace()).register_commands()
    command = bot.tree.get_command("kvk")
    assert isinstance(command, app_commands.Command)  # no history/compare/prep subcommands
    assert [parameter.name for parameter in command.parameters] == ["kingdom", "opponent"]
    for parameter in command.parameters:
        assert (parameter.min_value, parameter.max_value, parameter.required) == (1, 99999, False)

    async def check():
        handler = KVKHandler(SimpleNamespace(get_kingdom_stats=AsyncMock(), compare_kingdoms=AsyncMock()), object(),
                             dossier_service=SimpleNamespace(build_dossier=AsyncMock()))
        cases = [
            (handler._handle_kvk, (0,)),
            (handler._handle_kvk, (100000,)),
            (handler._handle_kvk, (830, 830)),
            (handler._handle_kvk, (830, -1)),
            (handler._handle_kvk, (None, 0)),
            (handler._handle_kvk_prep, (830, 830)),
        ]
        for method, args in cases:
            interaction = _interaction()
            await method(interaction, *args)
            interaction.response.defer.assert_not_awaited()
            assert interaction.response.send_message.call_args.kwargs["ephemeral"] is True
        handler._kvk_service.get_kingdom_stats.assert_not_awaited()
        handler._kvk_service.compare_kingdoms.assert_not_awaited()
        handler._dossier_service.build_dossier.assert_not_awaited()

    asyncio.run(check())


def test_kvk_uses_the_servers_kingdom_when_none_is_named():
    async def check():
        stats = {"history": [], "matchCount": 0, "wins": 0, "losses": 0}
        service = SimpleNamespace(
            get_kingdom_stats=AsyncMock(return_value={"success": True, "data": stats}),
            compare_kingdoms=AsyncMock(return_value=_comparison()),
        )
        handler = KVKHandler(service, object(), guild_configuration_service=_settings(795))

        # /kvk: the history of the server's kingdom, posted publicly after a private lookup.
        interaction = _interaction(guild_id=10)
        await handler._handle_kvk(interaction)
        interaction.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
        service.get_kingdom_stats.assert_awaited_once_with(795)
        sent = interaction.followup.send.call_args.kwargs
        assert sent["embed"].title == "KvK history of kingdom 795" and "ephemeral" not in sent
        interaction.edit_original_response.assert_awaited_once_with(content="KvK report ready.")
        interaction.delete_original_response.assert_awaited_once()

        # /kvk opponent:831: the server's kingdom against the opponent.
        versus = _interaction(guild_id=10)
        await handler._handle_kvk(versus, None, 831)
        service.compare_kingdoms.assert_awaited_once_with(795, 831)
        assert versus.followup.send.call_args.kwargs["embed"].title == "KvK: kingdom 795 vs 831"

        # The opponent is the server's own kingdom: said privately, nothing is posted.
        same = _interaction(guild_id=10)
        await handler._handle_kvk(same, None, 795)
        embed = same.edit_original_response.call_args.kwargs["embed"]
        assert embed.title == "Same kingdom twice" and "This server's kingdom is 795" in embed.description
        same.followup.send.assert_not_awaited()
        assert service.compare_kingdoms.await_count == 1

        # No kingdom anywhere: a private hint.
        for handler, guild_id, hinted in (
            (KVKHandler(service, object(), guild_configuration_service=_settings(None)), 10, True),
            (KVKHandler(service, object()), None, False),
        ):
            asked = _interaction(guild_id=guild_id)
            await handler._handle_kvk(asked, None, 831)
            asked.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
            embed = asked.edit_original_response.call_args.kwargs["embed"]
            assert embed.title == "Which kingdom?" and "`/kvk kingdom:830`" in embed.description
            assert ("`/settings`" in embed.description) is hinted
            asked.followup.send.assert_not_awaited()
        assert service.compare_kingdoms.await_count == 1

        # A failed lookup after the private acknowledgement stays private.
        service.get_kingdom_stats = AsyncMock(return_value={"success": False, "message": "down"})
        handler = KVKHandler(service, object(), guild_configuration_service=_settings(795))
        failed = _interaction(guild_id=10)
        await handler._handle_kvk(failed)
        assert failed.edit_original_response.call_args.kwargs["embed"].title == "Could not load kingdom 795"
        failed.followup.send.assert_not_awaited()

    asyncio.run(check())


def _dossier(**overrides):
    def ok(data):
        return {"ok": True, "data": data, "error": None}

    castle = {"taken": 8, "lost": 3, "last": {
        "taken": True, "opponent": 669, "date": "2026-10-10", "king": "Nyan", "latest_kvk": False,
    }}
    rows = [{"rank": index, "name": f"Player {index}", "abbr": "TOP", "player_id": f"12500000{index}",
             "score": 1_230_000_000 // index}
            for index in range(1, 6)]
    history = {"matchCount": 3, "wins": 2, "losses": 1, "prepWins": 1, "prepLosses": 2, "currentStreak": "W2",
               "recent": [{"season_id": 13, "opponent": 892, "castleResult": "win", "prepResult": "loss"}]}
    intel = {
        "grade": "C",
        "castle": ok(castle),
        "alliances": ok([{"abbr": "TOP", "name": "Top Alliance", "power": 12_300_000_000}]),
        "top_power": ok(rows), "top_kills": ok(rows), "kvk_history": ok(history),
    }
    lost = {"taken": False, "opponent": 845, "date": "2026-12-05", "king": "Zero", "latest_kvk": True}
    intel_b = dict(intel, grade=None, castle=ok({"taken": 0, "lost": 1, "last": lost}))
    dossier = {
        "kingdom_a": intel, "kingdom_b": intel_b,
        "head_to_head": ok({"match_count": 1, "kingdom_a": {"wins": 0, "losses": 1, "prepWins": 1, "prepLosses": 0},
                            "recent": [{"season_id": 9, "opponent": 831, "castleResult": "loss", "prepResult": "win"}]}),
    }
    dossier.update(overrides)
    return dossier


def test_prep_dossier_embed_is_readable_and_tolerates_missing_sections():
    handler = KVKHandler(SimpleNamespace(), object())
    embed = handler._build_dossier_embed(830, 831, _dossier())
    fields = {field.name: field.value for field in embed.fields}

    assert embed.title == "KvK prep: kingdom 830 vs 831"
    assert embed.description == "They met once, in KvK #9: K831 won the castle battle, K830 won preparation."
    assert fields["Kingdom 830"].split("\n") == [
        "Grade C on Jeabslist, among kingdoms of a similar age",
        "Castles in KvK: 8 taken, 3 lost",
        "Took the castle of K669 on 10 Oct 2026, **Nyan** became king",
        "Castle 2-1, won the last 2",
        "Preparation 1-2",
        "Last match: #13 against K892, castle won, preparation lost",
    ]
    # Without a grade the block begins with the castles.
    assert fields["Kingdom 831"].split("\n")[:2] == [
        "Castles in KvK: 0 taken, 1 lost",
        "Lost its castle to K845 in the last KvK, **Zero** became king",
    ]
    # Who holds a castle now is not known, so nothing says it.
    assert not any(word in str(embed.to_dict()) for word in ("holds", "right now", "The king's"))
    assert fields["K830 top alliances"] == "1. [TOP] Top Alliance · 12.3B"
    assert fields["K830 top power"].startswith("1. [TOP] Player 1 · 1.23B")
    assert embed.footer.text is None
    assert len(embed.fields) <= 25 and len(embed) <= 6000

    broken = {"ok": False, "data": None, "error": "game gateway error"}
    partial = _dossier(head_to_head=broken)
    partial["kingdom_a"] = dict(partial["kingdom_a"], grade=None, castle=broken, alliances=broken, kvk_history=broken)
    partial["kingdom_b"] = dict(partial["kingdom_b"], top_kills={"ok": True, "data": [], "error": None})
    embed = handler._build_dossier_embed(830, 831, partial)
    fields = {field.name: field.value for field in embed.fields}
    assert fields["Kingdom 830"] == "Castle history did not load.\nMatch history did not load."
    assert fields["K830 top alliances"] == "Did not load."
    assert fields["K831 top kills"] == "The ranking is empty."
    assert embed.description == "Their direct matches did not load."

    unknown = _dossier()
    unknown["kingdom_a"].update(
        grade=None, castle={"ok": True, "data": {"taken": None, "lost": None, "last": None}, "error": None},
        kvk_history={"ok": True, "data": {"matchCount": 0}, "error": None},
    )
    embed = handler._build_dossier_embed(830, 831, unknown, pictures=True)
    assert [field.name for field in embed.fields] == ["Kingdom 830", "Kingdom 831"]
    assert embed.fields[0].value == "No recorded KvK matches yet"

    huge = _dossier()
    long_row = {"rank": 1, "name": "N" * 500, "abbr": "TOP", "score": 1}
    for intel in (huge["kingdom_a"], huge["kingdom_b"]):
        intel["top_power"] = {"ok": True, "data": [long_row] * 100, "error": None}
        intel["castle"]["data"]["last"]["king"] = "@everyone" + "x" * 500
    embed = handler._build_dossier_embed(830, 831, huge)
    assert len(embed) <= 6000 and all(len(field.value) <= 1024 for field in embed.fields)
    assert "@everyone" not in str(embed.fields[0].value)


def test_a_player_without_a_name_is_a_governor_id_and_never_the_internal_number():
    rows = [
        {"rank": 1, "name": None, "abbr": "KOR", "player_id": "125276803", "score": 5},
        {"rank": 2, "name": None, "abbr": None, "player_id": None, "score": None},
        {"rank": 3, "name": "\ua9c1", "abbr": None, "player_id": "7", "score": 1},
    ]
    section = {"ok": True, "data": rows, "error": None}
    first, second, third = ranked_rows(section, "score")
    assert (first.name, second.name) == ("ID 125276803", "No name")
    assert (third.stand_in, second.stand_in) == ("ID 7", "")
    handler = KVKHandler(SimpleNamespace(), object())
    assert handler._format_ranked_players(section).split("\n")[:2] == ["1. [KOR] ID 125276803 · 5", "2. No name · ?"]
    alliances = {"ok": True, "data": [{"abbr": None, "name": None, "power": 5}], "error": None}
    assert handler._format_ranked_alliances(alliances) == "1. No name · 5"

    entries = [
        {"rank": 1, "playerId": "124110655", "kingdom": 830, "score": 3},
        # Kept before the move to Jeabslist: only the internal number.
        {"rank": 2, "uid": 30527435, "kingdom": 830, "score": 2},
        {"rank": 3, "uid": 30527436, "kingdom": 830, "score": 1, "name": "gixx", "tag": "KOR"},
    ]
    record = KvkRecord(kingdom=830, season=21, opponent=748, boards={"5": {"final": True, "entries": entries}})
    assert handler._top_of_last_day(830, record) == "Top of day 5: ID 124110655 3, No name 2, [KOR] gixx 1"


def test_without_a_data_source_the_dossier_names_it():
    async def check():
        interaction = _interaction()
        await KVKHandler(SimpleNamespace(), object())._handle_kvk_prep(interaction, 830, 831)
        embed = interaction.response.send_message.call_args.kwargs["embed"]
        assert "Jeabslist" in embed.description and "KingShot Data API" not in embed.description

    asyncio.run(check())


def test_comparison_offers_the_public_prep_dossier_as_its_only_button():
    async def check():
        service = SimpleNamespace(compare_kingdoms=AsyncMock(return_value=_comparison()))
        dossier_service = SimpleNamespace(build_dossier=AsyncMock(return_value=_dossier()))
        handler = KVKHandler(service, object(), dossier_service=dossier_service)
        interaction = _interaction()
        message = interaction.followup.send.return_value
        await handler._handle_kvk(interaction, 830, 831)
        sent = interaction.followup.send.call_args.kwargs
        view = sent["view"]
        assert isinstance(view, KVKCompareView) and view.timeout == 900
        assert [item.label for item in view.children] == ["Prep dossier"]
        assert view.message is message

        click = _interaction()
        await view.dossier_button.callback(click)
        dossier_service.build_dossier.assert_awaited_once_with(830, 831)
        # Acknowledged privately; the dossier is the one public post, a failure would stay private.
        click.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
        click.edit_original_response.assert_awaited_once_with(content="Prep dossier ready.")
        posted = click.followup.send.call_args
        first, second = posted.kwargs["embeds"]
        assert first.title == "KvK prep: kingdom 830 vs 831"
        # Rankings are two picture cards; the castles and the record stay as text.
        assert first.image.url == "attachment://kvk-prep-alliances.png"
        assert second.image.url == "attachment://kvk-prep-players.png"
        assert [file.filename for file in posted.kwargs["files"]] == ["kvk-prep-alliances.png", "kvk-prep-players.png"]
        assert [field.name for field in first.fields] == ["Kingdom 830", "Kingdom 831"]
        # The second embed is there for its picture alone.
        assert second.title is None and second.description is None and second.footer.text is None
        assert "ephemeral" not in posted.kwargs

        # Two dossiers a minute per user: the third click is refused privately.
        await view.dossier_button.callback(_interaction())
        limited = _interaction()
        await view.dossier_button.callback(limited)
        assert dossier_service.build_dossier.await_count == 2
        assert "Slow down" in limited.response.send_message.call_args.args[0]
        assert limited.response.send_message.call_args.kwargs["ephemeral"] is True

        # Anyone else who presses gets the same dossier privately, not a refusal.
        stranger = _interaction()
        stranger.user.id = 2
        assert not await view.interaction_check(stranger)
        stranger.response.send_message.assert_not_awaited()
        stranger.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
        private = stranger.followup.send.call_args.kwargs
        assert private["ephemeral"] is True and private["embeds"][0].title == "KvK prep: kingdom 830 vs 831"
        stranger.delete_original_response.assert_not_awaited()

        # A failed dossier is said privately in place of the receipt.
        dossier_service.build_dossier = AsyncMock(side_effect=RuntimeError("down"))
        broken = _interaction()
        broken.user.id = 3
        await view.dossier_button.callback(broken)
        assert broken.edit_original_response.call_args.kwargs["embed"].title == "Something went wrong"
        broken.followup.send.assert_not_awaited()

        # The button visibly expires.
        await view.on_timeout()
        assert all(item.disabled for item in view.children)
        message.edit.assert_awaited_once()

    asyncio.run(check())


def test_history_shows_the_running_kvk_and_its_prep_points():
    from datetime import datetime, timedelta

    from services.kvk_tracker import KvkRecord

    async def check():
        now = datetime.now(UTC)
        start = now - timedelta(days=1, hours=6)  # preparation day 2
        battle = start + timedelta(days=4, hours=10)
        stages = [start - timedelta(days=3), start - timedelta(days=2), start - timedelta(days=1), start, battle,
                  battle + timedelta(hours=12), battle + timedelta(days=3)]
        record = KvkRecord(
            kingdom=830, season=24, opponent=831, attack_side=831,
            stage_times=[int(stamp.timestamp()) for stamp in stages],
            prep={"points": 3_000_000_000, "opponentPoints": 2_000_000_000, "days": [
                {"day": 1, "points": 2_000_000_000, "opponentPoints": 1_500_000_000, "leader": 830},
                {"day": 2, "points": 1_000_000_000, "opponentPoints": 500_000_000, "leader": 830},
            ]},
            boards={"2": {"final": False, "entries": [
                {"rank": 1, "uid": 7, "kingdom": 831, "score": 9_000_000},
                {"rank": 2, "uid": 8, "kingdom": 830, "score": 8_000_000, "name": "Ann", "tag": "ABC"},
            ]}},
        )
        history = [{"season_id": 21, "season_date": battle.date().isoformat(), "opponent": 831,
                    "castleResult": "unknown", "prepResult": "unknown"}]
        stats = {"history": history, "latestMatch": history[0], "matchCount": 1, "wins": 0, "losses": 0}
        service = SimpleNamespace(get_kingdom_stats=AsyncMock(return_value={"success": True, "data": stats}))
        details = SimpleNamespace(seasons=AsyncMock(return_value=[record]))
        handler = KVKHandler(service, object(), details_service=details)
        interaction = _interaction()
        await handler._handle_kvk(interaction, 830)

        details.seasons.assert_awaited_once_with(830)
        embed = interaction.followup.send.call_args.kwargs["embed"]
        # The running KvK takes the place of the sentence about the last match.
        assert embed.description is None
        (field,) = embed.fields
        assert field.name == "KvK now against K831, preparation day 2"
        assert field.value.split("\n") == [
            f"Castle battle <t:{int(battle.timestamp())}:f>, K830 defends",
            "Preparation **3B** to 2B",
            "Days won: 1 and 2",
            "Top of day 2: [ABC] Ann 8M",
        ]
        assert embed.footer.text is None
        # kingshot.net's row of the same KvK carries the points.
        assert history[0]["prepPoints"] == 3_000_000_000

    asyncio.run(check())


def _forecast():
    from datetime import datetime, timedelta

    from services.kvk_forecast_service import KvkForecast

    draw = datetime.now(UTC).replace(microsecond=0) + timedelta(days=3)
    return KvkForecast(kingdom=830, draw_at=draw, battle_at=draw + timedelta(days=6, hours=10), lowest=588, highest=927,
                       closest=(621, 699, 835, 673, 751))


def _record_since(days):
    """A KvK whose event ended (or, with a negative number, ends) so many days ago; its battle is 2.5 days before."""
    from datetime import datetime, timedelta

    end = datetime.now(UTC) - timedelta(days=days)
    stages = [end - timedelta(days=before) for before in (11, 10, 9, 8, 2.5, 2, 0)]
    return KvkRecord(kingdom=830, season=24, opponent=914, winner=830, stage_times=[int(at.timestamp()) for at in stages])


def test_between_two_kvks_the_next_one_is_a_field_of_its_own():
    async def check():
        history = _history(3)
        stats = {"history": history, "matchCount": 3, "wins": 3, "losses": 0}
        service = SimpleNamespace(get_kingdom_stats=AsyncMock(return_value={"success": True, "data": stats}))
        forecast = _forecast()
        forecasts = SimpleNamespace(next_kvk=AsyncMock(return_value=forecast))
        details = SimpleNamespace(seasons=AsyncMock(return_value=[_record_since(13)]))
        interaction = _interaction()
        handler = KVKHandler(service, object(), details_service=details, forecast_service=forecasts)
        await handler._handle_kvk(interaction, 830)

        forecasts.next_kvk.assert_awaited_once_with(830)
        last, following = interaction.followup.send.call_args.kwargs["embed"].fields
        assert last.name.startswith("Last KvK against K914") and following.name == "Next KvK"
        draw, battle = int(forecast.draw_at.timestamp()), int(forecast.battle_at.timestamp())
        assert following.value.split("\n") == [
            f"Draw expected <t:{draw}:f>, <t:{draw}:R>",
            f"Preparation from <t:{battle - 468000}:f>",
            f"Castle battle <t:{battle}:f>",
            "The draw decides the opponent. It should be one of kingdoms 588 to 927.",
            "Closest in strength: K621, K699, K835, K673, K751",
        ]
        # No odds: the best of them is about 2%, and nobody is called the opponent.
        assert "%" not in following.value and "your opponent" not in following.value

        # Nothing to say: no field, and the sentence about the last match stays.
        forecasts.next_kvk = AsyncMock(return_value=None)
        interaction = _interaction()
        await KVKHandler(service, object(), forecast_service=forecasts)._handle_kvk(interaction, 830)
        embed = interaction.followup.send.call_args.kwargs["embed"]
        assert not embed.fields and embed.description.startswith("Last match: ")

    asyncio.run(check())


@pytest.mark.parametrize("ended", [-10, -4, -2.2])
def test_a_kept_forecast_gives_way_to_a_drawn_kvk(ended):
    # In matchmaking, in preparation and in battle the opponent is known.
    embed = KVKHandler(object(), object())._build_history_embed(
        830, {"history": _history(1), "matchCount": 1}, pictures=True, details=_record_since(ended), forecast=_forecast()
    )
    assert len(embed.fields) == 1 and "against K914" in embed.fields[0].name


def test_a_preparation_day_without_a_leader_is_neither_won_nor_lost():
    record = KvkRecord(kingdom=830, season=24, opponent=831, prep={"points": 5, "opponentPoints": 4, "days": [
        {"day": 1, "points": 2, "opponentPoints": 1, "leader": 830},
        {"day": 2, "points": 1, "opponentPoints": 2, "leader": 831},
        {"day": 3, "points": 0, "opponentPoints": 0, "leader": None},
    ]})

    _, text = KVKHandler(object(), object())._details_field(830, record)

    assert "Days won: 1. Lost: 2" in text.split("\n") and "3" not in text


def test_a_finished_kvk_is_told_in_the_past():
    from datetime import datetime, timedelta

    now = datetime.now(UTC)
    stages = [int((now - timedelta(days=days)).timestamp()) for days in (16, 15, 14, 13, 9, 8, 5)]
    days = [{"day": day, "points": 1, "opponentPoints": 2, "leader": 831} for day in (1, 2, 3)]
    record = KvkRecord(kingdom=830, season=24, opponent=831, attack_side=830, winner=831, stage_times=stages,
                       prep={"points": 3, "opponentPoints": 6, "days": days})

    name, text = KVKHandler(object(), object())._details_field(830, record)

    assert name == "Last KvK against K831, castle lost"
    assert text.split("\n") == [
        f"Castle battle <t:{stages[4]}:f>, K830 attacked", "Preparation **3** to 6", "Days lost: 1, 2 and 3",
    ]


@pytest.mark.parametrize(
    ("value", "text"),
    [(999, "999"), (999_994, "999.99K"), (999_999, "1M"), (999_999_999, "1B"), (12_400_000_000, "12.4B"), (-1500, "-1.5K")],
)
def test_large_numbers_never_read_1000k(value, text):
    assert compact_number(value) == text and compact(value) == text
