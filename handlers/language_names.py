"""Names of languages in a sentence: "translated into Korean", «перекладено корейською».

The rest of the code names a language in English (``services.translation_languages``, and what
the translation model reports). English sentences use that name as it is. Ukrainian ones need
the form that answers «якою мовою?».
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from handlers.i18n import is_ukrainian, tr
from services.translation_languages import language_by_code, same_language

# By the English name: the languages a server can pick, then others a player may write in.
_UKRAINIAN = {
    "English": "англійською",
    "Ukrainian": "українською",
    "Spanish": "іспанською",
    "Portuguese": "португальською",
    "German": "німецькою",
    "French": "французькою",
    "Italian": "італійською",
    "Polish": "польською",
    "Turkish": "турецькою",
    "Arabic": "арабською",
    "Korean": "корейською",
    "Japanese": "японською",
    # Before its two scripts: "Mandarin" and "Chinese" name neither of them.
    "Chinese": "китайською",
    "Chinese (Simplified)": "китайською (спрощеною)",
    "Chinese (Traditional)": "китайською (традиційною)",
    "Vietnamese": "в'єтнамською",
    "Thai": "тайською",
    "Indonesian": "індонезійською",
    "Filipino": "філіппінською",
    "Hindi": "гінді",
    "Dutch": "нідерландською",
    "Romanian": "румунською",
    "Czech": "чеською",
    "Hungarian": "угорською",
    "Greek": "грецькою",
    "Russian": "російською",
    "Belarusian": "білоруською",
    "Bulgarian": "болгарською",
    "Croatian": "хорватською",
    "Danish": "данською",
    "Finnish": "фінською",
    "Hebrew": "івритом",
    "Kazakh": "казахською",
    "Malay": "малайською",
    "Norwegian": "норвезькою",
    "Persian": "перською",
    "Serbian": "сербською",
    "Slovak": "словацькою",
    "Swedish": "шведською",
}
_BY_NAME = {name.casefold(): ukrainian for name, ukrainian in _UKRAINIAN.items()}


def language_name(name: str | None, locale: Any = None) -> str:
    """A language's name, from the list or as a model reported it, for a sentence of ``locale``.

    Empty when it has none: always for an empty ``name``, and in Ukrainian for a language
    that is not listed here.
    """
    name = " ".join(str(name or "").split())
    by_code = language_by_code(name)
    if by_code is not None:
        name = by_code.name
    if not name or not is_ukrainian(locale):
        return name
    exact = _BY_NAME.get(name.casefold())
    return exact or next((ukrainian for known, ukrainian in _UKRAINIAN.items() if same_language(name, known)), "")


def language_list(names: Sequence[str], locale: Any = None) -> str:
    """Several of them: "English, Ukrainian and Korean", «англійською, українською та корейською»."""
    *first, last = [language_name(name, locale) for name in names]
    return ", ".join(first) + tr(locale, " and ", " та ") + last if first else last
