"""PNG cards for the KvK commands: a kingdom's history and a two-kingdom comparison.

Both read the summaries built by ``KVKService`` (wins, losses, win rates, streak and
the normalized match history). Missing values are drawn as "–", never as zero.

The comparison has four rows: castle battles, preparation, castles captured and castles
defended. Each bar is the share won, so that a kingdom with more seasons is not ahead by
that alone. The site compares the same four (``web/src/pages/Kvk.tsx``).

CPU-bound and synchronous: callers on the event loop go through ``asyncio.to_thread``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from collections.abc import Mapping, Sequence

from services.card_drawing import (
    AMBER,
    BLUE,
    CARD_WIDTH,
    GOOD,
    HEADER_HEIGHT,
    MUTED,
    PADDING,
    RED,
    RENDER_LOCK,
    TEXT,
    TRACK,
    Card,
    Paint,
    as_number,
    get_font,
)

HISTORY_FILENAME = "kvk-history.png"
COMPARE_FILENAME = "kvk-compare.png"

TILES_HEIGHT = 56
SEASONS_HEIGHT = 104
TOTALS_HEIGHT = 30
MAX_SEASONS = 10
# A column of the season chart is never wider than with eight seasons: a few marks would drift apart.
MAX_SEASON_WIDTH = 45.75
MARK_SIZE = 22

NAMES_HEIGHT = 30
METRIC_ROW_HEIGHT = 36

# The two sides of a comparison.
SIDE_A = BLUE
SIDE_B = AMBER


def _count(value: Any) -> str:
    number = as_number(value)
    return "–" if number is None else f"{int(number)}"


def _record(stats: Mapping, wins: str, losses: str) -> str:
    won, lost = _count(stats.get(wins)), _count(stats.get(losses))
    return "–" if won == lost == "–" else f"{won}–{lost}"


def _rate(stats: Mapping, wins: str, losses: str, rate: str) -> str:
    won, lost = as_number(stats.get(wins)), as_number(stats.get(losses))
    value = as_number(stats.get(rate))
    if won is None or lost is None or value is None:
        return "not known"
    if won + lost == 0:
        return "none decided yet"
    return f"{value:.0f}% won"


def _tile(card: Card, left: float, label: str, value: str, detail: str, color: Paint = TEXT) -> None:
    card.text(left, HEADER_HEIGHT + 15, label, get_font(10.5, 500), MUTED)
    card.text(left, HEADER_HEIGHT + 37, value, get_font(20, 700), color)
    card.text(left, HEADER_HEIGHT + 50, detail, get_font(10.5, 400), MUTED)


def _streak(stats: Mapping) -> tuple[str, str, Paint]:
    streak = str(stats.get("currentStreak") or "")
    count = int(streak[1:]) if streak[:1] in {"W", "L"} and streak[1:].isdigit() else 0
    if not count:
        return "–", "no streak", MUTED
    won = streak[0] == "W"
    what = ("win" if won else "loss") + ("" if count == 1 else "s" if won else "es")
    return f"{count} {what}", "in the last KvK" if count == 1 else "in a row", GOOD if won else RED


def _seasons(card: Card, top: float, history: Sequence[Mapping]) -> None:
    """The latest seasons, oldest on the left: a mark for the preparation and one for the castle."""
    shown = list(reversed(list(history[:MAX_SEASONS])))
    if not shown:
        card.text(
            CARD_WIDTH / 2, top + SEASONS_HEIGHT / 2, "No matches recorded", get_font(11, 400), MUTED, anchor="mm"
        )
        return
    label_font, opponent_font = get_font(10.5, 500), get_font(10.5, 600)
    for label, y in (("KvK", 13), ("Prep", 36), ("Castle", 61), ("Against", 87)):
        card.text(PADDING, top + y, label, label_font, MUTED, anchor="lm")
    left = PADDING + 50
    cell = min(MAX_SEASON_WIDTH, (CARD_WIDTH - PADDING - left) / len(shown))
    for index, match in enumerate(shown):
        center = left + (index + 0.5) * cell
        season, opponent = match.get("season_id"), match.get("opponent")
        card.text(center, top + 13, "–" if season is None else f"#{season}", label_font, MUTED, anchor="mm")
        for y, key in ((25, "prepResult"), (50, "castleResult")):
            mark = center - MARK_SIZE / 2
            if match.get(key) == "win":
                card.won(mark, top + y, MARK_SIZE, GOOD, radius=5)
            elif match.get(key) == "loss":
                card.lost(mark, top + y, MARK_SIZE, RED, radius=5)
            else:
                card.text(center, top + y + MARK_SIZE / 2, "–", label_font, MUTED, anchor="mm")
        card.text(center, top + 87, "–" if opponent is None else f"K{opponent}", opponent_font, TEXT, anchor="mm")


def _of(stats: Mapping, part: str, whole: str) -> str:
    """``3 of 4``, or the part alone when the whole is not known or zero."""
    total = as_number(stats.get(whole))
    count = _count(stats.get(part))
    return f"{count} of {int(total)}" if total and count != "–" else count


def _totals(card: Card, top: float, stats: Mapping) -> None:
    left = float(PADDING)
    for part, whole, label in (
        ("castleCaptures", "attacks", "castles captured"),
        ("defensesHeld", "defenses", "defenses held"),
    ):
        left += card.text(left, top + 19, _of(stats, part, whole), get_font(12, 700), TEXT) + 5
        left += card.text(left, top + 19, label, get_font(10.5, 400), MUTED) + 26


def render_kvk_history_card(kingdom: int, stats: Mapping) -> bytes:
    """A kingdom's KvK record: castle and prep records, the streak and the latest seasons."""
    history = stats.get("history") or []
    with RENDER_LOCK:
        card = Card(HEADER_HEIGHT + TILES_HEIGHT + SEASONS_HEIGHT + TOTALS_HEIGHT)
        matches = len(history)
        card.header(0, f"Kingdom {kingdom} · KvK history", RED, count=f"{matches} match{'' if matches == 1 else 'es'}")
        _tile(
            card,
            PADDING,
            "Castle battles",
            _record(stats, "wins", "losses"),
            _rate(stats, "wins", "losses", "winRate"),
        )
        _tile(
            card,
            PADDING + 150,
            "Preparation",
            _record(stats, "prepWins", "prepLosses"),
            _rate(stats, "prepWins", "prepLosses", "prepWinRate"),
        )
        _tile(card, PADDING + 300, "Castle now", *_streak(stats))
        top = HEADER_HEIGHT + TILES_HEIGHT
        card.line(0, top, CARD_WIDTH, top)
        _seasons(card, top, history)
        top += SEASONS_HEIGHT
        card.line(0, top, CARD_WIDTH, top)
        _totals(card, top, stats)
        return card.png()


