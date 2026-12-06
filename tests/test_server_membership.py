"""Who is in a server and who manages it: the rule, and what the bot writes down for the site."""

import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from db.models import DiscordChannel, DiscordGuild, DiscordMember, DiscordRole, GuildConfiguration
from handlers.permissions import AccessPolicy
from services.discord_directory_service import DiscordDirectoryService
from services.guild_configuration_service import GuildConfigurationService
from services.server_roles import is_server_manager, may_manage_account
from tests.sqlite_helpers import SqliteDb

GUILD, OTHER_GUILD = 10, 20
ADMIN, MOD, PLAIN, NEWCOMER, BOT, OPERATOR = 1, 2, 3, 4, 99, 900
MOD_ROLE, OTHER_ROLE = 501, 502


def role(role_id, server, name="role", position=1):
    return SimpleNamespace(
        id=role_id, guild=server, name=name, position=position, color=SimpleNamespace(value=0xFF0000),
        mentionable=True, managed=False,
    )


def member(user_id, server, *, roles=(), administrator=False, manage_guild=False, bot=False):
    return SimpleNamespace(
        id=user_id, guild=server, bot=bot, roles=list(roles),
        guild_permissions=SimpleNamespace(administrator=administrator, manage_guild=manage_guild),
    )


def server_with_people(guild_id=GUILD, *, chunked=True):
    server = SimpleNamespace(id=guild_id, name=f"Server {guild_id}", icon=None, member_count=5, channels=[], chunked=chunked)
    everyone = role(guild_id, server, "@everyone", 0)
    moderators, other = role(MOD_ROLE, server, "Moderators", 2), role(OTHER_ROLE, server, "Fans", 1)
    server.roles = [everyone, other, moderators]
    server.members = [
        member(ADMIN, server, roles=[everyone], administrator=True),
        member(MOD, server, roles=[everyone, moderators]),
        member(PLAIN, server, roles=[everyone, other]),
        member(BOT, server, roles=[everyone], administrator=True, bot=True),
    ]
    return server


def database() -> SqliteDb:
    db = SqliteDb()
    DiscordChannel.__table__.create(db.engine)
    GuildConfiguration.__table__.create(db.engine)
    return db


async def managers(db, guild_id=GUILD) -> dict[int, bool]:
    async with db.session() as session:
        rows = await session.execute(select(DiscordMember).where(DiscordMember.guild_id == guild_id))
        return {row.user_id: row.is_manager for row in rows.scalars()}


async def choose_manager_role(db, role_id, guild_id=GUILD):
    async with db.session() as session:
        found = (
            await session.execute(select(GuildConfiguration).where(GuildConfiguration.guild_id == guild_id))
        ).scalar_one_or_none()
        if found is None:
            session.add(GuildConfiguration(guild_id=guild_id, manager_role_id=role_id))
        else:
            found.manager_role_id = role_id


# --- the rule ---------------------------------------------------------------------------


def test_a_manager_has_a_discord_permission_or_the_chosen_role():
    server = server_with_people()
    admin, mod, plain, _ = server.members
    steward = member(5, server, manage_guild=True)

    assert is_server_manager(admin, None) and is_server_manager(steward, None)
    assert not is_server_manager(mod, None) and is_server_manager(mod, MOD_ROLE)
    assert not is_server_manager(plain, MOD_ROLE) and not is_server_manager(plain, None)
    assert not is_server_manager(None, MOD_ROLE)
    # A test double that answers anything truthy is not a permission.
    assert not is_server_manager(SimpleNamespace(guild_permissions=SimpleNamespace(administrator="yes"), roles=[]), None)


@pytest.mark.asyncio
async def test_the_bots_own_check_and_the_sites_table_use_the_same_rule():
    db = database()
    await choose_manager_role(db, MOD_ROLE)
    server = server_with_people()
    settings = GuildConfigurationService(db_manager=db)
    policy = AccessPolicy({OPERATOR}, guild_configuration_service=settings)

    await DiscordDirectoryService(db).sync_guild(server)

    written = await managers(db)
    for person in server.members:
        if person.bot:
            continue
        assert written[person.id] == await policy.is_guild_manager(person, GUILD), person.id
    # An operator manages everywhere for the bot; on the site that is the owner role, not a row.
    assert await policy.is_guild_manager(member(OPERATOR, server), GUILD)


