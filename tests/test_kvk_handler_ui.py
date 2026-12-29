import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from discord import app_commands
from discord.ext import commands

from handlers.kvk_handler import KVKHandler, KvkTopsButton, comparison_view
from handlers.kvk_text import compact, direct_matchups, ranked_rows
from handlers.ui import EmbedColors
from services.card_drawing import compact_number
from services.kvk_forecast_service import KvkForecast
from services.kvk_tracker import KvkRecord


def _interaction(guild_id=None, *, user_id=1, locale="en-US"):
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id, name="Tester", discriminator="0"),
        locale=locale,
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
        # The last match is the first one listed: it is not told twice.
        assert embed.title == "KvK history of kingdom 830" and embed.description is None
        # Newest first, five matches a field, ten in all.
        assert [field.name for field in embed.fields] == ["All KvKs", "Last matches", "Last matches (continued)"]
        record, first, second = (field.value for field in embed.fields)
        # A count nobody knows (preparation here) is left out.
        assert record == "Castle 0-13"
        assert first.startswith("**#13 against K831**, 5 Sep 2026\nCastle won, preparation lost\n**#12 against ")
        assert first.count("Castle") == second.count("Castle") == 5
        assert second.startswith("**#8 against ") and "#3 " not in second

        assert handler._build_history_embed(830, {}).description == "Match history did not load."
        oversized = handler._build_history_embed(830, {"history": [{"season_date": "x" * 2000}] * 20, "matchCount": 20})
        assert all(len(field.value) <= 1024 for field in oversized.fields) and len(oversized) <= 6000

    asyncio.run(check())


def test_a_kingdom_without_matches_gets_a_sentence_with_its_picture():
    async def check():
        empty = {"history": [], "matchCount": 0, "wins": 0, "losses": 0}
        service = SimpleNamespace(get_kingdom_stats=AsyncMock(return_value={"success": True, "data": empty}))
        interaction = _interaction()
        await KVKHandler(service, object())._handle_kvk(interaction, 1999)
        sent = interaction.followup.send.call_args.kwargs
        assert [file.filename for file in sent["files"]] == ["kvk-history.png"] and not sent["embed"].fields
        # Said once.
        assert sent["embed"].title == "Kingdom 1999 has no recorded KvK matches yet"
        assert sent["embed"].description is None

        # The same in a comparison.
        met = _comparison(_history(2))["data"]
        for data, text in (
            (dict(met, kingdom_a=empty), "Kingdom 1999 has no recorded KvK matches yet."),
            (dict(met, kingdom_a=empty, kingdom_b=empty), "Neither kingdom has a recorded KvK match yet."),
        ):
            service = SimpleNamespace(compare_kingdoms=AsyncMock(return_value={"success": True, "data": data}))
            interaction = _interaction()
            await KVKHandler(service, object())._handle_kvk(interaction, 1999, 831)
            sent = interaction.followup.send.call_args.kwargs
            assert sent["embed"].description == text and len(sent["files"]) == 1 and not sent["embed"].fields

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
        # Who listens to the message hears what the picture is, not the title again.
        assert [(file.filename, file.description) for file in sent["files"]] == [
            ("kvk-compare.png", "KvK records of kingdoms 830 and 831 side by side")
        ]
        embed = sent["embed"]
        assert embed.title == "KvK: kingdom 830 vs 831"
        assert embed.image.url == "attachment://kvk-compare.png"
        assert embed.description.split("\n") == [
            "They met 12 times.",
            "Castle: K830 won 12, K831 won 0",
            "Preparation: K830 won 0, K831 won 12",
            "The last was KvK #12: K830 won the castle battle, K831 won the preparation.",
        ]
        assert embed.fields == [] and embed.footer.text is None

        def text(count, matches=(), available=True):
            data = {"available": available, "matches": list(matches), "kingdom_a": {"matchCount": count}}
            return direct_matchups(830, 831, data)

        assert text(2, _history(2), available=False) == "Their direct matches did not load."
        assert text(0) == "They have not met in a KvK yet."
        swept = {"season_id": 9, "castleResult": "loss", "prepResult": "loss"}
        assert text(1, [swept]) == "They met once, in KvK #9: K831 won both the castle battle and the preparation."
        # The battle was fought, and kingshot.net does not name its winner yet.
        fought = {"season_id": 24, "season_date": _in_days(-1), "castleResult": "unknown", "prepResult": "unknown"}
        assert text(1, [fought]) == "They met once, in KvK #24: no result yet."

    asyncio.run(check())


def _in_days(days):
    return f"{datetime.now(UTC) + timedelta(days=days):%Y-%m-%d}"


def _listed_early(days=3):
    """The KvK that is running, as kingshot.net may list it before its castle battle."""
    return {"season_id": 22, "season_date": _in_days(days), "opponent": 831, "castleResult": "unknown",
            "prepResult": "unknown"}


