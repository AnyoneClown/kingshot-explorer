"""Chat translation and AI replies where they used to go wrong: rate limits, half-usable
answers, forwarded messages, replies to a translation, channels the bot only reads."""

import asyncio
import io
import json
import time
from datetime import datetime, UTC
from types import SimpleNamespace

import anthropic
import discord
import httpx2
import openai
import pytest
from anthropic import AsyncAnthropic
from PIL import Image

import main
import worker
from handlers.chat_actions import make_player_card_tool
from services.chat_images import render_image
from services.chat_prompts import split_reaction
from services.chat_tools import ChatTool, ChatToolRegistry, ToolContext, make_knowledge_search_tool
from services.kingshot_rag_service import KingshotRAGService
from services.llm_client import ClaudeLLM, FallbackLLM, LLMResponse, ProviderHealth
from services.translation_service import (
    TranslationService,
    TranslationUnavailableError,
    looks_clearly_english,
    needs_no_translation,
    normalize_text,
    protect_markup,
    restore_markup,
    usable_translation,
)
from tests.test_chat_actions import a_card, chat_message, context_for, player_handler
from tests.test_chat_actions import run as run_tool
from tests.test_chatbot_service import make_service, tool_call, tool_message
from tests.test_kingshot_rag_service import FakeClient as EmbeddingClient
from tests.test_kingshot_rag_service import FakeDB
from tests.test_llm_client import StubLLM, ask
from tests.test_translation_handler_auto import (
    BOT_USER, FakeChannel, FakeChatbot, FakeMessage, FakeTranslation, FakeTyping, make_handler,
)

SPANISH = {"language": "Spanish", "text": "Attack at five"}
ANSWER = json.dumps({"language": "Spanish", "translations": [{"language": "English", "text": "Attack at five"}]})


def posted(content, **fields):
    """A message of the bot's as Discord returns it with a reply to it."""
    return SimpleNamespace(author=BOT_USER, content=content, clean_content=content, **fields)


# ------------------------------------------------------------------ providers


def test_a_rate_limited_claude_hands_over_at_once():
    """With the real SDK: it must not sleep for the ``retry-after`` it was given."""

    async def check():
        asked = []

        def refuse(request):
            asked.append(request)
            error = {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}
            return httpx2.Response(429, headers={"retry-after": "20"}, json=error)

        client = AsyncAnthropic(
            api_key="x", max_retries=0, http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(refuse))
        )
        health = ProviderHealth("Claude")
        llm = FallbackLLM([ClaudeLLM(client, "claude-haiku-5-5", health=health), StubLLM("nvidia", ["hi"])])
        started = time.monotonic()
        response = await llm.complete(system="s", user="u", max_tokens=5)
        assert (response.text, len(asked)) == ("hi", 1) and time.monotonic() - started < 2
        assert 15 < health.paused_for_seconds <= 20

    asyncio.run(check())


def test_the_bot_and_the_worker_leave_no_retries_to_the_claude_sdk():
    for module in (main, worker):
        source = open(module.__file__, encoding="utf-8").read()
        call = source[source.index("AsyncAnthropic(\n" if module is main else "AsyncAnthropic(api_key"):][:260]
        assert "max_retries=0" in call


def test_a_provider_that_hangs_is_given_up_on():
    class Hanging(StubLLM):
        async def complete(self, **_):
            await asyncio.Event().wait()

    health = ProviderHealth("Claude")
    llm = FallbackLLM([Hanging("claude", [], health), StubLLM("nvidia", ["hi"])], timeout_seconds=0.01)
    assert ask(llm).text == "hi" and health.reason == "TimeoutError"


