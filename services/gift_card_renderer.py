"""Renders the result of a gift-code redemption run as a PNG card for a Discord embed.

The text of the post has the code, its expiry and how many accounts have the reward. The
card shows what is behind that number: how many got it now, how many already had it, how
many failed and why, and how that splits across kingdoms.

``build_redemption_stats`` is pure and does the counting; ``render_redemption_card``
is CPU-bound and synchronous, so callers on the event loop run it through
``asyncio.to_thread``.
"""

from __future__ import annotations

import functools
import logging
from dataclasses import dataclass, field
from collections.abc import Iterable, Mapping

from PIL import Image

from services.card_drawing import (
    AMBER,
    BLUE,
    CARD_WIDTH,
    FIGURE_SIZE,
    GOOD,
    HEADER_HEIGHT,
    MUTED,
    NOTE_SIZE,
    PADDING,
    RED,
    RENDER_LOCK,
    ROOT_DIR,
    ROW_SIZE,
    SCALE,
    TEXT,
    TRACK,
    Card,
    Color,
    ellipsize,
    get_font,
    px,
)
from services.gift_redemption_service import (
    STATUS_ALREADY_REDEEMED,
    STATUS_API_REJECTED,
    STATUS_INVALID_ID,
    STATUS_ORDER,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
)

logger = logging.getLogger(__name__)

GIFT_ICON_PATH = ROOT_DIR / "images" / "items" / "gift.png"
CARD_FILENAME = "gift-code.png"
# More rows would make the card too tall to read inside an embed.
MAX_KINGDOM_ROWS = 5

SUMMARY_HEIGHT = 86
KINGDOM_ROW_HEIGHT = 25

STATUS_STYLE: dict[str, tuple[str, Color]] = {
    STATUS_SUCCESS: ("Received", GOOD),
    STATUS_ALREADY_REDEEMED: ("Already had it", BLUE),
    STATUS_API_REJECTED: ("Rejected", RED),
    STATUS_INVALID_ID: ("Invalid ID", AMBER),
    STATUS_SKIPPED: ("Skipped", MUTED),
}


@dataclass(frozen=True)
class KingdomStat:
    """Results of the accounts of one kingdom, or of all the smaller ones together.

    ``kingdom`` is its number, the words for the smaller ones, or None when it is unknown.
    """

    kingdom: str | None
    counts: Mapping[str, int]

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    @property
    def rewarded(self) -> int:
        """Accounts that have the reward now: redeemed by this run or claimed earlier."""
        return self.counts.get(STATUS_SUCCESS, 0) + self.counts.get(STATUS_ALREADY_REDEEMED, 0)

    @property
    def label(self) -> str:
        if not self.kingdom:
            return "Unknown kingdom"
        return f"Kingdom {self.kingdom}" if self.kingdom.isdigit() else self.kingdom


@dataclass(frozen=True)
class RedemptionStats:
    gift_code: str
    counts: Mapping[str, int] = field(default_factory=dict)
    kingdoms: tuple[KingdomStat, ...] = ()

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def _empty_counts() -> dict[str, int]:
    return dict.fromkeys(STATUS_ORDER, 0)


def _status(result: Mapping) -> str:
    status = result.get("status_category")
    return status if status in STATUS_STYLE else STATUS_API_REJECTED


def _kingdom(value) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text if text and text.lower() not in {"none", "unknown", "unavailable"} else None


def build_redemption_stats(
    gift_code: str,
    results: Iterable[Mapping],
    kingdoms_by_player: Mapping[str, object] | None = None,
) -> RedemptionStats:
    """Count results by status, overall and per kingdom.

    A result's own ``kingdom`` (resolved while redeeming, so it follows transfers)
    wins over the stored one in ``kingdoms_by_player``.
    """
    kingdoms_by_player = kingdoms_by_player or {}
    counts = _empty_counts()
    by_kingdom: dict[str | None, dict[str, int]] = {}
    for result in results:
        status = _status(result)
        counts[status] += 1
        kingdom = _kingdom(result.get("kingdom")) or _kingdom(kingdoms_by_player.get(str(result.get("player_id"))))
        by_kingdom.setdefault(kingdom, _empty_counts())[status] += 1

    def order(item):
        kingdom, kingdom_counts = item
        # Largest first; accounts without a known kingdom always come last.
        return (kingdom is None, -sum(kingdom_counts.values()), kingdom or "")

    return RedemptionStats(
        gift_code=gift_code,
        counts=counts,
        kingdoms=tuple(KingdomStat(kingdom, kingdom_counts) for kingdom, kingdom_counts in sorted(by_kingdom.items(), key=order)),
    )