@pytest.mark.parametrize("days", [3, 0])
def test_the_running_kvk_is_no_past_meeting(days):
    async def compared(*matches):
        comparison = _comparison(matches)
        comparison["data"]["head_to_head"]["kingdom_a"] = {
            "matchCount": len(matches), "wins": 1, "losses": 0, "prepWins": 0, "prepLosses": 1,
        }
        service = SimpleNamespace(compare_kingdoms=AsyncMock(return_value=comparison))
        interaction = _interaction()
        await KVKHandler(service, object())._handle_kvk(interaction, 830, 831)
        return interaction.followup.send.call_args.kwargs["embed"].description

    listed = _listed_early(days)
    assert asyncio.run(compared(listed)) == "They have not met in a KvK yet."
    # The real last meeting is told, and the count is without the running one.
    assert asyncio.run(compared(listed, *_history(1))) == (
        "They met once, in KvK #1: K830 won the castle battle, K831 won the preparation."
    )
    assert asyncio.run(compared(listed, *_history(2))).split("\n")[::3] == [
        "They met 2 times.", "The last was KvK #2: K830 won the castle battle, K831 won the preparation.",
    ]

    # The same without the pictures of the tops.
    meetings = {"match_count": 1, "kingdom_a": {}, "recent": [listed]}
    dossier = _dossier(head_to_head={"ok": True, "data": meetings, "error": None})
    dossier["kingdom_a"]["kvk_history"]["data"]["recent"] = [listed]
    handler = KVKHandler(SimpleNamespace(), object())
    english, ukrainian = (handler._build_dossier_text(830, 831, dossier, locale=locale) for locale in (None, "uk"))
    assert english.description == "They have not met in a KvK yet."
    assert ukrainian.description == "У KvK вони ще не зустрічалися."
    day = datetime.now(UTC) + timedelta(days=days)
    assert english.fields[0].value.endswith(f"\nKvK #22 against K831, castle battle on {day.day} {day:%b %Y}")
    assert ukrainian.fields[0].value.endswith(f"\nKvK #22 проти K831, битва за замок {day:%d.%m.%Y}")


def test_a_running_castle_battle_is_no_past_meeting_though_its_preparation_is_decided():
    """The preparation ends as the battle starts, so its winner may be listed hours before the castle's."""
    running = dict(_listed_early(0), prepResult="loss")
    summary = {"matchCount": 3, "wins": 1, "losses": 1, "prepWins": 1, "prepLosses": 2}

    def text(count, matches, locale=None):
        h2h = {"available": True, "kingdom_a": {**summary, "matchCount": count}, "matches": matches}
        return direct_matchups(830, 831, h2h, locale)

    assert text(1, [running]) == "They have not met in a KvK yet."
    assert text(1, [running], "uk") == "У KvK вони ще не зустрічалися."
    # Two earlier meetings, two decided preparations: the running one is not counted among them.
    assert text(3, [running, *_history(2)]).split("\n")[:3] == [
        "They met 2 times.", "Castle: K830 won 1, K831 won 1", "Preparation: K830 won 1, K831 won 1",
    ]
    # With a castle winner it is over, whatever the hour.
    assert text(1, [dict(running, castleResult="win")]) == (
        "They met once, in KvK #22: K830 won the castle battle, K831 won the preparation."
    )

    today = datetime.now(UTC)
    assert _history_embed(history=[running, *_history(1)]).description == (
        f"KvK #22 against K831, castle battle on {today.day} {today:%b %Y}, preparation lost."
    )
    [line] = KVKHandler(object(), object())._history_lines(
        {"ok": True, "data": {"matchCount": 1, "recent": [running]}}, "uk"
    )
    assert line == f"KvK #22 проти K831, битва за замок {today:%d.%m.%Y}, підготовку програно"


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
        error = failed.edit_original_response.call_args.kwargs["embed"]
        assert (error.title, error.description, error.color) == (
            "Kingdoms 830 and 831 could not be compared", "Try again in a minute.", EmbedColors.ERROR,
        )
        failed.followup.send.assert_not_awaited()
        ukrainian = _interaction(locale="uk")
        await handler._handle_kvk(ukrainian, 830, 831)
        error = ukrainian.edit_original_response.call_args.kwargs["embed"]
        assert (error.title, error.description) == (
            "Не вдалося порівняти королівства 830 і 831", "Спробуйте ще раз за хвилину.",
        )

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
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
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
            (handler.send_tops, (830, 830)),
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
        assert sent["embed"].title == "Kingdom 795 has no recorded KvK matches yet" and "ephemeral" not in sent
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
        assert embed.title == "Same kingdom twice"
        assert embed.description == "This server's kingdom is 795. Name another opponent."
        same.followup.send.assert_not_awaited()
        assert service.compare_kingdoms.await_count == 1

        # No kingdom anywhere: a private hint.
        for handler, guild_id in (
            (KVKHandler(service, object(), guild_configuration_service=_settings(None)), 10),
            (KVKHandler(service, object()), None),
        ):
            asked = _interaction(guild_id=guild_id)
            await handler._handle_kvk(asked, None, 831)
            asked.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
            embed = asked.edit_original_response.call_args.kwargs["embed"]
            assert embed.title == "Which kingdom?" and "`/kvk kingdom:830`" in embed.description
            # A member cannot set the server's kingdom, so the settings are not mentioned.
            assert "/settings" not in embed.description
            asked.followup.send.assert_not_awaited()
        assert service.compare_kingdoms.await_count == 1

        # A failed lookup after the private acknowledgement stays private.
        service.get_kingdom_stats = AsyncMock(return_value={"success": False, "message": "down"})
        handler = KVKHandler(service, object(), guild_configuration_service=_settings(795))
        failed = _interaction(guild_id=10)
        await handler._handle_kvk(failed)
        assert failed.edit_original_response.call_args.kwargs["embed"].title == "The KvK history of kingdom 795 did not load"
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
        "castle": ok(castle),
        "alliances": ok([{"abbr": "TOP", "name": "Top Alliance", "power": 12_300_000_000}]),
        "top_power": ok(rows), "top_kills": ok(rows), "kvk_history": ok(history),
    }
    lost = {"taken": False, "opponent": 845, "date": "2026-12-05", "king": "Zero", "latest_kvk": True}
    intel_b = dict(intel, castle=ok({"taken": 0, "lost": 1, "last": lost}))
    dossier = {
        "kingdom_a": intel, "kingdom_b": intel_b,
        "head_to_head": ok({"match_count": 1, "kingdom_a": {"wins": 0, "losses": 1, "prepWins": 1, "prepLosses": 0},
                            "recent": [{"season_id": 9, "opponent": 831, "castleResult": "loss", "prepResult": "win"}]}),
    }
    dossier.update(overrides)
    return dossier


