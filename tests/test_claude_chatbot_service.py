import asyncio
import json
from datetime import datetime, UTC
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from services.chat_tools import ChatTool, ChatToolRegistry, ToolContext
from services.chatbot_service import ChatReply, FallbackChatbotService
from services.claude_chatbot_service import ClaudeChatbotService
from services.llm_client import LLMError, LLMRefusalError, LLMUsageTracker, ProviderHealth

CHAT_MODEL = "claude-sonnet-5-5"
GATE_MODEL = "claude-haiku-5-5"
CONTEXT = ToolContext(guild_id=456, channel_id=789, user_id=1)
NOW = datetime(2026, 11, 27, 10, 5, tzinfo=UTC)


def text(value):
    return SimpleNamespace(type="text", text=value)


def thinking():
    return SimpleNamespace(type="thinking", thinking="", signature="sig")


def tool_use(name, arguments=None, call_id="toolu_1"):
    return SimpleNamespace(type="tool_use", name=name, input=arguments or {}, id=call_id)


def message(*blocks, stop_reason=None, **usage):
    if stop_reason is None:
        stop_reason = "tool_use" if any(block.type == "tool_use" for block in blocks) else "end_turn"
    return SimpleNamespace(
        content=list(blocks),
        stop_reason=stop_reason,
        usage=SimpleNamespace(
            input_tokens=usage.get("input_tokens", 100),
            output_tokens=usage.get("output_tokens", 20),
            cache_read_input_tokens=usage.get("cache_read", 0),
            cache_creation_input_tokens=usage.get("cache_write", 0),
        ),
    )


class FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def create(self, **kwargs):
        # The service keeps appending to its message list: keep what was sent this time.
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def make_registry(calls, *, fail=False):
    async def calendar(context, arguments):
        calls.append((context, arguments))
        if fail:
            raise RuntimeError("calendar is down")
        return {"kingdom": 795, "kvk": {"number": 21}}

    return ChatToolRegistry(
        [
            ChatTool(
                name="get_event_calendar",
                description="The kingdom's event calendar.",
                parameters={"type": "object", "properties": {}, "additionalProperties": False},
                handler=calendar,
            )
        ]
    )


def make_service(responses, **kwargs):
    messages = FakeMessages(responses)
    kwargs.setdefault("model", CHAT_MODEL)
    kwargs.setdefault("gate_model", GATE_MODEL)
    kwargs.setdefault("now_provider", lambda: NOW)
    return ClaudeChatbotService(SimpleNamespace(messages=messages), **kwargs), messages


def reply_to(service, content="when is the next kvk?", history=(), **kwargs):
    kwargs.setdefault("force_reply", True)
    return asyncio.run(service.generate_contextual_reply(content, list(history), **kwargs))


# ---------------------------------------------------------------- direct replies


def test_direct_reply_is_plain_text_from_the_chat_model():
    service, messages = make_service([message(thinking(), text("Friday, bring snacks."))])

    result = reply_to(service, history=[{"author": "Alice", "content": "bear trap soon"}], author="Bob")

    call = messages.calls[0]
    assert result == "Friday, bring snacks." and isinstance(result, ChatReply)
    assert result.is_fallback is False
    assert call["model"] == CHAT_MODEL
    assert call["output_config"] == {"effort": "low"}
    # Thinking stays on for the chat model (its depth follows effort), and nothing
    # Claude rejects is sent.
    assert not {"thinking", "temperature", "top_p", "tool_choice", "tools", "cache_control"} & call.keys()
    (system,) = call["system"]
    assert system["cache_control"] == {"type": "ephemeral"}
    assert "Write only the reply itself." in system["text"] and "JSON" not in system["text"]
    assert "You have tools for this server" not in system["text"]
    assert call["messages"] == [
        {
            "role": "user",
            "content": (
                "<recent_chat>\nAlice: bear trap soon\n</recent_chat>\n\n"
                "<latest_message from='Bob'>\nwhen is the next kvk?\n</latest_message>\n\n"
                "Current time: 2026-11-27 10:05 UTC"
            ),
        }
    ]


