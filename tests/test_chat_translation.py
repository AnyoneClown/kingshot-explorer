"""Automatic chat translation as a channel sees it: one post under a run of messages, the
order of the posts, edited and deleted messages, long ones, channels left out, a full queue."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import discord
import pytest

from handlers.chat_translation import GAVE_UP, ReadTranslationButton
from handlers.translation_text import (
    CHUNK_LIMIT,
    EXCERPT,
    READ_IN,
    excerpt,
    is_translation_post,
    quoted_chunks,
    write_translations,
)
from services.translation_languages import SERVER_LANGUAGES, language_by_code
from services.translation_service import TranslationUnavailableError
from tests.test_translation_handler_auto import (
    MESSAGE_IDS,
    FakeChannel,
    FakeGuildConfig,
    FakeMessage,
    FakeSent,
    make_handler,
)

ENGLISH, UKRAINIAN, KOREAN = (language_by_code(code) for code in ("en", "uk", "ko"))


class Chat(FakeChannel):
    """A channel that knows its last message, like Discord's."""

    def __init__(self, **fields):
        super().__init__()
        self.posts, self.last_message_id = [], None
        vars(self).update(fields)

    def write(self, text, author=10):
        message = Written(text, author_id=author, channel=self)
        self.last_message_id = message.id
        return message

    def _post(self, kwargs, reply_to=None):
        sent = FakeSent(kwargs)
        self.last_message_id = sent.id
        self.posts.append((kwargs["content"], reply_to))
        self.bot_messages = [*getattr(self, "bot_messages", []), sent]
        return sent

    async def send(self, **kwargs):
        return self._post(kwargs)


class Written(FakeMessage):
    def __init__(self, text, **kwargs):
        super().__init__(text, **kwargs)
        self.reactions = []

    async def reply(self, **kwargs):
        assert kwargs["mention_author"] is False
        return self.channel._post(kwargs, reply_to=self)

    async def add_reaction(self, emoji):
        self.reactions.append(emoji)


class Dictionary:
    """A translation model that knows a few lines, given as ``text -> (language, {target: text})``."""

    def __init__(self, lines, delays=None):
        self.lines, self.delays, self.asked = lines, delays or {}, []

    async def translate_to_languages(self, text, targets):
        self.asked.append(text)
        if text in self.delays:
            await self.delays[text].wait()
        found = self.lines[text]
        if isinstance(found, Exception):
            raise found
        language, translations = found
        wanted = {name: text for name, text in translations.items() if name in targets}
        return {"language": language, "translations": wanted}


LINES = {
    "привіт всім": ("Ukrainian", {"English": "hi everyone", "Korean": "모두 안녕"}),
    "хто йде на ведмедя?": ("Ukrainian", {"English": "who's going to the bear?", "Korean": "곰 가는 사람?"}),
    "я піду": ("Ukrainian", {"English": "I'll go", "Korean": "내가 갈게"}),
    "we need to rally the bear at 5 pm": ("English", {"Ukrainian": "Ралі на ведмедя о 17:00", "Korean": "5시에 곰 랠리"}),
    "збір о 20:00": ("Ukrainian", {"English": "rally at 20:00", "Korean": "20시 집결"}),
    "збір о 21:00": ("Ukrainian", {"English": "rally at 21:00", "Korean": "21시 집결"}),
}


def translator_for(languages="en,uk", lines=LINES, delays=None, **settings):
    model = Dictionary(lines, delays)
    config = FakeGuildConfig(translation_languages=languages)
    vars(config.settings).update(settings)
    handler, tracking = make_handler(model, guild_config=config)
    translator = handler._translator
    # Long enough for a test to write its messages, however busy the machine is.
    translator.PAUSE_SECONDS = 0.05
    return translator, model, tracking


async def say(translator, *messages):
    """What ``on_message`` does with messages that arrive one right after the other."""

    async def arrive(message):
        translator.note(message)
        await translator.handle(message)

    await asyncio.gather(*(arrive(message) for message in messages))


def edit_of(message, text):
    return SimpleNamespace(message_id=message.id, message=SimpleNamespace(content=text))


# ------------------------------------------------------------------ one post for a run


