"""A question to the bot, from the message to the answer: the answer in every language of the
server, the pause between two questions, and what is said when no model answers."""

import asyncio
from datetime import datetime, UTC
from types import SimpleNamespace

import discord
import pytest

from handlers import command_mentions
from handlers.translation_handler import TranslationHandler, clickable_commands
from handlers.translation_text import own_words, text_locale
from services.chatbot_service import ChatReply
from tests.test_chat_edges import on_message
from tests.test_chat_translation import LINES, Chat, Dictionary
from tests.test_translation_handler_auto import BOT_USER, MESSAGE_IDS, FakeGuildConfig, make_handler

QUESTION = "<@42> коли ведмідь?"
ANSWER = "Сьогодні о 20:00 за часом сервера."
WORDS = {
    **LINES,
    QUESTION: ("Ukrainian", {"English": "<@42> when is the bear?", "Korean": "곰은 언제?"}),
    "<@42> а замок?": ("Ukrainian", {"English": "<@42> and the castle?"}),
    ANSWER: ("Ukrainian", {"English": "Today at 20:00 server time.", "Korean": "오늘 서버 시간 20:00."}),
    "Today at 20:00.": ("English", {"Ukrainian": "Сьогодні о 20:00."}),
}
CANNOT = "I can't answer right now. Ask me again in a minute."
CANNOT_UK = "Зараз не можу відповісти. Спитайте ще раз за хвилину."


