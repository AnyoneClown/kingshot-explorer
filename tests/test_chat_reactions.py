import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from handlers.translation_handler import TranslationHandler
from services.chat_prompts import (
    AmbientDecision,
    build_gate_prompt,
    build_reply_prompt,
    parse_ambient_decision,
    split_reaction,
)
from services.chat_reactions import REACTIONS, normalize_reaction
from services.chatbot_service import ChatbotService, ChatReply
from services.claude_chatbot_service import ClaudeChatbotService
from services.llm_client import LLMError

BOT_USER = SimpleNamespace(id=42, display_name="AI Clown", name="Clown", bot=True)
NOW = datetime(2026, 11, 27, 10, 5, tzinfo=timezone.utc)


# ---------------------------------------------------------------- the allowed emoji


def test_only_listed_emoji_are_accepted_whatever_their_spelling():
    assert normalize_reaction("😂") == "😂"
    # With or without the variation selector, with a skin tone, quoted: the same emoji.
    assert normalize_reaction("❤") == normalize_reaction(" `❤️` ") == "❤️"
    assert normalize_reaction("👍🏽") == "👍"
    for value in ("🍆", "", "lol", ":joy:", "😂😂", None, 5):
        assert normalize_reaction(value) is None
    assert len(set(REACTIONS)) == len(REACTIONS) == 20


@pytest.mark.parametrize(
    "answer, allow_reply, expected",
    [
        ("REACT 😂", True, AmbientDecision("react", "😂")),
        ("react: ❤", False, AmbientDecision("react", "❤️")),
        ("React 🔥.", True, AmbientDecision("react", "🔥")),
        ("REPLY", True, AmbientDecision("reply")),
        ("Yes.", True, AmbientDecision("reply")),
        # A reply was not on offer, and an emoji outside the list is never used.
        ("REPLY", False, AmbientDecision()),
        ("REACT 🍆", True, AmbientDecision()),
        ("NO", True, AmbientDecision()),
        ("I think the bot should probably react", True, AmbientDecision()),
        ("", True, AmbientDecision()),
    ],
)
def test_the_small_models_decision_is_read_strictly(answer, allow_reply, expected):
    assert parse_ambient_decision(answer, allow_reply=allow_reply, allow_reaction=True) == expected


def test_without_reactions_the_check_is_the_old_yes_or_no():
    assert parse_ambient_decision("REACT 😂", allow_reply=True, allow_reaction=False) == AmbientDecision()
    assert parse_ambient_decision("YES", allow_reply=True, allow_reaction=False) == AmbientDecision("reply")
    assert "YES or NO" in build_gate_prompt("lol", []).system


@pytest.mark.parametrize(
    "text, expected",
    [
        ("REACTION: ❤️", ("❤️", "")),
        ("REACTION: 😂\nNice one, Marco.", ("😂", "Nice one, Marco.")),
        ("reaction: 👍\n\nDone.", ("👍", "Done.")),
        ("Just an answer.", (None, "Just an answer.")),
        # An emoji outside the list is dropped, and the line never reaches the chat.
        ("REACTION: 🍆\nHm.", (None, "Hm.")),
        ("The REACTION: 😂 line only counts at the start.", (None, "The REACTION: 😂 line only counts at the start.")),
    ],
)
def test_a_reaction_line_is_split_off_a_plain_text_answer(text, expected):
    assert split_reaction(text) == expected


# ---------------------------------------------------------------- prompts


def test_reaction_instructions_appear_only_when_reactions_are_allowed():
    def system(**kwargs):
        return build_reply_prompt(
            "thanks!", [], None, force_reply=True, with_tools=False, max_reply_chars=500, **kwargs
        ).system

    plain, with_reaction = system(json_output=False), system(json_output=False, allow_reaction=True)
    as_json = system(json_output=True, allow_reaction=True)

    assert "REACTION" not in plain and "react" not in plain
    assert "REACTION: <emoji>" in with_reaction and all(emoji in with_reaction for emoji in REACTIONS)
    assert '"reaction": "<one emoji from the list, or an empty string>"' in as_json


def test_the_reaction_check_offers_only_what_is_allowed_and_says_when_the_bot_was_named():
    both = build_gate_prompt("clown carried us again", ["A: gg"], allow_reaction=True, named=True, author="Bob")
    react_only = build_gate_prompt("lol", [], allow_reply=False, allow_reaction=True)

    assert "- REACT <emoji>:" in both.system and "- REPLY:" in both.system
    assert "<latest_message from='Bob'>\nclown carried us again\n</latest_message>" in both.user
    assert "mentions the bot by name" in both.user
    assert both.user.endswith("What does the bot do? NO, REPLY or REACT <emoji>.")
    assert "- REPLY:" not in react_only.system and "mentions the bot by name" not in react_only.user
    assert react_only.user.endswith("What does the bot do? NO or REACT <emoji>.")