def test_a_members_messages_in_a_row_get_one_post_right_under_them():
    async def check():
        translator, model, tracking = translator_for()
        chat = Chat()
        await say(translator, chat.write("привіт всім"), chat.write("хто йде на ведмедя?"))
        # No reply bar: nobody wrote in between.
        assert chat.posts == [("> hi everyone\n> who's going to the bear?", None)]
        assert model.asked == ["привіт всім", "хто йде на ведмедя?"]
        # Each message is logged by itself, as before.
        assert [(call["original_text"], call["translated_text"]) for call in tracking.calls] == [
            ("привіт всім", "hi everyone"), ("хто йде на ведмедя?", "who's going to the bear?"),
        ]
        [sent] = chat.bot_messages
        assert sent.kwargs["suppress_embeds"] is True and sent.kwargs["allowed_mentions"].users is False
        assert translator._runs == {} and not translator._tasks

    asyncio.run(check())


def test_several_languages_stand_behind_their_flags_without_headings():
    async def check():
        translator, _, _ = translator_for("en,uk,ko")
        chat = Chat()
        await say(translator, chat.write("хто йде на ведмедя?"))
        assert chat.posts == [("> 🇬🇧 who's going to the bear?\n> 🇰🇷 곰 가는 사람?", None)]
        # A member who switches the language needs the flags too, in a server with two.
        both, _, _ = translator_for()
        other = Chat()
        await say(both, other.write("привіт всім"), other.write("we need to rally the bear at 5 pm"))
        assert other.posts == [("> 🇬🇧 hi everyone\n> 🇺🇦 Ралі на ведмедя о 17:00", None)]
        assert all(is_translation_post(SimpleNamespace(content=text)) for text, _ in chat.posts + other.posts)

    asyncio.run(check())


def test_the_post_points_at_the_last_message_once_somebody_wrote_after_it():
    async def check():
        translator, _, _ = translator_for()
        chat = Chat()
        first, last = chat.write("привіт всім"), chat.write("хто йде на ведмедя?")
        translator.PAUSE_SECONDS = 60  # Their "ok" ends the run, not the pause.
        await say(translator, first, last, chat.write("ok", author=11))
        assert chat.posts == [("> hi everyone\n> who's going to the bear?", last)]

    asyncio.run(check())


def test_an_emoji_of_the_same_member_neither_ends_the_run_nor_needs_a_reply():
    async def check():
        translator, _, _ = translator_for()
        chat = Chat()
        await say(translator, *(chat.write(text) for text in ("привіт всім", "👋", "хто йде на ведмедя?", "👍")))
        assert chat.posts == [("> hi everyone\n> who's going to the bear?", None)]

    asyncio.run(check())


POLL = discord.Poll("When is the bear?", duration=timedelta(hours=1)).add_answer(text="20:00")


@pytest.mark.parametrize(("then", "fields", "points"), [
    ("see you at the castle tonight", {}, True), ("ok", {}, True), ("", {"poll": POLL}, True),
    ("20:00 👍", {}, False), ("https://x.y", {}, False),
    ("", {"attachments": [SimpleNamespace(filename="mail.png", content_type="image/png")]}, False),
])
def test_a_post_points_at_its_message_when_other_words_of_the_member_stand_between(then, fields, points):
    async def check():
        translator, _, _ = translator_for("en")
        chat = Chat()
        hello, after = chat.write("привіт всім"), chat.write(then)
        vars(after).update(fields)
        await say(translator, hello, after)
        assert chat.posts == [("> hi everyone", hello if points else None)]

    asyncio.run(check())


def test_a_question_to_the_bot_after_a_line_is_not_taken_for_what_was_translated():
    async def check():
        translator, model, _ = translator_for()
        translator.PAUSE_SECONDS = 0.1
        chat = Chat()
        hello = chat.write("привіт всім")
        waiting = asyncio.create_task(say(translator, hello))
        while not model.asked:
            await asyncio.sleep(0)
        # ``on_message`` notes a question too, but nothing translates it.
        translator.note(chat.write("<@42> коли ведмідь?"))
        await waiting
        assert chat.posts == [("> hi everyone", hello)]

    asyncio.run(check())


def test_the_run_ends_at_its_last_message_also_when_the_settings_were_slow_to_load():
    async def check():
        translator, _, _ = translator_for()
        chat = Chat()
        first, last = chat.write("привіт всім"), chat.write("хто йде на ведмедя?")
        # Both arrive before the first one has started the run.
        translator.note(first)
        translator.note(last)
        await asyncio.gather(translator.handle(first), translator.handle(last))
        assert chat.posts == [("> hi everyone\n> who's going to the bear?", None)]

    asyncio.run(check())


