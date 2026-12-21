"""Conversational chat replies.

``ChatbotService`` talks to NVIDIA NIM's OpenAI-compatible API; ``FallbackChatbotService``
puts another service (Claude, see ``services.claude_chatbot_service``) in front of it.

NVIDIA NIM:

* Plain replies stream from the thinking chat model (``NVIDIA_CHAT_MODEL``); streaming
  keeps the per-read client timeout from firing while the model is still reasoning.
* Direct mentions/replies may use read-only tools (``services.chat_tools``) through the
  tool-capable model (``NVIDIA_MODEL``). If the API rejects tools, the plain reply is used.
* Random replies never use tools and first pass a cheap yes/no gate on ``gate_model``.
"""

import asyncio
import inspect
import json
import logging
import re
import time
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, UTC
from typing import Any
from collections.abc import Callable, Sequence

from openai import (
    APIConnectionError,
    APITimeoutError,
    AsyncOpenAI,
    BadRequestError,
    NotFoundError,
    UnprocessableEntityError,
)

from services.chat_prompts import (
    EMPTY_DIRECT_MESSAGE,
    AmbientDecision,
    build_gate_prompt,
    build_reply_prompt,
    clean_chat_text,
    history_lines,
    openai_user_content,
    parse_ambient_decision,
)
from services.chat_reactions import normalize_reaction
from services.chat_tools import ChatToolRegistry, ToolContext
from services.llm_client import NVIDIA, LLMBusyError, LLMRefusalError, LLMUsage, LLMUsageTracker, ProviderHealth
from services.text_utils import truncate_cleanly
from config.logging_config import describe_error

logger = logging.getLogger(__name__)


class ChatReply(str):
    """Reply text plus metadata the handler can use (reply language, fallback marker).

    ``reaction`` is an emoji to put under the message being answered. The text is
    empty when the reaction is the whole answer.
    """

    language: str | None
    is_fallback: bool
    reaction: str | None

    def __new__(
        cls,
        text: str,
        *,
        language: str | None = None,
        is_fallback: bool = False,
        reaction: str | None = None,
    ):
        reply = super().__new__(cls, text)
        reply.language = language
        reply.is_fallback = is_fallback
        reply.reaction = reaction
        return reply


class IChatbotService(ABC):
    """Interface for generating contextual bot replies."""

    @abstractmethod
    async def generate_contextual_reply(
        self,
        message: str,
        conversation_context: list[dict[str, object]],
        *,
        force_reply: bool = False,
        reply_context: dict[str, object] | None = None,
        tool_context: ToolContext | None = None,
        author: str | None = None,
        attachments: Sequence[object] | None = None,
        allow_reaction: bool = False,
        allow_reply: bool = True,
        named: bool = False,
    ) -> str | None:
        """Generate a short chat reply based on recent conversation context.

        ``author`` is the display name of whoever wrote ``message``. ``attachments``
        is what was posted with it: a ``ChatImage`` the model may look at, or a short
        description of something it cannot see ("video"). History entries and
        ``reply_context`` may carry the same under ``"attachments"``.

        With ``allow_reaction`` the answer may carry an emoji reaction
        (``ChatReply.reaction``), with or without text. For a message that was not
        addressed to the bot (``force_reply=False``), ``allow_reply=False`` limits the
        answer to a reaction, and ``named`` says the message mentions the bot by name.
        """


def _truncate_for_log(value: str, limit: int = 200) -> str:
    value = value or ""
    return value if len(value) <= limit else value[: limit - 3] + "..."


_FINAL_ANSWER_NUDGE = "(No more lookups are available. Reply now using the information you already have.)"


