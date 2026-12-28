"""The next or running kingdom transfer beside kingshot.net's line about it: which event is asked for, whose
group a kingdom is in, and what is said when the API is slow, down or means another date."""

import asyncio
from datetime import datetime, timedelta, UTC

import pytest

from services.kingshot_calendar_service import CalendarStatus
from services.transfer_service import NextTransfer, TransferService

NOW = datetime(2026, 12, 23, 20, tzinfo=UTC)
STARTS = datetime(2027, 1, 3, tzinfo=UTC)

# As the live API lists them on 2026-12-23: the last one is active, the coming ones are marked.
EVENTS = [
    {"event_number": 8, "event_date": "2026-09-13", "is_announced": False, "active": False, "group_count": 11},
    {"event_number": 9, "event_date": "2026-11-08", "is_announced": True, "active": True, "group_count": 10},
    {"event_number": 11, "event_date": "2027-02-28", "is_announced": False, "active": False, "upcoming": True},
    {"event_number": 10, "event_date": "2027-01-03", "is_announced": True, "active": False, "upcoming": True},
]


def group(number, first, last, ordinary=None, *, predicted=True, **more):
    """A group of the list; the counts of moved players are the same number three times, as live."""
    raw = {
        "group": number, "min_kingdom": first, "max_kingdom": last, "leading": 0,
        "transfers_in": 11286, "transfers_out": 11286, "transfers_internal": 11286, **more,
    }
    if ordinary is not None:
        raw["power_cap"] = {"ordinary": ordinary, "leading": 270_000_000, "tier": "AdvTGResearch"}
        if predicted:
            raw["power_cap"]["predicted"] = True
    return raw


LAST = {
    "event": 9, "event_date": "2026-11-08", "announced": True, "snapshot": True, "events": EVENTS,
    "groups": [group(3, 588, 927, 520_000_000, predicted=False)],
}
NEXT = {
    "event": 10, "event_date": "2027-01-03", "announced": True, "events": EVENTS,
    "window": {"from": "2027-01-03", "not_started": True},
    "groups": [
        group(2, 236, 758, 715_000_000),
        group(3, 759, 927, 585_000_000),
        group(12, 2429, 99999, open_ended=True),
    ],
}
PLACES = {
    "event": 10, "group": {"group": 3, "kingdoms": 5},
    "kingdoms": [
        {"kid": 855, "transfer_top100": 9, "transfer_group_rank": 1, "leading": None, "lead_forecast": {"rank": 1, "chance": 0.95}},
        {"kid": 830, "transfer_top100": 133_188_810, "transfer_rank100": 589, "transfer_group_rank": 2, "leading": None},
        {"kid": 831, "transfer_top100": 1, "transfer_group_rank": 3, "leading": None},
        {"kid": 919, "transfer_top100": 0, "transfer_group_rank": 0, "leading": None, "lead_forecast": {"rank": 9, "chance": 0.21}},
    ],
}


def ok(data):
    return {"success": True, "status_code": 200, "data": data}


def failed(code="GATEWAY_ERROR", status=502):
    return {"success": False, "status_code": status, "error_code": code, "error_message": "no"}


class Api:
    """The two addresses of the client. An answer may be an exception to raise."""

    def __init__(self, *, last=None, coming=None, places=None):
        self.answers = {None: last or ok(LAST), 10: coming or ok(NEXT)}
        self.places = places or ok(PLACES)
        self.asked = []
        self.gate = None  # an event the reads of places wait for

    async def get_transfer_groups(self, *, event=None):
        self.asked.append(("groups", event))
        await asyncio.sleep(0)
        return self._say(self.answers[event])

    async def get_transfer_group(self, group, *, event=None):
        self.asked.append(("group", group, event))
        if self.gate is not None:
            await self.gate.wait()
        return self._say(self.places)

    @staticmethod
    def _say(answer):
        if isinstance(answer, Exception):
            raise answer
        return answer


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def countdown(target=STARTS, phase="countdown"):
    return CalendarStatus(kind="transfer", phase=phase, phase_name="Next Transfer", number=10, target=target)


def service(api):
    clock = Clock()
    return TransferService(api, clock=clock), clock


@pytest.mark.asyncio
async def test_the_coming_transfer_is_asked_for_by_number_and_the_kingdoms_group_is_found_in_it():
    api = Api()
    transfers, _ = service(api)

    # In the last transfer the kingdom was in the group 588 to 927, with a limit of 520M.
    assert await transfers.beside(830, countdown()) == NextTransfer(
        first_kingdom=759, last_kingdom=927, kingdoms_expected=False,
        power_limit=585_000_000, power_limit_expected=True, place=2, places=3, leading_chance=None,
    )
    assert api.asked == [("groups", None), ("groups", 10), ("group", 3, 10)]


