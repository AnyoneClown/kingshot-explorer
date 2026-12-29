"""What a server's managers ask the bot for from the web site: settings, reminders,
alliance import and running a code again. Each job follows the rule of the Discord command
that does the same, checked against the live server."""

import asyncio
import time
from datetime import datetime, timedelta, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import fakeredis
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from api.schemas import (
    AllianceImportResult,
    AllianceList,
    JobProgress,
    ReminderCancelled,
    ReminderResult,
    RerunResult,
    SettingsResult,
)
from db.models import (
    DiscordChannel,
    GiftCode,
    GiftCodeRerun,
    GuildConfiguration,
    RegisteredPlayer,
    ScheduledReminder,
    User,
)
from handlers.gift_code_handler import GiftCodeHandler
from handlers.gift_runs import WorkerGiftJobs
from handlers.permissions import AccessPolicy
from handlers.site_jobs import SiteJobs
from services.event_scheduler_service import EventSchedulerService
from services.guild_configuration_service import GuildConfigurationService
from services.interaction_tracking_service import InteractionTrackingService
from services.kingshot_calendar_service import CalendarUnavailableError, KingdomNotTrackedError
from services.player_registry_service import PlayerRegistryService
from services.site_jobs import (
    ADD_PLAYERS,
    ADD_PUBLIC_PLAYERS,
    CANCEL_REMINDER,
    CATCH_UP_CODES,
    CHECK_CODE,
    DONE,
    FAILED,
    GIFT_RERUN,
    IMPORT_ALLIANCE,
    LIST_ALLIANCES,
    MANAGER_KINDS,
    RERUN_CODE,
    RUNNING,
    SAVE_CALENDAR_PINGS,
    SAVE_REMINDER,
    UPDATE_SETTINGS,
    WORKER,
    SiteJobQueue,
    SiteJobRunner,
    consumer_of,
)
from tests.sqlite_helpers import SqliteDb
from tests.test_gift_code_rosters import FakeGiftCodeService, add_code

GUILD, OTHER_GUILD = 10, 20
OPERATOR, ADMIN, STEWARD, MEMBER, STRANGER, BANNED, BOT = 900, 1, 2, 3, 4, 5, 99
STEWARD_ROLE, FANS_ROLE, BOT_ROLE = 501, 502, 503
GIFTS, CALENDAR, LOCKED, QUIET, VOICE, OTHER_CHANNEL = 601, 602, 603, 604, 605, 701
KINGDOM = 830
TOMORROW = (datetime.now(UTC) + timedelta(days=1)).strftime("%Y-%m-%d")


def permissions(**changed):
    allowed = {
        "view_channel": True, "send_messages": True, "send_messages_in_threads": True,
        "embed_links": True, "mention_everyone": True, "pin_messages": True,
    }
    return SimpleNamespace(**{**allowed, **changed})


class Channel:
    """A channel that knows what each member, and the bot, may do in it."""

    def __init__(self, channel_id, guild, *, kind="text", by_member=None):
        self.id, self.guild, self.name = channel_id, guild, f"channel-{channel_id}"
        self.type = SimpleNamespace(name=kind)
        self.by_member = by_member or {}
        self.sent, self.deleted, self.pinned = [], [], []

    def permissions_for(self, member):
        return self.by_member.get(member.id, permissions())

    async def send(self, **message):
        if not self.by_member.get(BOT, permissions()).send_messages:
            raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")
        self.sent.append(message)

        async def pin():
            self.pinned.append(self.id * 10)

        return SimpleNamespace(id=self.id * 10, channel=self, pin=pin)

    async def pins(self):
        for message in ():
            yield message

    def get_partial_message(self, message_id):
        async def delete():
            self.deleted.append(message_id)

        return SimpleNamespace(delete=delete)


def role(role_id, name, *, managed=False, mentionable=True, default=False):
    return SimpleNamespace(id=role_id, name=name, managed=managed, mentionable=mentionable, is_default=lambda: default)


def person(user_id, *, manage=False, roles=()):
    return SimpleNamespace(
        id=user_id, name=f"user{user_id}", discriminator="0", display_name=f"User {user_id}", bot=False,
        roles=list(roles), guild_permissions=SimpleNamespace(manage_guild=manage, administrator=False),
    )


def server():
    guild = SimpleNamespace(id=GUILD, name="Alpha Hall", me=SimpleNamespace(id=BOT))
    steward = role(STEWARD_ROLE, "Stewards")
    guild.roles = [role(GUILD, "@everyone", default=True), steward, role(FANS_ROLE, "Fans"),
                   role(BOT_ROLE, "Some Bot", managed=True)]
    members = [person(ADMIN, manage=True), person(STEWARD, roles=[steward]), person(MEMBER), person(BANNED, manage=True)]
    guild.channels = [
        Channel(GIFTS, guild),
        Channel(CALENDAR, guild, kind="news"),
        # The bot cannot write here, and the steward can neither write nor ping.
        Channel(LOCKED, guild, by_member={BOT: permissions(send_messages=False), STEWARD: permissions(send_messages=False)}),
        # Nobody but the admin may ping @everyone here, the bot included.
        Channel(QUIET, guild, by_member={BOT: permissions(mention_everyone=False),
                                         STEWARD: permissions(mention_everyone=False)}),
        Channel(VOICE, guild, kind="voice"),
    ]
    guild.get_member = {member.id: member for member in members}.get
    guild.get_channel = {channel.id: channel for channel in guild.channels}.get
    return guild


def other_server():
    guild = SimpleNamespace(id=OTHER_GUILD, name="Beta Keep", me=SimpleNamespace(id=BOT), roles=[])
    guild.channels = [Channel(OTHER_CHANNEL, guild)]
    guild.get_member = {STRANGER: person(STRANGER, manage=True)}.get
    guild.get_channel = {OTHER_CHANNEL: guild.channels[0]}.get
    return guild


class Calendar:
    def __init__(self):
        self.unknown, self.down, self.posted = set(), False, []

    async def verify_kingdom(self, kingdom):
        if self.down:
            raise CalendarUnavailableError("down")
        if kingdom in self.unknown:
            raise KingdomNotTrackedError(kingdom)

    async def post_now(self, guild_id):
        self.posted.append(guild_id)
        return True, "Today's calendar is posted."


