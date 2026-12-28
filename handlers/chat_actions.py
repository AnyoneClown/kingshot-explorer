"""Chat tools that do what a slash command does: the bot posts the result with its reply.

When someone mentions the bot with "show player 123456789", "remind us at 20:00 about
bear trap" or "what's on the calendar", the chat model calls one of these tools. Each
one builds the same message as the command (``/player``, ``/reminders``, ``/calendar``)
and puts it in the request's ``ChatOutbox``; the chat handler posts it as a reply to
the member, together with the model's short text.

Rules every tool here keeps:

* The same permissions as the command. Creating a reminder needs a server manager, and
  it is only a preview: nothing is saved until the member who asked presses
  **Save reminder**. A model that misread the time, or was talked into it by someone
  else's message in the history, cannot schedule anything by itself.
* Nothing is posted twice for one reply, even when the fallback model repeats a call.
* Failures become a short error the model explains; nothing is posted then.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, UTC
from typing import Any
from collections.abc import Callable
from zoneinfo import ZoneInfo

import discord

from handlers.calendar_handler import TAB_TODAY, build_digest_view, calendar_error_message
from handlers.command_mentions import mention
from handlers.event_handler import EventPreview
from handlers.i18n import tr
from handlers.reminder_texts import mentioned, repeat_words
from handlers.setup_prompts import bot_can_attach
from handlers.ui import EmbedColors
from services.chat_tools import ChatOutbox, ChatPost, ChatTool, ChatToolRegistry, ToolContext, ToolError
from services.player_info_service import PlayerInfoUnavailableError
from services.reminder_rules import MAX_MESSAGE_LENGTH, MAX_REPEAT_DAYS, NO_PING, ping_labels

logger = logging.getLogger(__name__)

# Only Governor IDs are accepted: an internal player UID looks the same but names nobody here.
_PLAYER_ID = re.compile(r"^\d{1,15}$")
_CLOCK = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_RELATIVE_MINUTES = 60 * 24 * MAX_REPEAT_DAYS
MAX_KINGDOM_NUMBER = 99999


def _require_post_target(context: ToolContext) -> tuple[Any, ChatOutbox]:
    message = context.message
    if message is None or context.outbox is None:
        raise ToolError("Posting is only available when answering a message in a server channel.")
    return message, context.outbox


def _remember_message(view: Any) -> Callable[[Any], None]:
    def keep(sent: Any) -> None:
        view.message = sent

    return keep


# ---------------------------------------------------------------------------
# /player
# ---------------------------------------------------------------------------


def make_player_card_tool(player_info_handler: Any) -> ChatTool:
    async def handler(context: ToolContext, arguments: dict) -> Any:
        message, outbox = _require_post_target(context)
        player_id = str(arguments.get("player_id") or "").strip()
        if not _PLAYER_ID.match(player_id):
            raise ToolError("player_id must be the numeric Governor ID from the in-game profile.")
        key = f"player:{player_id}"
        if outbox.has(key):
            return {"status": "already_posted", "player_id": player_id}
        if not outbox.room_left():
            raise ToolError("No more cards can be posted with this reply.")
        try:
            card = await player_info_handler.build_player_card(player_id)
        except PlayerInfoUnavailableError as error:
            raise ToolError("The player lookup service is unavailable right now.") from error
        await player_info_handler.track_player_card(message.author, player_id, card)
        if card is None:
            raise ToolError(f"No player was found with ID {player_id}. Ask them to check the ID in game.")
        files = [card.file] if card.file else []
        if files and not bot_can_attach(message.channel):
            # Discord would refuse the whole message, the reply with it.
            files = []
            card.embed.set_image(url=None)
        outbox.add(key, ChatPost(embeds=[card.embed], files=files))
        data = card.player_data
        return {
            "status": "card_posted",
            "governor_id": data.get("playerId") or player_id,
            "name": data.get("name"),
            "kingdom": data.get("kingdom"),
            "power": data.get("power"),
            "alliance_tag": data.get("allianceTag"),
            "note": "The profile card is posted under your reply; do not repeat its numbers.",
        }

    return ChatTool(
        name="show_player_profile",
        description=(
            "Post a Kingshot player's profile card in the channel, the same card as /player: name, kingdom, "
            "power, kills, alliance, Mystic Trial and heroes. Use it when someone asks to show, find or check a "
            "player and gives a Governor ID."
        ),
        parameters={
            "type": "object",
            "properties": {
                "player_id": {"type": "string", "description": "Numeric in-game Governor ID."},
            },
            "required": ["player_id"],
            "additionalProperties": False,
        },
        handler=handler,
        # Profile, Mystic Trial ranking and the drawn card: slower than a lookup.
        timeout_seconds=30.0,
    )


# ---------------------------------------------------------------------------
# /reminders
# ---------------------------------------------------------------------------


def reminder_local_time(
    arguments: dict, time_zone: str, now: datetime
) -> tuple[str, str]:
    """("YYYY-MM-DD", "HH:MM") in ``time_zone`` of the moment the model asked for.

    ``in_minutes`` counts from now. Otherwise ``time`` is a clock time in the server's
    timezone, on ``date`` or, without one, at its next occurrence (today, or tomorrow
    when it has passed).
    """
    zone = ZoneInfo(time_zone)
    minutes = arguments.get("in_minutes")
    if minutes is not None:
        try:
            minutes = int(minutes)
        except (TypeError, ValueError):
            raise ToolError("in_minutes must be a whole number of minutes.") from None
        if not 1 <= minutes <= MAX_RELATIVE_MINUTES:
            raise ToolError(f"in_minutes must be between 1 and {MAX_RELATIVE_MINUTES}.")
        local = (now + timedelta(minutes=minutes)).astimezone(zone)
        return local.strftime("%Y-%m-%d"), local.strftime("%H:%M")

    clock = str(arguments.get("time") or "").strip()
    match = _CLOCK.match(clock)
    if not match:
        raise ToolError("Give time as HH:MM in the server's timezone, or in_minutes for a time from now.")
    clock = f"{int(match.group(1)):02d}:{match.group(2)}"
    day = str(arguments.get("date") or "").strip()
    if day:
        if not _DATE.match(day):
            raise ToolError("date must be YYYY-MM-DD.")
        return day, clock
    local_now = now.astimezone(zone)
    hour, minute = int(clock[:2]), int(clock[3:])
    today = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    target = today if today > local_now else today + timedelta(days=1)
    return target.strftime("%Y-%m-%d"), clock


def reminder_preview(draft: Any, warnings: list[str], time_zone: str, guild: Any, locale: str) -> discord.Embed:
    """A reminder asked for in the chat, short: what it says, then when, how often and whom it mentions."""
    # Bold unless the text brings formatting of its own, which two more asterisks would break.
    plain = "\n" not in draft.message and not set("*_`~|") & set(draft.message)
    whom = mentioned(draft.role_names, guild, locale)
    clock = f"{draft.event_time.astimezone(ZoneInfo(time_zone)):%H:%M}"
    facts = [
        f"<t:{int(draft.event_time.timestamp())}:F> ({clock} {time_zone})",
        repeat_words(draft.repeat_every_days, locale),
        tr(locale, f"pings {whom}", f"згадає {whom}") if whom else tr(locale, "pings nobody", "нікого не згадає"),
    ]
    text = [f"**{draft.message}**" if plain else draft.message, ", ".join(filter(None, facts)), *warnings]
    return discord.Embed(description="\n".join(text), color=EmbedColors.INFO)


def reminder_saved(draft: Any, locale: str) -> str:
    """The line the preview turns into once the reminder is saved."""
    when = ", ".join(
        filter(None, (f"<t:{int(draft.event_time.timestamp())}:F>", repeat_words(draft.repeat_every_days, locale)))
    )
    return tr(
        locale,
        f"Reminder saved for {when}. Change it in {mention('reminders')}.",
        f"Нагадування збережено на {when}. Змінити можна в {mention('reminders')}.",
    )


def make_create_reminder_tool(event_handler: Any, *, now_provider=None) -> ChatTool:
    now_provider = now_provider or (lambda: datetime.now(UTC))

    async def handler(context: ToolContext, arguments: dict) -> Any:
        message, outbox = _require_post_target(context)
        author, channel, guild = message.author, message.channel, message.guild
        if guild is None:
            raise ToolError("Reminders can only be created in a server channel.")
        if not await event_handler.can_manage_member(author, guild.id):
            raise ToolError(
                "Only server managers (Manage Server or the bot manager role) can create reminders. "
                "Ask a manager, or see this channel's reminders with /reminders."
            )
        text = str(arguments.get("message") or "").strip()
        if not text:
            raise ToolError("message is required: the text the reminder posts.")
        if len(text) > MAX_MESSAGE_LENGTH:
            raise ToolError(f"message must be at most {MAX_MESSAGE_LENGTH} characters.")
        repeat = arguments.get("repeat_every_days")
        if repeat in ("", 0, "0"):
            repeat = None
        if repeat is not None:
            try:
                repeat = int(repeat)
            except (TypeError, ValueError):
                raise ToolError("repeat_every_days must be a whole number of days.") from None

        # Everyone in the channel reads the preview: it is in the language of the request.
        locale = "uk" if str(arguments.get("language") or "").strip().lower().startswith("uk") else "en"
        time_zone = await event_handler.server_time_zone(guild.id)
        now = now_provider()
        day, clock = reminder_local_time(arguments, time_zone, now)
        try:
            draft, warnings = event_handler.build_draft(
                permissions=channel.permissions_for(author),
                guild=guild,
                channel=channel,
                date=day,
                time=clock,
                message=text,
                repeat_every_days=repeat,
                role_names=["everyone"],
                time_zone=time_zone,
                now=now,
                locale=locale,
            )
        except ValueError as error:
            if getattr(error, "code", None) == "time_in_past":
                # Models count in UTC; without the server's clock they "fix" this with a wrong in_minutes.
                local_now = now.astimezone(ZoneInfo(time_zone))
                raise ToolError(
                    f"{day} {clock} has already passed: it is now {local_now:%Y-%m-%d %H:%M} in {time_zone}, "
                    "the server's timezone. Leave out date to get the next "
                    f"{clock} (tomorrow) and say so in your reply, or ask which time they mean. "
                    "Do not turn a clock time into in_minutes."
                ) from None
            raise ToolError(str(error)) from None

        key = f"reminder:{draft.event_time.isoformat()}:{draft.message}:{draft.repeat_every_days}"
        if outbox.has(key):
            return {"status": "already_posted"}
        view = EventPreview(
            event_handler, author.id, channel.id, draft, reminder_saved(draft, locale), in_chat=True, locale=locale
        )
        embed = reminder_preview(draft, warnings, time_zone, guild, locale)
        outbox.add(key, ChatPost(embeds=[embed], view=view, on_sent=_remember_message(view)))
        local = draft.event_time.astimezone(ZoneInfo(time_zone))
        return {
            "status": "preview_posted",
            "saved": False,
            "posts_at_server_time": f"{local:%Y-%m-%d %H:%M} ({time_zone})",
            "posts_at_utc": draft.event_time.isoformat(timespec="minutes"),
            "discord_timestamp": f"<t:{int(draft.event_time.timestamp())}:F>",
            "repeat_every_days": draft.repeat_every_days,
            "pings": [] if draft.role_names == [NO_PING] else ping_labels(draft.role_names),
            "note": (
                "A preview is posted under your reply. Nothing is saved until the person who asked presses "
                f"{view.save.label}; tell them so in one line."
            ),
        }

    return ChatTool(
        name="create_reminder",
        description=(
            "Prepare a reminder the bot posts in this channel, the same as /reminders: a preview with a "
            "Save reminder button is posted, and the reminder is saved only when the person who asked "
            "presses it. Only server managers may do this. It pings @everyone when they are allowed to. "
            "Give either in_minutes, or time (and optionally date) in the server's timezone."
        ),
        parameters={
            "type": "object",
            "properties": {
                "language": {
                    "type": "string",
                    "enum": ["en", "uk"],
                    "description": "The language of the request: uk when it is in Ukrainian, en otherwise.",
                },
                "message": {
                    "type": "string",
                    "description": (
                        "What the channel reads when the reminder is posted, at that moment, in the language of "
                        "the request: 'Bear Trap starts now!', not 'Bear Trap tomorrow at 20:00'."
                    ),
                },
                "time": {
                    "type": "string",
                    "description": (
                        "Clock time HH:MM in the server's timezone, as the member wrote it. Without date it is the "
                        "next time this clock time comes (today, or tomorrow when it has passed)."
                    ),
                },
                "date": {"type": "string", "description": "Optional date YYYY-MM-DD for time."},
                "in_minutes": {
                    "type": "integer",
                    "description": (
                        "Only for a request like 'in 2 hours' (120): post this many minutes from now. "
                        "For a clock time ('at 20:00') use time."
                    ),
                },
                "repeat_every_days": {
                    "type": "integer",
                    "description": "Repeat every N days (1 = daily, 7 = weekly). Omit for a one-time reminder.",
                },
            },
            "required": ["message"],
            "additionalProperties": False,
        },
        handler=handler,
    )


# ---------------------------------------------------------------------------
# /calendar
# ---------------------------------------------------------------------------


def make_calendar_card_tool(calendar_handler: Any, guild_configuration_service: Any = None) -> ChatTool:
    async def handler(context: ToolContext, arguments: dict) -> Any:
        message, outbox = _require_post_target(context)
        kingdom = arguments.get("kingdom")
        try:
            kingdom = int(kingdom) if kingdom not in (None, "") else None
        except (TypeError, ValueError):
            raise ToolError("kingdom must be a number.") from None
        if kingdom is None and guild_configuration_service is not None:
            settings = await guild_configuration_service.get_settings(context.guild_id)
            kingdom = getattr(settings, "kingdom_id", None)
        if not kingdom or not 1 <= int(kingdom) <= MAX_KINGDOM_NUMBER:
            raise ToolError(
                "No kingdom is set for this server. Ask which kingdom, or a server manager can set it in /settings."
            )
        kingdom = int(kingdom)
        key = f"calendar:{kingdom}"
        if outbox.has(key):
            return {"status": "already_posted", "kingdom": kingdom}
        if not outbox.room_left():
            raise ToolError("No more cards can be posted with this reply.")
        try:
            calendar = await calendar_handler.service.get_calendar(kingdom)
        except Exception as error:
            raise ToolError(calendar_error_message(error, kingdom)) from None
        embeds, files = await calendar_handler.build_message(
            calendar, TAB_TODAY, pictures=bot_can_attach(message.channel)
        )
        outbox.add(key, ChatPost(embeds=embeds, files=files, view=build_digest_view(kingdom)))
        return {
            "status": "card_posted",
            "kingdom": kingdom,
            "note": "Today's calendar card is posted under your reply, with buttons for this and next week.",
        }

    return ChatTool(
        name="show_event_calendar",
        description=(
            "Post the kingdom's event calendar card in the channel, the same as /calendar: what is on today, "
            "with buttons for this week and next week. Use it when someone asks to show the calendar or the "
            "events. For a question about one event, get_event_calendar answers without posting a card."
        ),
        parameters={
            "type": "object",
            "properties": {
                "kingdom": {"type": "integer", "description": "Kingdom number. Omit to use this server's kingdom."},
            },
            "additionalProperties": False,
        },
        handler=handler,
        timeout_seconds=25.0,
    )


def register_chat_actions(
    registry: ChatToolRegistry,
    *,
    player_info_handler: Any = None,
    event_handler: Any = None,
    calendar_handler: Any = None,
    guild_configuration_service: Any = None,
) -> list[str]:
    """Add the posting tools whose handlers exist; returns their names."""
    tools: list[ChatTool] = []
    if player_info_handler is not None:
        tools.append(make_player_card_tool(player_info_handler))
    if event_handler is not None:
        tools.append(make_create_reminder_tool(event_handler))
    if calendar_handler is not None:
        tools.append(make_calendar_card_tool(calendar_handler, guild_configuration_service))
    for tool in tools:
        registry.register(tool)
    names = [tool.name for tool in tools]
    logger.info("Chat action tools available: %s", ", ".join(names) or "none")
    return names


async def send_chat_posts(
    message: Any,
    text: str | None,
    posts: list[ChatPost],
    *,
    allowed_mentions: Any = None,
) -> bool:
    """Reply to ``message`` with ``text`` and the tools' posts; returns whether anything was posted.

    The text goes with the first post. When Discord refuses a post (for example no
    Attach Files permission) the text is still sent on its own.
    """
    allowed_mentions = allowed_mentions or discord.AllowedMentions.none()
    text_sent = not text
    posted = False
    for post in posts:
        kwargs: dict[str, Any] = {"allowed_mentions": allowed_mentions, "mention_author": False}
        if not text_sent:
            kwargs["content"] = text
        if post.embeds:
            kwargs["embeds"] = post.embeds
        if post.files:
            kwargs["files"] = post.files
        if post.view is not None:
            kwargs["view"] = post.view
        try:
            sent = await message.reply(**kwargs)
        except discord.HTTPException as error:
            logger.warning(
                "Could not post a chat tool card in channel %s: %s",
                getattr(message.channel, "id", None),
                error,
            )
            continue
        text_sent = posted = True
        if post.on_sent is not None:
            post.on_sent(sent)
    if not text_sent:
        await message.reply(content=text, allowed_mentions=allowed_mentions, mention_author=False)
        posted = True
    return posted
