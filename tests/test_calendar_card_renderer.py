import io
import re
from datetime import datetime, timedelta, UTC

import pytest
from PIL import Image

from services import calendar_card_renderer as renderer
from services import card_drawing
from services.kingshot_calendar_service import CalendarEvent, build_digest, build_week


def utc(day, hour=0, minute=0, month=11):
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


NOW = utc(11, 8)


def event(key, title, category, start, end, **kwargs):
    return CalendarEvent(key=key, title=title, category=category, start=start, end=end, **kwargs)


EVENTS = [
    event("swordland-summit-league", "Swordland Summit League", "WAR", utc(30, month=10), utc(15, month=12), is_main=True),
    event("alliance-brawl", "Alliance Brawl", "ALLIANCE", utc(9), utc(15, 12)),
    event("officer-project", "Officer Project", "GROWTH", utc(10), utc(12)),
    event("champions-way", "Champion's Way", "GROWTH", utc(11), utc(14)),
    event("mystic-divination", "Mystic Divination", "DEALS", utc(13), utc(15), estimated=True),
    event("officer-project", "Officer Project", "GROWTH", utc(15), utc(17)),
    event("custom-selection", "Custom Selection", "PACK", utc(9), utc(12)),
    event("master-collection", "Master's Collection", "PACK", utc(11), utc(13)),
    event("castle-battle", "Castle Battle", "WAR", utc(14, 12), utc(14, 17), is_main=True),
]


def opened(png):
    image = Image.open(io.BytesIO(png))
    image.load()
    return image


def colors(image):
    return {color for _, color in image.convert("RGB").getcolors(maxcolors=1 << 24)}


@pytest.fixture
def texts(monkeypatch):
    """Every text the cards draw, in order."""
    drawn = []
    text = card_drawing.Card.text

    def recording(self, x, baseline, value, font, fill, **kwargs):
        drawn.append(value)
        return text(self, x, baseline, value, font, fill, **kwargs)

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    return drawn


@pytest.fixture
def decorated(monkeypatch):
    """Whether each card was made with the lights, in order."""
    made = []

    class Recording(card_drawing.Card):
        def __init__(self, height, *, decorated=True):
            made.append(decorated)
            super().__init__(height, decorated=decorated)

    monkeypatch.setattr(renderer, "_Card", Recording)
    return made


def test_today_is_two_cards_of_the_same_width():
    cards = renderer.render_today_cards(build_digest(EVENTS, NOW), NOW)

    running, more = (opened(card) for card in cards)
    width = round(renderer.CARD_WIDTH * renderer.SCALE)
    assert running.format == more.format == "PNG"
    assert running.width == more.width == width
    # Four running events: a header and two rows of the grid.
    assert running.height == round((renderer.HEADER_HEIGHT + 2 * renderer.CELL_HEIGHT + 4) * renderer.SCALE)
    # "Up next" (one event) and "Packs" (two): two headers and two compact rows.
    assert more.height == round((2 * renderer.HEADER_HEIGHT + 2 * renderer.COMPACT_CELL_HEIGHT) * renderer.SCALE)
    # Wider than tall, so Discord's embed box is filled by width.
    assert running.width > running.height and more.width > more.height
    # Progress bars use the category colors.
    assert {renderer.CATEGORY_COLORS["WAR"], renderer.CATEGORY_COLORS["ALLIANCE"], renderer.GOOD} <= colors(running)


def test_today_leaves_out_empty_cards():
    only_running = renderer.render_today_cards(build_digest(EVENTS[:2], NOW), NOW)
    only_packs = renderer.render_today_cards(build_digest(EVENTS[6:8], NOW), NOW)

    assert len(only_running) == 1 and len(only_packs) == 1
    assert renderer.render_today_cards(build_digest([], NOW), NOW) == []


def test_an_event_that_starts_later_today_is_listed_as_coming():
    later = [event("castle-battle", "Castle Battle", "WAR", utc(11, 12), utc(11, 17))]

    cards = renderer.render_today_cards(build_digest(later, NOW), NOW)

    # Not running yet: only the "Up next" card, one compact row.
    assert len(cards) == 1
    assert opened(cards[0]).height == round(
        (renderer.HEADER_HEIGHT + renderer.COMPACT_CELL_HEIGHT) * renderer.SCALE
    )


