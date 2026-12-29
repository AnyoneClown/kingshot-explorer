"""What a calendar ping posts: a notification line, a line that counts down in the reader's own
time and the events' picture; without Attach Files the same ping goes out once, as text. The post
goes away when its events are over."""

import asyncio
import io
from dataclasses import replace
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock

import discord
import pytest
from PIL import Image

from handlers.calendar_ping_post import IMAGE_NAME, build_post, notification_line, parse_details
from handlers.event_handler import EventHandler
from services.calendar_ping_service import BearTrap, Occurrence, ping_details, post_removal_time
from services.event_scheduler_service import EventSchedulerService, ScheduledEvent
from services.ping_card_renderer import short_duration, starts_in
from tests.test_calendar_ping_service import CHANNEL, GUILD, NOON, World, utc

START = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
NOW = START - timedelta(minutes=10)
CASTLE = Occurrence("castle-battle", "Castle Battle", START, category="WAR", end=START + timedelta(hours=6))
SHOWDOWN = Occurrence("swordland-showdown", "Swordland Showdown", START, estimated=True, category="ALLIANCE",
                      end=START + timedelta(hours=1))
BEAR = Occurrence.of(BearTrap(2, START).event(START))


def test_details_are_read_back_and_bad_ones_are_ignored():
    details = parse_details(ping_details([CASTLE, BEAR], "Europe/Kyiv"))
    assert details.time_zone == "Europe/Kyiv" and details.start == START
    assert [(item.title, item.art, item.end) for item in details.items] == [
        ("Castle Battle", "castle-battle", START + timedelta(hours=6)),
        ("Bear Trap 2", "bear-trap", START + timedelta(minutes=30)),
    ]
    for broken in (None, "", "not json", "[]", '{"events": [{"title": "no start"}]}'):
        assert parse_details(broken) is None


def test_the_notification_names_the_events_and_how_soon():
    one = parse_details(ping_details([CASTLE], "UTC"))
    assert notification_line(one, NOW) == "**Castle Battle** starts in 10 min"
    bear = parse_details(ping_details([BEAR], "UTC"))
    assert notification_line(bear, NOW).startswith("**Bear Trap 2** starts")
    many = parse_details(ping_details([CASTLE, SHOWDOWN, BEAR, CASTLE], "UTC"))
    assert notification_line(many, START) == (
        "**Castle Battle**, **Swordland Showdown**, **Bear Trap 2** and 1 more start now"
    )
    # The same in the language of the server's posts.
    assert notification_line(one, NOW, "uk") == "**Castle Battle** почнеться за 10 хв"
    assert notification_line(one, START - timedelta(minutes=65), "uk") == "**Castle Battle** почнеться за 1 год 5 хв"
    assert notification_line(one, START, "uk") == "**Castle Battle** починається зараз"
    assert notification_line(many, NOW, "uk") == (
        "**Castle Battle**, **Swordland Showdown**, **Bear Trap 2** і ще 1 почнуться за 10 хв"
    )
    assert starts_in(START + timedelta(minutes=65), START) == "in 1h 05m"
    assert [short_duration(timedelta(minutes=m)) for m in (30, 60, 90, 1440, 2160)] == ["30m", "1h", "1h 30m", "1d", "1d 12h"]


STAMP = int(START.timestamp())


@pytest.mark.asyncio
async def test_one_event_is_a_line_for_the_phone_a_line_with_the_time_and_a_picture():
    details = parse_details(ping_details([CASTLE], "Europe/Kyiv"))
    end = int((START + timedelta(hours=6)).timestamp())
    post = await build_post(details, "@everyone", NOW)
    assert post.content.splitlines() == [
        "@everyone", "**Castle Battle** starts in 10 min", f"<t:{STAMP}:t> to <t:{end}:t> your time (<t:{STAMP}:R>)",
    ]
    with Image.open(io.BytesIO(post.image)) as picture:
        assert picture.width > 900
    # A screen reader reads the line, not its formatting.
    assert post.file().filename == IMAGE_NAME and post.file().description == "Castle Battle starts in 10 min"
    # Without the picture the text has what only the picture says.
    assert post.plain_content == post.content + "\n12:00 UTC in the game"

    ukrainian = await build_post(details, "@everyone", NOW, "uk")
    assert ukrainian.content.splitlines()[1:] == [
        "**Castle Battle** почнеться за 10 хв", f"з <t:{STAMP}:t> до <t:{end}:t> за вашим часом (<t:{STAMP}:R>)",
    ]
    assert ukrainian.plain_content.endswith("\n12:00 UTC у грі")
    # The picture is the same: the cards are in English.
    assert ukrainian.image == post.image and ukrainian.alt == "Castle Battle почнеться за 10 хв"


