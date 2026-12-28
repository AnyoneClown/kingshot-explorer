"""The web API for a server's managers: settings, reminders, alliance import and running a
code again. Each address against every role and against another server's objects."""

import json
from datetime import datetime, timedelta, UTC

import pytest
import pytest_asyncio
from sqlalchemy import delete, select, update

from api.schemas import JobView, RerunState, ServerReminder, ServerReminders, ServerSettings
from db.models import (
    DiscordChannel,
    DiscordMember,
    DiscordRole,
    GiftCode,
    GiftCodeRerun,
    GuildConfiguration,
    ScheduledReminder,
)
from services.site_jobs import (
    CANCEL_REMINDER,
    IMPORT_ALLIANCE,
    LIST_ALLIANCES,
    MAX_OPEN_PER_VISITOR,
    RERUN_CODE,
    SAVE_REMINDER,
    UPDATE_SETTINGS,
    JobFailed,
    SiteJobRunner,
)
from tests.redis_helpers import all_jobs, queue_for
from tests.test_api_servers import (  # noqa: F401  (db is the fixture the one here builds on)
    A,
    A_CHANNEL,
    ALMA,
    ARNO,
    B,
    B_CHANNEL,
    BELA,
    BRUNO,
    FROM_SITE,
    OUTSIDER,
    OWNER,
    PEOPLE,
    browser,
    db,
    get,
    send,
)

A_NEWS, A_VOICE, A_CATEGORY = 555000000000000011, 555000000000000012, 555000000000000013
A_ROLE, A_BOT_ROLE, B_ROLE = 666000000000000001, 666000000000000002, 666000000000000003
FUTURE = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
# Reminders: two of A, one of A made before reminders recorded their server, one stopped, two of B.
OF_A, LEGACY_A, STOPPED_A, OF_B, LEGACY_B = 1, 2, 3, 4, 5


def reminder(reminder_id, guild_id, channel_id, message, *, active=True, roles='["everyone"]', repeat=None):
    return ScheduledReminder(
        id=reminder_id, guild_id=guild_id, channel_id=channel_id, reminder_time=FUTURE, role_names_json=roles,
        message=message, repeat_every_days=repeat, is_active=active, created_by_user_id=ALMA,
    )


@pytest_asyncio.fixture
async def site(db):  # noqa: F811
    async with db.session() as session:
        session.add_all(
            [
                DiscordChannel(channel_id=A_NEWS, guild_id=A, name="alpha-news", kind="news", position=1, bot_can_post=False),
                DiscordChannel(channel_id=A_VOICE, guild_id=A, name="Alpha Voice", kind="voice", position=2),
                DiscordChannel(channel_id=A_CATEGORY, guild_id=A, name="Info", kind="category", position=3),
                DiscordRole(role_id=A_ROLE, guild_id=A, name="Stewards", position=2, color=0xFF0000),
                DiscordRole(role_id=A_BOT_ROLE, guild_id=A, name="Some Bot", position=1, managed=True),
                DiscordRole(role_id=B_ROLE, guild_id=B, name="Beta Guards", position=1),
                GuildConfiguration(guild_id=A, kingdom_id=830, time_zone="Europe/Kyiv", gift_code_channel_id=A_CHANNEL,
                                   translation_languages="en,uk", manager_role_id=A_ROLE),
                GuildConfiguration(guild_id=B, kingdom_id=795, gift_code_channel_id=B_CHANNEL),
                reminder(OF_A, A, A_CHANNEL, "Bear trap", repeat=2),
                reminder(LEGACY_A, None, A_NEWS, "Old alpha reminder", roles='["nobody"]'),
                reminder(STOPPED_A, A, A_CHANNEL, "Stopped alpha reminder", active=False),
                reminder(OF_B, B, B_CHANNEL, "Beta rally"),
                reminder(LEGACY_B, None, B_CHANNEL, "Old beta reminder"),
            ]
        )
    return db


async def jobs_of(database) -> list[tuple[str, int, int, dict]]:
    return [
        (job.kind, job.requested_by_user_id, job.guild_id, job.payload) for job in await all_jobs(queue_for(database))
    ]


async def active(database) -> dict[int, bool]:
    async with database.session() as session:
        return {row.id: row.is_active for row in (await session.execute(select(ScheduledReminder))).scalars()}


# --- each role against each address -----------------------------------------------------

