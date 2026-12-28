"""Every database read of the web site. SELECT only.

The statements are SQLAlchemy expressions that mean the same on CockroachDB (production)
and SQLite (tests): moments such as "seven days ago" are worked out here rather than with
database functions, and ids are passed as numbers and returned for the schemas to turn
into strings.

Every read about accounts, codes and redemptions takes a ``View`` (``api/access.py``): the
visitor, their role, and the server the request is about. It decides the rows (the accounts
of that server, or the visitor's own; everything only for an owner) and the columns: what a
role may not know is selected as NULL, never fetched and dropped. A member gets no Discord
account but their own; a manager gets who in their server added an account; who asked for a
redemption and where is for owners.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable
from datetime import date, datetime, time, timedelta, UTC
from zoneinfo import ZoneInfo

from sqlalchemy import BigInteger, Date, String, and_, case, cast, false, func, null, or_, select, true, union
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.functions import FunctionElement

from api.access import View
from api.schemas import (
    Announcement,
    ChannelRow,
    PingEvent,
    CodeDetail,
    CodeRow,
    CommandUse,
    Dashboard,
    DayCount,
    DayUses,
    ErrorBreakdown,
    ErrorCodeCount,
    GuildDetail,
    GuildRow,
    KingdomCount,
    LanguageChoice,
    LastRedemption,
    Overview,
    PlayerDetail,
    PlayerList,
    PlayerRow,
    RedemptionList,
    RedemptionRow,
    ReminderRow,
    RerunState,
    RoleChoice,
    RoleRow,
    SearchCode,
    SearchGuild,
    SearchPlayer,
    SearchResults,
    SearchUser,
    ServerCount,
    ServerReminder,
    ServerReminders,
    ServerSettings,
    ServerSetup,
    ServerTotals,
    Totals,
    TranslationRow,
    UserDetail,
    UserRow,
    outcome_of,
    server_icon,
)
from db.models import (
    CalendarPingSetting,
    CommandUsageDaily,
    DiscordChannel,
    DiscordGuild,
    DiscordMember,
    DiscordRole,
    GiftCode,
    GiftCodeAnnouncement,
    GiftCodeRedemption,
    GiftCodeRerun,
    GuildConfiguration,
    RegisteredPlayer,
    ScheduledReminder,
    TranslationLog,
    User,
)

from repositories.discord_repositories import AUTO_REDEEM_PENDING, AUTO_REDEEM_REJECTED
from services.calendar_ping_service import (
    BEAR_TRAP_KEY,
    PingSettings,
    bear_trap_of,
    parse_details,
    title_of_slot,
)
from services.gift_code_service import MANAGER_RERUN_INTERVAL_SECONDS
from services.gift_redemption_service import ALREADY_REDEEMED_ERROR_CODES, GLOBAL_CODE_ERROR_CODES
from services.guild_configuration_service import (
    DEFAULT_TIME_ZONE,
    GuildSettings,
    canonical_time_zone,
    known_time_zones,
)
from services.reminder_rules import NO_PING
from services.server_settings import TEXT_CHANNEL_KINDS, ServerFacts, settings_values
from services.translation_languages import MAX_SERVER_LANGUAGES, SERVER_LANGUAGES, languages_from_setting

# Discord ids and row ids are 64-bit; a longer number in a URL names nothing.
MAX_ID = 2**63 - 1


def parse_id(value: str) -> int | None:
    """The id a URL names, or None when it cannot be one."""
    if not value.isascii() or not value.isdigit() or len(value) > 20:
        return None
    number = int(value)
    return number if number <= MAX_ID else None


def _now() -> datetime:
    return datetime.now(UTC)


def _start_of_day(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=UTC)


class utc_day(FunctionElement):
    """The calendar day of a timestamp column."""

    type = Date()
    name = "utc_day"
    inherit_cache = True


@compiles(utc_day)
def _utc_day(element, compiler, **kw):
    return f"CAST({compiler.process(element.clauses, **kw)} AS DATE)"


@compiles(utc_day, "sqlite")
def _utc_day_sqlite(element, compiler, **kw):
    return f"date({compiler.process(element.clauses, **kw)})"


def _contains(column, term: str):
    return column.icontains(term, autoescape=True)


def _count(model, *conditions):
    statement = select(func.count()).select_from(model)
    if conditions:
        statement = statement.where(*conditions)
    return statement.scalar_subquery()


def _rows(schema, result) -> list:
    return [schema.model_validate(dict(row._mapping)) for row in result]


# The key of ``session.info`` under which the API (``api/reads.py``: ``read``) puts the
# ``DatabaseManager`` when independent reads may run at once, each on its own connection.
PARALLEL = "parallel_reads"


async def together(session, *reads):
    """The answers of independent reads, in order. Each read is ``read(session)``.

    The database is a round trip of ~40 ms away (CockroachDB Cloud), so a page that needs
    six reads waits for one of them, not six: with ``PARALLEL`` set they run at once on
    sessions of their own. Without it (tests, or a single read) they run one by one on
    ``session``. A read session is autocommit, so they are never one snapshot either way.
    """
    db = getattr(session, "info", {}).get(PARALLEL)
    if db is None or len(reads) < 2:
        return [await read(session) for read in reads]
    # Give back the connection an earlier read of ``session`` left it with. Holding one while
    # waiting for more, a dozen such pages at once took every connection of the pool and
    # waited for each other until the pool's timeout.
    await session.commit()

    async def run(read):
        async with db.read_session() as own:
            own.info[PARALLEL] = db  # a read made of reads may run its own at once too
            return await read(own)

    return list(await asyncio.gather(*(run(read) for read in reads)))


def _execute(statement):
    """A read for ``together`` that runs one statement (its result is buffered)."""
    return lambda session: session.execute(statement)


# --- users -----------------------------------------------------------------------------


def _user_select(users=None):
    """Discord accounts with how many accounts, translations and redemptions each has.

    ``users``: only these (a list of ids, or a subquery of them), and only their rows are
    counted. Without it every row of the three tables is counted: right for the list of
    everyone, wasteful for one person or the latest six.
    """

    def counted(column):
        statement = select(column.label("uid"), func.count().label("n"))
        if users is not None:
            statement = statement.where(column.in_(users))
        return statement.group_by(column).subquery()

    players = counted(RegisteredPlayer.added_by_user_id)
    translations = counted(TranslationLog.user_id)
    redemptions = counted(GiftCodeRedemption.user_id)
    statement = (
        select(
            User.id,
            User.username,
            User.display_name,
            User.avatar_hash,
            User.joined_at,
            User.last_seen,
            User.is_active,
            func.coalesce(players.c.n, 0).label("players"),
            func.coalesce(translations.c.n, 0).label("translations"),
            func.coalesce(redemptions.c.n, 0).label("redemptions"),
        )
        .select_from(User)
        .outerjoin(players, players.c.uid == User.id)
        .outerjoin(translations, translations.c.uid == User.id)
        .outerjoin(redemptions, redemptions.c.uid == User.id)
    )
    return statement if users is None else statement.where(User.id.in_(users))


def _latest_users(number: int):
    """The ids of the people seen last, for ``_user_select(users=...)``."""
    return select(User.id).order_by(User.last_seen.desc(), User.id).limit(number)


async def user_avatar_hash(session, user_id: int) -> str | None:
    return (await session.execute(select(User.avatar_hash).where(User.id == user_id))).scalar_one_or_none()


async def list_users(session) -> list[UserRow]:
    result = await session.execute(_user_select().order_by(User.last_seen.desc()).limit(2000))
    return _rows(UserRow, result)


async def get_user(session, view: View, user_id: int) -> UserDetail | None:
    found, players, translations, (ok, already, failed), guilds = await together(
        session,
        _execute(_user_select(users=[user_id])),
        _execute(
            _player_select(view)
            .where(RegisteredPlayer.added_by_user_id == user_id)
            .order_by(RegisteredPlayer.created_at.desc())
            .limit(500)
        ),
        _execute(
            _translation_select()
            .where(TranslationLog.user_id == user_id)
            .order_by(TranslationLog.created_at.desc())
            .limit(30)
        ),
        lambda own: _redemption_counts(own, GiftCodeRedemption.user_id == user_id),
        _execute(
            union(
                select(TranslationLog.guild_id).where(
                    TranslationLog.user_id == user_id, TranslationLog.guild_id.is_not(None)
                ),
                select(GiftCodeRedemption.guild_id).where(
                    GiftCodeRedemption.user_id == user_id, GiftCodeRedemption.guild_id.is_not(None)
                ),
            )
        ),
    )
    row = found.first()
    if row is None:
        return None
    return UserDetail(
        user=UserRow.model_validate(dict(row._mapping)),
        players=_rows(PlayerRow, players),
        translations=_rows(TranslationRow, translations),
        redemptions_ok=ok,
        redemptions_already=already,
        redemptions_failed=failed,
        guild_ids=[str(guild_id) for guild_id in sorted(row[0] for row in guilds)],
    )


# --- players ---------------------------------------------------------------------------


def _scoped(view: View) -> bool:
    return view.guild_id is not None or view.own_only


def _in_view(view: View) -> list:
    """What keeps a read of the gift-code list inside what the visitor may see."""
    conditions = []
    if view.guild_id is not None:
        conditions.append(RegisteredPlayer.added_in_guild_id == view.guild_id)
    if view.own_only:
        conditions.append(RegisteredPlayer.added_by_user_id == view.user_id)
    return conditions


# An account of the public sign-up that no owner has given to a server since.
_PUBLIC = and_(RegisteredPlayer.public_signup.is_(True), RegisteredPlayer.added_in_guild_id.is_(None))


def _player_select(view: View):
    mine = func.coalesce(RegisteredPlayer.added_by_user_id == view.user_id, false())
    if view.is_owner:
        can_manage = true()
    elif view.managed_guild_id is not None:
        # The same rule as the bot's (services.server_roles.may_manage_account).
        can_manage = or_(mine, func.coalesce(RegisteredPlayer.added_in_guild_id == view.managed_guild_id, false()))
    else:
        can_manage = mine
    shown = view.sees_who_added
    return (
        select(
            RegisteredPlayer.id,
            RegisteredPlayer.player_id,
            RegisteredPlayer.player_uid,
            RegisteredPlayer.player_name.label("name"),
            RegisteredPlayer.kingdom,
            RegisteredPlayer.castle_level,
            RegisteredPlayer.enabled,
            RegisteredPlayer.created_at,
            RegisteredPlayer.updated_at,
            RegisteredPlayer.avatar_url,
            RegisteredPlayer.added_in_guild_id.label("server_id"),
            DiscordGuild.name.label("server_name"),
            _PUBLIC.label("public"),
            mine.label("mine"),
            can_manage.label("can_manage"),
            (RegisteredPlayer.added_by_user_id if shown else null().cast(BigInteger)).label("added_by_id"),
            (func.coalesce(User.display_name, User.username) if shown else null().cast(String)).label("added_by_name"),
            (User.avatar_hash if shown else null().cast(String)).label("added_by_avatar_hash"),
        )
        .select_from(RegisteredPlayer)
        .outerjoin(User, User.id == RegisteredPlayer.added_by_user_id)
        .outerjoin(DiscordGuild, DiscordGuild.guild_id == RegisteredPlayer.added_in_guild_id)
        .where(*_in_view(view))
    )


_PLAYER_NAME_ORDER = func.lower(RegisteredPlayer.player_name).asc().nulls_last()
PLAYER_SORTS = {
    "created": (RegisteredPlayer.created_at.desc(),),
    "name": (_PLAYER_NAME_ORDER,),
    "kingdom": (RegisteredPlayer.kingdom.asc().nulls_last(), _PLAYER_NAME_ORDER),
    "updated": (RegisteredPlayer.updated_at.desc(),),
    # Lowest Town Center first: an account that stays low is one nobody plays any more
    # (codes still redeem for it, so failures are no sign). Levels are stored as text, the
    # game's number ("9", "25") or a Truegold label ("TG3"): shorter text is a lower level,
    # so they are ordered by length first. Unknown levels come first, to be looked at.
    "castle": (
        func.length(RegisteredPlayer.castle_level).asc().nulls_first(),
        RegisteredPlayer.castle_level.asc().nulls_first(),
        _PLAYER_NAME_ORDER,
    ),
}
# The owner's filters for accounts that belong to no server: added before servers were
# recorded, and added through the public sign-up (services/public_signup.py).
NO_SERVER = "none"
PUBLIC = "public"


def _latest_attempts(players):
    """Every attempt at the code each of ``players`` (ids, or a select of them) was tried
    with last. Few rows: an account's attempts at one code."""
    latest = (
        select(GiftCodeRedemption.player_id, func.max(GiftCodeRedemption.created_at).label("at"))
        .where(GiftCodeRedemption.player_id.in_(players))
        .group_by(GiftCodeRedemption.player_id)
        .subquery()
    )
    last_code = (
        select(GiftCodeRedemption.player_id, GiftCodeRedemption.gift_code)
        .join(
            latest,
            and_(GiftCodeRedemption.player_id == latest.c.player_id, GiftCodeRedemption.created_at == latest.c.at),
        )
        .distinct()
        .subquery()
    )
    return select(
        GiftCodeRedemption.id,
        GiftCodeRedemption.player_id,
        GiftCodeRedemption.gift_code,
        GiftCodeRedemption.success,
        GiftCodeRedemption.error_code,
        GiftCodeRedemption.created_at,
    ).join(
        last_code,
        and_(
            GiftCodeRedemption.player_id == last_code.c.player_id,
            GiftCodeRedemption.gift_code == last_code.c.gift_code,
        ),
    )


