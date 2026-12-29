"""The KvK news: what is posted at each stage, once, and what a server gets that comes late.

Discord and the comparison are fakes; the KvK is season 24 of kingdom 830 as the API gave it,
kept in SQLite the way the worker's tracker keeps it."""

import asyncio
import importlib.util
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import discord
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text, update

from db.models import GuildConfiguration, KvkSeason
from handlers.kvk_posts import (
    CARD_FILENAME,
    RETRY,
    TOP_WAIT,
    KvkPostHandler,
    _alliances_text,
    alliance_shares,
    day_news,
    fresh_news,
)
from handlers.ui import EmbedColors
from services.guild_configuration_service import GuildConfigurationService
from services.kvk_tracker import KvkSeasonStore, Matchup, parse_board, parse_matchup, parse_prep
from tests.test_kvk_tracker import (
    DAY_ENDS,
    KINGDOM,
    OPPONENT,
    SEASON,
    at,
    make_db,
    pair,
    pairs,
    player,
    prep_answer,
    top,
)

DRAWN, STARTS, BATTLE, BATTLE_OVER = (at("2026-11-29"), at("2026-11-30"), at("2026-12-05T10:00"), at("2026-12-05T22:00"))


def side(kingdom, *, ok=True):
    if not ok:
        failed = {"ok": False, "data": None, "error": "timed out"}
        return {"alliances": failed, "top_power": failed, "kvk_history": failed}
    return {
        "alliances": {"ok": True, "data": [{"abbr": f"A{kingdom}", "name": "First", "power": 9_000_000_000}]},
        "top_power": {
            "ok": True, "data": [{"rank": 1, "name": "Mila", "abbr": "KOR", "player_id": "1", "score": 500_000_000}],
        },
        "kvk_history": {
            "ok": True,
            "data": {"matchCount": 12, "wins": 8, "losses": 4, "prepWins": 6, "prepLosses": 6, "currentStreak": "W2"},
        },
    }


class FakeDossiers:
    def __init__(self, *, failures=0, recent=(), match_count=0):
        self.failures, self.asked = failures, []
        self.head_to_head = {
            "ok": True,
            "data": {"match_count": match_count, "kingdom_a": {}, "kingdom_b": {}, "recent": list(recent)},
        }

    async def build_dossier(self, kingdom_a, kingdom_b):
        self.asked.append((kingdom_a, kingdom_b))
        self.failures -= 1
        return {
            "kingdom_a": side(kingdom_a), "kingdom_b": side(kingdom_b, ok=self.failures < 0),
            "head_to_head": self.head_to_head,
        }


class FakeChannel:
    def __init__(self, channel_id):
        self.id, self.sent, self.error = channel_id, [], None

    async def send(self, **kwargs):
        if self.error is not None:
            raise self.error
        self.sent.append(kwargs)


class World:
    def __init__(self, dossiers=None):
        self.db = make_db()
        self.settings = GuildConfigurationService(db_manager=self.db)
        self.store = KvkSeasonStore(self.db)
        self.channels = {20: FakeChannel(20), 21: FakeChannel(21)}
        self.guild = SimpleNamespace(id=1, get_channel=self.channels.get)
        self.guilds = [self.guild]
        self.dossiers = dossiers or FakeDossiers()
        self.now = DRAWN
        self.restart()

    def restart(self):
        self.handler = KvkPostHandler(
            SimpleNamespace(guilds=self.guilds), self.settings, self.store, self.dossiers, clock=lambda: self.now
        )

    async def choose(self, guild_id=1, **values):
        chosen = {"kingdom_id": KINGDOM, "kvk_post_channel_id": 20, "kvk_post_last": None, **values}
        await self.settings.update_for_guild(guild_id, **chosen)

    async def drawn(self):
        await self.store.save_matchup(parse_matchup(KINGDOM, pairs(pair(points=None))))

    async def day_over(self, day, *, final=True, entries=None):
        """What the tracker keeps soon after a preparation day: its points, and its top."""
        observed = DAY_ENDS[day - 1] + 900
        report = parse_prep(KINGDOM, prep_answer(observed=observed))
        report.prep["days"] = [row for row in report.prep["days"] if row["day"] <= day]
        await self.store.save_matchup(replace(report, stage_times=[]))
        board = parse_board(KINGDOM, OPPONENT, day, top(day, entries or ROWS, captured=observed, final=final))
        await self.store.save_board(KINGDOM, SEASON, day, board)

    async def run(self, moment=None, *, after=timedelta()):
        self.now = (moment or self.now) + after
        return await self.handler.run_once()

    @property
    def sent(self):
        return self.channels[20].sent

    @property
    def last(self) -> discord.Embed:
        return self.sent[-1]["embed"]


