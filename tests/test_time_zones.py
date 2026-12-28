"""Time zones by a city or an offset: what the menu offers and what may be typed."""

from datetime import datetime, UTC

import pytest

from services.guild_configuration_service import canonical_time_zone
from services.time_zones import MENU_ZONES, clock_in, time_zone_label, zone_of_offset

SEASONS = (datetime(2026, 1, 5, 12, tzinfo=UTC), datetime(2026, 7, 5, 12, tzinfo=UTC))


def test_the_menu_leaves_room_for_a_zone_that_is_not_in_it():
    assert len(MENU_ZONES) <= 24 and len({zone for zone, _, _ in MENU_ZONES}) == len(MENU_ZONES)
    for zone, english, ukrainian in MENU_ZONES:
        assert canonical_time_zone(zone) == zone
        assert len(english.split(", ")) == len(ukrainian.split(", "))


@pytest.mark.parametrize(("zone", "english", "ukrainian"), MENU_ZONES, ids=[zone for zone, _, _ in MENU_ZONES])
def test_the_cities_of_one_line_share_its_clock_all_year_and_can_be_typed(zone, english, ukrainian):
    for city, city_uk in zip(english.split(", "), ukrainian.split(", ")):
        for typed in (city, city_uk):
            found = canonical_time_zone(typed)
            assert found is not None, typed
            assert [clock_in(found, moment) for moment in SEASONS] == [clock_in(zone, moment) for moment in SEASONS], typed


@pytest.mark.parametrize(
    ("typed", "clock"),
    [
        ("UTC+2", "14:00"), ("GMT+2", "14:00"), ("utc +2", "14:00"), ("+2", "14:00"), ("+02:00", "14:00"),
        ("UTC-5", "07:00"), ("UTC−5", "07:00"), ("GMT–5", "07:00"), ("UTC+0", "12:00"), ("+14", "02:00"),
        ("UTC+5:30", "17:30"), ("+0545", "17:45"),
    ],
)
def test_a_typed_offset_is_ahead_of_utc_when_it_has_a_plus(typed, clock):
    zone = zone_of_offset(typed)
    assert {clock_in(zone, moment) for moment in SEASONS} == {clock}
    assert clock_in(canonical_time_zone(typed), SEASONS[0]) == clock


@pytest.mark.parametrize("typed", ["2", "+15", "-13", "UTC", "+2:15", "-3:30", "UTC+", "Kyiv+2"])
def test_what_is_no_offset(typed):
    assert zone_of_offset(typed) is None


def test_a_stored_offset_reads_as_it_was_typed():
    assert [time_zone_label(name) for name in ("Etc/GMT-2", "Etc/GMT+11", "UTC", "Europe/Kyiv", "Etc/GMT+0")] == [
        "UTC+2", "UTC-11", "UTC", "Europe/Kyiv", "Etc/GMT+0",
    ]
