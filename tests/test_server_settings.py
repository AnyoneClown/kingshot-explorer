"""The rules of a settings change that ``/settings`` and the web site share."""

from dataclasses import replace
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.guild_configuration_service import GuildSettings, known_time_zones
from services.reminder_rules import ReminderProblem, check_reminder, ping_labels, split_when
from services.server_settings import (
    SETTING_FIELDS,
    SETTING_NAMES,
    ServerFacts,
    apply_settings_change,
    is_set_up,
    may_change_manager_role,
    parse_kingdom,
    plan_settings_change,
    role_is_assignable,
    server_facts,
    settings_values,
)

GUILD = 10
FACTS = ServerFacts(text_channel_ids=frozenset({1, 2}), roles={7: True, 8: False}, may_change_manager_role=True)
CURRENT = GuildSettings(
    guild_id=GUILD, kingdom_id=830, gift_code_channel_id=1, calendar_channel_id=2, time_zone="Europe/Kyiv",
    translation_languages="uk,en", manager_role_id=7, update_news_enabled=True, update_news_channel_id=None,
    translation_skip_channel_ids="1,99",
)


def plan(requested, current=CURRENT, facts=FACTS):
    return plan_settings_change(requested, current=current, facts=facts)


def test_every_setting_has_a_name_on_the_site():
    assert set(SETTING_FIELDS) == SETTING_NAMES
    # The alliance's name is shown, not sent: the bot looks it up.
    assert set(settings_values(CURRENT)) == set(SETTING_FIELDS.values()) | {"allianceNoticeName"}


def test_a_whole_form_sent_unchanged_is_no_change_at_all():
    unchanged = plan({
        "kingdom": "830", "gift_code_channel_id": 1, "calendar_channel_id": 2, "update_news_channel_id": None,
        "update_news_enabled": True, "translation_languages": ["en", "uk"], "time_zone": "europe/kyiv",
        "manager_role_id": 7, "ai_replies": False,
        # The second one was deleted since: a form that only sends it back is not wrong.
        "translation_skip_channel_ids": [99, 1],
    })

    # Nothing to save, and today's calendar is not posted again.
    assert (unchanged.changes, unchanged.problems, unchanged.kingdom_to_check, unchanged.post_calendar) == ({}, [], None, False)


def test_what_changes_is_what_is_saved_and_the_calendar_follows_its_kingdom_and_channel():
    kingdom = plan({"kingdom": 831})
    assert kingdom.changes == {"kingdom_id": 831, "calendar_last_posted_on": None}
    assert (kingdom.kingdom_to_check, kingdom.post_calendar) == (831, True)

    channel = plan({"calendar_channel_id": 1, "gift_code_channel_id": None})
    assert channel.changes == {"calendar_channel_id": 1, "calendar_last_posted_on": None, "gift_code_channel_id": None}
    assert (channel.kingdom_to_check, channel.post_calendar) == (None, True)
    assert plan({"calendar_channel_id": None}).changes == {"calendar_channel_id": None}

    # A calendar channel and the kingdom it needs may come in one form.
    fresh = GuildSettings(guild_id=GUILD)
    together = plan({"kingdom": 830, "calendar_channel_id": 2}, current=fresh)
    assert together.problems == [] and together.changes["calendar_channel_id"] == 2
    assert [problem.code for problem in plan({"calendar_channel_id": 2}, current=fresh).problems] == ["kingdom_required"]
    # A server without a kingdom whose form sends none asks for nothing.
    assert plan({"kingdom": None}, current=fresh).problems == []

    assert plan({"translation_languages": "de"}).changes == {"translation_languages": "de"}
    assert plan({"translation_languages": []}).changes == {"translation_languages": ""}
    assert plan({"time_zone": "Kyiv"}).changes == {} and plan({"time_zone": "utc"}).changes == {"time_zone": "UTC"}
    assert plan({"ai_replies": True, "manager_role_id": None}).changes == {"use_random_replies": True, "manager_role_id": None}


def test_channels_without_translation_are_text_channels_of_the_server():
    assert plan({"translation_skip_channel_ids": [2, 1, 2]}).changes == {"translation_skip_channel_ids": "1,2"}
    assert plan({"translation_skip_channel_ids": []}).changes == {"translation_skip_channel_ids": None}
    for wrong in ([1, 3], [True], "1", None):
        assert [problem.code for problem in plan({"translation_skip_channel_ids": wrong}).problems] == ["unknown_channel"]
    many = ServerFacts(frozenset(range(1, 30)), {}, True)
    assert plan({"translation_skip_channel_ids": list(range(1, 26))}, facts=many).problems == []
    assert [problem.code for problem in plan({"translation_skip_channel_ids": list(range(1, 27))}, facts=many).problems] == [
        "too_many_channels"
    ]


