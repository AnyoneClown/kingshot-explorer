"""The site's game pages (calendar, KvK, rankings) for every member, the event pings for
managers. The site serves the bot's copies and asks the bot for
new ones; it never asks the game."""

import json
from datetime import datetime, timedelta, UTC

import pytest
from redis.exceptions import RedisError
from sqlalchemy import delete, update

from api.schemas import CalendarPings, GameData
from db.models import CalendarPingSetting, GameDataSnapshot, GuildConfiguration, ScheduledReminder
from services.calendar_ping_service import BearTrap, Occurrence, ping_details
from services.site_jobs import GAME_REFRESH, SAVE_CALENDAR_PINGS, SAVE_REMINDER, JobRefused
from tests.redis_helpers import queue_for
from tests.test_api_manager import A_ROLE, B_ROLE, jobs_of, site  # noqa: F401  (site is the fixture used here)
from tests.test_api_servers import (  # noqa: F401  (db is the fixture site builds on)
    A,
    A_CHANNEL,
    ADA,
    ALMA,
    ARNO,
    B,
    B_CHANNEL,
    BELA,
    BRUNO,
    OUTSIDER,
    OWNER,
    browser,
    db,
    get,
    player,
    send,
)

NOW = datetime.now(UTC)


def calendar_copy(start: datetime) -> dict:
    return {
        "kingdom": 830, "currentWeek": 1, "includesNextWeek": True, "kvk": None, "transfer": None,
        "events": [
            {"key": "castle-battle", "slot": "castle-battle", "name": "Castle Battle", "phase": "event",
             "title": "Castle Battle", "category": "WAR", "start": start.isoformat(),
             "end": (start + timedelta(hours=6)).isoformat(), "main": True, "estimated": False, "battle": False,
             "dayOnly": False},
            {"key": "growth-pack", "slot": "growth-pack", "name": "Growth Pack", "phase": "event", "title": "Growth Pack",
             "category": "PACK", "start": start.isoformat(), "end": (start + timedelta(days=1)).isoformat(),
             "main": False, "estimated": False, "battle": False, "dayOnly": False},
        ],
    }


async def save_copy(database, key, payload, *, age=timedelta(0), error=None):
    async with database.session() as session:
        session.add(
            GameDataSnapshot(
                key=key, payload=json.dumps(payload) if payload is not None else None,
                fetched_at=NOW - age if payload is not None else None, checked_at=NOW - (age if error is None else timedelta(0)),
                error=error,
            )
        )


async def game_jobs(database):
    return [(kind, user, guild, payload) for kind, user, guild, payload in await jobs_of(database) if kind == GAME_REFRESH]


@pytest.mark.asyncio
async def test_a_member_sees_the_calendar_and_the_bot_is_asked_once_for_a_missing_copy(site):  # noqa: F811
    page = GameData.model_validate(await get(site, ARNO, f"/servers/{A}/calendar"))
    assert (page.kingdom, page.time_zone, page.data, page.refreshing) == (830, "Europe/Kyiv", None, True)
    assert await game_jobs(site) == [(GAME_REFRESH, ARNO, A, {"what": "calendar", "kingdom": 830})]
    # While the bot works on it, other visitors wait for the same job.
    assert (await get(site, ALMA, f"/servers/{A}/calendar"))["refreshing"] is True
    assert len(await game_jobs(site)) == 1


@pytest.mark.asyncio
async def test_a_fresh_copy_is_served_as_it_is_and_an_old_one_while_the_bot_refreshes_it(site):  # noqa: F811
    await save_copy(site, "calendar:830", calendar_copy(NOW + timedelta(hours=2)), age=timedelta(minutes=2))
    page = await get(site, ARNO, f"/servers/{A}/calendar")
    assert page["data"]["events"][0]["key"] == "castle-battle" and page["refreshing"] is False
    assert page["fetchedAt"] is not None and await game_jobs(site) == []

    await save_copy(site, "kvk:830", {"wins": 3, "history": []}, age=timedelta(hours=2))
    page = await get(site, ARNO, f"/servers/{A}/kvk")
    assert page["data"] == {"wins": 3, "history": []} and page["refreshing"] is True
    assert [payload for *_, payload in await game_jobs(site)] == [{"what": "kvk", "kingdom": 830}]


