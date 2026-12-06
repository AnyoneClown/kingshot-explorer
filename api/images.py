"""Pictures shown on the site, served from the folder the bot fills (``services/picture_store.py``).

The site's Content-Security-Policy allows images from the site only, so a visitor's
browser never contacts Discord's or the game's servers; and the API itself makes no
request for a picture and asks the database nothing: the address of a picture
(``/api/users/{id}/avatar?v={hash}``) names its file. A file the bot has not downloaded
yet is a 404, and the page shows a letter instead.
"""

from __future__ import annotations

from pathlib import Path

from services.picture_store import PictureStore

# What the browser may keep: the address changes with the picture.
BROWSER_CACHE = "private, max-age=2592000, immutable"


class PictureFiles:
    """Read-only access to the picture folder."""

    def __init__(self, root: Path | str | None = None):
        self._store = PictureStore(root)

    @property
    def root(self) -> Path:
        return self._store.root

    def find(self, kind: str, owner: str, version: str | None) -> tuple[Path, str] | None:
        return self._store.find(kind, owner, version)
