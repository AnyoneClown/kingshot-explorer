"""Text generation behind one interface: Claude first, NVIDIA NIM as the fallback.

* ``ClaudeLLM`` and ``NvidiaLLM`` answer one prompt each (translation, yes/no checks).
* ``FallbackLLM`` tries its clients in order and skips one whose ``ProviderHealth``
  says it is paused.
* ``ProviderHealth`` pauses Claude when its monthly credit is used up (or the key or
  model is rejected, or it keeps failing) and lets a request through again later to
  see whether it is back. It is shared by everything that calls Claude, because all
  API keys of an organization draw from one balance.
* ``LLMUsageTracker`` counts requests and tokens since the bot started, for ``/status``.

See docs/ai-providers.md.
"""

from __future__ import annotations

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any
from collections.abc import Callable, Sequence

import anthropic
from anthropic import AsyncAnthropic
from openai import AsyncOpenAI

logger = logging.getLogger(__name__)

CLAUDE = "claude"
NVIDIA = "nvidia"


class LLMError(Exception):
    """A provider answered, but not with anything usable."""


class LLMRefusalError(LLMError):
    """The provider declined this one request; it says nothing about the provider's health."""


class LLMBusyError(LLMError):
    """Every slot for this provider is taken: it was not asked, so nothing is wrong with it."""


class LLMUnavailableError(LLMError):
    """No configured provider produced an answer."""


@dataclass(frozen=True)
class LLMUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True)
class LLMResponse:
    text: str
    # "stop", "length" or "refusal"; anything else is the provider's own value.
    finish_reason: str | None
    provider: str
    model: str
    usage: LLMUsage | None = None


# ---------------------------------------------------------------- usage accounting

# USD per million tokens: input, output, cache read, 5-minute cache write. Used only
# for the estimate in /status; the Console's Cost page is the source of truth.
_CLAUDE_PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10, 2.50),
    "claude-opus-5-5": (4.00, 20.00, 0.20, 5.00),
    "claude-fable-5-2": (8.00, 40.00, 0.20, 10.00),
}


@dataclass
class ModelUsage:
    provider: str
    model: str
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @property
    def estimated_cost_usd(self) -> float | None:
        """Rough spend for a Claude model with a known price; ``None`` otherwise."""
        prices = _CLAUDE_PRICES.get(self.model) if self.provider == CLAUDE else None
        if prices is None:
            return None
        per_input, per_output, per_read, per_write = prices
        return (
            self.input_tokens * per_input
            + self.output_tokens * per_output
            + self.cache_read_tokens * per_read
            + self.cache_write_tokens * per_write
        ) / 1_000_000


class LLMUsageTracker:
    """Requests and tokens per provider and model since the process started."""

    def __init__(self) -> None:
        self._by_model: dict[tuple[str, str], ModelUsage] = {}

    def record(self, provider: str, model: str, usage: LLMUsage | None) -> None:
        entry = self._by_model.setdefault((provider, model), ModelUsage(provider, model))
        entry.requests += 1
        if usage is not None:
            entry.input_tokens += usage.input_tokens
            entry.output_tokens += usage.output_tokens
            entry.cache_read_tokens += usage.cache_read_tokens
            entry.cache_write_tokens += usage.cache_write_tokens

    def snapshot(self) -> list[ModelUsage]:
        return list(self._by_model.values())


# ---------------------------------------------------------------- provider health


@dataclass(frozen=True)
class Failure:
    # "billing", "auth", "rate_limit", "request" or "transient"
    kind: str
    reason: str
    # Pause the provider right away for this long; 0 pauses only after repeated failures.
    pause_seconds: float = 0.0


BILLING_PAUSE_SECONDS = 3600.0
CONFIG_PAUSE_SECONDS = 3600.0
RATE_LIMIT_PAUSE_SECONDS = 30.0
MAX_RATE_LIMIT_PAUSE_SECONDS = 300.0


def _retry_after_seconds(exc: BaseException) -> float | None:
    headers = getattr(getattr(exc, "response", None), "headers", None)
    try:
        return float(headers.get("retry-after")) if headers is not None else None
    except (TypeError, ValueError):
        return None


