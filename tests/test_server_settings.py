"""The rules of a settings change that ``/settings`` and the web site share."""

from datetime import datetime, timedelta, timezone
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
    may_change_manager_role,
    parse_kingdom,
    plan_settings_change,
    role_is_assignable,
    settings_values,
)

GUILD = 10
FACTS = ServerFacts(text_channel_ids=frozenset({1, 2}), roles={7: True, 8: False}, may_change_manager_role=True)
CURRENT = GuildSettings(
    guild_id=GUILD, kingdom_id=830, gift_code_channel_id=1, calendar_channel_id=2, time_zone="Europe/Kyiv",
    translation_languages="uk,en", manager_role_id=7, update_news_enabled=True, update_news_channel_id=None,
)


def plan(requested, current=CURRENT, facts=FACTS):
    return plan_settings_change(requested, current=current, facts=facts)


def test_every_setting_has_a_name_on_the_site():
    assert set(SETTING_FIELDS) == SETTING_NAMES
    assert set(settings_values(CURRENT)) == set(SETTING_FIELDS.values())


def test_a_whole_form_sent_unchanged_is_no_change_at_all():
    unchanged = plan({
        "kingdom": "830", "gift_code_channel_id": 1, "calendar_channel_id": 2, "update_news_channel_id": None,
        "update_news_enabled": True, "translation_languages": ["en", "uk"], "time_zone": "europe/kyiv",
        "manager_role_id": 7, "ai_replies": False,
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


def test_update_news_follow_the_channel_unless_the_switch_is_set_outright():
    off = GuildSettings(guild_id=GUILD, update_news_enabled=False)

    assert plan({"update_news_channel_id": 1}, current=off).changes == {
        "update_news_channel_id": 1, "update_news_enabled": True,
    }
    assert plan({"update_news_channel_id": 1, "update_news_enabled": False}, current=off).changes == {
        "update_news_channel_id": 1,
    }
    assert plan({"update_news_enabled": True}, current=off).changes == {"update_news_enabled": True}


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


def test_the_timezones_a_form_offers_are_the_ones_the_bot_accepts():
    names = known_time_zones()

    assert names == sorted(names) and {"UTC", "Europe/Kyiv", "America/New_York"} <= set(names)


# --- reminders (``services/reminder_rules.py``) -------------------------------------------


def test_a_form_sends_the_moment_in_one_piece():
    assert split_when("2099-01-02 08:15") == ("2099-01-02", "08:15")
    assert split_when(" 2099-01-02T08:15 ") == ("2099-01-02", "08:15")
    assert split_when(None) == ("", "") and split_when("2099-01-02") == ("2099-01-02", "")


def test_a_reminder_whose_time_was_not_touched_keeps_its_stored_moment():
    stored = datetime.now(timezone.utc) + timedelta(days=2)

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
