"""Chat tools that post what a slash command would: /player, /reminders, /calendar."""

import asyncio
import json
from datetime import datetime, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
import pytest

from handlers.chat_actions import (
    make_calendar_card_tool,
    make_create_reminder_tool,
    make_player_card_tool,
    register_chat_actions,
    reminder_local_time,
    reminder_saved,
    send_chat_posts,
)
from handlers.event_handler import EventHandler
from handlers.player_info_handler import PlayerCard
from handlers.translation_handler import TranslationHandler
from services.chat_tools import ChatOutbox, ChatPost, ChatToolRegistry, ToolContext, ToolError
from services.chatbot_service import ChatReply
from services.player_info_service import PlayerInfoUnavailableError
from tests.test_chat_reactions import BOT_USER, FakeTyping

NOW = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)
CAN_PING = discord.Permissions(view_channel=True, send_messages=True, mention_everyone=True)
NO_PING_RIGHTS = discord.Permissions(view_channel=True, send_messages=True, mention_everyone=False)


def member(user_id=10, *, manager=True):
    return SimpleNamespace(
        id=user_id,
        name="bob",
        display_name="Bob",
        discriminator="0",
        mention=f"<@{user_id}>",
        guild_permissions=SimpleNamespace(manage_guild=manager, administrator=False),
        roles=[],
    )


def chat_message(author=None, *, permissions=CAN_PING):
    author = author or member()
    channel = SimpleNamespace(id=789, permissions_for=lambda who: permissions)
    guild = SimpleNamespace(id=456, me=None, roles=[])
    return SimpleNamespace(id=1, author=author, channel=channel, guild=guild)


def context_for(message, outbox=None):
    return ToolContext(
        guild_id=456, channel_id=789, user_id=message.author.id, message=message, outbox=outbox or ChatOutbox()
    )


def run(tool, arguments, context):
    registry = ChatToolRegistry([tool])
    return json.loads(asyncio.run(registry.execute(tool.name, json.dumps(arguments), context)))


# ---------------------------------------------------------------- the reminder's time


@pytest.mark.parametrize(
    "arguments, expected",
    [
        # 15:00 UTC is 17:00 in Kyiv: 20:00 is still today, 09:00 is tomorrow.
        ({"time": "20:00"}, ("2026-12-06", "20:00")),
        ({"time": "9:00"}, ("2026-12-07", "09:00")),
        ({"time": "20:00", "date": "2026-12-24"}, ("2026-12-24", "20:00")),
        ({"in_minutes": 90}, ("2026-12-06", "18:30")),
    ],
)
def test_the_reminder_time_is_read_in_the_servers_timezone(arguments, expected):
    assert reminder_local_time(arguments, "Europe/Kyiv", NOW) == expected


@pytest.mark.parametrize(
    "arguments", [{}, {"time": "25:00"}, {"time": "evening"}, {"in_minutes": 0}, {"time": "20:00", "date": "24.12"}]
)
def test_an_unreadable_reminder_time_is_refused(arguments):
    with pytest.raises(ToolError):
        reminder_local_time(arguments, "UTC", NOW)


# ---------------------------------------------------------------- create_reminder


def reminder_tool(service=None, *, time_zone="Europe/Kyiv"):
    settings = SimpleNamespace(get_settings=AsyncMock(return_value=SimpleNamespace(time_zone=time_zone)))
    handler = EventHandler(
        service or SimpleNamespace(schedule_event=AsyncMock(return_value=True)),
        Mock(),
        set(),
        guild_configuration_service=settings,
    )
    return make_create_reminder_tool(handler, now_provider=lambda: NOW), handler


def test_a_member_who_is_not_a_manager_gets_no_reminder():
    tool, _ = reminder_tool()
    message = chat_message(member(manager=False))
    context = context_for(message)

    result = run(tool, {"message": "Bear trap!", "time": "20:00"}, context)

    assert result["ok"] is False and "managers" in result["error"]
    assert len(context.outbox) == 0


