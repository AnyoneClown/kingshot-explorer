"""The pictures of the web site, kept on disk: the current version of each, nothing older.

The bot downloads a picture when it learns of it (a new avatar hash, a new server icon,
a new in-game photo) and deletes the version it replaces; the web site only reads the
folder (see docs/web.md, "Names and pictures"). Layout::

    {root}/users/{discord user id}/{avatar hash}.png
    {root}/servers/{discord server id}/{icon hash}.png
    {root}/players/{governor id}/{photo version}.{png|jpg|webp|gif}

The version in a file name is the one in the picture's address on the site (``?v=``), so
the site finds a file without asking the database, and a new version is a new address
the browser has not cached.

Pictures come only from Discord's CDN and the hosts of ``PLAYER_PHOTO_HOSTS``; the
addresses are built here from what the database holds.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import shutil
import time
from pathlib import Path
from collections.abc import Mapping
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)

USERS, SERVERS, PLAYERS = "users", "servers", "players"
KINDS = (USERS, SERVERS, PLAYERS)

DISCORD_CDN = "https://cdn.discordapp.com"
# Where photos of players come from, and the folder they are in there: Jeabslist's copies (its
# game portraits are in another folder), and the game's own host, which addresses stored before
# the move to Jeabslist still name.
PLAYER_PHOTO_HOSTS = {"jeabslist.com": "/avatars/", "got-global-avatar.akamaized.net": "/"}
EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}
MEDIA_TYPES = {extension: media_type for media_type, extension in EXTENSIONS.items()}
MAX_BYTES = 2 * 1024 * 1024

DISCORD_HASH = re.compile(r"^(a_)?[0-9a-f]{32}$")
# Owners and versions become folder and file names: nothing else may pass.
SAFE_NAME = re.compile(r"^[0-9A-Za-z_-]{1,64}$")

PAUSE_SECONDS = 0.2  # between downloads of one pass
RETRY_AFTER_SECONDS = 24 * 3600  # an address without a usable picture is tried again a day later
UNREACHABLE_RETRY_SECONDS = 10 * 60  # one whose server did not answer, sooner


def default_root() -> Path:
    return Path(os.environ.get("PICTURES_DIR", "pictures"))


def discord_avatar_url(user_id: int | str, avatar_hash: str | None) -> str | None:
    if not avatar_hash or not DISCORD_HASH.match(avatar_hash):
        return None
    return f"{DISCORD_CDN}/avatars/{user_id}/{avatar_hash}.png?size=128"


def discord_icon_url(guild_id: int | str, icon_hash: str | None) -> str | None:
    if not icon_hash or not DISCORD_HASH.match(icon_hash):
        return None
    return f"{DISCORD_CDN}/icons/{guild_id}/{icon_hash}.png?size=128"


def player_photo_url(url: str | None) -> str | None:
    """The photo's address when it is one the site may download, else None."""
    if not url:
        return None
    parts = urlsplit(url)
    folder = PLAYER_PHOTO_HOSTS.get(parts.hostname or "")
    if parts.scheme != "https" or folder is None or parts.port is not None:
        return None
    return url if parts.path.startswith(folder) and ".." not in parts.path else None


def photo_version(url: str) -> str:
    """A player's photo version: short, and new whenever the address changes."""
    return hashlib.sha256(url.encode()).hexdigest()[:12]


def safe(name: str | int | None) -> str | None:
    text = None if name is None else str(name)
    return text if text and SAFE_NAME.match(text) else None