ROWS = [
    player(1, OPPONENT, 90_000_000, alliance="XYZ"),
    player(2, KINGDOM, 60_000_000),
    player(3, KINGDOM, 50_000_000, alliance="AAO"),
    player(4, KINGDOM, 20_000_000, alliance="AAO"),
    player(5, KINGDOM, 5_000_000, alliance=None),
]


def day_end(day):
    return at("1970-01-01") + timedelta(seconds=DAY_ENDS[day - 1])


@pytest.mark.asyncio
async def test_one_piece_of_news_is_fresh_at_a_time():
    world = World()
    await world.drawn()
    record = await world.store.newest(KINGDOM)

    def fresh(moment):
        return fresh_news(record, moment)

    minute = timedelta(minutes=1)
    assert fresh(DRAWN - minute) == (None, None)
    assert fresh(DRAWN) == ("draw", day_end(1)) == fresh(STARTS + timedelta(hours=5))
    assert fresh(day_end(1)) == ("day1", day_end(2)) == fresh(day_end(2) - minute)
    # The fifth day ends with the start of the battle.
    assert fresh(BATTLE - minute) == ("day4", BATTLE) and fresh(BATTLE) == ("day5", BATTLE_OVER)
    assert fresh(BATTLE_OVER) == ("result", BATTLE_OVER + timedelta(days=4))
    assert fresh(BATTLE_OVER + timedelta(days=4)) == (None, None)
    # Once the winner is known the battle is no news any more, also before its time is up.
    decided = replace(record, winner=OPPONENT)
    assert fresh_news(decided, BATTLE + minute) == ("result", BATTLE_OVER + timedelta(days=4))
    # A kingdom that sits the KvK out has no news.
    assert fresh_news(replace(record, opponent=None), DRAWN) == (None, None)


@pytest.mark.asyncio
async def test_the_opponent_is_posted_once_with_a_comparison():
    met = {"season_id": 9, "castleResult": "win", "prepResult": "loss"}
    # kingshot.net lists the KvK that was just drawn, still without a result.
    world = World(FakeDossiers(recent=[{"season_id": 22, "castleResult": "unknown", "prepResult": "unknown"}, met], match_count=2))
    await world.choose()
    await world.drawn()

    assert await world.run(DRAWN) == 1
    assert await world.run(after=timedelta(minutes=5)) == 0
    world.restart()
    assert await world.run() == 0 and world.dossiers.asked == [(KINGDOM, OPPONENT)]

    [message] = world.sent
    embed = message["embed"]
    assert embed.title == "KvK: K830 against K914"
    assert embed.description.splitlines() == [
        f"Preparation starts <t:{int(STARTS.timestamp())}:f>, <t:{int(STARTS.timestamp())}:R>",
        f"Castle battle <t:{int(BATTLE.timestamp())}:f>",
        "",
        "They met once, in KvK #9: K830 won the castle battle, K914 won the preparation.",
    ]
    assert [(field.name, field.value) for field in embed.fields] == [
        (f"Kingdom {kingdom}", "Castle 8-4, won the last 2\nPreparation 6-6")
        for kingdom in (KINGDOM, OPPONENT)
    ]
    assert embed.image.url == f"attachment://{CARD_FILENAME}" and message["files"][0].filename == CARD_FILENAME
    assert message["allowed_mentions"].everyone is False
    [link] = message["view"].children
    assert link.url.endswith("/s/1/kvk") and link.label == "Open on the site"