# ---------------------------------------------------------------- Claude


def text(value):
    return SimpleNamespace(type="text", text=value)


class FakeMessages:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(content=[text(self.answers.pop(0))], stop_reason="end_turn", usage=None)


def claude(answers):
    messages = FakeMessages(answers)
    return ClaudeChatbotService(SimpleNamespace(messages=messages), now_provider=lambda: NOW), messages


def ask(service, content="thanks, good bot", **kwargs):
    kwargs.setdefault("force_reply", True)
    return asyncio.run(service.generate_contextual_reply(content, [], **kwargs))


def test_claude_can_answer_a_mention_with_a_reaction_alone_or_with_words():
    service, messages = claude(["REACTION: ❤️", "REACTION: 😂\nYou are welcome, I accept payment in gems.", "No reaction."])

    alone = ask(service, allow_reaction=True)
    both = ask(service, allow_reaction=True)
    words = ask(service, allow_reaction=True)

    assert (str(alone), alone.reaction) == ("", "❤️")
    assert (str(both), both.reaction) == ("You are welcome, I accept payment in gems.", "😂")
    assert (str(words), words.reaction) == ("No reaction.", None)
    assert "REACTION: <emoji>" in messages.calls[0]["system"][0]["text"]


def test_claude_reaction_line_is_ordinary_text_when_reactions_are_off():
    service, messages = claude(["REACTION: ❤️"])

    reply = ask(service)

    assert (str(reply), reply.reaction) == ("REACTION: ❤️", None)
    assert "REACTION" not in messages.calls[0]["system"][0]["text"]


def test_claude_empty_answer_without_a_valid_reaction_is_still_a_failure():
    service, _ = claude(["REACTION: 🍆"])

    with pytest.raises(LLMError):
        ask(service, allow_reaction=True)


def test_claude_reacts_to_ordinary_chat_with_one_small_model_request():
    service, messages = claude(["REACT 😂"])

    reply = ask(service, "my march went to the wrong castle again", force_reply=False, allow_reaction=True, named=False)

    assert (str(reply), reply.reaction) == ("", "😂")
    (check,) = messages.calls
    assert check["model"] == "claude-haiku-5-5"


def test_claude_reaction_only_candidate_never_reaches_the_chat_model():
    service, messages = claude(["REPLY", "NO"])

    assert ask(service, "anyone here?", force_reply=False, allow_reaction=True, allow_reply=False) is None
    assert ask(service, "ok", force_reply=False, allow_reaction=True, allow_reply=False) is None
    assert [call["model"] for call in messages.calls] == ["claude-haiku-5-5", "claude-haiku-5-5"]


def test_claude_reply_decision_still_goes_to_the_chat_model():
    answer = json.dumps({"should_reply": True, "reply": "Bear trap waits for no one.", "language": "English"})
    service, messages = claude(["REPLY", answer])

    reply = ask(service, "who leads the rally today?", force_reply=False, allow_reaction=True)

    assert (str(reply), reply.reaction) == ("Bear trap waits for no one.", None)
    assert [call["model"] for call in messages.calls] == ["claude-haiku-5-5", "claude-sonnet-5-5"]


# ---------------------------------------------------------------- NVIDIA


class FakeCompletions:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        answer = self.answers.pop(0)
        if kwargs.get("stream"):
            async def chunks():
                yield SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content=answer), finish_reason=None)]
                )

            return chunks()
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=answer, tool_calls=None), finish_reason="stop")]
        )


def nvidia(answers, **kwargs):
    completions = FakeCompletions(answers)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return ChatbotService(client, model="chat", now_provider=lambda: NOW, **kwargs), completions


def test_nvidia_can_answer_a_mention_with_a_reaction_alone_or_with_words():
    service, completions = nvidia(
        [
            '{"reply":"","language":"English","reaction":"❤️"}',
            '{"reply":"Any time.","language":"English","reaction":"🫡"}',
            '{"reply":"Sure.","language":"English","reaction":"🍆"}',
        ]
    )

    alone, both, invalid = (ask(service, allow_reaction=True) for _ in range(3))

    assert (str(alone), alone.reaction, alone.is_fallback) == ("", "❤️", False)
    assert (str(both), both.reaction) == ("Any time.", "🫡")
    assert (str(invalid), invalid.reaction) == ("Sure.", None)
    assert '"reaction"' in completions.calls[0]["messages"][0]["content"]
    # One request each: a reaction-only answer is not retried as an empty reply.
    assert len(completions.calls) == 3