def test_the_tops_as_text_are_readable_and_tolerate_missing_sections():
    handler = KVKHandler(SimpleNamespace(), object())
    embed = handler._build_dossier_text(830, 831, _dossier())
    fields = {field.name: field.value for field in embed.fields}

    assert embed.title == "Top alliances and players of K830 and K831"
    assert embed.description == "They met once, in KvK #9: K831 won the castle battle, K830 won the preparation."
    assert fields["Kingdom 830"].split("\n") == [
        "Castles in KvK: 8 taken, 3 lost",
        "Took the castle of K669 on 10 Oct 2026, **Nyan** became king",
        "Castle 2-1, won the last 2",
        "Preparation 1-2",
        "Last match: #13 against K892, castle won, preparation lost",
    ]
    assert fields["Kingdom 831"].split("\n")[:2] == [
        "Castles in KvK: 0 taken, 1 lost",
        "Lost its castle to K845 in the last KvK, **Zero** became king",
    ]
    # Who holds a castle now is not known, so nothing says it.
    assert not any(word in str(embed.to_dict()) for word in ("holds", "right now", "The king's"))
    assert fields["K830 top alliances"] == "1. [TOP] Top Alliance **12.3B**"
    assert fields["K830 top power"].startswith("1. [TOP] Player 1 **1.23B**")
    assert embed.footer.text is None
    assert len(embed.fields) <= 25 and len(embed) <= 6000

    broken = {"ok": False, "data": None, "error": "game gateway error"}
    partial = _dossier(head_to_head=broken)
    partial["kingdom_a"] = dict(partial["kingdom_a"], castle=broken, alliances=broken, kvk_history=broken)
    partial["kingdom_b"] = dict(partial["kingdom_b"], top_kills={"ok": True, "data": [], "error": None})
    embed = handler._build_dossier_text(830, 831, partial)
    fields = {field.name: field.value for field in embed.fields}
    assert fields["Kingdom 830"] == "Castle history did not load.\nMatch history did not load."
    assert fields["K830 top alliances"] == "Did not load."
    assert fields["K831 top kills"] == "The ranking is empty."
    assert embed.description == "Their direct matches did not load."

    unknown = _dossier()
    unknown["kingdom_a"].update(
        castle={"ok": True, "data": {"taken": None, "lost": None, "last": None}, "error": None},
        kvk_history={"ok": True, "data": {"matchCount": 0}, "error": None},
    )
    embed = handler._build_dossier_text(830, 831, unknown)
    assert embed.fields[0].value == "No recorded KvK matches yet"

    huge = _dossier()
    long_row = {"rank": 1, "name": "N" * 500, "abbr": "TOP", "score": 1}
    for intel in (huge["kingdom_a"], huge["kingdom_b"]):
        intel["top_power"] = {"ok": True, "data": [long_row] * 100, "error": None}
        intel["castle"]["data"]["last"]["king"] = "@everyone" + "x" * 500
    embed = handler._build_dossier_text(830, 831, huge)
    assert len(embed) <= 6000 and all(len(field.value) <= 1024 for field in embed.fields)
    assert "@everyone" not in str(embed.fields[0].value)


def test_the_tops_as_text_in_ukrainian():
    embed = KVKHandler(SimpleNamespace(), object())._build_dossier_text(830, 831, _dossier(), locale="uk")
    fields = {field.name: field.value for field in embed.fields}
    assert embed.title == "Найсильніші альянси й гравці K830 і K831"
    assert embed.description == "Вони зустрічалися один раз, у KvK #9: K831 виграло битву за замок, K830 виграло підготовку."
    assert fields["Королівство 830"].split("\n") == [
        "Замки в KvK: узято 8, утрачено 3",
        "Узяло замок K669 10.10.2026, новий король: **Nyan**",
        "Битви за замок 2-1, останні 2 виграно",
        "Підготовка 1-2",
        "Останній матч: #13 проти K892, замок виграно, підготовку програно",
    ]
    assert fields["Королівство 831"].split("\n")[1] == "Віддало свій замок K845 в останньому KvK, новий король: **Zero**"
    assert fields["K830: альянси за силою"] == "1. [TOP] Top Alliance **12.3B**"


