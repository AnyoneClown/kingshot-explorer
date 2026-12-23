"""KvK details from the KingShot Data API (ks.jeab.dev), kept for the kingdoms servers play in.

kingshot.net (``services/kvk_service.py``) stays the source of every KvK a kingdom fought
and its results. The KingShot Data API knows what kingshot.net does not, but only for a
few recent seasons and, for some of it, only while the event runs:

- the pairing and the times of its seven stages, days before the battle;
- both sides' preparation points per day and in total;
- the personal top of each preparation day (``rtype`` 1–5), which the API never keeps.

``KvkTracker`` runs in the worker (``worker.py``) and saves these in ``kvk_seasons`` for
every kingdom a server has set (``guild_configurations.kingdom_id``). ``KvkDetails`` reads
them back for ``/kvk`` and the site, and for any other kingdom asks the API's ledger once
(no login). A season is matched to kingshot.net's row by the day of the castle battle.

What costs the API's operator a login of a character in the kingdom ("live") is called
sparingly: a new pairing is looked for only when kingshot.net's calendar says a KvK is
near or running, the preparation points and the day's top at most every two hours during
preparation, each finished day's top once, and the result a few times after the battle.
docs/kingshot-data-api.md, "KvK details", has the rules and the reasons.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, UTC
from typing import Any
from collections.abc import Callable, Iterable

from sqlalchemy import select

from db.models import GuildConfiguration, KvkSeason
from services.kingshot_data_service import DataUnavailable
from services.left_guilds import bot_has_left
from services.transactions import run_db_operation

logger = logging.getLogger(__name__)

PREP_DAYS = 5
# Stage boundaries the API sends (``stage_ts``): matchmaking (three), preparation start,
# castle battle start, castle battle end, event end.
PREP_START, BATTLE_START, BATTLE_END, EVENT_END = 3, 4, 5, 6
STAGE_COUNT = 7

PASS_SECONDS = 15 * 60
# The ledger (no login) is read every pass while a KvK runs, else every few hours.
LEDGER_ACTIVE = timedelta(minutes=15)
LEDGER_IDLE = timedelta(hours=6)
# Looking for a new pairing live, by what kingshot.net's calendar says.
PROBE_RUNNING = timedelta(hours=1)
PROBE_SOON = timedelta(hours=6)
PROBE_UNKNOWN = timedelta(hours=24)
SOON = timedelta(days=4)
# During preparation: the points and the day's top.
PREP_EVERY = timedelta(hours=2)
BOARD_EVERY = timedelta(hours=2)
# A finished day's top is asked for until it is saved, no more often than this.
FINAL_BOARD_RETRY = timedelta(hours=6)
FINAL_BOARD_UNTIL = timedelta(days=7)
# The castle result, while kingshot.net may not have it yet.
RESULT_EVERY = timedelta(hours=6)
RESULT_UNTIL = timedelta(days=1)
BOARD_LIMIT = 50
NAMED_PER_SIDE = 10
# ``KvkDetails`` keeps the ledger answer for a kingdom nobody tracks this long.
LEDGER_CACHE_SECONDS = 10 * 60
# After a failed request the ledger is left alone this long, then asked again.
LEDGER_FAILED_SECONDS = 60
LEDGER_CACHE_SIZE = 256
# ``/kvk`` does not wait longer for these details: they are an extra, and an answer that
# comes later is kept for the next time. The site's copy is kept for half an hour, so its
# job waits longer (``handlers/game_site_jobs.py``).
LEDGER_WAIT_SECONDS = 5.0
# A kingdom whose newest kept KvK ended longer ago may have played another one since,
# while no server followed it.
KEPT_IS_OLD = timedelta(days=14)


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


def parse_prep(kingdom: int, opponent: int | None, raw: Any) -> dict[str, Any] | None:
    """Preparation points from the kingdom's side, from either shape the API sends.

    The ledger (``/v1/kvk/matchups``) keys points by kingdom (``totals``, ``per_stage[].points``);
    ``/kingdoms/{kid}/kvk/prep`` sends ``points``/``opponent_points``. Returns
    ``{"points", "opponentPoints", "leader", "margin", "days": [...], "dayEnds": [...]}``,
    or None when there are no points.
    """
    if not isinstance(raw, dict):
        return None

    def side_points(source: Any, ours: str, theirs: str) -> tuple[int | None, int | None]:
        if not isinstance(source, dict):
            return None, None
        keyed = source.get("points") if isinstance(source.get("points"), dict) else None
        if keyed is not None:
            return _int(keyed.get(str(kingdom))), _int(keyed.get(str(opponent))) if opponent else None
        return _int(source.get(ours)), _int(source.get(theirs))

    if isinstance(raw.get("totals"), dict):
        totals = raw["totals"]
        points, opponent_points = _int(totals.get(str(kingdom))), _int(totals.get(str(opponent))) if opponent else None
    else:
        points, opponent_points = _int(raw.get("points")), _int(raw.get("opponent_points"))

    days = []
    for row in raw.get("per_stage") or []:
        if not isinstance(row, dict) or _int(row.get("stage")) is None:
            continue
        ours, theirs = side_points(row, "points", "opponent_points")
        days.append({"day": _int(row["stage"]), "points": ours, "opponentPoints": theirs, "leader": _int(row.get("leader_kid"))})
    days.sort(key=lambda day: day["day"])
    if points is None and not days:
        return None
    margin = _int(raw.get("margin"))
    if points is not None and opponent_points is not None:
        margin = abs(points - opponent_points)
    return {
        "points": points,
        "opponentPoints": opponent_points,
        "leader": _int(raw.get("leader_kid")),
        "margin": margin,
        "days": days,
        "dayEnds": [stamp for stamp in (_int(value) for value in raw.get("sub_stage_ts") or []) if stamp],
    }


@dataclass
class Matchup:
    """One kingdom's pairing in one season, as the API reported it."""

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