@pytest.mark.asyncio
async def test_a_source_that_just_failed_is_not_asked_again_at_once(site):  # noqa: F811
    await save_copy(site, "leaderboard:3:830", None, error="unavailable")
    page = await get(site, ARNO, f"/servers/{A}/leaderboard")
    assert (page["error"], page["refreshing"], page["data"]) == ("unavailable", False, None)
    types = {board["type"] for board in page["boards"]}
    assert types >= {1, 3, 5, 9, 13, 14, 15, 19} and 2 not in types
    assert await game_jobs(site) == []


@pytest.mark.asyncio
async def test_a_refused_request_is_busy_and_a_queue_that_does_not_answer_is_not(site, monkeypatch):  # noqa: F811
    # The page tells these apart: "busy" passes once the waiting requests are done, while a
    # queue that is down says nothing about anyone's requests. Both keep the old copy.
    await save_copy(site, "kvk:830", {"wins": 3, "history": []}, age=timedelta(hours=2))
    queue = queue_for(site)

    async def refused(*args, **kwargs):
        raise JobRefused("too_many")

    monkeypatch.setattr(queue, "enqueue", refused)
    page = await get(site, ARNO, f"/servers/{A}/kvk")
    assert (page["error"], page["refreshing"], page["data"]["wins"]) == ("busy", False, 3)

    async def down(*args, **kwargs):
        raise RedisError("connection refused")

    monkeypatch.setattr(queue, "enqueue", down)
    page = await get(site, ARNO, f"/servers/{A}/kvk")
    assert (page["error"], page["refreshing"], page["data"]["wins"]) == ("queue_down", False, 3)
    assert await game_jobs(site) == []


@pytest.mark.asyncio
async def test_a_ranking_and_a_comparison_are_checked_here_first(site):  # noqa: F811
    # A copy of all kingdoms' ranking may still be there: an old link shows the server's kingdom.
    await save_copy(site, "leaderboard:1:all", {"board": 1, "kingdom": None, "entries": []})
    page = await get(site, BRUNO, f"/servers/{B}/leaderboard", board=1, scope="all")
    assert page["data"] is None
    assert page["kingdom"] == 795 and page["refreshing"] is True
    await get(site, BRUNO, f"/servers/{B}/kvk/830")
    assert [payload for *_, payload in await game_jobs(site)] == [
        {"what": "leaderboard", "board": 1, "kingdom": 795},
        {"what": "kvk-compare", "kingdom": 795, "opponent": 830},
    ]
    for path, code in (
        (f"/servers/{B}/leaderboard?board=999", "invalid_board"),
        (f"/servers/{B}/leaderboard?board=2", "invalid_board"),
        (f"/servers/{B}/kvk/abc", "invalid_kingdom"),
        (f"/servers/{B}/kvk/0", "invalid_kingdom"),
        (f"/servers/{B}/kvk/\u00b2", "invalid_kingdom"),
        (f"/servers/{B}/kvk/795", "same_kingdom"),
    ):
        async with browser(site, BRUNO) as client:
            response = await client.get(f"/api{path}")
        assert (response.status_code, response.json()["code"]) == (422, code), path
    assert len(await game_jobs(site)) == 2


@pytest.mark.asyncio
async def test_the_rankings_of_events_come_with_the_rankings_to_choose_from(site):  # noqa: F811
    page = GameData.model_validate(await get(site, ARNO, f"/servers/{A}/event-boards"))
    assert (page.kingdom, page.data, page.refreshing) == (830, None, True)
    # A link to an event may be the first thing opened: its menu offers the other rankings as well.
    assert {option.type for option in page.boards} >= {1, 3, 19}
    assert await game_jobs(site) == [(GAME_REFRESH, ARNO, A, {"what": "event-boards", "kingdom": 830})]

    # A copy is good for three hours.
    await save_copy(site, "event-boards:795", {"kingdom": 795, "events": []}, age=timedelta(hours=2, minutes=50))
    page = await get(site, BRUNO, f"/servers/{B}/event-boards")
    assert (page["data"], page["refreshing"], page["error"]) == ({"kingdom": 795, "events": []}, False, None)
    assert len(await game_jobs(site)) == 1


@pytest.mark.asyncio
async def test_game_pages_are_for_the_servers_people_only(site):  # noqa: F811
    for who in (OUTSIDER, BRUNO, BELA):
        async with browser(site, who) as client:
            for path in ("/calendar", "/kvk", "/kvk/795", "/leaderboard", "/event-boards"):
                assert (await client.get(f"/api/servers/{A}{path}")).status_code == 404, (who, path)
    async with browser(site, None) as client:
        assert (await client.get(f"/api/servers/{A}/calendar")).status_code == 401
    assert await game_jobs(site) == []