def test_a_player_without_a_name_is_a_governor_id_and_never_the_internal_number():
    rows = [
        {"rank": 1, "name": None, "abbr": "KOR", "player_id": "125276803", "score": 5},
        {"rank": 2, "name": None, "abbr": None, "player_id": None, "score": None},
        {"rank": 3, "name": "\ua9c1", "abbr": None, "player_id": "7", "score": 1},
    ]
    section = {"ok": True, "data": rows, "error": None}
    first, second, _ = ranked_rows(section, "score")
    assert (first.name, second.name) == ("ID 125276803", "No name")
    handler = KVKHandler(SimpleNamespace(), object())
    assert handler._format_ranking(section, "score").split("\n")[:2] == ["1. [KOR] ID 125276803 **5**", "2. No name **?**"]
    alliances = {"ok": True, "data": [{"abbr": None, "name": None, "power": 5}], "error": None}
    assert handler._format_ranking(alliances, "power") == "1. No name **5**"

    entries = [
        {"rank": 1, "playerId": "124110655", "kingdom": 830, "score": 3},
        # Kept before the move to Jeabslist: only the internal number.
        {"rank": 2, "uid": 30527435, "kingdom": 830, "score": 2},
        {"rank": 3, "uid": 30527436, "kingdom": 830, "score": 1, "name": "gixx", "tag": "KOR"},
    ]
    record = KvkRecord(kingdom=830, season=21, opponent=748, boards={"5": {"final": True, "entries": entries}})
    assert handler._best_of_last_day(830, record, datetime.now(UTC)) == (
        "K830's best on day 5: ID 124110655 3, No name 2, [KOR] gixx 1"
    )


def test_without_a_data_source_the_press_is_answered():
    async def check():
        interaction = _interaction()
        await KVKHandler(SimpleNamespace(), object()).send_tops(interaction, 830, 831)
        sent = interaction.response.send_message.call_args.kwargs
        assert sent["ephemeral"] is True
        assert (sent["embed"].title, sent["embed"].description) == (
            "This does not work here yet", "The bot owners have not connected the game data.",
        )

    asyncio.run(check())


def test_the_button_under_a_comparison_posts_the_tops_for_whoever_asked():
    async def check():
        service = SimpleNamespace(compare_kingdoms=AsyncMock(return_value=_comparison()))
        dossier_service = SimpleNamespace(build_dossier=AsyncMock(return_value=_dossier()))
        handler = KVKHandler(service, object(), dossier_service=dossier_service)
        KvkTopsButton.handler = handler
        interaction = _interaction()
        await handler._handle_kvk(interaction, 830, 831)
        view = interaction.followup.send.call_args.kwargs["view"]
        [button] = view.children
        assert (button.item.label, button.item.style) == ("Top alliances and players", discord.ButtonStyle.secondary)
        assert button.item.custom_id == "kvk:tops:830:831:1"
        assert view.is_persistent()  # nothing expires

        click = _interaction()
        await button.callback(click)
        dossier_service.build_dossier.assert_awaited_once_with(830, 831)
        # Acknowledged privately; the pictures are the one public post, a failure would stay private.
        click.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
        click.edit_original_response.assert_awaited_once_with(content="Ready.")
        posted = click.followup.send.call_args.kwargs
        first, second = posted["embeds"]
        assert first.title == "Top alliances and players of K830 and K831"
        # The comparison above already has the meetings and both records.
        assert first.description == "Castles in KvK: K830 took 8 and lost 3, K831 took 0 and lost 1" and not first.fields
        assert first.image.url == "attachment://kvk-prep-alliances.png"
        assert second.image.url == "attachment://kvk-prep-players.png"
        assert [file.filename for file in posted["files"]] == ["kvk-prep-alliances.png", "kvk-prep-players.png"]
        # The second embed is there for its picture alone.
        assert second.title is None and second.description is None and second.footer.text is None
        assert "ephemeral" not in posted

        # Two a minute per user: the third press is refused privately.
        await button.callback(_interaction())
        limited = _interaction(locale="uk")
        await button.callback(limited)
        assert dossier_service.build_dossier.await_count == 2
        refused = limited.response.send_message.call_args.kwargs
        assert refused["ephemeral"] is True and refused["embed"].title == "Не так швидко"
        assert refused["embed"].description.startswith("Спробуйте ще раз за ")

    asyncio.run(check())


def test_a_press_after_a_restart_works_and_a_strangers_one_answers_only_them():
    async def check():
        dossier_service = SimpleNamespace(build_dossier=AsyncMock(return_value=_dossier()))
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        handler = KVKHandler(SimpleNamespace(), bot, dossier_service=dossier_service)
        # A new process: only what register_commands does, and the id on the old message.
        handler.register_commands()
        [(pattern, registered)] = bot._connection._view_store._dynamic_items.items()
        assert registered is KvkTopsButton and KvkTopsButton.handler is handler
        match = pattern.fullmatch("kvk:tops:830:831:1")
        stranger = _interaction(user_id=2, locale="uk")
        button = await registered.from_custom_id(stranger, object(), match)
        await button.callback(stranger)

        dossier_service.build_dossier.assert_awaited_once_with(830, 831)
        sent = stranger.followup.send.call_args.kwargs
        assert sent["ephemeral"] is True
        assert sent["embeds"][0].title == "Найсильніші альянси й гравці K830 і K831"
        assert sent["embeds"][0].description == "Замки в KvK: K830 узяло 8 і втратило 3, K831 узяло 0 і втратило 1"
        stranger.delete_original_response.assert_not_awaited()

        owner = _interaction(user_id=1)
        await (await registered.from_custom_id(owner, object(), match)).callback(owner)
        assert "ephemeral" not in owner.followup.send.call_args.kwargs

    asyncio.run(check())