@pytest.mark.asyncio
async def test_an_open_hour_an_estimated_date_and_a_long_run_are_said():
    async def lines(*items, locale=None):
        return (await build_post(parse_details(ping_details(items, "UTC")), "", NOW, locale)).content.splitlines()

    assert (await lines(SHOWDOWN))[-1] == "The game has not confirmed this date."
    assert (await lines(SHOWDOWN, locale="uk"))[-1] == "Гра ще не підтвердила цієї дати."
    # Of several, the reader has to know which.
    assert (await lines(CASTLE, SHOWDOWN))[-1] == "The game has not confirmed the date of **Swordland Showdown**."
    # An event of several days ends on another date.
    end = START + timedelta(days=3)
    assert f"to <t:{int(end.timestamp())}:f> your time" in (await lines(replace(CASTLE, end=end)))[1]
    # Without an end there is only the start.
    assert (await lines(replace(CASTLE, end=None)))[1] == f"<t:{STAMP}:t> your time (<t:{STAMP}:R>)"


@pytest.mark.asyncio
async def test_an_event_whose_hour_is_not_announced_has_a_date_and_no_countdown():
    day = datetime(2027, 1, 2, tzinfo=UTC)
    castle = replace(CASTLE, start=day, end=day + timedelta(days=1), day_precision=True)

    async def post(*items, locale=None):
        return await build_post(
            parse_details(ping_details(items, "UTC")), "@everyone", day - timedelta(minutes=10), locale
        )

    # The picture says that the hour is not announced; only without it the text does.
    one = await post(castle)
    assert one.content == "@everyone\n**Castle Battle** is on Jan 2" and one.alt == "Castle Battle is on Jan 2"
    assert one.plain_content == one.content + "\nThe hour is not announced yet."
    ukrainian = await post(castle, locale="uk")
    assert ukrainian.content == "@everyone\n**Castle Battle** відбудеться 2 січня"
    assert ukrainian.plain_content == ukrainian.content + "\nГодину ще не оголошено."
    two = [castle, replace(castle, title="Sanctuary Battle")]
    assert "**Castle Battle** and **Sanctuary Battle** are on Jan 2" in (await post(*two)).content
    assert "**Castle Battle** і **Sanctuary Battle** відбудуться 2 січня" in (await post(*two, locale="uk")).content
    # Beside an event that does start at the reset only that one counts down.
    rally = replace(castle, title="Hero Rally", day_precision=False)
    mixed = await post(rally, castle)
    assert mixed.content.splitlines()[1] == "**Hero Rally** starts in 10 min. **Castle Battle** is on Jan 2"
    # Without the picture the game time in the text is not taken for that of both.
    assert mixed.plain_content.splitlines()[-1] == "- **Castle Battle**, the hour is not announced yet"
    assert (await post(rally, castle, locale="uk")).plain_content.endswith("- **Castle Battle**, годину ще не оголошено")


@pytest.mark.asyncio
async def test_the_end_of_an_event_that_runs_to_a_reset_is_said_once():
    """The picture says "until Thu 31"; on a reader's clock that end is already 1 January."""
    start, end = datetime(2026, 12, 29, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)
    days = replace(CASTLE, start=start, end=end)
    starts, ends = int(start.timestamp()), int(end.timestamp())
    for locale, alone, both in (
        (None, f"<t:{starts}:t> your time", f"<t:{starts}:t> to <t:{ends}:f> your time"),
        ("uk", f"<t:{starts}:t> за вашим часом", f"з <t:{starts}:t> до <t:{ends}:f> за вашим часом"),
    ):
        post = await build_post(
            parse_details(ping_details([days], "UTC")), "", start - timedelta(minutes=10), locale
        )
        assert post.content.splitlines()[1] == f"{alone} (<t:{starts}:R>)"
        # Without the picture nothing else would have the end.
        assert post.plain_content.splitlines()[1] == f"{both} (<t:{starts}:R>)"


FESTIVAL = replace(CASTLE, slot="winter-snowball", title="Winter Snowball Festival", category="SPECIAL")