class GameData:
    """The game data service (services/jeabslist_service.py): an alliance with its members."""

    configured = True

    def __init__(self):
        self.members = [{"id": str(1000 + n), "name": name, "power": 1, "town_hall_level": 30, "rank": 1}
                        for n, name in enumerate(("One", "Two", "Three"), start=1)]
        # Two more have no Governor ID yet: the name is missing with it.
        self.members += [{"id": "", "name": "", "power": 0, "town_hall_level": 0, "rank": 1}] * 2
        self.changed = {}
        self.failing = False

    async def get_alliance(self, aid, kid=None):
        if self.failing:
            return {"success": False, "status_code": None, "error_code": "NETWORK_ERROR", "error_message": "upstream is down"}
        return {"success": True, "status_code": 200, "data": {
            "id": 83900009, "abbr": "FKN", "name": "Frost Knights", "kingdom": KINGDOM, "members": self.members,
            "member_count": len(self.members), "updated_at": "2026-12-23T20:07:32Z", **self.changed,
        }}

    async def get_ranked_alliances(self, kid):
        return {"success": False, "status_code": 404, "error_code": "NOT_FOUND", "error_message": "not_found"}


ALLIANCES = [
    {"aid": "83900009", "abbr": "FKN", "name": "Frost Knights", "power": 900, "rank": 1, "member_count": 4},
    {"aid": "83900010", "abbr": "SUN", "name": "Sunfire", "power": 500, "rank": 2, "member_count": 80},
    {"aid": "broken", "abbr": "BAD", "name": "No Id", "power": 1, "rank": 3, "member_count": 1},
    # Never read by the API: only its ID and its power are known.
    {"aid": "83900155", "abbr": None, "name": None, "power": 1, "rank": 4, "member_count": None},
]


class World:
    """A bot with two servers, real services on SQLite, and the site's job kinds."""

    def __init__(self, *, server_limit=None):
        self.db = db = SqliteDb()
        for model in (ScheduledReminder, GuildConfiguration, DiscordChannel):
            model.__table__.create(db.engine)
        self.guild = server()
        guilds = {GUILD: self.guild, OTHER_GUILD: other_server()}
        self.bot = SimpleNamespace(get_guild=guilds.get, get_user=lambda user_id: None, get_channel=lambda _: None,
                                   tree=SimpleNamespace(get_command=lambda name: None),
                                   user=SimpleNamespace(id=BOT, name="bot", discriminator="0", display_name="Bot"))
        self.settings = GuildConfigurationService(db_manager=db)
        self.heard = []

        async def listener(guild_id, changed):
            self.heard.append((guild_id, set(changed)))

        self.settings.add_listener(listener)
        self.calendar = Calendar()
        self.scheduler = EventSchedulerService(db)
        self.game = GameData()
        self.registry = PlayerRegistryService(db, operator_ids={OPERATOR}, server_limit=server_limit)
        self.gift = GiftCodeHandler(
            gift_code_service=FakeGiftCodeService(db),
            player_info_service=SimpleNamespace(),
            bot=self.bot,
            config=SimpleNamespace(admin_user_ids={OPERATOR}, max_self_registered_players=2, auto_redeem_channels=set()),
            interaction_tracking_service=InteractionTrackingService(db),
            player_registry_service=self.registry,
            guild_configuration_service=self.settings,
            kingshot_data_service=self.game,
        )
        self.gift._ensure_pending_worker = lambda: None
        self.gift._alliance_cache[KINGDOM] = (time.monotonic(), [dict(alliance) for alliance in ALLIANCES])
        self.gift.ALLIANCE_IDS_RETRY_SECONDS, self.gift.ALLIANCE_IDS_WAIT_SECONDS = 0.05, 0.2
        self.queue = SiteJobQueue(fakeredis.FakeAsyncRedis(decode_responses=True))
        self.jobs = SiteJobs(
            self.bot,
            access_policy=AccessPolicy({OPERATOR}, guild_configuration_service=self.settings, banned_user_ids={BANNED}),
            player_registry_service=self.registry,
            player_info_service=SimpleNamespace(),
            interaction_tracking_service=InteractionTrackingService(db),
            gift_code_handler=self.gift,
            max_self_registered=2,
            guild_configuration_service=self.settings,
            calendar_handler=self.calendar,
            scheduler_service=self.scheduler,
            queue=self.queue,
        )
        self.runner = SiteJobRunner(self.queue)
        self.jobs.register(self.runner)

    async def ask(self, kind, user_id, payload, guild_id=GUILD):
        job = await self.queue.enqueue(
            kind, user_id=user_id, guild_id=guild_id, payload={**payload, "visitorName": "From Site"}
        )
        await self.runner.run_once()
        await self.runner.wait()
        return await self.queue.get(job.id)

    async def stored(self, guild_id=GUILD):
        self.settings.invalidate()
        return await self.settings.get_or_create_for_guild(guild_id)

    def reminders(self):
        with Session(self.db.engine) as session:
            return list(session.scalars(select(ScheduledReminder).order_by(ScheduledReminder.id)))

    def reruns(self):
        """The servers whose managers ran a code again, as stored."""
        with Session(self.db.engine) as session:
            return sorted((row.gift_code, row.guild_id) for row in session.scalars(select(GiftCodeRerun)))

    def listed(self):
        with Session(self.db.engine) as session:
            return {row.player_id: (row.added_by_user_id, row.added_in_guild_id, row.enabled)
                    for row in session.scalars(select(RegisteredPlayer))}


@pytest.fixture
def world():
    return World()


def refusal(job):
    return job.status, job.error


# --- who may ask ------------------------------------------------------------------------