def test_tops_without_any_ranking_are_not_posted():
    async def check():
        failed = {"ok": False, "data": None, "error": "API error"}
        nothing = _dossier()
        for side in ("kingdom_a", "kingdom_b"):
            # The meetings and the castles are not what the button promises.
            nothing[side].update(alliances=failed, top_power=failed, top_kills=failed)
        one = _dossier()
        one["kingdom_a"].update(alliances=failed, top_power=failed, top_kills=failed)
        one["kingdom_b"].update(alliances=failed, top_power=failed)
        build = AsyncMock(side_effect=[nothing, nothing, one])
        handler = KVKHandler(SimpleNamespace(), object(), dossier_service=SimpleNamespace(build_dossier=build))
        for user_id, private in ((1, False), (2, True)):
            click = _interaction(user_id=user_id)
            await handler.send_tops(click, 830, 831, private=private)
            embed = click.edit_original_response.call_args.kwargs["embed"]
            assert (embed.title, embed.description) == (
                "The top alliances and players did not load", "Try again in a minute.",
            )
            click.followup.send.assert_not_awaited()

        # One ranking of one kingdom is worth the pictures.
        click = _interaction(user_id=3)
        await handler.send_tops(click, 830, 831)
        assert len(click.followup.send.call_args.kwargs["files"]) == 2

    asyncio.run(check())


def test_tops_that_did_not_load_are_said_privately():
    async def check():
        failed = {"ok": False, "data": None, "error": "game gateway error"}
        partly = _dossier()
        partly["kingdom_a"]["castle"] = failed
        build = AsyncMock(side_effect=[RuntimeError("down"), partly])
        handler = KVKHandler(SimpleNamespace(), object(), dossier_service=SimpleNamespace(build_dossier=build))
        click = _interaction(locale="uk")
        await handler.send_tops(click, 830, 831)
        embed = click.edit_original_response.call_args.kwargs["embed"]
        assert (embed.title, embed.description) == (
            "Найсильніші альянси й гравці не завантажилися", "Спробуйте ще раз за хвилину.",
        )
        click.followup.send.assert_not_awaited()

        # A part that failed is named in the public answer, which stays in English.
        await handler.send_tops(click, 830, 831)
        assert click.followup.send.call_args.kwargs["embeds"][0].description.split("\n") == [
            "Castles in KvK: K831 took 0 and lost 1", "The castle history of K830 did not load.",
        ]

    asyncio.run(check())


def test_an_error_in_the_button_never_ends_in_silence():
    async def check():
        KvkTopsButton.handler = SimpleNamespace(send_tops=AsyncMock(side_effect=RuntimeError("bug")))
        click = _interaction()
        click.response.is_done = lambda: False
        await comparison_view(830, 831, 1).children[0].callback(click)
        assert click.response.send_message.call_args.kwargs["ephemeral"] is True

    asyncio.run(check())


def _stamps(moment, *styles):
    return tuple(f"<t:{int(moment.timestamp())}:{style}>" for style in styles)


def _record(phase, *, winner=None, attack_side=914, days=3):
    """KvK #24 of 830 against 914, now in ``phase``."""
    now = datetime.now(UTC).replace(microsecond=0)
    # How long ago (or in how long) the preparation begins.
    start = now + {
        "matchmaking": timedelta(hours=20),
        "preparation": -timedelta(days=3, hours=6),  # day 4
        "battle": -timedelta(days=5, hours=12),
        "after": -timedelta(days=7),
        "over": -timedelta(days=13),
    }[phase]
    battle = start + timedelta(days=5, hours=10)
    stages = [start - timedelta(days=3), start - timedelta(days=2), start - timedelta(days=1), start, battle,
              battle + timedelta(hours=12), battle + timedelta(days=2, hours=12)]
    leaders = (914, 914, 830, 914, 914)[:days]
    return KvkRecord(
        kingdom=830, season=24, opponent=914, attack_side=attack_side, winner=winner,
        stage_times=[int(stage.timestamp()) for stage in stages],
        prep={"points": 2_480_000_000, "opponentPoints": 5_580_000_000, "leader": 914, "days": [
            {"day": day, "points": 500, "opponentPoints": 600, "leader": leader} for day, leader in enumerate(leaders, 1)
        ]} if days else None,
        boards={"4": {"final": False, "entries": [
            {"rank": 1, "kingdom": 914, "score": 90_000_000, "name": "gixx", "tag": "XYZ"},
            {"rank": 2, "kingdom": 830, "score": 60_120_000, "name": "Mila", "tag": "KOR"},
            {"rank": 3, "kingdom": 830, "score": 50_400_000, "playerId": "124110655"},
        ]}} if days else {},
    )


def _history_embed(record=None, forecast=None, *, pictures=True, history=None):
    return KVKHandler(object(), object())._build_history_embed(
        830, {"history": history or _history(3), "matchCount": 3, "wins": 3, "losses": 0, "prepWins": 0, "prepLosses": 3},
        pictures=pictures, details=record, forecast=forecast,
    )


def test_a_drawn_kvk_is_the_title_with_its_dates():
    record = _record("matchmaking", days=0, attack_side=None)
    embed = _history_embed(record)
    assert embed.title == "Next KvK against K914"
    starts, countdown = _stamps(record.prep_start, "f", "R")
    [battle] = _stamps(record.battle_at, "f")
    assert embed.description.split("\n") == [f"Preparation starts {starts}, {countdown}", f"Castle battle {battle}"]
    assert not embed.fields