def _last_redemptions(result) -> dict[str, LastRedemption]:
    """Per account: the code it was tried with last and the best outcome of its attempts at
    it (a busy game server's failure followed by a success is a success)."""
    attempts: dict[str, list] = {}
    for row in result:
        attempts.setdefault(str(row.player_id), []).append(row)
    rank = {"ok": SUCCEEDED, "already": ALREADY, "failed": FAILED}
    found = {}
    for player_id, rows in attempts.items():
        newest = max(rows, key=lambda row: (row.created_at, row.id))
        tries = [row for row in rows if row.gift_code == newest.gift_code]
        best = max(tries, key=lambda row: (rank[outcome_of(row.success, row.error_code)], row.created_at, row.id))
        found[player_id] = LastRedemption(
            code=best.gift_code,
            outcome=outcome_of(best.success, best.error_code),
            error_code=None if best.success else best.error_code,
            created_at=best.created_at,
        )
    return found


def _with_last_redemptions(rows, result) -> list[PlayerRow]:
    found = _last_redemptions(result)
    players = _rows(PlayerRow, rows)
    for player in players:
        player.last_redemption = found.get(player.player_id)
    return players


async def list_players(
    session,
    view: View,
    *,
    q: str = "",
    kingdom: str = "",
    state: str = "",
    sort: str = "created",
    limit: int = 50,
    offset: int = 0,
    server: str = "",
    mine: bool = False,
) -> PlayerList:
    scope = _in_view(view)
    conditions = list(scope)
    if q:
        matches = [
            _contains(RegisteredPlayer.player_name, q),
            _contains(RegisteredPlayer.player_id, q),
            _contains(RegisteredPlayer.player_uid, q),
        ]
        if view.sees_who_added:
            # Finding accounts by who added them would tell a member who that was.
            matches += [_contains(User.username, q), _contains(User.display_name, q)]
        conditions.append(or_(*matches))
    if kingdom:
        conditions.append(RegisteredPlayer.kingdom == kingdom)
    if state == "on":
        conditions.append(RegisteredPlayer.enabled.is_(True))
    if state == "off":
        conditions.append(RegisteredPlayer.enabled.is_(False))
    if mine:
        conditions.append(RegisteredPlayer.added_by_user_id == view.user_id)
    if view.is_owner and view.guild_id is None:
        if server == NO_SERVER:
            conditions.append(and_(RegisteredPlayer.added_in_guild_id.is_(None), ~_PUBLIC))
        elif server == PUBLIC:
            conditions.append(_PUBLIC)
        elif parse_id(server) is not None:
            conditions.append(RegisteredPlayer.added_in_guild_id == parse_id(server))

    order = PLAYER_SORTS.get(sort, PLAYER_SORTS["created"])
    players_in_kingdom = func.count().label("players")
    # The accounts of this page, for their last redemptions, read at the same time as the page.
    page = (
        select(RegisteredPlayer.player_id)
        .outerjoin(User, User.id == RegisteredPlayer.added_by_user_id)
        .where(*conditions)
        .order_by(*order, RegisteredPlayer.id)
        .limit(limit)
        .offset(offset)
    )
    reads = [
        _execute(
            select(func.count())
            .select_from(RegisteredPlayer)
            .outerjoin(User, User.id == RegisteredPlayer.added_by_user_id)
            .where(*conditions)
        ),
        # ``conditions`` repeat the scope ``_player_select`` already applies: harmless.
        _execute(
            _player_select(view).where(*conditions).order_by(*order, RegisteredPlayer.id).limit(limit).offset(offset)
        ),
        _execute(_latest_attempts(page)),
        _execute(
            select(RegisteredPlayer.kingdom, players_in_kingdom)
            .where(RegisteredPlayer.kingdom.is_not(None), *scope)
            .group_by(RegisteredPlayer.kingdom)
            .order_by(players_in_kingdom.desc(), RegisteredPlayer.kingdom)
        ),
    ]
    if view.is_owner and not _scoped(view):
        players_in_server = func.count().label("players")
        public = _PUBLIC.label("public")
        reads.append(
            _execute(
                select(RegisteredPlayer.added_in_guild_id.label("id"), DiscordGuild.name, public, players_in_server)
                .outerjoin(DiscordGuild, DiscordGuild.guild_id == RegisteredPlayer.added_in_guild_id)
                .group_by(RegisteredPlayer.added_in_guild_id, DiscordGuild.name, public)
                .order_by(players_in_server.desc())
            )
        )
    total, rows, last, kingdoms, *by_server = await together(session, *reads)
    return PlayerList(
        rows=_with_last_redemptions(rows, last),
        total=total.scalar_one(),
        kingdoms=_rows(KingdomCount, kingdoms),
        servers=[
            ServerCount(id=PUBLIC if row.public else row.id, name=row.name, players=row.players) for row in by_server[0]
        ]
        if by_server
        else [],
    )