@pytest.mark.asyncio
async def test_a_server_without_a_kingdom_has_no_game_data_to_ask_for(site):  # noqa: F811
    async with site.session() as session:
        await session.execute(delete(GuildConfiguration).where(GuildConfiguration.guild_id == B))
    for path in ("calendar", "leaderboard", "event-boards"):
        page = await get(site, BRUNO, f"/servers/{B}/{path}")
        assert (page["kingdom"], page["data"], page["refreshing"]) == (None, None, False), path
    assert await game_jobs(site) == []


# --- event pings ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_managers_see_the_event_pings_with_the_calendars_events_to_choose_from(site):  # noqa: F811
    async with browser(site, ARNO) as client:
        assert (await client.get(f"/api/servers/{A}/calendar-pings")).status_code == 403
    await save_copy(site, "calendar:830", calendar_copy(NOW + timedelta(hours=2)))
    page = CalendarPings.model_validate(await get(site, ALMA, f"/servers/{A}/calendar-pings"))
    assert (page.kingdom, page.enabled, page.events, page.lead_minutes, page.channel_id) == (830, False, [], 10, None)
    assert [choice.slot for choice in page.choices] == ["castle-battle"]  # packs are left out
    assert page.lead_choices == [5, 10, 15, 30, 60] and str(A_CHANNEL) in {channel.id for channel in page.channels}
    assert {role.id for role in page.roles} == {str(A_ROLE), "666000000000000002"}

    async with site.session() as session:
        session.add(
            CalendarPingSetting(guild_id=A, channel_id=A_CHANNEL, lead_minutes=30, role_id=A_ROLE,
                                role_names_json=json.dumps([str(A_ROLE)]), events_json='["castle-battle","bear-trap"]',
                                bear_traps_json='[{"trap": 2, "start": "2026-12-09T19:30:00+00:00"}]',
                                created_by_user_id=ALMA, updated_at=NOW)
        )
        session.add(
            ScheduledReminder(id=50, guild_id=A, channel_id=A_CHANNEL, reminder_time=NOW + timedelta(minutes=90),
                              role_names_json='["Stewards"]', message="⏰ Castle Battle starts at 14:00", is_active=True,
                              calendar_events='["castle-battle@x"]', expires_at=NOW + timedelta(hours=2))
        )
    page = await get(site, ALMA, f"/servers/{A}/calendar-pings")
    assert (page["enabled"], page["leadMinutes"], page["roleId"], page["pings"]) == (True, 30, str(A_ROLE), ["@Stewards"])
    assert page["nobody"] is False
    for targets, nobody, pings in (('["everyone"]', False, ["@everyone"]), ('["nobody"]', True, [])):
        async with site.session() as session:
            await session.execute(update(CalendarPingSetting).values(role_id=None, role_names_json=targets))
        other = await get(site, ALMA, f"/servers/{A}/calendar-pings")
        assert (other["roleId"], other["nobody"], other["pings"]) == (None, nobody, pings)
    # A Bear Trap with a time comes first; a chosen event the calendar does not show now stays
    # offered, by its id.
    assert [choice["slot"] for choice in page["choices"]] == ["bear-trap-2", "castle-battle", "bear-trap"]
    assert [(row["trap"], bool(row["value"])) for row in page["bearTraps"]] == [(1, False), (2, True)]
    assert [row["id"] for row in page["upcoming"]] == ["50"] and page["upcoming"][0]["fromCalendar"] is True
    # An older ping without stored details still names its events, for their pictures.
    assert page["upcoming"][0]["events"] == [{"art": "castle-battle", "title": "Castle Battle", "category": "SPECIAL"}]
    async with site.session() as session:
        await session.execute(
            update(ScheduledReminder).where(ScheduledReminder.id == 50).values(calendar_details=ping_details([BEAR], "UTC"))
        )
    page = await get(site, ALMA, f"/servers/{A}/calendar-pings")
    assert page["upcoming"][0]["events"] == [{"art": "bear-trap", "title": "Bear Trap 1", "category": "ALLIANCE"}]

BEAR = Occurrence.of(BearTrap(1, NOW + timedelta(hours=2)).event(NOW + timedelta(hours=2)))


