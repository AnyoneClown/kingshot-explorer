"""Keeps the in-game photos of listed players current for the web site.

A player's photo comes with every profile the bot fetches anyway (adding a player,
/player). This job fills in the rest slowly: each run asks the Jeabslist API about a few
players never checked or checked more than a week ago, one request each. It leaves the last
requests of a day to people's commands, and stops when the API answers nobody. A player it
cannot read is asked about again an hour later, so that one never holds up the rest. Then it makes the picture folder hold the current photo of every player and nothing
else (``services/picture_store.py``), so a photo saved anywhere reaches the site within a run.

Two ways are faster: ``/player`` hands the photo of the profile it just fetched to
``save_photo``, and a player opened on the web site (``avatar_wanted_at``) is checked by
``refresh_wanted`` within a minute. A checked photo is downloaded at once.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, UTC

from sqlalchemy import or_, select, update

from db.models import RegisteredPlayer
from services.picture_store import PLAYERS, PictureStore, player_picture
from services.player_info_service import uploaded_photo
from services.transactions import run_db_operation

logger = logging.getLogger(__name__)

# Every photo costs a request, and commands wait their turn behind these.
BATCH = 10
WANTED_BATCH = 20
STALE_AFTER = timedelta(days=7)
PAUSE_SECONDS = 1.5
# When a player whose profile could not be read is asked about again.
UNREADABLE_RETRY = timedelta(hours=1)
# So many of them one after the other are an outage.
UNREADABLE_IN_A_ROW = 3
# Failures that would be the same for every player. Not NETWORK_ERROR: it is also a profile that
# always takes too long, which would then stop every run at the same player.
_ABOUT_EVERYONE = frozenset({
    "MISSING_API_KEY", "AUTH_ERROR", "PREMIUM_REQUIRED", "FORBIDDEN", "RATE_LIMITED", "DAILY_LIMIT",
})


class PlayerAvatarService:
    def __init__(
        self,
        db_manager,
        kingshot_data_service,
        pictures: PictureStore | None = None,
        *,
        pause_seconds: float = PAUSE_SECONDS,
    ):
        self._db = db_manager
        self._data = kingshot_data_service
        self._pictures = pictures
        self._pause = pause_seconds

    async def run(self) -> None:
        """One run of the job: check a batch of photos, then bring the folder up to date.

        Never raises: an error would stop the loop that runs it.
        """
        try:
            await self.refresh_batch()
        except Exception:
            logger.exception("Photo check failed")
        try:
            await self.sync_pictures()
        except Exception:
            logger.exception("Could not update the player photos")

    async def run_wanted(self) -> None:
        """The one-minute run for players opened on the site. Never raises."""
        try:
            await self.refresh_wanted()
        except Exception:
            logger.exception("Check of wanted photos failed")

    async def save_photo(self, player_id: str, avatar_url: str | None) -> None:
        """Download a photo just read from a profile; ``""`` removes the player's photo."""
        if self._pictures is None or avatar_url is None:
            return
        try:
            await self._pictures.save(PLAYERS, player_id, player_picture(avatar_url))
        except Exception:
            logger.exception("Could not save the photo of player %s", player_id)

    async def sync_pictures(self) -> int:
        if self._pictures is None:
            return 0
        async with self._db.session() as session:
            wanted = {
                row.player_id: player_picture(row.avatar_url)
                for row in await session.execute(select(RegisteredPlayer.player_id, RegisteredPlayer.avatar_url))
            }
        try:
            return await self._pictures.mirror(PLAYERS, wanted, complete=True)
        except Exception:
            logger.exception("Could not update the player photos")
            return 0

    async def _due(self) -> list[tuple[int, str]]:
        cutoff = datetime.now(UTC) - STALE_AFTER
        async with self._db.read_session() as session:
            rows = await session.execute(
                select(RegisteredPlayer.id, RegisteredPlayer.player_id)
                .where(
                    or_(RegisteredPlayer.avatar_checked_at.is_(None), RegisteredPlayer.avatar_checked_at < cutoff)
                )
                .order_by(RegisteredPlayer.avatar_checked_at.asc().nulls_first(), RegisteredPlayer.id)
                .limit(BATCH)
            )
            return [(row.id, row.player_id) for row in rows]

    async def _wanted(self) -> list[tuple[int, str]]:
        async with self._db.read_session() as session:
            rows = await session.execute(
                select(RegisteredPlayer.id, RegisteredPlayer.player_id)
                .where(RegisteredPlayer.avatar_wanted_at.is_not(None))
                .order_by(RegisteredPlayer.avatar_wanted_at, RegisteredPlayer.id)
                .limit(WANTED_BATCH)
            )
            return [(row.id, row.player_id) for row in rows]

    async def _store(self, row_id: int, photo: str | None, *, again_in: timedelta = STALE_AFTER) -> None:
        values = {
            "avatar_checked_at": datetime.now(UTC) - STALE_AFTER + again_in,
            "avatar_wanted_at": None,
            # A photo is not a change of the player's profile on the site.
            "updated_at": RegisteredPlayer.updated_at,
        }
        if photo is not None:
            values["avatar_url"] = photo or None

        async def operation(session):
            await session.execute(update(RegisteredPlayer).where(RegisteredPlayer.id == row_id).values(**values))

        await run_db_operation(self._db, operation)

    async def refresh_batch(self) -> int:
        """Check one batch of players due for a look; return how many were checked."""
        if self._data is None:
            return 0
        return await self._check(await self._due())

    async def refresh_wanted(self) -> int:
        """Check the players someone opened on the site; return how many were checked."""
        if self._data is None:
            return 0
        return await self._check(await self._wanted())

    async def _check(self, due: list[tuple[int, str]]) -> int:
        """Look at the players of ``due``; returns how many were checked.

        A profile and "no such player" are answers. After a failure that would be the same for
        the next player (a refused token, a limit) the check stops, and the players
        left keep their place in the line. Any other failure is taken for this player's own,
        until several follow each other.
        """
        checked = unreadable = 0
        try:
            for index, (row_id, player_id) in enumerate(due):
                if not self._data.has_spare_budget("/players"):
                    logger.info("Photo check left for later: today's last requests are for commands")
                    break
                if index:
                    await asyncio.sleep(self._pause)
                result = await self._data.get_player(player_id, bulk=True)
                profile = result.get("data") if result.get("success") else None
                if not isinstance(profile, dict) and result.get("status_code") != 404:
                    code = result.get("error_code")
                    logger.warning("Photo check of player %s failed: %s %s", player_id, code, result.get("error_message"))
                    if code in _ABOUT_EVERYONE:
                        break
                    await self._store(row_id, None, again_in=UNREADABLE_RETRY)
                    unreadable += 1
                    if unreadable == UNREADABLE_IN_A_ROW:
                        break
                    continue
                unreadable = 0
                photo = uploaded_photo(profile)
                await self._store(row_id, photo)
                await self.save_photo(player_id, photo)
                checked += 1
        except Exception:
            logger.warning("Photo check stopped by an error", exc_info=True)
        if checked:
            logger.info("Checked the in-game photo of %s players", checked)
        return checked