async def get_player_row(session, view: View, player_id: str) -> PlayerRow | None:
    """One account, when it is among those ``view`` covers, with its last redemption."""
    found, last = await together(
        session,
        _execute(_player_select(view).where(RegisteredPlayer.player_id == player_id)),
        _execute(_latest_attempts([player_id])),
    )
    rows = _with_last_redemptions(found, last)
    return rows[0] if rows else None


async def get_player(session, view: View, player_id: str) -> PlayerDetail | None:
    # All at once; the redemptions of an account ``view`` does not cover are read and dropped.
    player, (ok, already, failed), redemptions = await together(
        session,
        lambda own: get_player_row(own, view, player_id),
        lambda own: _redemption_counts(own, GiftCodeRedemption.player_id == player_id),
        _execute(
            _redemption_select(view)
            .where(GiftCodeRedemption.player_id == player_id)
            .order_by(GiftCodeRedemption.created_at.desc())
            .limit(60)
        ),
    )
    if player is None:
        return None
    return PlayerDetail(
        player=player,
        ok=ok,
        already=already,
        failed=failed,
        redemptions=_rows(RedemptionRow, redemptions),
    )


# --- gift codes and redemptions --------------------------------------------------------
# Three outcomes, as the bot's cards count them (services/gift_card_renderer.py): the code
# was redeemed; the player already had it (they took it in the game, or an earlier run
# did), which leaves them with the reward like a success; or it failed. "Already had it"
# is stored with success false, so it is told apart by its error code, never counted as a
# failure.
#
# The log keeps every attempt: retries after a busy game server and a manager's re-runs
# add rows. Counts are of accounts, not attempts: each account counts once per code, with
# the best outcome of its attempts.

_ALREADY_CODES = sorted(ALREADY_REDEEMED_ERROR_CODES)
_SUCCEEDED = GiftCodeRedemption.success.is_(True)
_ALREADY = and_(GiftCodeRedemption.success.is_(False), GiftCodeRedemption.error_code.in_(_ALREADY_CODES))
_FAILED = and_(
    GiftCodeRedemption.success.is_(False),
    or_(GiftCodeRedemption.error_code.is_(None), GiftCodeRedemption.error_code.not_in(_ALREADY_CODES)),
)
FAILED, ALREADY, SUCCEEDED = 0, 1, 2
# One attempt's outcome as a number, better outcomes higher: the best of several is their max.
_OUTCOME = case((_SUCCEEDED, SUCCEEDED), (GiftCodeRedemption.error_code.in_(_ALREADY_CODES), ALREADY), else_=FAILED)


def _outcomes(view: View | None, *conditions):
    """One row per account and code: the best outcome of its attempts, how many attempts
    there were and when the last one was. ``view`` keeps it to the accounts it covers."""
    statement = select(
        GiftCodeRedemption.gift_code.label("gift_code"),
        GiftCodeRedemption.player_id.label("player_id"),
        func.max(_OUTCOME).label("best"),
        func.count().label("attempts"),
        func.max(GiftCodeRedemption.created_at).label("last_at"),
    ).select_from(GiftCodeRedemption)
    if view is not None:
        statement = _redemptions_in(view, statement)
    return statement.where(*conditions).group_by(GiftCodeRedemption.gift_code, GiftCodeRedemption.player_id).subquery()


def _outcome_counts(pairs) -> list:
    """The accounts of ``_outcomes`` by their best outcome."""
    return [
        func.count().filter(pairs.c.best == SUCCEEDED).label("ok"),
        func.count().filter(pairs.c.best == ALREADY).label("already"),
        func.count().filter(pairs.c.best == FAILED).label("failed"),
    ]


async def _redemption_counts(session, condition) -> tuple[int, int, int]:
    """Codes per account among the redemptions ``condition`` picks: (ok, already, failed)."""
    pairs = _outcomes(None, condition)
    row = (await session.execute(select(*_outcome_counts(pairs)).select_from(pairs))).one()
    return int(row.ok or 0), int(row.already or 0), int(row.failed or 0)


def _redemptions_in(view: View, statement):
    """Keep a statement over ``gift_code_redemptions`` to the accounts ``view`` covers.

    Inside a server that is the redemptions of the accounts that belong to it now; a
    redemption of an account since removed from the list is the owner's to see.
    """
    if not _scoped(view):
        return statement
    return statement.join(RegisteredPlayer, RegisteredPlayer.player_id == GiftCodeRedemption.player_id).where(
        *_in_view(view)
    )


def _code_select(view: View, codes=None):
    """The game's codes with their redemptions among the accounts ``view`` covers: how
    many accounts got each code, already had it or failed, and how many attempts it took.

    ``codes``: only these (a list, or a subquery of codes), and only their redemptions are
    counted. Without it every redemption is counted, which only the list of all codes needs:
    the overviews show six codes, a code's page one.
    """
    pairs = _outcomes(view, *([GiftCodeRedemption.gift_code.in_(codes)] if codes is not None else []))
    redeemed = (
        select(
            pairs.c.gift_code,
            *_outcome_counts(pairs),
            func.count().label("players"),
            # CockroachDB sums integers as DECIMAL, which COALESCE with 0 below refuses.
            cast(func.sum(pairs.c.attempts), BigInteger).label("attempts"),
        )
        .group_by(pairs.c.gift_code)
        .subquery()
    )
    statement = (
        select(
            GiftCode.code,
            GiftCode.discovered_at,
            GiftCode.expires_at,
            GiftCode.auto_redeem_status.label("status"),
            GiftCode.auto_redeem_completed_at.label("completed_at"),
            func.coalesce(redeemed.c.ok, 0).label("ok"),
            func.coalesce(redeemed.c.already, 0).label("already"),
            func.coalesce(redeemed.c.failed, 0).label("failed"),
            func.coalesce(redeemed.c.players, 0).label("players"),
            func.coalesce(redeemed.c.attempts, 0).label("attempts"),
        )
        .select_from(GiftCode)
        .outerjoin(redeemed, redeemed.c.gift_code == GiftCode.code)
    )
    return statement if codes is None else statement.where(GiftCode.code.in_(codes))