def test_somebody_who_keeps_writing_does_not_put_the_translation_off_for_ever():
    async def check():
        translator, _, _ = translator_for()
        translator.PAUSE_SECONDS, translator.LONGEST_RUN_SECONDS = 60, 0.05
        chat = Chat()
        await asyncio.wait_for(say(translator, chat.write("привіт всім"), chat.write("я піду")), timeout=10)
        assert chat.posts == [("> hi everyone\n> I'll go", None)]

    asyncio.run(check())


def test_the_posts_of_a_channel_keep_the_order_of_its_messages():
    async def check():
        slow = asyncio.Event()
        translator, model, _ = translator_for(delays={"привіт всім": slow})
        chat, elsewhere = Chat(), Chat(id=5)
        first, second = chat.write("привіт всім"), chat.write("we need to rally the bear at 5 pm", author=11)
        waiting = asyncio.create_task(say(translator, first, second))
        # Another channel does not wait for this one.
        await say(translator, elsewhere.write("я піду"))
        while "we need to rally the bear at 5 pm" not in model.asked:
            await asyncio.sleep(0)
        assert len(elsewhere.posts) == 1 and chat.posts == []
        slow.set()
        await waiting
        assert chat.posts == [("> hi everyone", first), ("> Ралі на ведмедя о 17:00", second)]
        assert translator._runs == {}

    asyncio.run(check())


def test_a_line_the_model_hangs_on_holds_the_channel_back_for_a_while_and_comes_later_as_a_reply():
    async def check():
        slow = asyncio.Event()
        translator, _, tracking = translator_for(delays={"привіт всім": slow})
        translator.LONGEST_WAIT_SECONDS = 0.05
        chat = Chat()
        first = chat.write("привіт всім")
        second, third = chat.write("я піду", author=11), chat.write("збір о 20:00", author=12)
        waiting = [asyncio.create_task(say(translator, message)) for message in (first, second, third)]
        await asyncio.wait_for(asyncio.gather(*waiting[1:]), timeout=10)
        assert chat.posts == [("> I'll go", second), ("> rally at 20:00", third)]
        # The same member goes on in the meantime.
        await asyncio.wait_for(say(translator, chat.write("збір о 21:00")), timeout=10)
        slow.set()
        await waiting[0]
        assert chat.posts[2:] == [("> rally at 21:00", None), ("> hi everyone", first)]
        assert len(tracking.calls) == 4 and translator._runs == {} and not translator._tasks

    asyncio.run(check())


@pytest.mark.parametrize("fate", ["answered", "deleted", "edited"])
def test_the_rest_of_a_run_does_not_wait_for_the_line_the_model_hangs_on(fate):
    async def check():
        slow = asyncio.Event()
        translator, model, tracking = translator_for(delays={"привіт всім": slow})
        translator.LONGEST_WAIT_SECONDS = 0.05
        chat = Chat()
        hanging = chat.write("привіт всім")
        await asyncio.wait_for(say(translator, hanging, chat.write("я піду")), timeout=10)
        assert chat.posts == [("> I'll go", None)]
        if fate == "deleted":
            await translator.deleted([hanging.id])
        elif fate == "edited":
            await translator.edited(edit_of(hanging, "збір о 21:00"))
        slow.set()
        while translator._tasks:
            await asyncio.sleep(0)
        late = {"answered": [("> hi everyone", hanging)], "deleted": [], "edited": [("> rally at 21:00", hanging)]}
        assert chat.posts[1:] == late[fate]
        assert len(tracking.calls) == 1 + len(late[fate])
        # The late one is followed like any other.
        await translator.deleted([hanging.id])
        assert [post.deleted for post in chat.bot_messages] == [False] + [True] * len(late[fate])

    asyncio.run(check())


def test_a_run_the_model_is_slow_with_as_a_whole_still_gets_one_post():
    async def check():
        slow = asyncio.Event()
        translator, _, _ = translator_for(delays={"привіт всім": slow, "я піду": slow})
        translator.LONGEST_WAIT_SECONDS = 0.01
        chat = Chat()
        waiting = asyncio.create_task(say(translator, chat.write("привіт всім"), chat.write("я піду")))
        await asyncio.sleep(0.15)
        assert chat.posts == []
        slow.set()
        await waiting
        assert chat.posts == [("> hi everyone\n> I'll go", None)]

    asyncio.run(check())