def parse_matchup(kingdom: int, raw: Any) -> Matchup | None:
    """A pairing from ``/v1/kvk/matchups`` or ``/v1/kingdoms/{kid}/kvk``; None if it is not the kingdom's."""
    if not isinstance(raw, dict):
        return None
    season = _int(raw.get("season"))
    kids = [kid for kid in (_int(value) for value in raw.get("kids") or []) if kid is not None]
    if season is None or kingdom not in kids:
        return None
    others = [kid for kid in kids if kid != kingdom]
    opponent = _int(raw.get("opponent_kid")) if _int(raw.get("kid")) == kingdom else None
    opponent = opponent or (others[0] if others else None)
    stage_times = [stamp for stamp in (_int(value) for value in raw.get("stage_ts") or []) if stamp is not None]
    return Matchup(
        kingdom=kingdom,
        season=season,
        opponent=opponent,
        group_id=_int(raw.get("group_id")),
        attack_side=_int(raw.get("attack_side_kid")),
        winner=_int(raw.get("winner_kid")),
        stage_times=stage_times if len(stage_times) == STAGE_COUNT else [],
        observed_at=_time(raw.get("observed_at")),
        prep=parse_prep(kingdom, opponent, raw.get("prep")),
        prep_observed_at=_time(raw.get("prep_observed_at")),
    )


def parse_board(kingdom: int, opponent: int | None, raw: Any) -> list[dict[str, Any]] | None:
    """A day's top from ``/kvk/leaderboard``; None when it is empty or of another pairing."""
    if not isinstance(raw, dict):
        return None
    if opponent is not None and _int(raw.get("opponent_kid")) not in (None, opponent):
        return None
    entries = []
    for row in raw.get("entries") or []:
        if not isinstance(row, dict):
            continue
        uid, rank, score = _int(row.get("uid")), _int(row.get("rank")), _int(row.get("score"))
        if uid is None or rank is None:
            continue
        entries.append({"rank": rank, "uid": uid, "kingdom": _int(row.get("kid")), "score": score})
    entries.sort(key=lambda entry: entry["rank"])
    return entries[:BOARD_LIMIT] or None


# ------------------------------------------------------------------ what is kept


@dataclass
class KvkRecord:
    """A ``kvk_seasons`` row, or a pairing read from the ledger and not kept."""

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

    def phase(self, now: datetime) -> str:
        """``matchmaking``, ``preparation``, ``battle``, ``after`` (the event's last days), ``ended`` or ``unknown``."""
        if len(self.stage_times) != STAGE_COUNT:
            return "unknown"
        if now < self.prep_start:
            return "matchmaking"
        if now < self.battle_at:
            return "preparation"
        if now < self.battle_end:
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

    async def save_prep(self, kingdom: int, season: int, prep: dict[str, Any], observed_at: datetime) -> None:
        await self._change(kingdom, season, lambda row: _keep_prep(row, prep, observed_at))

    async def save_board(self, kingdom: int, season: int, day: int, board: dict[str, Any]) -> None:
        def change(row: KvkSeason) -> None:
            boards = _loads(row.boards, {})
            boards[str(day)] = board
            row.boards = _dumps(boards)

        await self._change(kingdom, season, change)