def test_who_may_change_an_account():
    account = SimpleNamespace(added_by_user_id=PLAIN, added_in_guild_id=GUILD)
    nowhere = SimpleNamespace(added_by_user_id=PLAIN, added_in_guild_id=None)

    assert may_manage_account(account, user_id=PLAIN)  # whoever added it
    assert not may_manage_account(account, user_id=NEWCOMER)  # another member of the server
    assert may_manage_account(account, user_id=MOD, managed_guild_id=GUILD)  # its server's manager
    assert not may_manage_account(account, user_id=MOD, managed_guild_id=OTHER_GUILD)  # another server's
    assert may_manage_account(account, user_id=OPERATOR, is_owner=True)
    # An account without a server: its owner and the bot's owners, no server's manager.
    assert may_manage_account(nowhere, user_id=PLAIN) and may_manage_account(nowhere, user_id=9, is_owner=True)
    assert not may_manage_account(nowhere, user_id=MOD, managed_guild_id=GUILD)
    assert not may_manage_account(nowhere, user_id=MOD, managed_guild_id=None)


# --- what the bot writes ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_full_pass_writes_members_without_bots_and_roles_without_everyone():
    db = database()
    await choose_manager_role(db, MOD_ROLE)

    await DiscordDirectoryService(db).sync_guild(server_with_people())

    assert await managers(db) == {ADMIN: True, MOD: True, PLAIN: False}
    async with db.session() as session:
        roles = list((await session.execute(select(DiscordRole).order_by(DiscordRole.position))).scalars())
    assert [(row.role_id, row.name, row.position, row.color, row.mentionable, row.managed) for row in roles] == [
        (OTHER_ROLE, "Fans", 1, 0xFF0000, True, False),
        (MOD_ROLE, "Moderators", 2, 0xFF0000, True, False),
    ]


@pytest.mark.asyncio
async def test_members_joining_leaving_and_changing_roles_are_followed():
    db = database()
    await choose_manager_role(db, MOD_ROLE)
    directory = DiscordDirectoryService(db)
    server = server_with_people()
    await directory.sync_guild(server)
    moderators = server.roles[2]

    await directory.save_member(member(NEWCOMER, server))
    assert (await managers(db))[NEWCOMER] is False
    # Given the manager role, then losing it.
    await directory.save_member(member(NEWCOMER, server, roles=[moderators]))
    assert (await managers(db))[NEWCOMER] is True
    await directory.save_member(member(NEWCOMER, server))
    assert (await managers(db))[NEWCOMER] is False
    await directory.drop_member(GUILD, NEWCOMER)
    assert NEWCOMER not in await managers(db)
    # A bot that joins is not a member for the site.
    await directory.save_member(member(77, server, bot=True, administrator=True))
    assert 77 not in await managers(db)
    # Someone who left between two full passes is gone after the next one.
    server.members = [person for person in server.members if person.id != PLAIN]
    await directory.sync_guild(server)
    assert await managers(db) == {ADMIN: True, MOD: True}


@pytest.mark.asyncio
async def test_a_changed_manager_role_or_role_permission_recounts_everyone():
    db = database()
    directory = DiscordDirectoryService(db)
    server = server_with_people()
    await directory.sync_guild(server)
    assert await managers(db) == {ADMIN: True, MOD: False, PLAIN: False}

    # /settings picks the manager role: the service tells its listeners, the bot recounts.
    settings = GuildConfigurationService(db_manager=db)
    told = []

    async def recount(guild_id, changed):
        told.append((guild_id, changed))
        if "manager_role_id" in changed:
            await directory.sync_members(server)

    settings.add_listener(recount)
    await settings.update_for_guild(GUILD, manager_role_id=MOD_ROLE)
    assert told == [(GUILD, {"manager_role_id"})]
    assert await managers(db) == {ADMIN: True, MOD: True, PLAIN: False}

    # A role is given "Manage Server": its holders manage, whoever they are.
    server.members[2].guild_permissions.manage_guild = True
    await directory.sync_members(server)
    assert (await managers(db))[PLAIN] is True

    # A listener that fails does not undo the setting.
    async def broken(guild_id, changed):
        raise RuntimeError("no Discord")

    settings.add_listener(broken)
    saved = await settings.update_for_guild(GUILD, manager_role_id=None)
    assert saved.manager_role_id is None
    assert (await managers(db))[MOD] is False


