"""Shapes of the API responses.

Field names are camelCase on the wire. Discord ids and row ids are strings: they do not
fit a JavaScript number. ``web/src/types.ts`` mirrors this file.
"""

from __future__ import annotations

from datetime import date, datetime, UTC
from typing import Annotated, Any, Literal
from urllib.parse import quote

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, computed_field, model_validator
from pydantic.alias_generators import to_camel

from services.gift_redemption_service import ALREADY_REDEEMED_ERROR_CODES
from services.picture_store import photo_version, player_photo_url


def _as_utc(value: datetime) -> datetime:
    # The database keeps UTC; a driver that drops the zone must not turn it into local time.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


Timestamp = Annotated[datetime, AfterValidator(_as_utc)]


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, coerce_numbers_to_str=True)


# A redemption's outcome as the bot's cards count it: ``ok`` (redeemed), ``already`` (the
# player had the code before: they have the reward, so it is no failure) or ``failed``.
Outcome = Literal["ok", "already", "failed"]


def outcome_of(success: bool, error_code: str | None) -> Outcome:
    if success:
        return "ok"
    return "already" if error_code in ALREADY_REDEEMED_ERROR_CODES else "failed"


# Pictures are served by this site from the folder the bot fills (api/images.py), never
# linked from Discord or the game: a row carries the site's own address of its picture, or
# null. ``v`` names the file and changes with the picture, so the browser may keep it.


def user_avatar(user_id: Any, avatar_hash: str | None) -> str | None:
    return f"/api/users/{user_id}/avatar?v={quote(avatar_hash)}" if avatar_hash else None


def server_icon(guild_id: Any, icon_hash: str | None) -> str | None:
    return f"/api/servers/{guild_id}/icon?v={quote(icon_hash)}" if icon_hash else None


def player_photo(player_id: Any, avatar_url: str | None) -> str | None:
    url = player_photo_url(avatar_url)
    if not url:
        return None  # the bot does not download it
    version = photo_version(url)
    return f"/api/players/{quote(str(player_id), safe='')}/photo?v={version}"


def _picture_from(data: Any, source: str, make, key: str) -> Any:
    if isinstance(data, dict) and source in data:
        data = dict(data)
        data["avatar"] = make(data.get(key), data.pop(source))
    return data


class ServerRef(ApiModel):
    """A server the visitor may open, and as what."""

    id: str
    name: str | None = None
    icon: str | None = None
    role: Literal["owner", "manager", "member"]

    @model_validator(mode="before")
    @classmethod
    def _icon(cls, data: Any) -> Any:
        if isinstance(data, dict) and "icon_hash" in data:
            data = dict(data)
            data["icon"] = server_icon(data.get("id"), data.pop("icon_hash"))
        return data


class Limits(ApiModel):
    # Accounts a member may add themselves, over all servers; 0: members cannot add any.
    # Managers and owners have no personal limit.
    max_owned: int
    # Accounts the members of one server may add together; null: no limit.
    server_limit: int | None


class PublicSignup(ApiModel):
    """The public sign-up as it is for this visitor (``services/public_signup.py``)."""

    # New accounts may be added without a server, and codes are redeemed for them.
    open: bool
    redeem: bool
    # The rules: accounts per person (counted over every account they added), the age of
    # the Discord account in days, and the lowest Town Center level of a game account.
    max_accounts: int
    min_account_days: int
    min_castle_level: int
    # Accounts the visitor added, anywhere; when their Discord account is old enough.
    owned: int
    account_allowed_from: Timestamp
    # Whether this visitor may add an account without a server now: the sign-up is open,
    # their Discord account is old enough and they have room. Always true for an owner.
    can_add: bool


class Me(ApiModel):
    id: str
    name: str
    avatar: str | None = None
    # A bot operator: every address answers them, in every server.
    is_owner: bool
    # The servers the bot is in and the visitor is in (for an owner: all the bot is in).
    servers: list[ServerRef]
    limits: Limits
    public_signup: PublicSignup