def test_a_manager_gets_a_preview_that_saves_only_when_they_press_save():
    service = SimpleNamespace(schedule_event=AsyncMock(return_value=True))
    tool, _ = reminder_tool(service)
    message = chat_message()
    context = context_for(message)

    result = run(tool, {"message": "Bear trap in 10 minutes!", "time": "20:00", "repeat_every_days": 2}, context)

    assert result["ok"] is True
    data = result["data"]
    assert data["status"] == "preview_posted" and data["saved"] is False
    assert data["posts_at_server_time"] == "2026-12-06 20:00 (Europe/Kyiv)"
    assert data["posts_at_utc"] == "2026-12-06T18:00+00:00"
    assert data["pings"] == ["@everyone"] and data["repeat_every_days"] == 2
    service.schedule_event.assert_not_awaited()

    (post,) = context.outbox.posts
    stamp = int(datetime(2026, 12, 6, 18, 0, tzinfo=UTC).timestamp())
    # What it says, then when, how often and whom it mentions; the buttons say the rest.
    assert post.embeds[0].title is None and not post.embeds[0].fields
    assert post.embeds[0].description == (
        f"**Bear trap in 10 minutes!**\n<t:{stamp}:F> (20:00 Europe/Kyiv), every 2 days, pings @everyone"
    )
    preview = post.view
    assert [item.label for item in preview.children] == ["Save reminder", "Discard"]
    sent = SimpleNamespace(id=99)
    post.on_sent(sent)
    assert preview.message is sent

    # The same call again (the fallback model repeating it) posts nothing new.
    assert run(tool, {"message": "Bear trap in 10 minutes!", "time": "20:00", "repeat_every_days": 2}, context)[
        "data"
    ] == {"status": "already_posted"}
    assert len(context.outbox) == 1

    press = SimpleNamespace(
        user=message.author,
        guild_id=456,
        channel_id=789,
        permissions=CAN_PING,
        response=SimpleNamespace(is_done=Mock(return_value=False), defer=AsyncMock(), send_message=AsyncMock()),
        followup=SimpleNamespace(send=AsyncMock()),
        edit_original_response=AsyncMock(),
    )
    asyncio.run(preview.save.callback(press))
    assert service.schedule_event.call_args.args == (
        789, datetime(2026, 12, 6, 18, 0, tzinfo=UTC), ["everyone"], "Bear trap in 10 minutes!", 2,
    )
    assert service.schedule_event.call_args.kwargs == {"guild_id": 456, "created_by_user_id": 10}
    # One line in place of the draft; the chat reply above it is not touched.
    ended = press.edit_original_response.call_args.kwargs
    assert "content" not in ended and ended["view"] is None and ended["embed"].description == (
        f"Reminder saved for <t:{stamp}:F>, every 2 days. Change it in `/reminders`."
    )


def test_a_request_in_ukrainian_gets_its_preview_in_ukrainian():
    tool, _ = reminder_tool()
    context = context_for(chat_message())
    data = run(tool, {"language": "uk", "message": "Ведмежа пастка", "time": "20:00", "repeat_every_days": 1}, context)["data"]
    assert data["note"].endswith("Зберегти нагадування; tell them so in one line.")
    (post,) = context.outbox.posts
    stamp = int(datetime(2026, 12, 6, 18, 0, tzinfo=UTC).timestamp())
    assert post.embeds[0].description.splitlines() == [
        "**Ведмежа пастка**", f"<t:{stamp}:F> (20:00 Europe/Kyiv), щодня, згадає @everyone",
    ]
    assert [item.label for item in post.view.children] == ["Зберегти нагадування", "Відкинути"]
    assert reminder_saved(post.view.event, "uk") == (
        f"Нагадування збережено на <t:{stamp}:F>, щодня. Змінити можна в `/reminders`."
    )


def test_a_draft_nobody_decided_on_says_that_it_was_not_saved():
    service = SimpleNamespace(schedule_event=AsyncMock(return_value=True))
    tool, _ = reminder_tool(service)
    context = context_for(chat_message())
    run(tool, {"language": "uk", "message": "Ведмежа пастка", "time": "20:00"}, context)
    (post,) = context.outbox.posts
    sent = SimpleNamespace(id=99, edit=AsyncMock())
    post.on_sent(sent)
    asyncio.run(post.view.on_timeout())
    ended = sent.edit.call_args.kwargs
    assert ended["embed"].description == "Нагадування не збережено." and ended["view"] is None
    service.schedule_event.assert_not_awaited()


def test_a_text_with_formatting_of_its_own_is_shown_as_it_is():
    tool, _ = reminder_tool()
    context = context_for(chat_message())
    run(tool, {"message": "**Bear** trap\nBring infantry", "time": "20:00"}, context)
    assert context.outbox.posts[0].embeds[0].description.startswith("**Bear** trap\nBring infantry\n<t:")


def test_only_the_member_who_asked_can_save_the_preview():
    service = SimpleNamespace(schedule_event=AsyncMock(return_value=True))
    tool, _ = reminder_tool(service)
    context = context_for(chat_message())
    run(tool, {"message": "Bear trap!", "in_minutes": 30}, context)
    preview = context.outbox.posts[0].view

    other = SimpleNamespace(
        user=member(11), response=SimpleNamespace(send_message=AsyncMock(), is_done=Mock(return_value=False))
    )
    assert asyncio.run(preview.interaction_check(other)) is False
    service.schedule_event.assert_not_awaited()