@pytest.mark.asyncio
async def test_a_comparison_that_did_not_load_is_asked_for_again_and_then_posted_without_it():
    world = World(FakeDossiers(failures=1))
    await world.choose()
    await world.drawn()
    assert await world.run(DRAWN) == 0
    assert await world.run(after=RETRY / 2) == 0 and len(world.dossiers.asked) == 1
    assert await world.run(after=RETRY / 2) == 1

    broken = World(FakeDossiers(failures=9))
    await broken.choose()
    await broken.drawn()
    assert [await broken.run(DRAWN), await broken.run(after=RETRY), await broken.run(after=RETRY)] == [0, 0, 1]
    assert broken.last.fields[1].value == "Match history did not load."


@pytest.mark.asyncio
async def test_a_day_is_posted_when_its_score_and_its_top_are_final():
    world = World()
    await world.choose(kvk_post_last=f"{KINGDOM}:{SEASON}:day1")
    await world.drawn()
    assert await world.run(day_end(2)) == 0  # nothing is read since the day's end
    await world.day_over(2, final=False)
    assert await world.run(after=timedelta(minutes=20)) == 0
    await world.day_over(2)
    assert await world.run(after=timedelta(minutes=5)) == 1
    assert await world.run(after=timedelta(minutes=5)) == 0

    embed = world.last
    # The day's score with its winner first, then who leads in words.
    assert embed.title == "KvK day 2: K914 won, 1.43B to 559.87M"
    assert embed.description.splitlines() == [
        "K914 leads the preparation, **7.62B** to **2.69B**",
        "Days won: K830 0, K914 2",
    ]
    [alliances] = embed.fields
    assert alliances.name == "K830's points by alliance, from the day's top 5"
    assert alliances.value.splitlines() == [
        "[AAO] **70M**, 2 players", "[KOR] **60M**, 1 player", "Alliance not known **5M**, 1 player",
    ]
    assert world.sent[-1]["files"] and world.dossiers.asked == []


@pytest.mark.asyncio
async def test_a_top_that_never_gets_final_does_not_keep_the_day_back():
    world = World()
    await world.choose()
    await world.drawn()
    await world.day_over(1, final=False)
    assert await world.run(day_end(1) + TOP_WAIT - timedelta(minutes=1)) == 0
    assert await world.run(after=timedelta(minutes=1)) == 1
    # Of the first day the title says it all: there is nothing to add up.
    assert world.last.title == "KvK day 1: K914 won, 1.64B to 591.83M" and world.last.description is None


@pytest.mark.asyncio
async def test_a_channel_without_attach_files_gets_the_top_as_text():
    world = World()
    world.guild.me = SimpleNamespace(id=9)
    channel = world.channels[20]
    channel.guild = world.guild
    allowed = discord.Permissions(view_channel=True, send_messages=True, embed_links=True)
    channel.permissions_for = lambda _: allowed
    await world.choose()
    await world.drawn()
    await world.day_over(1)

    assert await world.run(day_end(1)) == 1
    assert world.sent[-1]["files"] == [] and world.last.image.url is None
    assert [(field.name, field.value.splitlines()[0]) for field in world.last.fields[1:]] == [
        ("K830: top players of day 1", "[KOR] P2 **60M**"), ("K914: top players of day 1", "[XYZ] P1 **90M**"),
    ]