class PublicSignupSettings(ApiModel):
    """The owners' page of the public sign-up: its switches and its accounts."""

    open: bool
    redeem: bool
    updated_at: Timestamp | None = None
    updated_by_id: str | None = None
    updated_by_name: str | None = None
    max_accounts: int
    min_account_days: int
    min_castle_level: int
    # The public accounts: all, switched on, and how many people added them.
    accounts: int
    enabled: int
    people: int


class PublicSignupChange(ApiModel):
    """Switches to change; one left out stays as it is."""

    open: bool | None = None
    redeem: bool | None = None


class DayCount(ApiModel):
    """Accounts per outcome on a (UTC) day: each account once per code, on the day of its
    last attempt, with the best outcome of its attempts."""

    day: date
    ok: int
    already: int = 0
    failed: int


class CommandUse(ApiModel):
    command: str
    uses: int


class CodeRow(ApiModel):
    code: str
    discovered_at: Timestamp
    expires_at: Timestamp | None
    # pending: being redeemed; completed; rejected: the game refused it for everyone
    # (expired, unknown or used up), so it no longer works whatever ``expires_at`` says.
    status: str
    completed_at: Timestamp | None
    # Accounts, each once with the best outcome of its attempts: ok + already + failed = players.
    ok: int
    already: int = 0
    failed: int
    players: int
    # Attempts, retries and re-runs included.
    attempts: int = 0


class PingEvent(ApiModel):
    """One event a calendar ping announces, for its picture on the site."""

    # The artwork's name under images/events (``castle-battle``, ``bear-trap``).
    art: str
    title: str
    category: str = "SPECIAL"


class ReminderRow(ApiModel):
    id: str
    guild_id: str | None
    channel_id: str
    channel_name: str | None = None
    reminder_time: Timestamp
    # Whom it mentions: ``everyone``, role names (the id of a role that was deleted); [] nobody.
    roles: list[str]
    message: str
    repeat_every_days: int | None
    is_active: bool
    created_by: str | None
    created_by_name: str | None
    last_sent_at: Timestamp | None
    last_error: str | None
    created_at: Timestamp
    # A ping the bot wrote before a calendar event (the server's event pings): it is
    # cancelled like any reminder, and changed under Event pings, not edited.
    from_calendar: bool = False
    # The events such a ping announces, in order; [] for other reminders.
    events: list[PingEvent] = []


class UserRow(ApiModel):
    id: str
    username: str
    display_name: str | None
    avatar: str | None = None
    joined_at: Timestamp
    last_seen: Timestamp
    is_active: bool
    players: int
    translations: int
    redemptions: int

    @model_validator(mode="before")
    @classmethod
    def _avatar(cls, data: Any) -> Any:
        return _picture_from(data, "avatar_hash", user_avatar, "id")


class LastRedemption(ApiModel):
    code: str
    # The best outcome of the account's attempts at this code.
    outcome: Outcome
    # Why it failed; null unless ``outcome`` is ``failed`` or ``already``.
    error_code: str | None = None
    created_at: Timestamp


class PlayerRow(ApiModel):
    id: str
    player_id: str
    player_uid: str | None
    name: str | None
    kingdom: str | None
    castle_level: str | None
    enabled: bool
    created_at: Timestamp
    updated_at: Timestamp
    # The server the account belongs to (it was added from it); null: none.
    server_id: str | None = None
    server_name: str | None = None
    # Added through the public sign-up, and still without a server.
    public: bool = False
    # The visitor added this account.
    mine: bool = False
    # The visitor may switch it on and off and remove it.
    can_manage: bool = False
    # Who added the account: for the server's managers and for owners; null for a member.
    added_by_id: str | None = None
    added_by_name: str | None = None
    added_by_avatar: str | None = None
    # The photo uploaded in the game; null for the game's own portraits.
    avatar: str | None = None
    # The code the account was tried with last, and how that went; null: never tried.
    # Only in lists of accounts and in one account's answers.
    last_redemption: LastRedemption | None = None

    @model_validator(mode="before")
    @classmethod
    def _avatar(cls, data: Any) -> Any:
        data = _picture_from(data, "avatar_url", player_photo, "player_id")
        if isinstance(data, dict) and "added_by_avatar_hash" in data:
            data = dict(data)
            data["added_by_avatar"] = user_avatar(data.get("added_by_id"), data.pop("added_by_avatar_hash"))
        return data