def test_long_reply_is_cut_at_the_configured_length():
    service, messages = make_service(
        [message(text("Rally at five. Bring your best heroes and full troops."))], max_chat_response_chars=50
    )

    result = reply_to(service)

    assert result == "Rally at five. Bring your best heroes and full…"
    assert "over 50 characters" in messages.calls[0]["system"][0]["text"]


def test_empty_mention_still_gets_an_answer():
    service, messages = make_service([message(text("You rang?"))])

    assert reply_to(service, content="  ") == "You rang?"
    assert "(a mention or reply with no text)" in messages.calls[0]["messages"][0]["content"]


def test_tool_loop_runs_the_tool_and_answers_from_its_result():
    tool_calls = []
    first = message(thinking(), tool_use("get_event_calendar"))
    service, messages = make_service(
        [first, message(text("KvK #21 is next for kingdom 795."))], tools=make_registry(tool_calls)
    )

    result = reply_to(service, tool_context=CONTEXT)

    asked, answered = messages.calls
    assert result == "KvK #21 is next for kingdom 795."
    assert tool_calls == [(CONTEXT, {})]
    expected_tools = [
        {
            "name": "get_event_calendar",
            "description": "The kingdom's event calendar.",
            "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
        }
    ]
    # Same tools and system prompt in every request of the loop, so the cache is reused.
    assert asked["tools"] == answered["tools"] == expected_tools
    assert asked["system"] == answered["system"]
    assert asked["cache_control"] == answered["cache_control"] == {"type": "ephemeral"}
    assert "You have tools for this server" in asked["system"][0]["text"]
    assert "tool_choice" not in asked and "tool_choice" not in answered
    # The assistant turn goes back exactly as it came, thinking block included.
    user, assistant, results = answered["messages"]
    assert user == asked["messages"][0]
    assert assistant == {"role": "assistant", "content": first.content}
    assert results["role"] == "user"
    (result_block,) = results["content"]
    assert result_block["type"] == "tool_result" and result_block["tool_use_id"] == "toolu_1"
    assert json.loads(result_block["content"]) == {"ok": True, "data": {"kingdom": 795, "kvk": {"number": 21}}}
    assert "is_error" not in result_block


def test_tool_results_of_one_step_go_back_in_one_message_and_failures_are_marked():
    service, messages = make_service(
        [
            message(
                tool_use("get_event_calendar", call_id="a"),
                tool_use("Get_Event_Calendar", call_id="b"),
                tool_use("get_event_calendar", call_id="c"),
            ),
            message(text("Could not check, sorry.")),
        ],
        tools=make_registry([], fail=True),
        max_tool_calls_per_round=2,
    )

    assert reply_to(service, tool_context=CONTEXT) == "Could not check, sorry."

    results = messages.calls[1]["messages"][-1]["content"]
    assert [block["tool_use_id"] for block in results] == ["a", "b", "c"]
    assert all(block["is_error"] is True for block in results)
    errors = [json.loads(block["content"])["error"] for block in results]
    assert "unavailable" in errors[0]
    # A wrong tool name is an error the model can correct, not a crash.
    assert "Unknown tool" in errors[1]
    assert "Too many tool calls" in errors[2]


def test_tool_loop_stops_offering_tools_after_the_last_round():
    service, messages = make_service(
        [
            message(tool_use("get_event_calendar", call_id="a")),
            message(tool_use("get_event_calendar", call_id="b")),
            message(text("Twice checked: KvK #21.")),
        ],
        tools=make_registry([]),
        max_tool_rounds=2,
    )

    assert reply_to(service, tool_context=CONTEXT) == "Twice checked: KvK #21."

    first, second, final = messages.calls
    assert "tool_choice" not in first and "tool_choice" not in second
    assert final["tool_choice"] == {"type": "none"}
    assert final["tools"] == first["tools"]


def test_no_tools_without_a_server_context():
    service, messages = make_service([message(text("hey"))], tools=make_registry([]))

    reply_to(service, content="hi bot")

    assert "tools" not in messages.calls[0]
    assert "You have tools for this server" not in messages.calls[0]["system"][0]["text"]


