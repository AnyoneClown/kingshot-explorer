"""What a calendar ping posts: a notification line, an embed that counts down, and the events'
artwork; without Attach Files the same ping goes out once, as text."""

import io
from dataclasses import replace
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock

import discord
import pytest
from PIL import Image

from handlers.calendar_ping_post import IMAGE_NAME, build_embed, build_post, notification_line, parse_details
from handlers.event_handler import EventHandler
from services.calendar_ping_service import BearTrap, Occurrence, ping_details
from services.event_scheduler_service import EventSchedulerService, ScheduledEvent
from services.ping_card_renderer import short_duration, starts_in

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
    assert starts_in(START + timedelta(minutes=65), START) == "in 1h 05m"
    assert [short_duration(timedelta(minutes=m)) for m in (30, 60, 90, 1440, 2160)] == ["30m", "1h", "1h 30m", "1d", "1d 12h"]


@pytest.mark.asyncio
async def test_one_event_is_named_once_and_shown_with_its_artwork():
    post = await build_post(parse_details(ping_details([CASTLE], "Europe/Kyiv")), "@everyone", NOW)
    start, end = int(START.timestamp()), int((START + timedelta(hours=6)).timestamp())
    assert post.content == "@everyone\n**Castle Battle** starts in 10 min"
    # The line above says what and how soon; the embed counts on and adds the rest.
    assert post.embed.title is None and "Castle Battle" not in post.embed.description
    assert post.embed.description.splitlines() == [
        f"<t:{start}:R> · <t:{start}:t>", f"Until <t:{end}:t> (6h)", "12:00 UTC in the game",
    ]
    assert post.embed.thumbnail.url == f"attachment://{IMAGE_NAME}" and post.embed.image.url is None
    with Image.open(io.BytesIO(post.image)) as picture:
        assert max(picture.size) == 160
    # Without a picture nothing else changes.
    assert post.plain_embed.thumbnail.url is None and post.plain_embed.description == post.embed.description


def test_an_open_hour_an_estimated_date_and_a_long_run_are_said():
    details = parse_details(ping_details([SHOWDOWN], "UTC"))
    stamp = int(START.timestamp())
    assert build_embed(details, with_image=True).description.endswith(
        "The date is estimated: the game has not confirmed it."
    )
    unknown = replace(details, items=tuple(replace(item, day_precision=True) for item in details.items))
    lines = build_embed(unknown, with_image=True).description.splitlines()
    assert lines[0] == f"<t:{stamp}:D>, the hour is not announced" and "UTC" not in "".join(lines)
    # An event of several days ends on another date.
    long = parse_details(ping_details([replace(CASTLE, end=START + timedelta(days=3))], "UTC"))
    assert f"Until <t:{int((START + timedelta(days=3)).timestamp())}:f> (3d)" in build_embed(long, with_image=True).description


@pytest.mark.asyncio
async def test_events_that_start_together_share_a_card_and_are_listed_without_it():
    details = parse_details(ping_details([CASTLE, SHOWDOWN], "Europe/Kyiv"))
    post = await build_post(details, "<@&5>", NOW)
    assert post.content == "<@&5>\n**Castle Battle** and **Swordland Showdown** start in 10 min"
    stamp = int(START.timestamp())
    # The card has the names, the runs and the game time.
    assert post.embed.title is None and post.embed.description == f"<t:{stamp}:R> · <t:{stamp}:t>"
    assert post.embed.image.url == f"attachment://{IMAGE_NAME}"
    with Image.open(io.BytesIO(post.image)) as picture:
        assert picture.width > 900 and picture.height > 200
    # The text-only form lists the events instead of the picture.
    assert post.plain_embed.image.url is None
    listed = post.plain_embed.description
    assert "12:00 UTC in the game" in listed and "**Castle Battle** until <t:" in listed
    assert listed.splitlines()[-1].startswith("**Swordland Showdown** until <t:")
    assert listed.endswith("(1h), date estimated")


class Channel:
    def __init__(self, failures=()):
        self.id, self.guild, self.sent, self.failures = 1, None, [], list(failures)

    async def send(self, content, **kwargs):
        if self.failures:
            raise self.failures.pop(0)
        self.sent.append((content, kwargs))


def _forbidden():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Missing Permissions"), "Missing Permissions")


def _handler(channel):
    bot = SimpleNamespace(get_channel=lambda channel_id: channel, fetch_channel=AsyncMock())
    return EventHandler(EventSchedulerService(), bot, {7})


def _ping(details):
    return ScheduledEvent(id=1, event_time=NOW, role_names=["everyone"], message="⏰ Castle Battle starts at 12:00",
                          channel_id=1, expires_at=START, from_calendar=True, calendar_details=details)


@pytest.mark.asyncio
async def test_a_calendar_ping_is_posted_with_its_picture_and_once_without_it_when_files_are_refused():
    channel = Channel()
    outcome = await _handler(channel)._attempt_send(_ping(ping_details([CASTLE], "UTC")))
    assert outcome.delivered and outcome.error is None
    [(content, sent)] = channel.sent
    assert content.startswith("@everyone\n**Castle Battle** starts")
    assert sent["file"].filename == IMAGE_NAME and sent["embed"].thumbnail.url == f"attachment://{IMAGE_NAME}"
    assert sent["allowed_mentions"].everyone is True

    refused = Channel(failures=[_forbidden()])
    outcome = await _handler(refused)._attempt_send(_ping(ping_details([CASTLE], "UTC")))
    assert outcome.delivered and "without the picture" in outcome.error
    [(content, sent)] = refused.sent
    assert "file" not in sent and "Castle Battle" in content and sent["embed"].thumbnail.url is None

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