@pytest.mark.asyncio
async def test_a_leading_chance_and_a_missing_place_are_said_only_where_the_source_has_them():
    transfers, _ = service(Api())

    first = await transfers.beside(855, countdown())
    assert (first.place, first.places, first.leading_chance) == (1, 3, 0.95)
    # A place of 0 is "no reading", not a place; the forecast stands on its own.
    unread = await transfers.beside(919, countdown())
    assert (unread.place, unread.places, unread.leading_chance) == (None, None, 0.21)
    # A kingdom of the range that the rows do not name still has its group.
    unlisted = await transfers.beside(900, countdown())
    assert (unlisted.first_kingdom, unlisted.place, unlisted.leading_chance) == (759, None, None)


@pytest.mark.asyncio
async def test_the_newest_group_is_open_ended_and_has_no_power_limit():
    transfers, _ = service(Api())

    newest = await transfers.beside(2500, countdown())

    assert (newest.first_kingdom, newest.last_kingdom) == (2429, None)
    assert newest.power_limit is None and newest.power_limit_expected is False


@pytest.mark.asyncio
async def test_groups_the_game_has_not_published_and_limits_it_has_are_told_apart():
    groups = [group(3, 759, 927, 585_000_000, predicted=False)]
    transfers, _ = service(Api(coming=ok({**NEXT, "announced": False, "predicted": True, "groups": groups})))

    found = await transfers.beside(830, countdown())

    assert found.kingdoms_expected is True and found.power_limit_expected is False


@pytest.mark.asyncio
async def test_without_marks_the_date_decides_which_transfer_comes_next():
    # The documented list has only numbers and dates.
    events = [{"event_number": entry["event_number"], "event_date": entry["event_date"]} for entry in EVENTS]
    api = Api(last=ok({**LAST, "events": events}))
    transfers, _ = service(api)

    assert (await transfers.beside(830, countdown())).first_kingdom == 759
    assert api.asked[1] == ("groups", 10)


@pytest.mark.asyncio
async def test_an_answer_that_is_already_about_the_coming_transfer_is_not_asked_for_twice():
    api = Api(last=ok(NEXT))
    transfers, _ = service(api)

    assert (await transfers.beside(830, countdown())).first_kingdom == 759
    assert api.asked == [("groups", None), ("group", 3, 10)]


@pytest.mark.asyncio
async def test_dates_more_than_a_day_apart_leave_only_the_countdown():
    api = Api()
    transfers, _ = service(api)

    assert await transfers.beside(830, countdown(STARTS + timedelta(days=1))) is not None
    assert await transfers.beside(830, countdown(STARTS - timedelta(hours=20))) is not None
    assert await transfers.beside(830, countdown(STARTS + timedelta(days=1, minutes=1))) is None
    assert await transfers.beside(830, countdown(STARTS - timedelta(days=7))) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [None, countdown(None)])
async def test_nothing_is_asked_when_there_is_no_countdown_to_a_transfer(status):
    api = Api()
    transfers, _ = service(api)

    assert await transfers.beside(830, status) is None
    assert api.asked == []


@pytest.mark.asyncio
async def test_while_a_transfer_runs_its_own_group_is_shown_and_not_the_next_ones():
    """The day it opens is when people need the numbers most."""
    api = Api(last=ok(NEXT | {"events": EVENTS}))
    transfers, clock = service(api)
    clock.now = STARTS + timedelta(days=2)

    # The time in the status is the end of the phase, days away from the start.
    shown = await transfers.beside(830, countdown(clock.now + timedelta(days=4), phase="invitational"))
    assert (shown.first_kingdom, shown.last_kingdom, shown.place) == (759, 927, 2)
    assert (await transfers.beside(830, countdown(None, phase="open"))).place == 2
    assert api.asked == [("groups", None), ("group", 3, 10)]


@pytest.mark.asyncio
async def test_a_running_transfer_the_api_does_not_know_is_not_replaced_by_an_old_one():
    # kingshot.net says a phase runs, but the last transfer of the API began six weeks ago.
    transfers, _ = service(Api())
    assert await transfers.beside(830, countdown(NOW + timedelta(days=2), phase="invitational")) is None


@pytest.mark.asyncio
async def test_the_transfer_before_is_not_shown_as_the_running_one_when_the_api_fails():
    api = Api(last=ok(NEXT | {"events": EVENTS}))
    transfers, clock = service(api)
    clock.now = STARTS + timedelta(days=2)
    assert await transfers.beside(830, countdown(None, phase="open")) is not None

    # Eight weeks later the next one has begun: its groups are cut anew.
    clock.now = STARTS + timedelta(days=56, hours=3)
    api.answers[None] = api.answers[10] = failed()
    assert await transfers.beside(830, countdown(None, phase="open")) is None