_CODE_ORDER = (GiftCode.discovered_at.desc(), GiftCode.code)


def _works(now: datetime):
    """A code the game still takes, as far as the bot knows: not past its date, not refused."""
    return and_(
        or_(GiftCode.expires_at.is_(None), GiftCode.expires_at > now),
        GiftCode.auto_redeem_status != AUTO_REDEEM_REJECTED,
    )


def _recent_codes(view: View, number: int, working_at: datetime | None = None):
    """The codes found last, counted. With ``working_at`` (what both overviews ask for) the
    codes that work at that moment come before newer ones that do not: an old code that
    still works is worth more there than a new one that is over."""
    first = [] if working_at is None else [case((_works(working_at), 0), else_=1)]
    chosen = select(GiftCode.code).order_by(*first, *_CODE_ORDER).limit(number)
    return _code_select(view, codes=chosen).order_by(*_CODE_ORDER)


async def list_codes(session, view: View) -> list[CodeRow]:
    """The game's codes; the counts are of the accounts ``view`` covers."""
    result = await session.execute(_code_select(view).order_by(GiftCode.discovered_at.desc()).limit(2000))
    return _rows(CodeRow, result)


def _failure_reasons(view: View, code: str):
    """Why the code failed, by the accounts it failed for: each account that never got it
    counts once, under the reason of its last failed attempt."""
    pairs = _outcomes(view, GiftCodeRedemption.gift_code == code)
    failed_players = select(pairs.c.player_id).where(pairs.c.best == FAILED)
    last_failure = (
        select(GiftCodeRedemption.player_id, func.max(GiftCodeRedemption.created_at).label("at"))
        .where(GiftCodeRedemption.gift_code == code, _FAILED, GiftCodeRedemption.player_id.in_(failed_players))
        .group_by(GiftCodeRedemption.player_id)
        .subquery()
    )
    reasons = (
        select(GiftCodeRedemption.error_code, GiftCodeRedemption.player_id, GiftCodeRedemption.response_message)
        .join(
            last_failure,
            and_(
                GiftCodeRedemption.player_id == last_failure.c.player_id,
                GiftCodeRedemption.created_at == last_failure.c.at,
            ),
        )
        .where(GiftCodeRedemption.gift_code == code, _FAILED)
        .subquery()
    )
    accounts = func.count(reasons.c.player_id.distinct()).label("count")
    return (
        select(reasons.c.error_code, accounts, func.min(reasons.c.response_message).label("sample"))
        .group_by(reasons.c.error_code)
        .order_by(accounts.desc(), reasons.c.error_code)
    )


def _refusal_of(code: str):
    """The game's last answer that refused ``code`` for everyone, from any account: a code's
    validity is the same in every server, so this is not kept to a view."""
    return (
        select(GiftCodeRedemption.error_code)
        .where(
            GiftCodeRedemption.gift_code == code,
            GiftCodeRedemption.success.is_(False),
            GiftCodeRedemption.error_code.in_(sorted(GLOBAL_CODE_ERROR_CODES)),
        )
        .order_by(GiftCodeRedemption.created_at.desc())
        .limit(1)
    )


async def get_code(session, view: View, code: str) -> CodeDetail | None:
    reads = [
        _execute(_code_select(view, codes=[code])),
        _execute(_failure_reasons(view, code)),
        _execute(_refusal_of(code)),
    ]
    if view.sees_who_added:
        posted = (
            select(
                GiftCodeAnnouncement.channel_id,
                DiscordChannel.name.label("channel_name"),
                DiscordChannel.guild_id,
                GiftCodeAnnouncement.message_id,
                GiftCodeAnnouncement.created_at,
            )
            .outerjoin(DiscordChannel, DiscordChannel.channel_id == GiftCodeAnnouncement.channel_id)
            .where(GiftCodeAnnouncement.gift_code == code)
            .order_by(GiftCodeAnnouncement.created_at)
        )
        if view.guild_id is not None:
            # Where the code was announced in this server, not in the others.
            posted = posted.where(DiscordChannel.guild_id == view.guild_id)
        reads.append(_execute(posted))
    found, errors, refusal, *posted_in = await together(session, *reads)
    row = found.first()
    if row is None:
        return None
    refused_with = refusal.scalar_one_or_none()
    return CodeDetail(
        code=CodeRow.model_validate(dict(row._mapping)),
        errors=_rows(ErrorBreakdown, errors),
        announcements=_rows(Announcement, posted_in[0]) if posted_in else [],
        rejected_reason=refused_with if row.status == AUTO_REDEEM_REJECTED else None,
    )


def _redemption_select(view: View):
    hidden = null().cast(BigInteger)
    statement = select(
        GiftCodeRedemption.id,
        GiftCodeRedemption.gift_code.label("code"),
        GiftCodeRedemption.player_id,
        RegisteredPlayer.player_name,
        (GiftCodeRedemption.user_id if view.is_owner else hidden).label("user_id"),
        (GiftCodeRedemption.guild_id if view.is_owner else hidden).label("guild_id"),
        GiftCodeRedemption.success,
        GiftCodeRedemption.error_code,
        GiftCodeRedemption.response_message.label("message"),
        GiftCodeRedemption.created_at,
    ).select_from(GiftCodeRedemption)
    if _scoped(view):
        return _redemptions_in(view, statement)
    return statement.outerjoin(RegisteredPlayer, RegisteredPlayer.player_id == GiftCodeRedemption.player_id)


async def _codes_named(session, text: str) -> list[str]:
    """The codes a typed text stands for, as stored: the code itself in any letter case, or
    else every code that contains it (``xmas`` finds ``XMAS2026``). The few hundred codes
    are looked up here, so the log is then filtered by exact codes, which its index serves.
    A text that names no known code stays itself: the log may hold a code the bot never
    listed."""
    found = (
        await session.execute(
            select(GiftCode.code).where(_contains(GiftCode.code, text)).order_by(*_CODE_ORDER).limit(50)
        )
    ).scalars().all()
    if text in found:
        return [text]
    same = [code for code in found if code.casefold() == text.casefold()]
    return same or list(found) or [text]


REDEMPTION_RESULTS = ("ok", "already", "failed")


