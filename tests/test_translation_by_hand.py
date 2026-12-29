"""Translations somebody asks for: Apps > Translate, ``!en`` and ``!t``, and the buttons under
the beginning of a long message."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import aiohttp
import discord
import pytest
from discord import app_commands
from discord.ext import commands

from handlers.chat_translation import ReadTranslationButton
from handlers.translation_handler import (
    ASK_ABOUT_PICTURE,
    CANNOT_TRANSLATE,
    NO_TEXT_IN_PICTURE,
    NO_WORDS,
    TranslationHandler,
)
from handlers.translation_text import MAX_CHUNKS, READ_IN
from services.translation_languages import language_by_code
from services.translation_service import TranslationUnavailableError, UnknownLanguageError
from tests.test_translation_handler_auto import (
    MESSAGE_IDS,
    FakeAccess,
    FakeChannel,
    FakeGuildConfig,
    FakeMessage,
    FakeTranslation,
    make_handler,
)

LINK = "https://discord.com/channels/1/2/3"


def written(text, **fields):
    """A message somebody else asks to have translated."""
    message = FakeMessage(text)
    message.author.display_name = "Leader"
    message.jump_url = LINK
    vars(message).update(fields)
    return message


class Press:
    """An interaction, and what the one who pressed got."""

    def __init__(self, locale="uk", channel=None):
        self.locale = locale
        self.user = SimpleNamespace(id=10, name="user", discriminator="0", display_name="User")
        self.guild, self.channel = SimpleNamespace(id=456), channel or FakeChannel()
        self.texts, self.sent, self.deferred = [], [], []
        self.response = SimpleNamespace(defer=self._defer)
        self.followup = SimpleNamespace(send=self._send)

    async def _defer(self, **kwargs):
        self.deferred.append(kwargs)

    async def _send(self, content=None, **kwargs):
        assert self.deferred == [{"ephemeral": True, "thinking": True}] and kwargs["ephemeral"] is True
        self.texts.append(content)
        self.sent.append(kwargs)


class Command:
    """The context of ``!en`` or ``!t``, written as a reply to ``original``."""

    def __init__(self, original=None, clean_prefix="!"):
        self.clean_prefix = clean_prefix
        self.author, self.guild = FakeMessage("").author, SimpleNamespace(id=456)
        self.channel = FakeChannel(referenced=original)
        self.message = SimpleNamespace(reference=SimpleNamespace(message_id=5) if original else None)
        # What it answered to the command itself, and after how long that disappears.
        self.answers = []

    def typing(self):
        return self.channel.typing()

    async def reply(self, content, *, mention_author, allowed_mentions, delete_after):
        assert mention_author is False and allowed_mentions.users is False
        self.answers.append((content, delete_after))


def embed_post(**fields):
    return written("", embeds=[discord.Embed(**fields)])


SCREENSHOT = SimpleNamespace(filename="mail.png", content_type="image/png")
PING = (
    discord.Embed(description="Until midnight")
    .add_field(name="Rules", value="No heroes")
    .add_field(name="\u200b", value="Bring infantry")
)
# What a bot sends that builds its messages of components.
LAYOUT = discord.components.Container({
    "type": 17,
    "components": [
        {"type": 10, "content": "**Rally tonight**"},
        {"type": 9, "components": [{"type": 10, "content": "Bring infantry"}],
         "accessory": {"type": 2, "style": 2, "label": "Join", "custom_id": "x"}},
    ],
}, None)
POLL = discord.Poll("When is the bear?", duration=timedelta(hours=1)).add_answer(text="20:00").add_answer(text="After dinner")
LINK_PREVIEW = discord.Embed.from_dict({"type": "article", "title": "Castle news"})


# ------------------------------------------------------------------ Apps > Translate


def test_a_private_translation_is_the_name_the_words_and_a_link():
    async def check():
        translation = FakeTranslation({"language": "English", "text": "Привіт, ралі о 20:00\nБеріть піхоту"})
        handler, tracking = make_handler(translation)
        press, message = Press("uk"), written("Hello, rally at 20:00\nBring infantry")
        message.author.display_name = "[KOR] *Henri*"
        await handler._handle_translate_message_menu(press, message)
        assert translation.calls == [(message.content, "Ukrainian")]
        assert press.texts == ["-# [KOR] \\*Henri\\*\n> Привіт, ралі о 20:00\n> Беріть піхоту"]
        [sent] = press.sent
        assert "embed" not in sent and sent["suppress_embeds"] is True and sent["allowed_mentions"].users is False
        [link] = sent["view"].children
        assert (link.label, link.url) == ("До оригіналу", LINK)
        assert (tracking.calls[0]["translation_type"], tracking.calls[0]["target_language"]) == (
            "context_menu", "Ukrainian",
        )

        english = Press("en-GB")
        await handler._handle_translate_message_menu(english, message)
        assert english.sent[0]["view"].children[0].label == "Go to message"

    asyncio.run(check())


@pytest.mark.parametrize(("post", "read"), [
    (embed_post(title="New gift code", description="41 of 44 accounts"), "**New gift code**\n41 of 44 accounts"),
    (written("Castle Battle starts", embeds=[PING]),
     "Castle Battle starts\nUntil midnight\n**Rules**\nNo heroes\nBring infantry"),
    # The preview of a link is not what the member wrote, unless there is nothing else.
    (written("Read this please https://x.y", embeds=[LINK_PREVIEW]), "Read this please https://x.y"),
    (written("https://x.y", embeds=[LINK_PREVIEW]), "**Castle news**"),
    (written("", components=[LAYOUT]), "**Rally tonight**\nBring infantry"),
    (written("", message_snapshots=[SimpleNamespace(content="", embeds=[discord.Embed(title="Forwarded news")])]),
     "**Forwarded news**"),
    (written("", poll=POLL), "When is the bear?\n20:00\nAfter dinner"),
    (written("Please vote", poll=POLL), "Please vote\nWhen is the bear?\n20:00\nAfter dinner"),
])
def test_the_embeds_and_the_poll_of_any_message_are_read(post, read):
    async def check():
        translation = FakeTranslation({"language": "English", "text": "Переклад"})
        handler, _ = make_handler(translation)
        await handler._handle_translate_message_menu(Press(), post)
        command = Command(post)
        await handler._handle_translate_to_language(command, "Ukrainian")
        assert translation.calls == [(read, "Ukrainian")] * 2
        assert post.replies[0]["content"] == "> Переклад" and command.answers == []

    asyncio.run(check())


def test_chat_translation_leaves_embeds_alone():
    translation = FakeTranslation({"language": "Spanish", "text": "x"})
    handler, _ = make_handler(translation)
    asyncio.run(handler._handle_auto_translation(embed_post(title="Nuevo código de regalo")))
    assert translation.calls == []


@pytest.mark.parametrize(("post", "ai_replies", "sentence"), [
    (written("😀 https://x.y"), True, NO_WORDS),
    (written("", attachments=[SCREENSHOT]), False, NO_TEXT_IN_PICTURE),
    # A server where the bot answers in the chat can ask it about the picture.
    (written("", attachments=[SCREENSHOT]), True, ASK_ABOUT_PICTURE),
    (written("", attachments=[SimpleNamespace(filename="battle.replay", content_type=None)]), True, NO_WORDS),
])
def test_a_message_without_words_is_told_why(post, ai_replies, sentence):
    async def check():
        translation = FakeTranslation()
        config = FakeGuildConfig(use_random_replies=ai_replies, translation_languages="en,uk")
        handler, _ = make_handler(translation, guild_config=config)
        handler._image_loader = object()
        for locale, expected in (("en-US", sentence[0]), ("uk", sentence[1])):
            press = Press(locale)
            await handler._handle_translate_message_menu(press, post)
            assert press.texts == [expected]
        command = Command(post)
        await handler._handle_translate_to_english(command)
        assert command.answers == [("\n".join(sentence), 15)]
        assert translation.calls == [] and post.replies == []

    asyncio.run(check())


def test_a_message_in_the_readers_own_language_gets_one_sentence():
    async def check():
        handler, _ = make_handler(FakeTranslation({"language": "x", "text": "same words"}))
        for locale, sentence in (("en-US", "This is already in English."), ("uk", "Це вже українською.")):
            press = Press(locale)
            await handler._handle_translate_message_menu(press, written("Same  words"))
            assert press.texts == [sentence]

    asyncio.run(check())


@pytest.mark.parametrize("error", [TranslationUnavailableError("down"), RuntimeError("bug")])
def test_a_translation_that_fails_says_what_to_do(error):
    async def check():
        handler, _ = make_handler(FakeTranslation(error=error), languages="uk")
        for locale, title, text in (
            ("en-US", "I can't translate right now", "Try again in a minute."),
            ("uk", "Зараз не можу перекласти", "Спробуйте ще раз за хвилину."),
        ):
            press = Press(locale)
            await handler._handle_translate_message_menu(press, written("Hola a todos"))
            embed = press.sent[0]["embed"]
            assert (embed.title, embed.description) == (title, text)
        command = Command(written("Hola a todos"))
        await handler._handle_translate_to_language(command, "Polish")
        assert command.answers == [("\n".join(CANNOT_TRANSLATE), 15)]

    asyncio.run(check())


def test_five_messages_in_a_row_can_be_translated():
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    TranslationHandler(FakeTranslation(), SimpleNamespace(), bot).register_commands()
    menu = bot.tree.get_command("Translate", type=discord.AppCommandType.message)
    [check] = menu.checks

    async def press(times):
        interaction = SimpleNamespace(
            user=SimpleNamespace(id=1), guild_id=2, created_at=discord.utils.utcnow(), extras={}, command=menu
        )
        for _ in range(times):
            assert await discord.utils.maybe_coroutine(check, interaction)

    asyncio.run(press(5))
    with pytest.raises(app_commands.CommandOnCooldown) as refused:
        asyncio.run(press(1))
    assert (refused.value.cooldown.rate, refused.value.cooldown.per) == (5, 30.0)


# ------------------------------------------------------------------ the button under a long message


def test_the_button_opens_the_whole_text_privately_also_after_a_restart():
    async def check():
        whole = "\n".join(f"Day {day}: save speedups and green charms" for day in range(120))
        translation = FakeTranslation({"language": "Korean", "text": whole})
        # Another handler than the one that posted the button.
        handler, tracking = make_handler(translation)
        bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
        handler._bot = bot
        handler.register_commands()
        plan = written("전체 계획")
        press = Press("uk", FakeChannel(referenced=plan))
        custom_id = f"translation:read:en:{plan.id}"
        [(template, button_class)] = [
            (template, item) for template, item in bot._connection._view_store._dynamic_items.items()
            if template.fullmatch(custom_id)
        ]
        button = await button_class.from_custom_id(press, None, template.fullmatch(custom_id))
        await button.callback(press)
        assert press.channel.fetches == [plan.id] and translation.calls == [("전체 계획", "English")]
        assert 1 < len(press.texts) <= MAX_CHUNKS and all(len(text) <= 2000 for text in press.texts)
        assert press.texts[0].startswith("-# Leader\n> Day 0: save")
        lines = [line.removeprefix("> ") for text in press.texts for line in text.splitlines()[text.startswith("-#"):]]
        assert lines == whole.splitlines()
        assert ["view" in sent for sent in press.sent] == [False] * (len(press.texts) - 1) + [True]
        # Reading the rest of a translation is not one more translation.
        assert tracking.calls == []

    asyncio.run(check())


def test_the_button_of_a_deleted_message_does_not_end_in_silence():
    async def check():
        handler, _ = make_handler()
        response = SimpleNamespace(status=404, reason="x")
        for error, title in (
            (discord.NotFound(response, "Unknown Message"), "This message was deleted"),
            (discord.Forbidden(response, "Missing Access"), "I can't translate right now"),
            (aiohttp.ClientError(), "I can't translate right now"),
        ):
            press = Press("en-US")

            async def fail(_id, error=error):
                raise error

            press.channel.fetch_message = fail
            await handler._open_translation(press, next(MESSAGE_IDS), language_by_code("en"))
            assert press.sent[0]["embed"].title == title

    asyncio.run(check())


def test_the_button_says_in_its_own_language_what_it_opens():
    assert READ_IN["en"] == "Read in English" and READ_IN["uk"] == "Читати українською"
    button = ReadTranslationButton(language_by_code("uk"), next(MESSAGE_IDS)).item
    assert button.label == "Читати українською" and button.style is discord.ButtonStyle.secondary


# ------------------------------------------------------------------ !en and !t


def test_the_commands_answer_the_translated_message_with_a_quote():
    async def check():
        translation = FakeTranslation({"language": "Polish", "text": "Bear at 20:00,\neveryone ready?"})
        handler, tracking = make_handler(translation)
        original = written("Niedźwiedź o 20:00, wszyscy gotowi?")
        command = Command(original)
        await handler._handle_translate_to_english(command)
        [reply] = original.replies
        assert reply["content"] == "> Bear at 20:00,\n> everyone ready?" and "embed" not in reply
        assert reply["mention_author"] is False and reply["allowed_mentions"].users is False
        assert command.answers == [] and command.channel.sent == []
        assert (tracking.calls[0]["target_language"], tracking.calls[0]["translation_type"]) == ("en", "command")

        await handler._handle_translate_to_language(command, "Spanish")
        assert translation.calls[-1] == (original.content, "Spanish") and len(original.replies) == 2

    asyncio.run(check())


def test_a_long_command_translation_goes_on_below_and_leaves_with_its_original():
    async def check():
        handler, _ = make_handler(FakeTranslation({"language": "Polish", "text": "every line of the plan\n" * 200}))
        original, posts = written("Cały plan"), []
        command = Command(original)

        async def post(**kwargs):
            posts.append(SimpleNamespace(deleted=False, **kwargs))

            async def delete(sent=posts[-1]):
                sent.deleted = True

            posts[-1].delete = delete
            return posts[-1]

        original.reply = command.channel.send = post
        await handler._handle_translate_to_english(command)
        assert len(posts) == 3 and all(sent.suppress_embeds and not sent.allowed_mentions.users for sent in posts)
        await handler._translator.deleted([original.id])
        assert all(sent.deleted for sent in posts)

    asyncio.run(check())


def test_every_mistake_is_one_line_that_goes_away_in_the_languages_of_the_server():
    async def check():
        def gone(_id):
            raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "Unknown Message")

        lost = Command(written("x"))
        lost.channel.fetch_message = gone
        unknown = FakeTranslation(error=UnknownLanguageError("klingonish"))
        same = FakeTranslation({"language": "English", "text": "see you there"})
        polish = FakeTranslation({"language": "Polish", "text": "Cześć wszystkim"})
        for translation, command, target, english, ukrainian in (
            (None, Command(), None, "Reply to a message with `!en` or `!t Spanish`.",
             "Дайте відповідь на повідомлення: `!en` або `!t Spanish`."),
            (unknown, Command(written("Hola a todos")), "`kling`onish`", "I don't know the language `klingonish`.",
             "Не знаю мови `klingonish`."),
            (same, Command(written("See you there")), None, "This is already in English.", "Це вже англійською."),
            (polish, Command(written("cześć wszystkim")), "Polish", "This is already in that language.",
             "Це вже цією мовою."),
            (None, lost, None, "I can't see that message. It may be deleted.",
             "Не бачу того повідомлення. Можливо, його видалили."),
        ):
            for languages, expected in (("en,uk", f"{english}\n{ukrainian}"), ("en,ko", english), ("", english)):
                command.answers.clear()
                handler, _ = make_handler(translation, languages=languages)
                if target is None:
                    await handler._handle_translate_to_english(command)
                else:
                    await handler._handle_translate_to_language(command, target)
                assert command.answers == [(expected, 15)]

    asyncio.run(check())


def test_a_refused_note_is_no_error_and_banned_members_get_nothing():
    async def check():
        handler, _ = make_handler(access=FakeAccess(banned={10}))
        command = Command()
        await handler._handle_translate_to_english(command)
        assert command.answers == []

        async def refuse(*_, **__):
            raise discord.Forbidden(SimpleNamespace(status=403, reason="x"), "Missing Permissions")

        handler, _ = make_handler()
        command.reply = refuse
        await handler._handle_translate_to_english(command)

    asyncio.run(check())


def test_translation_by_hand_works_in_a_channel_left_out():
    async def check():
        config = FakeGuildConfig()
        config.settings.translation_skip_channels = frozenset({789})
        translation = FakeTranslation({"language": "Spanish", "text": "Hi friends"})
        handler, _ = make_handler(translation, guild_config=config)
        message = written("Hola amigos")
        await handler._handle_auto_translation(message)
        assert translation.calls == []
        press = Press("en-US")
        await handler._handle_translate_message_menu(press, message)
        await handler._handle_translate_to_english(Command(message))
        assert press.texts == ["-# Leader\n> Hi friends"] and message.replies[0]["content"] == "> Hi friends"

    asyncio.run(check())