def test_the_facts_of_a_server_are_its_text_channels_and_its_roles():
    def channel(channel_id, kind):
        return SimpleNamespace(id=channel_id, type=SimpleNamespace(name=kind))

    def role(role_id, *, default=False, managed=False):
        return SimpleNamespace(id=role_id, managed=managed, is_default=lambda: default)

    guild = SimpleNamespace(
        channels=[channel(1, "text"), channel(2, "news"), channel(3, "voice"), channel(4, "category")],
        roles=[role(GUILD, default=True), role(7), role(8, managed=True)],
    )
    assert server_facts(guild, may_change_manager_role=True) == FACTS


def test_a_server_is_set_up_once_it_has_a_kingdom_and_a_channel():
    assert is_set_up(CURRENT) and is_set_up(GuildSettings(GUILD, kingdom_id=1, calendar_channel_id=2))
    for unfinished in (None, GuildSettings(GUILD), GuildSettings(GUILD, kingdom_id=1), GuildSettings(GUILD, gift_code_channel_id=1)):
        assert not is_set_up(unfinished)


@pytest.mark.asyncio
async def test_the_gift_code_panel_follows_the_gift_code_channel():
    service = SimpleNamespace(
        update_for_guild=AsyncMock(return_value=CURRENT), get_or_create_for_guild=AsyncMock(return_value=CURRENT)
    )

    async def change(requested, move):
        return await apply_settings_change(GUILD, plan(requested), service=service, calendar=None, move_panel=move)

    # (the panel is there, it is pinned)
    move = AsyncMock(return_value=(True, True))
    outcome = await change({"gift_code_channel_id": 2}, move)
    move.assert_awaited_once_with(2)
    assert (outcome.panel_posted, outcome.warnings) == (True, [])
    # Not touched by another change, and taken away with the channel.
    assert (await change({"ai_replies": True}, move)).panel_posted is None and move.await_count == 1
    assert (await change({"gift_code_channel_id": None}, move)).panel_posted is None
    assert move.await_args.args == (None,)
    outcome = await change({"gift_code_channel_id": 2}, AsyncMock(return_value=(True, False)))
    assert outcome.panel_posted is True and [code for code, _ in outcome.warnings] == ["panel_not_pinned"]
    # The channel is saved in any case, whatever becomes of the panel.
    for failed in (AsyncMock(return_value=(False, True)), AsyncMock(side_effect=RuntimeError("db"))):
        outcome = await change({"gift_code_channel_id": 2}, failed)
        assert outcome.saved and outcome.panel_posted is False
        assert [code for code, _ in outcome.warnings] == ["panel_not_posted"]
    outcome = await change({"gift_code_channel_id": None}, AsyncMock(side_effect=RuntimeError("db")))
    assert outcome.saved and (outcome.panel_posted, outcome.warnings) == (None, [])


def test_update_news_follow_the_channel_unless_the_switch_is_set_outright():
    off = GuildSettings(guild_id=GUILD, update_news_enabled=False)

    assert plan({"update_news_channel_id": 1}, current=off).changes == {
        "update_news_channel_id": 1, "update_news_enabled": True,
    }
    assert plan({"update_news_channel_id": 1, "update_news_enabled": False}, current=off).changes == {
        "update_news_channel_id": 1,
    }
    assert plan({"update_news_enabled": True}, current=off).changes == {"update_news_enabled": True}

    # An empty menu is off, whether a channel was chosen or the news went to the default one.
    chosen = GuildSettings(guild_id=GUILD, update_news_channel_id=1)
    assert plan({"update_news_channel_id": None}, current=chosen).changes == {
        "update_news_channel_id": None, "update_news_enabled": False,
    }
    assert plan({"update_news_channel_id": None, "update_news_enabled": False}).changes == {"update_news_enabled": False}
    # Without a channel and on: back to the default one.
    assert plan({"update_news_channel_id": None, "update_news_enabled": True}, current=chosen).changes == {
        "update_news_channel_id": None,
    }


def test_values_that_are_not_the_servers_own_are_problems_and_nothing_is_saved():
    refused = plan({"ai_replies": True, "gift_code_channel_id": 3, "calendar_channel_id": True, "manager_role_id": 8})

    assert refused.changes == {} and refused.post_calendar is False
    assert [(problem.field, problem.code) for problem in refused.problems] == [
        ("gift_code_channel_id", "unknown_channel"), ("calendar_channel_id", "unknown_channel"),
        ("manager_role_id", "role_not_assignable"),
    ]
    denied = plan({"manager_role_id": None}, facts=ServerFacts(FACTS.text_channel_ids, FACTS.roles, False))
    assert [problem.code for problem in denied.problems] == ["manager_role_denied"]
    with pytest.raises(ValueError):
        plan({"guild_id": 20})


