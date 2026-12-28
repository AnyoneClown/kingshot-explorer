"""KvK details from Jeabslist (jeabslist.com), kept for the kingdoms servers play in.

The record of every KvK a kingdom fought comes from ``services/kvk_service.py``. This module
adds what that record lacks:

- the pairing and the times of the seven stages, from the draw on, days before the battle;
- both sides' preparation points per day and in total;
- the personal top of each preparation day;
- the winner of the castle battle, as soon as it is decided.

``KvkTracker`` runs in the worker (``worker.py``) and saves these in ``kvk_seasons`` for
every kingdom a server has set (``guild_configurations.kingdom_id``). ``KvkDetails`` reads
them back for ``/kvk`` and the site, and asks the API itself for any other kingdom. A season
is matched to a row of the record by the day of the castle battle.

Every read here is of what the API has stored: asking more often brings nothing newer. All
kingdoms share one request for the pairs, and one request per kingdom and hour brings the
points, the days and the running day's top together. docs/game-data-api.md has the budget.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, UTC
from typing import Any
from collections.abc import Awaitable, Callable, Iterable

from sqlalchemy import select

from db.models import GuildConfiguration, KvkSeason
from services.left_guilds import bot_has_left
from services.transactions import run_db_operation

logger = logging.getLogger(__name__)

PREP_DAYS = 5
# The stage boundaries the API sends (``stage_ts``): matchmaking (three, the last is the
# draw), preparation start, castle battle start, castle battle end, event end.
DRAW, PREP_START, BATTLE_START, BATTLE_END, EVENT_END = 2, 3, 4, 5, 6
STAGE_COUNT = 7
# The same boundaries as seconds from the battle's start. They were equal in every season
# checked (22 and 24), so an answer that has only the battle's time gives them all.
STAGE_OFFSETS = (-727_200, -640_800, -554_400, -468_000, 0, 43_200, 223_200)
# A KvK is fought every four weeks.
KVK_STEP = timedelta(days=28)

PASS_SECONDS = 15 * 60
# The pairs of all kingdoms: often from the draw to the end of the event, else to notice a
# season that starts off its usual day.
PAIRINGS_KVK = timedelta(hours=1)
PAIRINGS_IDLE = timedelta(hours=6)
# A kingdom the list of all pairs does not have is asked for by its number this often.
PAIRING_ABSENT = timedelta(hours=24)
# During preparation: the points, the days and the running day's top, in one answer.
PREP_EVERY = timedelta(hours=1)
# What is final only some time after its end (a day's top, the battle's winner): asked for
# hourly on the first day, daily for a week after the event, and once when that is over.
RETRY_FIRST_DAY = timedelta(hours=1)
RETRY_LATER = timedelta(hours=24)
RETRY_UNTIL = timedelta(days=7)
# The preparation ends as the castle battle starts, and the post about the battle waits for the
# last day's points: for this long after that end they are asked for at every pass.
LAST_DAY_RUSH = timedelta(hours=3)
# Players of each side a page shows from a day's top, and all that is kept of the opponent's.
# Of the kingdom's own players everybody in it is kept: the KvK news add them up by alliance.
TOP_PER_SIDE = 10
# The worker writes every followed kingdom at least every six hours. A KvK that is not over and
# was not written for this long is of a kingdom nobody follows any more: the API knows better.
LEFT_BEHIND = timedelta(hours=7)
# ``KvkDetails`` keeps the API's answer for a kingdom nobody follows this long.
ANSWER_CACHE_SECONDS = 10 * 60
# After a failed request the kingdom is left alone this long, then asked for again.
ANSWER_FAILED_SECONDS = 60
ANSWER_CACHE_SIZE = 256
# ``/kvk`` does not wait longer for these details: they are an extra, and an answer that
# comes later is kept for the next time. The site's copy is kept for half an hour, so its
# job waits longer (``handlers/game_site_jobs.py``).
ANSWER_WAIT_SECONDS = 5.0


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    return None


def _time(value: Any) -> datetime | None:
    seconds = _int(value)
    if seconds is None or seconds <= 0:
        return None
    return datetime.fromtimestamp(seconds, UTC)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value is not None else None


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads(text: str | None, default: Any) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except ValueError:
        return default


# ------------------------------------------------------------------ parsing


@dataclass
class Matchup:
    """One kingdom's pairing in one season, as far as one answer tells it."""

    kingdom: int
    season: int
    opponent: int | None = None
    group_id: int | None = None
    attack_side: int | None = None
    winner: int | None = None
    stage_times: list[int] = field(default_factory=list)
    observed_at: datetime | None = None
    prep: dict[str, Any] | None = None
    prep_observed_at: datetime | None = None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rows(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _stage_times(stamps: Any, battle: Any) -> list[int]:
    """The seven stage times; from the battle's time when the answer does not have them all."""
    times = [_int(stamp) for stamp in stamps] if isinstance(stamps, list) else []
    if len(times) == STAGE_COUNT and all(times):
        return times
    start = _int(battle)
    return [start + offset for offset in STAGE_OFFSETS] if start else []


def _score(kingdom: int, opponent: int, ours: Any, theirs: Any, leader: Any) -> dict[str, Any]:
    """Both sides' points and who leads. Nothing on either side means the API has no reading yet."""
    points, opponent_points = _int(ours), _int(theirs)
    if not points and not opponent_points:
        return {"points": None, "opponentPoints": None, "leader": None}
    ahead = _int(leader) or None
    if points is not None and opponent_points is not None:
        ahead = None if points == opponent_points else kingdom if points > opponent_points else opponent
    return {"points": points, "opponentPoints": opponent_points, "leader": ahead}


def _prep(score: dict[str, Any], days: list[dict[str, Any]], day_ends: list[int]) -> dict[str, Any] | None:
    """What ``kvk_seasons.prep`` holds, or None without any points."""
    if score["points"] is None and score["opponentPoints"] is None and not days:
        return None
    known = score["points"] is not None and score["opponentPoints"] is not None
    return {
        **score,
        "margin": abs(score["points"] - score["opponentPoints"]) if known else None,
        "days": days,
        "dayEnds": day_ends,
    }


def parse_matchup(kingdom: int, data: Any) -> Matchup | None:
    """The kingdom's pair in an answer of ``/kvk/matchups``, or None when it is not in it.

    The season is said once, above the rows. A row with one kingdom is a KvK that kingdom
    sits out. Of the preparation it has the totals only.
    """
    season = _int(_dict(data).get("season"))
    if season is None:
        return None
    for row in _rows(data.get("matchups")):
        kids = [_int(kid) for kid in row["kingdoms"]] if isinstance(row.get("kingdoms"), list) else []
        if kingdom not in kids:
            continue
        opponent = next((kid for kid in kids if kid and kid != kingdom), None)
        reading = _dict(row.get("prep"))
        points = _dict(reading.get("points"))
        prep = None
        if opponent:
            score = _score(
                kingdom, opponent, points.get(str(kingdom)), points.get(str(opponent)), reading.get("leader")
            )
            prep = _prep(score, [], [])
        # The row names a winner only once the season's results are out.
        winner = _int(row.get("battle_winner")) if data.get("results_published") is True else None
        return Matchup(
            kingdom=kingdom,
            season=season,
            opponent=opponent,
            group_id=_int(row.get("group_id")),
            winner=winner if winner in kids else None,
            stage_times=_stage_times(row.get("stage_ts"), row.get("battle_ts")),
            observed_at=_time(row.get("observed_at")),
            prep=prep,
            prep_observed_at=_time(reading.get("observed_at")),
        )
    return None


def parse_prep(kingdom: int, data: Any) -> Matchup | None:
    """The season of an answer of ``/kingdoms/{kid}/kvk/prep``: points in total and by day, the attacker."""
    data = _dict(data)
    season, opponent = _int(data.get("season")), _int(data.get("opponent_kid"))
    if season is None or not opponent or _int(data.get("kid")) not in (None, kingdom):
        return None
    observed_at = _time(data.get("observed_at"))
    totals = _dict(data.get("totals"))
    days, day_ends = [], []
    for row in _rows(data.get("days")):
        day, points = _int(row.get("stage")), _dict(row.get("points"))
        if day is None:
            continue
        closes_at = _time(row.get("closes_at"))
        if closes_at is not None:
            day_ends.append(_int(row["closes_at"]))
        score = _score(kingdom, opponent, points.get("kid"), points.get("opponent"), row.get("leader_kid"))
        if score["points"] is None and score["opponentPoints"] is None:
            continue
        # A day still running, or last read before it closed, is not won by anybody.
        read_early = observed_at is not None and closes_at is not None and observed_at < closes_at
        if read_early or row.get("partial"):
            score["leader"] = None
        days.append({"day": day, **score})
    days.sort(key=lambda day: day["day"])
    return Matchup(
        kingdom=kingdom,
        season=season,
        opponent=opponent,
        attack_side=_attack_side(kingdom, opponent, data, observed_at),
        stage_times=_stage_times(None, data.get("battle_ts")),
        prep=_prep(
            _score(kingdom, opponent, totals.get("kid"), totals.get("opponent"), data.get("leader_kid")),
            days,
            sorted(day_ends),
        ),
        prep_observed_at=observed_at,
    )


def _attack_side(kingdom: int, opponent: int, data: dict[str, Any], observed_at: datetime | None) -> int | None:
    """Who attacks: the kingdom that does not host the battle. The winner of the preparation
    attacks, so before its end a host in the answer could only be a guess."""
    prep_end = _time(data.get("prep_end"))
    over = bool(_int(data.get("prep_winner_kid"))) or (
        observed_at is not None and prep_end is not None and observed_at >= prep_end
    )
    host = _int(data.get("battle_host_kid"))
    if not over or host not in (kingdom, opponent):
        return None
    return opponent if host == kingdom else kingdom


def parse_older_seasons(kingdom: int, data: Any) -> list[Matchup]:
    """The other seasons an answer of ``/kingdoms/{kid}/kvk/prep`` lists, with their totals only."""
    older = []
    for row in _rows(_dict(data).get("seasons")):
        season, opponent = _int(row.get("season")), _int(row.get("opponent_kid"))
        if season is None or not opponent or season == _int(data.get("season")):
            continue
        score = _score(kingdom, opponent, row.get("points"), row.get("opponent_points"), None)
        older.append(
            Matchup(
                kingdom=kingdom,
                season=season,
                opponent=opponent,
                stage_times=_stage_times(None, row.get("battle_ts")),
                prep=_prep(score, [], []),
            )
        )
    return older


def parse_board(kingdom: int, opponent: int, day: int, raw: Any) -> dict[str, Any] | None:
    """A day's top as ``kvk_seasons.boards`` keeps it, or None when it is empty or not this day's.

    The API ranks the players of both kingdoms together, up to 200. All of the kingdom's own
    are kept and the first ten of the opponent's, however far down the weaker side's are.
    """
    raw = _dict(raw)
    sides = [_int(kid) for kid in raw["kids"]] if isinstance(raw.get("kids"), list) else [kingdom, opponent]
    if _int(raw.get("day")) not in (None, day) or not {kingdom, opponent} <= set(sides):
        return None
    ranked = [row for row in _rows(raw.get("entries")) if _int(row.get("rank")) is not None]
    ranked.sort(key=lambda row: _int(row["rank"]))
    entries = []
    opponents = 0
    for row in ranked:
        side = _int(row.get("kingdom_id"))
        if side not in (kingdom, opponent) or (side == opponent and opponents >= TOP_PER_SIDE):
            continue
        opponents += side == opponent
        entry = {"rank": _int(row["rank"]), "kingdom": side, "score": _int(row.get("score"))}
        # A player the API has not linked yet has no Governor ID, name or tag.
        for name, given in (("playerId", "player_id"), ("name", "name"), ("tag", "alliance")):
            if row.get(given):
                entry[name] = str(row[given])
        entries.append(entry)
    if not entries:
        return None
    return {
        "capturedAt": _iso(_time(raw.get("captured_at"))),
        "final": raw.get("final") is True,
        # How long the API's list was: 200 rows, in older seasons 100.
        "ranked": len(ranked),
        "entries": entries,
    }


def parse_result(record: KvkRecord, data: Any) -> Matchup | None:
    """The decided castle battle of this KvK in an answer of ``/kingdoms/{kid}/kvk``.

    A row's time is the battle's start, its day, or the moment the castle fell, so days are
    compared. The same two kingdoms do not meet twice within weeks: a day off is no other KvK.
    """
    battle = record.battle_at
    for row in _rows(_dict(data).get("matches")):
        fought = _time(row.get("ts"))
        if battle is None or fought is None or _int(row.get("opponent_kingdom_id")) != record.opponent:
            continue
        if abs((fought.date() - battle.date()).days) > 1:
            continue
        pair = (record.kingdom, record.opponent)
        winner, prep_winner = _int(row.get("battle_winner")), _int(row.get("prep_winner"))
        if row.get("decided") is not True or winner not in pair:
            return None
        return Matchup(
            kingdom=record.kingdom,
            season=record.season,
            winner=winner,
            # Whoever wins the preparation attacks.
            attack_side=prep_winner if record.attack_side is None and prep_winner in pair else None,
        )
    return None


# ------------------------------------------------------------------ what is kept


@dataclass
class KvkRecord:
    """A ``kvk_seasons`` row, or a season read from the API and not kept."""

    kingdom: int
    season: int
    opponent: int | None = None
    attack_side: int | None = None
    winner: int | None = None
    stage_times: list[int] = field(default_factory=list)
    prep: dict[str, Any] | None = None
    prep_observed_at: datetime | None = None
    boards: dict[str, dict[str, Any]] = field(default_factory=dict)
    observed_at: datetime | None = None
    updated_at: datetime | None = None  # of the row; None when the season is not kept

    @classmethod
    def from_row(cls, row: KvkSeason) -> KvkRecord:
        return cls(
            kingdom=row.kingdom,
            season=row.season,
            opponent=row.opponent,
            attack_side=row.attack_side,
            winner=row.winner,
            stage_times=[int(value) for value in _loads(row.stage_times, []) if _int(value) is not None],
            prep=_loads(row.prep, None),
            prep_observed_at=_aware(row.prep_observed_at),
            boards=_loads(row.boards, {}),
            observed_at=_aware(row.observed_at),
            updated_at=_aware(row.updated_at),
        )

    @classmethod
    def from_matchup(cls, matchup: Matchup) -> KvkRecord:
        return cls(
            kingdom=matchup.kingdom,
            season=matchup.season,
            opponent=matchup.opponent,
            attack_side=matchup.attack_side,
            winner=matchup.winner,
            stage_times=list(matchup.stage_times),
            prep=matchup.prep,
            prep_observed_at=matchup.prep_observed_at,
            observed_at=matchup.observed_at,
        )

    def stage_time(self, index: int) -> datetime | None:
        return _time(self.stage_times[index]) if len(self.stage_times) == STAGE_COUNT else None

    @property
    def prep_start(self) -> datetime | None:
        return self.stage_time(PREP_START)

    @property
    def battle_at(self) -> datetime | None:
        return self.stage_time(BATTLE_START)

    @property
    def battle_end(self) -> datetime | None:
        return self.stage_time(BATTLE_END)

    @property
    def ends_at(self) -> datetime | None:
        return self.stage_time(EVENT_END)

    @property
    def next_draw(self) -> datetime | None:
        """When the pairs of the KvK after this one are expected."""
        draw = self.stage_time(DRAW)
        return draw + KVK_STEP if draw is not None else None

    def phase(self, now: datetime) -> str:
        """``matchmaking``, ``preparation``, ``battle``, ``after`` (the event's last days), ``ended`` or ``unknown``.

        A battle whose winner is known is over, also before its time is up.
        """
        if len(self.stage_times) != STAGE_COUNT:
            return "unknown"
        if now < self.prep_start:
            return "matchmaking"
        if now < self.battle_at:
            return "preparation"
        if now < self.battle_end and self.winner is None:
            return "battle"
        if now < self.ends_at:
            return "after"
        return "ended"

    def day_ends(self) -> list[datetime]:
        """When each preparation day ends: the API's own times, else whole days from the start."""
        stamps = (self.prep or {}).get("dayEnds") or []
        if len(stamps) == PREP_DAYS:
            return [_time(stamp) for stamp in stamps]
        start, battle = self.prep_start, self.battle_at
        if start is None or battle is None:
            return []
        ends = [start + timedelta(days=day) for day in range(1, PREP_DAYS)]
        return [*ends, battle]

    def prep_day(self, now: datetime) -> int | None:
        """The preparation day running at ``now`` (1–5), or None outside preparation."""
        if self.phase(now) != "preparation":
            return None
        for day, end in enumerate(self.day_ends(), start=1):
            if now < end:
                return day
        return None


class KvkSeasonStore:
    """``kvk_seasons``: read a kingdom's seasons, save what the API reported."""

    def __init__(self, db_manager):
        self._db = db_manager

    async def seasons(self, kingdom: int) -> list[KvkRecord]:
        """The kingdom's seasons on record, the newest first."""
        async with self._db.read_session() as session:
            rows = (
                await session.execute(
                    select(KvkSeason).where(KvkSeason.kingdom == kingdom).order_by(KvkSeason.season.desc())
                )
            ).scalars().all()
        return [KvkRecord.from_row(row) for row in rows]

    async def newest(self, kingdom: int) -> KvkRecord | None:
        """The kingdom's newest season on record."""
        async with self._db.read_session() as session:
            row = (
                await session.execute(
                    select(KvkSeason).where(KvkSeason.kingdom == kingdom).order_by(KvkSeason.season.desc()).limit(1)
                )
            ).scalar_one_or_none()
        return KvkRecord.from_row(row) if row is not None else None

    async def drawn(self, now: datetime) -> list[KvkRecord]:
        """The pair and the times of every kept KvK that is drawn and not over, nothing more."""
        columns = (KvkSeason.kingdom, KvkSeason.season, KvkSeason.opponent, KvkSeason.stage_times)
        async with self._db.read_session() as session:
            rows = (
                await session.execute(
                    select(*columns)
                    .where(KvkSeason.opponent.is_not(None), KvkSeason.ends_at > now)
                    .order_by(KvkSeason.season)
                )
            ).all()
        return [
            KvkRecord(kingdom=kingdom, season=season, opponent=opponent, stage_times=_loads(times, []))
            for kingdom, season, opponent, times in rows
        ]

    async def _change(self, kingdom: int, season: int, change: Callable[[KvkSeason], None]) -> None:
        async def operation(session) -> None:
            row = (
                await session.execute(
                    select(KvkSeason)
                    .where(KvkSeason.kingdom == kingdom, KvkSeason.season == season)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if row is None:
                row = KvkSeason(kingdom=kingdom, season=season)
                session.add(row)
            change(row)
            row.updated_at = _utc_now()
            await session.flush()

        await run_db_operation(self._db, operation, retry_on_integrity_error=True)

    async def save_matchup(self, matchup: Matchup) -> None:
        """Keep what the API reported. An older observation only fills what is missing, and
        a value the API no longer sends (the winner, the points) is never wiped."""

        def change(row: KvkSeason) -> None:
            stored = _aware(row.observed_at)
            newer = stored is None or matchup.observed_at is None or matchup.observed_at >= stored
            for name in ("opponent", "group_id", "attack_side", "winner"):
                value = getattr(matchup, name)
                if value is not None and (newer or getattr(row, name) is None):
                    setattr(row, name, value)
            if matchup.stage_times and (newer or not row.stage_times):
                row.stage_times = _dumps(matchup.stage_times)
                record = KvkRecord(kingdom=matchup.kingdom, season=matchup.season, stage_times=matchup.stage_times)
                row.battle_at, row.ends_at = record.battle_at, record.ends_at
            if matchup.observed_at is not None and newer:
                row.observed_at = matchup.observed_at
            _keep_prep(row, matchup.prep, matchup.prep_observed_at)

        await self._change(matchup.kingdom, matchup.season, change)

    async def save_board(self, kingdom: int, season: int, day: int, board: dict[str, Any]) -> None:
        def change(row: KvkSeason) -> None:
            boards = _loads(row.boards, {})
            if _replaces(board, boards.get(str(day))):
                boards[str(day)] = board
                row.boards = _dumps(boards)

        await self._change(kingdom, season, change)


def _keep_prep(row: KvkSeason, prep: dict[str, Any] | None, observed_at: datetime | None) -> None:
    if not prep:
        return
    kept, stored = _loads(row.prep, None), _aware(row.prep_observed_at)
    newer = stored is None or observed_at is None or observed_at >= stored
    # The time is that of the total: a refused newer total does not make the kept one newer.
    refused = bool(kept) and newer and _fuller(prep, kept) is kept
    if kept:
        prep = _merged_prep(prep, kept) if newer else _merged_prep(kept, prep)
    row.prep = _dumps(prep)
    if newer and not refused and observed_at is not None:
        row.prep_observed_at = observed_at


def _merged_prep(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    """All of ``first``, and from ``second`` only what it lacks: the pairs of ``/kvk/matchups``
    carry totals without days, and a day the API missed has no points. Points and their
    leader stay together, and the points of one side alone do not replace those of both."""
    total = _fuller(first, second)
    days = {day["day"]: day for day in second.get("days") or []}
    for day in first.get("days") or []:
        days[day["day"]] = _fuller(day, days[day["day"]]) if day["day"] in days else day
    ends = first.get("dayEnds") or []
    if len(ends) < PREP_DAYS:
        ends = second.get("dayEnds") or ends
    return {
        **{name: total.get(name) for name in ("points", "opponentPoints", "leader", "margin")},
        "days": [days[day] for day in sorted(days)],
        "dayEnds": ends,
    }


def _fuller(first: dict[str, Any], second: dict[str, Any]) -> dict[str, Any]:
    """The first of two scores, unless only the second has points, or has them for both sides."""

    def sides(score: dict[str, Any]) -> int:
        return sum(1 for name in ("points", "opponentPoints") if score.get(name))

    return first if sides(first) >= sides(second) else second


def _has_player_ids(board: dict[str, Any]) -> bool:
    """False for a top kept before December 2026: its rows have the game's internal numbers,
    and names for a few of them only."""
    return any(entry.get("playerId") for entry in _rows(board.get("entries")))


def _replaces(board: dict[str, Any], kept: dict[str, Any] | None) -> bool:
    """Whether a day's top is better than the kept one: final before running, then the later one."""
    if not kept or not kept.get("entries"):
        return True
    if board["final"] != bool(kept.get("final")):
        return board["final"]
    return not _has_player_ids(kept) or (board["capturedAt"] or "") >= (kept.get("capturedAt") or "")


# ------------------------------------------------------------------ the worker's loop


async def tracked_kingdoms(db_manager) -> list[int]:
    """Every kingdom some server the bot is in has set, once."""
    async with db_manager.read_session() as session:
        values = (
            await session.execute(
                select(GuildConfiguration.kingdom_id)
                .where(GuildConfiguration.kingdom_id.is_not(None), ~bot_has_left(GuildConfiguration.guild_id))
                .distinct()
            )
        ).scalars().all()
    return sorted({int(value) for value in values if _int(value) and value > 0})


class KvkTracker:
    """Keeps ``kvk_seasons`` current for the kingdoms servers play in (one pass a call)."""

    def __init__(self, db_manager, data_service, *, clock: Callable[[], datetime] | None = None):
        self._db = db_manager
        self._data = data_service
        self._clock = clock or _utc_now
        self.store = KvkSeasonStore(db_manager)
        # When each kind of read was last made, by kingdom (or kingdom, season, day), and the
        # reads that will bring nothing more. Kept in memory: after a restart each is made
        # once more, which is cheap.
        self._last: dict[tuple, datetime] = {}
        self._settled: set[tuple] = set()
        self._backfilled: set[int] = set()
        # The stage times of the newest season, the same for every kingdom.
        self._stages: list[int] = []

    def _due(self, key: tuple, every: timedelta) -> bool:
        last = self._last.get(key)
        return last is None or self._clock() - last >= every

    async def _ask(
        self, key: tuple, request: Callable[..., Awaitable[dict[str, Any]]], *args, **kwargs
    ) -> dict[str, Any]:
        """One read nobody waits for. With few requests left today it is not made, and stays due."""
        if not self._data.has_spare_budget():
            return {"success": False, "error_code": "NO_SPARE_REQUESTS"}
        self._last[key] = self._clock()
        answer = await request(*args, **kwargs)
        if not answer.get("success"):
            logger.info("KvK read %s failed: %s", key, answer.get("error_code"))
        return answer

    async def run_once(self) -> None:
        try:
            kingdoms = await tracked_kingdoms(self._db)
        except Exception:
            logger.warning("Could not read the kingdoms to follow in KvK", exc_info=True)
            return
        if not kingdoms:
            return
        try:
            await self._read_pairings(kingdoms)
        except Exception:
            logger.warning("Could not update the KvK pairs", exc_info=True)
        for kingdom in kingdoms:
            try:
                await self.track(kingdom)
            except Exception:
                logger.warning("Could not update the KvK details of kingdom %s", kingdom, exc_info=True)

    # --- who meets whom ---

    def _kvk_is_on(self) -> bool:
        """Whether it is between a draw and the end of its event, counted on in steps of four weeks."""
        if not self._stages:
            return False
        since_draw = (self._clock().timestamp() - self._stages[DRAW]) % KVK_STEP.total_seconds()
        return since_draw < self._stages[EVENT_END] - self._stages[DRAW]

    async def _read_pairings(self, kingdoms: list[int]) -> None:
        """The newest season's pairs: one request for all kingdoms."""
        key = ("pairs",)
        if not self._due(key, PAIRINGS_KVK if self._kvk_is_on() else PAIRINGS_IDLE):
            return
        answer = await self._ask(key, self._data.get_kvk_matchups)
        if not answer.get("success"):
            # Everything else hangs on the pairs: the next pass asks again.
            self._last.pop(key, None)
            return
        data = _dict(answer.get("data"))
        rows = _rows(data.get("matchups"))
        times = (_stage_times(row.get("stage_ts"), row.get("battle_ts")) for row in rows)
        stages = next((found for found in times if found), [])
        self._stages = stages or self._stages
        if _int(data.get("season")) is None or not stages:
            logger.warning("The %s KvK pairs of the API have no season or no times", len(rows))
        for kingdom in kingdoms:
            if await self._save_pairing(kingdom, data):
                continue
            logger.info("Kingdom %s is not among the %s KvK pairs of season %s", kingdom, len(rows), data.get("season"))
            alone = ("pairs", kingdom)
            if self._due(alone, PAIRING_ABSENT):
                one = await self._ask(alone, self._data.get_kvk_matchups, kid=kingdom)
                await self._save_pairing(kingdom, one.get("data"))
        await self._read_older_seasons(kingdoms, data)

    async def _save_pairing(self, kingdom: int, data: Any) -> bool:
        """False when the answer does not have the kingdom."""
        matchup = parse_matchup(kingdom, data)
        if matchup is None:
            return False
        try:
            await self.store.save_matchup(matchup)
        except Exception:
            logger.warning("Could not save the KvK pair of kingdom %s", kingdom, exc_info=True)
        return True

    async def _read_older_seasons(self, kingdoms: list[int], data: dict[str, Any]) -> None:
        """The seasons before the newest that the API still has: once per worker start, one
        request a season, and only for kingdoms that lack it or were left in the middle of it."""
        # A kingdom that comes back may have been away for a whole KvK.
        self._backfilled.intersection_update(kingdoms)
        fresh = [kingdom for kingdom in kingdoms if kingdom not in self._backfilled]
        newest = _int(data.get("season"))
        if not fresh or newest is None:
            return
        stored = {
            kingdom: {
                record.season
                for record in await self.store.seasons(kingdom)
                if record.ends_at is None or record.updated_at is None or record.updated_at >= record.ends_at
            }
            for kingdom in fresh
        }
        complete = True
        for season in data.get("seasons") or []:
            season = _int(season)
            lacking = [kingdom for kingdom in fresh if season not in stored[kingdom]]
            if season is None or season >= newest or not lacking:
                continue
            older = await self._ask(("pairs of season", season), self._data.get_kvk_matchups, season=season)
            if not _answered(older):
                complete = False  # the next reading of the pairs asks for it again
                continue
            for kingdom in lacking:
                await self._save_pairing(kingdom, older.get("data"))
        if complete:
            self._backfilled.update(fresh)

    # --- one kingdom ---

    async def track(self, kingdom: int) -> None:
        """The points and tops of the kingdom's newest KvK, and its result."""
        seasons = await self.store.seasons(kingdom)
        # Without an opponent the kingdom sits this one out.
        if not seasons or seasons[0].opponent is None:
            return
        latest, now = seasons[0], self._clock()
        day = latest.prep_day(now)
        key = ("prep", kingdom, latest.season)
        if day is not None and self._due(key, PREP_EVERY):
            await self._read_prep(key, latest, day)
        await self._finish_days(latest, now)
        await self._look_for_result(latest, now)

    async def _read_prep(self, key: tuple, latest: KvkRecord, day: int) -> dict[str, Any]:
        """The points and one day's top, in one request."""
        kingdom, season = latest.kingdom, latest.season
        answer = await self._ask(key, self._data.get_kvk_prep, kingdom, season=season, day=day)
        if not answer.get("success"):
            return answer
        report = parse_prep(kingdom, answer.get("data"))
        if report is None or (report.season, report.opponent) != (season, latest.opponent):
            logger.warning(
                "The KvK points of kingdom %s are not of season %s against %s", kingdom, season, latest.opponent
            )
            return answer
        # The pairs have the game's own stage times; here they would be counted from the battle's.
        await self.store.save_matchup(replace(report, stage_times=[]))
        raw = _dict(answer["data"].get("board"))
        board = parse_board(kingdom, latest.opponent, day, raw)
        if board is not None:
            await self.store.save_board(kingdom, season, day, board)
        elif raw.get("entries"):
            logger.warning("The top of KvK day %s of kingdom %s could not be read", day, kingdom)
        return answer

    async def _finish_days(self, latest: KvkRecord, now: datetime) -> None:
        """Each finished day's top until it is final; with the last day also the final points
        and who attacks. The last day's points are news at once: the battle is on by then."""
        for day, end in enumerate(latest.day_ends(), start=1):
            if now < end:
                return
            board = _dict(latest.boards.get(str(day)))
            kept = board.get("final") and _has_player_ids(board)
            rush = False
            if day == PREP_DAYS:
                decided = day_is_decided(latest.prep, day)
                kept = kept and latest.attack_side is not None and decided
                rush = not decided and now - end < LAST_DAY_RUSH
            key = ("day", latest.kingdom, latest.season, day)
            if not kept and (rush or self._due_until_settled(key, latest, end)):
                self._settle(key, latest, await self._read_prep(key, latest, day))

    async def _look_for_result(self, latest: KvkRecord, now: datetime) -> None:
        """After the battle, its winner, until the API has it."""
        if latest.winner is not None or latest.battle_end is None or now < latest.battle_end:
            return
        key = ("result", latest.kingdom, latest.season)
        if not self._due_until_settled(key, latest, latest.battle_end):
            return
        answer = await self._ask(key, self._data.get_kvk_record, latest.kingdom)
        result = parse_result(latest, answer.get("data"))
        if result is not None:
            await self.store.save_matchup(result)
        self._settle(key, latest, answer)

    def _due_until_settled(self, key: tuple, latest: KvkRecord, since: datetime) -> bool:
        """Whether to ask again for what should have been final soon after ``since``."""
        first_day = self._clock() - since < timedelta(days=1)
        return key not in self._settled and self._due(key, RETRY_FIRST_DAY if first_day else RETRY_LATER)

    def _settle(self, key: tuple, latest: KvkRecord, answer: dict[str, Any]) -> None:
        """Long after the event one answer is enough: what it lacks will not come any more."""
        if _answered(answer) and latest.ends_at is not None and self._clock() > latest.ends_at + RETRY_UNTIL:
            self._settled.add(key)


def day_is_decided(prep: dict[str, Any] | None, day: int) -> bool:
    """Whether the kept points of a day are its final ones: only a day read after its end has a
    leader (or level points). ``prep_observed_at`` does not tell: the pairs move it too, and
    they have totals only."""
    kept = next((row for row in (prep or {}).get("days") or [] if row.get("day") == day), None)
    # Without the points of one side the other is not its winner.
    if kept is None or not kept.get("points") or not kept.get("opponentPoints"):
        return False
    return kept.get("leader") is not None or kept["points"] == kept["opponentPoints"]


def _answered(answer: dict[str, Any]) -> bool:
    """Whether the API answered: with data, or that it has none. Anything else is a failure."""
    return bool(answer.get("success")) or answer.get("status_code") == 404


# ------------------------------------------------------------------ reading it back


class KvkDetails:
    """The KvK details ``/kvk`` and the site show: kept seasons, else what the API has."""

    def __init__(self, db_manager, data_service, *, clock: Callable[[], datetime] | None = None):
        self.store = KvkSeasonStore(db_manager) if db_manager is not None else None
        self._data = data_service
        self._clock = clock or _utc_now
        # kingdom -> (until when it is kept, seasons)
        self._answers: dict[int, tuple[datetime, list[KvkRecord]]] = {}
        self._reading: dict[int, asyncio.Task[list[KvkRecord]]] = {}

    async def seasons(self, kingdom: int, *, wait: float | None = None) -> list[KvkRecord]:
        """The kingdom's seasons, the newest first; never raises. ``wait``: how many seconds
        to wait for the API (``ANSWER_WAIT_SECONDS``)."""
        kept: list[KvkRecord] = []
        try:
            if self.store is not None:
                kept = await self.store.seasons(kingdom)
                if kept and not self._may_be_newer(kept[0]) and not self._left_behind(kept[0]):
                    return kept
            asked = await self._from_api(kingdom, ANSWER_WAIT_SECONDS if wait is None else wait)
            if kept and self._left_behind(kept[0]):
                kept = [_brought_up_to_date(kept[0], asked), *kept[1:]]
            return _together(kept, asked)
        except Exception:
            logger.warning("Could not read the KvK details of kingdom %s", kingdom, exc_info=True)
            return kept

    async def drawn(self) -> list[KvkRecord]:
        """The drawn KvK of each followed kingdom until its event ends: the pair and the times."""
        return await self.store.drawn(self._clock()) if self.store is not None else []

    def _may_be_newer(self, newest: KvkRecord) -> bool:
        """Whether the next KvK is drawn by now: nobody may have followed the kingdom since."""
        return newest.next_draw is None or self._clock() >= newest.next_draw

    def _left_behind(self, newest: KvkRecord) -> bool:
        """Whether the worker stopped following the kingdom in the middle of this KvK."""
        start, end, written, now = newest.prep_start, newest.ends_at, newest.updated_at, self._clock()
        if newest.opponent is None or start is None or end is None or written is None:
            return False
        return start <= now and written < end and now - written > LEFT_BEHIND

    async def _from_api(self, kingdom: int, wait: float) -> list[KvkRecord]:
        if self._data is None:
            return []
        cached = self._answers.get(kingdom)
        if cached is not None and self._clock() < cached[0]:
            return cached[1]
        reading = self._reading.get(kingdom)
        if reading is None:
            reading = self._reading[kingdom] = asyncio.create_task(self._read(kingdom))
            reading.add_done_callback(lambda _: self._reading.pop(kingdom, None))
        done, _ = await asyncio.wait([reading], timeout=wait)
        if not done:
            logger.info("The KvK details of kingdom %s are slow: shown without them", kingdom)
            return []
        return reading.result()

    async def _read(self, kingdom: int) -> list[KvkRecord]:
        records: list[KvkRecord] = []
        try:
            answer = await self._data.get_kvk_prep(kingdom)
            answered, data = _answered(answer), answer.get("data")
            newest = parse_prep(kingdom, data)
            if newest is not None:
                records = [KvkRecord.from_matchup(season) for season in (newest, *parse_older_seasons(kingdom, data))]
                records.sort(key=lambda record: record.season, reverse=True)
            if not records or self._may_be_newer(records[0]):
                # Between the draw and the preparation only the pairs know the new season.
                answer = await self._data.get_kvk_matchups(kid=kingdom)
                answered = answered and _answered(answer)
                matchup = parse_matchup(kingdom, answer.get("data"))
                if matchup is not None:
                    records = _together(records, [KvkRecord.from_matchup(matchup)])
        except Exception:
            logger.warning("Could not ask for the KvK details of kingdom %s", kingdom, exc_info=True)
            answered = False
        keep = ANSWER_CACHE_SECONDS if answered else ANSWER_FAILED_SECONDS
        self._answers.pop(kingdom, None)
        while len(self._answers) >= ANSWER_CACHE_SIZE:
            self._answers.pop(next(iter(self._answers)))
        self._answers[kingdom] = (self._clock() + timedelta(seconds=keep), records)
        return records


def _brought_up_to_date(kept: KvkRecord, asked: list[KvkRecord]) -> KvkRecord:
    """A kept season with what the API says now; the days' tops are only in what was kept."""
    for record in asked:
        if (record.season, record.opponent) == (kept.season, kept.opponent):
            refused = bool(record.prep and kept.prep) and _fuller(record.prep, kept.prep) is kept.prep
            return replace(
                kept,
                attack_side=record.attack_side or kept.attack_side,
                winner=record.winner or kept.winner,
                prep=_merged_prep(record.prep, kept.prep) if record.prep and kept.prep else record.prep or kept.prep,
                prep_observed_at=(None if refused else record.prep_observed_at) or kept.prep_observed_at,
            )
    return kept


def _together(records: list[KvkRecord], more: list[KvkRecord]) -> list[KvkRecord]:
    """``records`` and the seasons only ``more`` has, the newest first."""
    known = {record.season for record in records}
    added = [record for record in more if record.season not in known]
    return sorted([*records, *added], key=lambda record: record.season, reverse=True)


def latest_played(records: Iterable[KvkRecord]) -> KvkRecord | None:
    """The newest KvK with an opponent: a kingdom that sits one out still has its last real match."""
    return next((record for record in records if record.opponent is not None), None)


def _same_kvk(match: dict[str, Any], record: KvkRecord) -> bool:
    battle = record.battle_at
    date = str(match.get("season_date") or "")[:10]
    if battle is None or not date:
        return False
    try:
        day = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        return False
    close = abs((battle.date() - day).days) <= 1
    return close and (record.opponent is None or match.get("opponent") in (None, record.opponent))


def add_prep_points(history: Iterable[dict[str, Any]], records: Iterable[KvkRecord]) -> None:
    """Give kingshot.net's history rows both sides' preparation points where they are known."""
    records = [record for record in records if record.prep]
    for match in history:
        for record in records:
            if _same_kvk(match, record):
                match["prepPoints"] = record.prep.get("points")
                match["opponentPrepPoints"] = record.prep.get("opponentPoints")
                break


def fill_result(record: KvkRecord | None, history: Iterable[dict[str, Any]]) -> None:
    """The castle winner from kingshot.net's row of the same KvK, when the API has none."""
    if record is None or record.winner is not None:
        return
    for match in history:
        winner = match.get("castle_winner")
        if isinstance(winner, int) and _same_kvk(match, record):
            record.winner = winner
            return


def _first_of_each_side(entries: Any) -> list[dict[str, Any]]:
    shown: dict[Any, int] = {}
    first = []
    for entry in _rows(entries):
        side = entry.get("kingdom")
        shown[side] = shown.get(side, 0) + 1
        if shown[side] <= TOP_PER_SIDE:
            first.append(entry)
    return first


def details_payload(record: KvkRecord | None, now: datetime | None = None) -> dict[str, Any] | None:
    """One season's details for the site and ``/kvk`` (JSON)."""
    if record is None:
        return None
    now = now or _utc_now()
    boards = {}
    for day, board in sorted(record.boards.items(), key=lambda item: _int(item[0]) or 0):
        if isinstance(board, dict) and isinstance(board.get("entries"), list):
            boards[str(day)] = {
                "capturedAt": board.get("capturedAt"),
                "final": bool(board.get("final")),
                # Tops kept before December 2026 have the game's internal number, which
                # people would take for a Governor ID.
                "entries": [
                    {name: value for name, value in entry.items() if name != "uid"}
                    for entry in _first_of_each_side(board["entries"])
                ],
            }
    return {
        "kingdom": record.kingdom,
        "season": record.season,
        "opponent": record.opponent,
        "attackSide": record.attack_side,
        "winner": record.winner,
        "phase": record.phase(now),
        "prepDay": record.prep_day(now),
        "prepStart": _iso(record.prep_start),
        "battleAt": _iso(record.battle_at),
        "battleEnd": _iso(record.battle_end),
        "endsAt": _iso(record.ends_at),
        "prep": record.prep,
        "prepObservedAt": _iso(record.prep_observed_at),
        "boards": boards,
    }