async def list_redemptions(
    session,
    view: View,
    *,
    code: str = "",
    player: str = "",
    result: str = "",
    error: str = "",
    mine: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> RedemptionList:
    """The log, newest first: every attempt, retries included.

    ``code`` is matched as ``_codes_named`` reads it; ``result`` is ``ok``, ``already`` or
    ``failed``; ``error`` (a failure's code) applies only to failures; ``mine`` keeps the
    accounts the visitor added. The counts of failure reasons follow the code, player and
    ``mine`` filters, so they match what the list can show.
    """
    codes = await _codes_named(session, code) if code else []
    narrowing = []
    if codes:
        narrowing.append(GiftCodeRedemption.gift_code.in_(codes))
    if player:
        narrowing.append(
            or_(GiftCodeRedemption.player_id == player, _contains(RegisteredPlayer.player_name, player))
        )
    if mine:
        narrowing.append(RegisteredPlayer.added_by_user_id == view.user_id)
    conditions = list(narrowing)
    if result == "ok":
        conditions.append(_SUCCEEDED)
    elif result == "already":
        conditions.append(_ALREADY)
    elif result == "failed":
        conditions.append(_FAILED)
    if error and result not in ("ok", "already"):
        conditions.append(_FAILED)
        conditions.append(GiftCodeRedemption.error_code == error)

    needs_accounts = bool(player or mine)

    def over_accounts(statement):
        if _scoped(view):
            return _redemptions_in(view, statement)
        if needs_accounts:
            # Only a search by name or by who added needs the accounts; otherwise the log alone.
            return statement.outerjoin(RegisteredPlayer, RegisteredPlayer.player_id == GiftCodeRedemption.player_id)
        return statement

    occurrences = func.count().label("count")
    total, rows, error_codes = await together(
        session,
        _execute(over_accounts(select(func.count()).select_from(GiftCodeRedemption)).where(*conditions)),
        _execute(
            _redemption_select(view)
            .where(*conditions)
            .order_by(GiftCodeRedemption.created_at.desc(), GiftCodeRedemption.id.desc())
            .limit(limit)
            .offset(offset)
        ),
        _execute(
            over_accounts(select(GiftCodeRedemption.error_code, occurrences).select_from(GiftCodeRedemption))
            .where(_FAILED, GiftCodeRedemption.error_code.is_not(None), *narrowing)
            .group_by(GiftCodeRedemption.error_code)
            .order_by(occurrences.desc(), GiftCodeRedemption.error_code)
            .limit(40)
        ),
    )
    return RedemptionList(
        rows=_rows(RedemptionRow, rows),
        total=total.scalar_one(),
        error_codes=_rows(ErrorCodeCount, error_codes),
        codes=codes,
    )


# --- reminders and translations --------------------------------------------------------


def _reminder_select():
    return (
        select(
            ScheduledReminder.id,
            ScheduledReminder.guild_id,
            ScheduledReminder.channel_id,
            DiscordChannel.name.label("channel_name"),
            ScheduledReminder.reminder_time,
            ScheduledReminder.role_names_json,
            ScheduledReminder.message,
            ScheduledReminder.repeat_every_days,
            ScheduledReminder.is_active,
            ScheduledReminder.created_by_user_id.label("created_by"),
            func.coalesce(User.display_name, User.username).label("created_by_name"),
            ScheduledReminder.last_sent_at,
            ScheduledReminder.last_error,
            ScheduledReminder.created_at,
            ScheduledReminder.calendar_events.is_not(None).label("from_calendar"),
            ScheduledReminder.calendar_events,
            ScheduledReminder.calendar_details,
        )
        .select_from(ScheduledReminder)
        .outerjoin(User, User.id == ScheduledReminder.created_by_user_id)
        .outerjoin(DiscordChannel, DiscordChannel.channel_id == ScheduledReminder.channel_id)
    )


def _strings(value: str | None) -> list[str]:
    try:
        parsed = json.loads(value or "[]")
    except ValueError:
        return []
    return [str(entry).strip() for entry in parsed if str(entry).strip()] if isinstance(parsed, list) else []


def _mentioned(value: str | None) -> list[str]:
    """Whom a reminder mentions. Saved without targets it has always mentioned @everyone."""
    return [name for name in _strings(value) or ["everyone"] if name.casefold() != NO_PING]


async def _role_names(session, ids: Iterable[str]) -> dict[str, str]:
    """The names of the roles that reminders store by their id."""
    numbers = {number for number in map(parse_id, ids) if number is not None}
    if not numbers:
        return {}
    rows = await session.execute(select(DiscordRole.role_id, DiscordRole.name).where(DiscordRole.role_id.in_(numbers)))
    return {str(row.role_id): row.name for row in rows}


def _ping_events(keys: str | None, details: str | None) -> list[PingEvent]:
    """What a calendar ping announces: from its stored details, or for an older ping from
    the ids of its occurrences (``castle-battle@2026-12-09T12:00Z``)."""
    parsed = parse_details(details)
    if parsed is not None:
        return [PingEvent(art=item.art, title=item.title, category=item.category) for item in parsed.items]
    events = []
    for key in _strings(keys):
        slot = key.partition("@")[0]
        art = BEAR_TRAP_KEY if bear_trap_of(slot) is not None else slot.partition(":")[0]
        events.append(PingEvent(art=art, title=title_of_slot(slot)))
    return events


async def _reminders(session, result) -> list[ReminderRow]:
    rows = [(dict(row._mapping), _mentioned(row.role_names_json)) for row in result]
    names = await _role_names(session, (role for _, mentioned in rows for role in mentioned))
    reminders = []
    for fields, mentioned in rows:
        del fields["role_names_json"]
        fields["roles"] = [names.get(role, role) for role in mentioned]
        fields["events"] = _ping_events(fields.pop("calendar_events", None), fields.pop("calendar_details", None))
        reminders.append(ReminderRow.model_validate(fields))
    return reminders


_REMINDER_ORDER = (ScheduledReminder.is_active.desc(), ScheduledReminder.reminder_time)


async def list_reminders(session) -> list[ReminderRow]:
    return await _reminders(session, await session.execute(_reminder_select().order_by(*_REMINDER_ORDER).limit(1000)))


async def get_reminder(session, reminder_id: int) -> ReminderRow | None:
    found = await _reminders(session, await session.execute(_reminder_select().where(ScheduledReminder.id == reminder_id)))
    return found[0] if found else None


def _translation_select():
    return (
        select(
            TranslationLog.id,
            TranslationLog.user_id,
            func.coalesce(User.display_name, User.username).label("user_name"),
            TranslationLog.guild_id,
            TranslationLog.channel_id,
            DiscordChannel.name.label("channel_name"),
            TranslationLog.source_language,
            TranslationLog.target_language,
            TranslationLog.original_text.label("original"),
            TranslationLog.translated_text.label("translated"),
            TranslationLog.translation_type.label("type"),
            TranslationLog.created_at,
        )
        .select_from(TranslationLog)
        .outerjoin(User, User.id == TranslationLog.user_id)
        .outerjoin(DiscordChannel, DiscordChannel.channel_id == TranslationLog.channel_id)
    )


async def list_translations(session) -> list[TranslationRow]:
    result = await session.execute(_translation_select().order_by(TranslationLog.created_at.desc()).limit(500))
    return _rows(TranslationRow, result)


# --- servers ---------------------------------------------------------------------------


async def _guild_rows(session, guild_id: int | None = None) -> list[GuildRow]:
    """Servers the bot is in, or known by their saved settings or the commands used in them."""
    today = _now().date()
    settings_query = select(GuildConfiguration)
    names_query = select(DiscordGuild)
    usage_query = (
        select(
            CommandUsageDaily.guild_id,
            func.sum(CommandUsageDaily.uses).label("total"),
            func.sum(CommandUsageDaily.uses)
            .filter(CommandUsageDaily.usage_date >= today - timedelta(days=30))
            .label("recent"),
            func.max(CommandUsageDaily.usage_date).label("last_used"),
        )
        .where(CommandUsageDaily.guild_id != 0)  # 0 stands for direct messages
        .group_by(CommandUsageDaily.guild_id)
    )
    # A server's roster is the accounts added from it.
    roster_query = (
        select(RegisteredPlayer.added_in_guild_id, func.count().label("players"))
        .where(RegisteredPlayer.added_in_guild_id.is_not(None))
        .group_by(RegisteredPlayer.added_in_guild_id)
    )
    reminders_query = (
        select(ScheduledReminder.guild_id, func.count().label("reminders"))
        .where(ScheduledReminder.is_active.is_(True), ScheduledReminder.guild_id.is_not(None))
        .group_by(ScheduledReminder.guild_id)
    )
    if guild_id is not None:
        settings_query = settings_query.where(GuildConfiguration.guild_id == guild_id)
        usage_query = usage_query.where(CommandUsageDaily.guild_id == guild_id)
        names_query = names_query.where(DiscordGuild.guild_id == guild_id)
        roster_query = roster_query.where(RegisteredPlayer.added_in_guild_id == guild_id)
        reminders_query = reminders_query.where(ScheduledReminder.guild_id == guild_id)

    # In one go: the counts are of every server, and only the listed ones are looked up.
    settings, usage, names, roster, reminders = await together(
        session,
        *(_execute(query) for query in (settings_query, usage_query, names_query, roster_query, reminders_query)),
    )
    settings = {entry.guild_id: entry for entry in settings.scalars()}
    usage = {row.guild_id: row for row in usage}
    names = {entry.guild_id: entry for entry in names.scalars()}
    roster = {row.added_in_guild_id: row.players for row in roster}
    reminders = {row.guild_id: row.reminders for row in reminders}
    ids = set(settings) | set(usage) | {key for key, entry in names.items() if entry.bot_present}
    if not ids:
        return []

    rows = []
    for identifier in ids:
        saved = settings.get(identifier)
        used = usage.get(identifier)
        known = names.get(identifier)
        rows.append(
            GuildRow(
                id=identifier,
                name=known.name if known else None,
                icon=server_icon(identifier, known.icon_hash) if known else None,
                bot_present=known.bot_present if known else None,
                member_count=known.member_count if known else None,
                configured=saved is not None,
                kingdom_id=saved.kingdom_id if saved else None,
                time_zone=saved.time_zone if saved else None,
                translation_languages=saved.translation_languages if saved else None,
                use_random_replies=bool(saved and saved.use_random_replies),
                update_news_enabled=bool(saved and saved.update_news_enabled),
                manager_role_id=saved.manager_role_id if saved else None,
                gift_code_channel_id=saved.gift_code_channel_id if saved else None,
                calendar_channel_id=saved.calendar_channel_id if saved else None,
                calendar_last_posted_on=saved.calendar_last_posted_on if saved else None,
                update_news_channel_id=saved.update_news_channel_id if saved else None,
                update_news_last_id=saved.update_news_last_id if saved else None,
                created_at=saved.created_at if saved else None,
                updated_at=saved.updated_at if saved else None,
                uses_30d=int(used.recent or 0) if used else 0,
                uses_total=int(used.total or 0) if used else 0,
                last_used_on=used.last_used if used else None,
                roster_players=roster.get(identifier, 0),
                reminders=reminders.get(identifier, 0),
            )
        )
    rows.sort(key=lambda row: (-row.uses_30d, int(row.id)))
    return rows


def _channel_select(guild_id: int):
    return (
        select(
            DiscordChannel.channel_id.label("id"),
            DiscordChannel.name,
            DiscordChannel.kind,
            DiscordChannel.category_id,
            DiscordChannel.position,
            DiscordChannel.bot_can_post,
        )
        .where(DiscordChannel.guild_id == guild_id)
        .order_by(DiscordChannel.position, DiscordChannel.channel_id)
    )


def _role_select(guild_id: int):
    return (
        select(
            DiscordRole.role_id.label("id"),
            DiscordRole.name,
            DiscordRole.position,
            DiscordRole.color,
            DiscordRole.mentionable,
            DiscordRole.managed,
        )
        .where(DiscordRole.guild_id == guild_id)
        .order_by(DiscordRole.position.desc(), DiscordRole.role_id)
    )


async def list_guilds(session) -> list[GuildRow]:
    return await _guild_rows(session)


async def get_guild(session, guild_id: int) -> GuildDetail | None:
    today = _now().date()
    uses = func.sum(CommandUsageDaily.uses).label("uses")
    rows, commands, usage_by_day, reminders, translations, channels, roles, people = await together(
        session,
        lambda own: _guild_rows(own, guild_id),
        _execute(
            select(CommandUsageDaily.command_name.label("command"), uses)
            .where(CommandUsageDaily.guild_id == guild_id)
            .group_by(CommandUsageDaily.command_name)
            .order_by(uses.desc())
        ),
        _execute(
            select(CommandUsageDaily.usage_date.label("day"), uses)
            .where(CommandUsageDaily.guild_id == guild_id, CommandUsageDaily.usage_date >= today - timedelta(days=29))
            .group_by(CommandUsageDaily.usage_date)
            .order_by(CommandUsageDaily.usage_date)
        ),
        _execute(_reminder_select().where(ScheduledReminder.guild_id == guild_id).order_by(*_REMINDER_ORDER)),
        _execute(select(func.count()).select_from(TranslationLog).where(TranslationLog.guild_id == guild_id)),
        _execute(_channel_select(guild_id)),
        _execute(_role_select(guild_id)),
        _execute(
            select(func.count(), func.count().filter(DiscordMember.is_manager.is_(True))).where(
                DiscordMember.guild_id == guild_id
            )
        ),
    )
    if not rows:
        return None
    translations, people = translations.scalar_one(), people.one()
    return GuildDetail(
        guild=rows[0],
        languages=[
            LanguageChoice(code=language.code, name=language.name, native=language.native, flag=language.flag)
            for language in languages_from_setting(rows[0].translation_languages)
        ],
        channels=_rows(ChannelRow, channels),
        roles=_rows(RoleRow, roles),
        members=int(people[0] or 0),
        managers=int(people[1] or 0),
        commands=_rows(CommandUse, commands),
        usage_by_day=_rows(DayUses, usage_by_day),
        reminders=await _reminders(session, reminders),
        translations=translations,
    )


# --- overview and search ---------------------------------------------------------------


async def _redemptions_by_day(session, view: View, first_day: date) -> list[DayCount]:
    """Accounts per day and outcome since ``first_day``: each account counts once per code,
    with the best outcome of its attempts in these days, on the (UTC) day of the last one."""
    pairs = _outcomes(view, GiftCodeRedemption.created_at >= _start_of_day(first_day))
    day = utc_day(pairs.c.last_at).label("day")
    return _rows(
        DayCount,
        await session.execute(select(day, *_outcome_counts(pairs)).select_from(pairs).group_by(day).order_by(day)),
    )


def _redemption_totals(by_day: list[DayCount]) -> dict[str, int]:
    """The thirty days of ``_redemptions_by_day`` added up, for the overviews' totals."""
    return {
        "redemptions_30d": sum(entry.ok + entry.already + entry.failed for entry in by_day),
        "redemptions_ok_30d": sum(entry.ok for entry in by_day),
        "redemptions_already_30d": sum(entry.already for entry in by_day),
    }


def _code_counts(now: datetime) -> list:
    return [
        _count(GiftCode).label("codes"),
        _count(GiftCode, _works(now)).label("codes_active"),
        _count(GiftCode, GiftCode.auto_redeem_status == "pending").label("codes_pending"),
    ]


def _total_counts(now: datetime) -> list:
    return [
        _count(RegisteredPlayer).label("players"),
        _count(RegisteredPlayer, RegisteredPlayer.enabled.is_(True)).label("players_enabled"),
        *_code_counts(now),
        _count(User).label("users"),
        _count(User, User.last_seen > now - timedelta(days=7)).label("users_active_7d"),
        _count(GuildConfiguration).label("guilds"),
        _count(ScheduledReminder, ScheduledReminder.is_active.is_(True)).label("reminders_active"),
        _count(
            ScheduledReminder,
            ScheduledReminder.is_active.is_(True),
            ScheduledReminder.last_error.is_not(None),
        ).label("reminders_failing"),
        _count(TranslationLog).label("translations"),
    ]


def _command_uses(first_day: date, number: int):
    """The commands used most since ``first_day``."""
    uses = func.sum(CommandUsageDaily.uses).label("uses")
    return (
        select(CommandUsageDaily.command_name.label("command"), uses)
        .where(CommandUsageDaily.usage_date >= first_day)
        .group_by(CommandUsageDaily.command_name)
        .order_by(uses.desc())
        .limit(number)
    )


async def get_overview(session, view: View) -> Overview:
    """Everything at a glance: for owners."""
    now = _now()
    first_day = now.date() - timedelta(days=29)
    totals, by_day, recent_codes, commands, failing_reminders, recent_users = await together(
        session,
        _execute(select(*_total_counts(now))),
        lambda own: _redemptions_by_day(own, view, first_day),
        _execute(_recent_codes(view, 6, now)),
        _execute(_command_uses(first_day, 10)),
        _execute(
            _reminder_select()
            .where(ScheduledReminder.is_active.is_(True), ScheduledReminder.last_error.is_not(None))
            .order_by(ScheduledReminder.reminder_time)
            .limit(10)
        ),
        _execute(_user_select(users=_latest_users(6)).order_by(User.last_seen.desc(), User.id)),
    )
    totals = totals.one()
    recent_codes = _rows(CodeRow, recent_codes)
    commands = _rows(CommandUse, commands)
    failing_reminders = await _reminders(session, failing_reminders)
    recent_users = _rows(UserRow, recent_users)
    return Overview(
        totals=Totals(**dict(totals._mapping), **_redemption_totals(by_day)),
        redemptions_by_day=by_day,
        commands=commands,
        recent_codes=recent_codes,
        failing_reminders=failing_reminders,
        recent_users=recent_users,
    )


async def get_dashboard(session, view: View) -> Dashboard:
    """The overview's numbers alone: no user, server or reminder row is read."""
    now = _now()
    first_day = now.date() - timedelta(days=29)
    totals, by_day, recent_codes, commands = await together(
        session,
        _execute(select(*_total_counts(now))),
        lambda own: _redemptions_by_day(own, view, first_day),
        _execute(_recent_codes(view, 5)),
        _execute(_command_uses(first_day, 5)),
    )
    return Dashboard(
        totals=Totals(**dict(totals.one()._mapping), **_redemption_totals(by_day)),
        commands=_rows(CommandUse, commands),
        recent_codes=_rows(CodeRow, recent_codes),
    )


def _server_setup(guild_id: int):
    """What of a server's settings the bot's features wait for."""
    return select(
        GuildConfiguration.kingdom_id, GuildConfiguration.gift_code_channel_id, GuildConfiguration.calendar_channel_id
    ).where(GuildConfiguration.guild_id == guild_id)


def setup_of(row) -> ServerSetup:
    """``_server_setup``'s row as what is set; a server without saved settings has nothing set."""
    if row is None:
        return ServerSetup(kingdom=False, gift_code_channel=False, calendar_channel=False)
    return ServerSetup(
        kingdom=row.kingdom_id is not None,
        gift_code_channel=row.gift_code_channel_id is not None,
        calendar_channel=row.calendar_channel_id is not None,
    )


async def get_server_overview(
    session, view: View, *, operator_ids: frozenset[int] = frozenset(), with_setup: bool = False
) -> tuple[ServerTotals, list[DayCount], list[CodeRow], ServerSetup | None]:
    """One server at a glance: its accounts and what was redeemed for them.

    ``operator_ids`` are the bot's operators: what they add does not count toward the
    server's limit (``PlayerRegistryService.count_server_accounts``). ``with_setup`` (for
    its managers) also tells which settings are still missing.
    """
    now = _now()
    first_day = now.date() - timedelta(days=29)
    here = RegisteredPlayer.added_in_guild_id == view.guild_id
    counted = [here]
    if operator_ids:
        counted.append(RegisteredPlayer.added_by_user_id.not_in(sorted(operator_ids)))
    reads = [
        _execute(
            select(
                _count(RegisteredPlayer, here).label("players"),
                _count(RegisteredPlayer, here, RegisteredPlayer.enabled.is_(True)).label("players_enabled"),
                _count(RegisteredPlayer, here, RegisteredPlayer.added_by_user_id == view.user_id).label("my_players"),
                _count(RegisteredPlayer, RegisteredPlayer.added_by_user_id == view.user_id).label("my_owned"),
                _count(RegisteredPlayer, *counted).label("limit_used"),
                *_code_counts(now),
            )
        ),
        lambda own: _redemptions_by_day(own, view, first_day),
        _execute(_recent_codes(view, 6, now)),
    ]
    if with_setup:
        reads.append(_execute(_server_setup(view.guild_id)))
    totals, by_day, recent_codes, *setup = await together(session, *reads)
    totals, recent_codes = totals.one(), _rows(CodeRow, recent_codes)
    return (
        ServerTotals(**dict(totals._mapping), **_redemption_totals(by_day)),
        by_day,
        recent_codes,
        setup_of(setup[0].first()) if setup else None,
    )


async def count_owned(session, user_id: int) -> int:
    """Every account one person added, in any server or none: what the per-person limits count."""
    found = await session.execute(
        select(func.count()).select_from(RegisteredPlayer).where(RegisteredPlayer.added_by_user_id == user_id)
    )
    return int(found.scalar_one())


async def public_signup_counts(session) -> tuple[int, int, int]:
    """The public sign-up's accounts: (all, switched on, people who added them)."""
    row = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(RegisteredPlayer.enabled.is_(True)),
                func.count(func.distinct(RegisteredPlayer.added_by_user_id)),
            ).where(_PUBLIC)
        )
    ).one()
    return int(row[0]), int(row[1] or 0), int(row[2] or 0)