def _art():
    image = io.BytesIO()
    Image.new("RGBA", (70, 70), (255, 0, 0, 255)).save(image, "PNG")
    return image.getvalue()


def _tile(post):
    """The middle of the only event's tile."""
    with Image.open(io.BytesIO(post.image)) as picture:
        return picture.convert("RGB").getpixel((80, 175))


@pytest.mark.asyncio
async def test_artwork_the_bot_does_not_have_is_downloaded_for_the_picture():
    asked = []

    async def load(keys):
        asked.append(list(keys))
        return {"winter-snowball": _art()}

    details = parse_details(ping_details([FESTIVAL], "UTC"))
    letter = await build_post(details, "", NOW)
    assert _tile(await build_post(details, "", NOW, load_artwork=load)) == (255, 0, 0) != _tile(letter)
    # What is bundled or drawn is not asked for.
    await build_post(parse_details(ping_details([CASTLE, BEAR, FESTIVAL, FESTIVAL], "UTC")), "", NOW, load_artwork=load)
    await build_post(parse_details(ping_details([CASTLE], "UTC")), "", NOW, load_artwork=load)
    assert asked == [["winter-snowball"], ["winter-snowball"]]


@pytest.mark.asyncio
async def test_artwork_that_is_slow_or_broken_never_costs_or_delays_the_ping(monkeypatch):
    monkeypatch.setattr("handlers.calendar_ping_post.ARTWORK_WAIT_SECONDS", 0.01)
    details = parse_details(ping_details([FESTIVAL], "UTC"))
    letter = await build_post(details, "", NOW)
    brought = asyncio.Event()

    async def slow(keys):
        await asyncio.sleep(0.05)
        brought.set()
        return {"winter-snowball": _art()}

    async def broken(keys):
        raise OSError("no network")

    async def not_a_picture(keys):
        return {"winter-snowball": b"<html>"}

    for load in (slow, broken, not_a_picture):
        assert (await build_post(details, "", NOW, load_artwork=load)).image == letter.image
    # The slow download goes on: the service remembers it for the next ping.
    async with asyncio.timeout(5):
        await brought.wait()


@pytest.mark.asyncio
async def test_the_scheduler_posts_a_ping_with_downloaded_artwork():
    channel = Channel()
    handler = _handler(channel)
    handler._load_artwork = AsyncMock(return_value={"winter-snowball": _art()})
    assert (await handler._attempt_send(_ping(ping_details([FESTIVAL], "UTC")))).delivered
    handler._load_artwork.assert_awaited_once_with(["winter-snowball"])


@pytest.mark.asyncio
async def test_events_that_start_together_share_a_picture_and_are_listed_without_it():
    details = parse_details(ping_details([CASTLE, SHOWDOWN], "Europe/Kyiv"))
    post = await build_post(details, "<@&5>", NOW)
    # The picture has the names, the ends and the game time.
    assert post.content.splitlines()[:3] == [
        "<@&5>", "**Castle Battle** and **Swordland Showdown** start in 10 min", f"<t:{STAMP}:t> your time (<t:{STAMP}:R>)",
    ]
    assert "- " not in post.content
    with Image.open(io.BytesIO(post.image)) as picture:
        assert picture.width > 900 and picture.height > 200
    castle, showdown = (int((START + timedelta(hours=hours)).timestamp()) for hours in (6, 1))
    assert post.plain_content.splitlines()[-3:] == [
        "12:00 UTC in the game", f"- **Castle Battle**, until <t:{castle}:t>", f"- **Swordland Showdown**, until <t:{showdown}:t>",
    ]
    ukrainian = await build_post(details, "", NOW, "uk")
    assert ukrainian.plain_content.splitlines()[-1] == f"- **Swordland Showdown**, до <t:{showdown}:t>"


@pytest.mark.asyncio
async def test_a_ping_for_many_events_without_a_picture_fits_a_message():
    many = [replace(CASTLE, slot=f"event-{number}", title=f"{number} " + "Kingdom of Power " * 7) for number in range(25)]
    post = await build_post(parse_details(ping_details(many, "UTC")), "@everyone", NOW)
    assert len(post.content) <= 2000 and len(post.plain_content) <= 2000
    assert post.plain_content.splitlines()[-1].startswith("and ") and post.plain_content.endswith(" more")