def test_an_unusable_answer_is_asked_of_the_next_provider():
    prose = "Sure! Here is the translation: Attack at five"
    claude, nvidia = StubLLM("claude", [prose]), StubLLM("nvidia", [ANSWER])
    service = TranslationService(FallbackLLM([claude, nvidia], usable=usable_translation))
    result = asyncio.run(service.translate_to_english("Ataquen a las cinco"))
    assert result == {"language": "Spanish", "text": "Attack at five"}

    both = FallbackLLM([StubLLM("claude", [prose]), StubLLM("nvidia", [prose])], usable=usable_translation)
    with pytest.raises(TranslationUnavailableError):
        asyncio.run(TranslationService(both).translate_to_english("Ataquen a las cinco"))
    # Cut off at the length limit: the service asks again with a larger one, of the same model.
    assert usable_translation(LLMResponse(prose, "length", "claude", "m"))


def test_a_raw_line_break_inside_the_answer_is_readable():
    raw = ANSWER.replace("Attack at five", "Attack\nat five")
    service = TranslationService(StubLLM("claude", [raw]))
    assert asyncio.run(service.translate_to_english("Ataquen a las cinco"))["text"] == "Attack\nat five"


def test_an_answer_older_than_the_failure_does_not_end_the_pause():
    clock = [100.0]
    health = ProviderHealth("Claude", clock=lambda: clock[0])
    started = health.started()
    clock[0] += 5
    response = httpx2.Response(402, request=httpx2.Request("POST", "https://x"))
    health.record_failure(anthropic.PaymentRequiredError("no credit", response=response, body=None))
    clock[0] += 1
    health.record_success(started)
    assert not health.available()
    clock[0] += 3600
    health.record_success(health.started())
    assert health.available() and health.reason is None


def test_an_error_inside_a_started_stream_is_retried():
    request = httpx2.Request("POST", "https://nim.invalid")
    busy = openai.APIError("Worker is busy", request, body={"code": 503, "message": "Worker is busy"})
    service, client = make_service([busy, busy, busy, '{"reply": "Hello!"}'])
    assert asyncio.run(service.generate_contextual_reply("hi", [], force_reply=True)) == "Hello!"
    wrong = openai.APIError("Bad input", request, body={"code": "422", "message": "Bad input"})
    service, client = make_service([wrong])
    assert asyncio.run(service.generate_contextual_reply("hi", [], force_reply=True)).is_fallback
    assert len(client.completions.calls) == 1


def test_lookups_of_one_step_run_together_and_answer_in_order():
    running, most = [0], [0]

    async def look_up(_context, arguments):
        running[0] += 1
        most[0] = max(most[0], running[0])
        await asyncio.sleep(0.01 if arguments["n"] == 1 else 0)
        running[0] -= 1
        return arguments["n"]

    tools = ChatToolRegistry([ChatTool("look_up", "x", {"type": "object"}, look_up)])
    calls = tool_message(*(tool_call("look_up", json.dumps({"n": n}), f"call_{n}") for n in (1, 2, 3)))
    service, client = make_service([calls, '{"reply": "done"}'], tools=tools, tool_model="tools", max_tool_calls_per_round=2)
    context = ToolContext(guild_id=1, channel_id=2, user_id=3)
    assert asyncio.run(service.generate_contextual_reply("hi", [], force_reply=True, tool_context=context)) == "done"
    results = [turn for turn in client.completions.calls[1]["messages"] if turn["role"] == "tool"]
    assert most == [2] and [turn["tool_call_id"] for turn in results] == ["call_1", "call_2", "call_3"]
    assert [json.loads(turn["content"]).get("data") for turn in results] == [1, 2, None]


# ------------------------------------------------------------------ the text of a message


def test_code_blocks_keep_their_columns():
    table = "Power:   now\n```\nName     Power\nAva      120\n```\nand   more"
    assert normalize_text(table) == "Power: now\n```\nName     Power\nAva      120\n```\nand more"