async def user_name(session, user_id: int) -> str | None:
    """A Discord account's name as the bot or the site recorded it."""
    return (
        await session.execute(select(func.coalesce(User.display_name, User.username)).where(User.id == user_id))
    ).scalar_one_or_none()


async def is_present_server(session, guild_id: int) -> bool:
    """Whether the bot is in this server now."""
    found = await session.execute(
        select(DiscordGuild.guild_id).where(DiscordGuild.guild_id == guild_id, DiscordGuild.bot_present.is_(True))
    )
    return found.first() is not None


async def _search_guilds(session, term: str, number: int | None) -> list[SearchGuild]:
    """Servers by name, by id, or by the kingdom chosen in their settings."""
    found: dict[int, SearchGuild] = {}
    by_name = (
        select(DiscordGuild.guild_id.label("id"), DiscordGuild.name, GuildConfiguration.kingdom_id)
        .outerjoin(GuildConfiguration, GuildConfiguration.guild_id == DiscordGuild.guild_id)
        .where(_contains(DiscordGuild.name, term))
        .order_by(DiscordGuild.bot_present.desc(), func.lower(DiscordGuild.name))
        .limit(5)
    )
    reads = [_execute(by_name)]
    if number is not None:
        reads.append(
            _execute(
                select(GuildConfiguration.guild_id.label("id"), DiscordGuild.name, GuildConfiguration.kingdom_id)
                .outerjoin(DiscordGuild, DiscordGuild.guild_id == GuildConfiguration.guild_id)
                .where(or_(GuildConfiguration.guild_id == number, GuildConfiguration.kingdom_id == number))
                .limit(5)
            )
        )
    for result in await together(session, *reads):
        for row in _rows(SearchGuild, result):
            found.setdefault(int(row.id), row)
    return list(found.values())[:5]