@pytest.mark.asyncio
async def test_a_picture_that_cannot_be_drawn_never_costs_the_ping(monkeypatch):
    def broken(*args):
        raise OSError("no font")

    monkeypatch.setattr("handlers.calendar_ping_post.render_ping_card", broken)
    post = await build_post(parse_details(ping_details([CASTLE], "UTC")), "@everyone", NOW)
    assert post.file() is None and "12:00 UTC in the game" in post.content


@pytest.mark.parametrize(
    ("events", "hours"),
    [
        ([SHOWDOWN], 1), ([CASTLE, SHOWDOWN], 6),
        # Longer than a day, or without a known end: a day after the start.
        ([replace(CASTLE, end=START + timedelta(days=3))], 24), ([replace(CASTLE, end=None), SHOWDOWN], 24),
    ],
)
def test_a_post_goes_away_when_the_last_of_its_events_is_over(events, hours):
    assert post_removal_time(ping_details(events, "UTC"), START) == START + timedelta(hours=hours)


def test_a_post_without_details_goes_away_after_a_day():
    assert post_removal_time(None, START) == START + timedelta(days=1)


class Channel:
    def __init__(self, failures=(), channel_id=1):
        self.id, self.guild, self.sent, self.failures = channel_id, None, [], list(failures)
        # The posts still in the channel, and what Discord answers to a deletion.
        self.posts, self.deletions = [], []

    async def send(self, content, **kwargs):
        if self.failures:
            raise self.failures.pop(0)
        self.sent.append((content, kwargs))
        self.posts.append(1000 + len(self.sent))
        return SimpleNamespace(id=self.posts[-1])

    def get_partial_message(self, message_id):
        async def delete():
            if self.deletions:
                raise self.deletions.pop(0)
            self.posts.remove(message_id)

        return SimpleNamespace(delete=delete)


def _refusal(kind, status):
    return kind(SimpleNamespace(status=status, reason="Refused"), "Refused")


def _forbidden():
    return _refusal(discord.Forbidden, 403)


def _handler(channel, service=None, languages=None):
    bot = SimpleNamespace(get_channel=lambda channel_id: channel, fetch_channel=AsyncMock())
    settings = SimpleNamespace(get_settings=AsyncMock(return_value=SimpleNamespace(translation_languages=languages)))
    return EventHandler(service or EventSchedulerService(), bot, {7}, guild_configuration_service=settings)


def _ping(details):
    return ScheduledEvent(id=1, event_time=NOW, role_names=["everyone"], message="⏰ Castle Battle starts at 12:00",
                          channel_id=1, guild_id=10, expires_at=START, from_calendar=True, calendar_details=details)


@pytest.mark.asyncio
async def test_a_calendar_ping_is_posted_with_its_picture_and_once_without_it_when_files_are_refused():
    channel = Channel()
    outcome = await _handler(channel)._attempt_send(_ping(ping_details([CASTLE], "UTC")))
    assert outcome.delivered and outcome.error is None
    [(content, sent)] = channel.sent
    assert content.startswith("@everyone\n**Castle Battle** starts")
    assert sent["file"].filename == IMAGE_NAME and "embed" not in sent
    assert sent["allowed_mentions"].everyone is True

    refused = Channel(failures=[_forbidden()])
    outcome = await _handler(refused)._attempt_send(_ping(ping_details([CASTLE], "UTC")))
    assert outcome.delivered and "without the picture" in outcome.error
    [(content, sent)] = refused.sent
    assert "file" not in sent and "Castle Battle" in content and "12:00 UTC in the game" in content

    # No Send Messages either: nothing is posted, and it is not retried.
    closed = Channel(failures=[_forbidden(), _forbidden()])
    outcome = await _handler(closed)._attempt_send(_ping(ping_details([CASTLE], "UTC")))
    assert not outcome.delivered and not outcome.retry and closed.sent == []


@pytest.mark.asyncio
async def test_a_ping_written_before_details_existed_is_posted_as_text():
    channel = Channel()
    outcome = await _handler(channel)._attempt_send(_ping(None))
    assert outcome.delivered
    assert channel.sent == [("@everyone\n⏰ Castle Battle starts at 12:00", ANY)]


@pytest.mark.asyncio
async def test_a_ping_is_posted_in_the_language_of_the_servers_posts():
    channel = Channel()
    await _handler(channel, languages="uk")._attempt_send(_ping(ping_details([CASTLE], "UTC")))
    assert "**Castle Battle** поч" in channel.sent[0][0] and "за вашим часом" in channel.sent[0][0]
    # A database that does not answer costs the language, not the ping.
    handler = _handler(channel, languages="uk")
    handler._guild_configuration_service.get_settings.side_effect = RuntimeError("db")
    outcome = await handler._attempt_send(_ping(ping_details([CASTLE], "UTC")))
    assert outcome.delivered and "your time" in channel.sent[1][0]