def test_nvidia_ignores_a_reaction_it_was_not_asked_for():
    service, completions = nvidia(['{"reply":"Hi.","reaction":"❤️"}'])

    reply = ask(service)

    assert (str(reply), reply.reaction) == ("Hi.", None)
    assert "reaction" not in completions.calls[0]["messages"][0]["content"].lower()


def test_nvidia_reacts_to_ordinary_chat_through_the_check_model():
    service, completions = nvidia(["REACT 🔥", "NO"], gate_model="gate")

    reaction = ask(service, "we won the castle!!", force_reply=False, allow_reaction=True, allow_reply=False)
    nothing = ask(service, "ok", force_reply=False, allow_reaction=True, allow_reply=False)

    assert (str(reaction), reaction.reaction) == ("", "🔥") and nothing is None
    assert [call["model"] for call in completions.calls] == ["gate", "gate"]


def test_nvidia_without_a_check_model_never_reacts_by_itself():
    service, completions = nvidia([])

    assert ask(service, "we won!!", force_reply=False, allow_reaction=True, allow_reply=False) is None
    assert completions.calls == []


# ---------------------------------------------------------------- handler


class FakeChatbot:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    async def generate_contextual_reply(self, message, history, **kwargs):
        self.calls.append(kwargs)
        return self.reply


class FakeTyping:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


def make_handler(reply, *, ai_replies=True, **config):
    values = dict(
        chat_history_limit=5, max_chat_response_chars=500, chat_user_cooldown_seconds=0,
        random_reply_chance=0.0, random_reply_cooldown_seconds=180, banned_players=set(),
        reactions_enabled=True, reaction_chance=0.0, reaction_cooldown_seconds=120, bot_names=("clown", "клоун"),
    )
    values.update(config)
    chatbot = FakeChatbot(reply)

    async def settings(guild_id):
        return SimpleNamespace(use_random_replies=ai_replies)

    handler = TranslationHandler(
        translation_service=SimpleNamespace(),
        chatbot_service=chatbot,
        bot=SimpleNamespace(user=BOT_USER),
        config=SimpleNamespace(**values),
        interaction_tracking_service=SimpleNamespace(),
        guild_configuration_service=SimpleNamespace(get_or_create_for_guild=settings),
    )
    return handler, chatbot


class Message:
    def __init__(self, content, *, mentions=(), channel_id=789, fail_reaction=False):
        async def no_history():
            for item in ():
                yield item

        self.id = 1
        self.content = self.clean_content = content
        self.author = SimpleNamespace(id=10, display_name="Bob", bot=False)
        self.guild = SimpleNamespace(id=456, me=SimpleNamespace(display_name="Clownie", name="Clown"))
        self.channel = SimpleNamespace(id=channel_id, typing=lambda: FakeTyping(), history=lambda **kwargs: no_history())
        self.mentions = list(mentions)
        self.reference = None
        self.attachments, self.embeds, self.stickers = [], [], []
        self.replies, self.reactions = [], []
        self._fail_reaction = fail_reaction

    async def reply(self, **kwargs):
        self.replies.append(kwargs["content"])

    async def add_reaction(self, emoji):
        if self._fail_reaction:
            raise PermissionError("Missing Permissions")
        self.reactions.append(emoji)


def send(handler, message):
    asyncio.run(handler._handle_contextual_chat(message))
    return message


def test_a_mention_can_be_answered_with_a_reaction_alone():
    handler, chatbot = make_handler(ChatReply("", reaction="❤️"))

    message = send(handler, Message("@AI Clown thanks, good bot", mentions=[BOT_USER]))

    assert (message.reactions, message.replies) == (["❤️"], [])
    assert chatbot.calls[0]["allow_reaction"] is True and chatbot.calls[0]["force_reply"] is True


def test_a_mention_can_get_a_reaction_and_words():
    handler, _ = make_handler(ChatReply("Any time.", reaction="🫡"))

    message = send(handler, Message("@AI Clown you saved my march", mentions=[BOT_USER]))

    assert (message.reactions, message.replies) == (["🫡"], ["Any time."])


def test_a_missing_permission_does_not_lose_the_reply():
    handler, _ = make_handler(ChatReply("Any time.", reaction="🫡"))

    message = send(handler, Message("@AI Clown thanks", mentions=[BOT_USER], fail_reaction=True))

    assert (message.reactions, message.replies) == ([], ["Any time."])