@pytest.mark.asyncio
async def test_a_member_list_the_bot_has_not_fully_received_removes_nobody():
    db = database()
    directory = DiscordDirectoryService(db)
    await directory.sync_guild(server_with_people())

    partial = server_with_people(chunked=False)
    partial.members = partial.members[:1]
    await directory.sync_guild(partial)

    assert set(await managers(db)) == {ADMIN, MOD, PLAIN}


@pytest.mark.asyncio
async def test_a_server_the_bot_left_loses_its_members_roles_and_channels():
    db = database()
    directory = DiscordDirectoryService(db)
    await directory.sync_guild(server_with_people(GUILD))
    await directory.sync_guild(server_with_people(OTHER_GUILD))

    await directory.mark_left(GUILD)

    assert await managers(db, GUILD) == {} and set(await managers(db, OTHER_GUILD)) == {ADMIN, MOD, PLAIN}
    async with db.session() as session:
        assert {row.guild_id for row in (await session.execute(select(DiscordRole))).scalars()} == {OTHER_GUILD}
        left = (await session.execute(select(DiscordGuild).where(DiscordGuild.guild_id == GUILD))).scalar_one()
    assert left.bot_present is False

    # The same when the bot notices on a full pass that it is no longer in a server.
    await directory.sync_guild(server_with_people(GUILD))
    await directory.sync_all([server_with_people(OTHER_GUILD)], lambda user_id: None)
    assert await managers(db, GUILD) == {} and set(await managers(db, OTHER_GUILD)) == {ADMIN, MOD, PLAIN}
    async with db.session() as session:
        present = {row.guild_id: row.bot_present for row in (await session.execute(select(DiscordGuild))).scalars()}
    assert present == {GUILD: False, OTHER_GUILD: True}


@pytest.mark.asyncio
async def test_a_pass_that_sees_no_server_at_all_forgets_nobody(caplog):
    # A pass during a reconnect: the bot's list of servers is empty for a moment.
    db = database()
    directory = DiscordDirectoryService(db)
    server = server_with_people(GUILD)
    server.channels.append(
        SimpleNamespace(id=1, name="general", type=SimpleNamespace(name="text"), position=1, category_id=None, guild=server)
    )
    await directory.sync_guild(server)

    await directory.sync_all([], lambda user_id: None)

    assert set(await managers(db, GUILD)) == {ADMIN, MOD, PLAIN}
    async with db.session() as session:
        roles = {row.role_id for row in (await session.execute(select(DiscordRole))).scalars()}
        channels = {row.channel_id for row in (await session.execute(select(DiscordChannel))).scalars()}
        kept = (await session.execute(select(DiscordGuild))).scalar_one()
    assert roles == {MOD_ROLE, OTHER_ROLE} and channels == {1} and kept.bot_present is True
    assert "reports no servers" in caplog.text


@pytest.mark.asyncio
async def test_members_with_manage_server_itself_are_told_apart_from_holders_of_the_manager_role():
    # Only the former may choose which role manages the bot (``/settings`` and the site).
    db = database()
    await choose_manager_role(db, MOD_ROLE)
    server = server_with_people()
    server.members.append(member(5, server, manage_guild=True))

    await DiscordDirectoryService(db).sync_guild(server)

    async with db.session() as session:
        rows = (await session.execute(select(DiscordMember).where(DiscordMember.guild_id == GUILD))).scalars()
        found = {row.user_id: (row.is_manager, row.manages_server) for row in rows}
    assert found == {ADMIN: (True, True), MOD: (True, False), PLAIN: (False, False), 5: (True, True)}