class Bot:
    """The chat model: gives ``answers`` one after the other and remembers what it was shown."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    async def generate_contextual_reply(self, text, history, **kwargs):
        self.asked.append((text, [entry["content"] for entry in history], kwargs))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class Room(Chat):
    """A channel with a history, like Discord's: the bot's own posts are in it too."""

    def __init__(self):
        super().__init__()
        self.said = []

    def write(self, text, author=10, *, asks=False):
        message = super().write(text, author)
        message.created_at = datetime(2026, 12, 28, 12, tzinfo=UTC)
        if asks:
            message.mentions = [BOT_USER]
        message.raw_mentions = [BOT_USER.id] if f"<@{BOT_USER.id}>" in text else []
        self.said.append(message)
        return message

    def _post(self, kwargs, reply_to=None):
        sent = super()._post(kwargs, reply_to)
        self.said.append(SimpleNamespace(
            id=sent.id, author=BOT_USER, content=kwargs["content"], clean_content=kwargs["content"],
            created_at=datetime(2026, 12, 28, 12, tzinfo=UTC),
        ))
        return sent

    def history(self, *, limit, before, oldest_first):
        async def messages():
            for message in reversed(self.said):
                if before is None or message.id < before.id:
                    yield message

        return messages()


@pytest.fixture(autouse=True)
def bot_account(monkeypatch):
    monkeypatch.setattr(BOT_USER, "bot", True, raising=False)
    monkeypatch.setattr(BOT_USER, "display_name", "AI Clown", raising=False)


def a_server(*answers, languages="en,uk", ai_replies=True, pause=0.0):
    model, chatbot = Dictionary(WORDS), Bot(*answers)
    handler, _ = make_handler(
        model, chatbot,
        guild_config=FakeGuildConfig(use_random_replies=ai_replies, translation_languages=languages),
        chat_user_cooldown_seconds=pause,
    )
    return on_message(handler), handler, model, chatbot, Room()


# ------------------------------------------------------------------ the answer


def test_the_answer_is_translated_and_the_question_is_not():
    async def check():
        arrive, _, model, _, room = a_server(ChatReply(ANSWER))
        question = room.write(QUESTION, asks=True)
        await arrive(question)
        # One post for the whole exchange, with a flag: the lines above it are the bot's own words.
        assert room.posts == [(f"{ANSWER}\n> 🇬🇧 Today at 20:00 server time.", question)]
        assert model.asked == [ANSWER]
        assert own_words(room.posts[0][0]) == ANSWER

        three, _, _, _, other = a_server(ChatReply(ANSWER), languages="en,uk,ko")
        await three(other.write(QUESTION, asks=True))
        assert other.posts[0][0] == f"{ANSWER}\n> 🇬🇧 Today at 20:00 server time.\n> 🇰🇷 오늘 서버 시간 20:00."

    asyncio.run(check())


def test_the_answer_does_not_wait_long_for_its_translation_nor_grow_past_discord():
    async def check():
        arrive, handler, model, _, room = a_server(ChatReply(ANSWER))
        model.delays[ANSWER] = asyncio.Event()
        handler._translator.ANSWER_SECONDS = 0.01
        await arrive(room.write(QUESTION, asks=True))
        assert [text for text, _ in room.posts] == [ANSWER]

        long = "Довга відповідь про замок. " * 60
        model.lines[long.strip()] = ("Ukrainian", {"English": "A long answer about the castle. " * 60})
        handler._config.max_chat_response_chars = 1900
        handler._chatbot_service.answers = [ChatReply(long.strip())]
        await arrive(room.write(QUESTION, asks=True))
        answer = room.posts[-1][0]
        assert answer.startswith(long.strip()) and len(answer) <= 2000 and "\n> 🇬🇧 A long answer" in answer

    asyncio.run(check())


def test_later_the_bot_sees_only_its_own_words():
    async def check():
        arrive, _, _, chatbot, room = a_server(ChatReply(ANSWER), ChatReply(ANSWER))
        await arrive(room.write(QUESTION, asks=True))
        await arrive(room.write("<@42> а замок?", author=11, asks=True))
        assert chatbot.asked[1][1] == [QUESTION, ANSWER]
        link = SimpleNamespace(content="", clean_content="Open </giftadmin import:123> or </kvk:4>.")
        assert TranslationHandler._content_for_ai(link) == "Open /giftadmin import or /kvk."

    asyncio.run(check())


def test_commands_in_an_answer_can_be_pressed():
    command_mentions.remember([SimpleNamespace(name=name, id=7) for name in ("gift", "kvk", "giftadmin")])
    try:
        assert clickable_commands("Use /gift, `/kvk` or (/giftadmin import).") == (
            "Use </gift:7>, </kvk:7> or (</giftadmin import:7>)."
        )
        # Not a command, a group that cannot be opened, a link, a path, one that is a link already.
        for text in ("20/kvk", "/giftadmin", "https://x.y/gift", "/kvk/history", "</gift:7>", "/castle", "1/2"):
            assert clickable_commands(text) == text
        crowded = "/gift " * 330
        assert clickable_commands(crowded) == crowded
    finally:
        command_mentions.forget()
    assert clickable_commands("Use /gift.") == "Use /gift."


def test_a_question_about_a_translation_is_about_the_words_of_its_author():
    async def check():
        arrive, _, _, chatbot, room = a_server(ChatReply("Today at 20:00."))
        await arrive(room.write("привіт всім"))
        [(translation, _)] = room.posts
        asked = room.write("<@42> who said that?", author=11, asks=True)
        asked.raw_mentions = [BOT_USER.id]
        asked.reference = SimpleNamespace(message_id=room.said[1].id, resolved=room.said[1])
        room._referenced = room.said[1]
        await arrive(asked)
        context = chatbot.asked[0][2]["reply_context"]
        assert (context["author"], context["is_bot"]) == ("User", False)
        assert context["content"] == f"привіт всім\n(translated for the chat: {translation})"

    asyncio.run(check())


# ------------------------------------------------------------------ no answer


@pytest.mark.parametrize("outcome", [ChatReply("", is_fallback=True), None, RuntimeError("bug")])
def test_a_question_without_an_answer_gets_a_sentence_and_its_translation_after_all(outcome):
    async def check():
        arrive, _, _, _, room = a_server(outcome)
        question = room.write(QUESTION, asks=True)
        await arrive(question)
        assert room.posts == [(CANNOT_UK, question), ("> <@42> when is the bear?", question)]

    asyncio.run(check())


@pytest.mark.parametrize(("question", "languages", "sentence"), [
    ("<@42> when is the bear?", "uk", CANNOT),
    ("<@42> коли ведмідь?", "en", CANNOT_UK),
    # Nothing but a mention: the language the bot writes in on that server.
    ("<@42>", "uk", CANNOT_UK), ("<@42>", "en,uk", CANNOT), ("<@42> 🐻", "", CANNOT),
])
def test_the_failure_is_said_in_the_language_of_the_question(question, languages, sentence):
    async def check():
        _, handler, _, _, room = a_server(ChatReply("", is_fallback=True), languages=languages)
        await handler._handle_contextual_chat(room.write(question, asks=True))
        assert [text for text, _ in room.posts] == [sentence]

    asyncio.run(check())


def test_the_language_of_a_few_words():
    texts = ("де ЗБІР на KvK?", "когда сбор? это важно", "¿cuándo?", "<@42> `код` 🐻", "")
    assert [text_locale(text) for text in texts] == ["uk", "en", "en", None, None]


def test_an_emoji_discord_refuses_is_written_instead():
    async def check():
        arrive, _, _, _, room = a_server(ChatReply("", reaction="👍"), ChatReply("", reaction="👍"))
        shown = room.write(QUESTION, asks=True)
        await arrive(shown)
        assert shown.reactions == ["👍"] and [text for text, _ in room.posts] == ["> <@42> when is the bear?"]

        async def refuse(_emoji):
            raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "Missing Permissions")

        refused = room.write(QUESTION, asks=True)
        refused.add_reaction = refuse
        await arrive(refused)
        assert room.posts[1] == ("👍", refused)

    asyncio.run(check())


def test_a_channel_that_refuses_the_failure_sentence_too_is_left_alone():
    async def check():
        arrive, _, _, _, room = a_server(RuntimeError("bug"), languages="")
        question = room.write(QUESTION, asks=True)

        async def refuse(**_):
            raise discord.HTTPException(SimpleNamespace(status=400, reason="x"), "Unknown message")

        question.reply = refuse
        await arrive(question)
        assert room.posts == []

    asyncio.run(check())


def test_with_ai_replies_off_a_mention_is_ordinary_chat():
    async def check():
        arrive, _, _, chatbot, room = a_server(ai_replies=False)
        await arrive(room.write(QUESTION, asks=True))
        assert room.posts == [("> <@42> when is the bear?", None)] and chatbot.asked == []

    asyncio.run(check())


# ------------------------------------------------------------------ replies to the bot's posts


def bot_said(room, text, **fields):
    """A message of the bot in the room, as Discord returns it with a reply to it."""
    said = SimpleNamespace(
        id=next(MESSAGE_IDS), author=BOT_USER, content=text, clean_content=text, reference=None, webhook_id=None,
        created_at=datetime(2026, 12, 28, 12, tzinfo=UTC), **fields,
    )
    room.said.append(said)
    room.last_message_id = said.id
    return said


def reply_to(room, post, text, *, known=True, pings=True):
    # Discord counts the author of the post as mentioned, unless the member switched that off.
    message = room.write(text, asks=pings)
    message.reference = SimpleNamespace(message_id=post.id, resolved=post if known else None)
    room._referenced = post
    return message


# Discord may leave the post out of the reply to it.
@pytest.mark.parametrize(("known", "pings"), [(True, True), (True, False), (False, True), (False, False)])
@pytest.mark.parametrize("post", [
    # An event ping, a post of embeds, and the second answer of a command, which is a reply as well.
    ("**Bear Trap** starts soon", {}), ("", {"embeds": [discord.Embed(title="New gift code")]}),
    ("K830 and K831", {"webhook_id": 42, "reference": SimpleNamespace(message_id=5)}),
])
def test_a_reply_under_a_post_of_the_bot_is_answered_and_translated(post, known, pings):
    async def check():
        arrive, _, model, chatbot, room = a_server(ChatReply(ANSWER))
        text, fields = post
        said = bot_said(room, text)
        vars(said).update(fields)
        await arrive(reply_to(room, said, "я піду", known=known, pings=pings))
        # What Andriy tells the others does not get lost behind the bot's answer to him.
        assert sorted(text for text, _ in room.posts) == ["> I'll go", f"{ANSWER}\n> 🇬🇧 Today at 20:00 server time."]
        assert len(chatbot.asked) == 1 and sorted(model.asked) == sorted(["я піду", ANSWER])

        # No answer: a sentence, and still one translation.
        failing, _, _, _, other = a_server(ChatReply("", is_fallback=True))
        await failing(reply_to(other, bot_said(other, "**Bear Trap** starts soon"), "я піду"))
        assert sorted(text for text, _ in other.posts) == ["> I'll go", CANNOT_UK]

    asyncio.run(check())


def test_a_mention_in_a_reply_and_a_reply_to_an_answer_are_questions():
    async def check():
        arrive, _, model, _, room = a_server(ChatReply(ANSWER), ChatReply(ANSWER))
        asked = reply_to(room, bot_said(room, "**Bear Trap** starts soon"), QUESTION)
        await arrive(asked)
        answer = bot_said(room, ANSWER)
        answer.reference = SimpleNamespace(message_id=asked.id)
        again = reply_to(room, answer, "я піду")
        await arrive(again)
        assert [reply for _, reply in room.posts] == [asked, again]
        assert all(text.startswith(ANSWER) for text, _ in room.posts) and set(model.asked) == {ANSWER}

    asyncio.run(check())


# ------------------------------------------------------------------ the next question


def test_a_second_question_is_answered_after_the_pause():
    async def check():
        arrive, _, _, chatbot, room = a_server(ChatReply(ANSWER), ChatReply("Today at 20:00."), pause=0.1)
        first = room.write(QUESTION, asks=True)
        await arrive(first)
        started = asyncio.get_running_loop().time()
        second = room.write("<@42> а замок?", asks=True)
        # Somebody else's question does not wait.
        await arrive(second)
        assert asyncio.get_running_loop().time() - started > 0.05
        assert room.posts[1] == ("Today at 20:00.\n> 🇺🇦 Сьогодні о 20:00.", second)
        # It knows what was answered meanwhile, and does not read the question twice.
        assert chatbot.asked[1][:2] == ("<@42> а замок?", [QUESTION, ANSWER])

    asyncio.run(check())


def test_only_the_newest_waiting_question_is_answered_and_the_others_are_translated():
    async def check():
        arrive, handler, _, chatbot, room = a_server(
            ChatReply(ANSWER), ChatReply(ANSWER), ChatReply(ANSWER), pause=0.3
        )
        await arrive(room.write(QUESTION, asks=True))
        replaced, newest = room.write(QUESTION, asks=True), room.write("<@42> а замок?", asks=True)
        other = room.write(QUESTION, author=11, asks=True)
        await asyncio.gather(arrive(replaced), arrive(newest), arrive(other))
        assert [text for text, _, _ in chatbot.asked] == [QUESTION, QUESTION, "<@42> а замок?"]
        answered = [reply for text, reply in room.posts if text.startswith(ANSWER)]
        assert answered[1:] == [other, newest]
        assert ("> <@42> when is the bear?", replaced) in room.posts and len(room.posts) == 4
        assert handler._waiting_questions == {}

    asyncio.run(check())
