"""What the settings panel, the setup form and the welcome say, in English and in Ukrainian.

Plain functions of the stored settings: they read nothing and draw no controls
(``handlers.guild_config_handler`` and ``handlers.server_setup`` do).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import discord

from handlers.command_mentions import mention
from handlers.i18n import is_ukrainian, tr
from handlers.setup_prompts import missing_permissions
from services.guild_configuration_service import DEFAULT_TIME_ZONE
from services.server_settings import ALLIANCE_NOTICE_OFF, ROLE_NOT_ASSIGNABLE, Problem, SettingsOutcome
from services.time_zones import time_zone_label
from services.translation_languages import MAX_SERVER_LANGUAGES, Language, languages_from_setting

# ------------------------------------------------------------------------- words

LANGUAGES_UK = {
    "en": "англійська",
    "uk": "українська",
    "es": "іспанська",
    "pt": "португальська",
    "de": "німецька",
    "fr": "французька",
    "it": "італійська",
    "pl": "польська",
    "tr": "турецька",
    "ar": "арабська",
    "ko": "корейська",
    "ja": "японська",
    "zh-CN": "китайська (спрощена)",
    "zh-TW": "китайська (традиційна)",
    "vi": "в'єтнамська",
    "th": "тайська",
    "id": "індонезійська",
    "fil": "філіппінська",
    "hi": "гінді",
    "nl": "нідерландська",
    "ro": "румунська",
    "cs": "чеська",
    "hu": "угорська",
    "el": "грецька",
}


def language_name(language: Language, locale=None) -> str:
    """The language for a menu: "Ukrainian", "Українська"."""
    name = tr(locale, language.name, LANGUAGES_UK.get(language.code, language.name))
    return name[:1].upper() + name[1:]


def _by_language(language: Language, locale=None) -> str:
    """The language as "перекладається англійською" needs it; the plain name in English."""
    if not is_ukrainian(locale):
        return language.name
    return re.sub(r"а\b", "ою", LANGUAGES_UK.get(language.code, language.name))


def joined(items: Iterable[str], locale=None, and_uk: str = "і") -> str:
    """ "a, b and c"."""
    items = list(items)
    if len(items) < 2:
        return "".join(items)
    return ", ".join(items[:-1]) + tr(locale, " and ", f" {and_uk} ") + items[-1]


def _in(before: str, locale=None) -> str:
    """ "in", or the Ukrainian "в" after a vowel and "у" after anything else."""
    letters = [char for char in before.casefold() if char.isalpha()]
    return tr(locale, "in", "в" if letters and letters[-1] in "аеєиіїоуюя" else "у")


# --------------------------------------------------------------- one setting's line


def translation_line(languages: Sequence[Language], locale=None) -> str:
    """What chat translation does with these languages."""
    names = [_by_language(language, locale) for language in languages]
    if not names:
        return tr(
            locale,
            f"Off. Pick up to {MAX_SERVER_LANGUAGES} languages your members write in.",
            f"Вимкнено. Оберіть до {MAX_SERVER_LANGUAGES} мов, якими пишуть учасники.",
        )
    if len(names) == 1:
        return tr(
            locale,
            f"Messages in other languages are translated into {names[0]}.",
            f"Повідомлення іншими мовами перекладаються {names[0]}.",
        )
    return tr(
        locale,
        f"Chat is translated between {joined(names, locale)}.",
        f"Чат перекладається між {joined(names, locale, 'та')}.",
    )


def ai_replies_line(on: bool, joins_the_chat: bool, locale=None) -> str:
    """``joins_the_chat``: the bot also answers now and then without being mentioned."""
    if not on:
        return tr(locale, "Off. The bot does not answer mentions.", "Вимкнено. Бот не відповідає на згадки.")
    if joins_the_chat:
        return tr(
            locale,
            "On. The bot answers when mentioned and sometimes joins the chat.",
            "Увімкнено. Бот відповідає, коли його згадують, і часом сам долучається до розмови.",
        )
    return tr(
        locale, "On. The bot answers when mentioned.", "Увімкнено. Бот відповідає, коли його згадують."
    )


def reminders_line(time_zone: str | None, locale=None) -> str:
    """The clock reminder times are entered in."""
    label = time_zone_label(time_zone or DEFAULT_TIME_ZONE)
    if label.startswith("UTC"):
        return tr(locale, f"Reminders use {label}.", f"Нагадування за {label}.")
    return tr(locale, f"Reminders use {label} time.", f"Нагадування за часом {label}.")


# ---------------------------------------------------------------- where it all goes


@dataclass(frozen=True)
class Place:
    """One kind of post and the channel it goes to."""

    # The setting's name on the panel, and what is posted, inside a sentence.
    setting: str
    what: str
    channel_id: int
    # The post has pictures, for which the bot needs Attach Files as well.
    pictures: bool = False


def places(settings: Any, *, bot_news_channel_id: int | None = None, pings: Any = None, locale=None) -> list[Place]:
    """What is posted in the server's channels now, in the order of the panel.

    ``bot_news_channel_id`` is where the bot news go, chosen or not; ``pings`` the event
    pings' own settings. What waits for the kingdom is left out until there is one.
    """
    kingdom = getattr(settings, "kingdom_id", None)
    gift = getattr(settings, "gift_code_channel_id", None)
    calendar = getattr(settings, "calendar_channel_id", None)
    kvk = getattr(settings, "kvk_post_channel_id", None)
    alliance = getattr(settings, "alliance_notice_aid", None)
    notices = getattr(settings, "alliance_notice_channel_id", None)
    found: list[Place] = []

    def add(channel_id, setting: tuple[str, str], what: tuple[str, str], **more) -> None:
        if channel_id:
            found.append(Place(tr(locale, *setting), tr(locale, *what), int(channel_id), **more))

    add(gift, ("Gift codes", "Подарункові коди"), ("gift codes", "коди"))
    if kingdom:
        add(calendar, ("Daily event calendar", "Щоденний календар подій"), ("calendar", "календар"), pictures=True)
        add(kvk, ("KvK news", "Новини KvK"), ("KvK news", "новини KvK"), pictures=True)
    if alliance:
        name = alliance_short_name(settings)
        add(
            notices,
            ("Alliance notices", "Оголошення альянсу"),
            (f"notices of {name}", f"оголошення {name}"),
        )
    if getattr(settings, "update_news_enabled", True):
        add(bot_news_channel_id, ("Bot news", "Новини бота"), ("bot news", "новини бота"))
    if pings is not None and pings.enabled:
        add(pings.channel_id, ("Event pings", "Сповіщення про події"), ("event pings", "сповіщення про події"))
    return found


def alliance_short_name(settings: Any) -> str:
    """The alliance's tag, "[FKA]", or its name when no tag is known."""
    name = str(getattr(settings, "alliance_notice_name", None) or getattr(settings, "alliance_notice_aid", None) or "")
    tag = re.match(r"\[[^\]]+\]", name)
    return discord.utils.escape_markdown(tag[0] if tag else name)


