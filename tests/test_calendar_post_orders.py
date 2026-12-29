"""The daily calendar in every order of posting, saving, stopping and two processes.

The bot posts when the settings change, the worker every day, and both remember the post in
one row. Whatever comes between, one post stays in the channel and the row knows it.
"""

import asyncio
from dataclasses import replace
from datetime import date, timedelta
from itertools import count
from types import SimpleNamespace

import discord
import pytest

import handlers.calendar_handler
from db.models import GuildConfiguration
from handlers.calendar_handler import CalendarHandler
from services.guild_configuration_service import ChannelPost, GuildConfigurationService
from tests.sqlite_helpers import SqliteDb
from tests.test_calendar_handler import make_calendar, utc

GUILD, CHANNEL, OTHER_CHANNEL = 999, 555, 556
DAY = date(2026, 11, 11)
MORNING = utc(11, 8)


class Database(SqliteDb):
    def __init__(self):
        super().__init__()
        GuildConfiguration.__table__.create(self.engine)
        # Writes fail; with ``answer_lost`` they are applied all the same.
        self.down = self.answer_lost = False

    async def run_in_transaction(self, operation, **kwargs):
        if self.down:
            raise ConnectionError("the database is down")
        result = await super().run_in_transaction(operation, **kwargs)
        if self.answer_lost:
            raise ConnectionError("the connection was lost")
        return result


class Calendars:
    async def get_calendar(self, kingdom):
        return replace(make_calendar(), kingdom=kingdom)


class Discord:
    """The channels of a server: what is in them, and the nonces Discord remembers for a while."""

    def __init__(self):
        self.ids = count(1)
        self.messages = {}
        self.nonces = {}
        self.sent = 0
        # So many answers to a send are lost on the way back.
        self.lose_answers = 0

    def client(self, gate):
        """One process' connection; its answers to a send wait for ``gate``."""

        def channel(channel_id):
            async def send(*, embeds, nonce, **_):
                if nonce not in self.nonces:
                    self.nonces[nonce] = message_id = next(self.ids)
                    self.messages[message_id] = (channel_id, embeds[0].title.split(",")[0])
                    self.sent += 1
                message_id = self.nonces[nonce]
                await gate.wait()
                if self.lose_answers:
                    self.lose_answers -= 1
                    raise ConnectionResetError(104, "Connection reset by peer")
                return SimpleNamespace(id=message_id)

            def partial(message_id):
                async def delete():
                    if self.messages.pop(message_id, None) is None:
                        raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")

                return SimpleNamespace(delete=delete)

            return SimpleNamespace(id=channel_id, send=send, get_partial_message=partial, guild=None)

        return SimpleNamespace(
            guilds=[SimpleNamespace(id=GUILD)], get_channel=channel, get_partial_messageable=channel
        )


class World:
    def __init__(self):
        self.db, self.discord = Database(), Discord()

    def process(self, now=MORNING):
        """A bot or a worker that has just started: nothing in its memory."""
        gate = asyncio.Event()
        gate.set()
        settings = GuildConfigurationService(db_manager=self.db)
        handler = CalendarHandler(
            Calendars(), self.discord.client(gate), guild_configuration_service=settings,
            now_provider=lambda: handler.clock,
        )
        handler.clock, handler.gate, handler.settings = now, gate, settings
        return handler

    async def set_up(self, handler, **changes):
        await handler.settings.update_for_guild(
            GUILD, **{"calendar_channel_id": CHANNEL, "kingdom_id": 795, "calendar_last_posted_on": None, **changes}
        )

    async def row(self):
        async with self.db.session() as session:
            return (await session.execute(GuildConfiguration.__table__.select())).one()

    async def one_post(self, *, channel=CHANNEL, kingdom=795, day=DAY):
        """There is one post in all the channels, the row knows it, and its day is done."""
        row = await self.row()
        assert self.discord.messages == {row.calendar_post_message_id: (channel, f"Kingdom {kingdom}")}
        assert (row.calendar_post_channel_id, row.calendar_last_posted_on) == (channel, day)


async def failing(*_, **__):
    raise ConnectionError("the database is down")


async def settled():
    for _ in range(60):
        await asyncio.sleep(0.001)


@pytest.fixture(autouse=True)
def text_only(monkeypatch):
    """No pictures: these tests are not about what is in the post."""
    monkeypatch.setattr(handlers.calendar_handler, "bot_can_attach", lambda channel: False)


# --------------------------------------------------------------- the bot and the worker


