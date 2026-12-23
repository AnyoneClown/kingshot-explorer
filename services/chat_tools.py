"""Tools the chat model may call, scoped to the Discord server it is talking in.

Each tool is a thin adapter over an existing service. Adapters never raise: every
failure becomes a short JSON error the model can explain. Tool results are untrusted
data (they contain player names, reminder text and knowledge-base content written by
other people), and the chat system prompt says so.

The tools here only read. Tools that post something in the channel (a player card, a
reminder preview) live in ``handlers/chat_actions.py``: they put a ``ChatPost`` in the
request's ``ChatOutbox`` and the chat handler sends it with the reply.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, UTC
from typing import Any
from collections.abc import Awaitable, Callable, Iterable

from services.kingshot_calendar_service import KingdomNotTrackedError
from services.leaderboard_service import town_center_name
from services.text_utils import positive_int

logger = logging.getLogger(__name__)

ToolHandler = Callable[["ToolContext", dict], Awaitable[Any]]


@dataclass
class ChatPost:
    """A message a tool wants posted with the chat reply: a card, a preview with buttons.

    ``embeds``, ``files`` and ``view`` are Discord objects; this module does not need to
    know them. ``on_sent`` receives the posted message (a view keeps it to expire itself).
    """

    embeds: list = field(default_factory=list)
    files: list = field(default_factory=list)
    view: Any = None
    on_sent: Callable[[Any], None] | None = None


class ChatOutbox:
    """What the tools of one chat reply want posted, in order, at most ``max_posts``.

    A post is keyed by what it shows: when the fallback model answers after the first
    one failed and calls the same tool again, the card is not posted twice.
    """

    def __init__(self, max_posts: int = 3):
        self._posts: dict[str, ChatPost] = {}
        self._max_posts = max(0, max_posts)

    def has(self, key: str) -> bool:
        return key in self._posts

    def room_left(self) -> bool:
        return len(self._posts) < self._max_posts

    def add(self, key: str, post: ChatPost) -> None:
        if key in self._posts:
            return
        if not self.room_left():
            raise ToolError("No more cards can be posted with this reply.")
        self._posts[key] = post

    @property
    def posts(self) -> list[ChatPost]:
        return list(self._posts.values())

    def __len__(self) -> int:
        return len(self._posts)


@dataclass(frozen=True)
class ToolContext:
    """Where the conversation happens. Tools may only read data for this guild/channel.

    ``message`` is the Discord message being answered and ``outbox`` collects what tools
    post with the reply; without them the posting tools refuse.
    """

    guild_id: int
    channel_id: int | None = None
    user_id: int | None = None
    message: Any = field(default=None, compare=False, repr=False)
    outbox: ChatOutbox | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class ChatTool:
    name: str
    description: str
    parameters: dict
    handler: ToolHandler
    # Overrides the registry's limit for a tool that draws a picture or waits on slow lookups.
    timeout_seconds: float | None = None

    def definition(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def claude_definition(self) -> dict:
        """The same tool in the Claude Messages API format."""
        return {"name": self.name, "description": self.description, "input_schema": self.parameters}


class ToolError(Exception):
    """A user-facing tool failure (bad arguments, missing data)."""


class ChatToolRegistry:
    """Holds the available tools and executes calls safely."""

    def __init__(
        self,
        tools: Iterable[ChatTool] = (),
        *,
        timeout_seconds: float = 15.0,
        max_result_chars: int = 9000,
    ):
        self._tools: dict[str, ChatTool] = {}
        self._timeout_seconds = timeout_seconds
        self._max_result_chars = max_result_chars
        for tool in tools:
            self.register(tool)

    def register(self, tool: ChatTool) -> None:
        self._tools[tool.name] = tool

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def __len__(self) -> int:
        return len(self._tools)

    def __bool__(self) -> bool:
        return bool(self._tools)

    def definitions(self) -> list[dict]:
        return [tool.definition() for tool in self._tools.values()]

    def claude_definitions(self) -> list[dict]:
        return [tool.claude_definition() for tool in self._tools.values()]

    async def execute(self, name: str, arguments: Any, context: ToolContext) -> str:
        """Run one tool call and return its JSON result. Never raises."""
        tool = self._tools.get(name)
        if tool is None:
            return self._encode({"ok": False, "error": f"Unknown tool {name!r}."})
        if context is None or not context.guild_id:
            return self._encode({"ok": False, "error": "Tools are only available inside a server."})

        try:
            parsed = self._parse_arguments(arguments)
        except ToolError as exc:
            return self._encode({"ok": False, "error": str(exc)})

        try:
            timeout = tool.timeout_seconds or self._timeout_seconds
            data = await asyncio.wait_for(tool.handler(context, parsed), timeout=timeout)
            payload = {"ok": True, "data": data}
        except ToolError as exc:
            payload = {"ok": False, "error": str(exc)}
        except TimeoutError:
            logger.warning("Chat tool %s timed out in guild %s", name, context.guild_id)
            payload = {"ok": False, "error": "The data source did not answer in time."}
        except Exception:
            logger.warning("Chat tool %s failed in guild %s", name, context.guild_id, exc_info=True)
            payload = {"ok": False, "error": "The data source is unavailable right now."}

        logger.info("Chat tool %s executed in guild %s ok=%s", name, context.guild_id, payload["ok"])
        return self._encode(payload)

    @staticmethod
    def _parse_arguments(arguments: Any) -> dict:
        if arguments is None or arguments == "":
            return {}
        if isinstance(arguments, dict):
            return arguments
        try:
            parsed = json.loads(arguments)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ToolError("Tool arguments must be a JSON object.") from exc
        if parsed is None:
            return {}
        if not isinstance(parsed, dict):
            raise ToolError("Tool arguments must be a JSON object.")
        return parsed

    def _encode(self, payload: dict) -> str:
        """The result as JSON the model can read whole: long lists lose their last entries."""
        encoded = json.dumps(payload, ensure_ascii=False, default=_json_default)
        if len(encoded) <= self._max_result_chars:
            return encoded
        shorter = json.loads(encoded)
        shorter["truncated"] = True
        while (longest := _longest_list(shorter)) is not None:
            del longest[-max(1, len(longest) // 8):]
            encoded = json.dumps(shorter, ensure_ascii=False)
            if len(encoded) <= self._max_result_chars:
                return encoded
        return json.dumps(
            {"ok": payload.get("ok", False), "truncated": True, "data_preview": encoded[: self._max_result_chars]},
            ensure_ascii=False,
        )


def _longest_list(value: Any) -> list | None:
    """The list that takes the most room in a decoded JSON value, of those with more than one entry."""
    best: list | None = None
    size = 0
    waiting = [value]
    while waiting:
        item = waiting.pop()
        if isinstance(item, list) and len(item) > 1:
            length = len(json.dumps(item, ensure_ascii=False))
            if length > size:
                best, size = item, length
        waiting.extend(item.values() if isinstance(item, dict) else item if isinstance(item, list) else ())
    return best


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime):
        return _iso(value)
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """Read ``name`` from a dict or an object (service return shapes may be either)."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat(timespec="minutes")
    if isinstance(value, date):
        return value.isoformat()
    return str(value) if value is not None else None