def test_refusal_and_empty_reply_are_raised_for_the_fallback_model():
    refused, _ = make_service([message(stop_reason="refusal")])
    empty, _ = make_service([message(thinking())])

    with pytest.raises(LLMRefusalError):
        reply_to(refused)
    with pytest.raises(LLMError):
        reply_to(empty)


def test_usage_of_every_request_is_recorded_and_summarised(caplog):
    tracker = LLMUsageTracker()
    service, _ = make_service(
        [
            message(tool_use("get_event_calendar"), input_tokens=50, output_tokens=30, cache_write=1500),
            message(text("KvK #21."), input_tokens=40, output_tokens=12, cache_read=1500),
        ],
        tools=make_registry([]),
        usage=tracker,
    )

    with caplog.at_level("INFO", logger="services.claude_chatbot_service"):
        reply_to(service, history=[{"author": "Alice", "content": "my secret plan"}], tool_context=CONTEXT)

    (usage,) = tracker.snapshot()
    assert (usage.model, usage.requests) == (CHAT_MODEL, 2)
    assert (usage.input_tokens, usage.output_tokens) == (90, 42)
    assert (usage.cache_read_tokens, usage.cache_write_tokens) == (1500, 1500)
    (summary,) = [record.getMessage() for record in caplog.records if "Claude chat summary" in record.getMessage()]
    assert "requests=2" in summary and "tools=get_event_calendar" in summary
    assert "cache_read_tokens=1500" in summary
    assert "secret plan" not in " ".join(record.getMessage() for record in caplog.records)


# ---------------------------------------------------------------- random replies


def test_random_reply_is_gated_by_the_small_model():
    service, messages = make_service([message(text("NO"))], tools=make_registry([]))

    result = reply_to(service, content="lol same", force_reply=False, tool_context=CONTEXT)

    assert result is None
    (gate,) = messages.calls
    assert gate["model"] == GATE_MODEL
    assert gate["thinking"] == {"type": "disabled"}
    assert gate["max_tokens"] <= 64


def test_random_reply_uses_a_json_answer_and_never_tools():
    answer = json.dumps({"should_reply": True, "reply": "Bear trap waits for no one.", "language": "English"})
    service, messages = make_service([message(text("Yes.")), message(text(answer))], tools=make_registry([]))

    result = reply_to(service, content="who is leading the rally today?", force_reply=False, tool_context=CONTEXT)

    gate, chat = messages.calls
    assert result == "Bear trap waits for no one." and result.language == "English"
    assert chat["model"] == CHAT_MODEL
    assert "tools" not in chat and "cache_control" not in chat
    assert chat["output_config"]["format"]["type"] == "json_schema"
    assert chat["output_config"]["format"]["schema"]["required"] == ["should_reply", "reply", "language"]
    assert "deciding whether to join the conversation uninvited" in chat["system"][0]["text"]


def test_random_reply_stays_silent_when_the_chat_model_declines():
    declined = json.dumps({"should_reply": False, "reply": "", "language": ""})
    service, _ = make_service([message(text("YES")), message(text(declined))])

    assert reply_to(service, content="ok thanks everyone", force_reply=False) is None


def test_random_reply_is_skipped_while_every_slot_is_busy():
    service, messages = make_service([], max_concurrent_requests=1)

    health = ProviderHealth("Claude")
    health.record_failure(TimeoutError())
    second = StubChat([])
    chat = FallbackChatbotService(service, second, health)

    async def run():
        await service._semaphore.acquire()
        return await chat.generate_contextual_reply("who wants to rally?", [])

    assert asyncio.run(run()) is None
    assert messages.calls == [] and second.calls == []
    # Claude was not asked: that is neither an answer nor a failure of it.
    assert health.reason == "TimeoutError"


def test_a_full_queue_is_not_counted_as_claude_failing():
    service, messages = make_service([], max_concurrent_requests=1)
    service.QUEUE_WAIT_SECONDS = 0.01
    health = ProviderHealth("Claude")
    chat = FallbackChatbotService(service, StubChat(["nvidia"] * 4), health)

    async def run():
        await service._semaphore.acquire()
        return [await chat.generate_contextual_reply("hello?", [], force_reply=True) for _ in range(4)]

    assert asyncio.run(run()) == ["nvidia"] * 4
    assert health.available() and health.reason is None


