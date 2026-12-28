"""What reminders and event pings are called, and what is said about them, in both languages.

``services/reminder_rules.py`` and ``services/calendar_ping_service.py`` give a code and an
English sentence for everything they refuse: the web site has words of its own for each code,
and Discord says them from here, in the reader's language.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, UTC
from typing import Any
from collections.abc import Callable

import discord

from handlers.command_mentions import mention
from handlers.i18n import plural_uk, tr
from services.calendar_ping_service import parse_details
from services.event_scheduler_service import ScheduledEvent
from services.reminder_rules import (
    EVERYONE_NAMES,
    HERE_NAMES,
    MAX_MESSAGE_LENGTH,
    MAX_REPEAT_DAYS,
    NO_PING,
    ReminderProblem,
    find_role,
)

# --- names, where Discord formats nothing: menus, questions, pictures ----------------------

# What Discord draws as a time, a mention, a command or an emoji only inside a text.
DISCORD_CODES = re.compile(r"<t:-?\d+(?::[A-Za-z])?>|<@[!&]?\d+>|<#\d+>|<a?:\w+:\d+>")
_COMMAND = re.compile(r"</([^:<>]+):\d+>")
_LINE_START = re.compile(r"^\s*(?:#{1,3} |-# |>{1,3} |[-*] )+")
_LINK = re.compile(r"\[([^\]]+)\]\(<?https?://[^)]*\)")
_FORMATTED = re.compile(r"(\*{1,3}|~~|\|\||`{1,3}|__)(?=\S)(.+?)(?<=\S)\1|(?<!\w)_(?=\S)(.+?)(?<=\S)_(?!\w)")


def plain_text(text: str) -> str:
    """One line of a message without what only a formatted text shows: ``**``, ``<t:…>``, mentions."""
    text = _COMMAND.sub(r"/\1", DISCORD_CODES.sub(" ", str(text)))
    text = _LINK.sub(r"\1", _LINE_START.sub("", text))
    before = None
    while before != text:
        before, text = text, _FORMATTED.sub(lambda found: found[2] or found[3], text)
    # Bold that goes on in the next line is left open here.
    text = " ".join(text.replace("**", "").split())
    return re.sub(r" ([,.;:!?])", r"\1", text).strip(" ·")


def reminder_name(event: ScheduledEvent, limit: int = 80) -> str:
    """What a reminder is called in a list: the events of an event ping, the first line with
    words of any other. Empty when it has none."""
    details = parse_details(event.calendar_details) if event.from_calendar else None
    if details is not None:
        name = details.names
    else:
        name = next(filter(None, map(plain_text, event.message.splitlines())), "")
    return name if len(name) <= limit else name[: limit - 1].rstrip() + "…"


def repeat_words(days: int | None, locale: Any = None) -> str:
    """``every 2 days`` / ``кожні 2 дні``; empty for a reminder that comes once."""
    if not days:
        return ""
    if days == 1:
        return tr(locale, "every day", "щодня")
    counted = plural_uk(days, "день", "дні", "днів")
    return tr(locale, f"every {days} days", ("кожен " if counted.endswith("день") else "кожні ") + counted)


def mentioned(role_names: Any, guild: Any = None, locale: Any = None) -> str:
    """Whom a stored reminder mentions, for a private text: ``@everyone, <@&5>``. Empty for
    nobody; a reminder stored without targets has always mentioned @everyone."""
    found = []
    for name in [str(name).strip() for name in role_names or () if str(name).strip()] or ["everyone"]:
        lowered = name.casefold()
        if lowered == NO_PING:
            continue
        if lowered in EVERYONE_NAMES or lowered in HERE_NAMES:
            found.append("@here" if lowered in HERE_NAMES else "@everyone")
            continue
        role = find_role(guild, name)
        if role is not None:
            found.append(f"<@&{role.id}>")
        elif name.isdigit():
            found.append(tr(locale, "a deleted role", "видалену роль"))
        else:
            found.append(discord.utils.escape_markdown(f"@{name.lstrip('@')}"))
    return ", ".join(dict.fromkeys(found))


# --- why a reminder cannot be saved --------------------------------------------------------


def form_problem(
    source: Any, problem: ReminderProblem, *, when: str = "", repeat: str = "", tomorrow: datetime | None = None
) -> tuple[str, str]:
    """(title, text) for a reminder that cannot be saved: what happened, and what to do.

    ``when`` and ``repeat`` are as typed; ``tomorrow`` is the day of the examples.
    """
    code = problem.code
    day = tomorrow or datetime.now(UTC) + timedelta(days=1)
    if code == "invalid_time":
        return (
            tr(source, f"I can't read the time “{when}”", f"Не вдалося прочитати час «{when}»"),
            tr(
                source,
                f"Write 20:00, {day:%d.%m} 20:00 or {day:%Y-%m-%d} 20:00.",
                f"Напишіть 20:00, {day:%d.%m} 20:00 або {day:%Y-%m-%d} 20:00.",
            ),
        )
    if code == "time_in_past":
        stamp = f"<t:{int(problem.at.timestamp())}:F>" if problem.at is not None else f"“{when}”"
        return (
            tr(source, "That time has already passed", "Цей час уже минув"),
            tr(source, f"It was {stamp}. Write a later one.", f"Це було {stamp}. Вкажіть пізніший."),
        )
    if code == "time_does_not_exist":
        return (
            tr(source, "There is no such time that day", "Того дня такого часу немає"),
            tr(
                source,
                "The clocks move forward over it. Choose another time.",
                "Годинники саме тоді переводять уперед. Оберіть інший час.",
            ),
        )
    if code == "time_is_ambiguous":
        return (
            tr(source, "That time comes twice that day", "Того дня цей час настає двічі"),
            tr(
                source,
                "The clocks move back then. Choose a time outside that hour.",
                "Годинники саме тоді переводять назад. Оберіть час поза цією годиною.",
            ),
        )
    if code == "invalid_repeat":
        return (
            tr(source, f"“{repeat}” is not a number of days", f"«{repeat}» не є кількістю днів"),
            tr(
                source,
                f"Write a whole number from 1 to {MAX_REPEAT_DAYS}, or leave it empty for a reminder that comes once.",
                f"Напишіть ціле число від 1 до {MAX_REPEAT_DAYS} або залиште поле порожнім для одного разу.",
            ),
        )
    if code == "invalid_message":
        return (
            tr(source, "The text is empty or too long", "Текст порожній або задовгий"),
            tr(
                source,
                f"Write from 1 to {MAX_MESSAGE_LENGTH} characters.",
                f"Напишіть від 1 до {MAX_MESSAGE_LENGTH} символів.",
            ),
        )
    if code == "invalid_time_zone":
        return (
            tr(source, "The server's time zone is not valid", "Часовий пояс сервера неправильний"),
            tr(
                source,
                f"A server manager can set it in {mention('settings')}, for example Europe/Kyiv.",
                f"Менеджер сервера може вказати його в {mention('settings')}, наприклад Europe/Kyiv.",
            ),
        )
    if code == "bot_cannot_post":
        return (
            tr(source, "I can't post in this channel", "Я не можу писати в цьому каналі"),
            tr(
                source,
                "Give me **View Channel** and **Send Messages** here.",
                "Дайте мені тут дозволи **Переглядати канал** і **Надсилати повідомлення**.",
            ),
        )
    assert code == "cannot_post", code
    return (
        tr(source, "You can't post in this channel", "Ви не можете писати в цьому каналі"),
        tr(
            source,
            "Create the reminder in a channel where you may write.",
            "Створіть нагадування в каналі, де можете писати.",
        ),
    )


def cannot_mention(source: Any, whom: str) -> str:
    """The author may not mention ``whom`` in the reminder's channel."""
    return tr(
        source,
        f"You may not mention {whom} in this channel, so the reminder is posted without that mention.",
        f"Ви не можете згадувати {whom} у цьому каналі, тож нагадування вийде без цієї згадки.",
    )