def places_line(found: Sequence[Place], locale=None) -> str:
    """ "Gift codes and calendar in #kingshot, KvK news in #kvk."."""
    if not found:
        return tr(locale, "Nothing is posted in the channels yet.", "У каналах поки нічого не публікується.")
    by_channel: dict[int, list[str]] = {}
    for place in found:
        by_channel.setdefault(place.channel_id, []).append(place.what)
    parts = []
    for channel_id, what in by_channel.items():
        text = joined(what, locale)
        parts.append(f"{text} {_in(text, locale)} <#{channel_id}>")
    line = ", ".join(parts)
    return line[:1].upper() + line[1:] + "."


def closed_channels(guild: Any, found: Sequence[Place], locale=None) -> list[str]:
    """What keeps the bot from posting where it should: one sentence for the channels that
    miss the same permissions, and it names only those."""
    if guild is None:
        return []
    deleted: list[str] = []
    closed: dict[tuple[str, ...], list[str]] = {}
    without_pictures: list[str] = []
    for place in found:
        channel, name = guild.get_channel(place.channel_id), f"<#{place.channel_id}>"
        if channel is None:
            deleted.append(place.setting)
        elif missing := tuple(missing_permissions(channel, locale=locale)):
            names = closed.setdefault(missing, [])
            if name not in names:
                names.append(name)
        elif place.pictures and missing_permissions(channel, pictures=True) and name not in without_pictures:
            without_pictures.append(name)
    said = []
    for missing, names in closed.items():
        channels, permissions = joined(names, locale), allowed(missing, locale)
        said.append(
            tr(
                locale,
                f"I can't post in {channels}. Allow me {permissions} there.",
                f"Не можу писати в {channels}. Дозвольте мені там {permissions}.",
            )
        )
    if without_pictures:
        channels = joined(without_pictures, locale)
        said.append(
            tr(
                locale,
                f"In {channels} I post without pictures. Allow me Attach Files there.",
                f"У {channels} публікую без картинок. Дозвольте мені там «Прикріплювати файли».",
            )
        )
    if deleted:
        settings = ", ".join(deleted)
        said.append(
            tr(
                locale,
                f"{settings}: the channel was deleted. Pick another one.",
                f"{settings}: канал видалено. Оберіть інший.",
            )
        )
    return said