def test_long_lists_are_capped_with_a_note():
    many = [
        event(f"event-{index}", f"Event {index}", "GROWTH", utc(9), utc(20)) for index in range(40)
    ]

    (card,) = renderer.render_today_cards(build_digest(many, NOW), NOW)

    rows = renderer.MAX_RUNNING // renderer.COLUMNS
    assert opened(card).height == round(
        (renderer.HEADER_HEIGHT + rows * renderer.CELL_HEIGHT + renderer.MORE_NOTE_HEIGHT) * renderer.SCALE
    )


def test_week_is_a_timeline_for_events_and_one_for_packs():
    week = build_week(EVENTS, NOW)

    events_card, packs_card = (opened(card) for card in renderer.render_week_cards(week, NOW))

    # Officer Project runs twice this week but takes one row: six rows for seven events.
    header = renderer.HEADER_HEIGHT + renderer.TIMELINE_DAYS_HEIGHT
    legend = 14 + renderer.LEGEND_LINE_HEIGHT
    assert events_card.height == round((header + 6 * renderer.TIMELINE_ROW_HEIGHT + legend) * renderer.SCALE)
    # Every bar of the second card is a pack: nothing to explain.
    assert packs_card.height == round((header + 2 * renderer.TIMELINE_ROW_HEIGHT + 8) * renderer.SCALE)
    assert renderer.AMBER in colors(packs_card)
    assert renderer.AMBER not in colors(events_card)


def test_week_cards_for_an_empty_week():
    assert renderer.render_week_cards(build_week([], NOW), NOW) == []
    future = renderer.render_week_cards(build_week(EVENTS, NOW + timedelta(days=7)), NOW, title="Next week")
    assert len(future) == 1


def test_timeline_rows_group_repeats_of_an_event():
    rows = renderer._timeline_rows(EVENTS, utc(9))

    assert [len(row) for row in rows if row[0].key == "officer-project"] == [2]
    assert [row[0].key for row in rows][:2] == ["custom-selection", "alliance-brawl"]


def test_every_bundled_picture_can_be_read():
    files = sorted(renderer.EVENT_ICONS_DIR.glob("*.png"))

    assert len(files) >= 50
    for path in files:
        icon = renderer._bundled_icon(path.stem, 64)
        assert icon is not None and icon.mode == "RGBA" and max(icon.size) <= 64


def test_unknown_events_get_downloaded_artwork_or_a_lettered_tile():
    unknown = event("brand-new-festival", "Brand New Festival", "SPECIAL", utc(10), utc(14))
    red = Image.new("RGBA", (40, 40), (255, 0, 0, 255))
    buffer = io.BytesIO()
    red.save(buffer, format="PNG")

    assert renderer.missing_icon_keys([unknown, EVENTS[0], unknown]) == ["brand-new-festival"]
    downloaded = renderer._icon(unknown, 30, {"brand-new-festival": buffer.getvalue()})
    assert downloaded.getpixel((5, 5)) == (255, 0, 0, 255)
    tile = renderer._icon(unknown, 30, None)
    assert tile.size == (30, 30)
    # Unreadable downloads fall back to the tile instead of failing the card.
    assert renderer._icon(unknown, 30, {"brand-new-festival": b"not a png"}).size == (30, 30)
    assert renderer.render_today_cards(build_digest([unknown], NOW), NOW)


@pytest.mark.parametrize("key", ["../../main", "..", "", "a/b", "hero rally", "x.png"])
def test_event_keys_cannot_leave_the_artwork_folder(key):
    assert renderer._bundled_icon(key, 32) is None


def test_an_event_that_ends_at_the_reset_ends_on_the_day_before():
    assert renderer.last_day(EVENTS[2]) == utc(11).date()  # until 12 November, 00:00
    assert renderer.last_day(EVENTS[1]) == utc(15).date()  # until 15 November, 12:00
    assert renderer._end_label(EVENTS[2], NOW) == ("ends", "today", "at the reset")
    assert renderer._end_label(event("x", "X", "WAR", utc(9), utc(13)), NOW) == ("until", "Thu 12", "1 more day")
    assert renderer._end_label(EVENTS[3], NOW) == ("until", "Fri 13", "2 more days")
    assert renderer._end_label(EVENTS[0], NOW) == ("until", "Dec 14", "33 more days")


def test_an_hour_is_named_only_for_an_end_outside_the_reset():
    assert renderer._end_label(EVENTS[1], NOW) == ("until", "Sun 15", "12:00 UTC")
    assert renderer._end_label(event("x", "X", "WAR", utc(11), utc(11, 23)), NOW) == ("ends", "today", "23:00 UTC")
    # An hour that is not announced is not made up.
    open_hour = event("x", "X", "WAR", utc(9), utc(11, 23), day_precision=True)
    assert renderer._end_label(open_hour, NOW) == ("ends", "today", "")


