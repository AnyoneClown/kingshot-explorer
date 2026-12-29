"""Renders the result of a gift-code redemption run as a PNG card for a Discord embed.

The card answers what a server wants to know after a code went out: how many accounts have
the reward, how many of them got it now, what happened to the others, and, for a server of
several kingdoms, how that splits across them. It shares its look with the other cards
(``card_drawing``).

An account the game did not answer for is counted apart from the ones it refused: while the
run goes on, the bot tries it again by itself.

``build_redemption_stats`` is pure and does the counting; ``render_redemption_card``
is CPU-bound and synchronous, so callers on the event loop run it through
``asyncio.to_thread``.
"""

from __future__ import annotations

import functools
import logging
from dataclasses import dataclass, field
from datetime import datetime, UTC
from collections.abc import Iterable, Mapping

from PIL import Image

from services.card_drawing import (
    CARD_WIDTH,
    GOOD,
    HEADER_HEIGHT,
    MUTED,
    PADDING,
    RENDER_LOCK,
    ROOT_DIR,
    SCALE,
    TEXT,
    TRACK,
    Card,
    Paint,
    ellipsize,
    get_font,
    px,
    text_width,
)
from services.gift_redemption_service import (
    STATUS_ALREADY_REDEEMED,
    STATUS_API_REJECTED,
    STATUS_INVALID_ID,
    STATUS_ORDER,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    is_retryable_result,
)

logger = logging.getLogger(__name__)

GIFT_ICON_PATH = ROOT_DIR / "images" / "items" / "gift.png"
CARD_FILENAME = "gift-code.png"
# More rows would make the card too tall to read inside an embed.
MAX_KINGDOM_ROWS = 5

SUMMARY_HEIGHT = 92.0
DETAIL_LINE_HEIGHT = 16.0
KINGDOM_ROW_HEIGHT = 22.0
# Where the text beside the gift starts.
TEXT_LEFT = PADDING + 58

# Accounts the game has not answered for yet: no result of the redemption, only a count here.
UNANSWERED = "unanswered"
STATUSES = (*STATUS_ORDER, UNANSWERED)
# How the card says each count, in this order: for one account and for several.
STATUS_WORDS: dict[str, tuple[str, str]] = {
    STATUS_SUCCESS: ("got it now", "got it now"),
    STATUS_ALREADY_REDEEMED: ("had it already", "had it already"),
    UNANSWERED: ("not answered yet", "not answered yet"),
    STATUS_API_REJECTED: ("refused by the game", "refused by the game"),
    STATUS_INVALID_ID: ("wrong ID", "wrong IDs"),
    STATUS_SKIPPED: ("not tried", "not tried"),
}
# The same accounts when the run is over: the bot does not try them any more.
NEVER_ANSWERED = ("without an answer", "without an answer")


@dataclass(frozen=True)
class KingdomStat:
    """Results of the accounts of one kingdom. ``kingdom`` is None when it is unknown."""

    kingdom: str | None
    counts: Mapping[str, int]
    # How many kingdoms this row stands for (more than one for the "other" row).
    kingdoms: int = 1

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    @property
    def rewarded(self) -> int:
        """Accounts that have the reward now: redeemed by this run or claimed earlier."""
        return self.counts.get(STATUS_SUCCESS, 0) + self.counts.get(STATUS_ALREADY_REDEEMED, 0)

    @property
    def label(self) -> str:
        if self.kingdoms > 1:
            return f"{self.kingdoms} more kingdoms"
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

    @property
    def received(self) -> int:
        return self.counts.get(STATUS_SUCCESS, 0)

    @property
    def rewarded(self) -> int:
        """Accounts that have the reward now: redeemed by this run or claimed earlier."""
        return self.received + self.counts.get(STATUS_ALREADY_REDEEMED, 0)


def _empty_counts() -> dict[str, int]:
    return dict.fromkeys(STATUSES, 0)


def _status(result: Mapping) -> str:
    status = result.get("status_category")
    if status in STATUS_ORDER and status != STATUS_API_REJECTED:
        return status
    return UNANSWERED if is_retryable_result(dict(result)) else STATUS_API_REJECTED


def _kingdom(value) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text if text and text.lower() not in {"none", "unknown", "unavailable"} else None


def build_redemption_stats(
    gift_code: str,
    results: Iterable[Mapping],
    kingdoms_by_player: Mapping[str, object] | None = None,
    *,
    total_players: int | None = None,
) -> RedemptionStats:
    """Count results by status, overall and per kingdom.

    A result's own ``kingdom`` (resolved while redeeming, so it follows transfers)
    wins over the stored one in ``kingdoms_by_player``. ``total_players`` is how many
    accounts the run is for: those it has not reached count as not answered yet.
    """
    kingdoms_by_player = kingdoms_by_player or {}
    counts = _empty_counts()
    by_kingdom: dict[str | None, dict[str, int]] = {}
    for result in results:
        status = _status(result)
        counts[status] += 1
        kingdom = _kingdom(result.get("kingdom")) or _kingdom(kingdoms_by_player.get(str(result.get("player_id"))))
        by_kingdom.setdefault(kingdom, _empty_counts())[status] += 1

    counts[UNANSWERED] += max(0, (total_players or 0) - sum(counts.values()))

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
    """The kingdoms under the summary: the largest ones, the rest folded into one row."""
    kingdoms = list(stats.kingdoms)
    # One kingdom has the numbers of the whole card.
    if len(kingdoms) < 2:
        return []
    if len(kingdoms) <= limit:
        return kingdoms
    shown, rest = kingdoms[: limit - 1], kingdoms[limit - 1 :]
    merged = _empty_counts()
    for row in rest:
        for status, count in row.counts.items():
            merged[status] = merged.get(status, 0) + count
    # Accounts without a known kingdom ride along in this row but are not a kingdom.
    return [*shown, KingdomStat(None, merged, kingdoms=sum(1 for row in rest if row.kingdom))]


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