def allowed(permissions: Sequence[str], locale=None) -> str:
    """Permission names in a sentence that asks for them."""
    return joined([tr(locale, name, f"«{name}»") for name in permissions], locale)


def works_line(settings: Any, locale=None) -> str:
    """What a set-up server gets, in one line: what the welcome turns into."""
    kingdom = getattr(settings, "kingdom_id", None)
    gift = getattr(settings, "gift_code_channel_id", None)
    calendar = getattr(settings, "calendar_channel_id", None)
    first = tr(locale, f"Kingdom {kingdom}.", f"Королівство {kingdom}.")
    if gift and gift == calendar:
        rest = tr(
            locale,
            f"New codes and the event calendar come to <#{gift}>.",
            f"Нові коди й календар подій приходять у <#{gift}>.",
        )
    elif gift and calendar:
        rest = tr(
            locale,
            f"New codes come to <#{gift}>, the event calendar to <#{calendar}>.",
            f"Нові коди приходять у <#{gift}>, календар подій у <#{calendar}>.",
        )
    elif gift:
        rest = tr(locale, f"New codes come to <#{gift}>.", f"Нові коди приходять у <#{gift}>.")
    elif calendar:
        rest = tr(locale, f"The event calendar comes to <#{calendar}>.", f"Календар подій приходить у <#{calendar}>.")
    else:
        return first
    return f"{first} {rest}"


def summary_lines(settings: Any, found: Sequence[Place], locale=None) -> list[str]:
    """The whole of the settings as sentences: the first screen of ``/settings``."""
    kingdom = getattr(settings, "kingdom_id", None)
    languages = languages_from_setting(getattr(settings, "translation_languages", None))
    names = [_by_language(language, locale) for language in languages]
    if not names:
        chat = tr(locale, "Chat is not translated.", "Чат не перекладається.")
    elif len(names) == 1:
        chat = tr(locale, f"Chat is translated into {names[0]}.", f"Чат перекладається {names[0]}.")
    else:
        chat = translation_line(languages, locale)
    replies = (
        tr(locale, "AI replies are on.", "Відповіді ШІ увімкнено.")
        if getattr(settings, "use_random_replies", False)
        else tr(locale, "AI replies are off.", "Відповіді ШІ вимкнено.")
    )
    role_id = getattr(settings, "manager_role_id", None)
    managers = tr(locale, f" Managers: <@&{role_id}>.", f" Менеджери: <@&{role_id}>.") if role_id else ""
    return [
        tr(locale, f"**Kingdom {kingdom}**", f"**Королівство {kingdom}**")
        if kingdom
        else tr(locale, "The bot does not know your kingdom yet.", "Бот ще не знає вашого королівства.")
        # The bot news have a channel by themselves: that is no start yet.
        if getattr(settings, "gift_code_channel_id", None) or getattr(settings, "calendar_channel_id", None)
        else tr(
            locale,
            "The bot needs your kingdom and a channel to start.",
            "Для початку боту потрібні королівство й канал.",
        ),
        *([places_line(found, locale)] if kingdom or found else []),
        f"{chat} {replies}",
        reminders_line(getattr(settings, "time_zone", None), locale) + managers,
    ]


# ------------------------------------------------------------ what a change came to


def problem_text(problem: Problem, locale=None, *, kingdom: Any = None) -> tuple[str, str]:
    """(what happened, what to do) for a value that was not accepted."""
    if problem.code == "kingdom_not_tracked":
        return (
            tr(locale, f"There is no kingdom {kingdom} on kingshot.net", f"Королівства {kingdom} немає на kingshot.net"),
            tr(
                locale,
                "Check the number. Very new kingdoms appear there a little later.",
                "Перевірте номер. Зовсім нові королівства з'являються там трохи згодом.",
            ),
        )
    if problem.code == "invalid_kingdom":
        return (
            tr(locale, "This is not a kingdom number", "Це не номер королівства"),
            tr(locale, "Enter only the number, for example `795`.", "Введіть лише номер, наприклад `795`."),
        )
    if problem.code == "unknown_channel":
        return (
            tr(locale, "The bot can't use this channel", "Бот не може користуватися цим каналом"),
            tr(locale, "Pick another text channel.", "Оберіть інший текстовий канал."),
        )
    return tr(locale, "This was not saved", "Це не збережено"), problem.message