class TranslationRow(ApiModel):
    id: str
    user_id: str
    user_name: str | None
    guild_id: str | None
    channel_id: str | None
    channel_name: str | None = None
    source_language: str | None
    target_language: str
    original: str
    translated: str
    type: str
    created_at: Timestamp


class RedemptionRow(ApiModel):
    id: str
    code: str
    player_id: str
    player_name: str | None
    # Who asked for the redemption and where: for owners only.
    user_id: str | None
    guild_id: str | None
    success: bool
    error_code: str | None
    message: str | None
    created_at: Timestamp

    @computed_field
    @property
    def outcome(self) -> Outcome:
        return outcome_of(self.success, self.error_code)


class Totals(ApiModel):
    players: int
    players_enabled: int
    codes: int
    codes_active: int
    codes_pending: int
    users: int | None = None
    users_active_7d: int | None = Field(default=None, alias="usersActive7d")
    guilds: int | None = None
    reminders_active: int | None = None
    reminders_failing: int | None = None
    translations: int | None = None
    # Accounts per code over thirty days (see DayCount): all, redeemed, already had it.
    redemptions_30d: int = Field(alias="redemptions30d")
    redemptions_ok_30d: int = Field(alias="redemptionsOk30d")
    redemptions_already_30d: int = Field(default=0, alias="redemptionsAlready30d")


class Overview(ApiModel):
    totals: Totals
    redemptions_by_day: list[DayCount]
    commands: list[CommandUse]
    recent_codes: list[CodeRow]
    failing_reminders: list[ReminderRow]
    recent_users: list[UserRow]


class UserDetail(ApiModel):
    user: UserRow
    players: list[PlayerRow]
    translations: list[TranslationRow]
    # Codes per account of theirs, each with its best outcome.
    redemptions_ok: int
    redemptions_already: int = 0
    redemptions_failed: int
    guild_ids: list[str]


class GuildRow(ApiModel):
    id: str
    # As Discord names the server; null when the bot has not saved it yet.
    name: str | None = None
    icon: str | None = None
    # False once the bot was removed; null when unknown.
    bot_present: bool | None = None
    member_count: int | None = None
    configured: bool
    kingdom_id: int | None
    time_zone: str | None
    translation_languages: str | None
    use_random_replies: bool
    update_news_enabled: bool
    manager_role_id: str | None
    gift_code_channel_id: str | None
    calendar_channel_id: str | None
    calendar_last_posted_on: date | None
    update_news_channel_id: str | None
    update_news_last_id: str | None
    created_at: Timestamp | None
    updated_at: Timestamp | None
    uses_30d: int = Field(alias="uses30d")
    uses_total: int
    last_used_on: date | None
    roster_players: int
    reminders: int


class DayUses(ApiModel):
    day: date
    uses: int


class ChannelRow(ApiModel):
    id: str
    name: str
    kind: str
    category_id: str | None
    position: int
    # Whether the bot may post there; null for a category and until the bot has recorded it.
    bot_can_post: bool | None = None


class RoleRow(ApiModel):
    id: str
    name: str
    position: int
    color: int
    mentionable: bool
    # Owned by a bot or an integration: nobody can be given it by hand.
    managed: bool


class LanguageChoice(ApiModel):
    code: str
    name: str
    native: str
    flag: str


class GuildDetail(ApiModel):
    guild: GuildRow
    # The languages chat is translated between, named (guild.translation_languages has the codes).
    languages: list[LanguageChoice] = []
    channels: list[ChannelRow] = []
    roles: list[RoleRow] = []
    # People in the server the bot knows of (bots left out), and how many manage the bot.
    members: int = 0
    managers: int = 0
    commands: list[CommandUse]
    usage_by_day: list[DayUses]
    reminders: list[ReminderRow]
    translations: int


class KingdomCount(ApiModel):
    kingdom: str
    players: int


