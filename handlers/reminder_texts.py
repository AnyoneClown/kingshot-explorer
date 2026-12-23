"""The Ukrainian of what the shared reminder and event-ping rules answer.

``services/reminder_rules.py`` and ``services/calendar_ping_service.py`` give their reasons
as English sentences: Discord and the web site share them, and the site shows its own words
by their codes. In a private Discord form the reader gets them in their language from here.
"""

from __future__ import annotations

from typing import Any

from handlers.i18n import tr
from services import reminder_rules

_UK: dict[str, str] = {
    reminder_rules.AUTHOR_CANNOT_POST: (
        "Ви не можете писати в цьому каналі, тож не можете планувати тут нагадування. "
        "Створіть нагадування в каналі, де можете писати."
    ),
    reminder_rules.BOT_CANNOT_POST: (
        "Я не можу писати в цьому каналі. Дайте мені тут дозволи **Переглядати канал** і **Надсилати повідомлення** "
        "або створіть нагадування в каналі, де я можу писати."
    ),
    reminder_rules.BOT_CANNOT_PING: (
        "Я не маю в цьому каналі дозволу згадувати **@everyone, @here і всі ролі**, тож нагадування "
        "вийде без сповіщення. Надайте дозвіл, щоб воно справді когось покликало."
    ),
    # services/reminder_rules.py
    "Use YYYY-MM-DD for the date and HH:MM for the time.": "Вкажіть дату як РРРР-ММ-ДД, а час як ГГ:ХХ.",
    "The server's timezone is not valid. A server manager can set it in /settings, "
    "for example Europe/Kyiv or America/New_York.": (
        "Часовий пояс сервера неправильний. Менеджер сервера може задати його в /settings, "
        "наприклад Europe/Kyiv або America/New_York."
    ),
    "That local time does not exist because the clocks move forward. Choose another time.": (
        "Такого місцевого часу немає: годинники переводять уперед. Оберіть інший час."
    ),
    "That local time occurs twice when the clocks move back. Choose a time outside that hour.": (
        "Такий місцевий час настає двічі, коли годинники переводять назад. Оберіть час поза цією годиною."
    ),
    f"Provide a reminder message between 1 and {reminder_rules.MAX_MESSAGE_LENGTH} characters.": (
        f"Напишіть текст нагадування: від 1 до {reminder_rules.MAX_MESSAGE_LENGTH} символів."
    ),
    f"Repeat interval must be between 1 and {reminder_rules.MAX_REPEAT_DAYS} days, or blank for a one-time reminder.": (
        f"Повтор — від 1 до {reminder_rules.MAX_REPEAT_DAYS} днів або порожньо для одноразового нагадування."
    ),
    "The reminder must be in the future. Choose a later date or time.": (
        "Нагадування має бути в майбутньому. Оберіть пізніші дату або час."
    ),
    # services/calendar_ping_service.py: check_ping_settings
    "Pick how many minutes before: 5, 10, 15, 30, 60.": "Оберіть, за скільки хвилин: 5, 10, 15, 30, 60.",
    "Pick at most 25 events.": "Оберіть не більше 25 подій.",
    "Pick events from the calendar.": "Оберіть події з календаря.",
    "Pick a role of this server.": "Оберіть роль цього сервера.",
    "You can't post in this channel, so you can't have pings posted there.": (
        "Ви не можете писати в цьому каналі, тож сповіщення туди налаштувати не можна."
    ),
    "The bot can't post in this channel.": "Бот не може писати в цьому каналі.",
    "You can't mention that in this channel, so the pings are posted without a mention.": (
        "Ви не можете згадувати це в цьому каналі, тож сповіщення виходитимуть без згадки."
    ),
    "The bot may not mention that here: pings are posted without notifying anyone.": (
        "Бот не може згадувати це тут: сповіщення виходитимуть, нікого не кличучи."
    ),
    # services/calendar_ping_service.py: parse_bear_trap_time
    "Use HH:MM for the time, for example 19:30.": "Вкажіть час як ГГ:ХХ, наприклад 19:30.",
    "Use HH:MM (the next one) or YYYY-MM-DD HH:MM, in game time (UTC).": (
        "Вкажіть ГГ:ХХ (найближче) або РРРР-ММ-ДД ГГ:ХХ, за ігровим часом (UTC)."
    ),
    "Give an opening within the next few days.": "Вкажіть відкриття в найближчі кілька днів.",
}


def rule_text(source: Any, text: str) -> str:
    """``text``, a sentence of the shared rules, in the reader's language."""
    return tr(source, text, _UK.get(text, text))
