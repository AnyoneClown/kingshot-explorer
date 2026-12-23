"""PNG cards for the KvK commands: a kingdom's history and a two-kingdom comparison.

Both read the summaries built by ``KVKService`` (wins, losses, win rates, streak and
the normalized match history). Missing values are drawn as "–", never as zero. Neither
card has a heading: the embed title right above it names the kingdoms.

CPU-bound and synchronous: callers on the event loop go through ``asyncio.to_thread``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from collections.abc import Mapping, Sequence

from services.card_drawing import (
    AMBER,
    BACKGROUND,
    BLUE,
    CARD_WIDTH,
    FIGURE_SIZE,
    GOOD,
    INK,
    MUTED,
    NOTE_SIZE,
    PADDING,
    RED,
    RENDER_LOCK,
    ROW_SIZE,
    TEXT,
    TITLE_SIZE,
    Card,
    Color,
    as_number,
    get_font,
    mix,
)

HISTORY_FILENAME = "kvk-history.png"
COMPARE_FILENAME = "kvk-compare.png"

TILES_HEIGHT = 70
SEASONS_HEIGHT = 122
SIDES_HEIGHT = 52
MAX_SEASONS = 8

NAMES_HEIGHT = 36
RECORD_ROW_HEIGHT = 54
COUNT_ROW_HEIGHT = 32

# The two sides of a comparison.
SIDE_A: Color = BLUE
SIDE_B: Color = AMBER


def _count(value: Any) -> str:
    number = as_number(value)
    return "–" if number is None else f"{int(number)}"


def _record(stats: Mapping, wins: str, losses: str) -> str:
    """``7–4``; half a record says nothing, so it is one dash when either number is missing."""
    won, lost = as_number(stats.get(wins)), as_number(stats.get(losses))
    return "–" if won is None or lost is None else f"{int(won)}–{int(lost)}"


def _rate(stats: Mapping, wins: str, losses: str, rate: str) -> float | None:
    """A win rate in percent; None without a decided match, where 0% would say nothing."""
    decided = (as_number(stats.get(wins)) or 0) + (as_number(stats.get(losses)) or 0)
    return as_number(stats.get(rate)) if decided else None


def _tile(card: Card, left: float, label: str, value: str, detail: str, color: Color = TEXT) -> None:
    card.text(left, 20, label, get_font(NOTE_SIZE, 500), MUTED)
    card.text(left, 44, value, get_font(FIGURE_SIZE, 700), color)
    card.text(left, 60, detail, get_font(NOTE_SIZE, 400), MUTED)


def _record_tile(card: Card, left: float, label: str, stats: Mapping, wins: str, losses: str, rate: str) -> None:
    record, percent = _record(stats, wins, losses), _rate(stats, wins, losses, rate)
    detail = f"{percent:.0f}% won" if percent is not None else "not known" if record == "–" else "no results yet"
    _tile(card, left, label, record, detail)


def _streak(stats: Mapping) -> tuple[str, str, Color]:
    """The streak as the seasons below spell their results, with the words for it."""
    streak = str(stats.get("currentStreak") or "")
    if streak[:1] in {"W", "L"} and streak[1:].isdigit():
        won, count = streak[0] == "W", int(streak[1:])
        if count == 1:
            detail = "won the last one" if won else "lost the last one"
        else:
            detail = f"{count} {'wins' if won else 'losses'} in a row"
        return streak, detail, GOOD if won else RED
    return "–", "no results yet", MUTED


def _result(card: Card, x: float, middle: float, result: Any) -> None:
    """One result, told by its letter and its shape as well as its color: a filled W, an
    outlined L, a dot when it is unknown."""
    size = 22.0
    letter_font = get_font(14, 700)
    if result == "win":
        card.bar(x - size / 2, middle - size / 2, size, size, GOOD, radius=5)
        card.text(x, middle, "W", letter_font, INK, anchor="mm")
    elif result == "loss":
        card.frame(x - size / 2, middle - size / 2, size, size, RED, radius=5, thickness=1)
        card.text(x, middle, "L", letter_font, RED, anchor="mm")
    else:
        card.dot(x, middle, 2, MUTED)


def _seasons(card: Card, top: float, kingdom: int, history: Sequence[Mapping]) -> None:
    """The latest matches, oldest on the left: who it was against and both results.

    The heading names the kingdom, for a picture that was saved or opened on its own.
    """
    card.text(PADDING, top + 20, f"Matches of K{kingdom}", get_font(ROW_SIZE, 600), TEXT)
    if not history:
        card.text(PADDING, top + 46, "None on record yet", get_font(ROW_SIZE, 400), MUTED)
        return
    shown = list(reversed(history[:MAX_SEASONS]))
    small = get_font(NOTE_SIZE, 500)
    if len(history) > len(shown):
        card.text(CARD_WIDTH - PADDING, top + 20, f"last {len(shown)} of {len(history)}", small, MUTED, anchor="rs")
    season_row, castle_row, prep_row, opponent_row = top + 37, top + 57, top + 83, top + 104
    for label, middle in (("KvK", season_row), ("Castle", castle_row), ("Prep", prep_row), ("Against", opponent_row)):
        card.text(PADDING, middle, label, small, MUTED, anchor="lm")
    left = PADDING + 44
    cell = (CARD_WIDTH - PADDING - left) / MAX_SEASONS
    for index, match in enumerate(shown):
        center = left + (index + 0.5) * cell
        season, opponent = match.get("season_id"), match.get("opponent")
        card.text(center, season_row, f"#{season}" if season is not None else "–", small, MUTED, anchor="mm")
        _result(card, center, castle_row, match.get("castleResult"))
        _result(card, center, prep_row, match.get("prepResult"))
        card.text(center, opponent_row, f"K{opponent}" if opponent is not None else "–", small, TEXT, anchor="mm")


def _sides(card: Card, top: float, stats: Mapping) -> None:
    """What came of the castle battles as the attacker and as the defender."""
    number_font, word_font = get_font(ROW_SIZE, 700), get_font(ROW_SIZE, 400)
    for index, (label, battles, won, outcome) in enumerate(
        (("Attacking", "attacks", "castleCaptures", "castles taken"), ("Defending", "defenses", "defensesHeld", "castles held"))
    ):
        baseline = top + 21 + index * 19
        card.text(PADDING, baseline, label, word_font, MUTED)
        left = PADDING + 66
        fought = as_number(stats.get(battles))
        if not fought:
            card.text(left, baseline, "not known" if fought is None else "not yet", word_font, MUTED)
            continue
        left += card.text(left, baseline, f"{_count(stats.get(won))} of {_count(stats.get(battles))}", number_font, TEXT)
        card.text(left + 4, baseline, outcome, word_font, TEXT)


def render_kvk_history_card(kingdom: int, stats: Mapping) -> bytes:
    """A kingdom's KvK record: castle and prep records, the streak and the latest matches."""
    history = list(stats.get("history") or [])
    with RENDER_LOCK:
        card = Card(TILES_HEIGHT + SEASONS_HEIGHT + SIDES_HEIGHT)
        column = (CARD_WIDTH - PADDING * 2) / 3
        _record_tile(card, PADDING, "Castle", stats, "wins", "losses", "winRate")
        _record_tile(card, PADDING + column, "Preparation", stats, "prepWins", "prepLosses", "prepWinRate")
        _tile(card, PADDING + column * 2, "Castle streak", *_streak(stats))
        top = float(TILES_HEIGHT)
        card.line(0, top, CARD_WIDTH, top)
        _seasons(card, top, kingdom, history)
        top += SEASONS_HEIGHT
        card.line(0, top, CARD_WIDTH, top)
        _sides(card, top, stats)
        return card.png()