def test_starts_are_as_short_as_they_can_be():
    def start(moment, **kwargs):
        return renderer._start_label(event("x", "X", "WAR", moment, moment + timedelta(days=1), **kwargs), NOW)

    assert start(utc(11, 12)) == "Today, 12:00"
    assert start(utc(13)) == "Fri 13"
    # A week or more away the weekday would mislead.
    assert start(utc(18)) == "Nov 18"
    assert start(utc(13), day_precision=True) == "Fri 13, time not announced"


def test_a_card_never_says_how_much_time_is_left(texts):
    # It is posted once and read for hours.
    renderer.render_today_cards(build_digest(EVENTS, NOW), NOW)

    assert {"at the reset", "12:00 UTC", "ends today", "Fri 13"} <= set(texts)
    assert not [text for text in texts if re.search(r"\d+[dhm]\b|\bleft\b|\bin \d", text)]


def test_the_hours_of_an_event_are_shown_when_they_are_unusual():
    def note(item):
        return renderer._span_note(item, utc(9), utc(16))

    assert note(EVENTS[2]) == ""
    assert note(EVENTS[1]) == "until 12:00"
    assert note(EVENTS[8]) == "12:00–17:00"
    assert note(event("x", "X", "WAR", utc(14, 10), utc(15))) == "from 10:00"
    assert note(event("x", "X", "WAR", utc(14), utc(15), day_precision=True)) == ""
    # Hours of an end outside the week would seem to belong to its edge.
    assert note(event("x", "X", "WAR", utc(3, 10), utc(12))) == ""
    assert note(event("x", "X", "WAR", utc(14), utc(20, 6))) == ""


def test_hours_never_lie_on_a_bar_or_on_other_hours():
    # A Bear Trap every second day: the hours of one run end before the next one starts.
    runs = [event("bear", "Bear Trap", "ALLIANCE", utc(day, 19), utc(day, 20)) for day in range(9, 16, 2)]
    placed = []

    class Recording(card_drawing.Card):
        def text(self, x, baseline, value, font, fill, **kwargs):
            width = super().text(x, baseline, value, font, fill, **kwargs)
            placed.append((x, x + width))
            return width

        def bar(self, x, y, width, height, fill, **kwargs):
            placed.append((x, x + width))
            super().bar(x, y, width, height, fill, **kwargs)

    def x_at(moment):
        return renderer.TIMELINE_LABEL_WIDTH + 258 * ((moment - utc(9)) / timedelta(days=7))

    renderer._timeline_bars(Recording(60), runs, 30, x_at, utc(9), utc(16), NOW)

    # The last run has no room for its hours and goes without.
    assert len(placed) == 4 + 3
    spans = sorted(placed)
    assert all(end < start for (_, end), (start, _) in zip(spans, spans[1:]))
    assert spans[-1][1] <= card_drawing.CARD_WIDTH - card_drawing.PADDING


def test_the_legend_names_what_is_on_the_card(texts):
    renderer.render_week_cards(build_week(EVENTS, NOW), NOW)
    assert [label for label in ("War", "Alliance", "Growth", "Deals", "estimated date") if label in texts] == [
        "War", "Alliance", "Growth", "Deals", "estimated date",
    ]  # fmt: skip
    assert "Other" not in texts
    texts.clear()

    renderer.render_week_cards(build_week(EVENTS[2:3], NOW), NOW)
    assert "Growth" in texts and not {"War", "Alliance", "Deals", "estimated date"} & set(texts)


def test_a_long_week_is_capped_and_says_how_much_is_left_out(texts):
    many = [event(f"event-{index}", f"Event {index}", "GROWTH", utc(9), utc(14)) for index in range(25)]

    renderer.render_week_cards(build_week(many, NOW), NOW)

    assert sum(text.startswith("Event ") for text in texts) == renderer.MAX_TIMELINE_ROWS
    assert "and 5 more" in texts


def test_only_the_first_picture_of_a_message_has_the_lights(decorated):
    renderer.render_today_cards(build_digest(EVENTS, NOW), NOW)
    renderer.render_week_cards(build_week(EVENTS, NOW), NOW)
    assert decorated == [True, False, True, False]
    decorated.clear()

    # A second picture that comes alone is the first.
    renderer.render_today_cards(build_digest(EVENTS[6:8], NOW), NOW)
    renderer.render_week_cards(build_week(EVENTS[6:8], NOW), NOW)
    assert decorated == [True, True]