def test_of_two_lines_the_model_is_slow_with_the_first_ready_one_does_not_wait_for_the_other():
    async def check():
        slow, slower, hangs = asyncio.Event(), asyncio.Event(), asyncio.Event()
        delays = {"привіт всім": slow, "я піду": slower, "збір о 20:00": hangs}
        translator, _, tracking = translator_for(delays=delays)
        translator.LONGEST_WAIT_SECONDS = 0.01
        chat = Chat()
        lines = [chat.write(text) for text in delays]
        waiting = asyncio.create_task(say(translator, *lines))
        await asyncio.sleep(0.15)
        assert chat.posts == []
        # Late already: from here each is posted once it is there, also after the first of them.
        translator.LONGEST_WAIT_SECONDS = 60
        posts = [("> hi everyone", lines[0]), ("> I'll go", lines[1]), ("> rally at 20:00", lines[2])]
        for count, event in enumerate((slow, slower, hangs), start=1):
            event.set()
            async with asyncio.timeout(10):
                while len(tracking.calls) < count:
                    await asyncio.sleep(0)
            assert chat.posts == posts[:count]
        await waiting
        assert translator._runs == {}

    asyncio.run(check())


def test_a_post_does_not_pass_for_part_of_the_one_the_bot_has_just_sent():
    async def check():
        slow = asyncio.Event()
        translator, model, _ = translator_for(delays={"привіт всім": slow})

        class Lagging(Chat):
            """Discord tells the bot about its own post only later."""

            def _post(self, kwargs, reply_to=None):
                known = self.last_message_id
                sent = super()._post(kwargs, reply_to)
                self.last_message_id = known
                return sent

        chat = Lagging()
        first, second = chat.write("привіт всім"), chat.write("я піду", author=11)
        waiting = asyncio.create_task(say(translator, first, second))
        while len(model.asked) < 2:
            await asyncio.sleep(0)
        slow.set()
        await waiting
        assert chat.posts == [("> hi everyone", first), ("> I'll go", second)]

    asyncio.run(check())


def test_a_line_the_model_fails_on_is_left_out_quietly():
    async def check():
        lines = {**LINES, "я піду": TranslationUnavailableError("down"), "збір о 20:00": RuntimeError("bug")}
        translator, _, tracking = translator_for(lines=lines)
        chat = Chat()
        hello, failing = chat.write("привіт всім"), chat.write("я піду")
        await say(translator, hello, failing, chat.write("збір о 20:00"))
        # Right under "збір о 20:00" it would read as the translation of that.
        assert chat.posts == [("> hi everyone", hello)]
        assert len(tracking.calls) == 1 and failing.reactions == []
        await say(translator, chat.write("я піду"))
        assert len(chat.posts) == 1

    asyncio.run(check())


def test_a_post_discord_refuses_does_not_stop_the_next_one():
    async def check():
        translator, _, tracking = translator_for()
        chat = Chat()

        async def refuse(**_):
            raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "Missing Permissions")

        send, chat.send = chat.send, refuse
        await say(translator, chat.write("привіт всім"))
        assert chat.posts == [] and tracking.calls == [] and translator._runs == {}
        chat.send = send
        await say(translator, chat.write("я піду"))
        assert chat.posts == [("> I'll go", None)]

    asyncio.run(check())


# ------------------------------------------------------------------ channels left out


def test_nothing_is_translated_in_a_channel_left_out_nor_in_its_threads():
    async def check():
        translator, model, _ = translator_for(translation_skip_channels=frozenset({7}))
        left_out, thread, open_thread = Chat(id=7), Chat(id=70, parent_id=7), Chat(id=80, parent_id=8)
        for chat in (left_out, thread, open_thread):
            await say(translator, chat.write("привіт всім"))
        assert left_out.posts == thread.posts == []
        assert open_thread.posts == [("> hi everyone", None)] and model.asked == ["привіт всім"]
        assert await translator.with_translation("Сьогодні о 20:00.", left_out.write("коли?")) == "Сьогодні о 20:00."

    asyncio.run(check())


# ------------------------------------------------------------------ deleted and edited messages