@pytest.mark.parametrize(("text", "masked", "link"), [
    ("ver (https://a.com/x) ya", "ver ([[1]]) ya", "https://a.com/x"),
    ("[aqui](https://a.com/x)", "[aqui]([[1]])", "https://a.com/x"),
    ("https://en.wikipedia.org/wiki/Bear_(trap).", "[[1]].", "https://en.wikipedia.org/wiki/Bear_(trap)"),
    ("**https://a.com/x**!", "**[[1]]**!", "https://a.com/x"),
    ("https://a.com/?q=1&b=2", "[[1]]", "https://a.com/?q=1&b=2"),
])
def test_a_link_ends_where_the_sentence_goes_on(text, masked, link):
    assert protect_markup(text) == (masked, [link])
    assert restore_markup(masked, [link]) == text


@pytest.mark.parametrize("text", ["to my", "am war", "on war", "are time", "so was", "my on time", "on a time"])
def test_short_foreign_phrases_of_english_looking_words_are_asked_about(text):
    assert not looks_clearly_english(text)


@pytest.mark.parametrize("text", ["let's go", "i am ready", "we are at war", "is it over", "time to go", "on my way"])
def test_everyday_english_still_costs_nothing(text):
    assert looks_clearly_english(text)


@pytest.mark.parametrize("text", ["jeje", "hihihi", "ㅠㅠ", "zzz", "rsrs", "ggwp"])
def test_noises_need_no_translation(text):
    assert needs_no_translation(text)


# ------------------------------------------------------------------ which messages are answered


def on_message(handler):
    events, commands = {}, []

    async def process_commands(message):
        commands.append(message.content)

    handler._bot = SimpleNamespace(
        user=BOT_USER, command_prefix="!", process_commands=process_commands,
        event=lambda function: events.setdefault(function.__name__, function),
        add_listener=lambda function, name: events.setdefault(name, function),
    )
    handler.register_events()
    return events["on_message"]


@pytest.mark.parametrize(("content", "translated"), [
    ("!!! Увага! Збір о 20:00", True), ("!Увага збір о 20:00", True), ("! увага збір", True),
    ("!t uk", False), ("!rank Ava", False), ("!8ball чи буде збір", False),
])
def test_an_announcement_that_starts_with_an_exclamation_mark_is_translated(content, translated):
    translation = FakeTranslation({"language": "Ukrainian", "text": "Attention!"})
    handler, _ = make_handler(translation)
    message = FakeMessage(content)
    asyncio.run(on_message(handler)(message))
    assert bool(translation.calls) == bool(message.replies) == translated


def test_a_forwarded_message_is_translated_and_seen():
    snapshot = SimpleNamespace(
        content="Ataquen a las cinco", embeds=[], stickers=[],
        attachments=[SimpleNamespace(id=5, filename="map.png", content_type="image/png", url="https://cdn/x", size=9)],
    )
    forward = SimpleNamespace(type=discord.MessageReferenceType.forward, message_id=99, resolved=None)
    message = FakeMessage("", reference=forward)
    message.message_snapshots, message.created_at = [snapshot], datetime(2026, 12, 21, tzinfo=UTC)
    handler, _ = make_handler(FakeTranslation(SPANISH))
    asyncio.run(handler._handle_auto_translation(message))
    assert message.replies[0]["content"] == "> Attack at five"
    # Not a reply: the message it points at is in another channel.
    asyncio.run(handler._handle_contextual_chat(message))
    assert message.channel.fetches == []

    class History(FakeChannel):
        def history(self, **_):
            async def messages():
                yield message
            return messages()

    question = FakeMessage("what does this say?", mentions=[BOT_USER], channel=History())
    [entry] = asyncio.run(handler._collect_conversation_context(question))
    assert entry["content"] == "Ataquen a las cinco" and [ref.name for ref in entry["media"]] == ["map.png"]


# The last one is how the bot used to write them: such posts are still in the chats.
TRANSLATIONS = [
    "> When do we start?\n>\n> Tell me", "> 🇬🇧 When?\n> 🇰🇷 언제?", "-# 🇬🇧 English\n> When?\n-# 🇰🇷 한국어\n> 언제?",
]