@pytest.mark.asyncio
async def test_the_last_day_ends_the_preparation_and_the_battle_names_its_winner():
    world = World()
    await world.choose()
    await world.drawn()
    for day in range(1, 6):
        await world.day_over(day)
    assert await world.run(BATTLE) == 1  # not five posts: only the newest is news
    assert world.last.title == "The castle battle is on: K914 attacks, K830 defends"
    over = int(BATTLE_OVER.timestamp())
    assert world.last.description.splitlines() == [
        f"It ends <t:{over}:f>, <t:{over}:R>",
        "K914 won the preparation, 5 of 5 days: K830 **2.69B**, K914 **7.62B**",
        "Day 5: K830 **547.85M**, K914 **1.2B**",
    ]
    # The battle is the news: no list of alliances, the day's top stays as the picture.
    assert world.last.fields == [] and world.last.image.url == f"attachment://{CARD_FILENAME}"

    assert await world.run(BATTLE_OVER) == 0  # the winner is not known yet
    await world.store.save_matchup(Matchup(kingdom=KINGDOM, season=SEASON, winner=KINGDOM, attack_side=OPPONENT))
    assert await world.run(after=timedelta(minutes=5)) == 1
    assert world.last.title == "KvK: K830 won the castle battle against K914"
    assert world.last.description.splitlines()[:2] == [
        "K830 defended its castle", "K914 won the preparation, 5 of 5 days: K830 **2.69B**, K914 **7.62B**",
    ]
    assert await world.run(after=timedelta(days=3)) == 0 and len(world.sent) == 2