def test_a_deleted_message_takes_its_translation_with_it():
    async def check():
        translator, _, _ = translator_for()
        chat = Chat()
        first, second = chat.write("привіт всім"), chat.write("хто йде на ведмедя?")
        await say(translator, first, second)
        [post] = chat.bot_messages
        await translator.deleted([first.id])
        assert [edit["content"] for edit in post.edits] == ["> who's going to the bear?"] and not post.deleted
        # An edit shows the link previews again unless it is told not to.
        assert post.edits[0]["suppress"] is True and post.edits[0]["allowed_mentions"].users is False
        await translator.deleted([second.id])
        assert post.deleted and translator._parts == {} and translator._posts == {}

    asyncio.run(check())


def test_a_purge_removes_the_posts_of_several_members_once_each():
    async def check():
        translator, _, _ = translator_for()
        chat = Chat()
        messages = [chat.write("привіт всім"), chat.write("я піду"), chat.write("збір о 20:00", author=11)]
        await say(translator, *messages)
        mine, theirs = chat.bot_messages
        # The purge took one of the bot's own posts as well: nothing is left to do for it.
        await translator.deleted({*(message.id for message in messages), theirs.id})
        assert mine.deleted and mine.edits == [] and not theirs.deleted and theirs.edits == []

    asyncio.run(check())


def test_a_message_deleted_before_its_translation_is_posted_is_not_quoted():
    async def check():
        slow = asyncio.Event()
        translator, model, _ = translator_for(delays={"я піду": slow})
        chat = Chat()
        kept, regretted = chat.write("привіт всім"), chat.write("я піду")
        waiting = asyncio.create_task(say(translator, kept, regretted))
        while len(model.asked) < 2:
            await asyncio.sleep(0)
        await translator.deleted([regretted.id])
        slow.set()
        await waiting
        assert [text for text, _ in chat.posts] == ["> hi everyone"]

    asyncio.run(check())


def test_a_message_deleted_while_its_translation_is_being_posted_is_still_removed():
    async def check():
        translator, _, _ = translator_for()
        chat = Chat()
        message, posting, go_on = chat.write("привіт всім"), asyncio.Event(), asyncio.Event()
        send = chat.send

        async def slow_send(**kwargs):
            posting.set()
            await go_on.wait()
            return await send(**kwargs)

        chat.send = slow_send
        waiting = asyncio.create_task(say(translator, message))
        await posting.wait()
        deleting = asyncio.create_task(translator.deleted([message.id]))
        await asyncio.sleep(0)
        go_on.set()
        await asyncio.gather(waiting, deleting)
        assert chat.bot_messages[0].deleted

    asyncio.run(check())


def test_an_edited_message_changes_only_its_own_line():
    async def check():
        translator, model, _ = translator_for()
        chat = Chat()
        hello, rally = chat.write("привіт всім"), chat.write("збір о 20:00")
        await say(translator, hello, rally)
        [post] = chat.bot_messages
        # A link preview arrives as an edit with the same words: nothing is asked again.
        await translator.edited(edit_of(rally, "збір о 20:00"))
        assert len(model.asked) == 2 and post.edits == []
        # Two edits in a row are one translation.
        await asyncio.gather(
            translator.edited(edit_of(rally, "я піду")), translator.edited(edit_of(rally, "збір о 21:00"))
        )
        assert model.asked[2:] == ["збір о 21:00"]
        assert [edit["content"] for edit in post.edits] == ["> hi everyone\n> rally at 21:00"]
        # Not a message the bot translated.
        await translator.edited(edit_of(chat.write("..."), "збір о 21:00"))
        assert len(model.asked) == 3

    asyncio.run(check())


@pytest.mark.parametrize("change", ["👍", "thanks", "!rank", "я піду"])
def test_an_edit_that_leaves_nothing_to_translate_removes_the_translation(change):
    async def check():
        # The last one is a model that fails: an outdated time is worse than no translation.
        lines = {**LINES, "я піду": TranslationUnavailableError("down")}
        translator, _, _ = translator_for(lines=lines)
        chat = Chat()
        message = chat.write("збір о 20:00")
        await say(translator, message)
        await translator.edited(edit_of(message, change))
        assert chat.bot_messages[0].deleted
        # Words again: a new post, which points at its message once the chat has moved on.
        await translator.edited(edit_of(message, "збір о 21:00"))
        assert chat.posts[1:] == [("> rally at 21:00", None)]
        await translator.edited(edit_of(message, "👍"))
        chat.write("ok", author=11)
        await translator.edited(edit_of(message, "збір о 20:00"))
        assert chat.posts[2:] == [("> rally at 20:00", message)]

    asyncio.run(check())


