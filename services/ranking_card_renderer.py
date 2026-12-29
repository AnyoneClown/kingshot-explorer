"""PNG cards for ranked lists: a leaderboard, and two kingdoms' rankings side by side.

Used by ``/leaderboard`` (any ranking board) and the KvK prep dossier (top alliances,
top players by power and by kills). A bar under each name is scaled to the largest value
on the card, so the two kingdoms of a dossier can be compared at a glance.

CPU-bound and synchronous: callers on the event loop go through ``asyncio.to_thread``.
"""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Sequence

from services.card_drawing import (
    AMBER,
    BADGE_TEXT_SIZE,
    BLUE,
    CARD_WIDTH,
    HEADER_HEIGHT,
    MUTED,
    NOTE_TEXT_SIZE,
    PADDING,
    PODIUM,
    RENDER_LOCK,
    TEXT,
    TRACK,
    Card,
    Paint,
    can_draw,
    compact_number,
    ellipsize,
    get_font,
    px,
    short_number,
)

LEADERBOARD_FILENAME = "leaderboard.png"
LEADERBOARD_ROW_HEIGHT = 24
MAX_LEADERBOARD_ROWS = 15

VERSUS_COLUMN_HEADER = 20
VERSUS_ROW_HEIGHT = 26
MAX_VERSUS_ROWS = 5

SIDE_A = BLUE
SIDE_B = AMBER


@dataclass(frozen=True)
class RankedRow:
    """One line of a ranking. ``value`` drives the bar; ``text`` is what is printed."""

    name: str
    value: float | None = None
    text: str = ""
    rank: int | None = None
    tag: str = ""

    @property
    def label(self) -> str:
        return f"[{self.tag}] {self.name}" if self.tag else self.name

    @property
    def shown_value(self) -> str:
        return self.text or compact_number(self.value)


UNSUPPORTED_NAME = "name in an unsupported script"


def _name(card: Card, x: float, y: float, row: RankedRow, font, max_width: float, *, anchor: str) -> None:
    """Draw a row's name, or say so when none of its characters can be drawn."""
    if can_draw(row.name, font):
        card.text(x, y, ellipsize(row.label, font, px(max_width)), font, TEXT, anchor=anchor)
    else:
        note = f"[{row.tag}] {UNSUPPORTED_NAME}" if row.tag else UNSUPPORTED_NAME
        card.text(x, y, ellipsize(note, font, px(max_width)), font, MUTED, anchor=anchor)


def _largest(rows: Sequence[RankedRow]) -> float:
    return max((row.value or 0 for row in rows), default=0) or 1


# -------------------------------------------------------------- leaderboard


def _column_value(row: RankedRow) -> str:
    """The value in a column of values: large numbers all have three figures, whatever their size."""
    shown = row.shown_value
    return short_number(row.value) if row.value is not None and shown == compact_number(row.value) else shown


def _places(ranks: Sequence[int], total: int) -> str:
    """``1–15 of 100``: which places are on the card."""
    first, last = ranks[0], ranks[-1]
    return f"{first} of {total}" if first == last else f"{first}–{last} of {total}"


def render_leaderboard_card(
    title: str,
    rows: Sequence[RankedRow],
    *,
    note: str = "",
    accent: Paint = BLUE,
    scale: float | None = None,
    count: int | None = None,
) -> bytes:
    """A ranked list with a bar under each name; the first three places get podium colors.

    A page of a longer ranking passes ``scale`` (the value of a full bar, so later
    pages keep the first page's scale) and ``count`` (how many places the ranking has).
    ``note`` (the unit) is accepted but not drawn: the title says what is ranked.
    """
    shown = list(rows[:MAX_LEADERBOARD_ROWS])
    largest = scale if scale and scale > 0 else _largest(shown)
    ranks = [index if row.rank is None else row.rank for index, row in enumerate(shown, start=1)]
    left, right = PADDING + 26, CARD_WIDTH - PADDING
    with RENDER_LOCK:
        card = Card(HEADER_HEIGHT + len(shown) * LEADERBOARD_ROW_HEIGHT + 8)
        card.header(0, title, accent, note=_places(ranks, len(rows) if count is None else count) if ranks else "")
        name_font, value_font, rank_font = get_font(12, 500), get_font(12, 700), get_font(10.5, 700)
        for index, (row, rank) in enumerate(zip(shown, ranks)):
            top = HEADER_HEIGHT + 4 + index * LEADERBOARD_ROW_HEIGHT
            middle = top + 10
            card.rank(PADDING, middle, rank, rank_font, height=15)
            value_width = card.text(right, middle, _column_value(row), value_font, TEXT, anchor="rm")
            _name(card, left, middle, row, name_font, right - value_width - 10 - left, anchor="lm")
            card.bar(left, top + 19.5, right - left, 2.4, TRACK)
            if row.value:
                share = min(1.0, row.value / largest)
                card.bar(left, top + 19.5, (right - left) * share, 2.4, PODIUM.get(rank, accent))
        return card.png()