@pytest.mark.parametrize("translation", TRANSLATIONS)
def test_a_reply_to_a_translation_is_for_the_member_it_translates(translation):
    chatbot = FakeChatbot()
    handler, _ = make_handler(chatbot=chatbot)
    # Discord counts the author of the replied-to message as mentioned.
    reference = SimpleNamespace(message_id=5, resolved=posted(translation))
    reply = FakeMessage("in ten minutes, join please", mentions=[BOT_USER], reference=reference)
    asyncio.run(handler._handle_contextual_chat(reply))
    assert chatbot.calls == [] and reply.replies == []

    asked = FakeMessage("<@42> is this right?", mentions=[BOT_USER], reference=reference)
    asked.raw_mentions = [BOT_USER.id]
    own_words = FakeMessage("why?", author_id=11, reference=SimpleNamespace(message_id=6, resolved=posted("Rally at 20:00.")))
    for message in (asked, own_words):
        asyncio.run(handler._handle_contextual_chat(message))
        assert len(message.replies) == 1


def test_translations_do_not_fill_the_chat_history():
    when = datetime(2026, 12, 21, tzinfo=UTC)
    bot = SimpleNamespace(id=42, bot=True, display_name="Clown")
    entries = [SimpleNamespace(author=bot, content=text, clean_content=text, created_at=when)
               for text in (*TRANSLATIONS, "Rally at 20:00.")]

    class History(FakeChannel):
        def history(self, **_):
            async def messages():
                for entry in entries:
                    yield entry
            return messages()

    handler, _ = make_handler()
    handler._bot.user = bot
    history = asyncio.run(handler._collect_conversation_context(FakeMessage("hi", channel=History())))
    assert [entry["content"] for entry in history] == ["Rally at 20:00."]


@pytest.mark.parametrize("missing", ["send_messages", "read_message_history"])
def test_no_model_is_asked_where_the_bot_cannot_answer(missing):
    rights = dict(view_channel=True, send_messages=True, read_message_history=True)
    translation, chatbot = FakeTranslation(SPANISH), FakeChatbot()
    handler, _ = make_handler(translation, chatbot)
    for allowed in (False, True):
        message = FakeMessage("Ataquen a las cinco", mentions=[BOT_USER])
        permissions = discord.Permissions(**{**rights, missing: allowed})
        message.channel.guild = SimpleNamespace(me=object())
        message.channel.permissions_for = lambda me, permissions=permissions: permissions
        asyncio.run(handler._handle_auto_translation(message))
        asyncio.run(handler._handle_contextual_chat(message))
        assert len(translation.calls) == len(chatbot.calls) == int(allowed)


def test_a_refused_typing_indicator_does_not_cost_the_answer():
    class Refused(FakeTyping):
        async def __aenter__(self):
            raise discord.DiscordServerError(SimpleNamespace(status=503, reason="x"), "unavailable")

    channel = FakeChannel()
    channel.typing = Refused
    handler, _ = make_handler()
    message = FakeMessage("hi", mentions=[BOT_USER], channel=channel)
    asyncio.run(handler._handle_contextual_chat(message))
    assert message.replies[0]["content"] == "Sure thing."


# ------------------------------------------------------------------ what the model says and sees


@pytest.mark.parametrize("answer", [
    "REACTION: 🔥 Nice rally!", "REACTION: 🔥 — Nice rally!", "**REACTION: 🔥**\nNice rally!",
    "`REACTION: 🔥`\nNice rally!", "**Reaction:** 🔥\n\nNice rally!", "Nice rally!\nREACTION: 🔥",
])
def test_the_reaction_label_is_never_posted(answer):
    assert split_reaction(answer) == ("🔥", "Nice rally!")