def test_a_message_edited_before_its_post_is_translated_as_it_is_now():
    async def check():
        slow = asyncio.Event()
        translator, model, _ = translator_for(delays={"збір о 20:00": slow})
        chat = Chat()
        message = chat.write("збір о 20:00")
        waiting = asyncio.create_task(say(translator, message))
        while not model.asked:
            await asyncio.sleep(0)
        editing = asyncio.create_task(translator.edited(edit_of(message, "збір о 21:00")))
        await asyncio.sleep(0)
        slow.set()
        await asyncio.gather(waiting, editing)
        assert [text for text, _ in chat.posts] == ["> rally at 21:00"]

    asyncio.run(check())


def test_a_translation_a_moderator_removed_does_not_come_back():
    async def check():
        translator, model, _ = translator_for()
        chat = Chat()
        message, noticed = chat.write("збір о 20:00"), chat.write("привіт всім", author=11)
        await say(translator, message, noticed)
        await translator.deleted([chat.bot_messages[1].id])
        await translator.edited(edit_of(noticed, "я піду"))
        assert len(model.asked) == 2 and len(chat.posts) == 2

        async def gone(**_):
            raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "Unknown Message")

        chat.bot_messages[0].edit = gone
        await translator.edited(edit_of(message, "збір о 21:00"))
        await translator.edited(edit_of(message, "збір о 20:00"))
        assert len(model.asked) == 3 and len(chat.posts) == 2 and translator._parts == {}

    asyncio.run(check())


def test_only_the_latest_messages_are_remembered():
    async def check():
        translator, _, _ = translator_for()
        translator.REMEMBERED_MESSAGES = 2
        chat = Chat()
        messages = []
        for _ in range(4):
            messages.append(chat.write("привіт всім"))
            await say(translator, messages[-1])
        assert list(translator._parts) == [message.id for message in messages[2:]] and len(translator._posts) == 2
        # An older one is no longer followed, and that is no error.
        await translator.deleted([messages[0].id])
        assert not chat.bot_messages[0].deleted

    asyncio.run(check())


# ------------------------------------------------------------------ long messages

PLAN = "Увага всім! " + "Бережіть прискорення й зелені амулети до другого дня. " * 14
PLAN_LINES = {
    PLAN: ("Ukrainian", {
        "English": "Attention everyone! " + "Save speedups and green charms until day two. " * 16,
        "Korean": "모두 주목! " + "둘째 날까지 가속과 부적을 아끼세요. " * 14,
    }),
}


def test_a_long_message_gets_the_beginning_of_each_translation_and_a_button_for_the_rest():
    async def check():
        translator, _, _ = translator_for("en,uk,ko", lines={**LINES, **PLAN_LINES})
        chat = Chat()
        plan = chat.write(PLAN)
        await say(translator, plan, chat.write("я піду"))
        # The short line after it is still whole, in a post of its own.
        (text, _), (short, reply) = chat.posts
        assert short == "> 🇬🇧 I'll go\n> 🇰🇷 내가 갈게" and reply is None
        english, korean = text.splitlines()
        assert english.startswith("> 🇬🇧 Attention everyone! Save speedups") and english.endswith("…")
        assert korean.startswith("> 🇰🇷 모두 주목!") and max(len(english), len(korean)) < EXCERPT + 12
        buttons = [item.item for item in chat.bot_messages[0].kwargs["view"].children]
        assert [(button.label, button.style) for button in buttons] == [
            ("Read in English", discord.ButtonStyle.secondary), ("한국어로 읽기", discord.ButtonStyle.secondary),
        ]
        assert buttons[0].custom_id == f"translation:read:en:{plan.id}"
        assert "view" not in chat.bot_messages[1].kwargs
        # Cut down to a short message, it needs neither the button nor the beginning.
        await translator.edited(edit_of(plan, "збір о 20:00"))
        [edit] = chat.bot_messages[0].edits
        assert edit["content"] == "> 🇬🇧 rally at 20:00\n> 🇰🇷 20시 집결" and edit["view"] is None

    asyncio.run(check())