@pytest.mark.asyncio
@pytest.mark.parametrize("bot_saves_first", [True, False])
@pytest.mark.parametrize("change", [{"kingdom_id": 801}, {"calendar_channel_id": OTHER_CHANNEL}])
@pytest.mark.parametrize("post_before", [True, False])
async def test_a_change_of_settings_while_the_worker_posts_leaves_the_post_of_the_new_ones(
    change, bot_saves_first, post_before
):
    world = World()
    bot, worker = world.process(), world.process()
    await world.set_up(bot)
    if post_before:
        yesterday = world.process(MORNING - timedelta(days=1))
        assert await yesterday.post_due_digests() == 1

    # The worker has posted for the old settings and waits for Discord's answer.
    worker.gate.clear()
    daily = asyncio.create_task(worker.post_due_digests())
    await settled()
    await world.set_up(bot, **change)
    bot.gate.clear()
    changed = asyncio.create_task(bot.post_now(GUILD))
    await settled()
    assert world.discord.sent == 2 + post_before

    for process in (bot, worker) if bot_saves_first else (worker, bot):
        process.gate.set()
        await settled()
    assert (await changed)[0] and await daily == 1
    expected = {"channel": change.get("calendar_channel_id", CHANNEL), "kingdom": change.get("kingdom_id", 795)}
    await world.one_post(**expected)

    # Nothing is posted again that day, and the next day's post takes its place.
    assert await worker.post_due_digests() == 0
    worker.clock += timedelta(days=1)
    assert await worker.post_due_digests() == 1
    await world.one_post(**expected, day=DAY + timedelta(days=1))


@pytest.mark.asyncio
@pytest.mark.parametrize("bot_saves_first", [True, False])
async def test_the_bot_and_the_worker_that_post_the_same_calendar_at_once_make_one_message(bot_saves_first):
    world = World()
    bot, worker = world.process(), world.process()
    await world.set_up(bot)
    bot.gate.clear()
    worker.gate.clear()
    both = asyncio.gather(bot.post_now(GUILD), worker.post_due_digests())
    await settled()
    for process in (bot, worker) if bot_saves_first else (worker, bot):
        process.gate.set()
        await settled()
    await both
    assert world.discord.sent == 1
    await world.one_post()


@pytest.mark.asyncio
async def test_a_kingdom_changed_and_changed_back_is_posted_each_time():
    """The nonce of a deleted post must not come back: Discord would answer with that post."""
    world = World()
    bot = world.process()
    for kingdom in (795, 801, 795, 795):
        await world.set_up(bot, kingdom_id=kingdom)
        assert (await bot.post_now(GUILD))[0]
        await world.one_post(kingdom=kingdom)
    assert world.discord.sent == 4


@pytest.mark.asyncio
async def test_a_calendar_switched_off_while_it_is_posted_is_still_remembered():
    world = World()
    bot, worker = world.process(), world.process()
    await world.set_up(bot)
    worker.gate.clear()
    daily = asyncio.create_task(worker.post_due_digests())
    await settled()
    await world.set_up(bot, calendar_channel_id=None)
    worker.gate.set()
    await daily
    row = await world.row()
    assert row.calendar_post_message_id in world.discord.messages
    # Its day is not done: switched on again, the calendar is posted in its place.
    assert row.calendar_last_posted_on is None
    await world.set_up(bot, calendar_channel_id=OTHER_CHANNEL)
    assert await worker.post_due_digests() == 1
    await world.one_post(channel=OTHER_CHANNEL)


@pytest.mark.asyncio
async def test_a_post_for_old_settings_does_not_replace_the_posts_of_the_new_ones():
    """The worker read the settings before the change, but its post was sent after the bot's."""
    world = World()
    settings = world.process().settings
    await settings.update_for_guild(GUILD, calendar_channel_id=CHANNEL, kingdom_id=801)
    bots, workers, later = (ChannelPost(CHANNEL, message_id) for message_id in (1, 2, 3))

    async def save(post, replaces, kingdom):
        return await settings.record_calendar_post(GUILD, post=post, replaces=replaces, day=DAY, kingdom=kingdom)

    assert await save(bots, None, 801) == bots
    assert await save(workers, bots, 795) == bots
    # Nor does any post replace one that its process has not read: nobody would delete that.
    assert await save(later, None, 801) == bots
    row = await world.row()
    assert (row.calendar_post_message_id, row.calendar_last_posted_on) == (1, DAY)
    assert await save(later, bots, 801) == later


# --------------------------------------------------------------- posts that are not saved


@pytest.mark.asyncio
@pytest.mark.parametrize("post_before", [True, False])
async def test_a_post_that_was_not_saved_is_saved_by_the_next_pass(post_before):
    world = World()
    worker = world.process()
    await world.set_up(worker)
    if post_before:
        assert await world.process(MORNING - timedelta(days=1)).post_due_digests() == 1
    world.db.down = True
    assert await worker.post_due_digests() == 1
    assert await worker.post_due_digests() == 0
    # The post before stays until the new one is saved.
    assert len(world.discord.messages) == 1 + post_before

    world.db.down = False
    assert await worker.post_due_digests() == 0
    await world.one_post()

    # A deploy the same day, hours later: Discord has forgotten the nonce.
    world.discord.nonces.clear()
    assert await world.process().post_due_digests() == 0
    await world.one_post()