def test_kingdom_numbers_and_who_may_choose_the_manager_role():
    assert [parse_kingdom(raw) for raw in ("830", " #795 ", 1, 99999)] == [830, 795, 1, 99999]
    assert [parse_kingdom(raw) for raw in ("", "0", "100000", "8.3", "eight", None, True, -5)] == [None] * 8

    holder = SimpleNamespace(guild_permissions=SimpleNamespace(administrator=False, manage_guild=False), roles=[])
    steward = SimpleNamespace(guild_permissions=SimpleNamespace(administrator=False, manage_guild=True), roles=[])
    assert not may_change_manager_role(holder, is_operator=False) and may_change_manager_role(steward, is_operator=False)
    assert may_change_manager_role(None, is_operator=True)
    assert role_is_assignable(SimpleNamespace(managed=False, is_default=lambda: False))
    assert not role_is_assignable(SimpleNamespace(managed=True, is_default=lambda: False))
    assert not role_is_assignable(SimpleNamespace(managed=False, is_default=lambda: True))


@pytest.mark.asyncio
async def test_a_plan_with_problems_touches_nothing_and_one_without_a_calendar_is_still_saved():
    service = SimpleNamespace(
        update_for_guild=AsyncMock(return_value=CURRENT), get_or_create_for_guild=AsyncMock(return_value=CURRENT)
    )

    refused = await apply_settings_change(GUILD, plan({"kingdom": 0}), service=service, calendar=None)
    assert refused.saved is False and [problem.code for problem in refused.problems] == ["invalid_kingdom"]
    service.update_for_guild.assert_not_awaited()

    # No calendar to ask (as in a bot without one): the kingdom is saved unchecked, nothing is posted.
    saved = await apply_settings_change(GUILD, plan({"kingdom": 831, "ai_replies": True}), service=service, calendar=None)
    service.update_for_guild.assert_awaited_once_with(
        GUILD, kingdom_id=831, calendar_last_posted_on=None, use_random_replies=True
    )
    assert (saved.saved, saved.changed, saved.calendar_posted, saved.warnings) == (True, ["ai_replies", "kingdom"], None, [])


@pytest.mark.asyncio
async def test_a_calendar_that_cannot_be_posted_does_not_look_like_an_unsaved_form():
    calendar = SimpleNamespace(verify_kingdom=AsyncMock(), post_now=AsyncMock(side_effect=RuntimeError("down")))
    for read in (AsyncMock(return_value=CURRENT), AsyncMock(side_effect=RuntimeError("db"))):
        service = SimpleNamespace(update_for_guild=AsyncMock(return_value=CURRENT), get_or_create_for_guild=read)
        outcome = await apply_settings_change(GUILD, plan({"kingdom": 831}), service=service, calendar=calendar)
        assert outcome.saved and outcome.changed == ["kingdom"]
        assert (outcome.calendar_posted, outcome.calendar_message) == (
            False, "Could not post the calendar right now. I will retry shortly."
        )


@pytest.mark.asyncio
async def test_a_new_kingdom_switches_the_alliance_notices_off_and_says_so():
    chosen = replace(CURRENT, alliance_notice_aid=83900004, alliance_notice_name="[KOR] Serendipity",
                     alliance_notice_channel_id=1, alliance_notice_last="1:abc")
    service = SimpleNamespace(update_for_guild=AsyncMock(return_value=CURRENT))

    moved = plan({"kingdom": 831}, current=chosen)
    outcome = await apply_settings_change(GUILD, moved, service=service, calendar=None)

    # The channel stays: only an alliance of the new kingdom has to be picked.
    service.update_for_guild.assert_awaited_once_with(
        GUILD, kingdom_id=831, calendar_last_posted_on=None,
        alliance_notice_aid=None, alliance_notice_name=None, alliance_notice_last=None,
    )
    assert outcome.changed == ["alliance_notice_aid", "kingdom"] and [code for code, _ in outcome.warnings] == ["alliance_notice_off"]
    # Another setting, or the same kingdom again, leaves the alliance alone.
    assert plan({"kingdom": 830, "ai_replies": True}, current=chosen).changes == {"use_random_replies": True}
    # A page that sends its whole form did not choose the old alliance for the new kingdom.
    whole = plan({"kingdom": 831, "alliance_notice_aid": 83900004}, current=chosen)
    assert whole.changes == moved.changes and whole.alliance_dropped and whole.alliance_to_check is None