def test_talking_about_the_bot_by_name_makes_it_consider_a_reaction():
    handler, chatbot = make_handler(ChatReply("", reaction="😎"))

    for content in ("clown is on fire today", "клоуна сьогодні не зупинити", "Clownie carried us"):
        message = send(handler, Message(content, channel_id=hash(content)))
        assert message.reactions == ["😎"] and message.replies == []

    assert all(
        (call["force_reply"], call["allow_reaction"], call["allow_reply"], call["named"]) == (False, True, False, True)
        for call in chatbot.calls
    )
    # A word that only contains the name is not the name.
    send(handler, Message("these clownfish are cute", channel_id=1))
    assert len(chatbot.calls) == 3


def test_ordinary_messages_are_sampled_and_the_channel_then_rests(monkeypatch):
    handler, chatbot = make_handler(ChatReply("", reaction="😂"), reaction_chance=0.15, reaction_cooldown_seconds=120)
    roll = [0.5]
    monkeypatch.setattr("handlers.translation_handler.random.random", lambda: roll[0])
    clock = [1000.0]
    monkeypatch.setattr("handlers.translation_handler.time.monotonic", lambda: clock[0])

    assert send(handler, Message("my march went to the wrong castle")).reactions == []
    roll[0] = 0.1
    assert send(handler, Message("my march went to the wrong castle")).reactions == ["😂"]
    assert chatbot.calls[-1]["named"] is False and chatbot.calls[-1]["allow_reply"] is False
    # Within the pause nothing is even asked, not for a message that names the bot either.
    clock[0] += 60
    assert send(handler, Message("and again lol")).reactions == []
    assert send(handler, Message("clown saw that")).reactions == []
    assert send(handler, Message("another channel is free", channel_id=5)).reactions == ["😂"]
    clock[0] += 61
    assert send(handler, Message("third time today")).reactions == ["😂"]
    assert len(chatbot.calls) == 3


def test_a_candidate_that_gets_no_reaction_does_not_use_up_the_pause(monkeypatch):
    handler, chatbot = make_handler(None, reaction_chance=1.0)
    monkeypatch.setattr("handlers.translation_handler.random.random", lambda: 0.0)

    send(handler, Message("nothing funny here at all"))
    chatbot.reply = ChatReply("", reaction="😂")

    assert send(handler, Message("my march went to the wrong castle")).reactions == ["😂"]
    assert len(chatbot.calls) == 2


def test_words_are_never_sent_when_only_a_reaction_was_on_offer():
    handler, _ = make_handler(ChatReply("Let me explain at length.", reaction="🤔"), reaction_chance=1.0)

    message = send(handler, Message("clown what do you think about this"))

    assert (message.reactions, message.replies) == (["🤔"], [])


def test_a_random_reply_candidate_may_get_a_reaction_instead(monkeypatch):
    handler, chatbot = make_handler(ChatReply("", reaction="🔥"), random_reply_chance=1.0, reaction_chance=1.0)
    monkeypatch.setattr("handlers.translation_handler.random.random", lambda: 0.0)

    message = send(handler, Message("we finally took the castle last night"))

    assert (message.reactions, message.replies) == (["🔥"], [])
    assert (chatbot.calls[0]["allow_reply"], chatbot.calls[0]["allow_reaction"]) == (True, True)


@pytest.mark.parametrize(
    "config, ai_replies, content",
    [
        ({"reactions_enabled": False}, True, "clown is on fire today"),
        ({}, False, "clown is on fire today"),  # AI replies are off for the server
        ({"reaction_chance": 1.0}, True, "!rank clown"),  # a command for some bot
        ({"reaction_chance": 1.0}, True, "😂😂😂"),  # nothing to read
    ],
)
def test_no_reaction_is_considered(config, ai_replies, content, monkeypatch):
    monkeypatch.setattr("handlers.translation_handler.random.random", lambda: 0.0)
    handler, chatbot = make_handler(ChatReply("", reaction="😂"), ai_replies=ai_replies, **config)

    message = send(handler, Message(content))

    assert message.reactions == [] and chatbot.calls == []


def test_reactions_off_also_keeps_them_out_of_direct_answers():
    handler, chatbot = make_handler(ChatReply("Hi."), reactions_enabled=False)

    send(handler, Message("@AI Clown hi", mentions=[BOT_USER]))

    assert chatbot.calls[0]["allow_reaction"] is False