def test_an_announcement_of_ordinary_length_stays_in_one_post():
    async def check():
        text = "\n".join(f"{hour}:00 збір біля замку" for hour in range(10, 24))
        english = "\n".join(f"{hour}:00 rally at the castle" for hour in range(10, 24))
        translator, _, _ = translator_for(lines={text: ("Ukrainian", {"English": english})})
        chat = Chat()
        await say(translator, chat.write(text))
        assert chat.posts == [("\n".join(f"> {line}" for line in english.splitlines()), None)]

    asyncio.run(check())


def test_a_run_too_long_for_one_post_is_split_between_its_messages():
    async def check():
        lines = {
            f"повідомлення {word}": ("Ukrainian", {"English": f"{word} " + "words " * 95}) for word in "абвгд"
        }
        translator, _, _ = translator_for(lines=lines)
        chat = Chat()
        await say(translator, *(chat.write(text) for text in lines))
        assert len(chat.posts) == 2 and all(len(text) <= CHUNK_LIMIT for text, _ in chat.posts)
        assert [reply for _, reply in chat.posts] == [None, None]
        assert [line[2] for text, _ in chat.posts for line in text.splitlines()] == list("абвгд")

    asyncio.run(check())


def test_the_button_of_an_old_announcement_is_understood_after_a_restart():
    async def check():
        template = ReadTranslationButton.__discord_ui_compiled_template__
        message_id = next(MESSAGE_IDS)
        for language in SERVER_LANGUAGES:
            custom_id = ReadTranslationButton(language, message_id).item.custom_id
            restored = await ReadTranslationButton.from_custom_id(None, None, template.fullmatch(custom_id))
            assert (restored.language, restored.message_id) == (language, message_id)
            assert len(custom_id) <= 100 and 0 < len(restored.item.label) <= 80
        assert set(READ_IN) == {language.code for language in SERVER_LANGUAGES}

    asyncio.run(check())


# ------------------------------------------------------------------ a full queue


def test_a_burst_waits_its_turn_instead_of_losing_lines():
    async def check():
        slow = asyncio.Event()
        lines = {f"рядок номер {number}": ("Ukrainian", {"English": f"line {number}"}) for number in range(20)}
        translator, model, _ = translator_for(lines=lines, delays=dict.fromkeys(lines, slow))
        chat = Chat()
        waiting = asyncio.create_task(say(translator, *(chat.write(text) for text in lines)))
        while len(model.asked) < translator.MAX_CONCURRENT_REQUESTS:
            await asyncio.sleep(0)
        await asyncio.sleep(0.02)
        assert len(model.asked) == translator.MAX_CONCURRENT_REQUESTS
        slow.set()
        await waiting
        assert chat.posts == [("\n".join(f"> line {number}" for number in range(20)), None)]

    asyncio.run(check())


@pytest.mark.parametrize("model_works", [True, False])
def test_a_line_that_waited_too_long_is_marked_only_while_the_model_works(model_works):
    async def check():
        first, hang = asyncio.Event(), asyncio.Event()
        lines = LINES if model_works else {**LINES, "я піду": TranslationUnavailableError("down")}
        translator, model, _ = translator_for(lines=lines, delays={"я піду": first, "збір о 20:00": hang})
        translator.LONGEST_QUEUE_SECONDS = 0.5
        # One place is left: "я піду" has it, "збір о 20:00" gets it next and keeps it.
        for _ in range(translator.MAX_CONCURRENT_REQUESTS - 1):
            await translator._requests.acquire()
        chat = Chat()

        async def not_allowed(_emoji):
            raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "Missing Permissions")

        message, silent = Chat(id=3).write("привіт всім"), Chat(id=4).write("привіт всім")
        silent.add_reaction = not_allowed
        ahead = [asyncio.create_task(say(translator, Chat(id=5).write("я піду"))),
                 asyncio.create_task(say(translator, Chat(id=6).write("збір о 20:00")))]
        while model.asked != ["я піду"]:
            await asyncio.sleep(0)
        waiting = asyncio.create_task(asyncio.wait_for(say(translator, message), timeout=10))
        waiting_too = asyncio.create_task(asyncio.wait_for(say(translator, silent), timeout=10))
        await asyncio.sleep(0.01)
        first.set()
        await asyncio.gather(waiting, waiting_too)
        assert message.reactions == ([GAVE_UP] if model_works else [])
        assert message.channel.posts == [] and "привіт всім" not in model.asked
        # The places in the queue were not lost to the messages that gave up.
        hang.set()
        await asyncio.gather(*ahead)
        for _ in range(translator.MAX_CONCURRENT_REQUESTS - 1):
            translator._requests.release()
        await say(translator, chat.write("привіт всім"))
        assert chat.posts == [("> hi everyone", None)]

    asyncio.run(check())


