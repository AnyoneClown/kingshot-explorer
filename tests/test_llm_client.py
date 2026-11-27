import asyncio
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from services.llm_client import (
    BILLING_PAUSE_SECONDS,
    CLAUDE,
    NVIDIA,
    ClaudeLLM,
    FallbackLLM,
    LLMClient,
    LLMRefusalError,
    LLMResponse,
    LLMUnavailableError,
    LLMUsage,
    LLMUsageTracker,
    NvidiaLLM,
    ProviderHealth,
    classify_claude_failure,
)


def claude_error(cls, status, *, message="boom", error_type=None, headers=None):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    body = {"type": "error", "error": {"type": error_type or "error", "message": message}}
    return cls(message, response=httpx2.Response(status, request=request, headers=headers), body=body)


def text_block(text):
    return SimpleNamespace(type="text", text=text)


def claude_message(*blocks, stop_reason="end_turn", **usage):
    return SimpleNamespace(
        content=list(blocks),
        stop_reason=stop_reason,
        usage=SimpleNamespace(
            input_tokens=usage.get("input_tokens", 10),
            output_tokens=usage.get("output_tokens", 5),
            cache_read_input_tokens=usage.get("cache_read", 0),
            cache_creation_input_tokens=usage.get("cache_write", 0),
        ),
    )


class FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def make_claude(responses, model="claude-haiku-5-5", **kwargs):
    messages = FakeMessages(responses)
    return ClaudeLLM(SimpleNamespace(messages=messages), model, **kwargs), messages


class StubLLM(LLMClient):
    def __init__(self, provider, outcomes, health=None):
        self.provider = provider
        self.model = f"{provider}-model"
        self.health = health
        self.outcomes = list(outcomes)
        self.calls = 0

    async def complete(self, *, system, user, max_tokens):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return LLMResponse(outcome, "stop", self.provider, self.model)


def ask(llm, **kwargs):
    return asyncio.run(llm.complete(system="rules", user="question", max_tokens=100, **kwargs))


# ---------------------------------------------------------------- failure classification


@pytest.mark.parametrize(
    "error",
    [
        claude_error(anthropic.PaymentRequiredError, 402, error_type="billing_error"),
        claude_error(anthropic.EnforcedSpendLimitReachedError, 429),
        claude_error(anthropic.OrganizationOnHoldError, 400),
        # The documented empty-balance message, returned as a plain 400.
        claude_error(
            anthropic.BadRequestError,
            400,
            error_type="invalid_request_error",
            message="Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing.",
        ),
    ],
)
def test_an_empty_balance_pauses_claude_for_an_hour(error):
    failure = classify_claude_failure(error)

    assert failure.kind == "billing"
    assert failure.pause_seconds == BILLING_PAUSE_SECONDS


def test_a_rejected_key_or_model_pauses_claude_at_once():
    for error in (
        claude_error(anthropic.AuthenticationError, 401),
        claude_error(anthropic.PermissionDeniedError, 403),
        claude_error(anthropic.NotFoundError, 404, message="model: claude-typo"),
    ):
        failure = classify_claude_failure(error)
        assert failure.kind == "auth" and failure.pause_seconds > 0


def test_a_rate_limit_waits_as_long_as_the_api_asks():
    asked = classify_claude_failure(claude_error(anthropic.RateLimitError, 429, headers={"retry-after": "12"}))
    silent = classify_claude_failure(claude_error(anthropic.RateLimitError, 429))
    forever = classify_claude_failure(claude_error(anthropic.RateLimitError, 429, headers={"retry-after": "9999"}))

    assert (asked.kind, asked.pause_seconds) == ("rate_limit", 12.0)
    assert silent.pause_seconds == 30.0
    assert forever.pause_seconds == 300.0


def test_other_failures_do_not_pause_by_themselves():
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    for error, kind in (
        (claude_error(anthropic.BadRequestError, 400, message="max_tokens: too large"), "request"),
        (claude_error(anthropic.InternalServerError, 500), "transient"),
        (claude_error(anthropic.OverloadedError, 529), "transient"),
        (anthropic.APITimeoutError(request=request), "transient"),
        (TimeoutError(), "transient"),
    ):
        failure = classify_claude_failure(error)
        assert (failure.kind, failure.pause_seconds) == (kind, 0.0)


