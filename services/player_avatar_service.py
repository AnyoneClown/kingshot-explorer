"""Keeps the in-game photos of listed players current for the web site.

A player's photo comes with every profile the bot fetches anyway (adding a player,
/player, alliance imports). This job fills in the rest slowly: each run asks the KingShot
Data API about a few players never checked or checked more than a week ago, and stops at the
first sign the service is struggling. Those whose internal id is known take one request
together, the others one each. Then it makes the picture folder hold the current photo of
every player and nothing else (``services/picture_store.py``), so a photo saved anywhere
reaches the site within a run.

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
from services.kingshot_data_service import DataUnavailable
from services.picture_store import PLAYERS, PictureStore, player_picture
from services.player_info_service import is_null_profile, uploaded_photo
from services.text_utils import positive_int
from services.transactions import run_db_operation

logger = logging.getLogger(__name__)

BATCH = 40
WANTED_BATCH = 20
STALE_AFTER = timedelta(days=7)
# When a player whose profile came back empty is asked about again.
EMPTY_PROFILE_RETRY = timedelta(hours=1)
PAUSE_SECONDS = 1.5


def _outage(result: object) -> bool:
    """A failed answer that says the service is down or busy, not that the player is unknown."""
    if not isinstance(result, dict):
        return True
    status = result.get("status_code")
    if status is None:
        return True  # no HTTP answer at all: a network error
    return isinstance(status, int) and (status == 429 or status >= 500)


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

    async def _due(self) -> list[tuple[int, str, str | None]]:
        cutoff = datetime.now(UTC) - STALE_AFTER
        async with self._db.read_session() as session:
            rows = await session.execute(
                select(RegisteredPlayer.id, RegisteredPlayer.player_id, RegisteredPlayer.player_uid)
                .where(
                    or_(RegisteredPlayer.avatar_checked_at.is_(None), RegisteredPlayer.avatar_checked_at < cutoff)
                )
                .order_by(RegisteredPlayer.avatar_checked_at.asc().nulls_first(), RegisteredPlayer.id)
                .limit(BATCH)
            )
            return [(row.id, row.player_id, row.player_uid) for row in rows]

    async def _wanted(self) -> list[tuple[int, str, str | None]]:
        async with self._db.read_session() as session:
            rows = await session.execute(
                select(RegisteredPlayer.id, RegisteredPlayer.player_id, RegisteredPlayer.player_uid)
                .where(RegisteredPlayer.avatar_wanted_at.is_not(None))
                .order_by(RegisteredPlayer.avatar_wanted_at, RegisteredPlayer.id)
                .limit(WANTED_BATCH)
            )
            return [(row.id, row.player_id, row.player_uid) for row in rows]

    async def _store(self, row_id: int, photo: str | None, *, again_in: timedelta = STALE_AFTER) -> None:
        values = {
            # When it is next due counts from here (``_due``).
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

    async def _check(self, due: list[tuple[int, str, str | None]]) -> int:
        """Look at the players of ``due``; returns how many were checked before an outage."""
        by_uid = [(row_id, player_id, uid) for row_id, player_id, uid in due if positive_int(uid) is not None]
        by_fid = [(row_id, player_id) for row_id, player_id, uid in due if positive_int(uid) is None]
        checked = 0
        try:
            checked += await self._check_known(by_uid)
            for index, (row_id, player_id) in enumerate(by_fid):
                if index or by_uid:
                    await asyncio.sleep(self._pause)
                result = await self._data.get_player_by_fid(player_id)
                if _outage(result):
                    raise DataUnavailable(result.get("status_code") if isinstance(result, dict) else "no answer")
                await self._keep(row_id, player_id, result.get("data") if result.get("success") else None)
                checked += 1
        except DataUnavailable as error:
            logger.warning("Photo check stopped: the KingShot Data API answered %s", error)
        except Exception:
            logger.warning("Photo check stopped: the KingShot Data API failed", exc_info=True)
        if checked:
            logger.info("Checked the in-game photo of %s players", checked)
        return checked

    async def _check_known(self, players: list[tuple[int, str, str]]) -> int:
        """Players whose internal id is on record: one request for all of them."""
        if not players:
            return 0
        profiles = await self._data.resolve_players([uid for _, _, uid in players])
        for row_id, player_id, uid in players:
            # One that is missing may only not have been looked up: it counts as an empty answer.
            await self._keep(row_id, player_id, profiles.get(str(positive_int(uid))) or {"uid": uid})
        return len(players)

    async def _keep(self, row_id: int, player_id: str, data: object) -> None:
        """Store what one answer says about a player's photo."""
        if not isinstance(data, dict) or data.get("error"):
            await self._store(row_id, None)  # "not found": checked, with nothing to store
        elif is_null_profile(data):
            # The gateway's empty answer to a valid ID: the photo stays, and is asked for again.
            await self._store(row_id, None, again_in=EMPTY_PROFILE_RETRY)
        else:
            photo = uploaded_photo(data)
            await self._store(row_id, photo)
            await self.save_photo(player_id, photo)