@pytest.mark.asyncio
async def test_a_transfer_that_opens_before_the_apis_day_is_shown_and_an_unknown_one_asked_for_again():
    api = Api(last=ok(NEXT | {"events": EVENTS}))
    transfers, clock = service(api)
    clock.now = STARTS - timedelta(hours=1)
    assert (await transfers.beside(830, countdown(None, phase="open"))).first_kingdom == 759

    api = Api()
    transfers, clock = service(api)
    clock.now = STARTS - timedelta(days=3)
    assert await transfers.beside(830, countdown(None, phase="open")) is None
    # The API names it some minutes later: "none" is not kept for hours.
    api.answers[None] = ok(NEXT | {"events": EVENTS})
    clock.now = STARTS - timedelta(days=3) + timedelta(minutes=11)
    asked = len(api.asked)
    await transfers.beside(830, countdown(None, phase="open"))
    assert len(api.asked) > asked


@pytest.mark.asyncio
async def test_the_group_alone_is_read_without_waiting_for_the_places():
    api = Api()
    api.gate = asyncio.Event()  # the places would not come in time
    transfers, _ = service(api)

    assert await transfers.beside(830, countdown(), places=False, wait=0.5) == NextTransfer(
        759, 927, power_limit=585_000_000, power_limit_expected=True
    )
    assert api.asked == [("groups", None), ("groups", 10)]


@pytest.mark.asyncio
async def test_one_read_serves_every_kingdom_for_hours():
    api = Api()
    transfers, clock = service(api)

    await asyncio.gather(*(transfers.beside(kingdom, countdown()) for kingdom in (830, 855, 830)))
    await transfers.beside(300, countdown())
    assert api.asked == [("groups", None), ("groups", 10), ("group", 3, 10), ("group", 2, 10)]

    # The limits are asked for again after half a day, the places after a day.
    clock.now += timedelta(hours=12)
    await transfers.beside(830, countdown())
    assert api.asked[4:] == [("groups", None), ("groups", 10)]
    clock.now += timedelta(hours=12)
    await transfers.beside(830, countdown())
    assert api.asked[6:] == [("groups", None), ("groups", 10), ("group", 3, 10)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        failed(),
        failed("NOT_FOUND", 404),
        RuntimeError("broken"),
        ok("not an object"),
        ok({"event": 9}),
        ok({**LAST, "events": [None, {"event_number": 10, "event_date": "soon", "upcoming": True}]}),
        ok({**LAST, "events": EVENTS[:2]}),
    ],
)
async def test_an_unreadable_list_leaves_only_the_countdown(answer):
    transfers, _ = service(Api(last=answer))

    assert await transfers.beside(830, countdown()) is None


@pytest.mark.asyncio
async def test_an_answer_about_another_transfer_is_not_shown_as_the_coming_one():
    transfers, _ = service(Api(coming=ok(LAST)))
    assert await transfers.beside(830, countdown()) is None

    transfers, _ = service(Api(places=ok({**PLACES, "event": 9})))
    found = await transfers.beside(830, countdown())
    assert found.first_kingdom == 759 and found.place is None


@pytest.mark.asyncio
async def test_a_failure_is_asked_again_after_some_minutes_and_not_before():
    api = Api(places=failed("PREMIUM_REQUIRED", 402))
    transfers, clock = service(api)

    # The group and the limit are shown without the place.
    found = await transfers.beside(830, countdown())
    assert (found.power_limit, found.place) == (585_000_000, None)
    api.places = ok(PLACES)
    assert (await transfers.beside(830, countdown())).place is None
    assert len(api.asked) == 3

    clock.now += timedelta(minutes=10)
    assert (await transfers.beside(830, countdown())).place == 2
    assert len(api.asked) == 4


@pytest.mark.asyncio
async def test_the_last_answer_stays_when_a_new_one_cannot_be_read():
    api = Api()
    transfers, clock = service(api)
    before = await transfers.beside(830, countdown())

    clock.now += timedelta(hours=25)
    api.answers[None] = api.places = failed()

    assert await transfers.beside(830, countdown()) == before


@pytest.mark.asyncio
async def test_a_slow_read_is_not_waited_for_and_is_there_the_next_time():
    api = Api()
    api.gate = asyncio.Event()
    transfers, _ = service(api)

    # What was read in time is shown: the group without the place.
    early = await transfers.beside(830, countdown(), wait=0.05)
    assert early.first_kingdom == 759 and early.place is None

    waiting = asyncio.create_task(transfers.beside(830, countdown()))
    await asyncio.sleep(0)
    api.gate.set()
    assert (await waiting).place == 2
    assert api.asked.count(("group", 3, 10)) == 1