class ChatbotService(IChatbotService):
    """Service responsible for contextual chat replies."""

    # Sent to direct mentions when both generation attempts fail (see docs/contextual-chat.md).
    UNAVAILABLE_REPLY = "I couldn't generate a reply just now. Please try again in a moment."
    _FORCED_REPLY_FALLBACK = UNAVAILABLE_REPLY
    # Direct mentions: first attempt as configured, retries with thinking disabled.
    # Empty/unusable answers and unknown errors get 2 attempts; temporary provider
    # errors (timeouts, connection errors, 429, 5xx) get up to 4 with 2/4/8 s backoff;
    # permanent HTTP errors are not retried. See docs/contextual-chat.md.
    FORCED_REPLY_ATTEMPTS = 2
    MAX_TRANSIENT_ATTEMPTS = 4
    PROVIDER_ATTEMPT_TIMEOUT_SECONDS = 30.0
    TOTAL_REPLY_TIMEOUT_SECONDS = 60.0
    # A direct mention waits at most this long for a free model slot, and the cheap
    # random-reply check may take at most this long.
    QUEUE_WAIT_SECONDS = 30.0
    GATE_TIMEOUT_SECONDS = 15.0
    _TOOL_ERROR_MARKERS = ("tool", "function call", "function_call")
    RETRY_BACKOFF_BASE_SECONDS = 2.0
    _TRANSIENT_MARKERS = ("degraded function", "temporarily overloaded")
    _TOOL_REJECTED_ERRORS = (BadRequestError, UnprocessableEntityError, NotFoundError)

    def __init__(
        self,
        client: AsyncOpenAI,
        *,
        model: str = "nvidia/nemotron-3.5-super-vl-120b-a12b",
        max_chat_response_chars: int = 500,
        temperature: float = 1.0,
        top_p: float = 0.95,
        max_tokens: int = 4096,
        enable_thinking: bool = True,
        tool_model: str | None = None,
        tools: ChatToolRegistry | None = None,
        max_tool_rounds: int = 3,
        max_tool_calls_per_round: int = 4,
        tool_max_tokens: int = 4096,
        gate_model: str | None = None,
        gate_max_tokens: int = 512,
        max_concurrent_requests: int = 2,
        reply_timeout_seconds: float = 40.0,
        tool_retry_after_seconds: float = 600.0,
        seed: int | None = None,
        now_provider: Callable[[], datetime] | None = None,
        usage: LLMUsageTracker | None = None,
    ):
        self._client = client
        self._usage = usage
        self._model = model
        self._max_chat_response_chars = max_chat_response_chars
        self._temperature = temperature
        self._top_p = top_p
        self._max_tokens = max_tokens
        self._enable_thinking = enable_thinking
        self._tool_model = tool_model
        self._tools = tools
        self._max_tool_rounds = max(0, max_tool_rounds)
        self._max_tool_calls_per_round = max(1, max_tool_calls_per_round)
        self._tool_max_tokens = tool_max_tokens
        self._gate_model = gate_model
        self._gate_max_tokens = gate_max_tokens
        self._semaphore = asyncio.Semaphore(max(1, max_concurrent_requests))
        self._reply_timeout_seconds = reply_timeout_seconds
        self._tool_retry_after_seconds = tool_retry_after_seconds
        self._tools_disabled_until = 0.0
        self._seed = seed
        self._now = now_provider or (lambda: datetime.now(UTC))
        logger.info(
            "ChatbotService initialized: chat_model=%s tool_model=%s tools=%s gate_model=%s",
            model,
            tool_model,
            len(tools) if tools else 0,
            gate_model,
        )

    # ------------------------------------------------------------------ parsing

    def _clean_text(self, text: str) -> str:
        """Normalize text while keeping multilingual content intact."""
        return clean_chat_text(text)

    def _extract_json_payload(self, response_text: str) -> dict[str, object] | None:
        """Extract the first JSON object from a model response."""
        if not response_text:
            return None

        stripped = response_text.strip()
        if stripped.startswith("```"):
            stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
            stripped = re.sub(r"\s*```$", "", stripped)

        decoder = json.JSONDecoder()
        for index, char in enumerate(stripped):
            if char != "{":
                continue
            try:
                payload, _ = decoder.raw_decode(stripped[index:])
                if isinstance(payload, dict):
                    return payload
            except json.JSONDecodeError:
                payload = self._extract_truncated_contextual_reply_payload(stripped[index:])
                if payload:
                    return payload
        return None

    def _extract_truncated_contextual_reply_payload(self, response_text: str) -> dict[str, object] | None:
        """Recover replies when the model truncates the closing JSON quote/brace."""
        reply_match = re.search(r'"reply"\s*:\s*"((?:\\.|[^"\\])*)', response_text, flags=re.DOTALL)
        if not reply_match:
            return None
        should_reply_match = re.search(r'"should_reply"\s*:\s*(true|false)', response_text, flags=re.IGNORECASE)

        reply_fragment = reply_match.group(1).strip()
        try:
            reply = json.loads(f'"{reply_fragment}"')
        except json.JSONDecodeError:
            reply = reply_fragment

        return {
            "should_reply": bool(should_reply_match and should_reply_match.group(1).lower() == "true"),
            "reply": reply,
        }

    def _extract_plain_reply(self, response_text: str) -> str | None:
        """Extract a usable plain-text answer when a forced reply omits JSON."""
        if not response_text:
            return None

        stripped = response_text.strip()
        if stripped.startswith("```"):
            stripped = re.sub(r"^```(?:json|text)?\s*", "", stripped, flags=re.IGNORECASE)
            stripped = re.sub(r"\s*```$", "", stripped)

        stripped = stripped.strip()
        if not stripped:
            return None

        lower = stripped.lower()
        if "should_reply" in lower and "reply" in lower:
            return None
        if stripped.startswith("{") and '"reply"' in lower:
            return None
        if stripped in {"{}", "[]", "null"}:
            return None

        return stripped

    @staticmethod
    def _content_text(content: Any) -> str:
        """Extract text from a message/delta content value (string or content parts)."""
        if isinstance(content, str):
            return content
        if not isinstance(content, list):
            return ""
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") in {"text", "text_delta", None}:
                parts.append(str(block.get("text") or block.get("content") or ""))
        return "".join(parts)

    @staticmethod
    def _strip_reasoning_tags(response_text: str) -> str:
        """Defensively remove reasoning tags if an endpoint embeds them in content."""
        cleaned = re.sub(r"<think>.*?</think>", "", response_text or "", flags=re.DOTALL | re.IGNORECASE)
        if cleaned.lstrip().lower().startswith("<think>"):
            return ""
        return cleaned.strip()

    # ------------------------------------------------------------------ prompts

    def _build_messages(
        self,
        cleaned_message: str,
        conversation_context: list[dict[str, object]],
        reply_context: dict[str, object] | None,
        *,
        force_reply: bool,
        with_tools: bool,
        author: str | None = None,
        attachments: Sequence[object] | None = None,
        allow_reaction: bool = False,
    ) -> list[dict[str, Any]]:
        prompt = build_reply_prompt(
            cleaned_message,
            conversation_context,
            reply_context,
            force_reply=force_reply,
            with_tools=with_tools,
            json_output=True,
            max_reply_chars=self._max_chat_response_chars,
            author=author,
            attachments=attachments,
            allow_reaction=allow_reaction,
            now=self._now(),
        )
        return [
            {"role": "system", "content": prompt.system},
            {"role": "user", "content": openai_user_content(prompt)},
        ]

    # ------------------------------------------------------------------ model calls

    async def _stream_completion(
        self,
        messages: list[dict[str, Any]],
        *,
        enable_thinking: bool | None = None,
        request_id: str | None = None,
        attempt: int = 1,
    ) -> str:
        """Stream a reply from the chat model and keep only the final answer content.

        ``enable_thinking`` overrides the configured thinking mode for this call only
        (the retry disables it); the shared defaults are never mutated. Every attempt
        logs one INFO summary, also when the stream raises.
        """
        thinking = self._enable_thinking if enable_thinking is None else enable_thinking
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": messages,
            "temperature": self._temperature,
            "top_p": self._top_p,
            "max_tokens": self._max_tokens,
            "stream": True,
        }
        if self._seed is not None:
            kwargs["seed"] = self._seed
        if self._enable_thinking:
            kwargs["extra_body"] = {"chat_template_kwargs": {"enable_thinking": thinking}}

        content_parts: list[str] = []
        stats: dict[str, Any] = {
            "chunks": 0,
            "reasoning_chunks": 0,
            "reasoning_chars": 0,
            "finish_reason": None,
            "usage": None,
        }
        started = time.monotonic()
        status = "error"
        cleaned = ""
        try:
            stream = await self._client.chat.completions.create(**kwargs)
            try:
                async for chunk in stream:
                    stats["chunks"] += 1
                    usage = getattr(chunk, "usage", None)
                    if usage is not None:
                        # Provider totals; they may arrive in a chunk without choices.
                        stats["usage"] = usage
                    choices = getattr(chunk, "choices", None) or []
                    if not choices:
                        continue
                    finish_reason = getattr(choices[0], "finish_reason", None)
                    if finish_reason:
                        stats["finish_reason"] = finish_reason
                    delta = getattr(choices[0], "delta", None)
                    if delta is None:
                        continue
                    reasoning = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
                    if reasoning:
                        stats["reasoning_chunks"] += 1
                        stats["reasoning_chars"] += len(str(reasoning))
                    content_parts.append(self._content_text(getattr(delta, "content", None)))
            finally:
                close = getattr(stream, "close", None)
                if callable(close):
                    result = close()
                    if inspect.isawaitable(result):
                        await result
            cleaned = self._strip_reasoning_tags("".join(content_parts))
            status = "completed" if cleaned.strip() else "empty"
            return cleaned
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        finally:
            usage = stats["usage"]
            if status in {"completed", "empty"}:
                self._record_usage(self._model, usage)
            logger.info(
                "Chat stream summary: request_id=%s attempt=%s status=%s thinking_disabled_retry=%s "
                "finish_reason=%s input_tokens=%s output_tokens=%s total_tokens=%s chunks=%s "
                "reasoning_chunks=%s reasoning_chars=%s raw_chars=%s cleaned_chars=%s elapsed=%.2fs",
                request_id,
                attempt,
                status,
                enable_thinking is False,
                stats["finish_reason"],
                getattr(usage, "prompt_tokens", None),
                getattr(usage, "completion_tokens", None),
                getattr(usage, "total_tokens", None),
                stats["chunks"],
                stats["reasoning_chunks"],
                stats["reasoning_chars"],
                sum(len(part) for part in content_parts),
                len(cleaned),
                time.monotonic() - started,
            )

    def _record_usage(self, model: str | None, usage: Any) -> None:
        """Count one answered request for ``/status`` (token counts when the provider sent them)."""
        if self._usage is None or not model:
            return
        self._usage.record(
            NVIDIA,
            model,
            LLMUsage(
                input_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
                output_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
            )
            if usage is not None
            else None,
        )

    def _tools_available(self, tool_context: ToolContext | None) -> bool:
        return bool(
            tool_context is not None
            and getattr(tool_context, "guild_id", None)
            and self._tools
            and self._tool_model
            and self._max_tool_rounds > 0
            and time.monotonic() >= self._tools_disabled_until
        )

    async def _run_tool_loop(self, messages: list[dict[str, Any]], tool_context: ToolContext) -> str:
        """Let the tool-capable model call read-only tools, then return its final content."""
        conversation: list[dict[str, Any]] = list(messages)
        definitions = self._tools.definitions()
        for round_index in range(self._max_tool_rounds + 1):
            offer_tools = round_index < self._max_tool_rounds
            kwargs: dict[str, Any] = {
                "model": self._tool_model,
                "messages": conversation,
                "temperature": 0.6,
                "top_p": 1,
                "max_tokens": self._tool_max_tokens,
            }
            if self._seed is not None:
                kwargs["seed"] = self._seed
            if offer_tools:
                kwargs["tools"] = definitions
                kwargs["tool_choice"] = "auto"
                kwargs["parallel_tool_calls"] = True
            else:
                # A user turn (not a mid-conversation system message, which some chat
                # templates reject) asks for the final answer without more tool calls.
                conversation.append({"role": "user", "content": _FINAL_ANSWER_NUDGE})

            response = await self._client.chat.completions.create(**kwargs)
            self._record_usage(self._tool_model, getattr(response, "usage", None))
            choices = getattr(response, "choices", None) or []
            if not choices:
                return ""
            message = choices[0].message
            content = self._content_text(getattr(message, "content", None))
            tool_calls = list(getattr(message, "tool_calls", None) or [])
            if not tool_calls or not offer_tools:
                return self._strip_reasoning_tags(content)

            conversation.append(
                {
                    "role": "assistant",
                    "content": content or "",
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.function.name,
                                "arguments": call.function.arguments or "{}",
                            },
                        }
                        for call in tool_calls
                    ],
                }
            )
            allowed = tool_calls[: self._max_tool_calls_per_round]
            results = await asyncio.gather(
                *(
                    self._tools.execute(call.function.name, call.function.arguments, tool_context)
                    for call in allowed
                )
            )
            refused = json.dumps({"ok": False, "error": "Too many tool calls in one step."})
            results += [refused] * (len(tool_calls) - len(allowed))
            for call, result in zip(tool_calls, results):
                conversation.append({"role": "tool", "tool_call_id": call.id, "content": result})
            logger.info(
                "Chat tool round %s: %s",
                round_index + 1,
                ", ".join(call.function.name for call in tool_calls),
            )
        return ""

    async def _ambient_decision(
        self,
        cleaned_message: str,
        lines: list[str],
        *,
        allow_reply: bool,
        allow_reaction: bool,
        named: bool = False,
        author: str | None = None,
    ) -> AmbientDecision:
        """Cheap check of a message nobody addressed to the bot: nothing, a reaction, or a reply.

        "Reply" only means the full chat model is asked next; it may still decline.
        """
        if not self._gate_model:
            return AmbientDecision("reply" if allow_reply else "none")
        prompt = build_gate_prompt(
            cleaned_message, lines, allow_reply=allow_reply, allow_reaction=allow_reaction, named=named, author=author
        )
        messages = [{"role": "system", "content": prompt.system}, {"role": "user", "content": prompt.user}]
        try:
            async with asyncio.timeout(self.GATE_TIMEOUT_SECONDS):
                response = await self._client.chat.completions.create(
                    model=self._gate_model,
                    messages=messages,
                    temperature=0,
                    top_p=1,
                    max_tokens=self._gate_max_tokens,
                    extra_body={"chat_template_kwargs": {"enable_thinking": False}},
                )
        except Exception as exc:
            logger.warning("Random reply gate failed, skipping reply: %s", describe_error(exc))
            return AmbientDecision()
        self._record_usage(self._gate_model, getattr(response, "usage", None))
        choices = getattr(response, "choices", None) or []
        if not choices:
            return AmbientDecision()
        answer = self._strip_reasoning_tags(self._content_text(choices[0].message.content))
        decision = parse_ambient_decision(answer, allow_reply=allow_reply, allow_reaction=allow_reaction)
        logger.debug("Random reply gate decision=%s", decision.action)
        return decision

    # ------------------------------------------------------------------ public API

    async def generate_contextual_reply(
        self,
        message: str,
        conversation_context: list[dict[str, object]],
        *,
        force_reply: bool = False,
        reply_context: dict[str, object] | None = None,
        tool_context: ToolContext | None = None,
        author: str | None = None,
        attachments: Sequence[object] | None = None,
        allow_reaction: bool = False,
        allow_reply: bool = True,
        named: bool = False,
    ) -> str | None:
        cleaned_message = self._clean_text(message)
        if not cleaned_message:
            if force_reply:
                cleaned_message = EMPTY_DIRECT_MESSAGE
            else:
                return None

        lines = history_lines(conversation_context)

        if not force_reply and self._semaphore.locked():
            logger.debug("Random reply skipped: chat model is busy")
            return None

        logger.debug(
            "Contextual reply request: force_reply=%s latest_message=%r has_reply_target=%s history_lines=%s",
            force_reply,
            _truncate_for_log(cleaned_message),
            bool(reply_context),
            len(lines),
        )

        request_id = uuid.uuid4().hex[:12]
        used_tool_model = False
        failure: str | None = None
        try:
            # Bounded: with both slots busy on slow replies, a third mention must not
            # wait for minutes before the user hears anything.
            await asyncio.wait_for(self._semaphore.acquire(), timeout=self.QUEUE_WAIT_SECONDS)
        except TimeoutError:
            if not force_reply:
                return None
            logger.warning("Sending chat fallback reply (request_id=%s, category=model busy)", request_id)
            return ChatReply(
                truncate_cleanly(self.UNAVAILABLE_REPLY, self._max_chat_response_chars), is_fallback=True
            )
        try:
            try:
                if not force_reply:
                    decision = await self._ambient_decision(
                        cleaned_message,
                        lines,
                        allow_reply=allow_reply,
                        allow_reaction=allow_reaction,
                        named=named,
                        author=author,
                    )
                    if decision.action == "react":
                        return self._log_ready(
                            ChatReply("", reaction=decision.reaction), force_reply, used_tool_model, request_id
                        )
                    if decision.action != "reply":
                        return None

                if force_reply and self._tools_available(tool_context):
                    tool_messages = self._build_messages(
                        cleaned_message, conversation_context, reply_context,
                        force_reply=True, with_tools=True, author=author, attachments=attachments,
                        allow_reaction=allow_reaction,
                    )
                    try:
                        async with asyncio.timeout(self._reply_timeout_seconds):
                            tool_text = await self._run_tool_loop(tool_messages, tool_context)
                    except self._TOOL_REJECTED_ERRORS as exc:
                        # Only a rejection of tool calling itself switches tools off for a
                        # while. A request-specific 400 or a provider hiccup must not leave
                        # every data question unanswered for ten minutes.
                        text = str(exc).lower()
                        if not self._is_transient_provider_error(exc) and any(
                            marker in text for marker in self._TOOL_ERROR_MARKERS
                        ):
                            logger.warning("Tool-calling chat rejected by the API, using plain reply: %s", exc)
                            self._tools_disabled_until = time.monotonic() + self._tool_retry_after_seconds
                        else:
                            logger.warning(
                                "Tool-calling chat failed (request_id=%s), using plain reply: %s", request_id, exc
                            )
                        tool_text = ""
                    except Exception as exc:
                        logger.warning(
                            "Tool-calling chat failed (request_id=%s), using plain reply: %s", request_id, exc
                        )
                        tool_text = ""
                    reply = self._finalize_reply(
                        tool_text, force_reply=True, allow_fallback=False, allow_reaction=allow_reaction
                    )
                    if reply is not None:
                        used_tool_model = True
                        return self._log_ready(reply, force_reply, used_tool_model, request_id)

                plain_messages = self._build_messages(
                    cleaned_message, conversation_context, reply_context,
                    force_reply=force_reply, with_tools=False, author=author, attachments=attachments,
                    allow_reaction=allow_reaction and force_reply,
                )
                # Random candidates get one attempt and stay silent on failure.
                max_attempts = self.MAX_TRANSIENT_ATTEMPTS if force_reply else 1
                deadline = time.monotonic() + self.TOTAL_REPLY_TIMEOUT_SECONDS
                attempt = 0
                while attempt < max_attempts:
                    attempt += 1
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        failure = "reply deadline"
                        break
                    transient = False
                    retryable = True
                    try:
                        async with asyncio.timeout(min(self.PROVIDER_ATTEMPT_TIMEOUT_SECONDS, remaining)):
                            response_text = await self._stream_completion(
                                plain_messages,
                                enable_thinking=False if attempt > 1 else None,
                                request_id=request_id,
                                attempt=attempt,
                            )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        transient = self._is_transient_provider_error(exc)
                        retryable = transient or self._provider_status(exc) is None
                        failure = f"{'transient ' if transient else ''}error: {type(exc).__name__}"
                        logger.warning(
                            "Chat attempt %s failed (request_id=%s, category=%s): %s",
                            attempt, request_id, failure, exc,
                        )
                    else:
                        logger.debug("Contextual reply raw model response: %r", _truncate_for_log(response_text, 300))
                        reply = self._finalize_reply(
                            response_text,
                            force_reply=force_reply,
                            allow_fallback=False,
                            allow_reaction=allow_reaction and force_reply,
                        )
                        if reply is not None:
                            return self._log_ready(reply, force_reply, used_tool_model, request_id)
                        if not force_reply:
                            return None  # the model declined (or answered unusably): stay silent
                        failure = "empty or unusable reply" if response_text.strip() else "empty reply"

                    retry_limit = max_attempts if transient else min(max_attempts, self.FORCED_REPLY_ATTEMPTS)
                    if not retryable or attempt >= retry_limit:
                        break
                    delay = self.RETRY_BACKOFF_BASE_SECONDS * 2 ** (attempt - 1) if transient else 0
                    if deadline - time.monotonic() <= delay:
                        failure = "reply deadline"
                        break
                    logger.warning(
                        "Retrying chat reply with thinking disabled (request_id=%s, attempt=%s, category=%s, "
                        "delay=%ss)",
                        request_id, attempt, failure, delay,
                    )
                    if delay:
                        await asyncio.sleep(delay)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("Contextual reply generation failed (request_id=%s): %s", request_id, exc, exc_info=True)
                failure = f"error: {type(exc).__name__}"
        finally:
            self._semaphore.release()

        if not force_reply:
            return None
        logger.warning("Sending chat fallback reply (request_id=%s, category=%s)", request_id, failure)
        return ChatReply(truncate_cleanly(self.UNAVAILABLE_REPLY, self._max_chat_response_chars), is_fallback=True)

    @staticmethod
    def _provider_status(exc: BaseException) -> int | None:
        status = getattr(exc, "status_code", None)
        if isinstance(status, int):
            return status
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        if isinstance(status, int):
            return status
        # An error inside a stream that began with 200: the status is in its body.
        code = str(getattr(exc, "code", None) or "")
        return int(code) if re.fullmatch(r"[45]\d\d", code) else None

    @classmethod
    def _is_transient_provider_error(cls, exc: BaseException) -> bool:
        if isinstance(exc, (APITimeoutError, APIConnectionError, TimeoutError, ConnectionError)):
            return True
        status = cls._provider_status(exc)
        if status == 429 or (status is not None and 500 <= status <= 599):
            return True
        return any(marker in str(exc).lower() for marker in cls._TRANSIENT_MARKERS)

    @staticmethod
    def _log_ready(reply: "ChatReply", force_reply: bool, used_tool_model: bool, request_id: str) -> "ChatReply":
        logger.info(
            "Contextual reply ready: request_id=%s force_reply=%s tool_model=%s chars=%s",
            request_id,
            force_reply,
            used_tool_model,
            len(reply),
        )
        return reply

    def _finalize_reply(
        self,
        response_text: str,
        *,
        force_reply: bool,
        allow_fallback: bool = True,
        allow_reaction: bool = False,
    ) -> ChatReply | None:
        """Parse a model answer; ``None`` means no usable reply (or a declined random reply).

        With ``allow_fallback`` a forced reply with no usable content becomes the
        fallback text; the generation loop disables it to retry instead. With
        ``allow_reaction`` an emoji in ``"reaction"`` is kept, and is a complete
        answer when ``"reply"`` is empty.
        """
        fallback = (
            ChatReply(truncate_cleanly(self._FORCED_REPLY_FALLBACK, self._max_chat_response_chars), is_fallback=True)
            if force_reply and allow_fallback
            else None
        )
        payload = self._extract_json_payload(response_text)
        if not payload:
            if force_reply:
                plain_reply = self._extract_plain_reply(response_text)
                if plain_reply:
                    return ChatReply(truncate_cleanly(plain_reply, self._max_chat_response_chars))
                return fallback
            logger.debug("Contextual reply skipped: model response did not contain a JSON payload")
            return None

        if not force_reply and not payload.get("should_reply"):
            logger.debug("Contextual reply skipped: model decided not to reply")
            return None

        reaction = normalize_reaction(payload.get("reaction")) if allow_reaction else None
        reply = payload.get("reply")
        reply = reply.strip() if isinstance(reply, str) else ""
        if not reply:
            return ChatReply("", reaction=reaction) if reaction else fallback

        language = payload.get("language")
        language = language.strip()[:40] if isinstance(language, str) and language.strip() else None
        return ChatReply(
            truncate_cleanly(reply, self._max_chat_response_chars), language=language, reaction=reaction
        )