def outcome_notes(outcome: SettingsOutcome, locale=None) -> list[str]:
    """What is saved but needs a look, in the reader's language."""
    channel_id = getattr(outcome.settings, "gift_code_channel_id", None)
    panel = {
        "panel_not_posted": tr(
            locale,
            f"The gift-code panel could not be posted. Open {mention('settings')}, Channels, and post it there.",
            f"Не вдалося опублікувати панель подарункових кодів. Відкрийте {mention('settings')}, розділ «Канали», "
            "і опублікуйте її там.",
        ),
        "panel_not_pinned": tr(
            locale,
            f"Pin the gift-code panel in <#{channel_id}> so members can always find it.",
            f"Закріпіть панель подарункових кодів у <#{channel_id}>, щоб її завжди було легко знайти.",
        ),
    }
    notes = [panel.get(code) or service_message(locale, message) for code, message in outcome.warnings]
    if outcome.calendar_posted is False and outcome.calendar_message:
        notes.append(service_message(locale, outcome.calendar_message))
    return notes


# Messages the shared settings code (``services.server_settings``, the calendar) writes in
# English for the site and the bot alike, said again in Ukrainian for the settings panel.
_SERVICE_MESSAGES_UK = (
    (re.compile(r"^Posted the calendar in (<#\d+>)\.$"), r"Календар опубліковано в \1."),
    (
        re.compile(r"^kingshot\.net is not answering, so kingdom (\d+) could not be checked\. It is saved anyway\.$"),
        r"kingshot.net не відповідає, тож королівство \1 не вдалося перевірити. Його все одно збережено.",
    ),
    (
        re.compile(r"^Could not post the calendar right now\. I will retry shortly\.$"),
        "Зараз не вдалося опублікувати календар. Спробую ще раз згодом.",
    ),
    (
        re.compile(r"^Pick both a calendar channel and a kingdom to start the daily post\.$"),
        "Оберіть і канал календаря, і королівство, щоб почалася щоденна публікація.",
    ),
    # Why a post failed (``CalendarHandler._send_post``).
    *(
        (
            re.compile(rf"^Could not post the calendar: {reason}$"),
            rf"Не вдалося опублікувати календар: {ukrainian}",
        )
        for reason, ukrainian in (
            (r"kingdom (\d+) is not on the kingshot\.net calendar\.", r"королівства \1 немає в календарі kingshot.net."),
            (r"kingshot\.net is not answering .*", "kingshot.net зараз не відповідає. Спробую ще раз згодом."),
            (r"the calendar channel belongs to another server\.", "канал календаря належить іншому серверу."),
            (r"the calendar channel no longer exists\.", "каналу календаря вже немає."),
            (
                r"I need View Channel, Send Messages and Embed Links in (<#\d+>)\.",
                r"у \1 мені потрібні дозволи «Переглядати канал», «Надсилати повідомлення» й «Вбудовувати посилання».",
            ),
            (r"Discord rejected the message \((\d+)\)\.", r"Discord відхилив повідомлення (\1)."),
            (r"Discord could not be reached; .*", "Discord зараз недоступний. Спробую ще раз згодом."),
        )
    ),
    (re.compile(r"^Could not post the calendar: (.*)$", re.S), r"Не вдалося опублікувати календар: \1"),
    *(
        (re.compile("^" + re.escape(english) + "$"), ukrainian)
        for english, ukrainian in (
            (ROLE_NOT_ASSIGNABLE, "Оберіть звичайну роль (не @everyone і не роль бота чи інтеграції)."),
            (
                ALLIANCE_NOTICE_OFF,
                "Оголошення альянсу вимкнено: альянс був зі старого королівства. Оберіть альянс нового.",
            ),
        )
    ),
)


def service_message(locale, message: str) -> str:
    """A message of the shared settings code in the manager's language."""
    if not is_ukrainian(locale):
        return message
    for pattern, ukrainian in _SERVICE_MESSAGES_UK:
        if pattern.match(message):
            return pattern.sub(ukrainian, message)
    return message