def test_a_reminder_without_ping_rights_is_previewed_without_a_ping():
    tool, _ = reminder_tool()
    context = context_for(chat_message(permissions=NO_PING_RIGHTS))

    data = run(tool, {"message": "Bear trap!", "time": "20:00"}, context)["data"]

    assert data["pings"] == []
    text = context.outbox.posts[0].embeds[0].description
    assert "pings nobody" in text and "You may not mention @everyone in this channel" in text


def test_a_reminder_in_the_past_or_without_text_is_refused():
    tool, _ = reminder_tool()
    context = context_for(chat_message())

    past = run(tool, {"message": "Too late", "time": "10:00", "date": "2026-12-01"}, context)
    empty = run(tool, {"message": "  ", "time": "20:00"}, context)

    # The model is told the server's clock, so it does not guess from UTC.
    assert past["ok"] is False and "it is now 2026-12-06 17:00 in Europe/Kyiv" in past["error"]
    assert empty["ok"] is False
    assert len(context.outbox) == 0


# ---------------------------------------------------------------- show_player_profile


def player_handler(card=None, *, error=None):
    async def build(player_id):
        if error is not None:
            raise error
        return card

    return SimpleNamespace(build_player_card=AsyncMock(side_effect=build), track_player_card=AsyncMock())


def a_card():
    embed = discord.Embed(title="Moonberry")
    data = {"name": "Moonberry", "playerId": "277720981", "kingdom": 7, "power": 940162, "allianceTag": "AQM"}
    return PlayerCard(embed, SimpleNamespace(filename="player_card.png"), "Moonberry", data)


def test_the_player_card_is_posted_and_the_lookup_recorded_for_the_member():
    handler = player_handler(a_card())
    tool = make_player_card_tool(handler)
    message = chat_message()
    context = context_for(message)

    data = run(tool, {"player_id": "277720981"}, context)["data"]

    assert data["status"] == "card_posted" and data["name"] == "Moonberry" and data["kingdom"] == 7
    (post,) = context.outbox.posts
    assert post.embeds[0].title == "Moonberry" and post.files[0].filename == "player_card.png"
    handler.track_player_card.assert_awaited_once()
    assert handler.track_player_card.await_args.args[:2] == (message.author, "277720981")

    # Asked twice for one reply: one card.
    assert run(tool, {"player_id": "277720981"}, context)["data"]["status"] == "already_posted"
    assert handler.build_player_card.await_count == 1


def test_an_unknown_player_or_an_outage_posts_nothing():
    unknown = player_handler(None)
    context = context_for(chat_message())
    result = run(make_player_card_tool(unknown), {"player_id": "123"}, context)
    assert result["ok"] is False and "No player" in result["error"]
    assert unknown.track_player_card.await_args.args[2] is None

    down = player_handler(error=PlayerInfoUnavailableError("down"))
    result = run(make_player_card_tool(down), {"player_id": "123"}, context)
    assert result["ok"] is False and "unavailable" in result["error"]

    invalid = run(make_player_card_tool(unknown), {"player_id": "Moonberry"}, context)
    assert invalid["ok"] is False
    assert len(context.outbox) == 0


def test_posting_tools_refuse_without_a_message_to_answer():
    tool = make_player_card_tool(player_handler(a_card()))
    result = run(tool, {"player_id": "277720981"}, ToolContext(guild_id=456, channel_id=789))
    assert result["ok"] is False and "only available" in result["error"]


def test_one_reply_carries_at_most_three_cards():
    handler = player_handler(a_card())
    tool = make_player_card_tool(handler)
    context = context_for(chat_message())
    for player_id in ("1001", "1002", "1003"):
        assert run(tool, {"player_id": player_id}, context)["ok"] is True

    fourth = run(tool, {"player_id": "1004"}, context)

    assert fourth["ok"] is False and len(context.outbox) == 3
    assert handler.build_player_card.await_count == 3


# ---------------------------------------------------------------- show_event_calendar


def test_the_calendar_card_uses_the_servers_kingdom():
    calendar = SimpleNamespace(kingdom=77)
    handler = SimpleNamespace(
        service=SimpleNamespace(get_calendar=AsyncMock(return_value=calendar)),
        build_message=AsyncMock(return_value=([discord.Embed(title="Kingdom 77")], [])),
    )
    settings = SimpleNamespace(get_settings=AsyncMock(return_value=SimpleNamespace(kingdom_id=77)))
    context = context_for(chat_message())

    data = run(make_calendar_card_tool(handler, settings), {}, context)["data"]

    assert data == {
        "status": "card_posted",
        "kingdom": 77,
        "note": "Today's calendar card is posted under your reply, with buttons for this and next week.",
    }
    handler.service.get_calendar.assert_awaited_once_with(77)
    (post,) = context.outbox.posts
    assert post.embeds[0].title == "Kingdom 77" and post.view is not None