def bot_cannot_mention(source: Any) -> str:
    return tr(
        source,
        "I may not mention that in this channel, so nobody is notified. Give me **Mention @everyone, @here, and "
        "All Roles** here, or make the role mentionable.",
        "Я не можу згадувати це в цьому каналі, тож сповіщення ніхто не отримає. Дайте мені тут дозвіл "
        "**Згадувати @everyone, @here та всі ролі** або зробіть роль доступною для згадок.",
    )


# --- why event pings cannot be saved -------------------------------------------------------


def ping_problem(source: Any, code: str, channel_id: int | None) -> tuple[str, str]:
    """(title, text) for a choice ``check_ping_settings`` refuses."""
    if code == "cannot_post":
        return (
            tr(source, "You can't post in that channel", "Ви не можете писати в тому каналі"),
            tr(
                source,
                "Pings go only where you may write yourself. Pick another channel.",
                "Сповіщення виходять лише там, де можете писати ви. Оберіть інший канал.",
            ),
        )
    if code == "bot_cannot_post":
        return (
            tr(source, "I can't post in that channel", "Я не можу писати в тому каналі"),
            tr(
                source,
                f"Give me **View Channel** and **Send Messages** in <#{channel_id}>, or pick another channel.",
                f"Дайте мені в <#{channel_id}> дозволи **Переглядати канал** і **Надсилати повідомлення** "
                "або оберіть інший канал.",
            ),
        )
    if code == "unknown_role":
        return (
            tr(source, "That role was deleted", "Цю роль видалено"),
            tr(source, "Pick another one.", "Оберіть іншу."),
        )
    return (
        tr(source, "This can't be saved", "Це не вдалося зберегти"),
        tr(source, f"Run {mention('reminders')} and open the pings again.", f"Виконайте {mention('reminders')} і відкрийте сповіщення знову."),
    )