class ServerCount(ApiModel):
    # null: the accounts that belong to no server; "public": the public sign-up's.
    id: str | None
    name: str | None = None
    players: int


class PlayerList(ApiModel):
    rows: list[PlayerRow]
    total: int
    kingdoms: list[KingdomCount]
    # Accounts per server, for the owner's list of everything; empty elsewhere.
    servers: list[ServerCount] = []
    # In a server's list: the server and the visitor's role in it now, so a page that
    # stays open notices a role that changed. Null in the lists that are not a server's.
    server: ServerRef | None = None


class PlayerDetail(ApiModel):
    player: PlayerRow
    # The codes tried for the account, each with the best outcome of its attempts.
    ok: int
    already: int = 0
    failed: int
    redemptions: list[RedemptionRow]


class ErrorBreakdown(ApiModel):
    error_code: str | None
    # Accounts that never got the code, by the reason of their last failed attempt.
    count: int
    sample: str | None


class Announcement(ApiModel):
    channel_id: str
    channel_name: str | None = None
    guild_id: str | None = None
    message_id: str
    created_at: Timestamp


class CodeDetail(ApiModel):
    code: CodeRow
    errors: list[ErrorBreakdown]
    announcements: list[Announcement]
    # For a rejected code: the game's answer that refused it for everyone
    # (GIFT_CODE_EXPIRED, GIFT_CODE_NOT_FOUND or GIFT_CODE_CLAIM_LIMIT_REACHED).
    rejected_reason: str | None = None


class ErrorCodeCount(ApiModel):
    error_code: str
    count: int


class RedemptionList(ApiModel):
    rows: list[RedemptionRow]
    total: int
    # Failure reasons among the rows the code, player and ``mine`` filters leave.
    error_codes: list[ErrorCodeCount]
    # The codes a ``code`` filter matched (the typed text in any letter case, or every code
    # that contains it); [] without one.
    codes: list[str] = []


class SearchUser(ApiModel):
    id: str
    username: str
    display_name: str | None
    avatar: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _avatar(cls, data: Any) -> Any:
        return _picture_from(data, "avatar_hash", user_avatar, "id")


class SearchPlayer(ApiModel):
    player_id: str
    name: str | None
    kingdom: str | None


class SearchCode(ApiModel):
    code: str


class SearchGuild(ApiModel):
    id: str
    kingdom_id: int | None
    name: str | None = None


class SearchResults(ApiModel):
    users: list[SearchUser]
    players: list[SearchPlayer]
    codes: list[SearchCode]
    guilds: list[SearchGuild]


# --- a server as its members see it ----------------------------------------------------


class ServerTotals(ApiModel):
    # Accounts that belong to this server, and how many of them codes are redeemed for.
    players: int
    players_enabled: int
    # Of them, the ones the visitor added.
    my_players: int
    # Everything the visitor added, in any server or none: what ``limits.maxOwned`` counts.
    my_owned: int
    # Accounts members added here: what ``limits.serverLimit`` counts (owners' additions do not count).
    limit_used: int
    # Gift codes are the game's, the same for every server.
    codes: int
    codes_active: int
    codes_pending: int
    # Redemptions for this server's accounts: accounts per code (see DayCount).
    redemptions_30d: int = Field(alias="redemptions30d")
    redemptions_ok_30d: int = Field(alias="redemptionsOk30d")
    redemptions_already_30d: int = Field(default=0, alias="redemptionsAlready30d")


class ServerSetup(ApiModel):
    """Which of the settings the bot's features wait for are set."""

    # The calendar, KvK, rankings and event pings follow the server's kingdom.
    kingdom: bool
    # Where code summaries and the sign-up panel are posted.
    gift_code_channel: bool
    # Where the daily calendar is posted.
    calendar_channel: bool


class Dashboard(ApiModel):
    """What the home dashboard shows: numbers and the game's codes, nothing about a person."""

    totals: Totals
    commands: list[CommandUse]
    recent_codes: list[CodeRow]


class ServerOverview(ApiModel):
    server: ServerRef
    limits: Limits
    totals: ServerTotals
    redemptions_by_day: list[DayCount]
    recent_codes: list[CodeRow]
    # For the server's managers (and owners): what is still to set. Null for a member.
    setup: ServerSetup | None = None


