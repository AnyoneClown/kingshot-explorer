"""Update news: the notes the bot posts in every server after it changed.

The notes are written by hand in ``assets/update_news.toml``, one ``[[update]]`` per
post, oldest first. Each server remembers the id of the newest note it was given
(``guild_configurations.update_news_last_id``); what comes after it in the file is
what the server has not seen. This module only reads the file and decides what is
pending: posting is done by ``handlers.update_news_handler``.

A note can show pictures: ``pictures = ["kvk-site"]`` names PNG files in
``assets/update_news/``. A server whose kingdom has its own version
(``kvk-site-777.png``) gets that one, every other server ``kvk-site.png``.
"""

from __future__ import annotations

import functools
import logging
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Sequence

logger = logging.getLogger(__name__)

UPDATE_NEWS_PATH = Path(__file__).resolve().parents[1] / "assets" / "update_news.toml"
UPDATE_NEWS_PICTURES = UPDATE_NEWS_PATH.parent / "update_news"

MAX_ID_CHARS = 64
MAX_TITLE_CHARS = 80
# Three languages of one note, each grown by translation, must fit one Discord message.
MAX_TEXT_CHARS = 900
# A server that fell behind gets the newest notes only, not a wall of posts.
MAX_PENDING = 3
# With a server's three languages, still within Discord's 10 embeds of one message.
MAX_PICTURES = 4
# Notes up to this one are over, also for a server that never got them: it had no channel for
# them, and now that its gift-code channel is the default it must not be told old news there.
CLOSED_THROUGH = "2026-12-next-kvk-and-events"

_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*$")


@dataclass(frozen=True)
class UpdateNote:
    id: str
    title: str
    text: str
    # Names of pictures in UPDATE_NEWS_PICTURES, shown under the text in this order.
    pictures: tuple[str, ...] = ()


def parse_update_news(raw: str) -> tuple[UpdateNote, ...]:
    """The notes of a news file, oldest first. Raises ValueError on a malformed file."""
    try:
        data = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"update news is not valid TOML: {error}") from None
    notes: list[UpdateNote] = []
    seen: set[str] = set()
    for position, item in enumerate(data.get("update") or [], start=1):
        if not isinstance(item, dict):
            raise ValueError(f"update {position} is not a table")
        note_id, title, text = (str(item.get(key) or "").strip() for key in ("id", "title", "text"))
        where = f"update {position} ({note_id or 'no id'})"
        if not _ID_PATTERN.match(note_id) or len(note_id) > MAX_ID_CHARS:
            raise ValueError(f"{where}: id must be lower-case letters, digits and dashes, up to {MAX_ID_CHARS}")
        if note_id in seen:
            raise ValueError(f"{where}: this id is used twice")
        if not title or len(title) > MAX_TITLE_CHARS:
            raise ValueError(f"{where}: title must have 1 to {MAX_TITLE_CHARS} characters")
        if not text or len(text) > MAX_TEXT_CHARS:
            raise ValueError(f"{where}: text must have 1 to {MAX_TEXT_CHARS} characters, it has {len(text)}")
        pictures = item.get("pictures") or []
        if (
            not isinstance(pictures, list)
            or len(pictures) > MAX_PICTURES
            or not all(isinstance(name, str) and _ID_PATTERN.match(name) for name in pictures)
        ):
            raise ValueError(
                f"{where}: pictures must be a list of up to {MAX_PICTURES} names of lower-case letters, digits and dashes"
            )
        seen.add(note_id)
        notes.append(UpdateNote(note_id, title, text, tuple(pictures)))
    return tuple(notes)


@functools.lru_cache(maxsize=1)
def load_update_news() -> tuple[UpdateNote, ...]:
    """The bundled notes. A missing or broken file means no news, never a bot that cannot start."""
    try:
        return parse_update_news(UPDATE_NEWS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.exception("Could not read update news from %s", UPDATE_NEWS_PATH)
        return ()


def picture_path(name: str, kingdom: int | None, folder: Path = UPDATE_NEWS_PICTURES) -> Path | None:
    """The file of picture ``name`` for a server of ``kingdom``: its kingdom's version when
    there is one, else the general one; None when neither exists."""
    candidates = [folder / f"{name}-{kingdom}.png"] if kingdom else []
    candidates.append(folder / f"{name}.png")
    return next((path for path in candidates if path.is_file()), None)


def latest_id(notes: Sequence[UpdateNote]) -> str | None:
    return notes[-1].id if notes else None


def pending_notes(notes: Sequence[UpdateNote], last_id: str | None, limit: int = MAX_PENDING) -> list[UpdateNote]:
    """The notes a server has not been given yet, oldest first.

    A server without a marker is new to update news and gets the newest note only. A
    marker that is no longer in the file (the note was withdrawn) means nothing is
    pending: guessing would post old news again. Notes up to CLOSED_THROUGH are never pending.
    """
    ids = [note.id for note in notes]
    if last_id is None:
        start = len(notes) - 1
    elif last_id in ids:
        start = ids.index(last_id) + 1
    else:
        return []
    if CLOSED_THROUGH in ids:
        start = max(start, ids.index(CLOSED_THROUGH) + 1)
    return list(notes[max(start, 0) :])[-limit:]