def _share_bar(card: Card, x: float, y: float, width: float, height: float, share: float) -> None:
    card.bar(x, y, width, height, TRACK)
    card.bar(x, y, width * share, height, GOOD)


def _detail_lines(counts: Mapping[str, int], font, width: float, *, final: bool) -> list[str]:
    """What happened to the accounts, as one sentence cut into lines ``width`` points wide."""
    words = {**STATUS_WORDS, UNANSWERED: NEVER_ANSWERED} if final else STATUS_WORDS
    parts = [
        f"{counts[status]:,} {one if counts[status] == 1 else many}"
        for status, (one, many) in words.items()
        if counts.get(status, 0)
    ]
    lines: list[str] = []
    for index, part in enumerate(parts):
        part += "," if index < len(parts) - 1 else ""
        if lines and text_width(f"{lines[-1]} {part}", font) / SCALE <= width:
            lines[-1] += f" {part}"
        else:
            lines.append(part)
    return lines


def _summary(card: Card, top: float, stats: RedemptionStats, lines: list[str], font) -> None:
    icon = _gift_icon(px(44))
    if icon is not None:
        card.paste(icon, PADDING, top + 8, 44)
    width = CARD_WIDTH - PADDING - TEXT_LEFT
    number = card.text(TEXT_LEFT, top + 36, f"{stats.rewarded:,}", get_font(26, 700), GOOD if stats.rewarded else MUTED)
    accounts = "account" if stats.total == 1 else "accounts"
    have = "has" if stats.rewarded == 1 or stats.total == 1 else "have"
    card.text(
        TEXT_LEFT + number + 4, top + 36, f"of {stats.total:,} {accounts} {have} the reward", get_font(13, 500), TEXT
    )
    _share_bar(card, TEXT_LEFT, top + 46, width, 8, stats.rewarded / stats.total if stats.total else 0)
    for index, line in enumerate(lines):
        card.text(TEXT_LEFT, top + 74 + index * DETAIL_LINE_HEIGHT, line, font, MUTED)


def _kingdoms(card: Card, top: float, rows: list[KingdomStat]) -> None:
    card.line(0, top, CARD_WIDTH, top)
    label_font, value_font = get_font(11, 500), get_font(11, 600)
    bar_left, bar_right = PADDING + 118, CARD_WIDTH - PADDING - 84
    for index, row in enumerate(rows):
        middle = top + 6 + (index + 0.5) * KINGDOM_ROW_HEIGHT
        label = ellipsize(row.label, label_font, px(bar_left - PADDING - 8))
        card.text(PADDING, middle, label, label_font, TEXT if row.kingdom or row.kingdoms > 1 else MUTED, anchor="lm")
        _share_bar(card, bar_left, middle - 3, bar_right - bar_left, 6, row.rewarded / row.total if row.total else 0)
        card.text(CARD_WIDTH - PADDING, middle, f"{row.rewarded:,} of {row.total:,}", value_font, TEXT, anchor="rm")


def render_redemption_card(
    stats: RedemptionStats,
    *,
    final: bool = False,
    title: str = "Gift code redeemed",
    accent: Paint = GOOD,
    expires_at: datetime | None = None,
    now: datetime | None = None,
) -> bytes:
    """Draw the result card and return it as PNG bytes.

    ``final``: the run is over, so an account without an answer is not waiting for one.
    The header is the code itself. ``title`` and ``expires_at`` are accepted but not drawn:
    the text of the post says both.
    """
    now = now or datetime.now(UTC)
    rows = kingdom_rows(stats)
    with RENDER_LOCK:
        detail_font = get_font(11.5, 400)
        lines = _detail_lines(stats.counts, detail_font, CARD_WIDTH - PADDING - TEXT_LEFT, final=final)
        summary_height = SUMMARY_HEIGHT + max(0, len(lines) - 1) * DETAIL_LINE_HEIGHT
        kingdoms_height = len(rows) * KINGDOM_ROW_HEIGHT + 12 if rows else 0
        card = Card(HEADER_HEIGHT + summary_height + kingdoms_height)
        card.header(0, stats.gift_code, accent, note=f"{now:%a}, {now:%b} {now.day}")
        _summary(card, HEADER_HEIGHT, stats, lines, detail_font)
        if rows:
            _kingdoms(card, HEADER_HEIGHT + summary_height, rows)
        return card.png()