def test_the_bot_is_silent_when_the_model_hung_all_the_while_a_line_waited():
    async def check():
        hang = asyncio.Event()
        translator, model, _ = translator_for(delays={"я піду": hang})
        translator.LONGEST_QUEUE_SECONDS = 0.05
        await say(translator, Chat(id=4).write("збір о 20:00"))  # It worked until now.
        ahead = [asyncio.create_task(say(translator, Chat(id=10 + place).write("я піду")))
                 for place in range(translator.MAX_CONCURRENT_REQUESTS)]
        while len(model.asked) < 1 + translator.MAX_CONCURRENT_REQUESTS:
            await asyncio.sleep(0)
        message = Chat(id=3).write("привіт всім")
        await say(translator, message)
        assert message.reactions == [] and message.channel.posts == []
        hang.set()
        await asyncio.gather(*ahead)

    asyncio.run(check())


# ------------------------------------------------------------------ the text


def test_an_excerpt_is_one_line_and_leaves_no_markdown_open():
    text = "# План\n- перший день: ||таємниця " + "слово " * 60 + "||"
    head = excerpt(text)
    assert head.startswith("План - перший день: ||таємниця") and head.endswith("…||") and "\n" not in head
    assert excerpt("коротко\nй ясно") == "коротко\nй ясно"
    # The end of a sentence does not look like the end of the text.
    assert excerpt("Перше речення тут. " * 20).endswith(". …")


LONG_WORDS = "words " * 60


@pytest.mark.parametrize(("text", "end"), [
    (f"**{LONG_WORDS}** tail", "words…**"),
    (f"Use `KS2026` and `{LONG_WORDS}` tail", "words…`"),
    (f"__one ~~two {LONG_WORDS}~~__ tail", "words…~~__"),
    (f"***{LONG_WORDS}*** tail", "words…***"),
    (f"**one *two {LONG_WORDS}*** tail", "words…***"),
    (f"||one **two {LONG_WORDS}**|| tail", "words…**||"),
    (f"_{LONG_WORDS}_ tail", "words…_"),
    # Closed before the cut, or never.
    (f"**one** `two` {LONG_WORDS} **three** `four`", "words…"),
    (f"**one *two*** {LONG_WORDS} *three* **four**", "words…"),
    (f"**one {LONG_WORDS}", "words…"),
    # Not formatting: code, a list, the name of an alliance, a link, an escaped star.
    (f"```py\nx = 2 ** 3\n{LONG_WORDS}``` **three**", "words…```"),
    (f"`2**3 ~~` {LONG_WORDS} **three** ~~four~~", "words…"),
    (f"`2**3` **two {LONG_WORDS}** tail", "words…**"),
    (f"п`ять {LONG_WORDS} **three**", "words…"),
    (f"* one\n* two\n* {LONG_WORDS}\n* four", "words…"),
    (f"the_red_ones {LONG_WORDS} _three_", "words…"),
    (f"https://x.y/_a_b <:a_b:12> \\*one {LONG_WORDS} _three_ *four*", "words…"),
])
def test_a_cut_closes_what_it_leaves_open_and_nothing_else(text, end):
    head = excerpt(text)
    assert head.endswith(f" {end}") and len(head) < EXCERPT + 8


def test_a_flag_does_not_leave_a_heading_mark_behind_it():
    post, _ = write_translations([(1, [(ENGLISH, "# Plan\nday one"), (UKRAINIAN, "# План\nдень перший")])])
    assert post == "> 🇬🇧 Plan\n> day one\n> 🇺🇦 План\n> день перший"
    # One language: Discord still formats the quote.
    assert write_translations([(1, [(ENGLISH, "# Plan")])])[0] == "> # Plan"


def test_even_a_post_of_many_long_lines_fits_discord():
    translations = [(ENGLISH, "word " * 100), (UKRAINIAN, "слово " * 95), (KOREAN, "말 " * 200)]
    post, cut = write_translations((number, translations) for number in range(3))
    assert len(post) <= 2000 and len(cut) == 9
    narrow = quoted_chunks("\n".join("ab" for _ in range(900)))
    assert all(len(chunk) <= CHUNK_LIMIT for chunk in narrow)
