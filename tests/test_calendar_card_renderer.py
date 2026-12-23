import io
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
def drawn(monkeypatch):
    """Every text put on a card."""
    texts = []
    text = card_drawing.Card.text

    def recording(self, x, y, value, *args, **kwargs):
        texts.append(value)
        return text(self, x, y, value, *args, **kwargs)

    monkeypatch.setattr(card_drawing.Card, "text", recording)
    return texts


def today_height(*sections, more=0):
    """The height of a card with these numbers of rows under its headings."""
    rows = sum(sections) * renderer.TODAY_ROW_HEIGHT
    points = len(sections) * renderer.HEADER_HEIGHT + rows + more * renderer.MORE_HEIGHT + renderer.CARD_BOTTOM
    return round(points * renderer.SCALE)


def test_today_lists_every_event_once_under_what_its_date_means(drawn):
    (card,) = (opened(card) for card in renderer.render_today_cards(build_digest(EVENTS[:-1], NOW), NOW))

    assert card.format == "PNG" and card.width == round(renderer.CARD_WIDTH * renderer.SCALE)
    assert card.height == today_height(1, 3, 1, 2)
    # The end is the last full day: the season that ends at the reset of Dec 15 runs through Dec 14.
    assert drawn == [
        "Ends today", "game time (UTC)", "at reset", "Officer Project",
        "Running until", "Fri 13", "Champion's Way", "new", "Sun 15, 12:00", "Alliance Brawl",
        "Dec 14", "Swordland Summit League",
        "Starts soon", "Fri 13", "Mystic Divination", "estimated",
        "Packs on sale until", "at reset", "Custom Selection", "Thu 12", "Master's Collection", "new",
    ]  # fmt: skip


def test_today_never_shows_the_time_that_is_left(drawn):
    """The post is drawn once in the morning and read all day."""
    digest = build_digest(EVENTS, NOW)
    morning = renderer.render_today_cards(digest, NOW)
    texts = list(drawn)
    evening = renderer.render_today_cards(digest, NOW + timedelta(hours=14))

    assert morning == evening and drawn == texts * 2


def test_an_event_that_starts_later_today_is_listed_as_coming(drawn):
    later = [
        event("castle-battle", "Castle Battle", "WAR", utc(11, 12), utc(11, 17)),
        event("festival", "Festival", "SPECIAL", utc(12), utc(14), estimated=True, day_precision=True),
        event("lucky-chip-pack", "Lucky Chip Pack", "PACK", utc(11, 18), utc(13)),
    ]

    renderer.render_today_cards(build_digest(later, NOW), NOW)

    assert drawn == [
        "Starts soon", "game time (UTC)", "today, 12:00", "Castle Battle",
        "Thu 12", "Festival", "estimated", "hour unknown",
        "Packs on sale until", "from 18:00", "Lucky Chip Pack",
    ]  # fmt: skip


def test_no_card_without_events():
    assert renderer.render_today_cards(build_digest([], NOW), NOW) == []


def test_a_long_day_goes_on_in_another_picture_under_the_same_heading(drawn):
    many = [event(f"event-{index}", f"Event {index}", "GROWTH", utc(9), utc(20)) for index in range(40)]

    first, second = (opened(card) for card in renderer.render_today_cards(build_digest(many, NOW), NOW))

    # Fourteen at most, then how many more there are.
    assert first.height == today_height(11) and second.height == today_height(3, more=1)
    assert max(first.height, second.height) <= round(renderer.MAX_CARD_HEIGHT * renderer.SCALE)
    assert drawn.count("Running until") == 2 and drawn[-1] == "and 26 more"