# --------------------------------------------------------------- comparison


@dataclass(frozen=True)
class Metric:
    """One row of the comparison: what is printed for each side and the share it won (None: not known)."""

    label: str
    text_a: str
    share_a: float | None
    text_b: str
    share_b: float | None


def _share(won: float | None, total: float | None) -> float | None:
    return min(1.0, won / total) if won is not None and total else None


def comparison_metrics(stats_a: Mapping, stats_b: Mapping) -> list[Metric]:
    """The four rows of the comparison."""

    def record(stats: Mapping, wins: str, losses: str) -> tuple[str, float | None]:
        won, lost = as_number(stats.get(wins)), as_number(stats.get(losses))
        return _record(stats, wins, losses), None if lost is None else _share(won, (won or 0) + lost)

    def part(stats: Mapping, count: str, whole: str) -> tuple[str, float | None]:
        return _of(stats, count, whole), _share(as_number(stats.get(count)), as_number(stats.get(whole)))

    return [
        Metric(label, *side(stats_a, first, second), *side(stats_b, first, second))
        for label, side, first, second in (
            ("Castle battles", record, "wins", "losses"),
            ("Preparation", record, "prepWins", "prepLosses"),
            ("Castles captured", part, "castleCaptures", "attacks"),
            ("Castles defended", part, "defensesHeld", "defenses"),
        )
    ]


def _metric_row(card: Card, top: float, row: Metric) -> None:
    known = row.share_a is not None and row.share_b is not None
    ink_a = MUTED if known and row.share_a < row.share_b else TEXT
    ink_b = MUTED if known and row.share_b < row.share_a else TEXT
    value_font = get_font(13, 700)
    card.text(PADDING, top + 11, row.text_a, value_font, ink_a, anchor="lm")
    card.text(CARD_WIDTH / 2, top + 11, row.label, get_font(11, 500), TEXT, anchor="mm")
    card.text(CARD_WIDTH - PADDING, top + 11, row.text_b, value_font, ink_b, anchor="rm")
    height = 6
    half = (CARD_WIDTH - 2 * PADDING - 10) / 2
    right_half = CARD_WIDTH / 2 + 5
    card.bar(PADDING, top + 22, half, height, TRACK)
    card.bar(right_half, top + 22, half, height, TRACK)
    if row.share_a:
        # Both bars grow from the middle.
        length = max(height, half * row.share_a)
        card.bar(PADDING + half - length, top + 22, length, height, SIDE_A)
    if row.share_b:
        card.bar(right_half, top + 22, half * row.share_b, height, SIDE_B)


def render_kvk_compare_card(
    kingdom_a: int,
    kingdom_b: int,
    stats_a: Mapping,
    stats_b: Mapping,
    head_to_head: Mapping | None = None,
) -> bytes:
    """Two kingdoms side by side: one row per metric, the better side in white.

    ``head_to_head`` is accepted but not drawn: the text beside the picture has it.
    """
    rows = comparison_metrics(stats_a, stats_b)
    with RENDER_LOCK:
        card = Card(HEADER_HEIGHT + NAMES_HEIGHT + len(rows) * METRIC_ROW_HEIGHT + 8)
        card.header(0, "KvK comparison", RED, note="all recorded seasons")
        name_font = get_font(15, 700)
        card.text(PADDING, HEADER_HEIGHT + 16, f"Kingdom {kingdom_a}", name_font, SIDE_A, anchor="lm")
        card.text(CARD_WIDTH - PADDING, HEADER_HEIGHT + 16, f"Kingdom {kingdom_b}", name_font, SIDE_B, anchor="rm")
        for index, row in enumerate(rows):
            _metric_row(card, HEADER_HEIGHT + NAMES_HEIGHT + index * METRIC_ROW_HEIGHT, row)
        return card.png()


__all__ = [
    "COMPARE_FILENAME",
    "HISTORY_FILENAME",
    "Metric",
    "comparison_metrics",
    "render_kvk_compare_card",
    "render_kvk_history_card",
]
