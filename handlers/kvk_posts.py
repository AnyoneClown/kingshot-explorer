"""Posts the news of the server's KvK in the channel its managers picked in ``/settings``.

A KvK has seven pieces of news: the opponent, each of the five preparation days, and the
winner of the castle battle. The worker posts each one once, when it is known. All of it is
read from ``kvk_seasons``, which the tracker (``services/kvk_tracker.py``) keeps current;
only the comparison under the opponent asks the APIs, once per KvK.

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
from handlers.i18n import plural
from handlers.kvk_text import compact, direct_matchups, escape, fit_embed, ranked_rows, record_lines, shown_name
from handlers.setup_prompts import bot_can_attach, bot_can_post
from handlers.ui import EmbedColors, card_files, render_card, send_nonce, site_view
from services.guild_configuration_service import GuildSettings
from services.kvk_tracker import DRAW, PREP_DAYS, KvkRecord, day_is_decided
from services.ranking_card_renderer import RankedRow, VersusSection, render_versus_card

logger = logging.getLogger(__name__)

# How often the servers' choices and the kept KvK are looked at.
PASS_SECONDS = 5 * 60
# Between two KvKs there is nothing to post: the kept KvK is read this often.
QUIET = timedelta(minutes=30)
# When something that failed (the comparison, a post) is tried again.
RETRY = timedelta(minutes=10)
# After this many incomplete comparisons the opponent is posted with what there is.
DRAW_TRIES = 3
# A day's top is final within an hour of its end. After this long the day is posted without it.
TOP_WAIT = timedelta(hours=3)
# How long after the battle its winner is still news.
RESULT_NEWS = timedelta(days=4)

ALLIANCES_SHOWN = 5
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
        embed = discord.Embed(title=self.title, description="\n".join(self.lines), color=self.color)
        files = card_files(self.card if pictures else None, CARD_FILENAME, self.title)
        for name, text, inline in self.fields if files else [*self.fields, *self.card_fields]:
            embed.add_field(name=name, value=text, inline=inline)
        if files:
            embed.set_image(url=f"attachment://{CARD_FILENAME}")
        return fit_embed(embed), files


def _stamp(moment: datetime, style: str) -> str:
    return f"<t:{int(moment.timestamp())}:{style}>"


def _rows_text(rows: Sequence[RankedRow] | None) -> str:
    if rows is None:
        return "Did not load."
    lines = [
        f"{escape(f'[{row.tag}] {row.name}' if row.tag else row.name, 24)} · {row.shown_value}" for row in rows[:5]
    ]
    return "\n".join(lines) or "Nobody yet."


def _score_line(record: KvkRecord, score: dict[str, Any]) -> str:
    """``K830 **559.87M**, K914 **1.43B**``."""
    return (
        f"K{record.kingdom} **{compact(score.get('points'))}**, "
        f"K{record.opponent} **{compact(score.get('opponentPoints'))}**"
    )


def _has_both(score: dict[str, Any]) -> bool:
    return score.get("points") is not None and score.get("opponentPoints") is not None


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


def _kingdom_text(intel: dict[str, Any]) -> str:
    history = intel.get("kvk_history") or {}
    if not history.get("ok"):
        lines = ["Match history did not load."]
    else:
        lines = record_lines(history["data"]) if history["data"].get("matchCount") else ["No recorded KvK matches yet"]
    if intel.get("grade"):
        lines.insert(0, f"Grade {escape(str(intel['grade']), 4)} on Jeabslist")
    return "\n".join(lines)


async def draw_news(record: KvkRecord, dossier: dict[str, Any], now: datetime) -> News:
    """The opponent, when it starts, and how the two kingdoms compare."""
    kingdom, opponent = record.kingdom, record.opponent
    ours, theirs = dossier.get("kingdom_a") or {}, dossier.get("kingdom_b") or {}
    start = record.prep_start
    rankings = [
        (title, ranked_rows(ours.get(name), value), ranked_rows(theirs.get(name), value))
        for title, name, value in (
            ("Top alliances by power", "alliances", "power"),
            ("Top players by power", "top_power", "score"),
        )
    ]
    return News(
        title=f"KvK: K{kingdom} against K{opponent}",
        lines=[
            f"Preparation {'starts' if now < start else 'started'} {_stamp(start, 'f')}, {_stamp(start, 'R')}",
            f"Castle battle {_stamp(record.battle_at, 'f')}",
            "",
            direct_matchups(kingdom, opponent, _before_this_kvk(dossier.get("head_to_head") or {})),
        ],
        color=EmbedColors.HIGHLIGHT,
        fields=[(f"Kingdom {kingdom}", _kingdom_text(ours), True), (f"Kingdom {opponent}", _kingdom_text(theirs), True)],
        card=await render_card(
            render_versus_card,
            f"Kingdom {kingdom}",
            f"Kingdom {opponent}",
            [VersusSection(title, rows_a=rows_a, rows_b=rows_b) for title, rows_a, rows_b in rankings],
        ),
        card_fields=[
            (f"K{side}: {title.lower()}", _rows_text(rows), False)
            for title, rows_a, rows_b in rankings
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


def _alliances_text(kingdom: int, board: dict[str, Any]) -> str:
    shares = alliance_shares(kingdom, board)
    # One alliance more is named too: "1 other" would take the same line.
    named = len(shares) if len(shares) == ALLIANCES_SHOWN + 1 else ALLIANCES_SHOWN
    lines = [
        f"{escape(f'[{tag}]', 12) if tag else 'Alliance not known'} **{compact(points)}**, {plural(players, 'player')}"
        for tag, points, players in shares[:named]
    ]
    left = shares[named:]
    if left:
        points, players = sum(share[1] for share in left), sum(share[2] for share in left)
        lines.append(f"{plural(len(left), 'other alliance')} **{compact(points)}**, {plural(players, 'player')}")
    return "\n".join(lines)


def _board_rows(side: int, board: dict[str, Any]) -> list[RankedRow]:
    return [
        RankedRow(
            name=shown_name(entry.get("name"), entry.get("playerId")),
            value=entry.get("score"),
            tag=str(entry.get("tag") or ""),
            stand_in=f"ID {entry['playerId']}" if entry.get("playerId") else "",
        )
        for entry in board.get("entries") or []
        if entry.get("kingdom") == side
    ]


async def day_news(record: KvkRecord, day: int) -> News:
    """Who won the day and by how much, how the preparation stands, and who scored."""
    kingdom, opponent, prep = record.kingdom, record.opponent, record.prep or {}
    days = {row["day"]: row for row in prep.get("days") or []}
    leader = days[day].get("leader")
    lines = [_score_line(record, days[day])]
    if day == PREP_DAYS:
        lines += ["", *_preparation_lines(record)]
        lines.append(f"The castle battle is on until {_stamp(record.battle_end, 'f')}")
    else:
        if day > 1 and _has_both(prep):
            lines.append(f"All days so far: {_score_line(record, prep)}")
        won = {side: sum(1 for row in days.values() if row.get("leader") == side) for side in (kingdom, opponent)}
        if day > 1:
            lines.append(f"Days won: K{kingdom} {won[kingdom]}, K{opponent} {won[opponent]}")
    news = News(
        title=f"KvK day {day}: " + (f"K{leader} won" if leader else "a draw"),
        lines=lines,
        color=EmbedColors.SUCCESS if leader == kingdom else EmbedColors.NEUTRAL,
    )
    board = record.boards.get(str(day)) or {}
    if not board.get("entries"):
        return news
    rows = {side: _board_rows(side, board) for side in (kingdom, opponent)}
    title, note = f"Top players of day {day}", "" if board.get("final") else "before the day ended"
    alliances = _alliances_text(kingdom, board)
    if alliances:
        news.fields.append((f"K{kingdom} in the day's top {board.get('ranked') or ''}".rstrip() + ", by alliance", alliances, False))
    news.card = await render_card(
        render_versus_card,
        f"Kingdom {kingdom}",
        f"Kingdom {opponent}",
        [VersusSection(title, note=note, rows_a=rows[kingdom], rows_b=rows[opponent])],
    )
    news.card_fields = [
        (f"K{side}: {title.lower()}" + (f", {note}" if note else ""), _rows_text(rows[side]), False) for side in rows
    ]
    return news


def _preparation_lines(record: KvkRecord) -> list[str]:
    """How the whole preparation ended."""
    prep = record.prep or {}
    lines = []
    if _has_both(prep):
        winner = prep.get("leader")
        lines.append(f"Preparation: {_score_line(record, prep)}")
        if winner:
            days = sum(1 for row in prep.get("days") or [] if row.get("leader") == winner)
            lines.append(f"K{winner} won it" + (f", {days} of {PREP_DAYS} days" if days else ""))
    return lines


# ------------------------------------------------------------------ the battle


def result_news(record: KvkRecord) -> News:
    """Who won the castle battle."""
    winner = record.winner
    loser = record.opponent if winner == record.kingdom else record.kingdom
    lines = []
    if record.attack_side is not None:
        attacked = winner == record.attack_side
        lines.append(f"K{winner} attacked and took the castle" if attacked else f"K{winner} defended its castle")
    lines += _preparation_lines(record)
    if record.next_draw is not None:
        lines += ["", f"The next opponent is drawn around {_stamp(record.next_draw, 'D')}"]
    return News(
        title=f"KvK: K{winner} won the castle battle against K{loser}",
        lines=lines,
        color=EmbedColors.SUCCESS if winner == record.kingdom else EmbedColors.NEUTRAL,
    )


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
        built = await self._build(record, news, marker, now) if due else None
        if built is None:
            return 0
        posted = 0
        for channel, settings in due:
            # Whatever stops the post now, it is tried again later, not at every pass.
            self._retry_at[settings.guild_id] = now + RETRY
            if await self._post(channel, settings, built, marker):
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

    async def _build(self, record: KvkRecord, news: str, marker: str, now: datetime) -> News | None:
        """The post, or None while what it tells is not known yet."""
        if news == THE_RESULT:
            return result_news(record) if record.winner is not None else None
        if news == THE_DRAW:
            return await self._build_draw(record, marker, now)
        day = int(news.removeprefix("day"))
        if not day_is_decided(record.prep, day):
            return None
        board = record.boards.get(str(day)) or {}
        if not board.get("final") and now < record.day_ends()[day - 1] + TOP_WAIT:
            return None
        return await day_news(record, day)

    async def _build_draw(self, record: KvkRecord, marker: str, now: datetime) -> News | None:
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
        return await draw_news(record, dossier, now)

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
                view=site_view("KvK on the site", f"/s/{guild_id}/kvk"),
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