# ---------------------------------------------------------------- provider health


def test_health_pauses_on_billing_and_recovers_after_a_successful_probe():
    now = [1000.0]
    health = ProviderHealth("Claude", clock=lambda: now[0])
    assert health.available() and health.reason is None

    health.record_failure(claude_error(anthropic.PaymentRequiredError, 402))

    assert not health.available()
    assert health.paused_for_seconds == BILLING_PAUSE_SECONDS
    assert "credit balance" in health.reason
    now[0] += BILLING_PAUSE_SECONDS
    # The pause is over: the next request probes Claude, and it is still out of credit.
    assert health.available()
    health.record_failure(claude_error(anthropic.PaymentRequiredError, 402))
    assert not health.available()
    now[0] += BILLING_PAUSE_SECONDS
    health.record_success()
    assert health.available() and health.reason is None and health.paused_for_seconds == 0


def test_health_pauses_only_after_repeated_transient_failures():
    now = [0.0]
    health = ProviderHealth("Claude", clock=lambda: now[0])

    health.record_failure(TimeoutError())
    health.record_failure(TimeoutError())
    assert health.available()
    health.record_failure(TimeoutError())
    assert not health.available() and health.paused_for_seconds == 120.0


def test_a_success_resets_the_failure_count():
    health = ProviderHealth("Claude", clock=lambda: 0.0)

    for _ in range(2):
        health.record_failure(TimeoutError())
    health.record_success()
    for _ in range(2):
        health.record_failure(TimeoutError())

    assert health.available()


# ---------------------------------------------------------------- fallback chain


def test_fallback_uses_the_first_client_while_it_works():
    health = ProviderHealth("Claude")
    primary, secondary = StubLLM(CLAUDE, ["from claude"], health), StubLLM(NVIDIA, ["from nvidia"])

    response = ask(FallbackLLM([primary, secondary]))

    assert (response.text, response.provider) == ("from claude", CLAUDE)
    assert secondary.calls == 0


def test_fallback_switches_to_nvidia_when_the_credit_runs_out_and_stays_there():
    now = [0.0]
    health = ProviderHealth("Claude", clock=lambda: now[0])
    out_of_credit = claude_error(anthropic.PaymentRequiredError, 402)
    primary = StubLLM(CLAUDE, [out_of_credit, "claude is back"], health)
    secondary = StubLLM(NVIDIA, ["nvidia 1", "nvidia 2"])
    llm = FallbackLLM([primary, secondary])

    first = ask(llm)
    second = ask(llm)

    # The second request does not even try Claude: it is paused.
    assert (first.text, second.text) == ("nvidia 1", "nvidia 2")
    assert primary.calls == 1
    now[0] += BILLING_PAUSE_SECONDS + 1
    assert ask(llm).text == "claude is back"
    assert health.reason is None


def test_a_refusal_goes_to_the_next_provider_without_marking_claude_unhealthy():
    health = ProviderHealth("Claude")
    primary = StubLLM(CLAUDE, [LLMRefusalError("declined")] * 5, health)
    secondary = StubLLM(NVIDIA, ["ok"] * 5)
    llm = FallbackLLM([primary, secondary])

    for _ in range(5):
        assert ask(llm).provider == NVIDIA

    assert health.available() and primary.calls == 5


def test_fallback_raises_when_every_provider_fails():
    llm = FallbackLLM([StubLLM(CLAUDE, [TimeoutError()], ProviderHealth("Claude")), StubLLM(NVIDIA, [RuntimeError()])])

    with pytest.raises(LLMUnavailableError):
        ask(llm)