def _discord_timestamp(value: Any) -> str | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return f"<t:{int(value.timestamp())}:F>"


def _clip(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Reminders (EventSchedulerService.get_events_for_channel / get_events_for_guild)
# ---------------------------------------------------------------------------


def make_reminders_tool(event_scheduler_service: Any, *, now_provider=None, limit: int = 10) -> ChatTool:
    now_provider = now_provider or (lambda: datetime.now(UTC))

    # Channel scope only: a server-wide listing would reveal reminders from private
    # channels (e.g. officer chats) to anyone who can mention the bot.
    async def handler(context: ToolContext, arguments: dict) -> Any:
        del arguments
        if context.channel_id is None:
            raise ToolError("No channel is available for this request.")
        scope = "channel"
        events = await event_scheduler_service.get_events_for_channel(context.channel_id)

        now = now_provider()
        upcoming = []
        for event in events or []:
            when = _field(event, "event_time")
            if isinstance(when, datetime):
                aware = when if when.tzinfo else when.replace(tzinfo=UTC)
                if aware < now:
                    continue
            upcoming.append(event)
        upcoming.sort(key=lambda event: _iso(_field(event, "event_time")) or "")
        return {
            "scope": scope,
            "count": len(upcoming),
            "reminders": [
                {
                    "id": _field(event, "id"),
                    "time_utc": _iso(_field(event, "event_time")),
                    "discord_timestamp": _discord_timestamp(_field(event, "event_time")),
                    "message": _clip(_field(event, "message"), 200),
                    "repeat_every_days": _field(event, "repeat_every_days"),
                }
                for event in upcoming[:limit]
            ],
        }

    properties: dict = {}
    description = "List upcoming scheduled reminders/events in the current channel, soonest first."
    return ChatTool(
        name="list_upcoming_reminders",
        description=description + " discord_timestamp can be pasted into the reply to show local time.",
        parameters={"type": "object", "properties": properties, "additionalProperties": False},
        handler=handler,
    )


# ---------------------------------------------------------------------------
# Gift codes (GiftCodeService.get_available_gift_codes)
# ---------------------------------------------------------------------------


def make_gift_codes_tool(gift_code_service: Any, *, limit: int = 15) -> ChatTool:
    async def handler(_context: ToolContext, _arguments: dict) -> Any:
        response = await gift_code_service.get_available_gift_codes()
        if not isinstance(response, dict) or not response.get("success"):
            raise ToolError("The gift code list could not be retrieved right now.")
        codes = [row for row in response.get("data") or [] if isinstance(row, dict) and row.get("code")]
        return {
            "count": len(codes),
            "codes": [
                {"code": _clip(row.get("code"), 40), "expires_at": row.get("expiresAt") or row.get("expires_at")}
                for row in codes[:limit]
            ],
            "note": "Players can redeem codes in game; bot admins can use /giftadmin redeem.",
        }

    return ChatTool(
        name="list_active_gift_codes",
        description="List currently active Kingshot gift codes and when they expire.",
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        handler=handler,
    )


# ---------------------------------------------------------------------------
# Governor lookup (JeabslistService.get_player)
# ---------------------------------------------------------------------------

_GOVERNOR_ID = re.compile(r"^\d{4,12}$")


def make_governor_lookup_tool(kingshot_data_service: Any) -> ChatTool:
    async def handler(_context: ToolContext, arguments: dict) -> Any:
        governor_id = str(arguments.get("governor_id") or "").strip()
        if not _GOVERNOR_ID.match(governor_id):
            raise ToolError("governor_id must be the numeric in-game Governor ID (4-12 digits).")
        result = await kingshot_data_service.get_player(governor_id)
        if not isinstance(result, dict) or not result.get("success"):
            status = result.get("status_code") if isinstance(result, dict) else None
            if status == 404:
                raise ToolError("No player was found with that Governor ID.")
            raise ToolError("The player lookup service is unavailable right now.")
        data = result.get("data")
        if not isinstance(data, dict):
            raise ToolError("The player lookup returned no profile.")
        alliance = data.get("alliance") if isinstance(data.get("alliance"), dict) else {}
        # A 0 is a number that was not collected yet. It is left out, or the model would report it.
        numbers = {
            "kingdom_id": positive_int(data.get("kingdom")),
            "power": positive_int(data.get("power")),
            "town_center": town_center_name(positive_int(data.get("town_hall_level"))),
            "vip": positive_int(data.get("vip")),
            "kills": positive_int(data.get("kills")),
            "mystic_trial_score": positive_int(data.get("mystic_trial_score")),
        }
        return {
            "governor_id": data.get("id") or governor_id,
            "name": _clip(data.get("name"), 40),
            **{name: value for name, value in numbers.items() if value is not None},
            "alliance": {"tag": alliance.get("abbr"), "name": _clip(alliance.get("name"), 40)}
            if alliance.get("name") or alliance.get("abbr")
            else None,
        }

    return ChatTool(
        name="lookup_governor",
        description=(
            "Look up a Kingshot player's public profile (name, kingdom, alliance, power, kills, Town Center, "
            "Mystic Trial stages) by Governor ID. A value that is missing is not known."
        ),
        parameters={
            "type": "object",
            "properties": {"governor_id": {"type": "string", "description": "Numeric in-game Governor ID."}},
            "required": ["governor_id"],
            "additionalProperties": False,
        },
        handler=handler,
    )


# ---------------------------------------------------------------------------
# Knowledge search (KingshotRAGService.search)
# ---------------------------------------------------------------------------


# A filtered search whose best chunk is farther than this also searches without the filter.
FILTER_FALLBACK_DISTANCE = 0.55


def make_knowledge_search_tool(rag_service: Any, *, max_distance: float | None = None, limit: int = 4) -> ChatTool:
    cutoff = max_distance if max_distance is not None else getattr(rag_service, "max_distance", 0.7)

    async def handler(_context: ToolContext, arguments: dict) -> Any:
        query = " ".join(str(arguments.get("query") or "").split())[:300]
        if not query:
            raise ToolError("query is required.")
        entity_type = " ".join(str(arguments.get("entity_type") or "").split()) or None
        chunks = await rag_service.search(query, limit=limit, entity_type=entity_type)
        matches = [chunk for chunk in chunks or [] if float(_field(chunk, "distance", 99)) <= cutoff]
        best = min((float(_field(chunk, "distance", 99)) for chunk in matches), default=99.0)
        if entity_type and best > FILTER_FALLBACK_DISTANCE:
            # The model guesses filters ("building" for governor gear); a wrong guess must not
            # hide the right answer, so also search everything and keep the closest chunks.
            unfiltered = await rag_service.search(query, limit=limit)
            merged = {
                str(_field(chunk, "chunk_id", id(chunk))): chunk
                for chunk in matches + [c for c in unfiltered or [] if float(_field(c, "distance", 99)) <= cutoff]
            }
            matches = sorted(merged.values(), key=lambda chunk: float(_field(chunk, "distance", 99)))[:limit]
        if not matches:
            return {"results": [], "note": "No matching knowledge in the Kingshot knowledge base."}
        return {
            "results": [
                {
                    "name": _clip(_field(chunk, "name"), 80),
                    "type": _field(chunk, "entity_type"),
                    "content": _clip(_field(chunk, "content"), 900),
                    "data": _clip(json.dumps(_field(chunk, "entity_data") or {}, ensure_ascii=False), 500),
                    "relevance": round(1 - float(_field(chunk, "distance", 1)), 3),
                }
                for chunk in matches
            ]
        }

    return ChatTool(
        name="search_kingshot_knowledge",
        description=(
            "Search the curated Kingshot game knowledge base: heroes (stats, skills per level, "
            "exclusive weapons, tier lists by role), buildings and Truegold upgrade costs, pets, "
            "masters, research (Academy, War Academy, Advanced Truegold, Alliance), governor gear "
            "and charms. Use it for game questions before answering from memory."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to look up, in English."},
                "entity_type": {
                    "type": "string",
                    "description": (
                        "Optional filter: hero, hero_tier_list, building, pet, master, academy_research, "
                        "war_academy_research, advanced_truegold_research, alliance_research, "
                        "truegold_requirements, governor_gear_overview or governor_charm_overview. "
                        "Leave it out when unsure."
                    ),
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        handler=handler,
    )


# ---------------------------------------------------------------------------
# Kingdom event calendar (KingshotCalendarService, kingshot.net)
# ---------------------------------------------------------------------------


def make_event_calendar_tool(
    calendar_service: Any,
    guild_configuration_service: Any = None,
    *,
    now_provider=None,
    limit: int = 20,
    upcoming_days: int = 14,
) -> ChatTool:
    now_provider = now_provider or (lambda: datetime.now(UTC))

    def status(value: Any) -> dict | None:
        if value is None:
            return None
        target = _field(value, "target")
        return {
            "number": _field(value, "number"),
            "phase": _field(value, "phase_name") or _field(value, "phase"),
            # For the phase "countdown" this is when it starts; otherwise when the phase ends.
            "phase_changes_utc": _iso(target),
            "discord_timestamp": _discord_timestamp(target),
        }

    def row(event: Any) -> dict:
        return {
            "title": _clip(_field(event, "display_title"), 80),
            "category": str(_field(event, "category") or "").lower(),
            "starts_utc": _iso(_field(event, "start")),
            "ends_utc": _iso(_field(event, "end")),
            "ends_discord_timestamp": _discord_timestamp(_field(event, "end")),
            "date_confirmed": not _field(event, "estimated", False),
        }

    async def handler(context: ToolContext, arguments: dict) -> Any:
        kingdom = _int_or_none(arguments.get("kingdom"))
        if kingdom is None and guild_configuration_service is not None:
            settings = await guild_configuration_service.get_settings(context.guild_id)
            kingdom = _int_or_none(_field(settings, "kingdom_id"))
        if kingdom is None or kingdom <= 0:
            raise ToolError(
                "No kingdom is set for this server. Ask which kingdom, or a server manager can set it in /settings."
            )
        try:
            calendar = await calendar_service.get_calendar(kingdom)
        except Exception as error:
            if isinstance(error, KingdomNotTrackedError):
                raise ToolError(f"Kingdom {kingdom} is not on the kingshot.net calendar.") from error
            raise ToolError("The event calendar (kingshot.net) is unavailable right now.") from error

        now = now_provider()
        horizon = now + timedelta(days=upcoming_days)
        # Packs are shop offers; they would crowd out the events people ask about.
        events = [event for event in _field(calendar, "events", ()) if _field(event, "category") != "PACK"]
        running = sorted(
            (event for event in events if event.start <= now < event.end), key=lambda event: event.end
        )
        upcoming = sorted(
            (event for event in events if now < event.start <= horizon), key=lambda event: event.start
        )
        return {
            "kingdom": kingdom,
            "now_utc": _iso(now),
            "kvk": status(_field(calendar, "kvk")),
            "transfer": status(_field(calendar, "transfer")),
            "running_now": [row(event) for event in running[:limit]],
            "upcoming": [row(event) for event in upcoming[:limit]],
            "note": (
                "Game time is UTC. Only this week and the next are known. "
                "Members can open the full calendar with /calendar."
            ),
        }

    return ChatTool(
        name="get_event_calendar",
        description=(
            "Kingshot in-game event calendar of a kingdom: the running or next KvK and transfer, "
            "events running now and events starting within two weeks. Uses this server's kingdom "
            "unless another kingdom number is given."
        ),
        parameters={
            "type": "object",
            "properties": {
                "kingdom": {
                    "type": "integer",
                    "description": "Kingdom number. Omit to use this server's kingdom.",
                }
            },
            "additionalProperties": False,
        },
        handler=handler,
    )


def build_chat_tool_registry(
    *,
    event_scheduler_service: Any = None,
    gift_code_service: Any = None,
    kingshot_data_service: Any = None,
    rag_service: Any = None,
    rag_max_distance: float | None = None,
    calendar_service: Any = None,
    guild_configuration_service: Any = None,
) -> ChatToolRegistry:
    """Build the default read-only registry from whichever services are available."""
    tools: list[ChatTool] = []
    if event_scheduler_service is not None:
        tools.append(make_reminders_tool(event_scheduler_service))
    if gift_code_service is not None:
        tools.append(make_gift_codes_tool(gift_code_service))
    if kingshot_data_service is not None:
        tools.append(make_governor_lookup_tool(kingshot_data_service))
    if rag_service is not None:
        tools.append(make_knowledge_search_tool(rag_service, max_distance=rag_max_distance))
    if calendar_service is not None:
        tools.append(make_event_calendar_tool(calendar_service, guild_configuration_service))
    registry = ChatToolRegistry(tools)
    logger.info("Chat tools available: %s", ", ".join(registry.names) or "none")
    return registry
