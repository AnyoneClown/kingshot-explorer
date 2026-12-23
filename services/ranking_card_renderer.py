"""PNG cards for ranked lists: a leaderboard, and two kingdoms' rankings side by side.

Used by ``/leaderboard`` (any ranking board) and the KvK prep dossier (top alliances,
top players by power and by kills). A leaderboard is names and numbers: on a page of it the
values are so close that a bar for each would look the same. The dossier does have bars, on
one scale for both columns, because there the question is which kingdom is ahead.

CPU-bound and synchronous: callers on the event loop go through ``asyncio.to_thread``.
"""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Sequence

from services.card_drawing import (
    AMBER,
    BLUE,
    CARD_WIDTH,
    HEADER_HEIGHT,
    MUTED,
    NOTE_SIZE,
    PADDING,
    PODIUM,
    RENDER_LOCK,
    ROW_SIZE,
    SCALE,
    TEXT,
    TITLE_SIZE,
    TRACK,
    Card,
    Color,
    compact_number,
    get_font,
    text_width,
)

LEADERBOARD_FILENAME = "leaderboard.png"
LEADERBOARD_ROW_HEIGHT = 25
LEADERBOARD_MARGIN = 5
LEADERBOARD_UNIT_HEIGHT = 16
# A page: with more rows the picture is taller than Discord on a computer shows unscaled.
MAX_LEADERBOARD_ROWS = 12

VERSUS_NAMES_HEIGHT = 24
VERSUS_ROW_HEIGHT = 23
VERSUS_BOTTOM = 5
MAX_VERSUS_ROWS = 5

SIDE_A: Color = BLUE
SIDE_B: Color = AMBER


@dataclass(frozen=True)
class RankedRow:
    """One line of a ranking. ``value`` is what a bar shows; ``text`` is what is printed."""

    name: str
    value: float | None = None
    text: str = ""
    rank: int | None = None
    tag: str = ""
    # Printed in place of a name no font can draw, such as ``ID 123456789``.
    stand_in: str = ""

    @property
    def shown_value(self) -> str:
        return self.text or compact_number(self.value)


# -------------------------------------------------------------- leaderboard


def render_leaderboard_card(title: str, rows: Sequence[RankedRow], *, note: str = "") -> bytes:
    """A page of a ranked list; the first three places have the podium colors on their number.

    ``title`` is not drawn, the embed has it. ``note`` is the unit of the values: it stands
    over them unless the title says it already (Personal Power, in power).
    """
    shown = list(rows[:MAX_LEADERBOARD_ROWS])
    unit = "" if note.lower() in title.lower() else note
    top = LEADERBOARD_MARGIN + (LEADERBOARD_UNIT_HEIGHT if unit else 0)
    right = CARD_WIDTH - PADDING
    with RENDER_LOCK:
        card = Card(top + len(shown) * LEADERBOARD_ROW_HEIGHT + LEADERBOARD_MARGIN)
        if unit:
            card.text(right, 14, unit, get_font(NOTE_SIZE, 400), MUTED, anchor="rs")
        name_font, value_font, rank_font = get_font(TITLE_SIZE, 500), get_font(TITLE_SIZE, 600), get_font(ROW_SIZE, 600)
        ranks = [row.rank if row.rank is not None else index + 1 for index, row in enumerate(shown)]
        # Ranks end where the widest of them does, so the digits of a page line up.
        rank_right = PADDING + max((text_width(str(rank), rank_font) for rank in ranks), default=0) / SCALE
        name_left = rank_right + 9
        for index, (rank, row) in enumerate(zip(ranks, shown)):
            middle = top + (index + 0.5) * LEADERBOARD_ROW_HEIGHT
            if index:
                card.line(name_left, middle - LEADERBOARD_ROW_HEIGHT / 2, right, middle - LEADERBOARD_ROW_HEIGHT / 2)
            card.text(rank_right, middle, str(rank), rank_font, PODIUM.get(rank, MUTED), anchor="rm")
            value_width = card.text(right, middle, row.shown_value, value_font, TEXT, anchor="rm")
            card.name(
                name_left,
                middle,
                row.name,
                name_font,
                right - value_width - 10 - name_left,
                tag=row.tag,
                stand_in=row.stand_in,
                anchor="lm",
            )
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
        return HEADER_HEIGHT + self.row_count * VERSUS_ROW_HEIGHT + VERSUS_BOTTOM


def _versus_column(
    card: Card,
    left: float,
    top: float,
    right: float,
    color: Color,
    rows: Sequence[RankedRow] | None,
    largest: float,
) -> None:
    """The top of one kingdom: names and values over bars, in order, so without a rank."""
    if not rows:
        message = "Could not be loaded" if rows is None else "No ranking"
        card.text(left, top + 11.5, message, get_font(NOTE_SIZE, 400), MUTED)
        return
    name_font, value_font = get_font(NOTE_SIZE, 500), get_font(NOTE_SIZE, 600)
    for index, row in enumerate(rows[:MAX_VERSUS_ROWS]):
        baseline = top + index * VERSUS_ROW_HEIGHT + 11.5
        value_width = card.text(right, baseline, row.shown_value, value_font, TEXT, anchor="rs")
        card.name(
            left, baseline, row.name, name_font, right - value_width - 8 - left, tag=row.tag, stand_in=row.stand_in
        )
        card.bar(left, baseline + 4, right - left, 3, TRACK)
        if row.value:
            card.bar(left, baseline + 4, (right - left) * min(1.0, row.value / largest), 3, color)


def render_versus_card(
    name_a: str,
    name_b: str,
    sections: Sequence[VersusSection],
    *,
    lights: bool = True,
) -> bytes:
    """Rankings of two kingdoms in two columns, one block per section.

    The kingdoms are named once, over the first section; in the others the colors of the
    bars and the places of the columns are the same. ``lights=False`` is for the second
    picture of a message.
    """
    half = CARD_WIDTH / 2
    # Left edge, right edge and color of each kingdom's column.
    columns = ((PADDING, half - 9, SIDE_A), (half + 9, CARD_WIDTH - PADDING, SIDE_B))
    with RENDER_LOCK:
        card = Card(sum(section.height for section in sections) + VERSUS_NAMES_HEIGHT, lights=lights)
        top = 0.0
        for index, section in enumerate(sections):
            if index:
                card.line(0, top, CARD_WIDTH, top)
            card.header(top, section.title, note=section.note)
            body_top = top + HEADER_HEIGHT
            if not index:
                for name, (left, _, color) in zip((name_a, name_b), columns):
                    card.text(left, body_top + 18, name, get_font(ROW_SIZE, 700), color)
                body_top += VERSUS_NAMES_HEIGHT
                top += VERSUS_NAMES_HEIGHT
            else:
                body_top += 2
            # One scale for both kingdoms: the bars compare across the columns.
            both = [*(section.rows_a or ()), *(section.rows_b or ())]
            largest = max((row.value or 0 for row in both), default=0) or 1
            for rows, (left, right, color) in zip((section.rows_a, section.rows_b), columns):
                _versus_column(card, left, body_top, right, color, rows, largest)
            top += section.height
        return card.png()
