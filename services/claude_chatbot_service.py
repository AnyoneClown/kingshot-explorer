"""Conversational chat replies from Claude.

* A direct mention or reply is answered in plain text by the chat model, which may call
  the read-only tools of ``services.chat_tools`` first.
* A random candidate first passes a cheap yes/no check on the small model, then the
  chat model decides whether it really has something to add.

Every failure is raised, never answered with a stock phrase: ``FallbackChatbotService``
turns a failure into a reply from the NVIDIA model. See docs/ai-providers.md.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

from anthropic import AsyncAnthropic

from services.chat_prompts import (
    EMPTY_DIRECT_MESSAGE,
    RANDOM_REPLY_SCHEMA,
    AmbientDecision,
    ChatPrompt,
    build_gate_prompt,
    build_reply_prompt,
    claude_user_content,
    clean_chat_text,
    history_lines,
    parse_ambient_decision,
    split_reaction,
)
from services.chat_tools import ChatToolRegistry, ToolContext
from services.chatbot_service import ChatReply, IChatbotService
from services.llm_client import (
    CLAUDE,
    ClaudeLLM,
    LLMError,
    LLMRefusalError,
    LLMUsage,
    LLMUsageTracker,
    claude_system,
    claude_text,
    claude_usage,
)
from services.text_utils import truncate_cleanly

logger = logging.getLogger(__name__)


class ClaudeChatbotService(IChatbotService):
    """Contextual replies from a Claude chat model."""

    # A direct mention waits at most this long for a free slot before the fallback
    # model is asked instead.
    QUEUE_WAIT_SECONDS = 30.0
    GATE_MAX_TOKENS = 32

    def __init__(
        self,
        client: AsyncAnthropic,
        *,
        model: str = "claude-sonnet-5-5",
        gate_model: str = "claude-haiku-5-5",
        tools: Optional[ChatToolRegistry] = None,
        max_chat_response_chars: int = 500,
        max_tokens: int = 4096,
        effort: str = "low",
        max_tool_rounds: int = 3,
        max_tool_calls_per_round: int = 4,
        max_concurrent_requests: int = 3,
        reply_timeout_seconds: float = 45.0,
        usage: Optional[LLMUsageTracker] = None,
        now_provider: Optional[Callable[[], datetime]] = None,
    ):
        self._client = client
        self._model = model
        self._tools = tools
        self._max_chat_response_chars = max_chat_response_chars
        # Thinking counts toward this, so it is far above the length of a chat reply.
        self._max_tokens = max_tokens
        self._effort = effort
        self._max_tool_rounds = max(0, max_tool_rounds)
        self._max_tool_calls_per_round = max(1, max_tool_calls_per_round)
        self._semaphore = asyncio.Semaphore(max(1, max_concurrent_requests))
        self._reply_timeout_seconds = reply_timeout_seconds
        self._usage = usage
        self._now = now_provider or (lambda: datetime.now(timezone.utc))
        self._gate = ClaudeLLM(client, gate_model, usage=usage)
        logger.info(
            "ClaudeChatbotService initialized: chat_model=%s gate_model=%s tools=%s",
            model,
            gate_model,
            len(tools) if tools else 0,
        )

    async def generate_contextual_reply(
        self,
        message: str,
        conversation_context: List[Dict[str, object]],
        *,
        force_reply: bool = False,
        reply_context: Optional[Dict[str, object]] = None,
        tool_context: Optional[ToolContext] = None,
        author: Optional[str] = None,
        attachments: Optional[Sequence[object]] = None,
        allow_reaction: bool = False,
        allow_reply: bool = True,
        named: bool = False,
    ) -> Optional[ChatReply]:
        cleaned_message = clean_chat_text(message)
        if not cleaned_message:
            if not force_reply:
                return None
            cleaned_message = EMPTY_DIRECT_MESSAGE
        lines = history_lines(conversation_context)

        if not force_reply and self._semaphore.locked():
            logger.debug("Random reply skipped: Claude chat is busy")
            return None
        try:
            await asyncio.wait_for(self._semaphore.acquire(), timeout=self.QUEUE_WAIT_SECONDS)
        except asyncio.TimeoutError:
            if not force_reply:
                return None
            raise LLMError("Claude chat is busy") from None

        try:
            async with asyncio.timeout(self._reply_timeout_seconds):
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
                        return ChatReply("", reaction=decision.reaction)
                    if decision.action != "reply":
                        return None
                use_tools = bool(
                    force_reply
                    and self._tools
                    and self._max_tool_rounds > 0
                    and tool_context is not None
                    and getattr(tool_context, "guild_id", None)
                )
                prompt = build_reply_prompt(
                    cleaned_message,
                    conversation_context,
                    reply_context,
                    force_reply=force_reply,
                    with_tools=use_tools,
                    json_output=not force_reply,
                    max_reply_chars=self._max_chat_response_chars,
                    author=author,
                    attachments=attachments,
                    allow_reaction=allow_reaction and force_reply,
                    now=self._now(),
                )
                if force_reply:
                    text = await self._converse(prompt, tool_context if use_tools else None)
                    reaction, text = split_reaction(text) if allow_reaction else (None, text)
                    return self._reply(text, language=None, reaction=reaction)
                return self._random_reply(await self._converse(prompt, None, json_schema=RANDOM_REPLY_SCHEMA))
        finally:
            self._semaphore.release()

    # ------------------------------------------------------------------ model calls

    async def _ambient_decision(
        self,
        cleaned_message: str,
        lines: List[str],
        *,
        allow_reply: bool,
        allow_reaction: bool,
        named: bool = False,
        author: Optional[str] = None,
    ) -> AmbientDecision:
        """The small model's call on a message nobody addressed to the bot."""
        prompt = build_gate_prompt(
            cleaned_message, lines, allow_reply=allow_reply, allow_reaction=allow_reaction, named=named, author=author
        )
        response = await self._gate.complete(
            system=prompt.system, user=prompt.user, max_tokens=self.GATE_MAX_TOKENS
        )
        decision = parse_ambient_decision(response.text, allow_reply=allow_reply, allow_reaction=allow_reaction)
        logger.debug("Random reply gate decision=%s", decision.action)
        return decision

    async def _converse(
        self,
        prompt: ChatPrompt,
        tool_context: Optional[ToolContext],
        *,
        json_schema: Optional[dict] = None,
    ) -> str:
        """Ask the chat model, running its tool calls, and return the text of its final answer."""
        output_config: Dict[str, Any] = {"effort": self._effort}
        if json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": json_schema}
        request: Dict[str, Any] = {
            "model": self._model,
            "max_tokens": self._max_tokens,
            "system": claude_system(prompt.system),
            "output_config": output_config,
        }
        if tool_context is not None:
            request["tools"] = self._tools.claude_definitions()
            # Each lookup resends the conversation so far; caching it as it grows makes
            # the later requests of one reply read it at a tenth of the price.
            request["cache_control"] = {"type": "ephemeral"}

        request_id = uuid.uuid4().hex[:12]
        started = time.monotonic()
        messages: List[Dict[str, Any]] = [{"role": "user", "content": claude_user_content(prompt)}]
        tool_names: List[str] = []
        totals = LLMUsage()
        rounds = 0
        try:
            while True:
                # The tool list stays in the request for the final answer (the cached
                # prefix and the model's earlier thinking depend on it); the model is
                # only told that it may not call a tool any more.
                last_round = tool_context is None or rounds >= self._max_tool_rounds
                extra = {"tool_choice": {"type": "none"}} if last_round and tool_context is not None else {}
                response = await self._client.messages.create(**request, messages=messages, **extra)
                rounds += 1
                usage = claude_usage(getattr(response, "usage", None))
                if self._usage is not None:
                    self._usage.record(CLAUDE, self._model, usage)
                if usage is not None:
                    totals = LLMUsage(
                        totals.input_tokens + usage.input_tokens,
                        totals.output_tokens + usage.output_tokens,
                        totals.cache_read_tokens + usage.cache_read_tokens,
                        totals.cache_write_tokens + usage.cache_write_tokens,
                    )
                if response.stop_reason == "refusal":
                    raise LLMRefusalError(f"{self._model} declined the message")

                calls = [block for block in response.content if getattr(block, "type", None) == "tool_use"]
                if last_round or not calls:
                    return claude_text(response)

                # The whole turn goes back unchanged, thinking blocks included.
                messages.append({"role": "assistant", "content": response.content})
                results = await asyncio.gather(
                    *(self._run_tool(index, call, tool_context) for index, call in enumerate(calls))
                )
                messages.append({"role": "user", "content": list(results)})
                tool_names.extend(call.name for call in calls)
        finally:
            logger.info(
                "Claude chat summary: request_id=%s model=%s requests=%s tools=%s input_tokens=%s "
                "output_tokens=%s cache_read_tokens=%s cache_write_tokens=%s elapsed=%.2fs",
                request_id,
                self._model,
                rounds,
                ",".join(tool_names) or "-",
                totals.input_tokens,
                totals.output_tokens,
                totals.cache_read_tokens,
                totals.cache_write_tokens,
                time.monotonic() - started,
            )

    async def _run_tool(self, index: int, call: Any, tool_context: ToolContext) -> Dict[str, Any]:
        if index < self._max_tool_calls_per_round:
            result = await self._tools.execute(call.name, call.input, tool_context)
        else:
            result = json.dumps({"ok": False, "error": "Too many tool calls in one step."})
        block: Dict[str, Any] = {"type": "tool_result", "tool_use_id": call.id, "content": result}
        if result.startswith('{"ok": false'):
            block["is_error"] = True
        return block

    # ------------------------------------------------------------------ answers

    def _reply(self, text: str, *, language: Optional[str], reaction: Optional[str] = None) -> ChatReply:
        text = (text or "").strip()
        if not text and not reaction:
            raise LLMError(f"{self._model} returned an empty reply")
        return ChatReply(
            truncate_cleanly(text, self._max_chat_response_chars), language=language, reaction=reaction
        )

    def _random_reply(self, text: str) -> Optional[ChatReply]:
        """The model's decision on a random candidate; ``None`` when it stays out."""
        try:
            payload = json.loads(text)
        except (TypeError, json.JSONDecodeError) as exc:
            raise LLMError(f"{self._model} returned no JSON for a random reply") from exc
        if not isinstance(payload, dict) or not payload.get("should_reply"):
            return None
        reply = payload.get("reply")
        if not isinstance(reply, str) or not reply.strip():
            return None
        language = payload.get("language")
        return self._reply(
            reply, language=language.strip()[:40] if isinstance(language, str) and language.strip() else None
        )