class FallbackChatbotService(IChatbotService):
    """Answers with the primary chat service and hands over to the secondary when it fails.

    ``health`` is the primary provider's health: while it is paused (no credit left, a
    rejected key, repeated failures) the secondary answers without the primary being asked.
    The primary must raise on failure and return ``None`` only for a declined random reply.
    """

    def __init__(self, primary: IChatbotService, secondary: IChatbotService, health: ProviderHealth):
        self._primary = primary
        self._secondary = secondary
        self._health = health

    async def generate_contextual_reply(
        self,
        message: str,
        conversation_context: list[dict[str, object]],
        *,
        force_reply: bool = False,
        reply_context: dict[str, object] | None = None,
        tool_context: ToolContext | None = None,
        author: str | None = None,
        attachments: Sequence[object] | None = None,
        allow_reaction: bool = False,
        allow_reply: bool = True,
        named: bool = False,
    ) -> str | None:
        options = {
            "force_reply": force_reply,
            "reply_context": reply_context,
            "tool_context": tool_context,
            "author": author,
            "attachments": attachments,
            "allow_reaction": allow_reaction,
            "allow_reply": allow_reply,
            "named": named,
        }
        if self._health.available():
            started = self._health.started()
            try:
                reply = await self._primary.generate_contextual_reply(message, conversation_context, **options)
            except asyncio.CancelledError:
                raise
            except LLMBusyError as exc:
                if not force_reply:
                    logger.debug("Random reply skipped: %s", exc)
                    return None
                logger.info("%s, using the fallback model", exc)
            except LLMRefusalError as exc:
                logger.warning("Primary chat model declined a message, using the fallback model: %s", exc)
            except Exception as exc:
                self._health.record_failure(exc)
                logger.warning(
                    "Primary chat model failed (%s), using the fallback model: %s", type(exc).__name__, exc
                )
            else:
                self._health.record_success(started)
                return reply
        return await self._secondary.generate_contextual_reply(message, conversation_context, **options)
