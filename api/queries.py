"""Every database read of the web site. SELECT only.

The statements are SQLAlchemy expressions that mean the same on CockroachDB (production)
and SQLite (tests): moments such as "seven days ago" are worked out here rather than with
database functions, and ids are passed as numbers and returned for the schemas to turn
into strings.

Reads that a signed-in ``user`` may make take ``private``. It is off unless the caller is
an admin, and then nothing about Discord accounts or servers is selected: who added a
player, who asked for a redemption and where, where a code was announced.
"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import BigInteger, Date, String, case, func, null, or_, select, union
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.functions import FunctionElement

from api.schemas import (
    Announcement,
    ChannelRow,
    CodeDetail,
    CodeRow,
    CommandUse,
    DayCount,
    DayUses,
    ErrorBreakdown,
    ErrorCodeCount,
    GuildDetail,
    GuildRow,
    KingdomCount,
    Overview,
    PlayerDetail,
    PlayerList,
    PlayerRow,
    RedemptionList,
    RedemptionRow,
    ReminderRow,
    SearchCode,
    SearchGuild,
    SearchPlayer,
    SearchResults,
    SearchUser,
    Totals,
    TranslationRow,
    UserDetail,
    UserRow,
    server_icon,
)
from db.models import (
    CommandUsageDaily,
    DiscordChannel,
    DiscordGuild,
    GiftCode,
    GiftCodeAnnouncement,
    GiftCodeRedemption,
    GuildConfiguration,
    RegisteredPlayer,
    ScheduledReminder,
    TranslationLog,
    User,
)

# Discord ids and row ids are 64-bit; a longer number in a URL names nothing.
MAX_ID = 2**63 - 1


def parse_id(value: str) -> int | None:
    """The id a URL names, or None when it cannot be one."""
    if not value.isascii() or not value.isdigit() or len(value) > 20:
        return None
    number = int(value)
    return number if number <= MAX_ID else None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _start_of_day(day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=timezone.utc)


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


# --- users -----------------------------------------------------------------------------


def _user_select():
    players = (
        select(RegisteredPlayer.added_by_user_id.label("uid"), func.count().label("n"))
        .group_by(RegisteredPlayer.added_by_user_id)
        .subquery()
    )
    translations = (
        select(TranslationLog.user_id.label("uid"), func.count().label("n")).group_by(TranslationLog.user_id).subquery()
    )
    redemptions = (
        select(GiftCodeRedemption.user_id.label("uid"), func.count().label("n"))
        .group_by(GiftCodeRedemption.user_id)
        .subquery()
    )
    return (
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


async def is_known_user(session, user_id: int) -> bool:
    """True once the bot has met this Discord account (it used a command or the translator)."""
    return (await session.execute(select(User.id).where(User.id == user_id))).first() is not None


async def list_users(session) -> list[UserRow]:
    result = await session.execute(_user_select().order_by(User.last_seen.desc()).limit(2000))
    return _rows(UserRow, result)


async def get_user(session, user_id: int) -> UserDetail | None:
    row = (await session.execute(_user_select().where(User.id == user_id))).first()
    if row is None:
        return None
    players = await session.execute(
        _player_select(private=True)
        .where(RegisteredPlayer.added_by_user_id == user_id)
        .order_by(RegisteredPlayer.created_at.desc())
        .limit(500)
    )
    translations = await session.execute(
        _translation_select()
        .where(TranslationLog.user_id == user_id)
        .order_by(TranslationLog.created_at.desc())
        .limit(30)
    )
    ok, failed = await _redemption_counts(session, GiftCodeRedemption.user_id == user_id)
    guilds = await session.execute(
        union(
            select(TranslationLog.guild_id).where(
                TranslationLog.user_id == user_id, TranslationLog.guild_id.is_not(None)
            ),
            select(GiftCodeRedemption.guild_id).where(
                GiftCodeRedemption.user_id == user_id, GiftCodeRedemption.guild_id.is_not(None)
            ),
        )
    )
    return UserDetail(
        user=UserRow.model_validate(dict(row._mapping)),
        players=_rows(PlayerRow, players),
        translations=_rows(TranslationRow, translations),
        redemptions_ok=ok,
        redemptions_failed=failed,
        guild_ids=[str(guild_id) for guild_id in sorted(row[0] for row in guilds)],
    )


# --- players ---------------------------------------------------------------------------


def _player_select(*, private: bool = False):
    added_by_id = RegisteredPlayer.added_by_user_id if private else null().cast(BigInteger)
    added_by_name = func.coalesce(User.display_name, User.username) if private else null().cast(String)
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
            added_by_id.label("added_by_id"),
            added_by_name.label("added_by_name"),
        )
        .select_from(RegisteredPlayer)
        .outerjoin(User, User.id == RegisteredPlayer.added_by_user_id)
    )


_PLAYER_NAME_ORDER = func.lower(RegisteredPlayer.player_name).asc().nulls_last()
PLAYER_SORTS = {
    "created": (RegisteredPlayer.created_at.desc(),),
    "name": (_PLAYER_NAME_ORDER,),
    "kingdom": (RegisteredPlayer.kingdom.asc().nulls_last(), _PLAYER_NAME_ORDER),
    "updated": (RegisteredPlayer.updated_at.desc(),),
}


async def list_players(
    session,
    *,
    q: str = "",
    kingdom: str = "",
    state: str = "",
    sort: str = "created",
    limit: int = 50,
    offset: int = 0,
    private: bool = False,
) -> PlayerList:
    conditions = []
    if q:
        matches = [
            _contains(RegisteredPlayer.player_name, q),
            _contains(RegisteredPlayer.player_id, q),
            _contains(RegisteredPlayer.player_uid, q),
        ]
        if private:
            # Finding players by who added them would tell a user who that was.
            matches += [_contains(User.username, q), _contains(User.display_name, q)]
        conditions.append(or_(*matches))
    if kingdom:
        conditions.append(RegisteredPlayer.kingdom == kingdom)
    if state == "on":
        conditions.append(RegisteredPlayer.enabled.is_(True))
    if state == "off":
        conditions.append(RegisteredPlayer.enabled.is_(False))

    total = (
        await session.execute(
            select(func.count())
            .select_from(RegisteredPlayer)
            .outerjoin(User, User.id == RegisteredPlayer.added_by_user_id)
            .where(*conditions)
        )
    ).scalar_one()
    order = PLAYER_SORTS.get(sort, PLAYER_SORTS["created"])
    rows = await session.execute(
        _player_select(private=private)
        .where(*conditions)
        .order_by(*order, RegisteredPlayer.id)
        .limit(limit)
        .offset(offset)
    )
    players_in_kingdom = func.count().label("players")
    kingdoms = await session.execute(
        select(RegisteredPlayer.kingdom, players_in_kingdom)
        .where(RegisteredPlayer.kingdom.is_not(None))
        .group_by(RegisteredPlayer.kingdom)
        .order_by(players_in_kingdom.desc(), RegisteredPlayer.kingdom)
    )
    return PlayerList(rows=_rows(PlayerRow, rows), total=total, kingdoms=_rows(KingdomCount, kingdoms))


async def get_player_row(session, player_id: str, *, private: bool = False) -> PlayerRow | None:
    row = (
        await session.execute(_player_select(private=private).where(RegisteredPlayer.player_id == player_id))
    ).first()
    return None if row is None else PlayerRow.model_validate(dict(row._mapping))


async def get_player(session, player_id: str, *, private: bool = False) -> PlayerDetail | None:
    player = await get_player_row(session, player_id, private=private)
    if player is None:
        return None
    ok, failed = await _redemption_counts(session, GiftCodeRedemption.player_id == player_id)
    redemptions = await session.execute(
        _redemption_select(private=private)
        .where(GiftCodeRedemption.player_id == player_id)
        .order_by(GiftCodeRedemption.created_at.desc())
        .limit(60)
    )
    return PlayerDetail(
        player=player,
        ok=ok,
        failed=failed,
        redemptions=_rows(RedemptionRow, redemptions),
    )


# --- gift codes and redemptions --------------------------------------------------------

_SUCCEEDED = GiftCodeRedemption.success.is_(True)
_FAILED = GiftCodeRedemption.success.is_(False)


async def _redemption_counts(session, condition) -> tuple[int, int]:
    row = (
        await session.execute(
            select(func.count().filter(_SUCCEEDED), func.count().filter(_FAILED))
            .select_from(GiftCodeRedemption)
            .where(condition)
        )
    ).one()
    return int(row[0] or 0), int(row[1] or 0)


def _code_select():
    redeemed = (
        select(
            GiftCodeRedemption.gift_code.label("gift_code"),
            func.count().filter(_SUCCEEDED).label("ok"),
            func.count().filter(_FAILED).label("failed"),
            func.count(GiftCodeRedemption.player_id.distinct()).label("players"),
        )
        .group_by(GiftCodeRedemption.gift_code)
        .subquery()
    )
    return (
        select(
            GiftCode.code,
            GiftCode.discovered_at,
            GiftCode.expires_at,
            GiftCode.auto_redeem_status.label("status"),
            GiftCode.auto_redeem_completed_at.label("completed_at"),
            func.coalesce(redeemed.c.ok, 0).label("ok"),
            func.coalesce(redeemed.c.failed, 0).label("failed"),
            func.coalesce(redeemed.c.players, 0).label("players"),
        )
        .select_from(GiftCode)
        .outerjoin(redeemed, redeemed.c.gift_code == GiftCode.code)
    )


async def list_codes(session) -> list[CodeRow]:
    result = await session.execute(_code_select().order_by(GiftCode.discovered_at.desc()).limit(2000))
    return _rows(CodeRow, result)


async def get_code(session, code: str, *, private: bool = False) -> CodeDetail | None:
    row = (await session.execute(_code_select().where(GiftCode.code == code))).first()
    if row is None:
        return None
    occurrences = func.count().label("count")
    errors = await session.execute(
        select(
            GiftCodeRedemption.error_code,
            occurrences,
            func.min(GiftCodeRedemption.response_message).label("sample"),
        )
        .where(GiftCodeRedemption.gift_code == code, _FAILED)
        .group_by(GiftCodeRedemption.error_code)
        .order_by(occurrences.desc())
    )
    announcements = []
    if private:
        announcements = _rows(
            Announcement,
            await session.execute(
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
            ),
        )
    return CodeDetail(
        code=CodeRow.model_validate(dict(row._mapping)),
        errors=_rows(ErrorBreakdown, errors),
        announcements=announcements,
    )


def _redemption_select(*, private: bool = False):
    hidden = null().cast(BigInteger)
    return (
        select(
            GiftCodeRedemption.id,
            GiftCodeRedemption.gift_code.label("code"),
            GiftCodeRedemption.player_id,
            RegisteredPlayer.player_name,
            (GiftCodeRedemption.user_id if private else hidden).label("user_id"),
            (GiftCodeRedemption.guild_id if private else hidden).label("guild_id"),
            GiftCodeRedemption.success,
            GiftCodeRedemption.error_code,
            GiftCodeRedemption.response_message.label("message"),
            GiftCodeRedemption.created_at,
        )
        .select_from(GiftCodeRedemption)
        .outerjoin(RegisteredPlayer, RegisteredPlayer.player_id == GiftCodeRedemption.player_id)
    )


async def list_redemptions(
    session,
    *,
    code: str = "",
    player: str = "",
    result: str = "",
    error: str = "",
    limit: int = 50,
    offset: int = 0,
    private: bool = False,
) -> RedemptionList:
    conditions = []
    if code:
        conditions.append(GiftCodeRedemption.gift_code == code)
    if player:
        conditions.append(
            or_(GiftCodeRedemption.player_id == player, _contains(RegisteredPlayer.player_name, player))
        )
    if result == "ok":
        conditions.append(_SUCCEEDED)
    if result == "failed":
        conditions.append(_FAILED)
    if error:
        conditions.append(GiftCodeRedemption.error_code == error)

    total = (
        await session.execute(
            select(func.count())
            .select_from(GiftCodeRedemption)
            .outerjoin(RegisteredPlayer, RegisteredPlayer.player_id == GiftCodeRedemption.player_id)
            .where(*conditions)
        )
    ).scalar_one()
    rows = await session.execute(
        _redemption_select(private=private)
        .where(*conditions)
        .order_by(GiftCodeRedemption.created_at.desc(), GiftCodeRedemption.id.desc())
        .limit(limit)
        .offset(offset)
    )
    occurrences = func.count().label("count")
    error_codes = await session.execute(
        select(GiftCodeRedemption.error_code, occurrences)
        .where(_FAILED, GiftCodeRedemption.error_code.is_not(None))
        .group_by(GiftCodeRedemption.error_code)
        .order_by(occurrences.desc())
        .limit(40)
    )
    return RedemptionList(
        rows=_rows(RedemptionRow, rows), total=total, error_codes=_rows(ErrorCodeCount, error_codes)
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
        )
        .select_from(ScheduledReminder)
        .outerjoin(User, User.id == ScheduledReminder.created_by_user_id)
        .outerjoin(DiscordChannel, DiscordChannel.channel_id == ScheduledReminder.channel_id)
    )


def _roles(value: str | None) -> list[str]:
    try:
        parsed = json.loads(value or "[]")
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    # "nobody" marks a reminder posted without a ping (handlers.event_handler.NO_PING).
    return [str(role) for role in parsed if str(role).strip().casefold() != "nobody"]


def _reminders(result) -> list[ReminderRow]:
    reminders = []
    for row in result:
        fields = dict(row._mapping)
        fields["roles"] = _roles(fields.pop("role_names_json"))
        reminders.append(ReminderRow.model_validate(fields))
    return reminders


_REMINDER_ORDER = (ScheduledReminder.is_active.desc(), ScheduledReminder.reminder_time)


async def list_reminders(session) -> list[ReminderRow]:
    return _reminders(await session.execute(_reminder_select().order_by(*_REMINDER_ORDER).limit(1000)))


async def get_reminder(session, reminder_id: int) -> ReminderRow | None:
    found = _reminders(await session.execute(_reminder_select().where(ScheduledReminder.id == reminder_id)))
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
    if guild_id is not None:
        settings_query = settings_query.where(GuildConfiguration.guild_id == guild_id)
        usage_query = usage_query.where(CommandUsageDaily.guild_id == guild_id)
        names_query = names_query.where(DiscordGuild.guild_id == guild_id)

    settings = {entry.guild_id: entry for entry in (await session.execute(settings_query)).scalars()}
    usage = {row.guild_id: row for row in await session.execute(usage_query)}
    names = {entry.guild_id: entry for entry in (await session.execute(names_query)).scalars()}
    ids = set(settings) | set(usage) | {key for key, entry in names.items() if entry.bot_present}
    if not ids:
        return []

    kingdoms = {str(entry.kingdom_id) for entry in settings.values() if entry.kingdom_id is not None}
    roster = {}
    if kingdoms:
        roster = {
            row.kingdom: row.players
            for row in await session.execute(
                select(RegisteredPlayer.kingdom, func.count().label("players"))
                .where(RegisteredPlayer.kingdom.in_(kingdoms))
                .group_by(RegisteredPlayer.kingdom)
            )
        }
    reminders = {
        row.guild_id: row.reminders
        for row in await session.execute(
            select(ScheduledReminder.guild_id, func.count().label("reminders"))
            .where(ScheduledReminder.is_active.is_(True), ScheduledReminder.guild_id.in_(ids))
            .group_by(ScheduledReminder.guild_id)
        )
    }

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
                roster_players=roster.get(str(saved.kingdom_id), 0) if saved and saved.kingdom_id is not None else 0,
                reminders=reminders.get(identifier, 0),
            )
        )
    rows.sort(key=lambda row: (-row.uses_30d, int(row.id)))
    return rows


async def list_guilds(session) -> list[GuildRow]:
    return await _guild_rows(session)


async def get_guild(session, guild_id: int) -> GuildDetail | None:
    rows = await _guild_rows(session, guild_id)
    if not rows:
        return None
    today = _now().date()
    uses = func.sum(CommandUsageDaily.uses).label("uses")
    commands = await session.execute(
        select(CommandUsageDaily.command_name.label("command"), uses)
        .where(CommandUsageDaily.guild_id == guild_id)
        .group_by(CommandUsageDaily.command_name)
        .order_by(uses.desc())
    )
    usage_by_day = await session.execute(
        select(CommandUsageDaily.usage_date.label("day"), uses)
        .where(CommandUsageDaily.guild_id == guild_id, CommandUsageDaily.usage_date >= today - timedelta(days=29))
        .group_by(CommandUsageDaily.usage_date)
        .order_by(CommandUsageDaily.usage_date)
    )
    reminders = await session.execute(
        _reminder_select().where(ScheduledReminder.guild_id == guild_id).order_by(*_REMINDER_ORDER)
    )
    translations = (
        await session.execute(
            select(func.count()).select_from(TranslationLog).where(TranslationLog.guild_id == guild_id)
        )
    ).scalar_one()
    channels = await session.execute(
        select(
            DiscordChannel.channel_id.label("id"),
            DiscordChannel.name,
            DiscordChannel.kind,
            DiscordChannel.category_id,
            DiscordChannel.position,
        )
        .where(DiscordChannel.guild_id == guild_id)
        .order_by(DiscordChannel.position, DiscordChannel.channel_id)
    )
    return GuildDetail(
        guild=rows[0],
        channels=_rows(ChannelRow, channels),
        commands=_rows(CommandUse, commands),
        usage_by_day=_rows(DayUses, usage_by_day),
        reminders=_reminders(reminders),
        translations=translations,
    )


# --- overview and search ---------------------------------------------------------------


async def get_overview(session, *, private: bool = False) -> Overview:
    now = _now()
    first_day = now.date() - timedelta(days=29)
    counts = [
        _count(RegisteredPlayer).label("players"),
        _count(RegisteredPlayer, RegisteredPlayer.enabled.is_(True)).label("players_enabled"),
        _count(GiftCode).label("codes"),
        _count(GiftCode, or_(GiftCode.expires_at.is_(None), GiftCode.expires_at > now)).label("codes_active"),
        _count(GiftCode, GiftCode.auto_redeem_status == "pending").label("codes_pending"),
    ]
    if private:
        counts += [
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
    totals = (await session.execute(select(*counts))).one()
    day = utc_day(GiftCodeRedemption.created_at).label("day")
    by_day = _rows(
        DayCount,
        await session.execute(
            select(day, func.count().filter(_SUCCEEDED).label("ok"), func.count().filter(_FAILED).label("failed"))
            .where(GiftCodeRedemption.created_at >= _start_of_day(first_day))
            .group_by(day)
            .order_by(day)
        ),
    )
    recent_codes = _rows(
        CodeRow, await session.execute(_code_select().order_by(GiftCode.discovered_at.desc()).limit(6))
    )
    commands, failing_reminders, recent_users = [], [], []
    if private:
        uses = func.sum(CommandUsageDaily.uses).label("uses")
        commands = _rows(
            CommandUse,
            await session.execute(
                select(CommandUsageDaily.command_name.label("command"), uses)
                .where(CommandUsageDaily.usage_date >= first_day)
                .group_by(CommandUsageDaily.command_name)
                .order_by(uses.desc())
                .limit(10)
            ),
        )
        failing_reminders = _reminders(
            await session.execute(
                _reminder_select()
                .where(ScheduledReminder.is_active.is_(True), ScheduledReminder.last_error.is_not(None))
                .order_by(ScheduledReminder.reminder_time)
                .limit(10)
            )
        )
        recent_users = _rows(
            UserRow, await session.execute(_user_select().order_by(User.last_seen.desc()).limit(6))
        )
    return Overview(
        totals=Totals(
            **dict(totals._mapping),
            redemptions_30d=sum(entry.ok + entry.failed for entry in by_day),
            redemptions_ok_30d=sum(entry.ok for entry in by_day),
        ),
        redemptions_by_day=by_day,
        commands=commands,
        recent_codes=recent_codes,
        failing_reminders=failing_reminders,
        recent_users=recent_users,
    )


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
    for row in _rows(SearchGuild, await session.execute(by_name)):
        found[int(row.id)] = row
    if number is not None:
        by_number = (
            select(GuildConfiguration.guild_id.label("id"), DiscordGuild.name, GuildConfiguration.kingdom_id)
            .outerjoin(DiscordGuild, DiscordGuild.guild_id == GuildConfiguration.guild_id)
            .where(or_(GuildConfiguration.guild_id == number, GuildConfiguration.kingdom_id == number))
            .limit(5)
        )
        for row in _rows(SearchGuild, await session.execute(by_number)):
            found.setdefault(int(row.id), row)
    return list(found.values())[:5]


def _first(condition):
    """Order rows that meet the condition before the rest."""
    return case((condition, 0), else_=1)


async def search(session, term: str, *, private: bool = False) -> SearchResults:
    number = parse_id(term)
    name = func.lower(RegisteredPlayer.player_name)
    players = await session.execute(
        select(RegisteredPlayer.player_id, RegisteredPlayer.player_name.label("name"), RegisteredPlayer.kingdom)
        .where(or_(_contains(RegisteredPlayer.player_name, term), _contains(RegisteredPlayer.player_id, term)))
        .order_by(
            _first(RegisteredPlayer.player_id == term),
            _first(name == term.lower()),
            _first(RegisteredPlayer.player_name.istartswith(term, autoescape=True)),
            name,
        )
        .limit(8)
    )
    codes = await session.execute(
        select(GiftCode.code).where(_contains(GiftCode.code, term)).order_by(GiftCode.discovered_at.desc()).limit(5)
    )
    users, guilds = [], []
    if private:
        user_match = or_(_contains(User.username, term), _contains(User.display_name, term))
        if number is not None:
            user_match = or_(user_match, User.id == number)
        users = _rows(
            SearchUser,
            await session.execute(
                select(User.id, User.username, User.display_name, User.avatar_hash)
                .where(user_match)
                .order_by(User.last_seen.desc())
                .limit(6)
            ),
        )
    if private:
        guilds = await _search_guilds(session, term, number)
    return SearchResults(
        users=users,
        players=_rows(SearchPlayer, players),
        codes=_rows(SearchCode, codes),
        guilds=guilds,
    )