def ping_warning(source: Any, code: str) -> str:
    """What a manager is told about pings that are saved but will not notify as chosen."""
    if code == "ping_dropped":
        return tr(
            source,
            "You may not mention that in this channel, so the pings are posted without a mention.",
            "Ви не можете згадувати це в цьому каналі, тож сповіщення виходитимуть без згадки.",
        )
    return bot_cannot_mention(source)


# --- what went wrong the last time ---------------------------------------------------------


def _missed(found: re.Match) -> tuple[str, str]:
    due = datetime.strptime(found[2], "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
    moment = f"<t:{int(due.timestamp())}:f>"
    return (
        f"it was not posted at {moment}, because the bot or Discord was not working",
        f"його не надіслано {moment}, бо бот або Discord не працював",
    )


def _roles_missing(found: re.Match) -> tuple[str, str]:
    names = found[2]
    if found[1] == "Role":
        return f"the role {names} was not found, so it was not mentioned", f"роль {names} не знайдено, тож її не згадано"
    return f"the roles {names} were not found, so they were not mentioned", f"ролі {names} не знайдено, тож їх не згадано"


# What the scheduler stores in ``last_error``, always in English (handlers/event_handler.py,
# services/event_scheduler_service.py), and how a manager reads it.
_STORED: tuple[tuple[re.Pattern[str], Callable[[re.Match], tuple[str, str]]], ...] = (
    (re.compile(r"^Missed: not delivered within (\d+) minutes of (\d{4}-\d\d-\d\d \d\d:\d\d) UTC"), _missed),
    (
        re.compile(r"Only part of the reminder was posted"),
        lambda found: ("only a part of the text was posted", "вийшла лише частина тексту"),
    ),
    (
        re.compile(r"^Missing permission to send messages|^This channel cannot receive messages"),
        lambda found: ("I may not write in this channel", "я не можу писати в цьому каналі"),
    ),
    (
        re.compile(r"^The bot can no longer access this channel"),
        lambda found: ("I can't see this channel any more", "я більше не бачу цього каналу"),
    ),
    (
        re.compile(r"^Discord error (\d+)|^Network error"),
        lambda found: ("Discord did not answer", "Discord не відповів"),
    ),
    (
        re.compile(r"^Unexpected error"),
        lambda found: ("something failed on my side", "збій на моєму боці"),
    ),
    (
        re.compile(r"Its role was deleted"),
        lambda found: ("the role was deleted, so it was not mentioned", "роль видалено, тож її не згадано"),
    ),
    (re.compile(r"\b(Roles?) not found, so not pinged: (.+)$"), _roles_missing),
)


def last_problem(source: Any, stored: str) -> str:
    """The stored error of a reminder as its manager reads it, without the title before it."""
    found = [words(match) for pattern, words in _STORED if (match := pattern.search(stored))]
    if not found:
        return stored
    return "; ".join(tr(source, english, ukrainian) for english, ukrainian in found)