def _first(condition):
    """Order rows that meet the condition before the rest."""
    return case((condition, 0), else_=1)


async def search(session, view: View, term: str) -> SearchResults:
    """Accounts ``view`` covers and the game's codes; Discord accounts and servers only in
    the owner's search of everything."""
    number = parse_id(term)
    name = func.lower(RegisteredPlayer.player_name)
    players_query = (
        select(RegisteredPlayer.player_id, RegisteredPlayer.player_name.label("name"), RegisteredPlayer.kingdom)
        .where(
            or_(_contains(RegisteredPlayer.player_name, term), _contains(RegisteredPlayer.player_id, term)),
            *_in_view(view),
        )
        .order_by(
            _first(RegisteredPlayer.player_id == term),
            _first(name == term.lower()),
            _first(RegisteredPlayer.player_name.istartswith(term, autoescape=True)),
            name,
        )
        .limit(8)
    )
    reads = [
        _execute(players_query),
        _execute(
            select(GiftCode.code).where(_contains(GiftCode.code, term)).order_by(GiftCode.discovered_at.desc()).limit(5)
        ),
    ]
    if view.is_owner and not _scoped(view):
        user_match = or_(_contains(User.username, term), _contains(User.display_name, term))
        if number is not None:
            user_match = or_(user_match, User.id == number)
        reads += [
            _execute(
                select(User.id, User.username, User.display_name, User.avatar_hash)
                .where(user_match)
                .order_by(User.last_seen.desc())
                .limit(6)
            ),
            lambda own: _search_guilds(own, term, number),
        ]
    players, codes, *everything = await together(session, *reads)
    users, guilds = (_rows(SearchUser, everything[0]), everything[1]) if everything else ([], [])
    return SearchResults(
        users=users,
        players=_rows(SearchPlayer, players),
        codes=_rows(SearchCode, codes),
        guilds=guilds,
    )


# --- a server's manager pages: settings, reminders, running a code again ----------------
# Every read here is of one server, named by the address and already checked against the
# visitor (``api/deps.py``: ``managers_only``). Nothing of another server is selected.


async def get_stored_settings(session, guild_id: int) -> GuildSettings:
    """The server's settings; the defaults for a server the bot has not written a row for."""
    row = (
        await session.execute(select(GuildConfiguration).where(GuildConfiguration.guild_id == guild_id))
    ).scalar_one_or_none()
    return GuildSettings.from_model(row) if row is not None else GuildSettings(guild_id=guild_id)


