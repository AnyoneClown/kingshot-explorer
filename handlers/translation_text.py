"""The words of chat translation: what is read from a message and how a translation looks.

A translation is always a quote: every line starts with ``>``. That is how the bot later
tells the words of a member it translated from its own (``is_translation_post``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import Any

import discord

from services.text_utils import split_for_discord, truncate_cleanly
from services.translation_languages import SERVER_LANGUAGES, Language
from services.translation_service import has_translatable_text, protect_markup

DISCORD_LIMIT = 2000
# A translation is split below Discord's limit, so that a few characters may still be added.
CHUNK_LIMIT = 1950
MAX_CHUNKS = 3
# Above this many characters a chat translation shows its beginning and a button for the rest.
LONG_TRANSLATION = 600
EXCERPT = 200

# The button under a long translation, in the language it opens.
READ_IN = {
    "en": "Read in English",
    "uk": "Читати українською",
    "es": "Leer en español",
    "pt": "Ler em português",
    "de": "Auf Deutsch lesen",
    "fr": "Lire en français",
    "it": "Leggi in italiano",
    "pl": "Czytaj po polsku",
    "tr": "Türkçe oku",
    "ar": "اقرأ بالعربية",
    "ko": "한국어로 읽기",
    "ja": "日本語で読む",
    "zh-CN": "用简体中文阅读",
    "zh-TW": "用繁體中文閱讀",
    "vi": "Đọc bằng tiếng Việt",
    "th": "อ่านเป็นภาษาไทย",
    "id": "Baca dalam bahasa Indonesia",
    "fil": "Basahin sa Filipino",
    "hi": "हिन्दी में पढ़ें",
    "nl": "Lees in het Nederlands",
    "ro": "Citește în română",
    "cs": "Číst česky",
    "hu": "Olvasás magyarul",
    "el": "Διαβάστε στα ελληνικά",
}

_PICTURE_NAMES = (".png", ".jpg", ".jpeg", ".gif", ".webp")
_ANSWER_TRANSLATION = re.compile(rf"> (?:{'|'.join(language.flag for language in SERVER_LANGUAGES)}) ")
# What Discord formats only at the start of a line: headings, small text, quotes.
_LINE_MARKS = re.compile(r"(?m)^[ \t]*(?:#{1,3}|-#|>{1,3})[ \t]+")
# Code as a whole (group 1), and the marks Discord formats the text between (group 2). A star
# between spaces is a list, an underscore inside a word is a letter, and nothing counts in links,
# mentions and after a backslash.
_MARKS = re.compile(
    r"\\.|<[^<>\s]+>|https?://[^\s*|~`]+|(```|`)(?:(?!\1).)+\1"
    r"|(\|\||~~|\*\*|\*(?=\S)|(?<=\S)\*|(?<![^\W_])__?|__?(?![^\W_]))"
)
_CYRILLIC = re.compile(r"[\u0400-\u04ff]")
_NOT_UKRAINIAN = re.compile(r"[ёъыэ]", re.IGNORECASE)


# ---------------------------------------------------------------- reading a message


def _with_snapshots(message: Any) -> list[Any]:
    """The message and what it forwards: a forwarded message keeps everything in its snapshot."""
    snapshots = getattr(message, "message_snapshots", None)
    return [message, *(snapshots if isinstance(snapshots, (list, tuple)) else ())]


def message_text(message: Any) -> str:
    """What was typed in a message, or in the one it forwards."""
    for part in _with_snapshots(message):
        content = getattr(part, "content", None)
        if isinstance(content, str) and content.strip():
            return content
    return ""


def _embed_text(embed: Any) -> str:
    title, description = getattr(embed, "title", None), getattr(embed, "description", None)
    lines = [f"**{title}**" if title else "", description or ""]
    for field in getattr(embed, "fields", None) or ():
        lines += [f"**{field.name}**" if (field.name or "").strip("\u200b ") else "", field.value or ""]
    return "\n".join(line for line in lines if line.strip("\u200b "))


def _poll_text(poll: Any) -> str:
    return "\n".join(line for line in (poll.question, *(answer.text for answer in poll.answers)) if line)


def _component_text(component: Any) -> Iterator[str]:
    """The texts of a message that is made of components instead of embeds."""
    if isinstance(component, discord.TextDisplay):
        yield component.content
    for child in getattr(component, "children", None) or ():
        yield from _component_text(child)


def readable_text(message: Any) -> str:
    """Everything a message says, its embeds and poll too: what a person asks to have translated.

    The preview of a link says nothing the member wrote, so it is read only when there is
    nothing else.
    """
    typed = message_text(message)
    parts = _with_snapshots(message)
    embeds = [embed for part in parts for embed in getattr(part, "embeds", None) or ()]
    posted = [_poll_text(part.poll) for part in parts if getattr(part, "poll", None)]
    posted += [_embed_text(embed) for embed in embeds if getattr(embed, "type", None) in (None, "rich")]
    for part in parts:
        for component in getattr(part, "components", None) or ():
            posted += _component_text(component)
    text = "\n".join(part for part in (typed, *posted) if part.strip())
    if has_translatable_text(text):
        return text
    previews = [_embed_text(embed) for embed in embeds]
    return "\n".join(part for part in previews if part.strip()) or text


def has_picture(message: Any) -> bool:
    """Whether a picture was posted with the message."""
    for part in _with_snapshots(message):
        for attachment in getattr(part, "attachments", None) or ():
            kind = str(getattr(attachment, "content_type", None) or "").lower()
            name = str(getattr(attachment, "filename", None) or "").lower()
            if kind.startswith("image/") or (not kind and name.endswith(_PICTURE_NAMES)):
                return True
        for embed in getattr(part, "embeds", None) or ():
            if getattr(getattr(embed, "image", None), "url", None):
                return True
    return False


def text_locale(text: str) -> str | None:
    """"uk" for words in Ukrainian, "en" for any other words, None when there are none."""
    letters = [char for char in protect_markup(text or "")[0] if char.isalpha()]
    if not letters:
        return None
    cyrillic = sum(1 for char in letters if _CYRILLIC.match(char))
    return "uk" if cyrillic * 2 > len(letters) and not _NOT_UKRAINIAN.search(text) else "en"


# ---------------------------------------------------------------- writing a translation


def as_quote(text: str, flag: str = "") -> str:
    """``text`` as a Discord quote; the flag of its language, when it needs one, stands in the first line."""
    if flag:
        # Discord would show a heading mark that comes after the flag as it is.
        mark = _LINE_MARKS.match(text)
        text = f"{flag} {text[mark.end():] if mark else text}"
    return "\n".join(f"> {line}" if line else ">" for line in text.splitlines() or [text])


def quoted_chunks(text: str, limit: int = CHUNK_LIMIT, *, max_chunks: int = MAX_CHUNKS, flag: str = "") -> list[str]:
    """Split a translation into at most ``max_chunks`` quotes of at most ``limit`` characters each.

    Quoting adds two characters per line, so a chunk of many short lines can pass the limit
    after it was split; the split is redone with a smaller one instead of cutting lines out
    of the middle of the translation.
    """
    size = limit
    while True:
        chunks = split_for_discord(text, size, max_chunks=max_chunks)
        quoted = [as_quote(chunk, "" if index else flag) for index, chunk in enumerate(chunks)]
        if all(len(chunk) <= limit for chunk in quoted) or size <= limit // 4:
            return [truncate_cleanly(chunk, limit) for chunk in quoted]
        size -= max(1, limit // 10)


def excerpt(text: str) -> str:
    """The beginning of a long text on one line, or the whole of a short one."""
    if len(text) <= EXCERPT:
        return text
    line = " ".join(_LINE_MARKS.sub("", text).split())
    head = truncate_cleanly(line, EXCERPT)
    closing = _cut_marks(line, len(head.removesuffix("…")))
    return head + ("" if head.endswith("…") else " …") + closing


def _cut_marks(text: str, cut: int) -> str:
    """What closes the bold text, code, spoilers and the like that a cut at ``cut`` leaves open."""
    formatted: list[tuple[int, int, str]] = []
    opened: dict[str, int] = {}
    for found in _MARKS.finditer(text):
        code, mark = found.groups()
        if code:
            formatted.append((found.start() + len(code), found.end(), code))
        elif mark in opened:
            formatted.append((opened.pop(mark), found.end(), mark))
        elif mark and not text.startswith("* ", found.start()):
            opened[mark] = found.end()
    return "".join(mark for start, end, mark in sorted(formatted, reverse=True) if start <= cut < end)


def write_translations(
    messages: Iterable[tuple[Any, list[tuple[Language, str]]]],
) -> tuple[str, list[tuple[Any, Language]]]:
    """One post for the translations of a few messages, given as ``(key, [(language, text), …])``.

    Returns the post and what it shows only the beginning of, as ``(key, language)``. The flag
    of each language stands in its line when the post has more than one.
    """
    messages = list(messages)
    flags = len({language.name for _, translations in messages for language, _ in translations}) > 1

    def write(longest: int) -> tuple[str, list[tuple[Any, Language]]]:
        quotes, cut = [], []
        for key, translations in messages:
            long = max((len(text) for _, text in translations), default=0) > longest
            for language, text in translations:
                shown = excerpt(text) if long else text
                if shown != text:
                    cut.append((key, language))
                quotes.append(as_quote(shown, language.flag if flags else ""))
        return "\n".join(quotes), cut

    post, cut = write(LONG_TRANSLATION)
    if len(post) > CHUNK_LIMIT:
        post, cut = write(EXCERPT)
    return post, cut


def under_answer(answer: str, translations: list[tuple[Language, str]]) -> str:
    """The bot's own words with their translations below, as far as one message has room."""
    if not translations:
        return answer
    room = (DISCORD_LIMIT - len(answer)) // len(translations) - 1
    if room < EXCERPT // 2:
        return answer
    quotes = [quoted_chunks(text, room, max_chunks=1, flag=language.flag)[0] for language, text in translations]
    return "\n".join([answer, *quotes])


# ---------------------------------------------------------------- recognising a translation


def is_translation_post(message: Any) -> bool:
    """Whether a message of the bot is a translation of somebody's words: quotes and nothing else.

    Posts from before 2026-12-28 also have a small heading (``-#``) above each language.
    """
    lines = str(getattr(message, "content", None) or "").splitlines()
    return bool(lines) and all(line.startswith((">", "-# ")) for line in lines)


def _lines_before_translation(lines: list[str]) -> Iterator[str]:
    for index, line in enumerate(lines):
        if index and _ANSWER_TRANSLATION.match(line) and all(rest.startswith(">") for rest in lines[index:]):
            return
        yield line


def own_words(content: str) -> str:
    """An answer of the bot without the translations ``under_answer`` put below it."""
    return "\n".join(_lines_before_translation(content.splitlines()))
