"""Pictures from chat, made small enough to show to a chat model.

The handler collects a ``MediaRef`` for every picture in a message (attachment, GIF,
sticker). ``ChatImageLoader`` downloads the ones the bot is going to look at, shrinks
them and turns them into JPEG, because the price of a picture grows with its size in
pixels. An animation becomes a strip of a few frames.

Only Discord's own hosts are ever downloaded from: the bot runs on a home network and
must not fetch an address a chat member chose.
"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import warnings
from collections import OrderedDict
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from PIL import Image

logger = logging.getLogger(__name__)

# Decoded size above which a picture is not opened at all. A 16-megapixel frame takes
# 64 MB as RGBA; the bot has 512 MB, and a small PNG can claim to be far larger.
MAX_PIXELS = 16_000_000
# A phone's photo. An ordinary JPEG is decoded at an eighth to a half of its size, so a large
# one takes no more memory than a small picture; a progressive one is held whole first.
MAX_JPEG_PIXELS = 50_000_000
# Pillow refuses (DecompressionBombError) anything over twice this, wherever the bot
# decodes a picture it did not draw itself.
Image.MAX_IMAGE_PIXELS = MAX_JPEG_PIXELS // 2
# Its warning from half of that on says nothing new: the limits above decide.
warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)
# Frames x pixels above which only the first frame of an animation is shown: reaching
# the last frame of a GIF means decoding every frame before it.
MAX_ANIMATION_PIXELS = 200_000_000
ANIMATION_FRAMES = 3
# Transparent areas are shown on Discord's dark background, as members see them.
_BACKGROUND = (49, 51, 56)
_FRAME_GAP = 8
_ORIENTATION = 0x0112
_TURNS = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


@dataclass(frozen=True)
class MediaRef:
    """A picture posted in chat that the bot could look at."""

    url: str
    # Identifies the picture across requests (the URL itself carries an expiring signature).
    key: str
    name: str = ""
    size: int | None = None


@dataclass(frozen=True)
class ChatImage:
    """A picture ready to be sent to a model."""

    key: str
    data: bytes
    media_type: str = "image/jpeg"
    # More than 1: that many frames of an animation, side by side, left to right.
    frames: int = 1

    @property
    def base64(self) -> str:
        return base64.standard_b64encode(self.data).decode("ascii")


def _flatten(image: Image.Image) -> Image.Image:
    """An RGB copy of the current frame, with transparency replaced by the background."""
    if image.mode in ("RGBA", "LA", "P", "PA"):
        rgba = image.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, _BACKGROUND)
        canvas.paste(rgba, mask=rgba.getchannel("A"))
        return canvas
    return image.convert("RGB")


def _turn(image: Image.Image) -> Image.Transpose | None:
    """How to turn a photo upright; a note that cannot be read leaves it as it lies."""
    try:
        return _TURNS.get(image.getexif().get(_ORIENTATION))
    except Exception:
        return None


def _shrunk_frame(image: Image.Image, side: int) -> Image.Image:
    """The current frame at most ``side`` pixels wide and high, flattened to RGB.

    It is made small before it is flattened, so only the decoded frame is ever held at
    full size, not two or three full-size copies of it.
    """
    if image.mode in ("RGB", "RGBA", "L", "LA"):
        frame = image.copy()
    else:
        # Palette and other modes would be shrunk pixel by pixel (nearest neighbour).
        frame = image.convert("RGBA")
    frame.thumbnail((side, side))
    return _flatten(frame)


def render_image(raw: bytes, *, key: str, max_side: int) -> ChatImage | None:
    """Shrink a downloaded picture to ``max_side`` pixels and encode it as JPEG.

    Returns ``None`` for anything that is not a picture Pillow can open safely.
    """
    try:
        with Image.open(io.BytesIO(raw)) as image:
            photo = image.format == "JPEG" and not image.info.get("progressive")
            if image.width * image.height > (MAX_JPEG_PIXELS if photo else MAX_PIXELS):
                logger.info("Chat image skipped: %sx%s pixels is too large", image.width, image.height)
                return None
            count = int(getattr(image, "n_frames", 1) or 1)
            if count > 1 and image.width * image.height * count > MAX_ANIMATION_PIXELS:
                count = 1
            if count > 1:
                # First, middle and last frame say more about a GIF than its first frame.
                indexes = sorted({0, count // 2, count - 1})[:ANIMATION_FRAMES]
                side = max(256, max_side // 2)
                tiles = []
                for index in indexes:
                    image.seek(index)
                    tiles.append(_shrunk_frame(image, side))
                width = sum(tile.width for tile in tiles) + _FRAME_GAP * (len(tiles) - 1)
                result = Image.new("RGB", (width, max(tile.height for tile in tiles)), _BACKGROUND)
                left = 0
                for tile in tiles:
                    result.paste(tile, (left, 0))
                    left += tile.width + _FRAME_GAP
                frames = len(tiles)
            else:
                image.seek(0)
                # Lets the JPEG decoder skip pixels that would be thrown away anyway.
                image.draft("RGB", (max_side, max_side))
                # A phone stores a portrait photo lying on its side, with a note to turn it.
                turn = _turn(image)
                result = _shrunk_frame(image, max_side)
                if turn is not None:
                    result = result.transpose(turn)
                frames = 1
            buffer = io.BytesIO()
            result.save(buffer, "JPEG", quality=85)
            return ChatImage(key=key, data=buffer.getvalue(), frames=frames)
    except Exception as exc:  # truncated files, unknown formats, decompression bombs
        logger.info("Chat image could not be read (%s): %s", type(exc).__name__, exc)
        return None


class ChatImageLoader:
    """Downloads pictures from Discord and prepares them for a model."""

    ALLOWED_HOSTS = ("discordapp.com", "discordapp.net")

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        max_download_bytes: int = 12 * 1024 * 1024,
        timeout_seconds: float = 8.0,
        cache_size: int = 48,
    ):
        # Redirects are not followed: a redirect could lead away from the allowed hosts.
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=False)
        self._max_download_bytes = max_download_bytes
        # The same picture stays in the chat history of the next replies in a channel.
        self._cache: OrderedDict[tuple[str, int], ChatImage] = OrderedDict()
        self._cache_size = cache_size
        # One picture is decoded at a time: a reply may carry four, and each can take
        # tens of megabytes while it is decoded.
        self._decode_slot = asyncio.Semaphore(1)

    @classmethod
    def is_allowed(cls, url: str) -> bool:
        parts = urlsplit(url or "")
        host = (parts.hostname or "").lower()
        return parts.scheme == "https" and any(
            host == allowed or host.endswith("." + allowed) for allowed in cls.ALLOWED_HOSTS
        )

    async def load(self, ref: MediaRef, *, max_side: int) -> ChatImage | None:
        """The picture behind ``ref``, or ``None`` when it cannot be shown. Never raises."""
        cache_key = (ref.key, max_side)
        cached = self._cache.get(cache_key)
        if cached is not None:
            self._cache.move_to_end(cache_key)
            return cached
        if not self.is_allowed(ref.url):
            logger.info("Chat image skipped: not a Discord address (%s)", urlsplit(ref.url or "").hostname)
            return None
        if ref.size is not None and ref.size > self._max_download_bytes:
            logger.info("Chat image skipped: %s bytes is too large", ref.size)
            return None
        try:
            raw = await self._download(ref.url)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.info("Chat image download failed (%s): %s", type(exc).__name__, exc)
            return None
        if raw is None:
            return None
        async with self._decode_slot:
            image = await asyncio.to_thread(render_image, raw, key=ref.key, max_side=max_side)
        if image is not None and self._cache_size > 0:
            self._cache[cache_key] = image
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
        return image

    async def _download(self, url: str) -> bytes | None:
        chunks: list[bytes] = []
        total = 0
        async with self._client.stream("GET", url) as response:
            if response.status_code != 200:
                logger.info("Chat image download answered HTTP %s", response.status_code)
                return None
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > self._max_download_bytes:
                    logger.info("Chat image skipped: larger than %s bytes", self._max_download_bytes)
                    return None
                chunks.append(chunk)
        return b"".join(chunks)

    async def close(self) -> None:
        await self._client.aclose()