def test_the_calendar_asks_for_a_kingdom_when_the_server_has_none():
    handler = SimpleNamespace(service=SimpleNamespace(get_calendar=AsyncMock()), build_message=AsyncMock())
    settings = SimpleNamespace(get_settings=AsyncMock(return_value=SimpleNamespace(kingdom_id=None)))
    result = run(make_calendar_card_tool(handler, settings), {}, context_for(chat_message()))
    assert result["ok"] is False and "/settings" in result["error"]
    handler.service.get_calendar.assert_not_awaited()


def test_registering_adds_the_tools_of_the_handlers_that_exist():
    registry = ChatToolRegistry()
    names = register_chat_actions(registry, player_info_handler=object(), event_handler=object())
    assert names == ["show_player_profile", "create_reminder"] and registry.names == names


# ---------------------------------------------------------------- posting


class Replies:
    def __init__(self, fail_with_files=False):
        self.sent = []
        self.fail_with_files = fail_with_files

    async def reply(self, **kwargs):
        if self.fail_with_files and kwargs.get("files"):
            raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")
        self.sent.append(kwargs)
        return SimpleNamespace(id=len(self.sent))


def test_the_text_goes_with_the_first_card_and_never_pings():
    target = Replies()
    target.channel = SimpleNamespace(id=789)
    seen = []
    first = ChatPost(embeds=["card 1"], on_sent=seen.append)
    second = ChatPost(embeds=["card 2"], view="buttons")

    asyncio.run(send_chat_posts(target, "Here he is.", [first, second]))

    assert [sent.get("content") for sent in target.sent] == ["Here he is.", None]
    assert target.sent[1]["view"] == "buttons"
    assert all(sent["allowed_mentions"].everyone is False for sent in target.sent)
    assert seen == [SimpleNamespace(id=1)]


def test_a_refused_card_does_not_lose_the_text():
    target = Replies(fail_with_files=True)
    target.channel = SimpleNamespace(id=789)

    asyncio.run(send_chat_posts(target, "Here he is.", [ChatPost(embeds=["card"], files=["png"])]))

    assert [sent["content"] for sent in target.sent] == ["Here he is."]


# ---------------------------------------------------------------- the chat handler


class PostingChatbot:
    """Answers like a model that called a posting tool."""

    def __init__(self, reply):
        self.reply = reply
        self.contexts = []

    async def generate_contextual_reply(self, message, history, **kwargs):
        context = kwargs["tool_context"]
        self.contexts.append(context)
        context.outbox.add("player:1", ChatPost(embeds=["player card"]))
        return self.reply


class Message:
    def __init__(self):
        async def no_history():
            for item in ():
                yield item

        self.id = 1
        self.content = self.clean_content = "@AI Clown show player 277720981"
        self.author = SimpleNamespace(id=10, display_name="Bob", bot=False)
        self.guild = SimpleNamespace(id=456, me=SimpleNamespace(display_name="Clownie", name="Clown"))
        self.channel = SimpleNamespace(id=789, typing=lambda: FakeTyping(), history=lambda **kwargs: no_history())
        self.mentions = [BOT_USER]
        self.reference = None
        self.attachments, self.embeds, self.stickers = [], [], []
        self.sent = []

    async def reply(self, **kwargs):
        self.sent.append(kwargs)
        return SimpleNamespace(id=2)


def chat_handler(reply):
    chatbot = PostingChatbot(reply)

    async def settings(guild_id):
        return SimpleNamespace(use_random_replies=True)

    config = SimpleNamespace(
        chat_history_limit=5, max_chat_response_chars=500, chat_user_cooldown_seconds=0,
        random_reply_chance=0.0, random_reply_cooldown_seconds=180, banned_players=set(),
        reactions_enabled=False, reaction_chance=0.0, reaction_cooldown_seconds=120, bot_names=("clown",),
    )
    handler = TranslationHandler(
        translation_service=SimpleNamespace(),
        chatbot_service=chatbot,
        bot=SimpleNamespace(user=BOT_USER),
        config=config,
        interaction_tracking_service=SimpleNamespace(),
        guild_configuration_service=SimpleNamespace(get_or_create_for_guild=settings),
    )
    return handler, chatbot


def test_a_mention_gets_the_card_with_the_reply():
    handler, chatbot = chat_handler(ChatReply("Here is Moonberry."))
    message = Message()

    asyncio.run(handler._handle_contextual_chat(message))

    assert chatbot.contexts[0].message is message
    assert [(sent.get("content"), sent.get("embeds")) for sent in message.sent] == [
        ("Here is Moonberry.", ["player card"])
    ]


def test_the_failure_sentence_is_not_posted_next_to_a_card():
    handler, _ = chat_handler(ChatReply("I couldn't generate a reply just now.", is_fallback=True))
    message = Message()

    asyncio.run(handler._handle_contextual_chat(message))

    assert [(sent.get("content"), sent.get("embeds")) for sent in message.sent] == [(None, ["player card"])]