# --- changes ---------------------------------------------------------------------------

# Governor IDs taken by one change of several accounts.
MAX_BULK = 500
PlayerIds = Annotated[list[Annotated[str, Field(min_length=1, max_length=32)]], Field(min_length=1, max_length=MAX_BULK)]


class PlayerChange(ApiModel):
    enabled: bool


class AddPlayers(ApiModel):
    """Governor IDs to add to a server's list. The bot takes the first 50 of one request."""

    player_ids: PlayerIds


class BulkChange(ApiModel):
    action: Literal["enable", "disable", "remove"]
    player_ids: PlayerIds


class BulkResult(ApiModel):
    """What became of each Governor ID of a bulk change."""

    changed: list[str]
    # The visitor may see these accounts but not change them.
    refused: list[str]
    # Not on the list, or not among the accounts this address covers.
    not_found: list[str]


class MovePlayers(ApiModel):
    player_ids: PlayerIds
    # The server to move the accounts to; null: to no server.
    server_id: str | None


class MoveResult(ApiModel):
    moved: list[str]
    not_found: list[str]


class Queued(ApiModel):
    queued: bool


# --- jobs: what the bot does for the site ----------------------------------------------


class AddedPlayer(ApiModel):
    player_id: str
    name: str | None
    kingdom: str | None


class AddPlayersResult(ApiModel):
    """``result`` of a finished ``players.add`` job: what became of each Governor ID."""

    added: list[AddedPlayer]
    already_here: list[str]
    # On another list. Nothing more is said about them.
    already_elsewhere: list[str]
    # Over the visitor's own limit, and over the server's.
    over_limit: list[str]
    over_server_limit: list[str]
    # The game knows no such player.
    not_found: list[str]
    # Public sign-up: the Town Center is below ``min_castle_level`` (null in a server).
    castle_too_low: list[str] = []
    min_castle_level: int | None = None
    # The game's lookup did not answer: try these again later.
    unchecked: list[str]
    # Not a number, and more IDs than one request takes.
    invalid: list[str]
    ignored: list[str]
    # How many accounts the visitor owns now and may own; null for managers and owners.
    owned_after: int | None
    max_owned: int | None
    server_limit: int | None
    # Members cannot add accounts on this bot; nothing was added.
    self_registration_off: bool
    # The codes active now are being redeemed for the new accounts.
    catching_up: bool


class JobView(ApiModel):
    id: str
    kind: str
    status: Literal["pending", "running", "done", "failed"]
    # While a long job runs: how far it is (``alliances.import``: JobProgress); else null.
    progress: dict[str, Any] | None = None
    # When done: an object whose shape depends on ``kind`` (``players.add`` and
    # ``players.add_public``: AddPlayersResult,
    # ``settings.update``: SettingsResult, ``reminders.save``: ReminderResult,
    # ``reminders.cancel``: ReminderCancelled, ``alliances.list``: AllianceList,
    # ``alliances.import``: AllianceImportResult, ``codes.rerun``: RerunResult).
    result: dict[str, Any] | None = None
    # When failed: a short code and a sentence to show.
    error: str | None = None
    message: str | None = None
    created_at: Timestamp
    started_at: Timestamp | None = None
    finished_at: Timestamp | None = None


class JobProgress(ApiModel):
    """``progress`` of a running ``alliances.import`` job."""

    # ``roster``: reading the alliance's members; ``ids``: waiting for their Governor IDs
    # (``done`` of ``total`` members have one); ``saving``: writing them to the list.
    step: Literal["roster", "ids", "saving"]
    done: int
    total: int


# --- a server's settings, for its managers -----------------------------------------------