def classify_claude_failure(exc: BaseException) -> Failure:
    """Why a Claude request failed, and whether Claude should be left alone for a while."""
    if isinstance(
        exc,
        (
            anthropic.PaymentRequiredError,
            anthropic.EnforcedSpendLimitReachedError,
            anthropic.ContractSpendLimitReachedError,
            anthropic.OrganizationOnHoldError,
        ),
    ):
        return Failure("billing", "credit balance or spend limit reached", BILLING_PAUSE_SECONDS)
    if isinstance(exc, anthropic.APIStatusError):
        # An empty balance is documented as "Your credit balance is too low to access
        # the Anthropic API" and has also been returned as a plain 400, so the text
        # is the last resort when neither the status nor the type says "billing".
        text = str(getattr(exc, "api_message", None) or exc).lower()
        if getattr(exc, "type", None) == "billing_error" or "credit balance" in text:
            return Failure("billing", "credit balance or spend limit reached", BILLING_PAUSE_SECONDS)
    if isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError, anthropic.NotFoundError)):
        return Failure("auth", f"API key or model rejected (HTTP {exc.status_code})", CONFIG_PAUSE_SECONDS)
    if isinstance(exc, anthropic.RateLimitError):
        wait = _retry_after_seconds(exc) or RATE_LIMIT_PAUSE_SECONDS
        return Failure("rate_limit", "rate limited", min(max(wait, 1.0), MAX_RATE_LIMIT_PAUSE_SECONDS))
    if isinstance(exc, anthropic.APIStatusError) and exc.status_code < 500:
        return Failure("request", f"request rejected (HTTP {exc.status_code})")
    return Failure("transient", type(exc).__name__)


class ProviderHealth:
    """Decides whether a provider is worth calling right now.

    A failure that will not go away by itself (no credit, a rejected key) pauses the
    provider at once. Other failures pause it only when several come in a row, so one
    timeout does not switch providers. When a pause ends, the next request is sent to
    the provider again: a success clears the state, a failure pauses it once more.
    """

    REPEATED_FAILURES = 3
    REPEATED_PAUSE_SECONDS = {"transient": 120.0, "request": 600.0}

    def __init__(
        self,
        name: str,
        *,
        classify: Callable[[BaseException], Failure] = classify_claude_failure,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.name = name
        self._classify = classify
        self._clock = clock
        self._paused_until = 0.0
        self._reason: str | None = None
        self._failed_at: float | None = None
        self._consecutive_failures = 0

    def available(self) -> bool:
        return self._clock() >= self._paused_until

    @property
    def reason(self) -> str | None:
        """Why the provider is paused, or last failed; ``None`` when it is healthy."""
        return self._reason

    @property
    def paused_for_seconds(self) -> float:
        return max(0.0, self._paused_until - self._clock())

    def started(self) -> float:
        """Taken before a request and given to ``record_success`` with its answer."""
        return self._clock()

    def record_success(self, started: float | None = None) -> None:
        """The provider answered a request that began at ``started``.

        One that began before the last failure proves nothing about what came after it:
        a slow answer must not end the pause an empty balance has just begun.
        """
        if started is not None and self._failed_at is not None and started < self._failed_at:
            return
        if self._reason is not None:
            logger.info("%s is answering again", self.name)
        self._consecutive_failures = 0
        self._paused_until = 0.0
        self._reason = None

    def record_failure(self, exc: BaseException) -> Failure:
        failure = self._classify(exc)
        self._failed_at = self._clock()
        self._consecutive_failures += 1
        self._reason = failure.reason
        pause = failure.pause_seconds
        if not pause and self._consecutive_failures >= self.REPEATED_FAILURES:
            pause = self.REPEATED_PAUSE_SECONDS.get(failure.kind, 120.0)
        if pause:
            self._paused_until = self._clock() + pause
            logger.warning(
                "%s paused for %.0f s (%s: %s); the fallback provider answers meanwhile",
                self.name, pause, failure.kind, failure.reason,
            )
        return failure


# ---------------------------------------------------------------- clients


class LLMClient(ABC):
    """Answers one prompt. Implementations raise on failure and never return ``None``."""

    provider: str
    model: str
    health: ProviderHealth | None = None

    @abstractmethod
    async def complete(
        self,
        *,
        system: str,
        user: str,
        max_tokens: int,
    ) -> LLMResponse:
        """Return the model's answer to ``user`` under the instructions in ``system``."""


class NvidiaLLM(LLMClient):
    """A chat model on NVIDIA NIM (OpenAI-compatible API), with thinking switched off."""

    provider = NVIDIA

    def __init__(self, client: AsyncOpenAI, model: str, *, usage: LLMUsageTracker | None = None):
        self._client = client
        self.model = model
        self._usage = usage

    async def complete(
        self,
        *,
        system: str,
        user: str,
        max_tokens: int,
    ) -> LLMResponse:
        response = await self._client.chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0,
            top_p=1,
            max_tokens=max_tokens,
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        )
        usage = _openai_usage(getattr(response, "usage", None))
        if self._usage is not None:
            self._usage.record(self.provider, self.model, usage)
        choices = getattr(response, "choices", None) or []
        if not choices:
            return LLMResponse("", None, self.provider, self.model, usage)
        content = choices[0].message.content
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        return LLMResponse(
            content or "", getattr(choices[0], "finish_reason", None), self.provider, self.model, usage
        )


def _openai_usage(usage: Any) -> LLMUsage | None:
    if usage is None:
        return None
    return LLMUsage(
        input_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
        output_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
    )


_CLAUDE_FINISH_REASONS = {"end_turn": "stop", "stop_sequence": "stop", "max_tokens": "length"}
# Room for the thinking of a model that cannot answer without it.
CLAUDE_THINKING_HEADROOM_TOKENS = 2048