@pytest.mark.asyncio
async def test_channels_record_whether_the_bot_may_post():
    db = database()
    server = server_with_people()
    for channel_id, name, kind in ((1, "general", "text"), (2, "locked", "text"), (3, "Info", "category")):
        server.channels.append(
            SimpleNamespace(id=channel_id, name=name, type=SimpleNamespace(name=kind), position=channel_id,
                            category_id=None, guild=server)
        )
    directory = DiscordDirectoryService(db, can_post=lambda channel: channel.name != "locked")

    await directory.sync_guild(server)

    async with db.session() as session:
        rows = (await session.execute(select(DiscordChannel).order_by(DiscordChannel.channel_id))).scalars()
        assert [(row.name, row.bot_can_post) for row in rows] == [("general", True), ("locked", False), ("Info", None)]
    # Without the check (tests, tools) nothing is claimed either way.
    await DiscordDirectoryService(db).save_channel(server.channels[0])
    async with db.session() as session:
        assert (await session.execute(select(DiscordChannel.bot_can_post).where(DiscordChannel.channel_id == 1))).scalar_one() is None


# --- rows that must not outlive what they stand for ---------------------------------------


def live(server):
    """The server as the bot's cache has it: it can be asked who is in it now."""
    server.get_member = lambda user_id: next((person for person in server.members if person.id == user_id), None)
    return server


class SlowDb(SqliteDb):
    """A database whose next write waits until the test lets it through."""

    def __init__(self):
        super().__init__()
        self.gate = None

    async def run_in_transaction(self, operation, **options):
        gate, self.gate = self.gate, None
        if gate is not None:
            await gate.wait()
        return await super().run_in_transaction(operation, **options)


class FailingDb(SqliteDb):
    """A database whose next ``failures`` writes are lost."""

    def __init__(self, failures=0):
        super().__init__()
        self.failures = failures

    async def run_in_transaction(self, operation, **options):
        if self.failures:
            self.failures -= 1
            raise ConnectionError("the database is away")
        return await super().run_in_transaction(operation, **options)


def with_tables(db):
    DiscordChannel.__table__.create(db.engine)
    GuildConfiguration.__table__.create(db.engine)
    return db


@pytest.mark.asyncio
async def test_a_kick_right_after_a_join_is_written_after_the_join():
    # Discord's events are handled as separate tasks: the delete must not be committed
    # before the insert it follows, or the row stays and with it the access to the site.
    db = with_tables(SlowDb())
    server = live(server_with_people())
    directory = DiscordDirectoryService(db, find_guild={GUILD: server}.get)
    await directory.sync_guild(server)

    newcomer = member(NEWCOMER, server)
    server.members.append(newcomer)
    db.gate = gate = asyncio.Event()
    joined = asyncio.create_task(directory.save_member(newcomer))
    await asyncio.sleep(0)
    server.members.remove(newcomer)
    kicked = asyncio.create_task(directory.drop_member(GUILD, NEWCOMER))
    for _ in range(5):
        await asyncio.sleep(0)
    assert not kicked.done()  # it waits its turn behind the join
    gate.set()
    await asyncio.gather(joined, kicked)

    assert set(await managers(db)) == {ADMIN, MOD, PLAIN}


@pytest.mark.asyncio
async def test_what_is_written_is_what_the_server_has_now_not_what_the_event_carried():
    db = database()
    await choose_manager_role(db, MOD_ROLE)
    server = live(server_with_people())
    guilds = {GUILD: server}
    directory = DiscordDirectoryService(db, find_guild=guilds.get)
    await directory.sync_guild(server)
    moderators = server.roles[2]

    # A join that is handled late: the member has left again.
    await directory.save_member(member(NEWCOMER, server))
    assert NEWCOMER not in await managers(db)
    # A role change that is handled late: the role has been taken away again.
    await directory.save_member(member(PLAIN, server, roles=[moderators]))
    assert (await managers(db))[PLAIN] is False
    # A leave that is handled late: the member is back.
    await directory.drop_member(GUILD, PLAIN)
    assert PLAIN in await managers(db)

    # Nothing of a server the bot has left is written, whatever event still arrives for it.
    del guilds[GUILD]
    await directory.mark_left(GUILD)
    server.members.append(member(NEWCOMER, server))
    await directory.save_member(server.members[-1])
    await directory.sync_members(server)
    await directory.save_role(moderators)
    assert await directory.sync_guild(server) is False
    assert await managers(db) == {}
    async with db.session() as session:
        assert list((await session.execute(select(DiscordRole))).scalars()) == []
        assert (await session.execute(select(DiscordGuild.bot_present))).scalar_one() is False

    # And a leave that is handled after the bot came back drops nothing.
    guilds[GUILD] = server
    await directory.sync_guild(server)
    await directory.mark_left(GUILD)
    assert set(await managers(db)) == {ADMIN, MOD, PLAIN, NEWCOMER}


