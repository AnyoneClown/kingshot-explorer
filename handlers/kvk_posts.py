"""Posts the news of the server's KvK in the channel its managers picked in ``/settings``.

A KvK has seven pieces of news: the opponent, each of the five preparation days, and the
winner of the castle battle. The fifth day ends as the battle begins, so its post says that the
battle is on. The worker posts each one once, when it is known, in the server's language
(``post_locale``). All of it is read from ``kvk_seasons``, which the tracker
(``services/kvk_tracker.py``) keeps current; only the comparison under the opponent asks the
APIs, once per KvK.

At any moment one piece of news is fresh and the ones before it are old: a server that picks
its channel in the middle of a KvK, or a worker that was down for two days, gets the fresh
one and no pile of what was missed.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import aiohttp
import discord

from config.logging_config import describe_error
from handlers.i18n import plural, plural_uk, tr, tr_count
from handlers.kvk_text import (
    compact,
    direct_matchups,
    escape,
    fit_embed,
    has_both,
    preparation_line,
    ranked_rows,
    record_lines,
    result_lines,
    score_line,
    shown_name,
    stamp,
)
from handlers.setup_prompts import bot_can_attach, bot_can_post
from handlers.ui import EmbedColors, card_files, open_on_site, render_card, send_nonce, site_view
from services.guild_configuration_service import GuildSettings
from services.kvk_tracker import DRAW, PREP_DAYS, KvkRecord, day_is_decided
from services.ranking_card_renderer import RankedRow, VersusSection, render_versus_card
from services.translation_languages import post_locale

logger = logging.getLogger(__name__)

# How often the servers' choices and the kept KvK are looked at.
PASS_SECONDS = 5 * 60
# Between two KvKs there is nothing to post: the kept KvK is read this often.
QUIET = timedelta(minutes=30)
# When something that failed (the comparison, a post) is tried again.
RETRY = timedelta(minutes=10)
# After this many incomplete comparisons the opponent is posted with what there is.
DRAW_TRIES = 3
# A day's top is final within an hour of its end. After this long the day is posted without it;
# the last day does not wait: its post says that the battle is on.
TOP_WAIT = timedelta(hours=3)
# How long after the battle its winner is still news.
RESULT_NEWS = timedelta(days=4)

ALLIANCES_SHOWN = 3
CARD_FILENAME = "kvk-news.png"
NO_MENTIONS = discord.AllowedMentions.none()

THE_DRAW, THE_RESULT = "draw", "result"


def fresh_news(record: KvkRecord, now: datetime) -> tuple[str | None, datetime | None]:
    """(``draw``, ``day1`` to ``day5`` or ``result``, until when it is the newest); None when
    there is no news now."""
    draw, day_ends, over = record.stage_time(DRAW), record.day_ends(), record.battle_end
    if record.opponent is None or draw is None or over is None or not day_ends or now < draw:
        return None, None
    if now >= over:
        until = over + RESULT_NEWS
        return (THE_RESULT, until) if now < until else (None, None)
    closed = sum(1 for end in day_ends if end <= now)
    return (f"day{closed}" if closed else THE_DRAW), (over if closed == len(day_ends) else day_ends[closed])


@dataclass
class News:
    """One post, before it is known whether its channel takes pictures."""

    title: str
    lines: list[str]
    color: discord.Color
    # (name, text, beside the one before it)
    fields: list[tuple[str, str, bool]] = field(default_factory=list)
    card: bytes | None = None
    # What the card shows, as fields for a channel without it.
    card_fields: list[tuple[str, str, bool]] = field(default_factory=list)

    def message(self, *, pictures: bool) -> tuple[discord.Embed, list[discord.File]]:
        embed = discord.Embed(title=self.title, description="\n".join(self.lines) or None, color=self.color)
        files = card_files(self.card if pictures else None, CARD_FILENAME, self.title)
        for name, text, inline in self.fields if files else [*self.fields, *self.card_fields]:
            embed.add_field(name=name, value=text, inline=inline)
        if files:
            embed.set_image(url=f"attachment://{CARD_FILENAME}")
        return fit_embed(embed), files


def _rows_text(rows: Sequence[RankedRow] | None, locale) -> str:
    if rows is None:
        return tr(locale, "Did not load.", "Не завантажилося.")
    lines = [
        f"{escape(f'[{row.tag}] {row.name}' if row.tag else row.name, 24)} **{row.shown_value}**" for row in rows[:5]
    ]
    return "\n".join(lines) or tr(locale, "Nobody yet.", "Поки що нікого.")


# ------------------------------------------------------------------ the draw


def _before_this_kvk(head_to_head: dict[str, Any]) -> dict[str, Any]:
    """The kingdoms' meetings as ``direct_matchups`` takes them. kingshot.net may list the KvK
    that was just drawn already: without a result it is no meeting yet."""
    data = head_to_head.get("data") or {}
    recent, count = list(data.get("recent") or []), data.get("match_count") or 0
    if recent and not {recent[0].get("castleResult"), recent[0].get("prepResult")} & {"win", "loss"}:
        recent, count = recent[1:], count - 1
    return {
        "available": bool(head_to_head.get("ok")),
        "kingdom_a": {**(data.get("kingdom_a") or {}), "matchCount": count},
        "matches": recent,
    }


def _kingdom_text(intel: dict[str, Any], locale) -> str:
    history = intel.get("kvk_history") or {}
    if not history.get("ok"):
        return tr(locale, "Match history did not load.", "Історія матчів не завантажилася.")
    if not history["data"].get("matchCount"):
        return tr(locale, "No recorded KvK matches yet", "Записаних матчів KvK ще немає")
    return "\n".join(record_lines(history["data"], locale))


async def draw_news(record: KvkRecord, dossier: dict[str, Any], now: datetime, locale=None) -> News:
    """The opponent, when it starts, and how the two kingdoms compare."""
    kingdom, opponent = record.kingdom, record.opponent
    ours, theirs = dossier.get("kingdom_a") or {}, dossier.get("kingdom_b") or {}
    start, battle = record.prep_start, stamp(record.battle_at, "f")
    begins = f"{stamp(start, 'f')}, {stamp(start, 'R')}"
    # The heading on the picture, which is in English, and the one of the same rows as text.
    rankings = [
        (title, heading, ranked_rows(ours.get(name), value), ranked_rows(theirs.get(name), value))
        for title, heading, name, value in (
            (
                "Top alliances by power",
                tr(locale, "top alliances by power", "найсильніші альянси"),
                "alliances",
                "power",
            ),
            ("Top players by power", tr(locale, "top players by power", "найсильніші гравці"), "top_power", "score"),
        )
    ]
    return News(
        title=tr(locale, f"KvK: K{kingdom} against K{opponent}", f"KvK: K{kingdom} проти K{opponent}"),
        lines=[
            tr(locale, f"Preparation starts {begins}", f"Підготовка починається {begins}")
            if now < start
            else tr(locale, f"Preparation started {begins}", f"Підготовка почалася {begins}"),
            tr(locale, f"Castle battle {battle}", f"Битва за замок {battle}"),
            "",
            direct_matchups(kingdom, opponent, _before_this_kvk(dossier.get("head_to_head") or {}), locale),
        ],
        color=EmbedColors.HIGHLIGHT,
        fields=[
            (tr(locale, f"Kingdom {side}", f"Королівство {side}"), _kingdom_text(intel, locale), True)
            for side, intel in ((kingdom, ours), (opponent, theirs))
        ],
        card=await render_card(
            render_versus_card,
            f"Kingdom {kingdom}",
            f"Kingdom {opponent}",
            [VersusSection(title, rows_a=rows_a, rows_b=rows_b) for title, _, rows_a, rows_b in rankings],
        ),
        card_fields=[
            (f"K{side}: {heading}", _rows_text(rows, locale), False)
            for _, heading, rows_a, rows_b in rankings
            for side, rows in ((kingdom, rows_a), (opponent, rows_b))
        ],
    )


# ------------------------------------------------------------ a preparation day


def alliance_shares(kingdom: int, board: dict[str, Any]) -> list[tuple[str, int, int]]:
    """(tag, points, players) of the kingdom's alliances in a day's top, the largest first.
    A player whose alliance is not known is under an empty tag."""
    shares: dict[str, tuple[int, int]] = {}
    for entry in board.get("entries") or []:
        if entry.get("kingdom") == kingdom:
            tag = str(entry.get("tag") or "")
            points, players = shares.get(tag, (0, 0))
            shares[tag] = (points + (entry.get("score") or 0), players + 1)
    return sorted(((tag, *share) for tag, share in shares.items()), key=lambda share: -share[1])


def _alliances_text(kingdom: int, board: dict[str, Any], locale=None) -> str:
    shares = alliance_shares(kingdom, board)
    # One alliance more is named too: "1 other" would take the same line.
    named = len(shares) if len(shares) == ALLIANCES_SHOWN + 1 else ALLIANCES_SHOWN

    def line(name: str, points: int, players: int) -> str:
        count = tr_count(locale, players, ("player", "players"), ("гравець", "гравці", "гравців"))
        return f"{name} **{compact(points)}**, {count}"

    unknown = tr(locale, "Alliance not known", "Альянс невідомий")
    lines = [line(escape(f"[{tag}]", 12) if tag else unknown, *share) for tag, *share in shares[:named]]
    left = shares[named:]
    if left:
        others = tr(
            locale,
            plural(len(left), "other alliance"),
            f"Ще {plural_uk(len(left), 'альянс', 'альянси', 'альянсів')}",
        )
        lines.append(line(others, sum(share[1] for share in left), sum(share[2] for share in left)))
    return "\n".join(lines)


def _board_rows(side: int, board: dict[str, Any]) -> list[RankedRow]:
    return [
        RankedRow(
            name=shown_name(entry.get("name"), entry.get("playerId")),
            value=entry.get("score"),
            tag=str(entry.get("tag") or ""),
        )
        for entry in board.get("entries") or []
        if entry.get("kingdom") == side
    ]


def _day_text(record: KvkRecord, day: int, locale) -> News:
    """Who won the day and by how much, and who leads the preparation."""
    kingdom, prep = record.kingdom, record.prep or {}
    days = {row["day"]: row for row in prep["days"]}
    leader, points = days[day].get("leader"), _larger_first(days[day])
    if leader:
        title = tr(
            locale,
            f"KvK day {day}: K{leader} won, {points[0]} to {points[1]}",
            f"День {day} KvK: виграло K{leader}, {points[0]} проти {points[1]}",
        )
    else:
        title = tr(locale, f"KvK day {day}: a draw, {points[0]} each", f"День {day} KvK: нічия, по {points[0]}")
    lines = []
    # Of the first day there is nothing more to add up.
    if day > 1 and has_both(prep):
        ahead, behind = _larger_first(prep)
        if prep.get("leader"):
            lines.append(
                tr(
                    locale,
                    f"K{prep['leader']} leads the preparation, **{ahead}** to **{behind}**",
                    f"У підготовці веде K{prep['leader']}, **{ahead}** проти **{behind}**",
                )
            )
        else:
            lines.append(tr(locale, f"The preparation is level, **{ahead}** each", f"У підготовці порівну, по **{ahead}**"))
    if day > 1:
        won = ", ".join(
            f"K{side} {sum(1 for row in days.values() if row.get('leader') == side)}" for side in (kingdom, record.opponent)
        )
        lines.append(tr(locale, f"Days won: {won}", f"Виграні дні: {won}"))
    return News(title=title, lines=lines, color=EmbedColors.SUCCESS if leader == kingdom else EmbedColors.NEUTRAL)


def _larger_first(score: dict[str, Any]) -> tuple[str, str]:
    """Both sides' points, the leader's first."""
    larger, smaller = sorted((score["points"], score["opponentPoints"]), reverse=True)
    return compact(larger), compact(smaller)


def _battle_text(record: KvkRecord, locale) -> News:
    """The castle battle is on: who attacks, until when, and how the preparation ended."""
    kingdom, opponent, attacker = record.kingdom, record.opponent, record.attack_side
    if attacker is None:
        title = tr(
            locale,
            f"The castle battle is on: K{kingdom} against K{opponent}",
            f"Триває битва за замок: K{kingdom} проти K{opponent}",
        )
    else:
        defender = opponent if attacker == kingdom else kingdom
        title = tr(
            locale,
            f"The castle battle is on: K{attacker} attacks, K{defender} defends",
            f"Триває битва за замок: K{attacker} атакує, K{defender} захищається",
        )
    ends = f"{stamp(record.battle_end, 'f')}, {stamp(record.battle_end, 'R')}"
    last_day = next(row for row in record.prep["days"] if row["day"] == PREP_DAYS)
    score = score_line(record, last_day)
    lines = [
        tr(locale, f"It ends {ends}", f"Закінчиться {ends}"),
        preparation_line(record, locale),
        tr(locale, f"Day {PREP_DAYS}: {score}", f"День {PREP_DAYS}: {score}"),
    ]
    return News(title=title, lines=[line for line in lines if line], color=EmbedColors.HIGHLIGHT)


async def day_news(record: KvkRecord, day: int, locale=None) -> News:
    """A finished day of the preparation with its top players; after the last one, the battle."""
    kingdom, opponent = record.kingdom, record.opponent
    news = _battle_text(record, locale) if day == PREP_DAYS else _day_text(record, day, locale)
    board = record.boards.get(str(day)) or {}
    if not board.get("entries"):
        return news
    alliances = _alliances_text(kingdom, board, locale) if day != PREP_DAYS else ""
    if alliances:
        size = board.get("ranked")
        heading = tr(
            locale,
            f"K{kingdom}'s points by alliance, from the day's top" + (f" {size}" if size else ""),
            f"Очки K{kingdom} за альянсами, з " + (f"топ-{size} дня" if size else "топу дня"),
        )
        news.fields.append((heading, alliances, False))
    rows = {side: _board_rows(side, board) for side in (kingdom, opponent)}
    final = bool(board.get("final"))
    news.card = await render_card(
        render_versus_card,
        f"Kingdom {kingdom}",
        f"Kingdom {opponent}",
        [
            VersusSection(
                f"Top players of day {day}",
                note="" if final else "before the day ended",
                rows_a=rows[kingdom],
                rows_b=rows[opponent],
            )
        ],
    )
    heading = tr(locale, f"top players of day {day}", f"найкращі гравці дня {day}")
    if not final:
        heading += tr(locale, ", before the day ended", ", ще до його кінця")
    news.card_fields = [(f"K{side}: {heading}", _rows_text(rows[side], locale), False) for side in rows]
    return news


# ------------------------------------------------------------------ the battle


def result_news(record: KvkRecord, locale=None) -> News:
    """Who won the castle battle."""
    winner = record.winner
    loser = record.opponent if winner == record.kingdom else record.kingdom
    lines = result_lines(record, locale)
    if record.next_draw is not None:
        day = stamp(record.next_draw, "D")
        lines += [
            "",
            tr(locale, f"The next opponent is drawn around {day}", f"Жеребкування наступного суперника: приблизно {day}"),
        ]
    return News(
        title=tr(
            locale,
            f"KvK: K{winner} won the castle battle against K{loser}",
            f"KvK: K{winner} виграло битву за замок проти K{loser}",
        ),
        lines=lines,
        color=EmbedColors.SUCCESS if winner == record.kingdom else EmbedColors.NEUTRAL,
    )


async def write_news(record: KvkRecord, news: str, dossier: dict[str, Any], now: datetime, locale) -> News:
    """The post about one piece of news in one language."""
    if news == THE_RESULT:
        return result_news(record, locale)
    if news == THE_DRAW:
        return await draw_news(record, dossier, now, locale)
    return await day_news(record, _day_of(news), locale)


def _day_of(news: str) -> int:
    return int(news.removeprefix("day"))


# ------------------------------------------------------------------ the worker's loop


class KvkPostHandler:
    """Posts each piece of KvK news once in every server that picked a channel. Runs in the worker."""

    def __init__(
        self,
        client,
        guild_configuration_service,
        store,
        dossier_service,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self._client = client
        self._guild_config_service = guild_configuration_service
        self._store = store
        self._dossiers = dossier_service
        self._clock = clock
        # Kingdom -> the marker of its fresh news (None: there is none), and until when that holds.
        self._known: dict[int, tuple[str | None, datetime]] = {}
        # Server -> when posting there is tried again.
        self._retry_at: dict[int, datetime] = {}
        # Marker -> incomplete comparisons so far, and when the next one is asked for.
        self._incomplete: dict[str, tuple[int, datetime]] = {}
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="worker-kvk-posts")

    async def stop(self, timeout: float = 5.0) -> None:
        """Stop; a server whose news was on its way gets it after the next start."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            await asyncio.wait({self._task}, timeout=timeout)

    async def _run(self) -> None:
        while True:
            await self.run_once()
            await asyncio.sleep(PASS_SECONDS)

    async def run_once(self) -> int:
        """One pass over the servers that picked a channel; returns how many posts were made."""
        try:
            guilds = {guild.id: guild for guild in self._client.guilds}
            places: dict[int, list[GuildSettings]] = {}
            for settings in await self._guild_config_service.list_all():
                if settings.kingdom_id and settings.kvk_post_channel_id and settings.guild_id in guilds:
                    places.setdefault(settings.kingdom_id, []).append(settings)
        except Exception:
            logger.exception("Could not read where KvK news are posted")
            return 0
        self._known = {kingdom: known for kingdom, known in self._known.items() if kingdom in places}
        posted = 0
        for kingdom, servers in places.items():
            try:
                posted += await self._tell(kingdom, [(guilds[settings.guild_id], settings) for settings in servers])
            except Exception:
                logger.exception("Could not post the KvK news of kingdom %s", kingdom)
        return posted

    async def _tell(self, kingdom: int, servers: list[tuple[Any, GuildSettings]]) -> int:
        now = self._clock()
        marker, until = self._known.get(kingdom, (None, now))
        if now < until and (marker is None or all(settings.kvk_post_last == marker for _, settings in servers)):
            return 0
        record = await self._store.newest(kingdom)
        news, until = fresh_news(record, now) if record is not None else (None, None)
        if news is None:
            self._known[kingdom] = (None, now + QUIET)
            return 0
        # The kingdom is in it: after a change of kingdom the new one's news are due.
        marker = f"{kingdom}:{record.season}:{news}"
        self._known[kingdom] = (marker, until)
        due = [
            (channel, settings)
            for guild, settings in servers
            if settings.kvk_post_last != marker
            and now >= self._retry_at.get(settings.guild_id, now)
            and (channel := self._open_channel(guild, settings)) is not None
        ]
        dossier = await self._material(record, news, marker, now) if due else None
        if dossier is None:
            return 0
        built: dict[str, News] = {}
        posted = 0
        for channel, settings in due:
            locale = post_locale(settings)
            if locale not in built:
                built[locale] = await write_news(record, news, dossier, now, locale)
            # Whatever stops the post now, it is tried again later, not at every pass.
            self._retry_at[settings.guild_id] = now + RETRY
            if await self._post(channel, settings, built[locale], marker):
                posted += 1
                self._retry_at.pop(settings.guild_id, None)
        return posted

    def _open_channel(self, guild, settings: GuildSettings):
        channel = guild.get_channel(settings.kvk_post_channel_id)
        if channel is None or not bot_can_post(channel):
            # ``/settings`` says so to the managers; the news waits for a channel that works.
            logger.info("The channel for KvK news in guild %s is closed to the bot", guild.id)
            return None
        return channel

    async def _material(
        self, record: KvkRecord, news: str, marker: str, now: datetime
    ) -> dict[str, Any] | None:
        """What the post needs besides the record: the comparison under the opponent, else
        nothing. None while what the post tells is not known yet."""
        if news == THE_RESULT:
            return {} if record.winner is not None else None
        if news == THE_DRAW:
            return await self._comparison(record, marker, now)
        day = _day_of(news)
        if not day_is_decided(record.prep, day):
            return None
        final = (record.boards.get(str(day)) or {}).get("final")
        # The fifth day ends as the battle begins: that is not held back for the day's top.
        if day != PREP_DAYS and not final and now < record.day_ends()[day - 1] + TOP_WAIT:
            return None
        return {}

    async def _comparison(self, record: KvkRecord, marker: str, now: datetime) -> dict[str, Any] | None:
        tries, again_at = self._incomplete.get(marker, (0, now))
        if now < again_at:
            return None
        dossier = await self._dossiers.build_dossier(record.kingdom, record.opponent)
        sides = (dossier.get("kingdom_a") or {}, dossier.get("kingdom_b") or {})
        loaded = all((side.get(name) or {}).get("ok") for side in sides for name in ("alliances", "kvk_history"))
        if not loaded and tries + 1 < DRAW_TRIES:
            self._incomplete[marker] = (tries + 1, now + RETRY)
            return None
        self._incomplete.pop(marker, None)
        return dossier

    async def _post(self, channel, settings: GuildSettings, news: News, marker: str) -> bool:
        guild_id, seen = settings.guild_id, settings.kvk_post_last
        embed, files = news.message(pictures=bot_can_attach(channel))
        # Claimed before posting, as the alliance notices are: another worker must not post it too.
        if not await self._guild_config_service.claim_kvk_post(guild_id, seen, marker):
            return False
        try:
            await channel.send(
                embed=embed,
                files=files,
                view=site_view(open_on_site(post_locale(settings)), f"/s/{guild_id}/kvk"),
                allowed_mentions=NO_MENTIONS,
                nonce=send_nonce("kvk", guild_id, channel.id, marker),
            )
        except BaseException as error:
            # Give it back, also when the worker is being stopped.
            await self._guild_config_service.claim_kvk_post(guild_id, marker, seen)
            if not isinstance(error, (discord.HTTPException, aiohttp.ClientError, OSError, TimeoutError)):
                raise
            logger.warning("Could not post KvK news in guild %s: %s", guild_id, describe_error(error))
            return False
        logger.info("Posted KvK news %s in guild %s", marker, guild_id)
        return True