def claude_thinking_off(model: str) -> dict | None:
    """The ``thinking`` value that makes this model answer without thinking first.

    ``None`` for models that always think (their depth follows ``effort`` alone).
    """
    if model.startswith(("claude-opus-5-5", "claude-fable", "claude-mythos")):
        return None
    if model.startswith("claude-sonnet-5-5"):
        return {"type": "between_tools"}
    return {"type": "disabled"}


def claude_system(system: str) -> list[dict]:
    """The system prompt as a cacheable block (tools and system are cached together).

    A prompt shorter than the model's cache minimum is simply not cached.
    """
    return [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]


def claude_text(response: Any) -> str:
    """The visible answer: text blocks only (a response can start with thinking blocks)."""
    return "".join(block.text for block in response.content if getattr(block, "type", None) == "text")


def claude_usage(usage: Any) -> LLMUsage | None:
    if usage is None:
        return None
    return LLMUsage(
        input_tokens=int(getattr(usage, "input_tokens", 0) or 0),
        output_tokens=int(getattr(usage, "output_tokens", 0) or 0),
        cache_read_tokens=int(getattr(usage, "cache_read_input_tokens", 0) or 0),
        cache_write_tokens=int(getattr(usage, "cache_creation_input_tokens", 0) or 0),
    )


class ClaudeLLM(LLMClient):
    """A Claude model answering short, well-defined prompts quickly."""

    provider = CLAUDE

    def __init__(
        self,
        client: AsyncAnthropic,
        model: str,
        *,
        effort: str = "low",
        health: ProviderHealth | None = None,
        usage: LLMUsageTracker | None = None,
    ):
        self._client = client
        self.model = model
        self._effort = effort
        self.health = health
        self._usage = usage

    async def complete(
        self,
        *,
        system: str,
        user: str,
        max_tokens: int,
    ) -> LLMResponse:
        # No structured outputs here: on a short translation they more than double the
        # response time (measured 2026-11-27: 1.6 s against 0.7 s on claude-haiku-5-5),
        # and the model follows the JSON format of the prompt without them.
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": claude_system(system),
            "messages": [{"role": "user", "content": user}],
            "output_config": {"effort": self._effort},
        }
        thinking = claude_thinking_off(self.model)
        if thinking is None:
            request["max_tokens"] = max_tokens + CLAUDE_THINKING_HEADROOM_TOKENS
        else:
            request["thinking"] = thinking

        response = await self._client.messages.create(**request)
        usage = claude_usage(getattr(response, "usage", None))
        if self._usage is not None:
            self._usage.record(self.provider, self.model, usage)
        if response.stop_reason == "refusal":
            raise LLMRefusalError(f"{self.model} declined the request")
        return LLMResponse(
            claude_text(response),
            _CLAUDE_FINISH_REASONS.get(response.stop_reason, response.stop_reason),
            self.provider,
            self.model,
            usage,
        )


class FallbackLLM(LLMClient):
    """Asks the first client that is healthy; on a failure the next one answers.

    Every client but the last has ``timeout_seconds`` in all, its own retries included: the
    next one is there to answer meanwhile. An answer that ``usable`` refuses (prose instead
    of the JSON asked for) is passed over too; when no client has a usable one, the last such
    answer is returned, for the caller to report.
    """

    def __init__(
        self,
        clients: Sequence[LLMClient],
        *,
        timeout_seconds: float | None = None,
        usable: Callable[[LLMResponse], bool] | None = None,
    ):
        if not clients:
            raise ValueError("FallbackLLM needs at least one client")
        self._clients = list(clients)
        self._timeout_seconds = timeout_seconds
        self._usable = usable
        self.provider = self._clients[0].provider
        self.model = self._clients[0].model

    async def complete(
        self,
        *,
        system: str,
        user: str,
        max_tokens: int,
    ) -> LLMResponse:
        last_error: BaseException | None = None
        unusable: LLMResponse | None = None
        for client in self._clients:
            health = client.health
            if health is not None and not health.available():
                continue
            started = health.started() if health is not None else None
            try:
                async with asyncio.timeout(None if client is self._clients[-1] else self._timeout_seconds):
                    response = await client.complete(system=system, user=user, max_tokens=max_tokens)
            except asyncio.CancelledError:
                raise
            except LLMRefusalError as exc:
                logger.warning("%s declined a request; trying the next provider", client.model)
                last_error = exc
                continue
            except Exception as exc:
                if health is not None:
                    health.record_failure(exc)
                logger.warning("%s request failed (%s): %s", client.model, type(exc).__name__, exc)
                last_error = exc
                continue
            if health is not None:
                health.record_success(started)
            if self._usable is None or self._usable(response):
                return response
            logger.warning(
                "%s gave no usable answer (finish_reason=%s chars=%s)",
                client.model, response.finish_reason, len(response.text),
            )
            unusable = response
        if unusable is not None:
            return unusable
        raise LLMUnavailableError("No AI provider answered") from last_error