class SettingsValues(ApiModel):
    """What ``/settings`` shows and changes."""

    kingdom: int | None
    gift_code_channel_id: str | None
    calendar_channel_id: str | None
    # Where the bot news go. Null with ``updateNewsEnabled``: nobody chose, so they go to the
    # gift-code channel, or the general one when there is none. Null without it: off.
    update_news_channel_id: str | None
    update_news_enabled: bool
    # The alliance whose in-game notice is posted, translated: its id in the game and its
    # name when it was picked. Nothing is posted without both an alliance and a channel.
    alliance_notice_aid: str | None
    alliance_notice_name: str | None
    alliance_notice_channel_id: str | None
    # Where the news of the kingdom's KvK is posted; null: nowhere.
    kvk_post_channel_id: str | None
    # Codes of the languages chat is translated between; empty: translation is off.
    translation_languages: list[str]
    # Channels where chat is not translated.
    translation_skip_channel_ids: list[str]
    time_zone: str
    # The role whose holders manage the bot; null: only members with Manage Server.
    manager_role_id: str | None
    ai_replies: bool


class RoleChoice(RoleRow):
    # Whether the role can be the manager role (not a bot's or an integration's).
    assignable: bool


class ServerSettings(ApiModel):
    """A server's settings and everything its settings page offers to choose from."""

    settings: SettingsValues
    # Only a manager with Manage Server in Discord, or an owner, may change ``managerRoleId``.
    can_change_manager_role: bool
    # Every channel of the server (categories too, for grouping); a setting takes one of
    # kind ``text`` or ``news``.
    channels: list[ChannelRow]
    roles: list[RoleChoice]
    languages: list[LanguageChoice]
    max_languages: int
    # Every timezone name the bot accepts, sorted.
    time_zones: list[str]


class SettingsChange(ApiModel):
    """The settings to change: only the fields that are sent. Unchanged values may be sent too.

    A new ``updateNewsChannelId`` switches the bot news on and clearing it switches them off,
    unless ``updateNewsEnabled`` is sent and says otherwise.
    """

    kingdom: int | None = None
    gift_code_channel_id: str | None = None
    calendar_channel_id: str | None = None
    update_news_channel_id: str | None = None
    update_news_enabled: bool | None = None
    alliance_notice_aid: str | None = None
    alliance_notice_channel_id: str | None = None
    kvk_post_channel_id: str | None = None
    translation_languages: Annotated[list[Annotated[str, Field(max_length=10)]], Field(max_length=30)] | None = None
    translation_skip_channel_ids: (
        Annotated[list[Annotated[str, Field(max_length=20)]], Field(max_length=100)] | None
    ) = None
    time_zone: Annotated[str, Field(max_length=64)] | None = None
    manager_role_id: str | None = None
    ai_replies: bool | None = None


class SettingsProblem(ApiModel):
    # The setting it is about, by its name in ``SettingsValues``.
    field: str
    code: str
    message: str


class SettingsWarning(ApiModel):
    code: str
    message: str
    field: str | None = None


class CalendarPost(ApiModel):
    posted: bool
    message: str | None


class SettingsResult(ApiModel):
    """``result`` of a finished ``settings.update`` job."""

    # False: nothing was saved, ``problems`` says why.
    saved: bool
    problems: list[SettingsProblem]
    # Names of the settings that changed.
    changed: list[str]
    # The settings as they are now.
    settings: SettingsValues
    # Saved, but worth a look (the bot cannot post in the chosen channel, the kingdom
    # could not be checked).
    warnings: list[SettingsWarning]
    # The calendar's post after a new kingdom or calendar channel; null when none was due.
    calendar: CalendarPost | None
    # Whether the gift-code panel is in the new gift-code channel; null when it did not change.
    panel_posted: bool | None


# --- a server's reminders, for its managers ----------------------------------------------


class ServerReminder(ReminderRow):
    # ``reminderTime`` on the server's clock, as the form takes it: ``YYYY-MM-DD HH:MM``.
    local_time: str
    time_zone: str


class ServerReminders(ApiModel):
    time_zone: str
    reminders: list[ServerReminder]
    # Where a reminder can be created: the server's text and announcement channels.
    channels: list[ChannelRow]
    # Whom a reminder can mention, besides @everyone.
    roles: list[RoleRow]