def kingdom_rows(stats: RedemptionStats, limit: int = MAX_KINGDOM_ROWS) -> list[KingdomStat]:
    """Rows of the kingdom section: the largest kingdoms, the rest folded into one row."""
    kingdoms = list(stats.kingdoms)
    # One row for everybody would repeat the totals above it.
    if len(kingdoms) <= 1:
        return []
    if len(kingdoms) <= limit:
        return kingdoms
    shown, rest = kingdoms[: limit - 1], kingdoms[limit - 1 :]
    merged = _empty_counts()
    for row in rest:
        for status, count in row.counts.items():
            merged[status] = merged.get(status, 0) + count
    # Accounts without a known kingdom ride along in this row but are not a kingdom.
    more = sum(1 for row in rest if row.kingdom)
    return [*shown, KingdomStat(f"{more} more kingdom{'' if more == 1 else 's'}", merged)]


# ------------------------------------------------------------------- drawing


@functools.lru_cache(maxsize=4)
def _gift_icon(size: int) -> Image.Image | None:
    try:
        with Image.open(GIFT_ICON_PATH) as source:
            icon = source.convert("RGBA")
            icon.thumbnail((size, size), Image.LANCZOS)
            return icon
    except Exception:
        logger.warning("Could not read the gift artwork %s", GIFT_ICON_PATH, exc_info=True)
        return None


def _segments(card: Card, x: float, y: float, width: float, height: float, counts: Mapping[str, int]) -> None:
    """One bar split by status, in ``STATUS_ORDER``."""
    total = sum(counts.values())
    card.bar(x, y, width, height, TRACK)
    if not total:
        return
    gap = 1.5
    parts = [(status, counts.get(status, 0)) for status in STATUS_ORDER if counts.get(status, 0)]
    usable = width - gap * (len(parts) - 1)
    cursor = x
    for status, count in parts:
        # Every status that occurred stays visible, however small its share.
        part = max(2.0, usable * count / total)
        part = min(part, x + width - cursor)
        card.bar(cursor, y, part, height, STATUS_STYLE[status][1])
        cursor += part + gap


def _summary(card: Card, top: float, stats: RedemptionStats) -> None:
    """How many accounts got each result: the numbers, their words, and one bar for the shares."""
    icon = _gift_icon(px(34))
    left = float(PADDING)
    if icon is not None:
        card.paste(icon, PADDING, top + 14, 34)
        left += 46
    # The reward is what the card is about, so its number is there even when it is zero.
    shown = [status for status in STATUS_ORDER if stats.counts.get(status, 0) or status == STATUS_SUCCESS]
    label_font, count_font = get_font(NOTE_SIZE, 400), get_font(FIGURE_SIZE, 700)
    # Each result is as wide as its own words or number, so five of them fit side by side.
    widths = [
        max(label_font.getlength(STATUS_STYLE[status][0]), count_font.getlength(str(stats.counts.get(status, 0)))) / SCALE
        for status in shown
    ]
    gap = min(24.0, (CARD_WIDTH - PADDING - left - sum(widths)) / max(1, len(shown) - 1))
    for status, width in zip(shown, widths):
        label, color = STATUS_STYLE[status]
        count = stats.counts.get(status, 0)
        card.text(left, top + 33, str(count), count_font, color if count else MUTED)
        card.text(left, top + 50, label, label_font, MUTED)
        left += width + gap
    _segments(card, PADDING, top + 64, CARD_WIDTH - PADDING * 2, 7, stats.counts)


def _kingdoms(card: Card, top: float, rows: list[KingdomStat]) -> None:
    """A line per kingdom: its results in the colors above, and how many of its accounts have the reward."""
    card.line(0, top, CARD_WIDTH, top)
    label_font = get_font(ROW_SIZE, 500)
    value_font = get_font(ROW_SIZE, 600)
    bar_left = PADDING + 122
    bar_right = CARD_WIDTH - PADDING - 82
    for index, row in enumerate(rows):
        middle = top + 5 + index * KINGDOM_ROW_HEIGHT + KINGDOM_ROW_HEIGHT / 2
        label = ellipsize(row.label, label_font, px(bar_left - PADDING - 8))
        card.text(PADDING, middle, label, label_font, TEXT if row.kingdom else MUTED, anchor="lm")
        _segments(card, bar_left, middle - 3, bar_right - bar_left, 6, row.counts)
        card.text(CARD_WIDTH - PADDING, middle, f"{row.rewarded} of {row.total}", value_font, TEXT, anchor="rm")


def render_redemption_card(stats: RedemptionStats, *, title: str = "Result", accent: Color = GOOD) -> bytes:
    """Draw the result card and return it as PNG bytes."""
    rows = kingdom_rows(stats)
    kingdoms_height = len(rows) * KINGDOM_ROW_HEIGHT + 10 if rows else 0
    with RENDER_LOCK:
        card = Card(HEADER_HEIGHT + SUMMARY_HEIGHT + kingdoms_height)
        accounts = f"{stats.total} account{'' if stats.total == 1 else 's'}"
        # The code is on the picture too, for whoever saves it or opens it on its own.
        card.header(0, title, accent, count=accounts, note=stats.gift_code)
        _summary(card, HEADER_HEIGHT, stats)
        if rows:
            _kingdoms(card, HEADER_HEIGHT + SUMMARY_HEIGHT, rows)
        return card.png()
