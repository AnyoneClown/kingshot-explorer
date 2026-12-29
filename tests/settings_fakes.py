"""A server, its settings and a manager's presses, for the tests of ``/settings`` and the setup."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from discord import app_commands

from services.guild_configuration_service import EDITABLE_GUILD_SETTINGS, GuildSettings

GUILD, MANAGER, MEMBER = 999, 111, 222
GAME_CODES, EVENTS, KVK, NEWS, BOT = 444, 555, 888, 777, 666


class FakeSettings:
    """``GuildConfigurationService`` over one server's settings, in memory."""

    def __init__(self, **values):
        self.now = GuildSettings(guild_id=GUILD, **values)
        self.updates = []

    async def get_or_create_for_guild(self, guild_id):
        assert guild_id == GUILD
        return self.now

    get_settings = get_or_create_for_guild

    async def update_for_guild(self, guild_id, **changes):
        assert guild_id == GUILD and set(changes) <= EDITABLE_GUILD_SETTINGS
        self.updates.append(changes)
        self.now = GuildSettings(**{**vars(self.now), **changes})
        return self.now

    async def set_use_random_replies_for_guild(self, guild_id, use_random_replies):
        return await self.update_for_guild(guild_id, use_random_replies=use_random_replies)


class FakeCalendar:
    """The calendar handler: knows kingdoms, posts the calendar and opens the event pings."""

    def __init__(self, verify_error=None, post_result=None, pings=None):
        self.verify_error = verify_error
        self.post_result = post_result or (True, f"Posted today's calendar in <#{EVENTS}>.")
        self.verified, self.posted = [], []
        self.ping_service = SimpleNamespace(get=AsyncMock(return_value=pings))
        self.open_pings = AsyncMock()

    async def verify_kingdom(self, kingdom):
        self.verified.append(kingdom)
        if self.verify_error is not None:
            raise self.verify_error

    async def post_now(self, guild_id):
        self.posted.append(guild_id)
        return self.post_result


def synced(name, command_id, *subcommands):
    """A command as Discord returns it from the sync; with ``subcommands`` it is a group."""
    options = [{"type": 1, "name": subcommand, "description": "-"} for subcommand in subcommands]
    data = {
        "id": str(command_id), "application_id": "1", "name": name, "description": "-", "type": 1, "version": "1",
        "options": options,
    }
    return app_commands.AppCommand(data=data, state=SimpleNamespace())


ALLIANCES = [
    {"aid": "83900004", "abbr": "KOR", "name": "Serendipity", "member_count": 92},
    {"aid": "83900001", "abbr": "AAO", "name": "Against_All_Odds", "member_count": None},
    {"aid": "broken", "abbr": "BAD", "name": "No Id", "member_count": 1},
]


class FakeGift:
    """The gift-code handler: posts its panel, remembers it, and lists a kingdom's alliances."""

    def __init__(self, service=None, *, error=None, pinned=True, alliances=ALLIANCES, list_error=None):
        self.service, self.error, self.pinned = service, error, pinned
        self.alliances, self.list_error = alliances, list_error
        self.posted, self.asked = [], []

    async def post_panel(self, channel):
        if self.error is not None:
            raise self.error
        self.posted.append(channel.id)
        channel.messages.add(9000)
        await self.service.update_for_guild(GUILD, gift_panel_channel_id=channel.id, gift_panel_message_id=9000)
        return self.pinned

    async def look_up_alliances(self, kingdom):
        self.asked.append(kingdom)
        if self.list_error is not None:
            raise self.list_error
        return SimpleNamespace(alliances=list(self.alliances))


def http_error(kind=discord.Forbidden, status=403):
    return kind(SimpleNamespace(status=status, reason="refused"), "refused")


class FakeChannel:
    def __init__(self, channel_id, guild, permissions, kind=discord.ChannelType.text, name=None):
        self.id, self.guild, self.type = channel_id, guild, kind
        self.name, self.mention = name or f"channel-{channel_id}", f"<#{channel_id}>"
        self._permissions = permissions
        # Ids of the messages in it, and what is pinned.
        self.messages, self.pinned = set(), []
        self.send = AsyncMock()

    def permissions_for(self, member):
        return self._permissions

    async def fetch_message(self, message_id):
        if message_id not in self.messages:
            raise http_error(discord.NotFound, 404)
        return SimpleNamespace(id=message_id)

    def get_partial_message(self, message_id):
        async def delete():
            self.messages.discard(message_id)

        return SimpleNamespace(delete=delete)

    async def pins(self):
        for message in self.pinned:
            yield message


READ_ONLY = discord.Permissions(view_channel=True)


def fake_guild(*channel_ids, closed=(), roles=(5,), kinds=None, permissions=None):
    """A server with these text channels; the bot may only read the ``closed`` ones."""
    guild = SimpleNamespace(
        id=GUILD, name="Kings", me=SimpleNamespace(id=1), system_channel=None,
        get_role=lambda role_id: object() if role_id in roles else None, roles=[],
    )
    guild.channels = [
        FakeChannel(
            channel_id,
            guild,
            (permissions or {}).get(channel_id, READ_ONLY if channel_id in closed else discord.Permissions.all()),
            (kinds or {}).get(channel_id, discord.ChannelType.text),
        )
        for channel_id in channel_ids
    ]
    guild.text_channels = guild.channels
    guild.get_channel = {channel.id: channel for channel in guild.channels}.get
    return guild


class Press:
    """An interaction: what was answered to it, in order."""

    def __init__(self, guild=None, user_id=MANAGER, *, manager=True, locale="en-US"):
        self.guild, self.guild_id, self.locale = guild, GUILD, locale
        self.user = SimpleNamespace(
            id=user_id, roles=[], guild_permissions=SimpleNamespace(administrator=False, manage_guild=manager)
        )
        self.message = SimpleNamespace(edit=AsyncMock())
        self.modal = None
        # ("defer" | "send" | "edit" | "followup" | "delete", keyword arguments)
        self.answers = []
        self.response = SimpleNamespace(
            defer=self._answer("defer"), send_message=self._answer("send"), edit_message=self._answer("edit"),
            send_modal=self._open, is_done=lambda: bool(self.answers) or self.modal is not None,
        )
        self.followup = SimpleNamespace(send=self._answer("followup"))
        self.edit_original_response = self._answer("edit")
        self.delete_original_response = self._answer("delete")

    def _answer(self, kind):
        async def answer(content=None, **kwargs):
            if kind in ("defer", "send") and self.response.is_done():
                raise AssertionError("Discord takes one response to an interaction")
            if content is not None:
                kwargs["content"] = content
            self.answers.append((kind, kwargs))
            return PanelMessage()

        return answer

    async def _open(self, modal):
        assert not self.response.is_done()
        self.modal = modal

    async def original_response(self):
        return PanelMessage()

    def kinds(self):
        return [kind for kind, _ in self.answers]

    def last(self, kind):
        return next(kwargs for sent, kwargs in reversed(self.answers) if sent == kind)


class PanelMessage:
    """The message of a panel, as far as redrawing it goes."""

    def __init__(self):
        self.edits = []

    async def edit(self, **kwargs):
        self.edits.append(kwargs)
        return self