def test_a_running_preparation_says_who_is_ahead_and_which_days_were_won():
    record = _record("preparation")
    embed = _history_embed(record)
    assert embed.title == "KvK against K914, preparation day 4"
    battle, countdown = _stamps(record.battle_at, "f", "R")
    assert embed.description.split("\n") == [
        "K830 **2.48B**, K914 **5.58B**",
        "K830 won day 3, K914 won days 1 and 2",
        "K830's best on day 4 so far: [KOR] Mila 60.12M, ID 124110655 50.4M",
        f"Castle battle {battle}, {countdown}",
    ]
    assert not embed.fields

    # Before the first points there is only when the battle is.
    embed = _history_embed(_record("preparation", days=0))
    assert embed.description.split("\n") == [f"Castle battle {battle}, {countdown}"]


def test_in_the_battle_the_roles_come_first_and_nobody_is_guessed():
    record = _record("battle", days=5)
    embed = _history_embed(record)
    ends, countdown = _stamps(record.battle_end, "f", "R")
    assert embed.title == "KvK against K914, castle battle"
    assert embed.description.split("\n") == [
        f"K914 attacks, K830 defends, until {ends}, {countdown}",
        "Preparation: K830 **2.48B**, K914 **5.58B**",
    ]
    # K914 leads the preparation, but the host is not named yet: that is not said for the bot's own guess.
    embed = _history_embed(_record("battle", days=5, attack_side=None))
    assert embed.description.split("\n")[0] == f"It ends {ends}, {countdown}"
    assert "attack" not in embed.description and "defend" not in embed.description


@pytest.mark.parametrize(
    ("winner", "attacker", "title", "first"),
    [
        (830, 914, "KvK against K914: K830 won the castle battle", "K830 defended its castle"),
        (914, 914, "KvK against K914: K914 won the castle battle", "K914 attacked and took the castle"),
        (None, None, "KvK against K914 is over", "The winner of the castle battle is not known yet"),
    ],
)
def test_after_the_battle_the_winner_is_the_title(winner, attacker, title, first):
    record = _record("after", winner=winner, attack_side=attacker, days=5)
    embed = _history_embed(record)
    assert embed.title == title
    [draw] = _stamps(record.next_draw, "D")
    assert embed.description.split("\n") == [
        first,
        "K914 won the preparation, 4 of 5 days: K830 **2.48B**, K914 **5.58B**",
        f"The next opponent is drawn around {draw}",
    ]


def test_points_that_contradict_the_attacker_name_no_winner_of_the_preparation():
    # The winner of the preparation attacks. K914 has more points here, but the game says K830 does.
    record = _record("after", winner=830, attack_side=830, days=5)
    assert _history_embed(record).description.split("\n")[:2] == [
        "K830 attacked and took the castle", "Preparation: K830 **2.48B**, K914 **5.58B**",
    ]
    assert _history_embed(record, _forecast()).fields[0].value.split("\n") == [
        "Castle won, K830 attacked", "Preparation: K830 **2.48B**, K914 **5.58B**",
    ]


def test_the_text_without_a_card_follows_what_is_going_on():
    embed = _history_embed(_record("preparation"), pictures=False)
    assert embed.title == "KvK against K914, preparation day 4"
    assert [field.name for field in embed.fields] == ["All KvKs", "Last matches"]
    assert embed.fields[0].value == "Castle 3-0\nPreparation 0-3"


def test_history_shows_the_running_kvk_and_its_prep_points():
    async def check():
        record = _record("preparation")
        history = [{"season_id": 24, "season_date": record.battle_at.date().isoformat(), "opponent": 914,
                    "castleResult": "unknown", "prepResult": "unknown"}]
        stats = {"history": history, "latestMatch": history[0], "matchCount": 1, "wins": 0, "losses": 0}
        service = SimpleNamespace(get_kingdom_stats=AsyncMock(return_value={"success": True, "data": stats}))
        details = SimpleNamespace(seasons=AsyncMock(return_value=[record]))
        interaction = _interaction()
        await KVKHandler(service, object(), details_service=details)._handle_kvk(interaction, 830)

        details.seasons.assert_awaited_once_with(830)
        sent = interaction.followup.send.call_args.kwargs
        # The history stays as the picture under the running KvK.
        assert sent["embed"].title == "KvK against K914, preparation day 4"
        assert [file.filename for file in sent["files"]] == ["kvk-history.png"] and not sent["embed"].fields
        # kingshot.net's row of the same KvK carries the points.
        assert history[0]["prepPoints"] == 2_480_000_000

    asyncio.run(check())


def _forecast():
    draw = datetime.now(UTC).replace(microsecond=0) + timedelta(days=3)
    return KvkForecast(kingdom=830, draw_at=draw, battle_at=draw + timedelta(days=6, hours=10), lowest=588, highest=927,
                       closest=(621, 699, 835, 673, 751))