def _keep_prep(row: KvkSeason, prep: dict[str, Any] | None, observed_at: datetime | None) -> None:
    if not prep:
        return
    stored = _aware(row.prep_observed_at)
    if stored is not None and observed_at is not None and observed_at < stored:
        return
    row.prep = _dumps(prep)
    row.prep_observed_at = observed_at or row.prep_observed_at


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

    def __init__(
        self,
        db_manager,
        data_service,
        calendar_service=None,
        *,
        clock: Callable[[], datetime] | None = None,
    ):
        self._db = db_manager
        self._data = data_service
        self._calendar = calendar_service
        self._clock = clock or _utc_now
        self.store = KvkSeasonStore(db_manager)
        # When each kind of call was last made, by kingdom (or kingdom, season, day). Kept
        # in memory: after a restart each is made once more, which is cheap.
        self._last: dict[tuple, datetime] = {}
        self._backfilled: set[int] = set()
        self._names: dict[int, dict[str, Any]] = {}

    def _due(self, key: tuple, every: timedelta) -> bool:
        last = self._last.get(key)
        return last is None or self._clock() - last >= every

    def _mark(self, key: tuple) -> None:
        self._last[key] = self._clock()

    async def run_once(self) -> None:
        try:
            kingdoms = await tracked_kingdoms(self._db)
        except Exception:
            logger.warning("Could not read the kingdoms to follow in KvK", exc_info=True)
            return
        for kingdom in kingdoms:
            try:
                await self.track(kingdom)
            except Exception:
                logger.warning("Could not update the KvK details of kingdom %s", kingdom, exc_info=True)

    async def track(self, kingdom: int) -> None:
        now = self._clock()
        seasons = await self.store.seasons(kingdom)
        running = bool(seasons) and seasons[0].phase(now) not in ("ended", "unknown")
        if self._due(("ledger", kingdom), LEDGER_ACTIVE if running else LEDGER_IDLE):
            await self._read_ledger(kingdom)
            seasons = await self.store.seasons(kingdom)
            running = bool(seasons) and seasons[0].phase(now) not in ("ended", "unknown")
        if not running:
            every = await self._probe_every(kingdom, now)
            if every is not None and self._due(("probe", kingdom), every):
                self._mark(("probe", kingdom))
                await self._save_live_matchup(kingdom, refresh=False)
                seasons = await self.store.seasons(kingdom)
        if not seasons:
            return
        latest = seasons[0]
        phase = latest.phase(now)
        if phase == "preparation":
            await self._keep_prep_current(latest, now)
            day = latest.prep_day(now)
            if day is not None and self._due(("board", kingdom, latest.season, day), BOARD_EVERY):
                self._mark(("board", kingdom, latest.season, day))
                await self._save_board(latest, day, final=False)
        await self._save_finished_boards(latest, now)
        await self._look_for_result(latest, now)

    async def _read_ledger(self, kingdom: int) -> None:
        self._mark(("ledger", kingdom))
        answer = await self._data.get_kvk_matchups(kid=kingdom)
        if not answer.get("success"):
            logger.info("KvK ledger unavailable for kingdom %s: %s", kingdom, answer.get("error_code"))
            return
        data = answer.get("data") or {}
        await self._save_matchups(kingdom, data)
        if kingdom in self._backfilled:
            return
        # Once per worker start: the older seasons the ledger still has.
        stored = {record.season for record in await self.store.seasons(kingdom)}
        complete = True
        for season in data.get("seasons") or []:
            season = _int(season)
            if season is None or season in stored or season == _int(data.get("season")):
                continue
            older = await self._data.get_kvk_matchups(season=season, kid=kingdom)
            if older.get("success"):
                await self._save_matchups(kingdom, older.get("data") or {})
            elif older.get("status_code") != 404:
                complete = False  # the next reading of the ledger asks for it again
        if complete:
            self._backfilled.add(kingdom)

    async def _save_matchups(self, kingdom: int, data: dict[str, Any]) -> None:
        for raw in data.get("matchups") or []:
            matchup = parse_matchup(kingdom, raw)
            if matchup is not None:
                await self.store.save_matchup(matchup)

    async def _probe_every(self, kingdom: int, now: datetime) -> timedelta | None:
        """How often to look for a new pairing live, by kingshot.net's calendar; None: not now."""
        if self._calendar is None:
            return PROBE_UNKNOWN
        try:
            status = (await self._calendar.get_calendar(kingdom)).kvk
        except Exception:
            return PROBE_UNKNOWN
        if status is None:
            return PROBE_UNKNOWN
        if status.phase in ("preparation", "battle"):
            return PROBE_RUNNING
        if status.phase == "countdown" and status.target is not None and status.target - now <= SOON:
            return PROBE_SOON
        return None

    async def _save_live_matchup(self, kingdom: int, *, refresh: bool) -> Matchup | None:
        answer = await self._data.get_kingdom_kvk(kingdom, refresh=refresh)
        if not answer.get("success"):
            logger.info("KvK pairing unavailable for kingdom %s: %s", kingdom, answer.get("error_code"))
            return None
        matchup = parse_matchup(kingdom, answer.get("data"))
        if matchup is not None:
            await self.store.save_matchup(matchup)
        return matchup

    async def _keep_prep_current(self, latest: KvkRecord, now: datetime) -> None:
        """During preparation the points are asked for live when the ledger's are old."""
        observed = latest.prep_observed_at
        if observed is not None and now - observed < PREP_EVERY:
            return
        key = ("prep", latest.kingdom, latest.season)
        if not self._due(key, PREP_EVERY):
            return
        self._mark(key)
        answer = await self._data.get_kingdom_kvk_prep(latest.kingdom, refresh=True)
        if not answer.get("success"):
            logger.info("KvK points unavailable for kingdom %s: %s", latest.kingdom, answer.get("error_code"))
            return
        data = answer.get("data") or {}
        if _int(data.get("season")) not in (None, latest.season):
            return
        prep = parse_prep(latest.kingdom, latest.opponent, data)
        if prep is not None:
            await self.store.save_prep(latest.kingdom, latest.season, prep, now)

    async def _save_finished_boards(self, latest: KvkRecord, now: datetime) -> None:
        """Each finished preparation day's top, once, while the game still serves it."""
        ends = latest.day_ends()
        if not ends or latest.ends_at is None or now > latest.ends_at + FINAL_BOARD_UNTIL:
            return
        for day, end in enumerate(ends, start=1):
            if end is None or now < end:
                continue
            kept = latest.boards.get(str(day)) or {}
            if kept.get("final"):
                await self._name_kept_board(latest, day, kept)
                continue
            key = ("final-board", latest.kingdom, latest.season, day)
            if self._due(key, FINAL_BOARD_RETRY):
                self._mark(key)
                await self._save_board(latest, day, final=True)

    async def _save_board(self, latest: KvkRecord, day: int, *, final: bool) -> None:
        answer = await self._data.get_kvk_leaderboard(latest.kingdom, rtype=day, limit=BOARD_LIMIT)
        if not answer.get("success"):
            logger.info("KvK day %s top unavailable for kingdom %s: %s", day, latest.kingdom, answer.get("error_code"))
            return
        entries = parse_board(latest.kingdom, latest.opponent, answer.get("data"))
        if entries is None:
            return
        await self._name(entries)
        board = {"capturedAt": _iso(self._clock()), "final": final, "entries": entries}
        await self.store.save_board(latest.kingdom, latest.season, day, board)

    async def _name_kept_board(self, latest: KvkRecord, day: int, board: dict[str, Any]) -> None:
        """A finished day's top saved while players' profiles could not be read gets its names later."""
        entries = [dict(entry) for entry in board.get("entries") or [] if isinstance(entry, dict)]
        unnamed = [entry for entry in _first_of_each_side(entries) if not entry.get("name") and entry.get("uid")]
        key = ("board-names", latest.kingdom, latest.season, day)
        if not unnamed or not self._due(key, FINAL_BOARD_RETRY):
            return
        self._mark(key)
        await self._name(entries)
        if any(entry.get("name") for entry in unnamed):
            await self.store.save_board(latest.kingdom, latest.season, day, {**board, "entries": entries})

    async def _name(self, entries: list[dict[str, Any]]) -> None:
        """Names and alliance tags for the first players of each side (one request for them all)."""
        wanted = [entry for entry in _first_of_each_side(entries) if not entry.get("name")]
        unknown = {entry["uid"] for entry in wanted if entry.get("uid") and entry["uid"] not in self._names}
        if unknown:
            try:
                profiles = await self._data.resolve_players(sorted(unknown))
            except DataUnavailable as error:
                logger.warning("Could not name the players of a preparation day: %s", error)
                profiles = {}
            for uid in unknown:
                profile = profiles.get(str(uid)) or {}
                if not profile.get("name"):
                    continue  # an empty answer is not remembered: the next pass asks again
                alliance = profile.get("alliance") if isinstance(profile.get("alliance"), dict) else {}
                self._names[uid] = {"name": profile.get("name"), "tag": alliance.get("abbr")}
        for entry in wanted:
            entry.update({key: value for key, value in self._names.get(entry.get("uid"), {}).items() if value})

    async def _look_for_result(self, latest: KvkRecord, now: datetime) -> None:
        """After the battle, the winner live, until it is known or kingshot.net surely has it."""
        if latest.winner is not None or latest.battle_end is None or latest.ends_at is None:
            return
        if now < latest.battle_end or now > latest.ends_at + RESULT_UNTIL:
            return
        key = ("result", latest.kingdom, latest.season)
        if self._due(key, RESULT_EVERY):
            self._mark(key)
            await self._save_live_matchup(latest.kingdom, refresh=True)