# --- the post goes away when its events are over ------------------------------------------------


class Posted:
    """A world whose Castle Battle (12:00 to 18:00) was pinged, and a reminder somebody wrote."""

    @classmethod
    async def new(cls, *deletions):
        self = cls()
        self.world, self.channel = World(), Channel(channel_id=CHANNEL)
        self.handler = _handler(self.channel, self.world.scheduler)
        await self.world.choose(["castle-battle"])
        await self.world.scheduler.schedule_event(CHANNEL, NOON - timedelta(minutes=9), ["everyone"], "Rally", guild_id=GUILD)
        for minutes in (10, 9):
            self.world.clock.value = NOON - timedelta(minutes=minutes)
            await self.handler.run_scheduler_iteration()
        assert self.channel.posts == [1001, 1002]
        self.channel.deletions = list(deletions)
        return self

    async def at(self, moment):
        self.world.clock.value = moment
        await self.handler.run_scheduler_iteration()

    def remembered(self):
        return [row.post_message_id for row in self.world.rows() if row.post_message_id]


@pytest.mark.asyncio
async def test_a_ping_is_removed_after_its_event_and_a_written_reminder_stays():
    posted = await Posted.new()
    [ping] = [row for row in posted.world.rows() if row.post_message_id]
    assert ping.post_message_id == 1001 and utc(ping.delete_post_at) == NOON + timedelta(hours=6)
    await posted.at(NOON + timedelta(hours=5, minutes=59))
    assert posted.channel.posts == [1001, 1002]

    # Another process does it as well: what is to be removed is in the database.
    posted.world.restart()
    posted.handler = _handler(posted.channel, posted.world.scheduler)
    await posted.at(NOON + timedelta(hours=6))
    assert posted.channel.posts == [1002] and posted.remembered() == []
    # The ping itself is not forgotten, so it is not posted again.
    assert ping.id in [row.id for row in posted.world.rows()] and len(posted.channel.sent) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", [(discord.NotFound, 404), (discord.Forbidden, 403), (discord.HTTPException, 400)])
async def test_a_post_that_is_gone_or_out_of_reach_is_not_tried_again(refusal):
    posted = await Posted.new(_refusal(*refusal))
    await posted.at(NOON + timedelta(hours=6))
    assert posted.remembered() == [] and posted.channel.deletions == []


@pytest.mark.asyncio
async def test_a_deleted_channel_takes_its_posts_with_it():
    posted = await Posted.new()
    bot = posted.handler._bot
    bot.get_channel, bot.fetch_channel.side_effect = lambda channel_id: None, _refusal(discord.NotFound, 404)
    await posted.at(NOON + timedelta(hours=6))
    assert posted.remembered() == []


@pytest.mark.asyncio
async def test_a_failure_of_discord_is_tried_again_and_reminders_go_on():
    posted = await Posted.new(_refusal(discord.DiscordServerError, 503), OSError("connection reset"))
    # What is due is compared with the real clock when deciding whether to give up.
    posted.handler.GIVE_UP_REMOVING_AFTER = timedelta(days=100_000)
    for minute in (0, 1):
        await posted.at(NOON + timedelta(hours=6, minutes=minute))
        assert posted.remembered() == [1001]
    await posted.world.scheduler.schedule_event(CHANNEL, NOON + timedelta(hours=6, minutes=2), ["everyone"], "Again", guild_id=GUILD)
    await posted.at(NOON + timedelta(hours=6, minutes=2))
    assert posted.channel.sent[-1][0].endswith("Again")
    assert posted.channel.posts == [1002, 1003] and posted.remembered() == []

    # Not for ever.
    posted = await Posted.new(_refusal(discord.DiscordServerError, 503))
    posted.handler.GIVE_UP_REMOVING_AFTER = timedelta(days=-100_000)
    await posted.at(NOON + timedelta(hours=6))
    assert posted.remembered() == [] and posted.channel.posts == [1001, 1002]