async def get_server_facts(session, guild_id: int, *, may_change_manager_role: bool) -> ServerFacts:
    """The server's channels and roles as the bot wrote them down: what a settings form is
    checked against before the bot is asked (the bot checks again against Discord)."""
    channels, roles = await together(
        session,
        _execute(
            select(DiscordChannel.channel_id).where(
                DiscordChannel.guild_id == guild_id, DiscordChannel.kind.in_(sorted(TEXT_CHANNEL_KINDS))
            )
        ),
        _execute(select(DiscordRole.role_id, DiscordRole.managed).where(DiscordRole.guild_id == guild_id)),
    )
    return ServerFacts(
        text_channel_ids=frozenset(row.channel_id for row in channels),
        roles={row.role_id: not row.managed for row in roles},
        may_change_manager_role=may_change_manager_role,
    )


async def get_server_settings(session, guild_id: int, *, can_change_manager_role: bool) -> ServerSettings:
    settings, channels, roles = await together(
        session,
        lambda own: get_stored_settings(own, guild_id),
        _execute(_channel_select(guild_id)),
        _execute(_role_select(guild_id)),
    )
    roles = [dict(row._mapping) for row in roles]
    return ServerSettings(
        settings=settings_values(settings),
        can_change_manager_role=can_change_manager_role,
        channels=_rows(ChannelRow, channels),
        roles=[RoleChoice.model_validate({**role, "assignable": not role["managed"]}) for role in roles],
        languages=[
            {"code": language.code, "name": language.name, "native": language.native, "flag": language.flag}
            for language in SERVER_LANGUAGES
        ],
        max_languages=MAX_SERVER_LANGUAGES,
        time_zones=known_time_zones(),
    )


async def get_time_zone(session, guild_id: int) -> str:
    """The timezone a server's reminder times are entered in."""
    stored = (
        await session.execute(select(GuildConfiguration.time_zone).where(GuildConfiguration.guild_id == guild_id))
    ).scalar_one_or_none()
    return canonical_time_zone(stored) or DEFAULT_TIME_ZONE


def _reminder_of(guild_id: int):
    """A server's reminders. Ones made before reminders recorded their server are found
    by their channel."""
    channels = select(DiscordChannel.channel_id).where(DiscordChannel.guild_id == guild_id)
    return or_(
        ScheduledReminder.guild_id == guild_id,
        ScheduledReminder.guild_id.is_(None) & ScheduledReminder.channel_id.in_(channels),
    )


async def _server_reminders(session, result, time_zone: str) -> list[ServerReminder]:
    zone = ZoneInfo(time_zone)
    reminders = []
    for row in await _reminders(session, result):
        local = row.reminder_time.astimezone(zone).strftime("%Y-%m-%d %H:%M")
        reminders.append(ServerReminder(**row.model_dump(), local_time=local, time_zone=time_zone))
    return reminders


async def list_server_reminders(session, guild_id: int, *, active_only: bool = True) -> ServerReminders:
    statement = _reminder_select().where(_reminder_of(guild_id))
    if active_only:
        statement = statement.where(ScheduledReminder.is_active.is_(True))
    time_zone, reminders, channels, roles = await together(
        session,
        lambda own: get_time_zone(own, guild_id),
        _execute(statement.order_by(*_REMINDER_ORDER).limit(500)),
        lambda own: list_text_channels(own, guild_id),
        lambda own: list_roles(own, guild_id),
    )
    return ServerReminders(
        time_zone=time_zone,
        reminders=await _server_reminders(session, reminders, time_zone),
        channels=channels,
        roles=roles,
    )


async def get_server_reminder(session, guild_id: int, reminder_id: int) -> ServerReminder | None:
    """One reminder of this server; None for another server's, as for one that is not there."""
    result, time_zone = await together(
        session,
        _execute(_reminder_select().where(ScheduledReminder.id == reminder_id, _reminder_of(guild_id))),
        lambda own: get_time_zone(own, guild_id),
    )
    found = await _server_reminders(session, result, time_zone)
    return found[0] if found else None


async def get_kingdom(session, guild_id: int) -> int | None:
    """The server's kingdom, as ``/settings`` sets it."""
    return (
        await session.execute(select(GuildConfiguration.kingdom_id).where(GuildConfiguration.guild_id == guild_id))
    ).scalar_one_or_none()


async def get_game_facts(session, guild_id: int) -> tuple[int | None, str]:
    """The server's kingdom and time zone in one read: what every game page starts from."""
    row = (
        await session.execute(
            select(GuildConfiguration.kingdom_id, GuildConfiguration.time_zone).where(
                GuildConfiguration.guild_id == guild_id
            )
        )
    ).first()
    if row is None:
        return None, DEFAULT_TIME_ZONE
    return row.kingdom_id, canonical_time_zone(row.time_zone) or DEFAULT_TIME_ZONE


async def get_calendar_ping_setting(session, guild_id: int) -> PingSettings | None:
    """The server's event pings (services/calendar_ping_service.py), or None when never set."""
    row = (
        await session.execute(select(CalendarPingSetting).where(CalendarPingSetting.guild_id == guild_id))
    ).scalar_one_or_none()
    return PingSettings.from_model(row) if row is not None else None


async def are_roles_of(session, guild_id: int, role_ids: Iterable[int]) -> bool:
    wanted = set(role_ids)
    if not wanted:
        return True
    found = await session.execute(
        select(DiscordRole.role_id).where(DiscordRole.guild_id == guild_id, DiscordRole.role_id.in_(wanted))
    )
    return set(found.scalars()) == wanted


async def list_text_channels(session, guild_id: int) -> list[ChannelRow]:
    return _rows(
        ChannelRow,
        await session.execute(_channel_select(guild_id).where(DiscordChannel.kind.in_(sorted(TEXT_CHANNEL_KINDS)))),
    )


async def list_roles(session, guild_id: int) -> list[RoleRow]:
    return _rows(RoleRow, await session.execute(_role_select(guild_id)))


async def list_calendar_pings(session, guild_id: int, time_zone: str, now: datetime, limit: int = 10) -> list[ServerReminder]:
    """The server's next pings before calendar events."""
    result = await session.execute(
        _reminder_select()
        .where(
            ScheduledReminder.guild_id == guild_id,
            ScheduledReminder.calendar_events.is_not(None),
            ScheduledReminder.is_active.is_(True),
            or_(ScheduledReminder.expires_at.is_(None), ScheduledReminder.expires_at > now),
        )
        .order_by(ScheduledReminder.reminder_time)
        .limit(limit)
    )
    return await _server_reminders(session, result, time_zone)


async def is_text_channel_of(session, guild_id: int, channel_id: int) -> bool:
    found = await session.execute(
        select(DiscordChannel.channel_id).where(
            DiscordChannel.guild_id == guild_id,
            DiscordChannel.channel_id == channel_id,
            DiscordChannel.kind.in_(sorted(TEXT_CHANNEL_KINDS)),
        )
    )
    return found.first() is not None


async def get_rerun_state(session, code: str, guild_id: int, *, is_owner: bool) -> RerunState | None:
    """When this server's managers may run the code again: the bot's own rule, from the
    time it wrote down for this server. Another server's runs are not part of the answer."""
    found, last = await together(
        session,
        _execute(select(GiftCode.code, GiftCode.auto_redeem_status, GiftCode.expires_at).where(GiftCode.code == code)),
        _execute(select(GiftCodeRerun.rerun_at).where(GiftCodeRerun.gift_code == code, GiftCodeRerun.guild_id == guild_id)),
    )
    row, last = found.first(), last.scalar_one_or_none()
    if row is None:
        return None
    if last is not None and last.tzinfo is None:
        last = last.replace(tzinfo=UTC)
    next_at = None
    if last is not None and not is_owner:
        allowed_at = last + timedelta(seconds=MANAGER_RERUN_INTERVAL_SECONDS)
        next_at = allowed_at if allowed_at > _now() else None
    status = row.auto_redeem_status
    expires_at = row.expires_at
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    expired = expires_at is not None and expires_at <= _now()
    return RerunState(
        code=row.code,
        status=status,
        expired=expired,
        last_rerun_at=last,
        next_rerun_at=next_at,
        # A code the game refused for everyone, or whose date has passed, would only be refused again.
        can_rerun=next_at is None and not expired and status not in (AUTO_REDEEM_PENDING, AUTO_REDEEM_REJECTED),
    )