def test_direct_reply_gives_up_on_a_full_queue_so_the_fallback_can_answer():
    service, messages = make_service([], max_concurrent_requests=1)
    service.QUEUE_WAIT_SECONDS = 0.01

    async def run():
        await service._semaphore.acquire()
        await service.generate_contextual_reply("hello?", [], force_reply=True)

    with pytest.raises(LLMError):
        asyncio.run(run())
    assert messages.calls == []


# ---------------------------------------------------------------- fallback to the second service


class StubChat:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    async def generate_contextual_reply(self, message, conversation_context, **options):
        self.calls.append((message, conversation_context, options))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def out_of_credit():
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.PaymentRequiredError(
        "Your credit balance is too low", response=httpx2.Response(402, request=request), body=None
    )


def ask(service, **options):
    options.setdefault("force_reply", True)
    return asyncio.run(service.generate_contextual_reply("hi", [{"author": "A", "content": "x"}], **options))


def test_fallback_chat_answers_with_claude_and_passes_everything_through():
    claude, nvidia = StubChat(["from claude"]), StubChat([])
    service = FallbackChatbotService(claude, nvidia, ProviderHealth("Claude"))

    result = ask(
        service,
        reply_context={"author": "B", "content": "y"},
        tool_context=CONTEXT,
        author="Carol",
        attachments=["video"],
        allow_reaction=True,
        allow_reply=False,
        named=True,
    )

    assert result == "from claude" and nvidia.calls == []
    assert claude.calls == [
        (
            "hi",
            [{"author": "A", "content": "x"}],
            {
                "force_reply": True,
                "reply_context": {"author": "B", "content": "y"},
                "tool_context": CONTEXT,
                "author": "Carol",
                "attachments": ["video"],
                "allow_reaction": True,
                "allow_reply": False,
                "named": True,
            },
        )
    ]


def test_fallback_chat_moves_to_nvidia_when_the_credit_runs_out():
    now = [0.0]
    health = ProviderHealth("Claude", clock=lambda: now[0])
    claude = StubChat([out_of_credit(), "claude again"])
    nvidia = StubChat(["nvidia 1", "nvidia 2"])
    service = FallbackChatbotService(claude, nvidia, health)

    assert ask(service) == "nvidia 1"
    # Paused: Claude is not asked at all.
    assert ask(service) == "nvidia 2"
    assert len(claude.calls) == 1 and "credit balance" in health.reason
    assert claude.calls[0] == nvidia.calls[0]

    now[0] += 3601
    assert ask(service) == "claude again"
    assert health.reason is None


def test_fallback_chat_keeps_a_declined_random_reply_silent():
    claude, nvidia = StubChat([None]), StubChat([])
    service = FallbackChatbotService(claude, nvidia, ProviderHealth("Claude"))

    assert ask(service, force_reply=False) is None
    assert nvidia.calls == []


def test_fallback_chat_treats_a_refusal_as_one_unanswered_message():
    health = ProviderHealth("Claude")
    claude = StubChat([LLMRefusalError("declined")] * 4)
    nvidia = StubChat(["a", "b", "c", "d"])
    service = FallbackChatbotService(claude, nvidia, health)

    assert [ask(service) for _ in range(4)] == ["a", "b", "c", "d"]
    assert health.available() and len(claude.calls) == 4


def test_fallback_chat_does_not_swallow_cancellation():
    claude, nvidia = StubChat([asyncio.CancelledError()]), StubChat(["unused"])
    service = FallbackChatbotService(claude, nvidia, ProviderHealth("Claude"))

    with pytest.raises(asyncio.CancelledError):
        ask(service)
    assert nvidia.calls == []


def test_claude_failure_inside_the_real_service_reaches_nvidia():
    health = ProviderHealth("Claude")
    claude, _ = make_service([out_of_credit()])
    nvidia = StubChat(["nvidia answers"])
    service = FallbackChatbotService(claude, nvidia, health)

    assert ask(service) == "nvidia answers"
    assert not health.available()
