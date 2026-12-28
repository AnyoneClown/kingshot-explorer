"""Database models for the bot."""

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    false,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import UserDefinedType


class Vector(UserDefinedType):
    """Minimal CockroachDB VECTOR type for SQLAlchemy metadata."""

    cache_ok = True

    def __init__(self, dimensions: int):
        self.dimensions = dimensions

    def get_col_spec(self, **kw) -> str:
        return f"VECTOR({self.dimensions})"


class Base(DeclarativeBase):
    """Base class for all database models."""

    pass


class User(Base):
    """User model to track Discord users."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # Discord user ID
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    discriminator: Mapped[str] = mapped_column(String(10), nullable=True)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Discord's avatar hash (cdn.discordapp.com/avatars/{id}/{hash}); None means the default avatar.
    avatar_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)

    # Relationships
    translation_logs: Mapped[list["TranslationLog"]] = relationship("TranslationLog", back_populates="user")
    gift_code_redemptions: Mapped[list["GiftCodeRedemption"]] = relationship(
        "GiftCodeRedemption", back_populates="user"
    )
    registered_players: Mapped[list["RegisteredPlayer"]] = relationship("RegisteredPlayer", back_populates="added_by")

    def __repr__(self) -> str:
        return f"<User(id={self.id}, username={self.username})>"


class TranslationLog(Base):
    """Log of all translations performed by the bot."""

    __tablename__ = "translation_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    guild_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    source_language: Mapped[str | None] = mapped_column(String(50), nullable=True)
    target_language: Mapped[str] = mapped_column(String(50), nullable=False)
    original_text: Mapped[str] = mapped_column(Text, nullable=False)
    translated_text: Mapped[str] = mapped_column(Text, nullable=False)
    translation_type: Mapped[str] = mapped_column(
        String(50), nullable=False, default="manual"  # manual, reaction, command, etc.
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    # Relationships
    user: Mapped["User"] = relationship("User", back_populates="translation_logs")

    def __repr__(self) -> str:
        return f"<TranslationLog(id={self.id}, user_id={self.user_id}, target_language={self.target_language})>"


class RegisteredPlayer(Base):
    """One game account on the gift-code list.

    A code is redeemed for every enabled account, whichever server it belongs to. The
    account belongs to the server it was added from (``added_in_guild_id``): only that
    server's members see it, its managers and ``added_by_user_id`` may change it, and
    that server's limit counts it.
    """

    __tablename__ = "registered_players"
    __table_args__ = (
        # The bot looks for wanted photos every minute and nearly always finds none.
        Index(
            "ix_registered_players_avatar_wanted", "avatar_wanted_at", "id",
            postgresql_where=text("avatar_wanted_at IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    player_id: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    player_uid: Mapped[str | None] = mapped_column(String(255), nullable=True, unique=True, index=True)
    player_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    kingdom: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    castle_level: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The photo the player uploaded in the game (``avatar_url`` of the profile on Jeabslist); None for
    # the game's own portraits. ``avatar_checked_at`` is when the bot last asked.
    avatar_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    avatar_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Someone opened the player on the web site: the bot checks the photo within minutes.
    avatar_wanted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    enabled: Mapped[bool] = mapped_column(default=True, nullable=False, index=True)
    added_by_user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # The Discord server the account was added from. None for accounts added before the
    # bot recorded it: the bot's operators and whoever added the account see and manage
    # those, until an operator moves them to a server on the web site.
    added_in_guild_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    # Added on the web site by someone outside the bot's servers (the public sign-up,
    # ``services/public_signup.py``). Such an account has no server; the owners can stop the
    # codes of all of them at once. False for every account added in a server.
    public_signup: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # Relationships
    added_by: Mapped["User"] = relationship("User", back_populates="registered_players")

    def __repr__(self) -> str:
        return (
            f"<RegisteredPlayer(id={self.id}, player_id={self.player_id}, player_name={self.player_name}, "
            f"player_uid={self.player_uid}, kingdom={self.kingdom}, castle_level={self.castle_level}, "
            f"enabled={self.enabled})>"
        )


class AccountViewer(Base):
    """A member who looks at an account somebody else added (an imported alliance's, usually).

    Written when they type its Governor ID in **Add my ID**; from then on **My accounts**
    shows it to them, without its controls.
    """

    __tablename__ = "account_viewers"

    discord_user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    player_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class AllianceNoticeOriginal(Base):
    """The text a player wrote, kept for the **Original** button under its translations."""

    __tablename__ = "alliance_notice_originals"

    # ``<alliance's game id>:<AllianceNotice.marker>``, which the button carries.
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    language: Mapped[str | None] = mapped_column(String(64), nullable=True)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SiteSetting(Base):
    """A setting of the whole bot that the owners change on the web site, one row per key.

    Read by the site, the bot and the worker on every use (no restart): today the two
    switches of the public sign-up (``services/public_signup.py``). A key without a row has
    its default there.
    """

    __tablename__ = "site_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(256), nullable=False)
    updated_by_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class GiftCodeRedemption(Base):
    """Log of all gift code redemptions."""

    __tablename__ = "gift_code_redemptions"
    __table_args__ = (
        Index(
            "ix_gift_code_redemptions_code_status_player",
            "gift_code",
            "success",
            "error_code",
            "player_id",
        ),
        # An account's redemptions, newest first; also every lookup by player_id alone.
        # (A lookup by gift_code alone is answered by the index above.)
        Index("ix_gift_code_redemptions_player_created", "player_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    guild_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    player_id: Mapped[str] = mapped_column(String(255), nullable=False)
    gift_code: Mapped[str] = mapped_column(String(255), nullable=False)
    success: Mapped[bool] = mapped_column(default=False, nullable=False)
    response_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )

    # Relationships
    user: Mapped["User"] = relationship("User", back_populates="gift_code_redemptions")

    def __repr__(self) -> str:
        return f"<GiftCodeRedemption(id={self.id}, user_id={self.user_id}, player_id={self.player_id}, gift_code={self.gift_code})>"


class GiftCode(Base):
    """Gift codes fetched from the 3rd party API."""

    __tablename__ = "gift_codes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # Using ID from API
    code: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at_api: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    discovered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # "pending" until the automatic redemption run for this code has processed every
    # eligible player; pending codes are resumed (e.g. after a restart) while valid.
    # The server default is "completed" so rows inserted without an explicit status
    # (and all rows that existed before this column) are never re-run by accident.
    auto_redeem_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="pending", server_default="completed"
    )
    auto_redeem_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:
        return f"<GiftCode(id={self.id}, code={self.code})>"


class GiftCodeRerun(Base):
    """When a server's manager last ran a finished code again.

    One such run an hour per code and server. Stored so a restart does not forget it and
    the site can say when the next one is allowed. A row is that server's alone: one
    server neither holds up another nor learns when another ran a code.
    """

    __tablename__ = "gift_code_reruns"
    __table_args__ = (PrimaryKeyConstraint("gift_code", "guild_id"),)

    gift_code: Mapped[str] = mapped_column(String(255), nullable=False)
    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    rerun_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class GiftCodeAnnouncement(Base):
    """A gift-code announcement message, so later passes (and restarts) edit it."""

    __tablename__ = "gift_code_announcements"
    __table_args__ = (PrimaryKeyConstraint("gift_code", "channel_id"),)

    gift_code: Mapped[str] = mapped_column(String(255), nullable=False)
    channel_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class CommandUsageDaily(Base):
    """How often a command ran in a server on one UTC day (no user data)."""

    __tablename__ = "command_usage_daily"
    __table_args__ = (PrimaryKeyConstraint("usage_date", "guild_id", "command_name"),)

    usage_date: Mapped[date] = mapped_column(Date, nullable=False)
    # 0 stands for direct messages.
    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    command_name: Mapped[str] = mapped_column(String(100), nullable=False)
    uses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ScheduledReminder(Base):
    """Persisted Discord reminder schedule."""

    __tablename__ = "scheduled_reminders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    guild_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    channel_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    reminder_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    role_names_json: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    repeat_every_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    created_by_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A ping before calendar events (``services/calendar_ping_service.py``): a JSON list of
    # the occurrences it announces, "<event>@<start>". None for a reminder someone wrote.
    calendar_events: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Not posted at or after this moment (a calendar ping: when its events start).
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # A calendar ping: what its post shows (JSON: each event's name, category, artwork, start
    # and end), so it can be drawn when it is sent. None for older pings and other reminders.
    calendar_details: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A calendar ping that was posted: its message, and when to remove it (its events are over).
    # Both are empty once it is removed, and for a reminder someone wrote.
    post_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    delete_post_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    def __repr__(self) -> str:
        return f"<ScheduledReminder(id={self.id}, channel_id={self.channel_id}, reminder_time={self.reminder_time})>"


class CalendarPingSetting(Base):
    """Which calendar events a server is pinged about, where, how early and whom it pings.

    One row per server, written by ``/calendar`` → **Event pings** or by the web site's job.
    The reminder scheduler turns it into reminders before each start
    (``services/calendar_ping_service.py``).
    """

    __tablename__ = "calendar_ping_settings"

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    channel_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Minutes before an event starts that the ping is posted.
    lead_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    # The role asked for (None: @everyone), and the targets the author was allowed to ping,
    # as a reminder stores them (JSON: a role id, "everyone" or "nobody").
    role_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    role_names_json: Mapped[str] = mapped_column(Text, nullable=False)
    # JSON list of event ids ("castle-battle", "kingdom-of-power:battle"); [] is off.
    events_json: Mapped[str] = mapped_column(Text, nullable=False)
    # JSON list of the alliance's Bear Traps: {"trap": 1 or 2, "start": one opening, UTC ISO}.
    # Each opens again every two days; a trap that is not listed is not set.
    bear_traps_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class GameDataSnapshot(Base):
    """Game data the bot fetched for the web site: a calendar, KvK history, a ranking.

    The site never asks the game itself (docs/web.md); it reads these rows and asks the bot
    (a ``game.refresh`` job) when one is missing or old. ``key`` names what it holds, e.g.
    ``calendar:795`` (``services/game_snapshots.py``).
    """

    __tablename__ = "game_data_snapshots"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    payload: Mapped[str | None] = mapped_column(Text, nullable=True)  # JSON, as the API serves it
    # When the payload was fetched; when the bot last tried, and why that try failed.
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    error: Mapped[str | None] = mapped_column(String(50), nullable=True)


class KvkSeason(Base):
    """One KvK of a kingdom some server plays in, with the details its KvK record lacks.

    The worker fills it from Jeabslist (``services/kvk_tracker.py``): the pairing and its
    stage times, the preparation points per day, the personal top of each preparation day
    and the winner of the castle battle. The record of every KvK comes from
    ``services/kvk_service.py``; a row is matched to it by the day of the castle battle.
    """

    __tablename__ = "kvk_seasons"

    kingdom: Mapped[int] = mapped_column(Integer, primary_key=True)
    # The game's own season number, as the API has it (kingshot.net's is three lower).
    season: Mapped[int] = mapped_column(Integer, primary_key=True)
    opponent: Mapped[int | None] = mapped_column(Integer, nullable=True)
    group_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The kingdom that attacks in the castle battle (it won the preparation), and who won it.
    attack_side: Mapped[int | None] = mapped_column(Integer, nullable=True)
    winner: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Unix seconds of the seven stage boundaries, as the API sends them (JSON list).
    stage_times: Mapped[str | None] = mapped_column(Text, nullable=True)
    battle_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # JSON: both sides' points in total and per day (``kvk_tracker.parse_prep``), and when
    # they were read.
    prep: Mapped[str | None] = mapped_column(Text, nullable=True)
    prep_observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # JSON: ``{"<day>": {"capturedAt", "final", "entries": [...]}}``, the first ten of each side
    # on each prep day. An entry has ``rank, playerId, kingdom, score, name, tag``; tops kept
    # before December 2026 have the game's internal ``uid`` in place of ``playerId``.
    boards: Mapped[str | None] = mapped_column(Text, nullable=True)
    # When the API last saw the pairing (its ``observed_at``).
    observed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class GuildConfiguration(Base):
    """Persisted bot configuration for a Discord guild."""

    __tablename__ = "guild_configurations"

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # Discord guild ID
    use_random_replies: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Members with this role can manage the bot in this guild (besides Manage Server).
    manager_role_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Where gift-code redemption summaries for this guild's roster are posted.
    gift_code_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # The kingdom this server plays in (one per server).
    kingdom_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Where the daily event calendar of that kingdom is posted.
    calendar_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # UTC day of the last calendar post, so a restart does not post the same day twice.
    calendar_last_posted_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    # IANA timezone the server's managers enter reminder times in; unset means UTC.
    time_zone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Language codes chat is translated between ("en,uk"); empty is off, NULL is never chosen.
    translation_languages: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Whether the bot posts its update news in this guild.
    update_news_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    # Where update news is posted; unset means the guild's general channel.
    update_news_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Id of the newest update note this guild was given (see ``services.update_news``).
    update_news_last_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # The alliance of the server's kingdom whose in-game notice is posted here, translated
    # (``handlers.alliance_notices``), as the game numbers it and as managers see it.
    alliance_notice_aid: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    alliance_notice_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Where it is posted; without a channel or an alliance nothing is.
    alliance_notice_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Which notice was posted last (``AllianceNotice.marker``); unset: the current one is due.
    alliance_notice_last: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Where the news of the server's KvK is posted (``handlers.kvk_posts``); unset: nowhere.
    kvk_post_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # What was posted last (``kingdom:season:stage``); unset: the current stage is due.
    kvk_post_last: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Channels chat is not translated in, as "123,456"; empty is none of them.
    translation_skip_channel_ids: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The gift-code panel in the server, so that posting it again replaces it.
    gift_panel_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    gift_panel_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Codes posted in a row while the server had no account; after a few it goes quiet.
    gift_quiet_codes: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    # The last calendar post, removed when the next one is there.
    calendar_post_channel_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    calendar_post_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    def __repr__(self) -> str:
        return (
            f"<GuildConfiguration(guild_id={self.guild_id}, "
            f"use_random_replies={self.use_random_replies})>"
        )


class DiscordGuild(Base):
    """A server the bot is or was in, by the name Discord gives it. Written by the bot."""

    __tablename__ = "discord_guilds"

    guild_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    # cdn.discordapp.com/icons/{guild_id}/{hash}; None when the server has no icon.
    icon_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    member_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # False once the bot is removed; the row stays so old logs keep a name.
    bot_present: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class DiscordChannel(Base):
    """A channel of a server the bot is in (no threads). Written by the bot."""

    __tablename__ = "discord_channels"

    channel_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    # text, voice, category, news, stage, forum, media
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    category_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Whether the bot may post embeds there (View Channel, Send Messages, Embed Links);
    # None for a category and for rows saved before the bot recorded it.
    bot_can_post: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class DiscordRole(Base):
    """A role of a server the bot is in (not @everyone). Written by the bot."""

    __tablename__ = "discord_roles"

    role_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    # Discord's order: the higher, the nearer the top of the server's role list.
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    color: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Anyone may mention it; otherwise only members with "Mention @everyone" may.
    mentionable: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Owned by a bot or an integration: nobody can be given it by hand.
    managed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class DiscordMember(Base):
    """Who is in a server the bot is in (bots left out), and whether they manage the bot there.

    Written by the bot (``services/discord_directory_service.py``); the web site reads it
    to decide who may sign in and what each visitor may see and change.
    """

    __tablename__ = "discord_members"
    __table_args__ = (PrimaryKeyConstraint("guild_id", "user_id"),)

    guild_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    # Administrator, Manage Server or the manager role of /settings
    # (``services.server_roles.is_server_manager``).
    is_manager: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Administrator or Manage Server itself, not only the manager role: who may choose
    # which role that is (a holder of the role must not hand it on).
    manages_server: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class KingshotEntity(Base):
    """Structured Kingshot knowledge entity."""

    __tablename__ = "kingshot_entities"

    id: Mapped[Any] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    entity_type: Mapped[str] = mapped_column(String, nullable=False, index=True)
    slug: Mapped[str] = mapped_column(String, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    source: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    chunks: Mapped[list["KingshotChunk"]] = relationship(
        "KingshotChunk",
        back_populates="entity",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<KingshotEntity(slug={self.slug}, entity_type={self.entity_type})>"


class KingshotChunk(Base):
    """Embedded searchable Kingshot knowledge chunk."""

    __tablename__ = "kingshot_chunks"

    id: Mapped[Any] = mapped_column(UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid())
    entity_id: Mapped[Any] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("kingshot_entities.id", ondelete="CASCADE"),
        nullable=False,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[Any] = mapped_column(Vector(2048), nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, nullable=False, server_default="{}")
    source: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    entity: Mapped["KingshotEntity"] = relationship("KingshotEntity", back_populates="chunks")

    def __repr__(self) -> str:
        return f"<KingshotChunk(id={self.id}, entity_id={self.entity_id})>"