@pytest.mark.asyncio
async def test_a_manager_saves_event_pings_through_the_bot_after_checks_here(site):  # noqa: F811
    async def put(who, body):
        return await send(site, who, "PUT", f"/servers/{A}/calendar-pings", body)

    good = {"channelId": str(A_CHANNEL), "leadMinutes": 15, "roleId": str(A_ROLE), "events": ["castle-battle"]}
    assert (await put(ARNO, good)).status_code == 403
    assert (await send(site, ALMA, "PUT", f"/servers/{B}/calendar-pings", good)).status_code == 404
    for change, code in (
        ({"leadMinutes": 7}, "invalid_lead"),
        ({"events": ["Not an id"]}, "invalid_events"),
        ({"channelId": str(B_CHANNEL)}, "unknown_channel"),
        ({"roleId": str(B_ROLE)}, "unknown_role"),
    ):
        response = await put(ALMA, {**good, **change})
        assert (response.status_code, response.json()["code"]) == (422, code), change
    too_many = await put(ALMA, {**good, "events": [f"event-{n}" for n in range(26)]})
    assert too_many.status_code == 422

    response = await put(ALMA, good)
    assert response.status_code == 202 and response.json()["kind"] == SAVE_CALENDAR_PINGS
    off = await put(ALMA, {**good, "roleId": None, "events": []})
    assert off.status_code == 202
    queued = [(kind, payload) for kind, _, _, payload in await jobs_of(site) if kind == SAVE_CALENDAR_PINGS]
    assert queued == [
        (SAVE_CALENDAR_PINGS, {"channelId": A_CHANNEL, "leadMinutes": 15, "roleId": A_ROLE, "nobody": False,
                               "events": ["castle-battle"], "bearTraps": None, "visitorName": queued[0][1]["visitorName"]}),
        (SAVE_CALENDAR_PINGS, {"channelId": A_CHANNEL, "leadMinutes": 15, "roleId": None, "events": [],
                               "bearTraps": None, "visitorName": queued[1][1]["visitorName"]}),
    ]
    assert (await put(OWNER, {**good, "roleId": None, "nobody": True})).status_code == 202
    *_, (_, silent) = [(kind, payload) for kind, _, _, payload in await jobs_of(site) if kind == SAVE_CALENDAR_PINGS]
    assert (silent["roleId"], silent["nobody"]) == (None, True)
    # Turning off posts nothing, so a channel that is gone does not stand in the way.
    assert (await put(ALMA, {**good, "channelId": "999", "events": []})).status_code == 202
    # The job's answer is for managers only, like the other manager jobs.
    job_id = response.json()["id"]
    async with browser(site, ARNO) as client:
        assert (await client.get(f"/api/servers/{A}/jobs/{job_id}")).status_code == 404


@pytest.mark.asyncio
async def test_bear_trap_times_are_checked_here_and_sent_to_the_bot_in_utc(site):  # noqa: F811
    good = {"channelId": str(A_CHANNEL), "leadMinutes": 15, "roleId": str(A_ROLE), "events": ["bear-trap-1"]}
    bad = await send(site, ALMA, "PUT", f"/servers/{A}/calendar-pings", {**good, "bearTraps": [{"trap": 1, "start": "25:00"}]})
    assert (bad.status_code, bad.json()["code"]) == (422, "invalid_bear_trap")
    third = await send(site, ALMA, "PUT", f"/servers/{A}/calendar-pings", {**good, "bearTraps": [{"trap": 3, "start": "10:00"}]})
    assert (third.status_code, third.json()["code"]) == (422, "invalid_bear_trap")
    opening = (NOW + timedelta(days=1)).strftime("%Y-%m-%d 19:30")
    bears = {**good, "bearTraps": [{"trap": 1, "start": opening}, {"trap": 2, "start": ""}]}
    assert (await send(site, ALMA, "PUT", f"/servers/{A}/calendar-pings", bears)).status_code == 202
    sent = [payload for kind, _, _, payload in await jobs_of(site) if kind == SAVE_CALENDAR_PINGS][-1]
    # An empty time leaves that trap unset.
    assert sent["bearTraps"] == [{"trap": 1, "start": opening.replace(" ", "T") + ":00+00:00"}]


@pytest.mark.asyncio
async def test_a_calendar_ping_is_listed_and_cancelled_but_changed_only_under_event_pings(site):  # noqa: F811
    async with site.session() as session:
        session.add(
            ScheduledReminder(id=60, guild_id=A, channel_id=A_CHANNEL, reminder_time=NOW + timedelta(hours=1),
                              role_names_json='["everyone"]', message="⏰ Castle Battle", is_active=True,
                              calendar_events='["castle-battle@x"]', expires_at=NOW + timedelta(hours=2))
        )
    listed = await get(site, ALMA, f"/servers/{A}/reminders")
    assert {row["id"]: row["fromCalendar"] for row in listed["reminders"]}["60"] is True
    edit = await send(site, ALMA, "PATCH", f"/servers/{A}/reminders/60", {"message": "Changed", "when": None})
    assert (edit.status_code, edit.json()["code"]) == (409, "calendar_ping")
    assert (await send(site, ALMA, "POST", f"/servers/{A}/reminders/60/cancel")).status_code == 202
    assert SAVE_REMINDER not in [kind for kind, *_ in await jobs_of(site)]