# --------------------------------------------------------------- comparison


@dataclass(frozen=True)
class Metric:
    """One row of the comparison: what each side has, and the numbers that decide who is ahead."""

    label: str
    texts: tuple[str, str]
    values: tuple[float | None, float | None]
    # A record of wins and losses: ``values`` are its win rates and get bars.
    is_record: bool = False

    @property
    def leader(self) -> int | None:
        """0 or 1, the side that is ahead; None when they are level or a number is missing."""
        a, b = self.values
        return None if a is None or b is None or a == b else int(b > a)


def comparison_metrics(stats_a: Mapping, stats_b: Mapping) -> list[Metric]:
    """The rows of the comparison: each record once, then the castles."""
    both = (stats_a, stats_b)

    def record(label: str, wins: str, losses: str, rate: str) -> Metric:
        a, b = ((_record(stats, wins, losses), _rate(stats, wins, losses, rate)) for stats in both)
        return Metric(label, (a[0], b[0]), (a[1], b[1]), is_record=True)

    def count(label: str, key: str) -> Metric:
        a, b = (stats.get(key) for stats in both)
        return Metric(label, (_count(a), _count(b)), (as_number(a), as_number(b)))

    return [
        record("Castle battles", "wins", "losses", "winRate"),
        record("Preparation", "prepWins", "prepLosses", "prepWinRate"),
        count("Castles taken", "castleCaptures"),
        count("Castles held", "defensesHeld"),
    ]