@pytest.mark.asyncio
async def test_a_post_that_was_saved_although_the_answer_was_lost_is_not_deleted():
    world = World()
    worker = world.process()
    await world.set_up(worker)
    assert await world.process(MORNING - timedelta(days=1)).post_due_digests() == 1
    world.db.answer_lost = True
    assert await worker.post_due_digests() == 1
    world.db.answer_lost = False
    assert await worker.post_due_digests() == 0
    await world.one_post()


@pytest.mark.asyncio
async def test_the_bot_saves_its_post_by_itself_when_the_database_is_back(monkeypatch):
    """The bot has no daily pass that could do it."""
    monkeypatch.setattr(handlers.calendar_handler, "SETTLE_AGAIN_SECONDS", 0.001)
    monkeypatch.setattr(handlers.calendar_handler, "SETTLE_AGAIN_AT_MOST_SECONDS", 0.002)
    world = World()
    bot = world.process()
    await world.set_up(bot)
    world.db.down = True
    assert (await bot.post_now(GUILD))[0]
    await settled()
    assert (await world.row()).calendar_post_message_id is None

    world.db.down = False
    await settled()
    await world.one_post()
    assert bot._settling.done()
    await bot.shutdown()


@pytest.mark.asyncio
async def test_a_stop_saves_what_was_not_saved_before():
    world = World()
    worker = world.process()
    await world.set_up(worker)
    world.db.down = True
    assert await worker.post_due_digests() == 1
    world.db.down = False
    await worker.shutdown()
    await world.one_post()
    world.discord.nonces.clear()
    assert await world.process().post_due_digests() == 0


@pytest.mark.asyncio
async def test_a_post_whose_answer_discord_lost_is_found_at_once():
    """Ten minutes later, at the next pass, Discord would not remember the nonce."""
    world = World()
    worker = world.process()
    await world.set_up(worker)
    world.discord.lose_answers = 1
    assert await worker.post_due_digests() == 1
    assert world.discord.sent == 1
    await world.one_post()


@pytest.mark.asyncio
async def test_a_process_killed_before_it_saved_its_post_gets_the_same_message_after_the_restart():
    world = World()
    worker = world.process()
    await world.set_up(worker)
    world.db.down = True
    assert await worker.post_due_digests() == 1
    worker._settling.cancel()  # killed: what it knew is gone

    world.db.down = False
    assert await world.process().post_due_digests() == 1
    assert world.discord.sent == 1
    await world.one_post()


@pytest.mark.asyncio
async def test_a_late_save_does_not_bring_back_a_message_that_was_deleted():
    """Both processes got one message; the bot saved it, replaced it and deleted it."""
    world = World()
    bot, worker = world.process(), world.process()
    await world.set_up(bot)
    saves, worker.settings.record_calendar_post = worker.settings.record_calendar_post, failing
    bot.gate.clear()
    posting = asyncio.create_task(bot.post_now(GUILD))
    await settled()
    assert await worker.post_due_digests() == 1
    bot.gate.set()
    await posting
    assert world.discord.sent == 1
    await world.set_up(bot, calendar_channel_id=OTHER_CHANNEL)
    await bot.post_now(GUILD)
    await world.one_post(channel=OTHER_CHANNEL)

    # Back to the first channel, and the worker's save works before the bot has posted there.
    await world.set_up(bot)
    worker.settings.record_calendar_post = saves
    assert await worker.post_due_digests() == 1
    await world.one_post()


@pytest.mark.asyncio
async def test_a_save_whose_answer_was_lost_still_deletes_the_post_of_the_other_process():
    world = World()
    bot, worker = world.process(), world.process()
    await world.set_up(bot)
    worker.gate.clear()
    daily = asyncio.create_task(worker.post_due_digests())
    await settled()
    await world.set_up(bot, kingdom_id=801)
    bot.gate.clear()
    changed = asyncio.create_task(bot.post_now(GUILD))
    await settled()
    # The worker's post for the old kingdom is saved first; the bot replaces it and never hears so.
    worker.gate.set()
    await daily
    saves = bot.settings.record_calendar_post

    async def answer_lost(*args, **kwargs):
        await saves(*args, **kwargs)
        await failing()

    bot.settings.record_calendar_post = answer_lost
    bot.gate.set()
    await changed
    assert len(world.discord.messages) == 2
    bot.settings.record_calendar_post = saves
    await bot.shutdown()
    await world.one_post(kingdom=801)


@pytest.mark.asyncio
async def test_a_late_save_does_not_take_the_place_of_a_newer_post():
    world = World()
    worker = world.process()
    await world.set_up(worker)
    world.db.down = True
    assert await worker.post_due_digests() == 1

    # The next day a manager changes the kingdom, and the bot posts for it.
    world.db.down = False
    bot = world.process(MORNING + timedelta(days=1))
    await world.set_up(bot, kingdom_id=801)
    assert (await bot.post_now(GUILD))[0]
    assert len(world.discord.messages) == 2

    worker.clock += timedelta(days=1)
    assert await worker.post_due_digests() == 0
    await world.one_post(kingdom=801, day=DAY + timedelta(days=1))