ReminderText = Annotated[str, Field(min_length=1, max_length=4000)]
ReminderWhen = Annotated[str, Field(min_length=1, max_length=40)]
# Whom a reminder mentions: ``everyone`` or a role's id each; as many as Discord's form takes.
ReminderMentions = Annotated[list[Annotated[str, Field(min_length=1, max_length=20)]], Field(max_length=5)]


class NewReminder(ApiModel):
    channel_id: str
    # ``YYYY-MM-DD HH:MM`` on the server's clock (``ServerReminders.timeZone``).
    when: ReminderWhen
    message: ReminderText
    repeat_every_days: int | None = None
    # [] mentions nobody.
    mentions: ReminderMentions = []
    # True: check everything and answer what would be saved, without saving.
    preview: bool = False


class ReminderEdit(ApiModel):
    # Null keeps the reminder's time.
    when: ReminderWhen | None = None
    message: ReminderText
    repeat_every_days: int | None = None
    # Null keeps whom the reminder mentions, [] mentions nobody.
    mentions: ReminderMentions | None = None
    preview: bool = False


class ReminderWarning(ApiModel):
    code: str
    message: str


class ReminderResult(ApiModel):
    """``result`` of a finished ``reminders.save`` job."""

    # False for a preview.
    saved: bool
    # Null for a preview of a new reminder.
    reminder_id: str | None
    channel_id: str
    time: Timestamp
    local_time: str
    time_zone: str
    message: str
    repeat_every_days: int | None
    # Who the reminder mentions (``@everyone``); empty: nobody.
    pings: list[str]
    # Mentions the author may not use in this channel: left out.
    dropped_pings: list[str]
    warnings: list[ReminderWarning]


class ReminderCancelled(ApiModel):
    """``result`` of a finished ``reminders.cancel`` job."""

    cancelled: bool
    reminder_id: str
    channel_id: str


# --- alliance import ---------------------------------------------------------------------


class AllianceLookup(ApiModel):
    kingdom: Annotated[int, Field(ge=1)]


class AllianceImport(ApiModel):
    kingdom: Annotated[int, Field(ge=1)]
    # An alliance's ``aid``, or its exact 3-character tag (KOR and kor are two alliances).
    alliance: Annotated[str, Field(min_length=1, max_length=64)]


class AllianceChoice(ApiModel):
    aid: str
    tag: str | None
    name: str | None
    power: int | None
    rank: int | None
    member_count: int | None
    # One line for a menu, as Discord's autocomplete shows it.
    label: str


class AllianceList(ApiModel):
    """``result`` of a finished ``alliances.list`` job."""

    kingdom: int
    alliances: list[AllianceChoice]


class ImportedAlliance(ApiModel):
    aid: str
    tag: str | None
    name: str
    kingdom: int


class ImportedPlayer(ApiModel):
    player_id: str
    name: str | None


class AllianceImportResult(ApiModel):
    """``result`` of a finished ``alliances.import`` job: what became of each member."""

    alliance: ImportedAlliance
    added: list[ImportedPlayer]
    already_here: list[str]
    # On another list. Nothing more is said about them.
    already_elsewhere: list[str]
    # Were switched off on this server's list: on again.
    reenabled: list[str]
    over_server_limit: list[str]
    # How many members have no Governor ID yet (their name is not known either).
    unlinked: int
    # Always empty: read by pages opened before 2026-12-23.
    skipped: list[str]
    server_limit: int | None
    # The codes active now are being redeemed for the new accounts.
    catching_up: bool


# --- running a code again ----------------------------------------------------------------


class RerunState(ApiModel):
    """Whether this server's managers may run a code again now."""

    code: str
    # ``pending``: the code is being redeemed right now; ``rejected``: the game refused it
    # for everyone, so it is not run again.
    status: str
    # Its expiry date has passed: the game would only refuse it, so it is not run again.
    expired: bool
    # When a manager of this server last ran it again. Another server's runs are not here.
    last_rerun_at: Timestamp | None
    # Null: now. A server has one run an hour per code; owners never wait.
    next_rerun_at: Timestamp | None
    can_rerun: bool