@pytest.mark.asyncio
async def test_a_fresh_copy_is_kept_in_memory_and_an_old_one_is_read_again(site):  # noqa: F811
    await save_copy(site, "calendar:830", calendar_copy(NOW + timedelta(hours=2)), age=timedelta(minutes=2))
    await save_copy(site, "kvk:830", {"wins": 3, "history": []}, age=timedelta(hours=2))
    async with browser(site, ARNO) as client:  # one process of the site

        async def page(path):
            answer = await client.get(f"/api/servers/{A}{path}")
            assert answer.status_code == 200, answer.text
            return answer.json()

        assert (await page("/calendar"))["data"] is not None
        async with site.session() as session:
            await session.execute(delete(GameDataSnapshot).where(GameDataSnapshot.key == "calendar:830"))
        # A moment later: the same copy, without a read of it.
        assert (await page("/calendar"))["data"]["kingdom"] == 830

        # An old copy is not kept: the page asks again until the bot has saved a new one.
        assert (await page("/kvk"))["refreshing"] is True
        async with site.session() as session:
            await session.execute(
                update(GameDataSnapshot)
                .where(GameDataSnapshot.key == "kvk:830")
                .values(payload=json.dumps({"wins": 4, "history": []}), fetched_at=NOW)
            )
        fresh = await page("/kvk")
        assert fresh["data"]["wins"] == 4 and fresh["refreshing"] is False


@pytest.mark.asyncio
async def test_a_large_answer_is_compressed(site):  # noqa: F811
    history = [{"season": season, "opponent": 800 + season, "result": "win"} for season in range(60)]
    await save_copy(site, "kvk:830", {"wins": 60, "history": history}, age=timedelta(minutes=1))
    async with browser(site, ARNO) as client:
        answer = await client.get(f"/api/servers/{A}/kvk", headers={"Accept-Encoding": "gzip"})
    assert answer.headers["content-encoding"] == "gzip"
    assert answer.json()["data"]["wins"] == 60


# --- a player over time --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_players_history_is_for_the_people_of_the_server_that_has_the_account(site):  # noqa: F811
    async with site.session() as session:
        session.add_all([player("1001", "Arno Main", ARNO, A), player("1002", "Bruno Main", BRUNO, B), player("1003", "Free", ARNO, None)])
    asked = {"what": "player-history", "player": "1001"}

    page = GameData.model_validate(await get(site, ADA, f"/servers/{A}/players/1001/history"))
    assert (page.data, page.refreshing, page.error) == (None, True, None)
    assert await game_jobs(site) == [(GAME_REFRESH, ADA, A, asked)]

    # Another server's account, one of no server (the visitor's own even), and one nobody added.
    for player_id in ("1002", "1003", "125276803", "a1", "1001:2"):
        async with browser(site, ARNO) as client:
            answer = await client.get(f"/api/servers/{A}/players/{player_id}/history")
        assert answer.status_code == 404, player_id
    for who in (OUTSIDER, BRUNO):
        async with browser(site, who) as client:
            assert (await client.get(f"/api/servers/{A}/players/1001/history")).status_code == 404
    assert [payload for *_, payload in await game_jobs(site)] == [asked]


@pytest.mark.asyncio
async def test_a_players_history_needs_no_kingdom_and_nothing_stored_is_no_404(site):  # noqa: F811
    async with site.session() as session:
        session.add_all([player("1002", "Bruno Main", BRUNO, B), player("1004", "Bela Main", BELA, B)])
        await session.execute(delete(GuildConfiguration).where(GuildConfiguration.guild_id == B))
    await save_copy(site, "player-history:1002", {"readings": []}, age=timedelta(hours=23))
    await save_copy(site, "player-history:1004", None, error="empty")
    page = await get(site, BRUNO, f"/servers/{B}/players/1002/history")
    assert (page["kingdom"], page["data"], page["refreshing"]) == (None, {"readings": []}, False)
    page = await get(site, BRUNO, f"/servers/{B}/players/1004/history")
    assert (page["data"], page["refreshing"], page["error"]) == (None, False, "empty")
    assert await game_jobs(site) == []
