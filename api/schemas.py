"""Shapes of the API responses.

Field names are camelCase on the wire. Discord ids and row ids are strings: they do not
fit a JavaScript number. ``web/src/types.ts`` mirrors this file.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Annotated, Any
from urllib.parse import quote

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

from services.picture_store import photo_version, player_photo_url


def _as_utc(value: datetime) -> datetime:
    # The database keeps UTC; a driver that drops the zone must not turn it into local time.
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


Timestamp = Annotated[datetime, AfterValidator(_as_utc)]


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, coerce_numbers_to_str=True)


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


class Me(ApiModel):
    id: str
    name: str
    role: str  # "admin" or "user"


class DayCount(ApiModel):
    day: date
    ok: int
    failed: int


class CommandUse(ApiModel):
    command: str
    uses: int


class CodeRow(ApiModel):
    code: str
    discovered_at: Timestamp
    expires_at: Timestamp | None
    status: str
    completed_at: Timestamp | None
    ok: int
    failed: int
    players: int


class ReminderRow(ApiModel):
    id: str
    guild_id: str | None
    channel_id: str
    channel_name: str | None = None
    reminder_time: Timestamp
    roles: list[str]
    message: str
    repeat_every_days: int | None
    is_active: bool
    created_by: str | None
    created_by_name: str | None
    last_sent_at: Timestamp | None
    last_error: str | None
    created_at: Timestamp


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
    # Who added the player: for admins only.
    added_by_id: str | None
    added_by_name: str | None
    # The photo uploaded in the game; null for the game's own portraits.
    avatar: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _avatar(cls, data: Any) -> Any:
        return _picture_from(data, "avatar_url", player_photo, "player_id")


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
    # Who asked for the redemption and where: for admins only.
    user_id: str | None
    guild_id: str | None
    success: bool
    error_code: str | None
    message: str | None
    created_at: Timestamp


class Totals(ApiModel):
    players: int
    players_enabled: int
    codes: int
    codes_active: int
    codes_pending: int
    # The rest is for admins; a user gets null.
    users: int | None = None
    users_active_7d: int | None = Field(default=None, alias="usersActive7d")
    guilds: int | None = None
    reminders_active: int | None = None
    reminders_failing: int | None = None
    translations: int | None = None
    redemptions_30d: int = Field(alias="redemptions30d")
    redemptions_ok_30d: int = Field(alias="redemptionsOk30d")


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
    redemptions_ok: int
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


class GuildDetail(ApiModel):
    guild: GuildRow
    channels: list[ChannelRow] = []
    commands: list[CommandUse]
    usage_by_day: list[DayUses]
    reminders: list[ReminderRow]
    translations: int


class KingdomCount(ApiModel):
    kingdom: str
    players: int


class PlayerList(ApiModel):
    rows: list[PlayerRow]
    total: int
    kingdoms: list[KingdomCount]


class PlayerDetail(ApiModel):
    player: PlayerRow
    ok: int
    failed: int
    redemptions: list[RedemptionRow]


class ErrorBreakdown(ApiModel):
    error_code: str | None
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


class ErrorCodeCount(ApiModel):
    error_code: str
    count: int


class RedemptionList(ApiModel):
    rows: list[RedemptionRow]
    total: int
    error_codes: list[ErrorCodeCount]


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