class PictureStore:
    """Reading is for the site; ``mirror`` and ``save`` (downloads) are for the bot."""

    def __init__(
        self,
        root: Path | str | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        pause_seconds: float = PAUSE_SECONDS,
    ):
        self.root = Path(root) if root is not None else default_root()
        self._transport = transport
        self._pause = pause_seconds
        self._failed: dict[tuple[str, str, str], float] = {}
        self._lock = asyncio.Lock()

    # --- reading -------------------------------------------------------------------------

    def _folder(self, kind: str, owner: str) -> Path:
        return self.root / kind / owner

    def find(self, kind: str, owner: str | int, version: str | None) -> tuple[Path, str] | None:
        """The file of this version of the picture and its media type, or None."""
        owner, version = safe(owner), safe(version)
        if kind not in KINDS or owner is None or version is None:
            return None
        for extension, media_type in MEDIA_TYPES.items():
            path = self._folder(kind, owner) / f"{version}.{extension}"
            if path.is_file():
                return path, media_type
        return None

    # --- writing -------------------------------------------------------------------------

    async def _download(self, client: httpx.AsyncClient, url: str) -> tuple[bytes, str] | None:
        """The picture; None when the address has none. Raises ``httpx.HTTPError`` when the
        server is unreachable or busy, which says nothing about the picture."""
        async with client.stream("GET", url) as response:
            if response.status_code == 429 or response.status_code >= 500:
                response.raise_for_status()
            media_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if response.status_code != 200 or media_type not in EXTENSIONS:
                logger.info("No picture at %s: %s %s", urlsplit(url).hostname, response.status_code, media_type)
                return None
            content = bytearray()
            async for part in response.aiter_bytes():
                content += part
                if len(content) > MAX_BYTES:
                    logger.info("The picture at %s is over %s bytes", urlsplit(url).hostname, MAX_BYTES)
                    return None
        return bytes(content), EXTENSIONS[media_type]

    def _write(self, kind: str, owner: str, version: str, content: bytes, extension: str) -> None:
        folder = self._folder(kind, owner)
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{version}.{extension}"
        temporary = folder / f".{version}.{extension}.part"
        temporary.write_bytes(content)
        temporary.replace(target)  # the site never sees half a file
        for old in folder.iterdir():
            if old != target:
                old.unlink(missing_ok=True)

    def _remove(self, kind: str, owner: str) -> None:
        shutil.rmtree(self._folder(kind, owner), ignore_errors=True)

    async def mirror(self, kind: str, wanted: Mapping[str | int, tuple[str, str] | None], *, complete: bool) -> int:
        """Make the folder hold ``wanted``: owner -> (version, address), or None for no picture.

        Missing versions are downloaded one at a time and replace the older file. With
        ``complete`` the mapping names every owner of the kind, so folders of anyone
        else are removed. Returns how many pictures were downloaded.
        """
        if kind not in KINDS:
            raise ValueError(kind)
        async with self._lock:
            return await self._mirror(kind, wanted, complete=complete)

    async def _mirror(self, kind: str, wanted, *, complete: bool) -> int:
        targets: dict[str, tuple[str, str] | None] = {}
        for owner, picture in wanted.items():
            name = safe(owner)
            if name is None:
                continue
            if picture is not None and safe(picture[0]) is None:
                picture = None
            targets[name] = picture

        if complete:
            kind_folder = self.root / kind
            if kind_folder.is_dir():
                for folder in kind_folder.iterdir():
                    if folder.is_dir() and targets.get(folder.name) is None:
                        self._remove(kind, folder.name)
        for owner, picture in targets.items():
            if picture is None:
                self._remove(kind, owner)

        missing = [
            (owner, version, url)
            for owner, picture in targets.items()
            if picture is not None
            for version, url in [picture]
            if self.find(kind, owner, version) is None and not self._recently_failed(kind, owner, version)
        ]
        if not missing:
            return 0

        saved = 0
        async with httpx.AsyncClient(
            timeout=10, follow_redirects=False, transport=self._transport, headers={"User-Agent": "kingshot-bot"}
        ) as client:
            for index, (owner, version, url) in enumerate(missing):
                if index and self._pause:
                    await asyncio.sleep(self._pause)
                retry_after = RETRY_AFTER_SECONDS
                try:
                    picture = await self._download(client, url)
                except httpx.HTTPError as error:
                    logger.warning("Picture download from %s failed: %s", urlsplit(url).hostname, type(error).__name__)
                    picture, retry_after = None, UNREACHABLE_RETRY_SECONDS
                if picture is None:
                    self._failed[(kind, owner, version)] = time.monotonic() + retry_after
                    continue
                try:
                    self._write(kind, owner, version, *picture)
                except OSError:
                    logger.exception("Could not write the picture of %s %s", kind, owner)
                    break  # the disk is full or read-only: the next pass tries again
                saved += 1
        if saved:
            logger.info("Downloaded %s %s pictures", saved, kind)
        return saved

    def _recently_failed(self, kind: str, owner: str, version: str) -> bool:
        retry_at = self._failed.get((kind, owner, version))
        return retry_at is not None and time.monotonic() < retry_at

    async def save(self, kind: str, owner: str | int, picture: tuple[str, str] | None) -> int:
        """One owner's picture, after a change: download it, or remove it when None."""
        return await self.mirror(kind, {owner: picture}, complete=False)


# --- what the database holds, as (version, address) -------------------------------------


def user_picture(user_id: int | str, avatar_hash: str | None) -> tuple[str, str] | None:
    url = discord_avatar_url(user_id, avatar_hash)
    return (avatar_hash, url) if url else None


def server_picture(guild_id: int | str, icon_hash: str | None) -> tuple[str, str] | None:
    url = discord_icon_url(guild_id, icon_hash)
    return (icon_hash, url) if url else None


def player_picture(avatar_url: str | None) -> tuple[str, str] | None:
    url = player_photo_url(avatar_url)
    return (photo_version(url), url) if url else None