def test_an_answer_without_a_reaction_stays_whole():
    assert split_reaction("REACTION: none") == (None, "")
    assert split_reaction("REACTION: Nice rally!") == (None, "Nice rally!")
    assert split_reaction("My reaction: wow\nreally") == (None, "My reaction: wow\nreally")


def photo(size, fmt="JPEG", **options):
    buffer = io.BytesIO()
    image = Image.new("RGB", size, (200, 40, 40))
    image.paste((40, 40, 200), (0, 0, size[0] // 2, size[1]))  # The left half is blue.
    image.save(buffer, fmt, **options)
    return buffer.getvalue()


def test_a_phone_photo_is_shown_the_right_way_up():
    exif = Image.Exif()
    exif[0x0112] = 6  # Turn a quarter clockwise to see it as it was taken.
    result = render_image(photo((400, 200), exif=exif), key="k", max_side=400)
    picture = Image.open(io.BytesIO(result.data))
    assert picture.size == (200, 400)
    assert picture.getpixel((100, 20))[2] > 150 and picture.getpixel((100, 380))[0] > 150


def test_a_picture_with_a_broken_note_about_its_side_is_still_shown():
    broken = photo((40, 20), "PNG", exif=b"Exif\x00\x00garbagegarbage")
    with pytest.raises(Exception):  # noqa: B017 - which one depends on Pillow
        Image.open(io.BytesIO(broken)).getexif()
    assert render_image(broken, key="k", max_side=400) is not None


def test_a_large_photo_is_shown_and_a_progressive_one_is_not_unpacked():
    size = (6000, 4000)  # 24 megapixels, an ordinary phone.
    assert Image.open(io.BytesIO(render_image(photo(size), key="k", max_side=768).data)).size == (768, 512)
    assert render_image(photo(size, progressive=True), key="k", max_side=768) is None
    assert render_image(photo(size, "PNG"), key="k", max_side=768) is None


def test_a_long_result_loses_its_last_entries_not_its_end():
    async def handler(_context, _arguments):
        return {
            "running": [{"title": f"Running {n}", "text": "x" * 80} for n in range(10)],
            "upcoming": [{"title": f"Upcoming {n}", "text": "x" * 80} for n in range(200)],
        }

    registry = ChatToolRegistry([ChatTool("calendar", "x", {"type": "object"}, handler)])
    raw = asyncio.run(registry.execute("calendar", {}, ToolContext(guild_id=1, channel_id=2, user_id=3)))
    result = json.loads(raw)
    assert result["ok"] is True and result["truncated"] is True and 6000 < len(raw) <= 9000
    assert len(result["data"]["running"]) == 10 and result["data"]["upcoming"][0]["title"] == "Upcoming 0"


def test_a_question_searched_twice_is_embedded_once():
    client = EmbeddingClient()
    row = dict(
        chunk_id="1", entity_id="1", entity_type="building", slug="x", name="Embassy", entity_data={},
        content="Embassy", metadata={}, source=None, distance=0.68,
    )
    tool = make_knowledge_search_tool(KingshotRAGService(FakeDB([row]), client))
    arguments = {"query": "governor gear", "entity_type": "building"}
    context = ToolContext(guild_id=1, channel_id=2, user_id=3)
    for _ in range(2):
        assert asyncio.run(tool.handler(context, arguments))["results"][0]["name"] == "Embassy"
    assert len(client.embeddings.calls) == 1


def test_a_player_card_goes_out_without_its_picture_where_files_are_not_allowed():
    message = chat_message(permissions=discord.Permissions(view_channel=True, send_messages=True, embed_links=True))
    message.channel.guild = SimpleNamespace(me=object())
    card = a_card()
    card.embed.set_image(url="attachment://player_card.png")
    context = context_for(message)
    run_tool(make_player_card_tool(player_handler(card)), {"player_id": "277720981"}, context)
    [post] = context.outbox.posts
    assert post.files == [] and post.embeds[0].image.url is None