@pytest.mark.asyncio
async def test_a_write_that_failed_is_made_good_shortly_not_at_the_next_full_pass(caplog):
    db = with_tables(FailingDb())
    server = live(server_with_people())
    guilds = {GUILD: server}
    directory = DiscordDirectoryService(db, find_guild=guilds.get, retry_delays=(0, 0))
    await directory.sync_guild(server)

    # A member is kicked while the database is away: the delete is lost.
    server.members = [person for person in server.members if person.id != PLAIN]
    db.failures = 1
    with pytest.raises(ConnectionError):
        await directory.drop_member(GUILD, PLAIN)
    assert PLAIN in await managers(db)
    await directory._repair_task
    assert set(await managers(db)) == {ADMIN, MOD}

    # The first new try fails as well; the second saves the server.
    server.members.append(member(NEWCOMER, server))
    db.failures = 2
    with pytest.raises(ConnectionError):
        await directory.save_member(server.members[-1])
    await directory._repair_task
    assert set(await managers(db)) == {ADMIN, MOD, NEWCOMER}

    # The bot is removed while the database is away: the server is forgotten once it is back.
    del guilds[GUILD]
    db.failures = 1
    with pytest.raises(ConnectionError):
        await directory.mark_left(GUILD)
    await directory._repair_task
    assert await managers(db) == {}

    # When every try fails it is said in the log, and the full pass is what is left.
    guilds[GUILD] = server
    db.failures = 3
    with pytest.raises(ConnectionError):
        await directory.sync_guild(server)
    await directory._repair_task
    assert "not saved for the web site after 2 tries" in caplog.text
    assert db.failures == 0 and await managers(db) == {}


@pytest.mark.asyncio
async def test_closing_stops_the_new_tries():
    db = with_tables(FailingDb(failures=1))
    server = live(server_with_people())
    directory = DiscordDirectoryService(db, find_guild={GUILD: server}.get, retry_delays=(60,))
    with pytest.raises(ConnectionError):
        await directory.sync_guild(server)
    waiting = directory._repair_task

    await directory.close()

    assert waiting.cancelled() and await managers(db) == {}


@pytest.mark.asyncio
async def test_a_full_pass_does_not_write_back_a_server_the_bot_left_while_it_ran():
    db = database()
    here, leaving, joining = (live(server_with_people(guild_id)) for guild_id in (GUILD, OTHER_GUILD, 30))
    guilds = {GUILD: here, OTHER_GUILD: leaving}
    directory = DiscordDirectoryService(db, find_guild=guilds.get)
    for server in (here, leaving):
        await directory.sync_guild(server)

    # The pass works from the list of servers as it was when it began. Meanwhile the bot
    # is removed from one server (the leave is handled) and added to another.
    snapshot = list(guilds.values())
    del guilds[OTHER_GUILD]
    await directory.mark_left(OTHER_GUILD)
    guilds[30] = joining
    await directory.sync_guild(joining)

    await directory.sync_all(snapshot, lambda user_id: None)

    assert await managers(db, OTHER_GUILD) == {}
    assert set(await managers(db, GUILD)) == set(await managers(db, 30)) == {ADMIN, MOD, PLAIN}
    async with db.session() as session:
        present = {row.guild_id: row.bot_present for row in (await session.execute(select(DiscordGuild))).scalars()}
    assert present == {GUILD: True, OTHER_GUILD: False, 30: True}