def test_cancellation_is_not_treated_as_a_provider_failure():
    health = ProviderHealth("Claude")
    primary, secondary = StubLLM(CLAUDE, [asyncio.CancelledError()], health), StubLLM(NVIDIA, ["unused"])

    with pytest.raises(asyncio.CancelledError):
        ask(FallbackLLM([primary, secondary]))

    assert secondary.calls == 0 and health.reason is None


# ---------------------------------------------------------------- Claude requests


def test_claude_request_for_a_small_model_has_no_thinking_and_a_cacheable_system_prompt():
    llm, messages = make_claude([claude_message(text_block('{"a": 1}'))])

    response = ask(llm)

    call = messages.calls[0]
    assert response == LLMResponse('{"a": 1}', "stop", CLAUDE, "claude-haiku-5-5", LLMUsage(10, 5, 0, 0))
    assert call["model"] == "claude-haiku-5-5" and call["max_tokens"] == 100
    assert call["system"] == [{"type": "text", "text": "rules", "cache_control": {"type": "ephemeral"}}]
    assert call["messages"] == [{"role": "user", "content": "question"}]
    assert call["thinking"] == {"type": "disabled"}
    # Structured outputs are left out on purpose: they double the response time.
    assert call["output_config"] == {"effort": "low"}
    # Sampling parameters are rejected by current Claude models.
    assert not {"temperature", "top_p", "top_k"} & call.keys()


def test_claude_thinking_setting_follows_the_model():
    sonnet, sonnet_messages = make_claude([claude_message(text_block("ok"))], model="claude-sonnet-5-5")
    opus, opus_messages = make_claude([claude_message(text_block("ok"))], model="claude-opus-5-5")

    ask(sonnet)
    ask(opus)

    assert sonnet_messages.calls[0]["thinking"] == {"type": "between_tools"}
    # This model always thinks: the field is left out and the budget leaves room for it.
    assert "thinking" not in opus_messages.calls[0]
    assert opus_messages.calls[0]["max_tokens"] > 100


def test_claude_answer_is_read_from_text_blocks_only():
    thinking = SimpleNamespace(type="thinking", thinking="", signature="sig")
    llm, _ = make_claude([claude_message(thinking, text_block("Hel"), text_block("lo"), stop_reason="max_tokens")])

    response = ask(llm)

    assert (response.text, response.finish_reason) == ("Hello", "length")


def test_claude_refusal_is_raised_as_a_refusal():
    llm, _ = make_claude([claude_message(stop_reason="refusal")])

    with pytest.raises(LLMRefusalError):
        ask(llm)


# ---------------------------------------------------------------- NVIDIA requests and usage


def test_nvidia_request_keeps_thinking_off_and_reports_usage():
    calls = []

    async def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="hola"), finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=40, completion_tokens=7),
        )

    tracker = LLMUsageTracker()
    llm = NvidiaLLM(SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))), "nemo", usage=tracker)

    response = ask(llm)

    assert (response.text, response.finish_reason, response.provider) == ("hola", "stop", NVIDIA)
    assert calls[0]["messages"] == [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "question"},
    ]
    assert calls[0]["extra_body"] == {"chat_template_kwargs": {"enable_thinking": False}}
    (usage,) = tracker.snapshot()
    assert (usage.requests, usage.input_tokens, usage.output_tokens) == (1, 40, 7)
    assert usage.estimated_cost_usd is None


def test_usage_tracker_adds_up_tokens_and_estimates_claude_spend():
    tracker = LLMUsageTracker()
    llm, _ = make_claude(
        [
            claude_message(text_block("a"), input_tokens=1_000_000, output_tokens=100_000),
            claude_message(text_block("b"), input_tokens=0, output_tokens=0, cache_read=1_000_000, cache_write=1_000_000),
        ],
        model="claude-sonnet-5-5",
        usage=tracker,
    )

    ask(llm)
    ask(llm)

    (usage,) = tracker.snapshot()
    assert usage.requests == 2
    assert (usage.cache_read_tokens, usage.cache_write_tokens) == (1_000_000, 1_000_000)
    # $2 input + $1 output + $0.10 cache read + $2.50 cache write
    assert usage.estimated_cost_usd == pytest.approx(5.60)