def _metric_row(card: Card, top: float, metric: Metric) -> None:
    """The label in the middle, each side's number at its own edge: the better one in its color."""
    middle = top + COUNT_ROW_HEIGHT / 2
    center = CARD_WIDTH / 2
    card.text(center, middle, metric.label, get_font(ROW_SIZE, 400), TEXT, anchor="mm")
    note_font = get_font(NOTE_SIZE, 400)
    for side, color in enumerate((SIDE_A, SIDE_B)):
        edge, anchor = (PADDING, "lm") if side == 0 else (CARD_WIDTH - PADDING, "rm")
        behind = metric.leader is not None and metric.leader != side
        level = metric.leader is None
        fill = MUTED if behind else TEXT if level else color
        card.text(edge, middle, metric.texts[side], get_font(17, 500 if behind else 700), fill, anchor=anchor)
        rate = metric.values[side]
        if not metric.is_record or rate is None:
            continue
        # Two bars from the middle outwards, so the longer one shows at a glance.
        bar_middle = top + COUNT_ROW_HEIGHT + 7
        card.text(edge, bar_middle, f"{rate:.0f}% won", note_font, MUTED, anchor=anchor)
        length = (center - PADDING - 58) * min(1.0, rate / 100)
        left = center - 3 - length if side == 0 else center + 3
        card.bar(left, bar_middle - 3, length, 6, mix(color, BACKGROUND, 0.45) if behind else color)


def render_kvk_compare_card(
    kingdom_a: int,
    kingdom_b: int,
    stats_a: Mapping,
    stats_b: Mapping,
) -> bytes:
    """Two kingdoms side by side: their records and castles, the better side in its color.

    How often the two met and who won is said in words above the card.
    """
    metrics = comparison_metrics(stats_a, stats_b)
    heights = [RECORD_ROW_HEIGHT if metric.is_record else COUNT_ROW_HEIGHT for metric in metrics]
    with RENDER_LOCK:
        card = Card(NAMES_HEIGHT + sum(heights))
        name_font = get_font(TITLE_SIZE, 700)
        card.text(PADDING, NAMES_HEIGHT / 2, f"Kingdom {kingdom_a}", name_font, SIDE_A, anchor="lm")
        card.text(CARD_WIDTH - PADDING, NAMES_HEIGHT / 2, f"Kingdom {kingdom_b}", name_font, SIDE_B, anchor="rm")
        top = float(NAMES_HEIGHT)
        for metric, row_height in zip(metrics, heights):
            card.line(0, top, CARD_WIDTH, top)
            _metric_row(card, top, metric)
            top += row_height
        return card.png()


__all__ = [
    "COMPARE_FILENAME",
    "HISTORY_FILENAME",
    "Metric",
    "comparison_metrics",
    "render_kvk_compare_card",
    "render_kvk_history_card",
]
