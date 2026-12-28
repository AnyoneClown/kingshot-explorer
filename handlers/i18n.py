"""English or Ukrainian for what the bot tells one person.

The bot answers in the language of the person's Discord client: Ukrainian when it is
set to Ukrainian, English otherwise (``interaction.locale``). Only what one person sees
is translated that way: private (ephemeral) replies, forms and the panels opened for them.

What everyone in a channel sees cannot follow each reader. What the bot posts there by itself
(the gift-code panel and posts, the calendar, event pings, KvK news) is in the server's
language: ``tr(post_locale(settings), "English", "Українська")`` with
``services.translation_languages.post_locale``, which is Ukrainian for a server that chose
Ukrainian without English and English for every other. The public answer to somebody's command
is English. Picture cards are always English: they are drawn for English text.

Every text is written in both languages where it is used, ``tr(interaction, "English",
"Українська")``, like the web site's ``t("English", "Українська")``, so a reader of the
code sees both and a text cannot lose its translation.

Words both languages agree on (the web site uses the same):

* **Governor ID** / **ID правителя**: the in-game ID a player adds (the add form once
  says that it is also called the player ID);
* **Town Center** / **Ратуша**, for the level; KvK's castle battle stays a castle;
* **Codes on** / **Коди увімк.** and **Codes off** / **Коди вимк.**: whether an account
  gets gift codes;
* **gift-code panel** / **панель подарункових кодів**;
* **bot owners** / **власники бота**: the people in ``ADMIN_USER_IDS``.

Slash command and option descriptions are translated by Discord itself from what
``BotTranslator`` gives it when the commands are synced. The command and option names
stay English: they are what people type and what the help and the site name.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import discord
from discord import app_commands

UKRAINIAN = "uk"


def locale_of(source: Any) -> str | None:
    """The Discord locale of an interaction, or ``source`` itself when it is a locale."""
    if source is None:
        return None
    if isinstance(source, (str, discord.Locale)):
        return str(source)
    locale = getattr(source, "locale", None)
    if isinstance(locale, (str, discord.Locale)):
        return str(locale)
    return None


def is_ukrainian(source: Any) -> bool:
    """True when ``source`` (an interaction or a locale) asks for Ukrainian."""
    locale = locale_of(source)
    return bool(locale) and locale.split("-")[0].lower() == UKRAINIAN


def tr(source: Any, en: str, uk: str) -> str:
    """``uk`` for a Ukrainian reader (an interaction or a locale), ``en`` for everyone else."""
    return uk if is_ukrainian(source) else en


_MONTHS_UK = (
    "січня", "лютого", "березня", "квітня", "травня", "червня",
    "липня", "серпня", "вересня", "жовтня", "листопада", "грудня",
)  # fmt: skip


def date_words(day: date, locale: Any = None) -> str:
    """``Nov 11`` or ``11 листопада``."""
    return tr(locale, f"{day:%b} {day.day}", f"{day.day} {_MONTHS_UK[day.month - 1]}")


def plural(count: int, one: str, many: str | None = None) -> str:
    """An English count with its noun: ``plural(1, "account")`` is "1 account", 3 gives "3 accounts"."""
    return f"{count} {one if count == 1 else (many or one + 's')}"


def plural_uk(count: int, one: str, few: str, many: str) -> str:
    """A Ukrainian count with its noun: 1 акаунт, 2 акаунти, 5 акаунтів, 21 акаунт, 11 акаунтів."""
    last, last_two = abs(count) % 10, abs(count) % 100
    if last == 1 and last_two != 11:
        word = one
    elif 2 <= last <= 4 and not 12 <= last_two <= 14:
        word = few
    else:
        word = many
    return f"{count} {word}"


def tr_count(
    source: Any, count: int, en: tuple[str, str], uk: tuple[str, str, str]
) -> str:
    """A count in the reader's language: ``tr_count(i, 3, ("account", "accounts"), ("акаунт", "акаунти", "акаунтів"))``."""
    if is_ukrainian(source):
        return plural_uk(count, *uk)
    return plural(count, *en)