class RerunResult(ApiModel):
    """``result`` of a finished ``codes.rerun`` job."""

    # queued: the code is running again. not_needed: every enabled account has it.
    # too_soon: see ``nextRerunAt``. running / busy: the code is being redeemed already.
    # expired: the code's date has passed. unavailable: the bot is shutting down or could
    # not reopen the code.
    status: Literal["queued", "not_needed", "too_soon", "expired", "unavailable", "running", "busy"]
    # Enabled accounts of the server (an owner: of every server) without the code, and all of them.
    missing: int
    total: int
    # About how long the run takes, when queued.
    minutes: int | None
    next_rerun_at: Timestamp | None
    # The channel the summary is posted in; null: the server has no gift-code channel.
    summary_channel_id: str | None


# --- game data: the calendar, KvK and rankings (services/game_snapshots.py) ----------------


class BoardOption(ApiModel):
    type: int
    name: str
    alliance: bool


class GameData(ApiModel):
    """A copy of game data the bot fetched. The site never asks the game itself: when the
    copy is missing or old the bot is asked (``refreshing``) and the page asks again."""

    # The server's kingdom; null when it has none (then there is no data either).
    kingdom: int | None
    # The server's clock, for the times on the page.
    time_zone: str
    # The shape depends on the address: ``/calendar``, ``/kvk``, ``/kvk/{opponent}``, ``/leaderboard``,
    # ``/event-boards``, ``/players/{id}/history`` (which needs no kingdom of the server).
    data: dict[str, Any] | None = None
    fetched_at: Timestamp | None = None
    refreshing: bool = False
    # ``unavailable``: the source did not answer; ``not_tracked``: the source does not know the
    # kingdom (its calendar, a ranking); ``empty``: an empty ranking, or nothing stored about
    # the player; ``busy``: the bot was not asked (too many requests open); ``queue_down``: the
    # bot could not be asked at all (its job queue did not answer). The data, when any, is the
    # last good copy.
    error: str | None = None
    # ``/leaderboard`` and ``/event-boards`` only: the rankings to choose from.
    boards: list[BoardOption] | None = None


class EventChoiceRow(ApiModel):
    # ``castle-battle``, or ``kingdom-of-power:battle`` for an event's fighting window.
    slot: str
    title: str
    category: str
    next_start: Timestamp | None = None


class BearTrapRow(ApiModel):
    """One of the alliance's two Bear Traps: when it opens next (it opens every two days)."""

    trap: int
    next_start: Timestamp | None = None
    # The next opening as the form shows it, game time (UTC): ``2026-12-11 19:30``.
    value: str = ""


class CalendarPings(ApiModel):
    """The server's pings before calendar events, as **Event pings** in Discord sets them."""

    kingdom: int | None
    time_zone: str
    enabled: bool
    events: list[str]
    channel_id: str | None
    lead_minutes: int
    # Null: @everyone, or nobody when ``nobody`` is true.
    role_id: str | None
    nobody: bool
    # Whom the pings mention: ``@everyone``, ``@Officers``; [] when nobody is pinged.
    pings: list[str]
    choices: list[EventChoiceRow]
    lead_choices: list[int]
    channels: list[ChannelRow]
    roles: list[RoleRow]
    # The next pings the bot will post.
    upcoming: list[ServerReminder]
    # The calendar copy is being fetched: the choices fill in when the page asks again.
    refreshing: bool = False
    # Both traps, set or not; a set trap is also among ``choices`` (``bear-trap-1``).
    bear_traps: list[BearTrapRow] = []


class BearTrapChange(ApiModel):
    trap: int
    # ``19:30`` (the next one) or ``2026-12-11 19:30``, game time (UTC); "" leaves it unset.
    start: Annotated[str, Field(max_length=20)] = ""


class CalendarPingsChange(ApiModel):
    channel_id: str
    lead_minutes: int
    # Null: @everyone (when the manager may mention it there), or nobody with ``nobody``.
    role_id: str | None = None
    nobody: bool = False
    # [] turns the pings off.
    events: list[Annotated[str, Field(max_length=80)]] = Field(max_length=25)
    # Null keeps the Bear Traps' times as they are.
    bear_traps: list[BearTrapChange] | None = Field(default=None, max_length=2)