def test_between_two_kvks_the_next_one_comes_first():
    async def check():
        history = _history(3)
        stats = {"history": history, "matchCount": 3, "wins": 3, "losses": 0}
        service = SimpleNamespace(get_kingdom_stats=AsyncMock(return_value={"success": True, "data": stats}))
        forecast = _forecast()
        forecasts = SimpleNamespace(next_kvk=AsyncMock(return_value=forecast))
        details = SimpleNamespace(seasons=AsyncMock(return_value=[_record("over", winner=830, days=5)]))
        interaction = _interaction()
        handler = KVKHandler(service, object(), details_service=details, forecast_service=forecasts)
        await handler._handle_kvk(interaction, 830)

        [picture] = interaction.followup.send.call_args.kwargs["files"]
        assert picture.description == "KvK history of kingdom 830"
        forecasts.next_kvk.assert_awaited_once_with(830)
        embed = interaction.followup.send.call_args.kwargs["embed"]
        draw, countdown = _stamps(forecast.draw_at, "f", "R")
        [starts], [battle] = _stamps(forecast.prep_start, "f"), _stamps(forecast.battle_at, "f")
        assert embed.title == "Next KvK of kingdom 830"
        # No odds: the best of the closest is about 2%, and nobody is called the opponent.
        assert embed.description.split("\n") == [
            f"The opponent is drawn around {draw}, {countdown}",
            f"Preparation starts {starts}",
            f"Castle battle {battle}",
            "Closest in strength: K621, K699, K835, K673, K751",
        ]
        [last] = embed.fields
        assert last.name == "Last KvK, against K914"
        assert last.value.split("\n") == [
            "Castle won, K830 defended", "Preparation lost: K830 **2.48B**, K914 **5.58B**",
        ]

        # Without the tracker's record the last KvK is the newest row of the history.
        interaction = _interaction()
        await KVKHandler(service, object(), forecast_service=forecasts)._handle_kvk(interaction, 830)
        [last] = interaction.followup.send.call_args.kwargs["embed"].fields
        assert (last.name, last.value) == ("Last KvK, against K831", "5 Sep 2026: castle won, preparation lost")

        # No forecast either: the title and the sentence are about the history.
        forecasts.next_kvk = AsyncMock(return_value=None)
        interaction = _interaction()
        await KVKHandler(service, object(), forecast_service=forecasts)._handle_kvk(interaction, 830)
        embed = interaction.followup.send.call_args.kwargs["embed"]
        assert embed.title == "KvK history of kingdom 830"
        assert not embed.fields and embed.description.startswith("Last match: ")

    asyncio.run(check())


def test_a_battle_with_a_known_winner_is_over_before_its_time_is_up():
    async def check():
        # kingshot.net has the winner; the kept details do not.
        history = [dict(_listed_early(0), opponent=914, castle_winner=914, castleResult="loss"), *_history(1)]
        stats = {"history": history, "matchCount": 2, "wins": 1, "losses": 1}
        service = SimpleNamespace(get_kingdom_stats=AsyncMock(return_value={"success": True, "data": stats}))
        record = _record("battle", days=5)
        history[0]["season_date"] = f"{record.battle_at:%Y-%m-%d}"
        assert record.phase(datetime.now(UTC)) == "battle"
        details = SimpleNamespace(seasons=AsyncMock(return_value=[record]))
        interaction = _interaction()
        await KVKHandler(service, object(), details_service=details)._handle_kvk(interaction, 830)
        embed = interaction.followup.send.call_args.kwargs["embed"]
        assert embed.title == "KvK against K914: K914 won the castle battle"
        assert embed.description.split("\n")[:2] == [
            "K914 attacked and took the castle",
            "K914 won the preparation, 4 of 5 days: K830 **2.48B**, K914 **5.58B**",
        ]
        assert "attacks" not in embed.description and "until" not in embed.description

    asyncio.run(check())


@pytest.mark.parametrize("days", [3, 0])
def test_without_the_details_a_battle_still_ahead_is_not_the_last_match(days):
    handler = KVKHandler(object(), object())
    stats = {"history": [_listed_early(days), *_history(2)], "matchCount": 3, "wins": 2, "losses": 0}
    day = datetime.now(UTC) + timedelta(days=days)
    told = f"KvK #22 against K831, castle battle on {day.day} {day:%b %Y}."
    embed = handler._build_history_embed(830, stats, pictures=True)
    assert (embed.title, embed.description, embed.fields) == ("KvK history of kingdom 830", told, [])
    # As text too: it is told above, and the list has the matches that were fought.
    embed = handler._build_history_embed(830, stats)
    assert embed.description == told and [field.name for field in embed.fields] == ["All KvKs", "Last matches"]
    assert embed.fields[1].value.startswith("**#2 against K831**") and "#22" not in embed.fields[1].value
    # It is drawn, so neither a kept forecast nor the details of the KvK before it speak louder.
    for known in ({"forecast": _forecast()}, {"record": _record("over", winner=914, days=5)}):
        embed = _history_embed(**known, history=stats["history"])
        assert (embed.title, embed.description, embed.fields) == ("KvK history of kingdom 830", told, [])

    # The day after, it was fought, and only its result is missing.
    fought = [_listed_early(-1)]
    embed = handler._build_history_embed(830, {"history": fought, "matchCount": 1}, pictures=True)
    assert embed.description.startswith("Last match: #22 against K831 on ") and embed.description.endswith(". No result yet.")


@pytest.mark.parametrize("phase", ["matchmaking", "preparation", "battle"])
def test_a_kept_forecast_gives_way_to_a_drawn_kvk(phase):
    embed = _history_embed(_record(phase), _forecast())
    assert "against K914" in embed.title and not embed.fields and "Closest" not in embed.description