# Ukrainian descriptions of the slash commands, their options and choices, by their English
# text. A command whose English description changes needs its entry changed here too
# (tests/test_i18n.py checks that every description of every command has one).
COMMAND_TEXTS_UK: dict[str, str] = {
    # /help, /status
    "What the bot does and the commands for it": "Що вміє бот і команди для цього",
    "Is the bot working": "Чи працює бот",
    # /gift and /giftadmin
    "Gift codes: add your Governor ID, see your accounts and the active codes": (
        "Подарункові коди: додайте ID правителя, перегляньте свої акаунти й активні коди"
    ),
    "Managers: redeem a code, import an alliance, manage this server's accounts": (
        "Для менеджерів: активувати код, імпортувати альянс, керувати акаунтами сервера"
    ),
    "Redeem a gift code for every account with codes on": "Активувати подарунковий код для всіх акаунтів з увімкненими кодами",
    "The gift code, exactly as published (e.g., KINGSHOTXMAS)": (
        "Подарунковий код точно так, як його опублікували (наприклад, KINGSHOTXMAS)"
    ),
    "Add every member of an alliance": "Додати всіх учасників альянсу",
    "Pick an alliance, or type its name, tag or ID to find it (may take a moment to load)": (
        "Оберіть альянс або введіть його назву, тег чи ID (список може вантажитися кілька секунд)"
    ),
    "Manage the gift-code accounts of this server": "Акаунти цього сервера, для яких бот активує коди",
    "Bot owners only: every account of a kingdom, from any server": (
        "Лише для власників бота: усі акаунти королівства з будь-якого сервера"
    ),
    # /player, /scout
    "Player profile: power, kills, Mystic Trial and heroes": "Профіль гравця: сила, убивства, Mystic Trial і герої",
    "Name or Governor ID. Leave empty to see yourself": "Ім'я або ID правителя. Залиште порожнім, щоб побачити себе",
    "Top Mystic Trial players of a kingdom: power, heroes and their gear": (
        "Найкращі гравці Mystic Trial королівства: сила, герої та їхнє спорядження"
    ),
    "Kingdom number. Leave empty to use this server's kingdom": (
        "Номер королівства. Залиште порожнім, щоб узяти королівство цього сервера"
    ),
    "How many top players to show, 1 to 10. Leave empty for 5": "Скільки найкращих гравців показати, від 1 до 10. Типово 5",
    # /kvk
    "KvK: the one running now, the next one and past results; add an opponent to compare": (
        "KvK: поточний, наступний і минулі результати; додайте суперника, щоб порівняти"
    ),
    "A second kingdom: compares the two instead of showing the history": (
        "Друге королівство: замість історії порівняти обидва"
    ),
    # /leaderboard, whose suggestions and menus take the names of the rankings from here; the event
    # towers and trials keep the game's own names, as on the site
    "Rankings of a kingdom: power, kills, alliances, gear, trials, events": (
        "Рейтинги королівства: сила, убивства, альянси, спорядження, випробування, події"
    ),
    "A ranking or an event. Personal Power when left empty": "Рейтинг або подія. Типово особиста сила",
    "Special event": "Особлива подія",
    "Personal Power": "Особиста сила",
    "Kill Count": "Убивства",
    "Alliance Power": "Сила альянсу",
    "Town Center Level": "Рівень Ратуші",
    "Transfer Score": "Очки переселення",
    "Troops Power": "Сила військ",
    "Heroes' Total Power": "Сила всіх героїв",
    "Hero Power": "Сила героя",
    "Hero Gear Power": "Сила спорядження героїв",
    "Governor Gear Power": "Сила спорядження правителя",
    "Governor Charm Power": "Сила амулетів правителя",
    "Total Pet Power": "Сила улюбленців",
    "Island Prosperity": "Процвітання острова",
    # /calendar
    "Kingdom event calendar: what is on today, this week and next week": (
        "Календар подій королівства: що сьогодні, цього тижня і наступного"
    ),
    # /reminders
    "Reminders of this channel and pings before the kingdom's events": (
        "Нагадування цього каналу та сповіщення перед подіями королівства"
    ),
    # /settings
    "Server settings: kingdom, channels, translation, bot news, time zone, manager role, AI replies": (
        "Налаштування: королівство, канали, переклад, новини бота, часовий пояс, роль менеджера, відповіді ШІ"
    ),
}
# Choices named after the game's own events, kept as the game names them in every language.
GAME_NAMES = frozenset(
    {
        "Master Total Power",
        "Rebel Conquest",
        "Mystic Trial",
        "Coliseum",
        "Forest of Life",
        "Crystal Cave",
        "Knowledge Nexus",
        "Molten Fort",
        "Radiant Spire",
    }
)

# Names of the right-click (Apps) commands. Nobody types them, so they follow the reader's
# language like the descriptions do.
CONTEXT_MENU_NAMES_UK: dict[str, str] = {"Translate": "Перекласти"}


class BotTranslator(app_commands.Translator):
    """Ukrainian descriptions for the slash commands (``CommandTree.set_translator``).

    Discord shows them to people whose client is in Ukrainian. Names of commands and
    options are left alone: they are what people type, and ``/help``, the site and the
    update news name them in English.
    """

    async def translate(
        self,
        string: app_commands.locale_str,
        locale: discord.Locale,
        context: app_commands.TranslationContext,
    ) -> str | None:
        if locale is not discord.Locale.ukrainian:
            return None
        location = context.location
        if location is app_commands.TranslationContextLocation.command_name:
            if isinstance(context.data, app_commands.ContextMenu):
                return CONTEXT_MENU_NAMES_UK.get(string.message)
            return None
        if location in (
            app_commands.TranslationContextLocation.group_name,
            app_commands.TranslationContextLocation.parameter_name,
        ):
            return None
        return COMMAND_TEXTS_UK.get(string.message)