READS = ["/settings", "/reminders", "/reminders?state=all", f"/reminders/{OF_A}", f"/reminders/{LEGACY_A}", "/codes/WINTER/rerun"]
CHANGES = [
    ("PATCH", "/settings", {"aiReplies": True}, UPDATE_SETTINGS),
    ("POST", "/reminders", {"channelId": str(A_CHANNEL), "when": "2099-02-02 08:00", "message": "Rally"}, SAVE_REMINDER),
    ("PATCH", f"/reminders/{OF_A}", {"message": "Bear trap, bring troops"}, SAVE_REMINDER),
    ("POST", f"/reminders/{OF_A}/cancel", None, CANCEL_REMINDER),
    ("POST", "/alliances/lookup", {"kingdom": 830}, LIST_ALLIANCES),
    ("POST", "/alliances/import", {"kingdom": 830, "alliance": "FKN"}, IMPORT_ALLIANCE),
    ("POST", "/codes/WINTER/rerun", None, RERUN_CODE),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", READS)
async def test_manager_reads_answer_the_servers_managers_and_the_owner_only(site, path):
    answers = {}
    for who in PEOPLE:
        async with browser(site, who) as client:
            response = await client.get(f"/api/servers/{A}{path}")
        answers[PEOPLE[who]] = (response.status_code, response.json().get("error"))
    async with browser(site, None) as signed_out:
        answers["signed out"] = ((await signed_out.get(f"/api/servers/{A}{path}")).status_code, None)

    assert answers == {
        "the owner": (200, None), "manager of A": (200, None),
        # A member knows the server is there; anyone else gets the answer of a server that is not.
        "member of A": (403, "Managers only"), "another member of A": (403, "Managers only"),
        "manager of B": (404, "Not found"), "member of B": (404, "Not found"), "in no server": (404, "Not found"),
        "signed out": (401, None),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,body,kind", CHANGES, ids=[f"{method} {path}" for method, path, _, _ in CHANGES])
async def test_manager_changes_are_taken_from_the_servers_managers_and_the_owner_only(site, method, path, body, kind):
    for who, refused in ((ARNO, (403, {"error": "Managers only"})), (BELA, (404, {"error": "Not found"})),
                         (BRUNO, (404, {"error": "Not found"})), (OUTSIDER, (404, {"error": "Not found"}))):
        response = await send(site, who, method, f"/servers/{A}{path}", body)
        assert (response.status_code, response.json()) == refused, PEOPLE[who]
    async with browser(site, None) as signed_out:
        response = await signed_out.request(method, f"/api/servers/{A}{path}", json=body, headers=FROM_SITE)
        assert response.status_code == 401
    # A manager's own browser, made to send the change by a page of another site.
    async with browser(site, ALMA) as forged:
        response = await forged.request(method, f"/api/servers/{A}{path}", json=body)
        assert (response.status_code, response.json()) == (403, {"error": "Cross-site request refused"})
    assert await jobs_of(site) == []

    for who in (ALMA, OWNER):
        response = await send(site, who, method, f"/servers/{A}{path}", body)
        assert response.status_code == 202, response.text
        job = JobView.model_validate(response.json())
        assert (job.kind, job.status, job.result, job.progress) == (kind, "pending", None, None)
    assert [(asked, by, where) for asked, by, where, _ in await jobs_of(site)] == [(kind, ALMA, A), (kind, OWNER, A)]


# --- settings ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_settings_page_gets_the_settings_and_this_servers_choices(site):
    page = await get(site, ALMA, f"/servers/{A}/settings")

    ServerSettings.model_validate(page)  # the shape the site's page is built on
    assert page["settings"] == {
        "kingdom": 830, "giftCodeChannelId": str(A_CHANNEL), "calendarChannelId": None, "updateNewsChannelId": None,
        "updateNewsEnabled": True, "translationLanguages": ["en", "uk"], "timeZone": "Europe/Kyiv",
        "allianceNoticeAid": None, "allianceNoticeName": None, "allianceNoticeChannelId": None,
        "kvkPostChannelId": None, "translationSkipChannelIds": [],
        "managerRoleId": str(A_ROLE), "aiReplies": False,
    }
    assert [(row["id"], row["name"], row["kind"], row["botCanPost"]) for row in page["channels"]] == [
        (str(A_CHANNEL), "alpha-gifts", "text", None), (str(A_NEWS), "alpha-news", "news", False),
        (str(A_VOICE), "Alpha Voice", "voice", None), (str(A_CATEGORY), "Info", "category", None),
    ]
    assert [(row["id"], row["name"], row["managed"], row["assignable"]) for row in page["roles"]] == [
        (str(A_ROLE), "Stewards", False, True), (str(A_BOT_ROLE), "Some Bot", True, False),
    ]
    assert page["languages"][1] == {"code": "uk", "name": "Ukrainian", "native": "Українська", "flag": "🇺🇦"}
    assert (len(page["languages"]), page["maxLanguages"]) == (24, 3)
    assert {"UTC", "Europe/Kyiv", "America/New_York"} <= set(page["timeZones"])
    assert page["timeZones"] == sorted(page["timeZones"])
    # Nothing of the other server is offered.
    for theirs in (str(B_CHANNEL), "beta-gifts", str(B_ROLE), "Beta Guards", "795"):
        assert theirs not in json.dumps(page)

    # Alma manages the bot by the chosen role, not by Manage Server in Discord.
    assert page["canChangeManagerRole"] is False
    assert (await get(site, OWNER, f"/servers/{A}/settings"))["canChangeManagerRole"] is True
    async with site.session() as session:
        await session.execute(
            update(DiscordMember).where(DiscordMember.user_id == ALMA).values(manages_server=True)
        )
    assert (await get(site, ALMA, f"/servers/{A}/settings"))["canChangeManagerRole"] is True

    # A server the bot has written no settings for yet shows the defaults.
    async with site.session() as session:
        await session.execute(GuildConfiguration.__table__.delete().where(GuildConfiguration.guild_id == B))
    fresh = (await get(site, BELA, f"/servers/{B}/settings"))["settings"]
    assert (fresh["kingdom"], fresh["timeZone"], fresh["translationLanguages"], fresh["updateNewsEnabled"]) == (
        None, "UTC", [], True,
    )


@pytest.mark.asyncio
async def test_a_settings_form_goes_to_the_bot_as_it_was_sent(site):
    response = await send(site, ALMA, "PATCH", f"/servers/{A}/settings", {
        "kingdom": 831, "giftCodeChannelId": str(A_NEWS), "calendarChannelId": str(A_CHANNEL),
        "updateNewsChannelId": None, "updateNewsEnabled": False, "translationLanguages": ["de"],
        "timeZone": "america/new_york", "aiReplies": True,
        "allianceNoticeAid": "84000001", "allianceNoticeChannelId": str(A_NEWS), "kvkPostChannelId": str(A_NEWS),
        "translationSkipChannelIds": [str(A_NEWS)],
        # Only shown: the bot gets an alliance's name from the game.
        "allianceNoticeName": "[BAD] Made up",
        # Sent unchanged with the rest of the form by someone who may not change it.
        "managerRoleId": str(A_ROLE),
    })

    assert response.status_code == 202
    assert await jobs_of(site) == [(UPDATE_SETTINGS, ALMA, A, {
        "changes": {
            "kingdom": 831, "gift_code_channel_id": A_NEWS, "calendar_channel_id": A_CHANNEL,
            "update_news_channel_id": None, "update_news_enabled": False, "translation_languages": ["de"],
            "time_zone": "america/new_york", "ai_replies": True, "manager_role_id": A_ROLE,
            "alliance_notice_aid": 84000001, "alliance_notice_channel_id": A_NEWS,
            "kvk_post_channel_id": A_NEWS, "translation_skip_channel_ids": [A_NEWS],
        },
        "visitorName": "manager of A",
    })]
    # Nothing is written by the site itself: the bot saves, so its own copy is current.
    assert (await get(site, ALMA, f"/servers/{A}/settings"))["settings"]["kingdom"] == 830


@pytest.mark.asyncio
async def test_a_wrong_settings_form_is_answered_at_once_and_the_bot_is_not_asked(site):
    async def problems(who, body):
        response = await send(site, who, "PATCH", f"/servers/{A}/settings", body)
        assert response.status_code == 422, response.text
        answer = response.json()
        assert answer["code"] == "invalid_settings" and answer["error"] == answer["problems"][0]["message"]
        return {(problem["field"], problem["code"]) for problem in answer["problems"]}

    # Another server's channel and role are not this server's, whoever asks.
    for who in (ALMA, OWNER):
        assert await problems(who, {"giftCodeChannelId": str(B_CHANNEL), "aiReplies": True}) == {
            ("giftCodeChannelId", "unknown_channel"),
        }
    assert await problems(OWNER, {"managerRoleId": str(B_ROLE)}) == {("managerRoleId", "unknown_role")}
    assert await problems(OWNER, {"managerRoleId": str(A_BOT_ROLE)}) == {("managerRoleId", "role_not_assignable")}
    assert await problems(ALMA, {"managerRoleId": None}) == {("managerRoleId", "manager_role_denied")}
    assert await problems(ALMA, {
        "kingdom": 0, "calendarChannelId": str(A_VOICE), "updateNewsChannelId": "not-a-number",
        "translationLanguages": ["en", "uk", "de", "fr"], "timeZone": "Atlantis",
        "translationSkipChannelIds": [str(A_CHANNEL), str(B_CHANNEL)],
    }) == {
        ("kingdom", "invalid_kingdom"), ("calendarChannelId", "unknown_channel"),
        ("updateNewsChannelId", "unknown_channel"), ("translationLanguages", "too_many_languages"),
        ("timeZone", "unknown_time_zone"), ("translationSkipChannelIds", "unknown_channel"),
    }
    assert await problems(ALMA, {"allianceNoticeAid": "KOR", "allianceNoticeChannelId": str(B_CHANNEL)}) == {
        ("allianceNoticeAid", "unknown_alliance"), ("allianceNoticeChannelId", "unknown_channel"),
    }
    assert await problems(ALMA, {"translationLanguages": ["xx"]}) == {("translationLanguages", "unknown_language")}
    assert await problems(ALMA, {"kingdom": None}) == {("kingdom", "invalid_kingdom")}

    nothing = await send(site, ALMA, "PATCH", f"/servers/{A}/settings", {})
    assert (nothing.status_code, nothing.json()) == (422, {"error": "Nothing to change.", "code": "nothing_to_change"})
    unknown_only = await send(site, ALMA, "PATCH", f"/servers/{A}/settings", {"ownerId": "1", "timeZone": None})
    assert unknown_only.json()["code"] == "nothing_to_change"
    garbled = await send(site, ALMA, "PATCH", f"/servers/{A}/settings", {"aiReplies": "perhaps"})
    assert (garbled.status_code, garbled.json()) == (422, {"error": "The request is not valid."})

    assert await jobs_of(site) == []


# --- reminders --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_servers_reminders_are_its_own_with_times_on_its_clock(site):
    page = await get(site, ALMA, f"/servers/{A}/reminders")

    listed = ServerReminders.model_validate(page)
    assert listed.time_zone == "Europe/Kyiv"
    # The one made before reminders recorded their server is found by its channel.
    assert {row.id: row.message for row in listed.reminders} == {str(OF_A): "Bear trap", str(LEGACY_A): "Old alpha reminder"}
    bear = next(row for row in page["reminders"] if row["id"] == str(OF_A))
    assert bear == {
        "id": str(OF_A), "guildId": str(A), "channelId": str(A_CHANNEL), "channelName": "alpha-gifts",
        "reminderTime": "2099-01-01T12:00:00Z", "roles": ["everyone"], "message": "Bear trap", "repeatEveryDays": 2,
        "isActive": True, "createdBy": str(ALMA), "createdByName": "Manager Of A", "lastSentAt": None,
        "lastError": None, "createdAt": bear["createdAt"], "fromCalendar": False, "events": [], "localTime": "2099-01-01 14:00",
        "timeZone": "Europe/Kyiv",
    }
    # Where a reminder can be made: the server's text and announcement channels.
    assert [(row["id"], row["botCanPost"]) for row in page["channels"]] == [(str(A_CHANNEL), None), (str(A_NEWS), False)]

    # Whom it can mention, besides @everyone.
    assert [(row["id"], row["name"]) for row in page["roles"]] == [(str(A_ROLE), "Stewards"), (str(A_BOT_ROLE), "Some Bot")]

    everything = await get(site, OWNER, f"/servers/{A}/reminders", state="all")
    assert sorted(row["id"] for row in everything["reminders"]) == [str(OF_A), str(LEGACY_A), str(STOPPED_A)]
    one = ServerReminder.model_validate(await get(site, ALMA, f"/servers/{A}/reminders/{LEGACY_A}"))
    assert (one.message, one.roles, one.guild_id, one.local_time) == ("Old alpha reminder", [], None, "2099-01-01 14:00")

    theirs = await get(site, BELA, f"/servers/{B}/reminders")
    assert (theirs["timeZone"], sorted(row["id"] for row in theirs["reminders"])) == ("UTC", [str(OF_B), str(LEGACY_B)])
    for secret in ("Beta rally", "Old beta reminder", str(B_CHANNEL), "beta-gifts"):
        assert secret not in json.dumps(page) and secret not in json.dumps(everything)


@pytest.mark.asyncio
async def test_a_role_kept_by_its_id_is_shown_by_its_name(site):
    gone = "666000000000000099"
    async with site.session() as session:
        await session.execute(
            update(ScheduledReminder).where(ScheduledReminder.id == OF_A)
            .values(role_names_json=json.dumps(["everyone", str(A_ROLE), gone]))
        )
    for path in (f"/servers/{A}/reminders/{OF_A}", f"/servers/{A}/reminders"):
        page = await get(site, ALMA, path)
        row = next(row for row in page.get("reminders", [page]) if row["id"] == str(OF_A))
        # The page says of an id that is left that its role was deleted.
        assert row["roles"] == ["everyone", "Stewards", gone]


@pytest.mark.asyncio
async def test_another_servers_reminder_is_not_there_for_a_manager_to_see_change_or_cancel(site):
    for who in (ALMA, OWNER):
        for theirs in (OF_B, LEGACY_B, 424242, "abc"):
            seen = await send(site, who, "GET", f"/servers/{A}/reminders/{theirs}")
            edited = await send(site, who, "PATCH", f"/servers/{A}/reminders/{theirs}", {"message": "Mine now"})
            cancelled = await send(site, who, "POST", f"/servers/{A}/reminders/{theirs}/cancel")
            for response in (seen, edited, cancelled):
                assert (response.status_code, response.json()) == (404, {"error": "Not found"}), (PEOPLE[who], theirs)

    assert await active(site) == {OF_A: True, LEGACY_A: True, STOPPED_A: False, OF_B: True, LEGACY_B: True}
    assert await jobs_of(site) == []


@pytest.mark.asyncio
async def test_a_cancel_is_handed_to_the_bot_which_checks_the_reminders_channel(site):
    # In Discord a reminder is cancelled in its own channel, so only by someone who can be
    # there. The site cannot know that: the bot asks Discord, as it does for a change.
    cancelled = await send(site, ALMA, "POST", f"/servers/{A}/reminders/{OF_A}/cancel")
    legacy = await send(site, OWNER, "POST", f"/servers/{A}/reminders/{LEGACY_A}/cancel")

    for response in (cancelled, legacy):
        assert response.status_code == 202
        assert JobView.model_validate(response.json()).kind == CANCEL_REMINDER
    assert await jobs_of(site) == [
        (CANCEL_REMINDER, ALMA, A, {"reminderId": OF_A, "channelId": A_CHANNEL, "visitorName": "manager of A"}),
        (CANCEL_REMINDER, OWNER, A, {"reminderId": LEGACY_A, "channelId": A_NEWS, "visitorName": "the owner"}),
    ]
    # Nothing is stopped by the site itself.
    assert await active(site) == {OF_A: True, LEGACY_A: True, STOPPED_A: False, OF_B: True, LEGACY_B: True}

    # One that is already stopped is answered at once, as for a change of it.
    stopped = await send(site, ALMA, "POST", f"/servers/{A}/reminders/{STOPPED_A}/cancel")
    edited = await send(site, ALMA, "PATCH", f"/servers/{A}/reminders/{STOPPED_A}", {"message": "Again"})
    for response in (stopped, edited):
        assert (response.status_code, response.json()) == (
            409, {"error": "This reminder is no longer active.", "code": "reminder_gone"},
        )
    assert len(await jobs_of(site)) == 2


@pytest.mark.asyncio
async def test_the_owners_cancel_of_any_reminder_stays_a_direct_change(site):
    cancelled = await send(site, OWNER, "POST", f"/reminders/{OF_A}/cancel")

    assert (cancelled.status_code, cancelled.json()["isActive"]) == (200, False)
    assert (await send(site, ALMA, "POST", f"/reminders/{LEGACY_A}/cancel")).status_code == 403
    assert await active(site) == {OF_A: False, LEGACY_A: True, STOPPED_A: False, OF_B: True, LEGACY_B: True}
    assert await jobs_of(site) == []


@pytest.mark.asyncio
async def test_a_new_reminder_is_checked_and_handed_to_the_bot(site):
    body = {"channelId": str(A_NEWS), "when": "2099-02-02T08:00", "message": "  Rally at the gate  ", "repeatEveryDays": 7}

    saved = await send(site, ALMA, "POST", f"/servers/{A}/reminders", body)
    preview = await send(site, ALMA, "POST", f"/servers/{A}/reminders", {**body, "preview": True})

    assert (saved.status_code, preview.status_code) == (202, 202)
    payload = {"reminderId": None, "channelId": A_NEWS, "when": "2099-02-02T08:00", "message": "  Rally at the gate  ",
               "repeatEveryDays": 7, "mentions": [], "visitorName": "manager of A"}
    assert await jobs_of(site) == [
        (SAVE_REMINDER, ALMA, A, {**payload, "preview": False}), (SAVE_REMINDER, ALMA, A, {**payload, "preview": True}),
    ]
    assert len(await active(site)) == 5  # nothing is written by the site itself

    picked = ["everyone", str(A_ROLE)]
    assert (await send(site, ALMA, "POST", f"/servers/{A}/reminders", {**body, "mentions": picked})).status_code == 202
    assert (await jobs_of(site))[-1][3]["mentions"] == picked


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changed,code",
    [
        ({"channelId": str(B_CHANNEL)}, "unknown_channel"),
        ({"channelId": str(A_VOICE)}, "unknown_channel"),
        ({"channelId": "general"}, "unknown_channel"),
        ({"when": "next friday"}, "invalid_time"),
        ({"when": "2020-01-01 12:00"}, "time_in_past"),
        # Europe/Kyiv: 03:30 does not exist when the clocks go forward and happens twice when they go back.
        ({"when": "2099-03-29 03:30"}, "time_does_not_exist"),
        ({"when": "2099-10-25 03:30"}, "time_is_ambiguous"),
        ({"mentions": [str(B_ROLE)]}, "unknown_role"),
        ({"mentions": ["everyone", "Stewards"]}, "unknown_role"),
        ({"message": "   "}, "invalid_message"),
        ({"message": "x" * 1901}, "invalid_message"),
        ({"repeatEveryDays": 0}, "invalid_repeat"),
        ({"repeatEveryDays": 366}, "invalid_repeat"),
    ],
)
async def test_a_wrong_reminder_form_is_answered_at_once(site, changed, code):
    body = {"channelId": str(A_CHANNEL), "when": "2099-02-02 08:00", "message": "Rally", **changed}

    for who in (ALMA, OWNER):
        response = await send(site, who, "POST", f"/servers/{A}/reminders", body)
        assert (response.status_code, response.json()["code"]) == (422, code)
        assert response.json()["error"]
    assert await jobs_of(site) == []


@pytest.mark.asyncio
async def test_an_edit_keeps_the_reminders_channel_and_its_time_unless_a_new_one_is_sent(site):
    kept = await send(site, ALMA, "PATCH", f"/servers/{A}/reminders/{OF_A}", {"message": "Bear trap, bring troops"})
    moved = await send(site, OWNER, "PATCH", f"/servers/{A}/reminders/{LEGACY_A}", {
        "message": "Old alpha reminder", "when": "2099-03-03 09:30", "repeatEveryDays": 1, "mentions": [], "preview": True,
        # A form cannot move a reminder to another channel.
        "channelId": str(B_CHANNEL),
    })

    assert (kept.status_code, moved.status_code) == (202, 202)
    assert await jobs_of(site) == [
        (SAVE_REMINDER, ALMA, A, {"reminderId": OF_A, "channelId": A_CHANNEL, "when": None,
                                  "message": "Bear trap, bring troops", "repeatEveryDays": None, "mentions": None,
                                  "preview": False, "visitorName": "manager of A"}),
        (SAVE_REMINDER, OWNER, A, {"reminderId": LEGACY_A, "channelId": A_NEWS, "when": "2099-03-03 09:30",
                                   "message": "Old alpha reminder", "repeatEveryDays": 1, "mentions": [], "preview": True,
                                   "visitorName": "the owner"}),
    ]

    stopped = await send(site, ALMA, "PATCH", f"/servers/{A}/reminders/{STOPPED_A}", {"message": "Again"})
    assert (stopped.status_code, stopped.json()) == (
        409, {"error": "This reminder is no longer active.", "code": "reminder_gone"},
    )
    for body, code in (({"message": ""}, None), ({"message": "Ok", "when": "2020-01-01 12:00"}, "time_in_past"),
                       ({"message": "Ok", "repeatEveryDays": 400}, "invalid_repeat"),
                       ({"message": "Ok", "mentions": [str(B_ROLE)]}, "unknown_role")):
        refused = await send(site, ALMA, "PATCH", f"/servers/{A}/reminders/{OF_A}", body)
        assert (refused.status_code, refused.json().get("code")) == (422, code)
    assert len(await jobs_of(site)) == 2


# --- alliance import --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_alliance_lookup_and_import_go_to_the_bot(site):
    lookup = await send(site, ALMA, "POST", f"/servers/{A}/alliances/lookup", {"kingdom": 830})
    imported = await send(site, ALMA, "POST", f"/servers/{A}/alliances/import", {"kingdom": 830, "alliance": " FKN "})

    assert (lookup.status_code, imported.status_code) == (202, 202)
    assert await jobs_of(site) == [
        (LIST_ALLIANCES, ALMA, A, {"kingdom": 830, "visitorName": "manager of A"}),
        (IMPORT_ALLIANCE, ALMA, A, {"kingdom": 830, "alliance": "FKN", "visitorName": "manager of A"}),
    ]

    for path, body in (("lookup", {"kingdom": 0}), ("lookup", {}), ("lookup", {"kingdom": "many"}),
                       ("import", {"kingdom": 830}), ("import", {"kingdom": 830, "alliance": ""}),
                       ("import", {"kingdom": -1, "alliance": "FKN"})):
        refused = await send(site, ALMA, "POST", f"/servers/{A}/alliances/{path}", body)
        assert (refused.status_code, refused.json()) == (422, {"error": "The request is not valid."})
    assert len(await jobs_of(site)) == 2


@pytest.mark.asyncio
async def test_the_page_follows_a_long_job_by_its_progress(site):
    queue = queue_for(site)
    asked = await send(site, ALMA, "POST", f"/servers/{A}/alliances/import", {"kingdom": 830, "alliance": "FKN"})
    job_id = asked.json()["id"]
    address = f"/servers/{A}/jobs/{job_id}"

    assert await queue.claim(int(job_id)) is True
    assert (await get(site, ALMA, address))["progress"] is None
    await queue.report(int(job_id), {"step": "ids", "done": 40, "total": 97})
    running = await get(site, ALMA, address)
    assert (running["status"], running["progress"]) == ("running", {"step": "ids", "done": 40, "total": 97})

    # Only whoever asked (and the owner) may follow it, and only at its own server.
    assert (await get(site, OWNER, address))["progress"]["done"] == 40
    assert (await send(site, ARNO, "GET", address)).status_code == 404
    assert (await send(site, BELA, "GET", f"/servers/{B}/jobs/{job_id}")).status_code == 404

    await queue.finish(int(job_id), {"added": []})
    done = await get(site, ALMA, address)
    assert (done["status"], done["progress"], done["result"]) == ("done", None, {"added": []})
    # A report that arrives after the end changes nothing.
    await queue.report(int(job_id), {"step": "saving", "done": 1, "total": 1})
    assert (await get(site, ALMA, address))["progress"] is None


@pytest.mark.asyncio
async def test_someone_who_stopped_managing_the_server_no_longer_reads_what_they_asked_as_a_manager(site):
    queue = queue_for(site)
    asked = await send(site, ALMA, "POST", f"/servers/{A}/alliances/import", {"kingdom": 830, "alliance": "FKN"})
    added = await send(site, ALMA, "POST", f"/servers/{A}/players", {"playerIds": ["9001"]})
    assert (asked.status_code, added.status_code) == (202, 202)
    manager_job, member_job = (f"/servers/{A}/jobs/{response.json()['id']}" for response in (asked, added))
    assert await queue.claim(int(asked.json()["id"])) is True
    await queue.finish(int(asked.json()["id"]), {"added": [{"playerId": "1001", "name": "Gov"}]})
    assert (await get(site, ALMA, manager_job))["result"] is not None

    # The role is taken away in Discord; the bot writes it down.
    async with site.session() as session:
        await session.execute(
            update(DiscordMember).where(DiscordMember.guild_id == A, DiscordMember.user_id == ALMA).values(is_manager=False)
        )

    refused = await send(site, ALMA, "GET", manager_job)
    assert (refused.status_code, refused.json()) == (403, {"error": "Managers only"})
    # What any member may ask for is still theirs to read, and the owner reads both.
    assert (await get(site, ALMA, member_job))["kind"] == "players.add"
    assert (await get(site, OWNER, manager_job))["result"] == {"added": [{"playerId": "1001", "name": "Gov"}]}


@pytest.mark.asyncio
async def test_what_the_bot_answers_reaches_the_page_and_a_slow_bot_is_reported(site):
    queue = queue_for(site)
    runner = SiteJobRunner(queue)

    async def refuse(job):
        raise JobFailed("not_manager", "Only this server's managers can do this.")

    runner.register(LIST_ALLIANCES, refuse)
    asked = await send(site, ALMA, "POST", f"/servers/{A}/alliances/lookup", {"kingdom": 830})
    await runner.run_once()
    await runner.wait()

    # The role was taken away between the page's check and the bot's.
    failed = await get(site, ALMA, f"/servers/{A}/jobs/{asked.json()['id']}")
    assert (failed["status"], failed["error"], failed["message"]) == (
        "failed", "not_manager", "Only this server's managers can do this.",
    )


@pytest.mark.asyncio
async def test_a_manager_has_a_limit_of_requests_waiting_for_the_bot(site):
    for _ in range(MAX_OPEN_PER_VISITOR):
        assert (await send(site, ALMA, "POST", f"/servers/{A}/alliances/lookup", {"kingdom": 830})).status_code == 202

    for method, path, body in (("POST", "/alliances/lookup", {"kingdom": 830}), ("PATCH", "/settings", {"aiReplies": True}),
                               ("POST", "/codes/WINTER/rerun", None)):
        refused = await send(site, ALMA, method, f"/servers/{A}{path}", body)
        assert (refused.status_code, refused.json()["code"], refused.headers["retry-after"]) == (429, "too_many_own", "15")
    assert len(await jobs_of(site)) == MAX_OPEN_PER_VISITOR


# --- running a code again ---------------------------------------------------------------


async def ran_again(database, ago: timedelta | None, status="completed", server=A):
    """A manager of ``server`` ran WINTER again ``ago`` (None: never), as the bot writes it down."""
    async with database.session() as session:
        await session.execute(update(GiftCode).where(GiftCode.code == "WINTER").values(auto_redeem_status=status))
        await session.execute(
            delete(GiftCodeRerun).where(GiftCodeRerun.gift_code == "WINTER", GiftCodeRerun.guild_id == server)
        )
        if ago is not None:
            session.add(GiftCodeRerun(gift_code="WINTER", guild_id=server, rerun_at=datetime.now(UTC) - ago))


@pytest.mark.asyncio
async def test_the_page_sees_when_a_code_may_be_run_again(site):
    never = RerunState.model_validate(await get(site, ALMA, f"/servers/{A}/codes/WINTER/rerun"))
    assert (never.code, never.status, never.last_rerun_at, never.next_rerun_at, never.can_rerun) == (
        "WINTER", "completed", None, None, True,
    )

    # A server has one run an hour per code; owners never wait.
    await ran_again(site, timedelta(minutes=10))
    soon = RerunState.model_validate(await get(site, ALMA, f"/servers/{A}/codes/WINTER/rerun"))
    wait = (soon.next_rerun_at - datetime.now(UTC)).total_seconds()
    assert soon.can_rerun is False and 49 * 60 < wait <= 50 * 60 and soon.last_rerun_at is not None
    owner = RerunState.model_validate(await get(site, OWNER, f"/servers/{A}/codes/WINTER/rerun"))
    assert (owner.can_rerun, owner.next_rerun_at) == (True, None) and owner.last_rerun_at is not None

    await ran_again(site, timedelta(minutes=61))
    later = RerunState.model_validate(await get(site, ALMA, f"/servers/{A}/codes/WINTER/rerun"))
    assert (later.can_rerun, later.next_rerun_at) == (True, None)

    await ran_again(site, None, status="pending")
    busy = RerunState.model_validate(await get(site, ALMA, f"/servers/{A}/codes/WINTER/rerun"))
    assert (busy.status, busy.can_rerun, busy.next_rerun_at) == ("pending", False, None)

    for who in (ALMA, OWNER):
        assert (await send(site, who, "GET", f"/servers/{A}/codes/SUMMER/rerun")).status_code == 404
        assert (await send(site, who, "POST", f"/servers/{A}/codes/SUMMER/rerun")).status_code == 404


@pytest.mark.asyncio
async def test_one_servers_re_run_neither_holds_up_another_server_nor_is_shown_to_it(site):
    await ran_again(site, timedelta(minutes=10), server=A)

    # B's manager, and the owner looking at B, see a code B never ran again.
    for who in (BELA, OWNER):
        theirs = RerunState.model_validate(await get(site, who, f"/servers/{B}/codes/WINTER/rerun"))
        assert (theirs.last_rerun_at, theirs.next_rerun_at, theirs.can_rerun) == (None, None, True), PEOPLE[who]
    allowed = await send(site, BELA, "POST", f"/servers/{B}/codes/WINTER/rerun")
    assert allowed.status_code == 202
    assert await jobs_of(site) == [(RERUN_CODE, BELA, B, {"code": "WINTER", "visitorName": "manager of B"})]

    # And B's own hour says nothing to A, whose wait is still its own.
    await ran_again(site, timedelta(minutes=1), server=B)
    mine = RerunState.model_validate(await get(site, ALMA, f"/servers/{A}/codes/WINTER/rerun"))
    wait = (mine.next_rerun_at - datetime.now(UTC)).total_seconds()
    assert 49 * 60 < wait <= 50 * 60
    assert (await send(site, BELA, "POST", f"/servers/{B}/codes/WINTER/rerun")).status_code == 409


@pytest.mark.asyncio
async def test_a_re_run_inside_the_hour_is_refused_at_once_except_to_an_owner(site):
    await ran_again(site, timedelta(minutes=10))

    refused = await send(site, ALMA, "POST", f"/servers/{A}/codes/WINTER/rerun")
    assert refused.status_code == 409
    answer = refused.json()
    assert (answer["code"], answer["error"]) == ("too_soon", "This code was run again less than an hour ago.")
    wait = (datetime.fromisoformat(answer["nextRerunAt"]) - datetime.now(UTC)).total_seconds()
    assert 49 * 60 < wait <= 50 * 60
    assert await jobs_of(site) == []

    allowed = await send(site, OWNER, "POST", f"/servers/{A}/codes/WINTER/rerun")
    assert allowed.status_code == 202
    assert await jobs_of(site) == [(RERUN_CODE, OWNER, A, {"code": "WINTER", "visitorName": "the owner"})]