def test_a_preparation_day_without_a_leader_is_nobodys():
    record = KvkRecord(kingdom=830, season=24, opponent=831, prep={"points": 5, "opponentPoints": 4, "days": [
        {"day": 1, "points": 2, "opponentPoints": 1, "leader": 830},
        {"day": 2, "points": 1, "opponentPoints": 2, "leader": 831},
        {"day": 3, "points": 0, "opponentPoints": 0, "leader": None},
    ]})
    assert KVKHandler._days_line(830, record) == "K830 won day 1, K831 won day 2"


# ------------------------------------------------------------------ whom to compare with


def _suggesting(record, *, kingdom=830):
    services = SimpleNamespace(
        list_all=AsyncMock(return_value=[
            SimpleNamespace(guild_id=10, kingdom_id=kingdom), SimpleNamespace(guild_id=11, kingdom_id=None),
        ]),
        drawn=AsyncMock(return_value=[record]),
    )
    return KVKHandler(SimpleNamespace(), object(), guild_configuration_service=services, details_service=services), services


async def _suggested(handler, typed="", *, guild_id=10, kingdom=None, locale="en-US"):
    interaction = _interaction(guild_id=guild_id, locale=locale)
    interaction.namespace = SimpleNamespace(kingdom=kingdom)
    return [(choice.name, choice.value) for choice in await handler._suggest_opponents(interaction, typed)]


def test_the_opponent_of_this_kvk_is_suggested_from_memory():
    async def check():
        handler, services = _suggesting(_record("battle"))
        # Before the pairs were read there is still an answer at once.
        assert await _suggested(handler, "83") == [("K83", 83)]
        await handler._pairs_task
        assert await _suggested(handler) == [("K914, this KvK", 914)]
        assert await _suggested(handler, locale="uk") == [("K914, цей KvK", 914)]
        # What is typed narrows it down, and any other number stays possible.
        assert await _suggested(handler, "9") == [("K914, this KvK", 914), ("K9", 9)]
        assert await _suggested(handler, "914") == [("K914, this KvK", 914)]
        assert await _suggested(handler, "831") == [("K831", 831)]
        # The number as the list writes it, with a Latin or a Cyrillic letter.
        for typed in ("K9", "k9", "К9", "к9", " K 9 "):
            assert await _suggested(handler, typed) == [("K914, this KvK", 914), ("K9", 9)]
        assert await _suggested(handler, "K") == [("K914, this KvK", 914)]
        assert await _suggested(handler, "0") == await _suggested(handler, "123456") == await _suggested(handler, "x") == []
        # The kingdom typed beside it counts more than the server's own.
        assert await _suggested(handler, kingdom=914) == [("K830, this KvK", 830)]
        assert await _suggested(handler, kingdom=555) == [] == await _suggested(handler, guild_id=11)
        assert services.drawn.await_count == services.list_all.await_count == 1

        # Old pairs are read again behind an answer.
        handler._pairs_read_at -= timedelta(minutes=11)
        services.drawn.return_value = [_record("matchmaking")]
        assert await _suggested(handler) == [("K914, this KvK", 914)]
        await handler._pairs_task
        assert await _suggested(handler) == [("K914, the next KvK", 914)]
        assert await _suggested(handler, locale="uk") == [("K914, наступний KvK", 914)]

    asyncio.run(check())


def test_suggestions_survive_a_database_that_does_not_answer():
    async def check():
        handler, services = _suggesting(_record("battle"))
        services.drawn.side_effect = RuntimeError("down")
        handler.refresh_pairs()
        await handler._pairs_task
        assert await _suggested(handler, "831") == [("K831", 831)]
        # Not asked again at every key press.
        assert services.drawn.await_count == 1
        # A finished KvK is nobody's "this KvK".
        handler, _ = _suggesting(_record("after"))
        handler.refresh_pairs()
        await handler._pairs_task
        assert await _suggested(handler) == []

    asyncio.run(check())


def test_the_command_suggests_opponents_and_is_answered_again_with_a_kingdom_from_the_form():
    async def check(monkeypatch):
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        service = SimpleNamespace(compare_kingdoms=AsyncMock(return_value=_comparison(_history(1))))
        handler = KVKHandler(service, bot, guild_configuration_service=_settings(None))
        handler.register_commands()
        command = bot.tree.get_command("kvk")
        assert command._params["opponent"].autocomplete is not None and command._params["kingdom"].autocomplete is None

        given = {}

        async def nobody_said_which(interaction, kingdom, settings, **kwargs):
            given.update(kwargs)
            return None, None

        monkeypatch.setattr("handlers.kvk_handler.defer_for_kingdom", nobody_said_which)
        await handler._handle_kvk(_interaction(guild_id=10), None, 831)
        service.compare_kingdoms.assert_not_awaited()
        monkeypatch.undo()
        # The kingdom comes from the form; the opponent asked for is kept.
        submitted = _interaction(guild_id=10)
        await given["rerun"](submitted, 830)
        service.compare_kingdoms.assert_awaited_once_with(830, 831)
        assert submitted.followup.send.call_args.kwargs["embed"].title == "KvK: kingdom 830 vs 831"

    with pytest.MonkeyPatch.context() as monkeypatch:
        asyncio.run(check(monkeypatch))


@pytest.mark.parametrize(
    ("value", "text"),
    [(999, "999"), (999_994, "999.99K"), (999_999, "1M"), (999_999_999, "1B"), (12_400_000_000, "12.4B"), (-1500, "-1.5K")],
)
def test_large_numbers_never_read_1000k(value, text):
    assert compact_number(value) == text and compact(value) == text