def _first_of_each_side(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The players of a day's top who are shown by name."""
    first: list[dict[str, Any]] = []
    per_side: dict[int | None, int] = {}
    for entry in entries:
        side = entry.get("kingdom")
        if per_side.get(side, 0) < NAMED_PER_SIDE:
            per_side[side] = per_side.get(side, 0) + 1
            first.append(entry)
    return first


# ------------------------------------------------------------------ reading it back


class KvkDetails:
    """The KvK details ``/kvk`` and the site show: kept seasons, else the API's ledger."""

    def __init__(self, db_manager, data_service, *, clock: Callable[[], datetime] | None = None):
        self.store = KvkSeasonStore(db_manager) if db_manager is not None else None
        self._data = data_service
        self._clock = clock or _utc_now
        # kingdom -> (until when it is kept, seasons)
        self._ledger: dict[int, tuple[datetime, list[KvkRecord]]] = {}
        self._reading: dict[int, asyncio.Task[list[KvkRecord]]] = {}

    async def seasons(self, kingdom: int, *, wait: float | None = None) -> list[KvkRecord]:
        """The kingdom's seasons, the newest first; never raises. ``wait``: how many seconds
        to wait for the API's ledger (``LEDGER_WAIT_SECONDS``)."""
        kept: list[KvkRecord] = []
        try:
            if self.store is not None:
                kept = await self.store.seasons(kingdom)
                if kept and not self._is_old(kept[0]):
                    return kept
            known = {record.season for record in kept}
            ledger = await self._from_ledger(kingdom, LEDGER_WAIT_SECONDS if wait is None else wait)
            newer = [record for record in ledger if record.season not in known]
            return sorted([*kept, *newer], key=lambda record: record.season, reverse=True)
        except Exception:
            logger.warning("Could not read the KvK details of kingdom %s", kingdom, exc_info=True)
            return kept

    def _is_old(self, newest: KvkRecord) -> bool:
        return newest.ends_at is None or self._clock() - newest.ends_at > KEPT_IS_OLD

    async def _from_ledger(self, kingdom: int, wait: float) -> list[KvkRecord]:
        if self._data is None:
            return []
        cached = self._ledger.get(kingdom)
        if cached is not None and self._clock() < cached[0]:
            return cached[1]
        reading = self._reading.get(kingdom)
        if reading is None:
            reading = self._reading[kingdom] = asyncio.create_task(self._read_ledger(kingdom))
            reading.add_done_callback(lambda _: self._reading.pop(kingdom, None))
        done, _ = await asyncio.wait([reading], timeout=wait)
        if not done:
            logger.info("The KvK ledger of kingdom %s is slow: shown without it", kingdom)
            return []
        return reading.result()

    async def _read_ledger(self, kingdom: int) -> list[KvkRecord]:
        try:
            answer = await self._data.get_kvk_matchups(kid=kingdom)
        except Exception:
            logger.warning("Could not read the KvK ledger of kingdom %s", kingdom, exc_info=True)
            answer = {"success": False}
        records: list[KvkRecord] = []
        if answer.get("success"):
            for raw in (answer.get("data") or {}).get("matchups") or []:
                matchup = parse_matchup(kingdom, raw)
                if matchup is not None:
                    records.append(KvkRecord.from_matchup(matchup))
        records.sort(key=lambda record: record.season, reverse=True)
        keep = LEDGER_CACHE_SECONDS if answer.get("success") else LEDGER_FAILED_SECONDS
        self._ledger.pop(kingdom, None)
        while len(self._ledger) >= LEDGER_CACHE_SIZE:
            self._ledger.pop(next(iter(self._ledger)))
        self._ledger[kingdom] = (self._clock() + timedelta(seconds=keep), records)
        return records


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
                "entries": board["entries"],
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