@pytest.mark.parametrize("counts", [(3, 8, 6, 6), (0, 14, 6, 6), (10, 4, 1, 1), (1, 1, 1, 1), (9, 0, 2, 6)])
def test_pictures_are_never_too_tall_and_lose_no_row(counts):
    row = (EVENTS[0], "at reset")
    sections = [renderer._Section(f"Section {index}", (row,) * count, count) for index, count in enumerate(counts) if count]

    pages = renderer._pages(sections)

    assert all(sum(part.height for part in page) <= renderer.MAX_CARD_HEIGHT - renderer.CARD_BOTTOM for page in pages)
    for section in sections:
        parts = [part for page in pages for part in page if part.title == section.title]
        assert sum(len(part.rows) for part in parts) == len(section.rows) and all(part.rows for part in parts)
        # How many are left out is said once, at the end.
        assert [part.hidden for part in parts] == [0] * (len(parts) - 1) + [section.hidden]


def test_a_title_keeps_its_place_before_the_words_after_it(drawn):
    long = event("x", "Alliance Championship Finals", "WAR", utc(12), utc(14), estimated=True, day_precision=True)

    renderer.render_today_cards(build_digest([long], NOW), NOW)

    assert drawn[2:] == ["Thu 12", "Alliance Championship Finals", "estimated"]


def test_week_is_a_timeline_for_events_and_one_for_packs(drawn):
    week = build_week(EVENTS, NOW)

    events_card, packs_card = (opened(card) for card in renderer.render_week_cards(week, NOW))

    # Officer Project runs twice this week but takes one row: six rows for seven events.
    header = renderer.HEADER_HEIGHT + renderer.TIMELINE_DAYS_HEIGHT
    rows = header + 6 * renderer.TIMELINE_ROW_HEIGHT + renderer.TIMELINE_LEGEND_HEIGHT + renderer.TIMELINE_BOTTOM
    assert events_card.height == round(rows * renderer.SCALE)
    # Every color on a card is named; the packs have only one.
    assert drawn.count("War") == drawn.count("Alliance") == drawn.count("Growth") == drawn.count("Deals") == 1
    assert "Other" not in drawn and drawn.count("estimated") == 1
    assert packs_card.height == round((header + 2 * renderer.TIMELINE_ROW_HEIGHT + renderer.TIMELINE_BOTTOM) * renderer.SCALE)
    assert renderer.AMBER in colors(packs_card)


def test_a_busy_week_is_cut_into_even_pictures(drawn):
    many = [event(f"event-{index}", f"Event {index:02}", "WAR", utc(9), utc(14)) for index in range(23)]

    cards = [opened(card) for card in renderer.render_week_cards(build_week(many, NOW), NOW)]

    assert len(cards) == 2 and max(card.height for card in cards) <= round(renderer.MAX_CARD_HEIGHT * renderer.SCALE)
    # Twenty rows at most; the second picture has the days again but not the title.
    assert drawn.count("This week") == 1 and drawn.count("Wed") == 2 and drawn[-1] == "and 3 more"
    shown = [text for text in drawn if text.startswith("Event ")]
    assert len(shown) == len(set(shown)) == renderer.MAX_TIMELINE_ROWS


def test_no_category_is_drawn_as_if_it_were_over():
    assert renderer.MUTED not in renderer.CATEGORY_COLORS.values()
    # Packs have a timeline of their own, so they may share a color.
    events_only = {category: color for category, color in renderer.CATEGORY_COLORS.items() if category != "PACK"}
    assert len(set(events_only.values())) == len(events_only) == len(renderer.CATEGORY_NAMES)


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


def test_span_notes_show_only_unusual_hours():
    def note(*args, now=NOW, **kwargs):
        return renderer._span_note(event("x", "X", "WAR", *args, **kwargs), now)

    assert note(utc(10), utc(12)) == ""
    assert note(utc(9), utc(15, 12)) == "until 12:00"
    assert note(utc(14, 12), utc(14, 17)) == "12:00–17:00"
    assert note(utc(14, 10), utc(15)) == "from 10:00"
    assert note(utc(14), utc(15), day_precision=True) == ""
    # A run of three days from 02:00 to 02:00 is not "02:00–02:00".
    assert note(utc(12, 2), utc(15, 2)) == "from 02:00"
    assert note(utc(12, 2), utc(15, 2), now=utc(13)) == "until 02:00"