@pytest.mark.asyncio
async def test_an_alliance_is_looked_up_in_its_kingdom_before_it_is_saved():
    service = SimpleNamespace(update_for_guild=AsyncMock(return_value=CURRENT))
    names = {(831, 84000001): "[SUN] Sunfire"}

    async def find_alliance(kingdom, aid):
        if kingdom == 555:
            raise LookupError("loading")
        return names.get((kingdom, aid))

    async def apply(requested, finder=find_alliance, current=CURRENT):
        return await apply_settings_change(
            GUILD, plan(requested, current=current), service=service, calendar=None, find_alliance=finder
        )

    # Not in the list, no list, or nobody to ask: nothing of the form is saved.
    for requested, finder, code in (
        ({"alliance_notice_aid": 84000001, "ai_replies": True}, find_alliance, "unknown_alliance"),
        ({"kingdom": 555, "alliance_notice_aid": 84000001}, find_alliance, "alliances_unavailable"),
        ({"kingdom": 831, "alliance_notice_aid": 84000001}, None, "alliances_unavailable"),
    ):
        refused = await apply(requested, finder)
        assert not refused.saved and [(p.field, p.code) for p in refused.problems] == [("alliance_notice_aid", code)]
    service.update_for_guild.assert_not_awaited()

    # A new kingdom with one of its alliances and a channel, all in one form.
    chosen = replace(CURRENT, alliance_notice_aid=83900004, alliance_notice_last="1:abc")
    saved = await apply(
        {"kingdom": 831, "alliance_notice_aid": 84000001, "alliance_notice_channel_id": 2}, current=chosen
    )
    service.update_for_guild.assert_awaited_once_with(
        GUILD, kingdom_id=831, calendar_last_posted_on=None, alliance_notice_aid=84000001,
        alliance_notice_name="[SUN] Sunfire", alliance_notice_channel_id=2, alliance_notice_last=None,
    )
    assert saved.warnings == [] and saved.changed == ["alliance_notice_aid", "alliance_notice_channel_id", "kingdom"]


def test_what_an_alliance_choice_may_be():
    assert [(p.field, p.code) for p in plan({"alliance_notice_aid": -1, "alliance_notice_channel_id": 99}).problems] == [
        ("alliance_notice_aid", "unknown_alliance"), ("alliance_notice_channel_id", "unknown_channel"),
    ]
    nowhere = plan({"alliance_notice_aid": 5}, current=GuildSettings(guild_id=GUILD))
    assert [problem.code for problem in nowhere.problems] == ["kingdom_required"]
    chosen = replace(CURRENT, alliance_notice_aid=5, alliance_notice_channel_id=1)
    assert plan({"alliance_notice_aid": 5, "alliance_notice_channel_id": 1}, current=chosen).changes == {}
    off = plan({"kingdom": 831, "alliance_notice_aid": None}, current=chosen)
    assert off.changes["alliance_notice_aid"] is None and not off.alliance_dropped


def test_the_timezones_a_form_offers_are_the_ones_the_bot_accepts():
    names = known_time_zones()

    assert names == sorted(names) and {"UTC", "Europe/Kyiv", "America/New_York"} <= set(names)


# --- reminders (``services/reminder_rules.py``) -------------------------------------------


def test_a_form_sends_the_moment_in_one_piece():
    assert split_when("2099-01-02 08:15") == ("2099-01-02", "08:15")
    assert split_when(" 2099-01-02T08:15 ") == ("2099-01-02", "08:15")
    assert split_when(None) == ("", "") and split_when("2099-01-02") == ("2099-01-02", "")


def test_a_reminder_whose_time_was_not_touched_keeps_its_stored_moment():
    stored = datetime.now(UTC) + timedelta(days=2)

    assert check_reminder(" Hi ", None, date="", time="", time_zone="Europe/Kyiv", keep_time=stored) == ("Hi", stored)
    with pytest.raises(ReminderProblem) as passed:
        check_reminder("Hi", None, date="", time="", time_zone="UTC", keep_time=stored - timedelta(days=3))
    assert passed.value.code == "time_in_past"
    with pytest.raises(ReminderProblem) as zone:
        check_reminder("Hi", None, date="2099-01-01", time="10:00", time_zone="Mars/Olympus")
    assert zone.value.code == "invalid_time_zone"


def test_pings_are_shown_as_plain_labels():
    assert ping_labels(["everyone"]) == ["@everyone"] and ping_labels([]) == ["@everyone"]
    assert ping_labels(["nobody"]) == [] and ping_labels(["@here", "Fans", "@Fans"]) == ["@here", "@Fans"]


def test_a_new_channel_for_the_kvk_news_gets_the_fresh_one_again():
    chosen = replace(CURRENT, kvk_post_channel_id=1, kvk_post_last="830:25:day2")

    assert plan({"kvk_post_channel_id": 2}, current=chosen).changes == {"kvk_post_channel_id": 2, "kvk_post_last": None}
    assert plan({"kvk_post_channel_id": 1}, current=chosen).changes == {}
    assert [(p.field, p.code) for p in plan({"kvk_post_channel_id": 9}).problems] == [("kvk_post_channel_id", "unknown_channel")]