@pytest.mark.asyncio
async def test_removing_never_stops_the_scheduler():
    posted = await Posted.new()
    posted.world.scheduler.posts_to_remove = AsyncMock(side_effect=RuntimeError("db"))
    await posted.at(NOON + timedelta(hours=6))
    assert posted.channel.posts == [1001, 1002]
    assert posted.handler.scheduler_health().last_success_at is not None


@pytest.mark.asyncio
async def test_a_few_posts_are_removed_in_one_pass_and_a_cancelled_ping_too():
    posted = await Posted.new()
    posted.handler.OLD_PINGS_PER_PASS = 1
    posted.world.clock.value = NOON + timedelta(minutes=1)
    await posted.world.choose(["castle-battle", "kingdom-of-power:battle"])
    [waiting] = await posted.world.scheduler.get_events_for_channel(CHANNEL)
    posted.world.clock.value = waiting.event_time
    [due] = (await posted.world.scheduler.claim_due_events()).due
    sent = await posted.handler._attempt_send(due)
    # Cancelled while Discord was posting it: it is in the channel all the same.
    assert await posted.world.scheduler.cancel_event(CHANNEL, due.id)
    recorded = await posted.world.scheduler.record_delivery(
        due, delivered=True, message_id=sent.message_id, remove_at=due.expires_at
    )
    assert recorded is False and sorted(posted.remembered()) == [1001, 1003]
    await posted.at(due.expires_at)
    assert posted.channel.posts == [1002, 1003]
    await posted.at(due.expires_at + timedelta(minutes=1))
    assert posted.channel.posts == [1002]


# --- a ping that was posted while the database did not answer ---------------------------------


async def unrecorded():
    """The Castle Battle ping is in the channel at 11:50, and the database takes no writes."""
    posted = Posted()
    posted.world, posted.channel = World(), Channel(channel_id=CHANNEL)
    posted.handler = _handler(posted.channel, posted.world.scheduler)
    await posted.world.choose(["castle-battle"])
    posted.recorded = posted.world.scheduler.record_delivery
    posted.world.scheduler.record_delivery = AsyncMock(side_effect=ConnectionError("the database is down"))
    await posted.at(NOON - timedelta(minutes=10))
    assert posted.channel.posts == [1001] and posted.remembered() == []
    return posted


@pytest.mark.asyncio
@pytest.mark.parametrize("claims_work", [True, False])
async def test_a_ping_recorded_only_after_its_event_started_is_not_missed_and_is_removed(claims_work):
    posted = await unrecorded()
    claim = posted.world.scheduler.claim_due_events
    if not claims_work:
        posted.world.scheduler.claim_due_events = AsyncMock(side_effect=ConnectionError("the database is down"))
    await posted.at(NOON - timedelta(minutes=5))
    await posted.at(NOON + timedelta(minutes=1))
    posted.world.scheduler.claim_due_events = claim
    posted.world.scheduler.record_delivery = posted.recorded
    await posted.at(NOON + timedelta(minutes=2))

    [ping] = [row for row in posted.world.rows() if "castle-battle" in row.calendar_events]
    assert (ping.is_active, ping.last_error, ping.post_message_id) == (False, None, 1001)
    assert utc(ping.last_sent_at) == NOON + timedelta(minutes=2)
    health = posted.handler.scheduler_health()
    assert (health.sent_count, health.missed_count) == (1, 0)
    assert posted.handler._delivered_pending == {}

    await posted.at(NOON + timedelta(hours=6))
    assert posted.channel.posts == [] and len(posted.channel.sent) == 1


@pytest.mark.asyncio
async def test_a_stop_records_a_posted_ping_once_more():
    posted = await unrecorded()
    posted.world.scheduler.record_delivery = posted.recorded
    await posted.handler.shutdown_scheduler()
    assert posted.remembered() == [1001]
    # The next process neither posts it again nor forgets to remove it.
    posted.world.restart()
    posted.handler = _handler(posted.channel, posted.world.scheduler)
    await posted.at(NOON - timedelta(minutes=9))
    assert posted.channel.posts == [1001]
    await posted.at(NOON + timedelta(hours=6))
    assert posted.channel.posts == [] and len(posted.channel.sent) == 1


@pytest.mark.asyncio
async def test_a_stop_does_not_wait_for_a_database_that_does_not_answer():
    posted = await unrecorded()

    async def hangs(*_, **__):
        await asyncio.sleep(60)

    posted.world.scheduler.record_delivery = hangs
    async with asyncio.timeout(5):
        await posted.handler.shutdown_scheduler(timeout=0.05)