@pytest.mark.asyncio
async def test_the_battle_post_does_not_wait_for_the_final_top_or_the_attacker():
    world = World()
    await world.choose()
    await world.drawn()
    await world.day_over(5, final=False)
    # The host is not named yet: nobody is called the attacker.
    async with world.db.session() as session:
        await session.execute(update(KvkSeason).values(attack_side=None))
    assert await world.run(BATTLE + timedelta(minutes=5)) == 1
    assert world.last.title == "The castle battle is on: K830 against K914"
    assert world.last.color == EmbedColors.HIGHLIGHT and world.sent[-1]["files"]
    record = await world.store.newest(KINGDOM)
    names = [name for name, _, _ in (await day_news(record, 5)).card_fields]
    assert names[0] == "K830: top players of day 5, before the day ended"

    # The attacker and the final top come later: the battle is not announced twice.
    await world.day_over(5)
    assert await world.run(after=timedelta(minutes=30)) == 0
    world.restart()
    assert await world.run() == 0 and len(world.sent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("news", ["day4", "day5"])
async def test_what_was_posted_before_an_update_of_the_bot_is_not_posted_again(news):
    """The marker is ``kingdom:season:news``; servers have it from the posts of the release before."""
    world = World()
    await world.choose(kvk_post_last=f"830:24:{news}")
    await world.drawn()
    for day in range(1, 6):
        await world.day_over(day)
    moment = BATTLE if news == "day5" else day_end(4)
    assert await world.run(moment) == 0 and world.sent == []


@pytest.mark.asyncio
async def test_a_channel_picked_after_the_castle_fell_gets_the_winner_and_no_battle():
    world = World()
    await world.drawn()
    await world.day_over(5)
    await world.store.save_matchup(Matchup(kingdom=KINGDOM, season=SEASON, winner=OPPONENT, attack_side=OPPONENT))
    await world.choose()
    assert await world.run(BATTLE + timedelta(hours=7)) == 1
    assert world.last.title == "KvK: K914 won the castle battle against K830"
    assert await world.run(BATTLE_OVER + timedelta(hours=1)) == 0


@pytest.mark.asyncio
async def test_each_picture_says_what_is_on_it_and_not_the_title_again():
    world = World()
    world.guilds.append(SimpleNamespace(id=2, get_channel=world.channels.get))
    await world.choose()
    await world.choose(guild_id=2, kvk_post_channel_id=21, translation_languages="uk")
    await world.drawn()
    assert await world.run(DRAWN) == 2
    await world.day_over(1)
    assert await world.run(day_end(1)) == 2
    await world.day_over(5, final=False)
    assert await world.run(BATTLE) == 2

    def pictures(channel_id):
        return [file.description for message in world.channels[channel_id].sent for file in message["files"]]

    assert pictures(20) == [
        "Top alliances and players of K830 and K914 by power",
        "Top players of K830 and K914 on day 1",
        "Top players of K830 and K914 on day 5, before the day ended",
    ]
    assert pictures(21) == [
        "Найсильніші альянси й гравці K830 і K914",
        "Найкращі гравці K830 і K914 за день 1",
        "Найкращі гравці K830 і K914 за день 5, ще до його кінця",
    ]


@pytest.mark.asyncio
async def test_a_level_day_and_a_level_preparation_are_said_in_words():
    world = World()
    await world.drawn()
    await world.day_over(2)
    record = await world.store.newest(KINGDOM)
    even = {"points": 500_000_000, "opponentPoints": 500_000_000, "leader": None}
    days = [{"day": 1, **even}, {"day": 2, **even}]
    record = replace(record, prep={**even, "days": days}, boards={})

    english, ukrainian = await day_news(record, 2), await day_news(record, 2, "uk")
    assert (english.title, english.lines) == (
        "KvK day 2: a draw, 500M each", ["The preparation is level, **500M** each", "Days won: K830 0, K914 0"],
    )
    assert (ukrainian.title, ukrainian.lines) == (
        "День 2 KvK: нічия, по 500M", ["У підготовці порівну, по **500M**", "Виграні дні: K830 0, K914 0"],
    )


@pytest.mark.asyncio
async def test_each_server_gets_the_news_in_its_language():
    met = {"season_id": 9, "castleResult": "win", "prepResult": "loss"}
    world = World(FakeDossiers(recent=[met], match_count=1))
    other = SimpleNamespace(id=2, get_channel=world.channels.get)
    world.guilds.append(other)
    await world.choose(translation_languages="en,uk")
    await world.choose(guild_id=2, kvk_post_channel_id=21, translation_languages="uk,pl")
    await world.drawn()

    # One comparison is asked for, whatever the number of languages.
    assert await world.run(DRAWN) == 2 and len(world.dossiers.asked) == 1
    assert world.last.title == "KvK: K830 against K914"
    ukrainian = world.channels[21].sent
    embed = ukrainian[-1]["embed"]
    starts, battle, over = (int(moment.timestamp()) for moment in (STARTS, BATTLE, BATTLE_OVER))
    assert embed.title == "KvK: K830 проти K914"
    assert embed.description.splitlines() == [
        f"Підготовка починається <t:{starts}:f>, <t:{starts}:R>",
        f"Битва за замок <t:{battle}:f>",
        "",
        "Вони зустрічалися один раз, у KvK #9: K830 виграло битву за замок, K914 виграло підготовку.",
    ]
    assert (embed.fields[0].name, embed.fields[0].value) == (
        "Королівство 830", "Битви за замок 8-4, останні 2 виграно\nПідготовка 6-6",
    )
    assert ukrainian[-1]["view"].children[0].label == "Відкрити на сайті"

    await world.day_over(1)
    await world.day_over(2)
    assert await world.run(day_end(2)) == 2
    embed = ukrainian[-1]["embed"]
    assert embed.title == "День 2 KvK: виграло K914, 1.43B проти 559.87M"
    assert embed.description.splitlines() == [
        "У підготовці веде K914, **7.62B** проти **2.69B**", "Виграні дні: K830 0, K914 2",
    ]
    assert embed.fields[0].name == "Очки K830 за альянсами, з топ-5 дня"
    assert embed.fields[0].value.splitlines() == [
        "[AAO] **70M**, 2 гравці", "[KOR] **60M**, 1 гравець", "Альянс невідомий **5M**, 1 гравець",
    ]

    for day in (3, 4, 5):
        await world.day_over(day)
    assert await world.run(BATTLE) == 2
    embed = ukrainian[-1]["embed"]
    assert embed.title == "Триває битва за замок: K914 атакує, K830 захищається"
    assert embed.description.splitlines() == [
        f"Закінчиться <t:{over}:f>, <t:{over}:R>",
        "K914 виграло підготовку, 5 з 5 днів: K830 **2.69B**, K914 **7.62B**",
        "День 5: K830 **547.85M**, K914 **1.2B**",
    ]

    await world.store.save_matchup(Matchup(kingdom=KINGDOM, season=SEASON, winner=OPPONENT))
    assert await world.run(BATTLE_OVER) == 2
    embed = ukrainian[-1]["embed"]
    assert embed.title == "KvK: K914 виграло битву за замок проти K830"
    lines = embed.description.splitlines()
    assert lines[0] == "K914 атакувало й узяло замок" and lines[-1].startswith("Жеребкування наступного суперника: приблизно <t:")
    assert world.last.title == "KvK: K914 won the castle battle against K830"


@pytest.mark.asyncio
async def test_a_new_channel_or_kingdom_gets_the_fresh_news_at_once_and_old_news_are_not_dug_out():
    world = World()
    await world.choose()
    await world.drawn()
    await world.day_over(1)
    assert await world.run(day_end(1)) == 1
    await world.choose(kvk_post_channel_id=21)
    assert await world.run(after=timedelta(minutes=5)) == 1 and len(world.channels[21].sent) == 1

    # A kingdom without a KvK on record, a server that left, no channel: nothing.
    await world.choose(kingdom_id=555)
    await world.choose(guild_id=2)
    assert await world.run(after=timedelta(minutes=5)) == 0
    await world.choose(kvk_post_channel_id=None)
    assert await world.run(after=timedelta(hours=1)) == 0

    # Weeks after the battle a server picks a channel: it waits for the next draw.
    late = World()
    await late.choose()
    await late.drawn()
    assert await late.run(BATTLE_OVER + timedelta(days=10)) == 0 and late.sent == []


@pytest.mark.asyncio
async def test_news_that_were_not_sent_are_given_back_and_sent_later():
    world = World()
    await world.choose()
    await world.drawn()
    await world.day_over(1)
    world.channels[20].error = aiohttp.ClientError("reset")
    assert await world.run(day_end(1)) == 0
    assert (await world.settings.get_settings(1)).kvk_post_last is None
    world.channels[20].error = None
    assert await world.run(after=RETRY / 2) == 0
    assert await world.run(after=RETRY / 2) == 1

    # The worker is stopped in the middle of a post.
    await world.day_over(2)
    world.channels[20].error = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await world.run(day_end(2))
    assert (await world.settings.get_settings(1)).kvk_post_last == f"{KINGDOM}:{SEASON}:day1"


def test_small_alliances_are_added_up():
    board = {"entries": [{"kingdom": KINGDOM, "score": 10 * n, "tag": f"T{n}"} for n in range(3, 8)]}
    board["entries"] += [{"kingdom": OPPONENT, "score": 999, "tag": "XYZ"}, {"kingdom": KINGDOM, "score": None, "tag": "T7"}]
    assert alliance_shares(KINGDOM, board)[:2] == [("T7", 70, 2), ("T6", 60, 1)]
    assert _alliances_text(KINGDOM, board).splitlines()[-2:] == ["[T5] **50**, 1 player", "2 other alliances **70**, 2 players"]
    assert _alliances_text(KINGDOM, board, "uk").splitlines()[-1] == "Ще 2 альянси **70**, 2 гравці"
    board["entries"].pop(0)
    assert _alliances_text(KINGDOM, board).splitlines()[-1] == "[T4] **40**, 1 player"


def test_the_migration_adds_the_columns_once_and_takes_them_away(tmp_path):
    path = Path(__file__).parents[1] / "alembic/versions/20261223200000_add_kvk_posts.py"
    spec = importlib.util.spec_from_file_location("add_kvk_posts", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")

    def run(step):
        with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            step()
        return {column["name"] for column in inspect(engine).get_columns("guild_configurations")}

    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE guild_configurations (guild_id BIGINT PRIMARY KEY)"))
    added = {"kvk_post_channel_id", "kvk_post_last"}
    assert run(migration.upgrade) == run(migration.upgrade) == {"guild_id"} | added
    assert added <= {column.name for column in GuildConfiguration.__table__.columns}
    assert run(migration.downgrade) == {"guild_id"}