MANAGER_JOBS = [
    (UPDATE_SETTINGS, {"changes": {"ai_replies": True}}),
    (SAVE_REMINDER, {"reminderId": None, "channelId": GIFTS, "when": f"{TOMORROW} 12:00", "message": "Bear trap"}),
    (LIST_ALLIANCES, {"kingdom": KINGDOM}),
    (IMPORT_ALLIANCE, {"kingdom": KINGDOM, "alliance": "FKN"}),
    (RERUN_CODE, {"code": "WINTER"}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,payload", MANAGER_JOBS, ids=[kind for kind, _ in MANAGER_JOBS])
async def test_only_a_manager_of_that_server_now_gets_a_manager_job_done(world, kind, payload):
    add_code(world.db, 1, "WINTER", status="completed")

    # A member, a manager of another server, someone the bot bans, and a server the bot is not in.
    assert refusal(await world.ask(kind, MEMBER, payload)) == (FAILED, "not_manager")
    assert refusal(await world.ask(kind, STRANGER, payload)) == (FAILED, "not_member")
    assert refusal(await world.ask(kind, BANNED, payload)) == (FAILED, "forbidden")
    assert refusal(await world.ask(kind, ADMIN, payload, guild_id=12345)) == (FAILED, "not_member")
    assert refusal(await world.ask(kind, OPERATOR, payload, guild_id=12345)) == (FAILED, "not_found")

    # Nothing was changed for any of them.
    assert (await world.stored()).use_random_replies is False
    assert world.reminders() == [] and world.listed() == {}
    assert world.reruns() == []

    # The server's own manager, by Discord permission or by the chosen role, and an owner who is not in it.
    await world.settings.update_for_guild(GUILD, manager_role_id=STEWARD_ROLE)
    for who in (ADMIN, STEWARD, OPERATOR):
        assert (await world.ask(kind, who, payload)).status == DONE, who


# --- settings ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_settings_form_is_saved_through_the_bots_own_service_with_what_follows_it(world):
    # The bot's copy of the settings is warm, as after any message in the server.
    assert (await world.settings.get_or_create_for_guild(GUILD)).kingdom_id is None

    done = await world.ask(UPDATE_SETTINGS, ADMIN, {"changes": {
        "kingdom": KINGDOM, "gift_code_channel_id": GIFTS, "calendar_channel_id": CALENDAR,
        "update_news_channel_id": GIFTS, "translation_languages": ["uk", "en"], "time_zone": "europe/kyiv",
        "manager_role_id": STEWARD_ROLE, "ai_replies": True, "translation_skip_channel_ids": [GIFTS],
    }})

    assert done.status == DONE
    result = SettingsResult.model_validate(done.result)
    assert result.saved is True and result.problems == [] and result.warnings == []
    assert sorted(result.changed) == [
        "aiReplies", "calendarChannelId", "giftCodeChannelId", "kingdom", "managerRoleId", "timeZone",
        "translationLanguages", "translationSkipChannelIds", "updateNewsChannelId",
    ]
    assert result.settings.model_dump() == {
        "kingdom": KINGDOM, "gift_code_channel_id": str(GIFTS), "calendar_channel_id": str(CALENDAR),
        "update_news_channel_id": str(GIFTS), "update_news_enabled": True, "translation_languages": ["en", "uk"],
        "time_zone": "Europe/Kyiv", "manager_role_id": str(STEWARD_ROLE), "ai_replies": True,
        "alliance_notice_aid": None, "alliance_notice_name": None, "alliance_notice_channel_id": None,
        "kvk_post_channel_id": None, "translation_skip_channel_ids": [str(GIFTS)],
    }
    # The gift-code panel is in the new gift-code channel, and the bot remembers it.
    assert result.panel_posted is True and len(world.guild.get_channel(GIFTS).sent) == 1
    assert world.guild.get_channel(GIFTS).pinned == [GIFTS * 10]
    assert (await world.settings.get_or_create_for_guild(GUILD)).gift_panel_channel_id == GIFTS
    # Today's calendar is posted once the daily post has a kingdom and a channel, as after /settings.
    assert result.calendar.model_dump() == {"posted": True, "message": "Today's calendar is posted."}
    assert world.calendar.posted == [GUILD]
    # The running bot has the new values without a database read, and its listeners heard
    # (the member list follows the manager role).
    cached = world.settings._cached(GUILD)
    assert (cached.kingdom_id, cached.manager_role_id, cached.use_random_replies) == (KINGDOM, STEWARD_ROLE, True)
    assert world.heard and "manager_role_id" in world.heard[0][1] and world.heard[0][0] == GUILD
    stored = await world.stored()
    assert (stored.time_zone, stored.translation_languages, stored.calendar_channel_id) == ("Europe/Kyiv", "en,uk", CALENDAR)

    # The same form again changes nothing and posts nothing.
    world.heard.clear()
    again = SettingsResult.model_validate((await world.ask(UPDATE_SETTINGS, ADMIN, {"changes": {
        "kingdom": KINGDOM, "calendar_channel_id": CALENDAR, "time_zone": "Europe/Kyiv", "ai_replies": True,
    }})).result)
    assert (again.saved, again.changed, again.calendar) == (True, [], None)
    assert world.calendar.posted == [GUILD] and world.heard == []


@pytest.mark.asyncio
async def test_a_form_with_one_wrong_field_saves_nothing_and_names_each_problem(world):
    done = await world.ask(UPDATE_SETTINGS, ADMIN, {"changes": {
        "ai_replies": True,
        "kingdom": 0,
        "gift_code_channel_id": OTHER_CHANNEL,  # a channel of another server
        "calendar_channel_id": VOICE,  # not a text channel
        "translation_languages": ["en", "xx"],
        "time_zone": "Atlantis",
        "manager_role_id": BOT_ROLE,
    }})

    result = SettingsResult.model_validate(done.result)
    assert done.status == DONE and result.saved is False and result.changed == []
    assert {(problem.field, problem.code) for problem in result.problems} == {
        ("kingdom", "invalid_kingdom"), ("giftCodeChannelId", "unknown_channel"),
        ("calendarChannelId", "unknown_channel"), ("translationLanguages", "unknown_language"),
        ("timeZone", "unknown_time_zone"), ("managerRoleId", "role_not_assignable"),
    }
    assert result.settings.ai_replies is False and (await world.stored()).use_random_replies is False
    assert world.heard == []

    more = SettingsResult.model_validate((await world.ask(UPDATE_SETTINGS, ADMIN, {"changes": {
        "translation_languages": ["en", "uk", "de", "fr"], "manager_role_id": 424242, "calendar_channel_id": CALENDAR,
    }})).result)
    assert {(problem.field, problem.code) for problem in more.problems} == {
        ("translationLanguages", "too_many_languages"), ("managerRoleId", "unknown_role"),
        # The daily calendar is posted for a kingdom: without one there is nothing to post.
        ("calendarChannelId", "kingdom_required"),
    }

    # Not a form at all.
    assert refusal(await world.ask(UPDATE_SETTINGS, ADMIN, {"changes": {"owner": 1}})) == (FAILED, "invalid")
    assert refusal(await world.ask(UPDATE_SETTINGS, ADMIN, {"changes": None})) == (FAILED, "invalid")


@pytest.mark.asyncio
async def test_only_manage_server_itself_changes_the_manager_role(world):
    await world.settings.update_for_guild(GUILD, manager_role_id=STEWARD_ROLE)

    # A holder of the manager role manages the bot but may not hand the role on.
    denied = SettingsResult.model_validate(
        (await world.ask(UPDATE_SETTINGS, STEWARD, {"changes": {"manager_role_id": FANS_ROLE, "ai_replies": True}})).result
    )
    assert denied.saved is False
    assert [(problem.field, problem.code) for problem in denied.problems] == [("managerRoleId", "manager_role_denied")]
    assert (await world.stored()).manager_role_id == STEWARD_ROLE

    # Sending the role unchanged with the rest of the form is not a change of it.
    kept = SettingsResult.model_validate(
        (await world.ask(UPDATE_SETTINGS, STEWARD, {"changes": {"manager_role_id": STEWARD_ROLE, "ai_replies": True}})).result
    )
    assert (kept.saved, kept.changed) == (True, ["aiReplies"])

    for who, new_role in ((ADMIN, FANS_ROLE), (OPERATOR, None)):
        changed = SettingsResult.model_validate(
            (await world.ask(UPDATE_SETTINGS, who, {"changes": {"manager_role_id": new_role}})).result
        )
        assert (changed.saved, changed.settings.manager_role_id) == (True, new_role and str(new_role))


@pytest.mark.asyncio
async def test_a_kingdom_is_checked_with_the_event_calendar_as_in_discord(world):
    world.calendar.unknown.add(999)
    unknown = SettingsResult.model_validate(
        (await world.ask(UPDATE_SETTINGS, ADMIN, {"changes": {"kingdom": 999, "ai_replies": True}})).result
    )
    assert unknown.saved is False
    assert [(problem.field, problem.code) for problem in unknown.problems] == [("kingdom", "kingdom_not_tracked")]
    stored = await world.stored()
    assert (stored.kingdom_id, stored.use_random_replies) == (None, False)

    # A calendar that does not answer refuses nothing: saved, with a warning.
    world.calendar.down = True
    unchecked = SettingsResult.model_validate(
        (await world.ask(UPDATE_SETTINGS, ADMIN, {"changes": {"kingdom": "#830"}})).result
    )
    assert (unchecked.saved, unchecked.settings.kingdom) == (True, KINGDOM)
    assert [warning.code for warning in unchecked.warnings] == ["kingdom_unchecked"]
    # No calendar channel yet, so nothing was due to be posted.
    assert unchecked.calendar is None and world.calendar.posted == []

    # A kingdom, once set, is changed but not taken away.
    cleared = SettingsResult.model_validate(
        (await world.ask(UPDATE_SETTINGS, ADMIN, {"changes": {"kingdom": None}})).result
    )
    assert [(problem.field, problem.code) for problem in cleared.problems] == [("kingdom", "invalid_kingdom")]


@pytest.mark.asyncio
async def test_channels_can_be_cleared_and_a_channel_the_bot_cannot_post_in_is_saved_with_a_warning(world):
    await world.settings.update_for_guild(GUILD, update_news_enabled=False)
    world.guild.get_channel(LOCKED).by_member[BOT] = permissions(send_messages=False)

    saved = SettingsResult.model_validate((await world.ask(UPDATE_SETTINGS, ADMIN, {"changes": {
        "gift_code_channel_id": LOCKED, "update_news_channel_id": GIFTS,
    }})).result)

    assert saved.saved is True
    # One warning, not a second one about the panel that could not go there.
    assert [(warning.code, warning.field) for warning in saved.warnings] == [("bot_cannot_post", "giftCodeChannelId")]
    assert saved.warnings[0].message == f"I can't post in #channel-{LOCKED}. Allow me Send Messages there."
    assert saved.panel_posted is False
    # Picking a channel for the update news is asking for the news.
    assert saved.settings.update_news_enabled is True and "updateNewsEnabled" in saved.changed

    # Said outright, the switch wins over the channel.
    off = SettingsResult.model_validate((await world.ask(UPDATE_SETTINGS, ADMIN, {"changes": {
        "gift_code_channel_id": None, "update_news_channel_id": None, "update_news_enabled": False,
        "translation_languages": [],
    }})).result)
    assert off.saved is True and off.warnings == []
    assert (off.settings.gift_code_channel_id, off.settings.update_news_channel_id, off.settings.update_news_enabled) == (
        None, None, False,
    )
    # The bot news had a channel; an empty menu switches them off without another word.
    async def change(**changes):
        return SettingsResult.model_validate((await world.ask(UPDATE_SETTINGS, ADMIN, {"changes": changes})).result)

    on = await change(gift_code_channel_id=GIFTS, update_news_channel_id=GIFTS)
    assert on.settings.update_news_enabled is True and on.panel_posted is True
    cleared = await change(gift_code_channel_id=None, update_news_channel_id=None)
    assert (cleared.settings.update_news_enabled, cleared.panel_posted, cleared.warnings) == (False, None, [])
    # The panel went away with its channel.
    assert world.guild.get_channel(GIFTS).deleted == [GIFTS * 10]
    # Where the bot may not pin the panel, the page asks the manager to.
    world.guild.get_channel(QUIET).by_member[BOT] = permissions(pin_messages=False)
    unpinned = await change(gift_code_channel_id=QUIET)
    assert unpinned.panel_posted is True and world.guild.get_channel(QUIET).pinned == []
    assert [(warning.code, warning.field) for warning in unpinned.warnings] == [("panel_not_pinned", None)]
    # A server that never chose languages and a form that sends none are the same picture.
    assert "translationLanguages" not in off.changed


@pytest.mark.asyncio
async def test_an_alliance_for_its_notices_is_picked_from_the_kingdoms_list(world):
    await world.settings.update_for_guild(GUILD, kingdom_id=KINGDOM)
    world.guild.get_channel(LOCKED).by_member[BOT] = permissions(embed_links=False)

    saved = SettingsResult.model_validate((await world.ask(UPDATE_SETTINGS, ADMIN, {"changes": {
        "alliance_notice_aid": 83900010, "alliance_notice_channel_id": LOCKED,
    }})).result)

    assert saved.saved and saved.changed == ["allianceNoticeAid", "allianceNoticeChannelId"]
    assert (saved.settings.alliance_notice_aid, saved.settings.alliance_notice_name) == ("83900010", "[SUN] Sunfire")
    assert [(warning.code, warning.field) for warning in saved.warnings] == [("bot_cannot_post", "allianceNoticeChannelId")]

    # One the list leaves out for want of a name can be chosen too: the notices bring their own.
    unread = SettingsResult.model_validate((await world.ask(UPDATE_SETTINGS, ADMIN, {"changes": {
        "alliance_notice_aid": 83900155,
    }})).result)
    assert (unread.settings.alliance_notice_aid, unread.settings.alliance_notice_name) == ("83900155", "Alliance 83900155")

    unknown = SettingsResult.model_validate((await world.ask(UPDATE_SETTINGS, ADMIN, {"changes": {
        "alliance_notice_aid": 83999999,
    }})).result)
    assert not unknown.saved and [(p.field, p.code) for p in unknown.problems] == [("allianceNoticeAid", "unknown_alliance")]
    assert unknown.settings.alliance_notice_aid == "83900155"


# --- reminders --------------------------------------------------------------------------


def reminder(channel_id=GIFTS, when=f"{TOMORROW} 12:00", message="Bear trap in 10 minutes", **more):
    return {"reminderId": None, "channelId": channel_id, "when": when, "message": message,
            "repeatEveryDays": None, "mentions": ["everyone"], "preview": False, **more}


@pytest.mark.asyncio
async def test_a_manager_schedules_a_reminder_in_the_servers_timezone(world):
    await world.settings.update_for_guild(GUILD, time_zone="Europe/Kyiv")

    preview = await world.ask(SAVE_REMINDER, ADMIN, reminder(preview=True, repeatEveryDays=2))
    shown = ReminderResult.model_validate(preview.result)
    assert (shown.saved, shown.reminder_id, shown.pings, shown.repeat_every_days) == (False, None, ["@everyone"], 2)
    assert world.reminders() == []

    # A browser's date-and-time field puts a T between the two.
    done = await world.ask(SAVE_REMINDER, ADMIN, reminder(when=f"{TOMORROW}T12:00", repeatEveryDays=2))

    result = ReminderResult.model_validate(done.result)
    (saved,) = world.reminders()
    assert (result.saved, result.reminder_id, result.channel_id) == (True, str(saved.id), str(GIFTS))
    assert (result.local_time, result.time_zone) == (f"{TOMORROW} 12:00", "Europe/Kyiv")
    # Noon in Kyiv is 10:00 UTC in winter.
    assert result.time == datetime.strptime(f"{TOMORROW} 10:00", "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
    assert (saved.guild_id, saved.channel_id, saved.created_by_user_id) == (GUILD, GIFTS, ADMIN)
    assert (saved.role_names_json, saved.message, saved.repeat_every_days, saved.is_active) == (
        '["everyone"]', "Bear trap in 10 minutes", 2, True,
    )
    assert result.pings == ["@everyone"] and result.dropped_pings == [] and result.warnings == []


@pytest.mark.asyncio
async def test_a_reminder_mentions_whom_the_form_picks(world):
    async def saved(**form):
        return ReminderResult.model_validate((await world.ask(SAVE_REMINDER, ADMIN, reminder(**form))).result)

    nobody = await saved(mentions=[])
    assert (nobody.pings, nobody.dropped_pings, nobody.warnings) == ([], [], [])
    # A role is kept by its id, and @everyone, which Discord counts among the roles, by its name.
    both = await saved(mentions=[str(FANS_ROLE), str(GUILD)])
    assert both.pings == ["@Fans", "@everyone"]
    assert [row.role_names_json for row in world.reminders()] == ['["nobody"]', f'["{FANS_ROLE}", "everyone"]']
    assert refusal(await world.ask(SAVE_REMINDER, ADMIN, reminder(mentions=["404"]))) == (FAILED, "unknown_role")

    # An edit without a choice keeps the mentions, one with it changes them.
    fans = world.reminders()[1].id
    assert (await saved(reminderId=fans, when=None, mentions=None)).pings == ["@Fans", "@everyone"]
    assert (await saved(reminderId=fans, when=None, mentions=[])).pings == []
    assert world.reminders()[1].role_names_json == '["nobody"]'


@pytest.mark.asyncio
async def test_the_authors_and_the_bots_permissions_in_the_channel_decide_as_in_discord(world):
    await world.settings.update_for_guild(GUILD, manager_role_id=STEWARD_ROLE)

    # Who cannot write in a channel cannot schedule posts there.
    assert refusal(await world.ask(SAVE_REMINDER, STEWARD, reminder(LOCKED))) == (FAILED, "cannot_post")
    # Where the bot cannot write, a reminder could never be delivered.
    assert refusal(await world.ask(SAVE_REMINDER, ADMIN, reminder(LOCKED))) == (FAILED, "bot_cannot_post")
    # A channel of another server, and one that is gone, are the same from here.
    assert refusal(await world.ask(SAVE_REMINDER, ADMIN, reminder(OTHER_CHANNEL))) == (FAILED, "channel_gone")
    assert refusal(await world.ask(SAVE_REMINDER, ADMIN, reminder(None))) == (FAILED, "channel_gone")
    assert world.reminders() == []

    # Who may not mention @everyone gets a reminder without a ping.
    quiet = ReminderResult.model_validate((await world.ask(SAVE_REMINDER, STEWARD, reminder(QUIET))).result)
    assert (quiet.saved, quiet.pings, quiet.dropped_pings) == (True, [], ["@everyone"])
    assert [warning.code for warning in quiet.warnings] == ["ping_dropped"]
    # A role that anyone may mention stays.
    fans = ReminderResult.model_validate(
        (await world.ask(SAVE_REMINDER, STEWARD, reminder(QUIET, mentions=[str(FANS_ROLE)], preview=True))).result
    )
    assert (fans.pings, fans.warnings) == (["@Fans"], [])
    # The author may, the bot may not: saved, and the page is told nobody will be notified.
    unheard = ReminderResult.model_validate((await world.ask(SAVE_REMINDER, ADMIN, reminder(QUIET))).result)
    assert (unheard.saved, unheard.pings) == (True, ["@everyone"])
    assert [warning.code for warning in unheard.warnings] == ["bot_cannot_ping"]
    assert [row.role_names_json for row in world.reminders()] == ['["nobody"]', '["everyone"]']

    # An owner who is not in the server has nobody's permissions to be held to.
    assert (await world.ask(SAVE_REMINDER, OPERATOR, reminder(GIFTS))).status == DONE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changed,code",
    [
        ({"message": "   "}, "invalid_message"),
        ({"message": "x" * 1901}, "invalid_message"),
        ({"when": "tomorrow at noon"}, "invalid_time"),
        ({"when": None}, "invalid_time"),
        ({"when": "2020-01-01 12:00"}, "time_in_past"),
        ({"repeatEveryDays": 0}, "invalid_repeat"),
        ({"repeatEveryDays": 366}, "invalid_repeat"),
        ({"repeatEveryDays": "2"}, "invalid_repeat"),
    ],
)
async def test_a_reminder_form_is_refused_for_the_same_reasons_as_the_discord_form(world, changed, code):
    assert refusal(await world.ask(SAVE_REMINDER, ADMIN, reminder(**changed))) == (FAILED, code)
    assert world.reminders() == []


@pytest.mark.asyncio
async def test_clock_changes_are_not_guessed(world):
    await world.settings.update_for_guild(GUILD, time_zone="Europe/Kyiv")

    # 03:30 does not exist on the night the clocks go forward; 03:30 happens twice when they go back.
    missing = await world.ask(SAVE_REMINDER, ADMIN, reminder(when="2099-03-29 03:30"))
    twice = await world.ask(SAVE_REMINDER, ADMIN, reminder(when="2099-10-25 03:30"))

    assert [refusal(missing), refusal(twice)] == [(FAILED, "time_does_not_exist"), (FAILED, "time_is_ambiguous")]


@pytest.mark.asyncio
async def test_a_reminder_is_edited_in_place_and_keeps_its_time_and_pings_unless_changed(world):
    await world.scheduler.schedule_event(
        GIFTS, datetime(2099, 1, 1, 12, 0, tzinfo=UTC), ["Fans"], "Old text", 7,
        guild_id=GUILD, created_by_user_id=MEMBER,
    )
    (stored,) = world.reminders()

    kept = await world.ask(SAVE_REMINDER, ADMIN, reminder(reminderId=stored.id, when=None, mentions=None, message="New text"))

    result = ReminderResult.model_validate(kept.result)
    assert (result.saved, result.reminder_id, result.message, result.repeat_every_days) == (True, str(stored.id), "New text", None)
    assert (result.local_time, result.pings) == ("2099-01-01 12:00", ["@Fans"])
    (after,) = world.reminders()
    assert (after.id, after.message, after.repeat_every_days, after.role_names_json) == (stored.id, "New text", None, '["Fans"]')
    # Who made it stays who made it.
    assert after.created_by_user_id == MEMBER

    moved = ReminderResult.model_validate(
        (await world.ask(SAVE_REMINDER, ADMIN, reminder(reminderId=stored.id, when="2099-02-02 08:15", mentions=None, preview=True))).result
    )
    assert (moved.saved, moved.local_time) == (False, "2099-02-02 08:15")
    assert world.reminders()[0].message == "New text"

    # A role that cannot be mentioned is dropped for an editor who may not ping everyone.
    world.guild.roles[2].mentionable = False
    await world.settings.update_for_guild(GUILD, manager_role_id=STEWARD_ROLE)
    world.guild.get_channel(GIFTS).by_member[STEWARD] = permissions(mention_everyone=False)
    dropped = ReminderResult.model_validate(
        (await world.ask(SAVE_REMINDER, STEWARD, reminder(reminderId=stored.id, when=None, mentions=None))).result
    )
    assert (dropped.pings, dropped.dropped_pings) == ([], ["@Fans"])
    assert world.reminders()[0].role_names_json == '["nobody"]'


@pytest.mark.asyncio
async def test_a_reminder_that_is_gone_or_belongs_elsewhere_cannot_be_edited(world):
    when = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
    await world.scheduler.schedule_event(OTHER_CHANNEL, when, ["everyone"], "Theirs", guild_id=OTHER_GUILD)
    await world.scheduler.schedule_event(GIFTS, when, ["everyone"], "Cancelled", guild_id=GUILD)
    theirs, cancelled = world.reminders()
    await world.scheduler.cancel_event(GIFTS, cancelled.id)

    # Named with a channel of this server, another server's reminder is not found there.
    foreign = await world.ask(SAVE_REMINDER, ADMIN, reminder(reminderId=theirs.id, when=None, message="Mine now"))
    stopped = await world.ask(SAVE_REMINDER, ADMIN, reminder(reminderId=cancelled.id, when=None))
    unknown = await world.ask(SAVE_REMINDER, ADMIN, reminder(reminderId=424242, when=None))

    assert [refusal(job) for job in (foreign, stopped, unknown)] == [(FAILED, "reminder_gone")] * 3

    with Session(world.db.engine) as session:
        session.add(
            ScheduledReminder(
                channel_id=GIFTS, guild_id=GUILD, reminder_time=when.replace(tzinfo=None), message="Bear Trap 1",
                role_names_json='["everyone"]', calendar_events="[]", is_active=True,
            )
        )
        session.commit()
    ping = world.reminders()[-1]
    followed = await world.ask(SAVE_REMINDER, ADMIN, reminder(reminderId=ping.id, when=None, message="Mine now"))
    assert refusal(followed) == (FAILED, "calendar_ping")
    assert world.reminders()[-1].message == "Bear Trap 1"
    with Session(world.db.engine) as session:
        session.delete(session.get(ScheduledReminder, ping.id))
        session.commit()
    assert [row.message for row in world.reminders()] == ["Theirs", "Cancelled"]


@pytest.mark.asyncio
async def test_a_reminder_is_cancelled_by_a_manager_who_may_write_in_its_channel(world):
    await world.settings.update_for_guild(GUILD, manager_role_id=STEWARD_ROLE)
    when = datetime(2099, 1, 1, 12, 0, tzinfo=UTC)
    for channel_id, guild_id in ((LOCKED, GUILD), (GIFTS, GUILD), (QUIET, None), (OTHER_CHANNEL, OTHER_GUILD)):
        await world.scheduler.schedule_event(channel_id, when, ["everyone"], f"In {channel_id}", guild_id=guild_id)
    locked, gifts, quiet, theirs = world.reminders()

    def cancel(row, channel_id=None):
        return {"reminderId": row.id, "channelId": channel_id or row.channel_id}

    # In Discord, Cancel works only in the reminder's channel: a manager who cannot write
    # in it does not stop it from the site either. The answer is the one a change gets.
    assert refusal(await world.ask(CANCEL_REMINDER, STEWARD, cancel(locked))) == (FAILED, "cannot_post")
    assert refusal(await world.ask(SAVE_REMINDER, STEWARD, reminder(LOCKED, reminderId=locked.id, when=None))) == (
        FAILED, "cannot_post",
    )
    # Not a manager, not in the server, another server's reminder, a channel that is not this server's.
    assert refusal(await world.ask(CANCEL_REMINDER, MEMBER, cancel(gifts))) == (FAILED, "not_manager")
    assert refusal(await world.ask(CANCEL_REMINDER, STRANGER, cancel(gifts))) == (FAILED, "not_member")
    assert refusal(await world.ask(CANCEL_REMINDER, ADMIN, cancel(theirs, GIFTS))) == (FAILED, "reminder_gone")
    assert refusal(await world.ask(CANCEL_REMINDER, ADMIN, cancel(theirs))) == (FAILED, "channel_gone")
    assert refusal(await world.ask(CANCEL_REMINDER, ADMIN, {"reminderId": None, "channelId": GIFTS})) == (
        FAILED, "reminder_gone",
    )
    assert [row.is_active for row in world.reminders()] == [True, True, True, True]

    # Who may write there cancels it, whether or not they may ping; so does an admin, and
    # an owner who is not in the server.
    done = await world.ask(CANCEL_REMINDER, STEWARD, cancel(quiet))
    result = ReminderCancelled.model_validate(done.result)
    assert (done.status, result.cancelled, result.reminder_id, result.channel_id) == (DONE, True, str(quiet.id), str(QUIET))
    assert (await world.ask(CANCEL_REMINDER, ADMIN, cancel(locked))).status == DONE
    assert (await world.ask(CANCEL_REMINDER, OPERATOR, cancel(gifts))).status == DONE
    assert [row.is_active for row in world.reminders()] == [False, False, False, True]

    # Cancelled a moment ago by someone else.
    assert refusal(await world.ask(CANCEL_REMINDER, ADMIN, cancel(gifts))) == (FAILED, "reminder_gone")


# --- alliance import --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_kingdoms_alliances_are_listed_for_the_page_to_choose_from(world):
    done = await world.ask(LIST_ALLIANCES, ADMIN, {"kingdom": KINGDOM})

    result = AllianceList.model_validate(done.result)
    assert result.kingdom == KINGDOM
    assert [(row.aid, row.tag, row.name, row.power, row.rank, row.member_count) for row in result.alliances][:2] == [
        ("83900009", "FKN", "Frost Knights", 900, 1, 4), ("83900010", "SUN", "Sunfire", 500, 2, 80),
    ]
    # A bare number would be nothing to choose by: that one is asked for by its ID.
    assert "83900155" not in [row.aid for row in result.alliances]
    # One line per alliance, as Discord's autocomplete shows it.
    assert result.alliances[0].label == "[FKN] Frost Knights - 4 members"

    for kingdom in (0, -5, "830", None, True):
        assert refusal(await world.ask(LIST_ALLIANCES, ADMIN, {"kingdom": kingdom})) == (FAILED, "invalid_kingdom")

    # A kingdom the data service knows no alliances of is an empty list, not a failure.
    empty = AllianceList.model_validate((await world.ask(LIST_ALLIANCES, ADMIN, {"kingdom": 831})).result)
    assert empty.alliances == []

    world.gift._kingshot_data_service = None
    assert refusal(await world.ask(LIST_ALLIANCES, ADMIN, {"kingdom": KINGDOM})) == (FAILED, "not_configured")


@pytest.mark.asyncio
async def test_an_alliance_is_imported_onto_the_servers_list_with_the_result_per_account(world):
    # One member is on this server's list and switched off, one on another server's.
    with Session(world.db.engine) as session, session.begin():
        session.add_all([User(id=MEMBER, username="member"), User(id=STRANGER, username="stranger")])
        session.add(RegisteredPlayer(player_id="1002", player_uid="2", player_name="Gov 2", enabled=False,
                                     added_by_user_id=MEMBER, added_in_guild_id=GUILD))
        session.add(RegisteredPlayer(player_id="1003", player_uid="3", player_name="Gov 3", enabled=True,
                                     added_by_user_id=STRANGER, added_in_guild_id=OTHER_GUILD))
    reports = []
    report = world.queue.report

    async def watch(job_id, progress):
        reports.append(JobProgress.model_validate(progress))
        await report(job_id, progress)
        assert (await world.queue.get(job_id)).progress == progress and (await world.queue.get(job_id)).status == RUNNING

    world.queue.report = watch

    done = await world.ask(IMPORT_ALLIANCE, ADMIN, {"kingdom": KINGDOM, "alliance": "FKN"})

    assert done.status == DONE
    result = AllianceImportResult.model_validate(done.result)
    assert result.alliance.model_dump() == {"aid": "83900009", "tag": "FKN", "name": "Frost Knights", "kingdom": KINGDOM}
    assert [(player.player_id, player.name) for player in result.added] == [("1001", "One")]
    assert (result.already_here, result.reenabled, result.already_elsewhere) == (["1002"], ["1002"], ["1003"])
    # Members without a Governor ID are a number: nothing else is known of them.
    assert (result.unlinked, result.skipped, result.over_server_limit, result.server_limit) == (2, [], [], None)
    assert world.listed() == {
        "1001": (ADMIN, GUILD, True), "1002": (MEMBER, GUILD, True), "1003": (STRANGER, OTHER_GUILD, True),
    }
    # Nothing of the other server is in what the page gets.
    assert str(OTHER_GUILD) not in str(done.result) and "Three" not in str(done.result)
    # The page could follow it: the roster, how many Governor IDs are there, the saving.
    assert [step.step for step in reports][0] == "roster" and reports[-1].step == "saving"
    assert [(step.done, step.total) for step in reports if step.step == "ids"] == [(3, 5)]
    # Both accounts keep the uid they were stored with.
    with Session(world.db.engine) as session:
        assert dict(session.execute(select(RegisteredPlayer.player_id, RegisteredPlayer.player_uid)).all()) == {
            "1001": None, "1002": "2", "1003": "3",
        }
    # The manager's row was written before the accounts pointed at it.
    with Session(world.db.engine) as session:
        assert session.get(User, ADMIN).username == f"user{ADMIN}"


@pytest.mark.asyncio
async def test_the_servers_limit_holds_for_an_import(world):
    limited = World(server_limit=2)

    done = await limited.ask(IMPORT_ALLIANCE, ADMIN, {"kingdom": KINGDOM, "alliance": "83900009"})

    result = AllianceImportResult.model_validate(done.result)
    assert ([player.player_id for player in result.added], result.over_server_limit, result.server_limit) == (
        ["1001", "1002"], ["1003"], 2,
    )
    assert set(limited.listed()) == {"1001", "1002"}


@pytest.mark.asyncio
async def test_an_import_is_refused_for_the_same_reasons_as_the_discord_command(world):
    async def ask(alliance, kingdom=KINGDOM):
        return refusal(await world.ask(IMPORT_ALLIANCE, ADMIN, {"kingdom": kingdom, "alliance": alliance}))

    assert await ask("ZZZ") == (FAILED, "invalid_alliance")
    assert await ask("") == (FAILED, "invalid_alliance")
    assert await ask("BAD") == (FAILED, "invalid_alliance_id")
    assert await ask("loading:830") == (FAILED, "loading")
    assert await ask("FKN", kingdom=0) == (FAILED, "invalid_kingdom")
    assert await ask("FKN", kingdom=831) == (FAILED, "none_found")

    world.game.failing = True
    assert await ask("FKN") == (FAILED, "fetch_failed")
    world.game.failing = False
    world.game.changed = {"id": 83900010}
    assert await ask("FKN") == (FAILED, "wrong_alliance")
    world.game.changed = {"members": [], "updated_at": "0001-01-01T00:00:00Z"}
    assert await ask("FKN") == (FAILED, "no_members")
    assert world.listed() == {}

    # A failed job tells the page in a sentence, never in the data service's own words.
    world.game.failing = True
    failed = await world.ask(IMPORT_ALLIANCE, ADMIN, {"kingdom": KINGDOM, "alliance": "FKN"})
    assert failed.message == "The alliance's members could not be loaded. Try again in a minute."


@pytest.mark.asyncio
async def test_progress_that_cannot_be_written_does_not_stop_an_import(world):
    world.queue.report = AsyncMock(side_effect=ConnectionError("database is away"))

    done = await world.ask(IMPORT_ALLIANCE, ADMIN, {"kingdom": KINGDOM, "alliance": "FKN"})

    assert done.status == DONE and len(done.result["added"]) == 3


# --- running a code again ---------------------------------------------------------------


def account(world, player_id, guild_id=GUILD, owner=MEMBER):
    with Session(world.db.engine) as session, session.begin():
        if session.get(User, owner) is None:
            session.add(User(id=owner, username=f"user{owner}"))
        session.add(RegisteredPlayer(player_id=player_id, player_name=f"Gov {player_id}", enabled=True,
                                     added_by_user_id=owner, added_in_guild_id=guild_id))


@pytest.mark.asyncio
async def test_a_manager_runs_a_code_again_for_the_servers_accounts_once_an_hour(world):
    await world.settings.update_for_guild(GUILD, gift_code_channel_id=GIFTS)
    account(world, "2001")
    account(world, "2002")
    account(world, "3001", guild_id=OTHER_GUILD, owner=STRANGER)
    add_code(world.db, 1, "WINTER", status="completed")

    done = await world.ask(RERUN_CODE, ADMIN, {"code": " WINTER "})

    result = RerunResult.model_validate(done.result)
    # Counted for this server only; the summary goes to its gift-code channel.
    assert (result.status, result.missing, result.total) == ("queued", 2, 2)
    assert (result.summary_channel_id, result.next_rerun_at, result.minutes) == (str(GIFTS), None, 1)
    with Session(world.db.engine) as session:
        assert session.get(GiftCode, 1).auto_redeem_status == "pending"
    assert world.reruns() == [("WINTER", GUILD)]

    # While it runs nobody starts it again; for an hour after, this server's managers wait.
    running = RerunResult.model_validate((await world.ask(RERUN_CODE, ADMIN, {"code": "WINTER"})).result)
    assert running.status == "running"
    await world.gift._gift_code_service.mark_gift_code_completed(1)
    soon = RerunResult.model_validate((await world.ask(RERUN_CODE, ADMIN, {"code": "WINTER"})).result)
    assert (soon.status, soon.missing, soon.total) == ("too_soon", 2, 2)
    wait = (soon.next_rerun_at - datetime.now(UTC)).total_seconds()
    assert 3500 < wait <= 3600 and soon.summary_channel_id == str(GIFTS)

    # The hour is this server's: another server runs the code for its own accounts at
    # once, and then has an hour of its own.
    theirs = RerunResult.model_validate((await world.ask(RERUN_CODE, STRANGER, {"code": "WINTER"}, guild_id=OTHER_GUILD)).result)
    assert (theirs.status, theirs.missing, theirs.total, theirs.next_rerun_at) == ("queued", 1, 1, None)
    assert world.reruns() == [("WINTER", GUILD), ("WINTER", OTHER_GUILD)]
    await world.gift._gift_code_service.mark_gift_code_completed(1)
    again = RerunResult.model_validate((await world.ask(RERUN_CODE, STRANGER, {"code": "WINTER"}, guild_id=OTHER_GUILD)).result)
    assert again.status == "too_soon"

    # An owner is not limited, their run covers every server's accounts, and it uses up
    # no server's hour.
    owner = RerunResult.model_validate((await world.ask(RERUN_CODE, OPERATOR, {"code": "WINTER"})).result)
    assert (owner.status, owner.missing, owner.total) == ("queued", 3, 3)
    assert world.reruns() == [("WINTER", GUILD), ("WINTER", OTHER_GUILD)]


@pytest.mark.asyncio
async def test_a_re_run_that_is_not_needed_or_not_possible_says_so(world):
    add_code(world.db, 1, "WINTER", status="completed")

    # No account of the server is without the code (it has none at all).
    nothing = RerunResult.model_validate((await world.ask(RERUN_CODE, ADMIN, {"code": "WINTER"})).result)
    assert (nothing.status, nothing.missing, nothing.total, nothing.minutes) == ("not_needed", 0, 0, None)

    # Handing the bot a new code stays in Discord.
    for code in ("SUMMER", "", "not a code!", None):
        assert refusal(await world.ask(RERUN_CODE, ADMIN, {"code": code})) == (FAILED, "unknown_code")

    account(world, "2001")
    world.gift._closing = True
    closing = RerunResult.model_validate((await world.ask(RERUN_CODE, ADMIN, {"code": "WINTER"})).result)
    assert closing.status == "unavailable"
    assert world.reruns() == []


# --- a bot that does not finish ---------------------------------------------------------


def test_each_kind_has_its_own_time_to_finish_within_the_queues_limit(world):
    assert {kind: timeout for kind, (_, timeout) in world.runner._kinds.items()} == {
        "players.add": 600, "players.add_public": 600,
        UPDATE_SETTINGS: 90, SAVE_REMINDER: 30, CANCEL_REMINDER: 30, LIST_ALLIANCES: 90, IMPORT_ALLIANCE: 600,
        RERUN_CODE: 60,
    }
    # The worker's kinds: those that reach the gift-code runs it holds.
    worker = SiteJobRunner(world.queue, consumer=WORKER)
    WorkerGiftJobs(world.gift).register(worker)
    assert {kind: timeout for kind, (_, timeout) in worker._kinds.items()} == {
        CATCH_UP_CODES: 60, CHECK_CODE: 120, GIFT_RERUN: 60,
    }
    # Each process is given exactly the kinds it takes.
    assert {consumer_of(kind) for kind in world.runner.kinds} == {world.runner.consumer} == {"bot"}
    assert {consumer_of(kind) for kind in worker.kinds} == {WORKER}


def test_every_kind_but_those_any_visitor_may_ask_for_is_read_by_managers_only(world):
    # A new manager kind left out of this set would be readable after a demotion (api/routes/servers.py).
    # The kinds of handlers/game_site_jobs.py are checked in tests/test_game_site_jobs.py.
    assert MANAGER_KINDS - {SAVE_CALENDAR_PINGS} == set(world.runner.kinds) - {ADD_PLAYERS, ADD_PUBLIC_PLAYERS, CATCH_UP_CODES}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [kind for kind, _ in MANAGER_JOBS])
async def test_a_job_that_takes_too_long_is_stopped_and_the_page_is_told(world, kind):
    add_code(world.db, 1, "WINTER", status="completed")
    account(world, "2001")

    async def hang(*args, **kwargs):
        await asyncio.sleep(30)

    # What each kind waits for outside the bot: the event calendar, the database, the game's data service.
    world.calendar.verify_kingdom = hang
    world.scheduler.schedule_event = hang
    world.gift.look_up_alliances = hang
    world.gift.rerun_known_code = hang
    payload = dict(MANAGER_JOBS)[kind]
    if kind == UPDATE_SETTINGS:
        payload = {"changes": {"kingdom": KINGDOM, "ai_replies": True}}
    runner = SiteJobRunner(world.queue)
    runner.register(kind, world.runner._kinds[kind][0], timeout=0.05)
    job = await world.queue.enqueue(kind, user_id=ADMIN, guild_id=GUILD, payload=payload)

    await runner.run_once()
    await runner.wait()

    stopped = await world.queue.get(job.id)
    assert (stopped.status, stopped.error) == (FAILED, "timeout")
    assert stopped.message == "The bot did not finish this in time. Check the result and try again if needed."
    # Nothing was half done.
    stored = await world.stored()
    assert (stored.kingdom_id, stored.use_random_replies) == (None, False)
    assert world.reminders() == [] and world.listed() == {"2001": (MEMBER, GUILD, True)}
    assert world.reruns() == []
