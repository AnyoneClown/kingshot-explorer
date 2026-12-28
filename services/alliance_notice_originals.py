"""The texts of alliance notices as players wrote them, for the **Original** button.

A notice is posted in the server's languages only. The worker keeps its original here when it
posts (``handlers.alliance_notices``), and the bot shows it to whoever presses the button.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, UTC

from sqlalchemy import delete, select

from db.models import AllianceNoticeOriginal
from db.session import DatabaseManager, get_db, read_with_retry
from services.transactions import run_db_operation

# How long the button of a post finds its text.
KEEP_DAYS = 60
LANGUAGE_CHARS = 64


@dataclass(frozen=True)
class NoticeOriginal:
    text: str
    # What the translation model called its language ("Korean"); None when it did not say.
    language: str | None = None


class AllianceNoticeOriginals:
    def __init__(self, db_manager: DatabaseManager | None = None):
        self._db_manager = db_manager

    def _db(self) -> DatabaseManager:
        return self._db_manager or get_db()

    async def save(self, key: str, original: NoticeOriginal) -> None:
        """Keep the original of a notice that is being posted, and drop those past their time.

        Every server that follows the alliance posts the same notice: the time counts from the
        last of those posts.
        """
        now = datetime.now(UTC)
        language = original.language[:LANGUAGE_CHARS] if original.language else None

        async def operation(session) -> None:
            await session.execute(
                delete(AllianceNoticeOriginal).where(AllianceNoticeOriginal.created_at < now - timedelta(days=KEEP_DAYS))
            )
            row = (
                await session.execute(select(AllianceNoticeOriginal).where(AllianceNoticeOriginal.key == key))
            ).scalar_one_or_none()
            if row is None:
                session.add(AllianceNoticeOriginal(key=key, language=language, text=original.text, created_at=now))
            else:
                row.created_at = now

        await run_db_operation(self._db(), operation, retry_on_integrity_error=True)

    async def get(self, key: str) -> NoticeOriginal | None:
        """The original, or None when it is no longer kept."""

        async def load(session) -> NoticeOriginal | None:
            row = (
                await session.execute(select(AllianceNoticeOriginal).where(AllianceNoticeOriginal.key == key))
            ).scalar_one_or_none()
            return None if row is None else NoticeOriginal(row.text, row.language)

        return await read_with_retry(self._db(), load)
