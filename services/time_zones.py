"""Time zones as people name them: by a city, in either language, or by an offset like "UTC+2".

What a server stores is always a name of the tz database (``canonical_time_zone`` in
``services.guild_configuration_service``). A city is the better choice, because its clock
follows summer time; an offset is for whoever has no city at hand and never does.
"""

from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

# What ``/settings`` offers, from west to east: a zone and the cities on its clock, in English
# and in Ukrainian, in the same order. One menu holds 25 entries.
MENU_ZONES: tuple[tuple[str, str, str], ...] = (
    ("Pacific/Honolulu", "Honolulu", "Гонолулу"),
    ("America/Los_Angeles", "Los Angeles, Vancouver", "Лос-Анджелес, Ванкувер"),
    ("America/Denver", "Denver, Edmonton", "Денвер, Едмонтон"),
    ("America/Mexico_City", "Mexico City, Guatemala", "Мехіко, Гватемала"),
    ("America/Chicago", "Chicago, Dallas", "Чикаго, Даллас"),
    ("America/New_York", "New York, Toronto", "Нью-Йорк, Торонто"),
    ("America/Bogota", "Bogota, Lima", "Богота, Ліма"),
    ("America/Sao_Paulo", "Sao Paulo, Buenos Aires", "Сан-Паулу, Буенос-Айрес"),
    ("UTC", "UTC, game time", "UTC, час гри"),
    ("Europe/London", "London, Dublin, Lisbon", "Лондон, Дублін, Лісабон"),
    ("Africa/Lagos", "Lagos, Algiers", "Лагос, Алжир"),
    ("Europe/Berlin", "Berlin, Warsaw, Paris, Madrid", "Берлін, Варшава, Париж, Мадрид"),
    ("Europe/Kyiv", "Kyiv, Athens, Bucharest", "Київ, Афіни, Бухарест"),
    ("Africa/Cairo", "Cairo", "Каїр"),
    ("Europe/Istanbul", "Istanbul, Riyadh, Baghdad", "Стамбул, Ер-Ріяд, Багдад"),
    ("Asia/Dubai", "Dubai, Baku, Tbilisi", "Дубай, Баку, Тбілісі"),
    ("Asia/Karachi", "Karachi, Tashkent, Almaty", "Карачі, Ташкент, Алмати"),
    ("Asia/Kolkata", "Delhi, Mumbai, Colombo", "Делі, Мумбаї, Коломбо"),
    ("Asia/Dhaka", "Dhaka", "Дакка"),
    ("Asia/Bangkok", "Bangkok, Jakarta, Hanoi", "Бангкок, Джакарта, Ханой"),
    ("Asia/Singapore", "Singapore, Manila, Hong Kong, Taipei", "Сінгапур, Маніла, Гонконг, Тайбей"),
    ("Asia/Tokyo", "Tokyo, Seoul", "Токіо, Сеул"),
    ("Australia/Sydney", "Sydney, Melbourne", "Сідней, Мельбурн"),
    ("Pacific/Auckland", "Auckland", "Окленд"),
)

_OFFSET = re.compile(r"(?:utc|gmt)?\s*([+-])\s*(\d{1,2})(?::?([0-5]\d))?", re.IGNORECASE)
_MINUSES = str.maketrans({"−": "-", "–": "-", "—": "-"})
# Offsets that are not whole hours, by a zone that keeps them all year (in minutes).
_PART_HOURS = {
    210: "Asia/Tehran",
    270: "Asia/Kabul",
    330: "Asia/Kolkata",
    345: "Asia/Kathmandu",
    390: "Asia/Yangon",
    570: "Australia/Darwin",
}
_FIXED = re.compile(r"Etc/GMT([+-])(\d{1,2})")


def zone_of_offset(text: str) -> str | None:
    """The zone of an offset as people write it: "UTC+2", "GMT+2" and "+2" are two hours ahead.

    The tz database counts the other way round: its ``Etc/GMT-2`` is ahead of UTC.
    """
    match = _OFFSET.fullmatch(text.translate(_MINUSES).strip())
    if match is None:
        return None
    sign, hours, minutes = match[1], int(match[2]), int(match[3] or 0)
    if minutes:
        return _PART_HOURS.get(hours * 60 + minutes) if sign == "+" else None
    if hours == 0:
        return "UTC"
    if hours > (14 if sign == "+" else 12):
        return None
    return f"Etc/GMT{'-' if sign == '+' else '+'}{hours}"


def _cities() -> dict[str, tuple[str, str]]:
    found = {}
    for zone, english, ukrainian in MENU_ZONES:
        for name, name_uk in zip(english.split(", "), ukrainian.split(", ")):
            found[name.casefold()] = found[name_uk.casefold()] = (name, zone)
    return found


_CITIES = _cities()


def menu_city(text: str) -> tuple[str, str] | None:
    """(English name, zone) of a city of the menu written in either language, or None."""
    return _CITIES.get(" ".join(text.split()).casefold())


def time_zone_label(name: str) -> str:
    """A stored zone for people: "Europe/Kyiv" as it is, ``Etc/GMT-2`` as "UTC+2"."""
    match = _FIXED.fullmatch(name)
    if match is None or match[2] == "0":
        return name
    return f"UTC{'+' if match[1] == '-' else '-'}{int(match[2])}"


def clock_in(name: str, now: datetime) -> str:
    """The time in a zone at ``now``, as "19:47"."""
    return f"{now.astimezone(ZoneInfo(name)):%H:%M}"