# ------------------------------------------------------------------- versus


@dataclass(frozen=True)
class VersusSection:
    """One ranking for both kingdoms. A side is None when its data is unavailable."""

    title: str
    note: str = ""
    rows_a: Sequence[RankedRow] | None = None
    rows_b: Sequence[RankedRow] | None = None

    @property
    def row_count(self) -> int:
        return max(1, min(MAX_VERSUS_ROWS, max(len(self.rows_a or ()), len(self.rows_b or ()))))

    @property
    def height(self) -> float:
        return HEADER_HEIGHT + VERSUS_COLUMN_HEADER + self.row_count * VERSUS_ROW_HEIGHT + 6


def _versus_column(
    card: Card,
    left: float,
    top: float,
    width: float,
    title: str,
    color: Paint,
    rows: Sequence[RankedRow] | None,
    largest: float,
) -> None:
    card.text(left + PADDING, top + 14, title, get_font(10, 700), color)
    rows_top = top + VERSUS_COLUMN_HEADER
    if not rows:
        message = "Unavailable" if rows is None else "No ranking returned"
        card.text(left + PADDING, rows_top + 15, message, get_font(NOTE_TEXT_SIZE, 400), MUTED)
        return
    name_font, value_font, rank_font = get_font(10, 500), get_font(10, 600), get_font(BADGE_TEXT_SIZE, 600)
    inner_right = left + width - PADDING
    for index, row in enumerate(list(rows)[:MAX_VERSUS_ROWS]):
        row_top = rows_top + index * VERSUS_ROW_HEIGHT
        value = row.shown_value
        value_width = value_font.getlength(value) / px(1)
        card.text(left + PADDING, row_top + 13, str(row.rank if row.rank is not None else index + 1), rank_font, MUTED)
        name_left = left + PADDING + 14
        _name(card, name_left, row_top + 13, row, name_font, inner_right - value_width - 8 - name_left, anchor="ls")
        card.text(inner_right, row_top + 13, value, value_font, TEXT, anchor="rs")
        bar_width = inner_right - (left + PADDING)
        card.bar(left + PADDING, row_top + 18, bar_width, 3, TRACK)
        if row.value:
            card.bar(left + PADDING, row_top + 18, bar_width * min(1.0, row.value / largest), 3, color)


def render_versus_card(
    name_a: str,
    name_b: str,
    sections: Sequence[VersusSection],
    *,
    first: bool = True,
) -> bytes:
    """Rankings of two kingdoms in two columns, one block per section. ``first``: whether it is
    the first picture of its message; the season's decorations hang only on that one."""
    with RENDER_LOCK:
        card = Card(sum(section.height for section in sections), decorated=first)
        top = 0.0
        half = CARD_WIDTH / 2
        for index, section in enumerate(sections):
            if index:
                card.line(0, top, CARD_WIDTH, top)
            card.header(top, section.title, MUTED, note=section.note)
            body_top = top + HEADER_HEIGHT
            # One scale for both kingdoms: the bars compare across the columns.
            largest = _largest([*(section.rows_a or ()), *(section.rows_b or ())])
            _versus_column(card, 0, body_top, half, name_a, SIDE_A, section.rows_a, largest)
            _versus_column(card, half, body_top, half, name_b, SIDE_B, section.rows_b, largest)
            card.line(half, body_top, half, top + section.height)
            top += section.height
        return card.png()
