import asyncio
from datetime import date, datetime, UTC
from itertools import count
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import discord.ext.commands
import pytest

from handlers.calendar_handler import (
    TAB_NEXT,
    TAB_TODAY,
    TAB_WEEK,
    CalendarHandler,
    CalendarTabButton,
    CalendarView,
    _join_lines,
    build_calendar_embed,
    build_digest_view,
    build_today_embed,
    build_week_embed,
    calendar_error_embed,
    calendar_error_message,
    describe_cards,
    render_calendar_cards,
)
from handlers.permissions import AccessPolicy
from handlers.ui import EmbedColors
from services.kingshot_calendar_service import (
    CATEGORY_ALLIANCE,
    CATEGORY_DEALS,
    CATEGORY_GROWTH,
    CATEGORY_PACK,
    CATEGORY_SPECIAL,
    CATEGORY_WAR,
    CalendarEvent,
    CalendarStatus,
    CalendarUnavailableError,
    KingdomCalendar,
    KingdomNotTrackedError,
)
from services.transfer_service import NextTransfer

GUILD_ID = 999
CHANNEL_ID = 555
KINGDOM = 795


def utc(day, hour=0, minute=0, month=11):
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


NOW = utc(11, 8)


def event(title, category, start, end, **kwargs):
    return CalendarEvent(key=title.lower(), title=title, category=category, start=start, end=end, **kwargs)


def make_calendar(events=None, *, kvk="default", transfer="default", includes_next_week=True):
    if events is None:
        events = [
            event("Swordland Summit League", CATEGORY_WAR, utc(30, month=10), utc(15, month=12), is_main=True),
            event("Alliance Brawl", CATEGORY_ALLIANCE, utc(9), utc(15, 12)),
            event("Hero Rally", CATEGORY_DEALS, utc(9), utc(23)),
            event("Custom Selection", CATEGORY_PACK, utc(9), utc(12)),
            event("Enhance Gear", CATEGORY_PACK, utc(9), utc(16)),
            event("Sanctuary Battle", CATEGORY_WAR, utc(10), utc(14), is_main=True),
            event("Officer Project", CATEGORY_GROWTH, utc(10), utc(12)),
            event("Champion's Way", CATEGORY_GROWTH, utc(11), utc(14)),
            event("Master's Collection", CATEGORY_PACK, utc(11), utc(13)),
            event("Mystic Divination", CATEGORY_DEALS, utc(13), utc(15), estimated=True),
            event("Golden Glaives", CATEGORY_GROWTH, utc(16), utc(18)),
            event("Eternity's Reach", CATEGORY_SPECIAL, utc(17), utc(18)),
            event("Castle Battle", CATEGORY_WAR, utc(21, 12), utc(21, 17), is_main=True),
        ]
    if kvk == "default":
        kvk = CalendarStatus(kind="kvk", phase="countdown", phase_name="Next KvK", number=21, icon="⚔️", target=utc(30))
    if transfer == "default":
        transfer = CalendarStatus(
            kind="transfer", phase="invitational", phase_name="Invitational", number=9, icon="✉️", target=utc(13)
        )
    return KingdomCalendar(
        kingdom=KINGDOM,
        fetched_at=NOW,
        current_week=1,
        events=tuple(events),
        kvk=kvk,
        transfer=transfer,
        includes_next_week=includes_next_week,
    )


def fields(embed):
    return {field.name: field.value for field in embed.fields}


def stamp(moment, style="R"):
    return f"<t:{int(moment.timestamp())}:{style}>"


class FakeCalendarService:
    def __init__(self, calendar=None, error=None):
        self.calendar = calendar or make_calendar()
        self.error = error
        self.calls = []

    async def get_calendar(self, kingdom):
        self.calls.append(kingdom)
        if self.error is not None:
            raise self.error
        return self.calendar


class FakeGuildConfig:
    def __init__(self, *rows):
        self.rows = {row.guild_id: row for row in rows}
        self.updates = []
        self.fail_updates = False
        self.invalidated = []

    def invalidate(self, guild_id=None):
        self.invalidated.append(guild_id)

    async def get_settings(self, guild_id):
        return self.rows.get(guild_id) or SimpleNamespace(guild_id=guild_id)

    async def list_all(self):
        return list(self.rows.values())

    async def update_for_guild(self, guild_id, **changes):
        if self.fail_updates:
            raise RuntimeError("database is down")
        self.updates.append((guild_id, changes))
        row = self.rows.setdefault(guild_id, SimpleNamespace(guild_id=guild_id))
        for name, value in changes.items():
            setattr(row, name, value)
        return row

    async def record_calendar_post(self, guild_id, *, post, replaces, day, kingdom):
        """As with one process alone (the orders of two: tests/test_calendar_post_orders.py)."""
        await self.update_for_guild(
            guild_id,
            calendar_last_posted_on=day,
            calendar_post_channel_id=post.channel_id,
            calendar_post_message_id=post.message_id,
        )
        return post


def settings(guild_id=GUILD_ID, channel_id=CHANNEL_ID, kingdom=KINGDOM, posted_on=None, post=None, languages=None):
    """A server's settings; ``post``: the channel and the message of its last calendar post."""
    post_channel_id, post_message_id = post or (None, None)
    return SimpleNamespace(
        guild_id=guild_id,
        calendar_channel_id=channel_id,
        kingdom_id=kingdom,
        calendar_last_posted_on=posted_on,
        calendar_post_channel_id=post_channel_id,
        calendar_post_message_id=post_message_id,
        translation_languages=languages,
    )


class Posts:
    """The messages of every channel: what is deleted through ``bot.get_partial_messageable``."""

    def __init__(self):
        self.ids = count(1001)
        self.deleted = []
        self.error = None

    async def send(self, **_):
        return SimpleNamespace(id=next(self.ids))

    def channel(self, channel_id, **_):
        async def delete(message_id):
            self.deleted.append((channel_id, message_id))
            if self.error is not None:
                raise self.error

        return SimpleNamespace(
            get_partial_message=lambda message_id: SimpleNamespace(delete=lambda: delete(message_id))
        )


class FakeTransfers:
    """``TransferService``: always knows the kingdom's group in the next transfer."""

    def __init__(self, found):
        self.found = found
        self.asked = []

    async def beside(self, kingdom, status, *, places=True, wait=None):
        assert places is False  # the kingdom's place is on the site
        self.asked.append((kingdom, status))
        return self.found


def make_handler(*rows, service=None, now=NOW, guild_ids=(GUILD_ID,), channel_guild_id=GUILD_ID, transfers=None):
    posts = Posts()
    channel = SimpleNamespace(
        id=CHANNEL_ID, guild=SimpleNamespace(id=channel_guild_id), send=AsyncMock(side_effect=posts.send), posts=posts
    )
    bot = SimpleNamespace(
        guilds=[SimpleNamespace(id=guild_id) for guild_id in guild_ids],
        get_channel=MagicMock(return_value=channel),
        fetch_channel=AsyncMock(return_value=channel),
        get_partial_messageable=posts.channel,
    )
    config = FakeGuildConfig(*rows)
    handler = CalendarHandler(
        service or FakeCalendarService(),
        bot,
        guild_configuration_service=config,
        now_provider=lambda: now,
        transfer_service=transfers,
    )
    return handler, config, channel


def make_interaction(user_id=1, guild_id=GUILD_ID, locale=None):
    message = SimpleNamespace(id=42, edit=AsyncMock())
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id, guild_permissions=SimpleNamespace(administrator=False, manage_guild=False)),
        guild_id=guild_id,
        locale=locale,
        guild=SimpleNamespace(id=guild_id) if guild_id else None,
        channel=SimpleNamespace(id=CHANNEL_ID),
        response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock(), is_done=lambda: True),
        followup=SimpleNamespace(send=AsyncMock(return_value=message)),
        edit_original_response=AsyncMock(),
        delete_original_response=AsyncMock(),
    )


# ------------------------------------------------------------------ embeds


def image_names(embeds):
    return [embed.image.url for embed in embeds]


def test_today_embed_shows_what_starts_ends_runs_and_comes_next():
    embed = build_today_embed(make_calendar(), NOW)
    sections = fields(embed)

    assert embed.title == "Kingdom 795, Wednesday, Nov 11"
    assert embed.url is None
    assert embed.description == (
        f"KvK #21 starts {stamp(utc(30))}. Transfer #9: By invitation, ends {stamp(utc(13))}."
    )
    assert sections["Starts today"] == f"Champion's Way, ends {stamp(utc(14))}"
    assert sections["Last day"] == f"Officer Project, ends {stamp(utc(12))}"
    assert sections["Running"].splitlines() == [
        f"**Sanctuary Battle**, ends {stamp(utc(14))}",
        f"Alliance Brawl, ends {stamp(utc(15, 12))}",
        f"Hero Rally, ends {stamp(utc(23))}",
        f"**Swordland Summit League**, ends {stamp(utc(15, month=12))}",
    ]
    assert sections["Coming up"] == "**Fri, Nov 13:** Mystic Divination *(estimated)*"
    assert sections["Packs"].splitlines() == [
        "**New today:** Master's Collection",
        "**Last day:** Custom Selection",
        "**Also on sale:** Enhance Gear",
    ]
    # Every time is a Discord time and every estimate says so itself: nothing to explain.
    assert embed.footer.text is None and embed.timestamp is None
    assert embed.color == EmbedColors.NEUTRAL


def test_the_text_of_today_is_ukrainian_for_a_ukrainian_reader():
    embed = build_today_embed(make_calendar(), NOW, locale="uk")
    sections = fields(embed)

    assert embed.title == "Королівство 795, середа, 11 листопада"
    assert embed.description == (
        f"KvK #21 почнеться {stamp(utc(30))}. Переселення #9: за запрошенням, закінчиться {stamp(utc(13))}."
    )
    assert list(sections) == ["Починаються сьогодні", "Останній день", "Тривають", "Далі", "Набори"]
    assert sections["Останній день"] == f"Officer Project, закінчиться {stamp(utc(12))}"
    assert sections["Далі"] == "**Пт, 13 листопада:** Mystic Divination *(орієнтовно)*"
    assert sections["Набори"].splitlines()[0] == "**Нові сьогодні:** Master's Collection"


def lead(*events, now=NOW, locale=None, **kwargs):
    """The text above the pictures."""
    calendar = make_calendar(list(events), **{"kvk": None, "transfer": None, **kwargs})
    return build_today_embed(calendar, now, locale=locale, pictures=True).description


def test_above_the_pictures_stands_what_starts_and_ends_today_at_an_hour_of_its_own():
    fishing = event("Fishing Tournament", CATEGORY_GROWTH, utc(11, 12), utc(13))
    officer = event("Officer Project", CATEGORY_GROWTH, utc(10), utc(11, 20))
    roulette = event("Hero Roulette", CATEGORY_DEALS, utc(9), utc(11, 19))
    castle = event("Castle Battle", CATEGORY_WAR, utc(11, 12), utc(11, 17), is_main=True, estimated=True)
    at = [stamp(utc(11, hour), "t") for hour in (12, 17, 19, 20)]

    assert lead(officer, fishing) == f"**Fishing Tournament** starts at {at[0]}, **Officer Project** ends at {at[3]}."
    # The verb is said once, whatever the order of the calendar.
    assert lead(officer, roulette) == f"**Hero Roulette** ends at {at[2]}, **Officer Project** at {at[3]}."
    assert lead(officer, castle, roulette) == (
        f"**Castle Battle** (estimated) runs from {at[0]} to {at[1]}, "
        f"**Hero Roulette** ends at {at[2]}, **Officer Project** at {at[3]}."
    )
    assert lead(officer, fishing, locale="uk") == (
        f"**Fishing Tournament** почнеться о {at[0]}, **Officer Project** закінчиться о {at[3]}."
    )
    assert lead(roulette, castle, officer, locale="uk") == (
        f"**Castle Battle** (орієнтовно) з {at[0]} до {at[1]}, "
        f"**Hero Roulette** закінчиться о {at[2]}, **Officer Project** о {at[3]}."
    )


def test_nothing_is_said_of_what_the_picture_shows_as_well():
    quiet = (
        event("Hero Rally", CATEGORY_DEALS, utc(9), utc(12)),  # ends at the reset
        event("Champion's Way", CATEGORY_GROWTH, utc(11), utc(14)),  # has started
        event("Early Bird", CATEGORY_GROWTH, utc(11, 6), utc(14, 6)),  # has started, ends another day
        event("Dawn Raid", CATEGORY_WAR, utc(11, 2), utc(11, 7)),  # is over
        event("Castle Battle", CATEGORY_WAR, utc(12, 12), utc(12, 17)),  # tomorrow
        event("Trade Fair", CATEGORY_GROWTH, utc(11, 12), utc(11, 18), day_precision=True),  # hour unknown
        event("Custom Selection", CATEGORY_PACK, utc(9), utc(11, 20)),
    )

    assert lead(*quiet) is None
    kvk = CalendarStatus(kind="kvk", phase="countdown", phase_name="Next KvK", number=21, target=utc(30))
    # Nothing today: the line is left out, not said to be empty.
    assert lead(*quiet, kvk=kvk) == f"KvK #21 starts {stamp(utc(30))}."


def test_a_crowded_day_names_the_first_events_and_counts_the_rest():
    many = [event(f"Event {hour}", CATEGORY_WAR, utc(10), utc(11, hour)) for hour in range(9, 24)]

    text = lead(*many)

    assert text.count("**") == 12 and text.endswith(" and 9 more.")
    assert lead(*many, locale="uk").endswith(" і ще 9.")


def test_today_embed_highlights_a_main_event_that_starts_later_today():
    embed = build_today_embed(make_calendar(), utc(21, 8))

    assert embed.color == EmbedColors.HIGHLIGHT
    assert fields(embed)["Starts today"] == (
        f"**Castle Battle** at {stamp(utc(21, 12), 't')} ({stamp(utc(21, 12))})"
    )
    assert build_calendar_embed(make_calendar(), TAB_WEEK, utc(21, 8), daily=True).color == EmbedColors.HIGHLIGHT


def test_the_footer_explains_an_estimated_date_only_where_a_picture_has_one():
    calendar = make_calendar()  # Mystic Divination, 13 to 15 November, is an estimate

    def footer(tab, now, locale=None, daily=False):
        return build_calendar_embed(calendar, tab, now, locale=locale, daily=daily, pictures=True).footer.text

    assert footer(TAB_TODAY, NOW) == "EST. dates are estimated, not confirmed."
    assert footer(TAB_WEEK, NOW) == "The hatched dates are estimated, not confirmed."
    assert footer(TAB_WEEK, NOW, daily=True) == "The hatched dates are estimated, not confirmed."
    assert footer(TAB_TODAY, NOW, "uk") == "Дати з позначкою EST. орієнтовні, їх ще не підтверджено."
    assert footer(TAB_WEEK, NOW, "uk") == "Заштриховані дати орієнтовні, їх ще не підтверджено."
    assert footer(TAB_NEXT, NOW) is None
    # Its bar is not hatched any more once it is over.
    assert footer(TAB_WEEK, utc(15, 8)) is None


def test_today_embed_explains_an_empty_calendar():
    empty = build_today_embed(make_calendar([], kvk=None, transfer=None), NOW)

    assert empty.description == "Nothing is scheduled for this kingdom right now."
    assert not empty.fields


def test_status_sentences_follow_the_phase():
    def describe(kind="kvk", locale=None, **kwargs):
        running = event("Hero Rally", CATEGORY_DEALS, utc(9), utc(23))
        return lead(running, kvk=CalendarStatus(kind=kind, number=21, **kwargs), locale=locale)

    battle = {"phase": "preparation", "phase_name": "KvK prep", "icon": "🛡️", "target": utc(14, 10)}
    assert describe(**battle) == f"KvK #21: Preparation, battle {stamp(utc(14, 10))}."
    assert describe(**battle, locale="uk") == f"KvK #21: підготовка, битва {stamp(utc(14, 10))}."
    assert describe(phase="battle", phase_name="KvK battle", target=utc(14, 22)) == (
        f"KvK #21: Battle, ends {stamp(utc(14, 22))}."
    )
    assert describe(phase="battle", phase_name="KvK battle") == "KvK #21: Battle."
    assert describe(phase="countdown", phase_name="Next KvK") == "KvK #21 has not started yet."
    assert describe(phase="countdown", phase_name="Next KvK", locale="uk") == "KvK #21 ще попереду."
    assert describe(kind="transfer", phase="open", phase_name="Open", target=utc(14), locale="uk") == (
        f"Переселення #21: вільне переселення, закінчиться {stamp(utc(14))}."
    )
    # A phase the bot has no words for keeps the name it has there.
    assert describe(phase="truce", phase_name="Long *Truce*") == "KvK #21: Long \\*Truce\\*."


def transfer_line(locale=None, **facts):
    """The line about the next transfer, with its group."""
    transfer = NextTransfer(**{"first_kingdom": 759, "last_kingdom": 927, **facts})
    kvk, line = build_today_embed(make_calendar(), NOW, transfer=transfer, locale=locale).description.splitlines()
    assert kvk.startswith("KvK #21")
    return line


def test_the_next_transfer_names_its_kingdoms_and_the_limit_in_one_sentence():
    starts = f"Transfer #9: By invitation, ends {stamp(utc(13))}. "
    limit = {"power_limit": 585_000_000}

    # The kingdom's place and its chance to lead are on the site.
    assert transfer_line(**limit, place=84, places=169, leading_chance=0.95) == (
        f"{starts}Kingdoms 759 to 927, up to 585M power."
    )
    assert transfer_line("uk", **limit) == (
        f"Переселення #9: за запрошенням, закінчиться {stamp(utc(13))}. Королівства 759–927, сила до 585M."
    )
    # What the source worked out itself is marked: nobody should spend passes on it.
    assert transfer_line(**limit, power_limit_expected=True) == (
        f"{starts}Kingdoms 759 to 927, up to 585M power (expected)."
    )
    assert transfer_line(kingdoms_expected=True, power_limit=97_500_000) == (
        f"{starts}Kingdoms 759 to 927 (expected), up to 97.5M power."
    )
    assert transfer_line("uk", kingdoms_expected=True).endswith("Королівства 759–927 (орієнтовно).")
    # The newest group is open-ended and has no limit.
    assert transfer_line(last_kingdom=None) == f"{starts}Kingdoms from 759 on."
    assert transfer_line("uk", last_kingdom=None).endswith("Королівства від 759.")


def test_week_embed_is_a_day_by_day_agenda():
    embed = build_week_embed(make_calendar(), utc(9), NOW)
    sections = fields(embed)

    assert embed.title == "Kingdom 795, Nov 9–15"
    # Only the week itself: the KvK and the transfer are under Today.
    assert embed.description == "**Running from earlier**\n**Swordland Summit League**, until Dec 14"
    assert list(sections) == ["Mon, Nov 9", "Tue, Nov 10", "Wed, Nov 11 (today)", "Fri, Nov 13"]
    assert sections["Mon, Nov 9"].splitlines() == [
        "Alliance Brawl, until Sun 15, 12:00 UTC",
        "Hero Rally, until Nov 22",
        "Packs: Custom Selection, Enhance Gear",
    ]
    assert sections["Tue, Nov 10"].splitlines() == [
        "**Sanctuary Battle**, until Fri 13",
        "Officer Project, until Wed 11",
    ]
    assert sections["Wed, Nov 11 (today)"].splitlines() == ["Champion's Way, until Fri 13", "Packs: Master's Collection"]
    assert sections["Fri, Nov 13"] == "Mystic Divination *(estimated)*, until Sat 14"
    assert embed.footer.text == "Game days (UTC). Events start at 00:00 unless a time is shown."


def test_the_week_agenda_is_ukrainian_for_a_ukrainian_reader():
    events = [
        event("Swordland Summit League", CATEGORY_WAR, utc(30, month=10), utc(15, month=12), is_main=True),
        event("Enhance Gear", CATEGORY_PACK, utc(5), utc(12)),
        event("Alliance Brawl", CATEGORY_ALLIANCE, utc(11, 6), utc(15, 12)),
        event("Eternity's Reach", CATEGORY_SPECIAL, utc(12), utc(13)),
        event("Trade Fair", CATEGORY_GROWTH, utc(13), utc(14), day_precision=True),
    ]
    embed = build_week_embed(make_calendar(events), utc(9), NOW, locale="uk")

    assert embed.title == "Королівство 795, 9–15 листопада"
    assert embed.description == (
        "**Почалися раніше**\n**Swordland Summit League**, до 14 грудня\nНабори: Enhance Gear"
    )
    assert fields(embed) == {
        "Ср, 11 листопада (сьогодні)": "Alliance Brawl, з 06:00 UTC до нд 15, 12:00 UTC",
        "Чт, 12 листопада": "Eternity's Reach, 1 день",
        "Пт, 13 листопада": "Trade Fair, година невідома",
    }
    assert embed.footer.text == "Ігрові дні за UTC. Події починаються о 00:00, якщо не вказано іншого часу."


def test_a_week_across_two_months_names_both():
    def title(locale):
        return build_week_embed(make_calendar(), utc(28, month=12), NOW, locale=locale).title

    assert title(None) == "Kingdom 795, Dec 28 – Jan 3"
    assert title("uk") == "Королівство 795, 28 грудня – 3 січня"


def test_week_embed_strikes_what_is_over_and_shows_short_events_with_times():
    this_week = build_week_embed(make_calendar(), utc(9), utc(12, 8))
    next_week = build_calendar_embed(make_calendar(), TAB_NEXT, NOW)
    sections = fields(next_week)

    assert "~~Officer Project~~, until Wed 11" in fields(this_week)["Tue, Nov 10"]
    assert next_week.title == "Kingdom 795, Nov 16–22"
    assert "Hero Rally, until Sun 22" in next_week.description
    assert sections["Tue, Nov 17"] == "Eternity's Reach, 1 day"
    assert sections["Sat, Nov 21"] == "**Castle Battle**, 12:00–17:00 UTC"
    assert not any("today" in name for name in sections)


def test_week_embed_hides_carried_over_events_that_already_ended():
    calendar = make_calendar([event("Cesares Fury", CATEGORY_ALLIANCE, utc(7), utc(10))])

    embed = build_week_embed(calendar, utc(9), NOW)

    assert embed.description == "Nothing is scheduled for the rest of this week."


def test_week_embed_says_why_a_week_is_empty():
    events = [event("Sanctuary Battle", CATEGORY_WAR, utc(10), utc(14))]

    unknown = build_calendar_embed(make_calendar(events), TAB_NEXT, NOW)
    failed = build_calendar_embed(make_calendar(events, includes_next_week=False), TAB_NEXT, NOW)
    current = build_calendar_embed(make_calendar([]), TAB_WEEK, NOW)

    assert unknown.description == "There are no dates for next week yet."
    assert failed.description == "Next week did not load. Try again in a minute."
    assert current.description == "Nothing is scheduled for the rest of this week."
    # A footer about the days of an agenda that is not there would only puzzle.
    assert unknown.footer.text is None
    ukrainian = build_calendar_embed(make_calendar(events, includes_next_week=False), TAB_NEXT, NOW, locale="uk")
    assert ukrainian.description == "Наступний тиждень не завантажився. Спробуйте ще раз за хвилину."


def test_embeds_stay_within_discord_limits():
    many = [
        event(f"Extremely Long Event Name Number {index:03d} " + "x" * 40, CATEGORY_GROWTH, utc(9), utc(20))
        for index in range(120)
    ]
    calendar = make_calendar(many)

    embeds = [
        build(calendar)
        for locale in (None, "uk")
        for build in (
            lambda found, locale=locale: build_today_embed(found, NOW, locale=locale),
            lambda found, locale=locale: build_week_embed(found, utc(9), NOW, locale=locale),
            lambda found, locale=locale: build_week_embed(found, utc(16), utc(16, 8), locale=locale, daily=True),
        )
    ]
    for embed in embeds:
        assert len(embed) <= 6000
        assert all(len(field.value) <= 1024 for field in embed.fields)
        assert len(embed.description or "") <= 4096
    assert "more" in fields(build_today_embed(calendar, NOW))["Running"].splitlines()[-1]


def test_join_lines_never_cuts_a_line_and_counts_what_is_left():
    lines = [f"line {index}" for index in range(10)]

    assert _join_lines(lines, 1000) == "\n".join(lines)
    clipped = _join_lines(lines, 40).splitlines()
    assert clipped[-1] == f"… and {10 - (len(clipped) - 1)} more"
    assert all(line in lines for line in clipped[:-1])
    assert len("\n".join(clipped)) <= 40


def test_errors_say_what_happened_and_what_to_do():
    unknown, down = KingdomNotTrackedError(5), CalendarUnavailableError("down")

    # In amber what the reader can put right, in red what they cannot.
    problem, failure = calendar_error_embed(unknown, 5), calendar_error_embed(down, 5)
    assert (problem.title, problem.color) == ("Kingdom 5 is not on the event calendar", EmbedColors.WARNING)
    assert problem.description == "Check the number. Very new kingdoms appear on kingshot.net a little later."
    assert (failure.title, failure.color) == ("The event calendar did not load", EmbedColors.ERROR)
    assert failure.description == "kingshot.net is not answering. Try again in a minute."
    assert calendar_error_embed(unknown, 5, "uk").title == "Королівства 5 немає в календарі подій"
    assert calendar_error_embed(down, 5, "uk").description == "kingshot.net не відповідає. Спробуйте ще раз за хвилину."
    # The chat model reads the same as plain text.
    assert calendar_error_message(down, 5) == f"{failure.title}. {failure.description}"


# ------------------------------------------------------- buttons and the private copy


def buttons(view):
    """Label, style and state of each button, also inside a dynamic item."""
    found = [getattr(item, "item", item) for item in view.children]
    return [(button.label, button.style, button.disabled) for button in found]


def labels(view):
    return [label for label, _, _ in buttons(view)]


BLUE, GREY = discord.ButtonStyle.primary, discord.ButtonStyle.secondary


def test_the_private_copy_has_only_the_three_views():
    async def check():
        handler, _, _ = make_handler()
        view = CalendarView(handler, KINGDOM, author_id=1)
        assert buttons(view) == [("Today", BLUE, True), ("This week", GREY, False), ("Next week", GREY, False)]
        ukrainian = CalendarView(handler, KINGDOM, author_id=1, tab=TAB_WEEK, locale="uk")
        assert buttons(ukrainian) == [
            ("Сьогодні", GREY, False), ("Цей тиждень", BLUE, True), ("Наступний тиждень", GREY, False),
        ]

    asyncio.run(check())


def test_the_private_copy_switches_views_in_the_readers_language():
    async def check():
        transfers = FakeTransfers(NextTransfer(759, 927, power_limit=585_000_000))
        handler, _, _ = make_handler(transfers=transfers)
        view = CalendarView(handler, KINGDOM, author_id=1, locale="uk")
        interaction = make_interaction(locale="uk")

        async def open_tab(tab):
            await view.tab_buttons[tab].callback(interaction)
            sent = interaction.edit_original_response.call_args.kwargs
            assert sent["view"] is view and view.tab == tab
            assert [item.disabled for item in view.children] == [name == tab for name in (TAB_TODAY, TAB_WEEK, TAB_NEXT)]
            return sent["embeds"], sent["attachments"]

        embeds, files = await open_tab(TAB_WEEK)
        interaction.response.defer.assert_awaited()
        assert embeds[0].title == "Королівство 795, 9–15 листопада"
        # Events and packs are two timelines, each in an embed of its own.
        assert image_names(embeds) == ["attachment://calendar-week-1.png", "attachment://calendar-week-2.png"]
        assert [file.filename for file in files] == ["calendar-week-1.png", "calendar-week-2.png"]
        # A week is its title and its picture: the KvK and the transfer are said under Today.
        assert not embeds[0].fields and embeds[0].description is None
        assert transfers.asked == []

        embeds, _ = await open_tab(TAB_NEXT)
        assert embeds[0].title == "Королівство 795, 16–22 листопада" and embeds[0].description is None
        embeds, files = await open_tab(TAB_TODAY)
        assert embeds[0].title == "Королівство 795, середа, 11 листопада"
        assert embeds[0].description.endswith("Королівства 759–927, сила до 585M.")
        assert [file.filename for file in files] == ["calendar-today-1.png", "calendar-today-2.png"]
        # The newest answer of Discord is the one that can still be edited when the copy expires.
        assert view.message is interaction.edit_original_response.return_value

    asyncio.run(check())


def test_the_private_copy_reports_an_outage_and_stays_where_it_was():
    async def check():
        handler, _, _ = make_handler()
        view = CalendarView(handler, KINGDOM, author_id=1)
        handler.service.error = CalendarUnavailableError("down")
        interaction = make_interaction(locale="uk")

        await view.tab_buttons[TAB_WEEK].callback(interaction)

        interaction.edit_original_response.assert_not_awaited()
        assert view.tab == TAB_TODAY
        said = interaction.followup.send.call_args.kwargs
        assert said["embed"].title == "Календар подій не завантажився" and said["ephemeral"] is True

    asyncio.run(check())


def test_an_expired_private_copy_switches_its_buttons_off():
    async def check():
        handler, _, _ = make_handler()
        view = CalendarView(handler, KINGDOM, author_id=1)
        view.message = SimpleNamespace(edit=AsyncMock())

        await view.on_timeout()

        assert all(item.disabled for item in view.children)
        view.message.edit.assert_awaited_once()

    asyncio.run(check())


def test_buttons_of_a_public_calendar_survive_restarts():
    async def check():
        # What the picture shows has no button; the posts of before keep their This week button working.
        shown_today, shown_week = build_digest_view(KINGDOM), build_digest_view(KINGDOM, shown=TAB_WEEK, locale="uk")
        assert buttons(shown_today) == [("This week", GREY, False), ("Next week", GREY, False)]
        assert buttons(shown_week) == [("Сьогодні", GREY, False), ("Наступний тиждень", GREY, False)]
        assert [item.item.custom_id for item in shown_today.children] == ["calendar:week:795", "calendar:next:795"]
        assert [item.item.custom_id for item in shown_week.children] == ["calendar:today:795", "calendar:next:795"]
        assert shown_today.is_persistent() and shown_week.is_persistent()

        match = CalendarTabButton.__discord_ui_compiled_template__.fullmatch("calendar:next:795")
        restored = await CalendarTabButton.from_custom_id(None, None, match)
        assert (restored.tab, restored.kingdom) == (TAB_NEXT, 795)
        assert CalendarTabButton.__discord_ui_compiled_template__.fullmatch("calendar:week:abc") is None

        early = make_interaction(locale="uk")
        await restored.callback(early)
        assert early.response.send_message.call_args.kwargs["embed"].title == "Календар ще запускається"

        handler, _, _ = make_handler()
        bot = handler._bot
        bot.add_dynamic_items = MagicMock()
        handler.register_persistent_views()
        handler.register_persistent_views()
        bot.add_dynamic_items.assert_called_once_with(CalendarTabButton)

        interaction = make_interaction(user_id=7, locale=discord.Locale.ukrainian)
        await restored.callback(interaction)
        interaction.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
        sent = interaction.followup.send.call_args.kwargs
        assert sent["ephemeral"] is True
        assert sent["embeds"][0].title == "Королівство 795, 16–22 листопада"
        assert (sent["view"].author_id, sent["view"].tab, sent["view"].locale) == (7, TAB_NEXT, "uk")
        assert sent["view"].message is interaction.followup.send.return_value

    try:
        asyncio.run(check())
    finally:
        CalendarTabButton.handler = None


def test_a_calendar_that_cannot_be_loaded_is_said_to_whoever_pressed():
    async def check():
        handler, _, _ = make_handler(service=FakeCalendarService(error=CalendarUnavailableError("down")))
        interaction = make_interaction()

        await handler.send_private_panel(interaction, KINGDOM, TAB_WEEK)

        said = interaction.followup.send.call_args.kwargs
        assert said["embed"].title == "The event calendar did not load" and said["ephemeral"] is True

    asyncio.run(check())


def test_banned_members_cannot_open_the_calendar_from_a_button():
    async def check():
        policy = AccessPolicy(banned_user_ids={7})
        button = CalendarTabButton(TAB_TODAY, KINGDOM)
        for user_id, may in ((7, False), (8, True)):
            interaction = make_interaction(user_id=user_id)
            interaction.client = SimpleNamespace(tree=SimpleNamespace(access_policy=policy))
            interaction.response.is_done = lambda: False

            assert await button.interaction_check(interaction) is may

            assert interaction.response.send_message.await_count == (not may)
            if not may:
                assert interaction.response.send_message.call_args.kwargs["embed"].title == "Not allowed"

    asyncio.run(check())


# ----------------------------------------------------------------- command


def test_calendar_command_posts_today_with_buttons_that_never_expire():
    async def check():
        handler, _, _ = make_handler(settings())
        # Public, so in English whoever asked for it.
        interaction = make_interaction(locale="uk")

        await handler._handle_calendar(interaction)

        interaction.response.defer.assert_awaited_once_with(thinking=True, ephemeral=True)
        assert handler.service.calls == [KINGDOM]
        sent = interaction.followup.send.call_args.kwargs
        first, second = sent["embeds"]
        assert first.title == "Kingdom 795, Wednesday, Nov 11"
        assert first.description == (
            f"KvK #21 starts {stamp(utc(30))}. Transfer #9: By invitation, ends {stamp(utc(13))}."
        )
        assert not first.fields and not first.footer.text
        assert image_names(sent["embeds"]) == ["attachment://calendar-today-1.png", "attachment://calendar-today-2.png"]
        assert [file.filename for file in sent["files"]] == ["calendar-today-1.png", "calendar-today-2.png"]
        assert second.footer.text == "EST. dates are estimated, not confirmed."
        assert second.timestamp is None and second.color == first.color
        assert sent["view"].is_persistent()
        assert labels(sent["view"]) == ["This week", "Next week", "Open on the site"]
        assert "ephemeral" not in sent
        assert interaction.edit_original_response.call_args.kwargs["content"] == "Календар готовий."
        interaction.delete_original_response.assert_awaited_once()

    asyncio.run(check())


def test_only_today_names_the_group_of_the_next_transfer():
    async def check():
        transfers = FakeTransfers(NextTransfer(759, 927, power_limit=585_000_000))
        handler, _, channel = make_handler(settings(), transfers=transfers)
        interaction = make_interaction()

        await handler._handle_calendar(interaction)

        embed = interaction.followup.send.call_args.kwargs["embeds"][0]
        assert embed.description.splitlines()[1].endswith("Kingdoms 759 to 927, up to 585M power.")
        assert transfers.asked == [(KINGDOM, handler.service.calendar.transfer)]
        for tab in (TAB_WEEK, TAB_NEXT):
            embeds, _ = await handler.build_message(handler.service.calendar, tab)
            assert embeds[0].description is None
        # The daily post keeps to the countdown: the group would be the same for weeks.
        assert await handler.post_due_digests(utc(11, 8)) == 1
        description = channel.send.call_args.kwargs["embeds"][0].description
        assert "Transfer #9" in description and "Kingdoms" not in description
        assert len(transfers.asked) == 1

    asyncio.run(check())


def test_calendar_command_prefers_the_kingdom_that_was_typed():
    async def check():
        async def links(guild_id, kingdom):
            handler, _, _ = make_handler(settings())
            interaction = make_interaction(guild_id=guild_id)
            await handler._handle_calendar(interaction, kingdom)
            assert handler.service.calls == [kingdom]
            view = interaction.followup.send.call_args.kwargs["view"]
            assert [item.item.custom_id for item in view.children[:2]] == [f"calendar:week:{kingdom}", f"calendar:next:{kingdom}"]
            return [item.url for item in view.children[2:]]

        # The site has the calendar of the server's own kingdom, typed or not, and of no other.
        (link,) = await links(GUILD_ID, KINGDOM)
        assert link.endswith(f"/s/{GUILD_ID}/calendar")
        assert await links(GUILD_ID, 830) == []
        assert await links(None, 830) == []

    asyncio.run(check())


def test_calendar_command_asks_for_a_kingdom_when_none_is_known(monkeypatch):
    async def check():
        handler, _, _ = make_handler()
        in_server, in_dm = make_interaction(), make_interaction(guild_id=None)

        await handler._handle_calendar(in_server)
        await handler._handle_calendar(in_dm)

        assert handler.service.calls == []
        server_embed = in_server.edit_original_response.call_args.kwargs["embed"]
        assert server_embed.title == "Which kingdom?"
        assert "/calendar kingdom:" in server_embed.description
        assert in_dm.edit_original_response.call_args.kwargs["embed"].title == "Which kingdom?"
        in_server.followup.send.assert_not_awaited()

        # Once a kingdom is given in answer, the same command goes on with it.
        asked = AsyncMock()
        monkeypatch.setattr("handlers.kingdom_default.answer_no_kingdom", asked)
        await handler._handle_calendar(in_server)
        form = make_interaction()
        assert asked.call_args.kwargs["command"] == "calendar"
        await asked.call_args.kwargs["rerun"](form, 830)
        assert handler.service.calls == [830]
        form.followup.send.assert_awaited_once()

    asyncio.run(check())


def test_calendar_command_explains_errors_privately():
    async def check():
        handler, _, _ = make_handler(service=FakeCalendarService(error=KingdomNotTrackedError(4242)))
        interaction = make_interaction()

        await handler._handle_calendar(interaction, 4242)

        said = interaction.edit_original_response.call_args.kwargs
        assert said["embed"].title == "Kingdom 4242 is not on the event calendar"
        interaction.followup.send.assert_not_awaited()

        handler.service.error = RuntimeError("bug")
        await handler._handle_calendar(interaction, 4242)
        assert interaction.followup.send.call_args.kwargs["ephemeral"] is True

    asyncio.run(check())


# -------------------------------------------------------------- daily post


def recorded(day, message_id, guild_id=GUILD_ID, channel_id=CHANNEL_ID):
    """What is saved after a post, all at once."""
    return guild_id, {
        "calendar_last_posted_on": day,
        "calendar_post_channel_id": channel_id,
        "calendar_post_message_id": message_id,
    }


def test_daily_post_goes_out_once_per_day_at_the_post_time():
    async def check():
        handler, config, channel = make_handler(settings())

        assert await handler.post_due_digests(utc(11, 7, 59)) == 0
        channel.send.assert_not_awaited()

        assert await handler.post_due_digests(utc(11, 8)) == 1
        sent = channel.send.call_args.kwargs
        # The week in pictures, titled by the day its text is about.
        assert sent["embeds"][0].title == "Kingdom 795, Wednesday, Nov 11"
        assert sent["embeds"][0].description == (
            f"KvK #21 starts {stamp(utc(30))}. Transfer #9: By invitation, ends {stamp(utc(13))}."
        )
        assert sent["embeds"][-1].footer.text == "The hatched dates are estimated, not confirmed."
        assert all(embed.timestamp is None for embed in sent["embeds"])
        assert image_names(sent["embeds"]) == ["attachment://calendar-week-1.png", "attachment://calendar-week-2.png"]
        assert [file.filename for file in sent["files"]] == ["calendar-week-1.png", "calendar-week-2.png"]
        assert labels(sent["view"]) == ["Today", "Next week", "Open on the site"]
        assert all(file.fp.read(8) == b"\x89PNG\r\n\x1a\n" for file in sent["files"])
        assert sent["view"].is_persistent()
        assert sent["allowed_mentions"].to_dict() == discord.AllowedMentions.none().to_dict()
        assert config.updates == [recorded(date(2026, 11, 11), 1001)]

        assert await handler.post_due_digests(utc(11, 8, 10)) == 0
        assert await handler.post_due_digests(utc(11, 23, 50)) == 0
        assert await handler.post_due_digests(utc(12, 7, 50)) == 0
        assert channel.send.await_count == 1

        assert channel.posts.deleted == []
        assert await handler.post_due_digests(utc(12, 8)) == 1
        assert channel.send.await_count == 2
        # The new post takes the place of the day before's.
        assert channel.posts.deleted == [(CHANNEL_ID, 1001)]
        assert config.updates[-1] == recorded(date(2026, 11, 12), 1002)

    asyncio.run(check())


def test_the_daily_post_is_in_the_language_of_the_server():
    async def check():
        async def sent(languages):
            events = [event("Officer Project", CATEGORY_GROWTH, utc(10), utc(11, 20), estimated=True)]
            handler, _, channel = make_handler(
                settings(languages=languages), service=FakeCalendarService(make_calendar(events))
            )
            assert await handler.post_due_digests(utc(11, 8)) == 1
            return channel.send.call_args.kwargs

        post = await sent("uk,pl")
        (embed,) = post["embeds"]
        assert embed.title == "Королівство 795, середа, 11 листопада"
        assert embed.description.splitlines() == [
            f"**Officer Project** (орієнтовно) закінчиться о {stamp(utc(11, 20), 't')}.",
            f"KvK #21 почнеться {stamp(utc(30))}. Переселення #9: за запрошенням, закінчиться {stamp(utc(13))}.",
        ]
        assert embed.footer.text == "Заштриховані дати орієнтовні, їх ще не підтверджено."
        assert labels(post["view"]) == ["Сьогодні", "Наступний тиждень", "Відкрити на сайті"]
        assert post["files"][0].description == "Цей тиждень: Officer Project."
        # English where the chat has English too, or no languages.
        for languages in ("en,uk", None):
            assert (await sent(languages))["embeds"][0].title == "Kingdom 795, Wednesday, Nov 11"

    asyncio.run(check())


def test_the_post_before_is_deleted_also_from_a_channel_that_is_no_longer_the_calendars():
    async def check():
        yesterday = settings(post=(777, 42), posted_on=date(2026, 11, 10))
        handler, config, channel = make_handler(yesterday)

        assert await handler.post_due_digests(utc(11, 8)) == 1

        assert channel.posts.deleted == [(777, 42)]
        assert (yesterday.calendar_post_channel_id, yesterday.calendar_post_message_id) == (CHANNEL_ID, 1001)

    asyncio.run(check())


def test_the_post_before_stays_until_the_new_one_is_there():
    async def check():
        handler, config, channel = make_handler(settings(post=(CHANNEL_ID, 42)))
        channel.send.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "no")
        assert await handler.post_due_digests(utc(11, 8)) == 0
        assert (await handler.post_now(GUILD_ID))[0] is False
        assert channel.posts.deleted == [] and config.updates == []

        async def send(**_):
            assert channel.posts.deleted == []
            return SimpleNamespace(id=43)

        channel.send.side_effect = send
        assert await handler.post_due_digests(utc(11, 8, 10)) == 1
        assert channel.posts.deleted == [(CHANNEL_ID, 42)]

    asyncio.run(check())


@pytest.mark.parametrize(
    "error",
    [
        discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "gone"),
        discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access"),
    ],
)
def test_a_post_that_cannot_be_deleted_is_forgotten(error):
    async def check():
        handler, config, channel = make_handler(settings(post=(CHANNEL_ID, 42)))
        channel.posts.error = error

        assert await handler.post_due_digests(utc(11, 8)) == 1
        assert await handler.post_due_digests(utc(12, 8)) == 1

        assert channel.posts.deleted == [(CHANNEL_ID, 42), (CHANNEL_ID, 1001)]

    asyncio.run(check())


@pytest.mark.parametrize(
    "error",
    [
        discord.HTTPException(SimpleNamespace(status=503, reason="Service Unavailable"), "try later"),
        discord.HTTPException(SimpleNamespace(status=429, reason="Too Many Requests"), "slow down"),
        OSError("the network is down"),
    ],
)
def test_a_post_that_discord_could_not_delete_now_is_deleted_later(error):
    async def check():
        handler, config, channel = make_handler(settings(post=(CHANNEL_ID, 42)))
        channel.posts.error = error
        assert await handler.post_due_digests(utc(11, 8)) == 1
        assert await handler.post_due_digests(utc(11, 8, 10)) == 0

        channel.posts.error = None
        assert await handler.post_due_digests(utc(11, 8, 20)) == 0
        assert await handler.post_due_digests(utc(11, 8, 30)) == 0
        assert channel.posts.deleted == [(CHANNEL_ID, 42)] * 3
        assert channel.send.await_count == 1

    asyncio.run(check())


def test_an_old_post_that_fails_in_an_unknown_way_does_not_stop_the_daily_posts():
    async def check():
        handler, _, channel = make_handler(settings(post=(CHANNEL_ID, 42)))
        channel.posts.error = RuntimeError("Session is closed")
        await handler.post_due_digests(utc(11, 8))
        await handler.post_due_digests(utc(12, 8))
        assert channel.send.await_count == 2

    asyncio.run(check())


def test_the_same_message_returned_for_a_second_attempt_is_not_deleted():
    """Discord answers a repeated nonce with the first message: that is the post."""

    async def check():
        handler, config, channel = make_handler(settings(post=(CHANNEL_ID, 1001)))

        assert await handler.post_due_digests(utc(11, 8)) == 1

        assert config.updates == [recorded(date(2026, 11, 11), 1001)]
        assert channel.posts.deleted == []

    asyncio.run(check())


def test_a_server_the_bot_posted_to_meanwhile_is_not_posted_to_again():
    """The bot posts after a change in /settings while the worker goes through its list."""

    async def check():
        handler, config, channel = make_handler(settings())
        listed = [settings()]
        config.list_all = AsyncMock(return_value=listed)
        config.rows[GUILD_ID] = settings(posted_on=date(2026, 11, 11), post=(CHANNEL_ID, 42))

        assert await handler.post_due_digests(utc(11, 8)) == 0
        channel.send.assert_not_awaited()
        # Read from the database, not from this process' cache.
        assert config.invalidated == [GUILD_ID]

    asyncio.run(check())


def test_daily_post_catches_up_after_a_restart_but_never_repeats_a_day():
    async def check():
        late, _, late_channel = make_handler(settings())
        done, _, done_channel = make_handler(settings(posted_on=date(2026, 11, 11)))

        assert await late.post_due_digests(utc(11, 15, 30)) == 1
        assert await done.post_due_digests(utc(11, 15, 30)) == 0
        late_channel.send.assert_awaited_once()
        done_channel.send.assert_not_awaited()

    asyncio.run(check())


def test_daily_post_skips_servers_that_are_not_set_up_or_not_connected():
    async def check():
        handler, _, channel = make_handler(
            settings(guild_id=1, channel_id=None),
            settings(guild_id=2, kingdom=None),
            settings(guild_id=3),
            guild_ids=(1, 2),
        )

        assert await handler.post_due_digests(utc(11, 9)) == 0
        channel.send.assert_not_awaited()
        assert handler.service.calls == []

    asyncio.run(check())


def test_daily_post_retries_after_an_outage():
    async def check():
        service = FakeCalendarService(error=CalendarUnavailableError("down"))
        handler, config, channel = make_handler(settings(), service=service)

        assert await handler.post_due_digests(utc(11, 8)) == 0
        assert config.updates == []
        assert "kingshot.net is not answering" in handler._post_failures[GUILD_ID]

        service.error = None
        assert await handler.post_due_digests(utc(11, 8, 10)) == 1
        channel.send.assert_awaited_once()
        assert GUILD_ID not in handler._post_failures

    asyncio.run(check())


def test_daily_post_is_not_repeated_when_the_day_cannot_be_saved():
    async def check():
        handler, config, channel = make_handler(settings(post=(CHANNEL_ID, 42)))
        config.fail_updates = True

        assert await handler.post_due_digests(utc(11, 8)) == 1
        assert await handler.post_due_digests(utc(11, 8, 10)) == 0
        assert channel.send.await_count == 1
        assert channel.posts.deleted == []

        # The next day it still cannot; the first post that can be saved takes the place of all.
        assert await handler.post_due_digests(utc(12, 8)) == 1
        assert channel.posts.deleted == []
        config.fail_updates = False
        assert await handler.post_now(GUILD_ID) == (True, f"Posted the calendar in <#{CHANNEL_ID}>.")
        assert channel.posts.deleted == [(CHANNEL_ID, 42), (CHANNEL_ID, 1001), (CHANNEL_ID, 1002)]
        assert config.updates == [recorded(date(2026, 11, 11), 1003)]
        assert await handler.post_due_digests(utc(13, 8)) == 1
        assert channel.posts.deleted[3:] == [(CHANNEL_ID, 1003)]

    asyncio.run(check())


def test_daily_post_reports_channel_problems():
    async def check():
        response = SimpleNamespace(status=403, reason="Forbidden")
        handler, _, channel = make_handler(settings())
        channel.send.side_effect = discord.Forbidden(response, "Missing Permissions")
        assert await handler.post_now(GUILD_ID) == (
            False,
            f"Could not post the calendar: I need View Channel, Send Messages and Embed Links in <#{CHANNEL_ID}>.",
        )

        missing, _, _ = make_handler(settings())
        missing._bot.get_channel.return_value = None
        missing._bot.fetch_channel.side_effect = discord.NotFound(SimpleNamespace(status=404, reason="x"), "gone")
        assert (await missing.post_now(GUILD_ID))[1].endswith("the calendar channel no longer exists.")

        foreign, _, foreign_channel = make_handler(settings(), channel_guild_id=1234)
        assert (await foreign.post_now(GUILD_ID))[1].endswith("the calendar channel belongs to another server.")
        foreign_channel.send.assert_not_awaited()

        unknown, _, _ = make_handler(settings(), service=FakeCalendarService(error=KingdomNotTrackedError(KINGDOM)))
        assert "kingdom 795 is not on the kingshot.net calendar" in (await unknown.post_now(GUILD_ID))[1]

    asyncio.run(check())


def test_post_now_posts_immediately_and_counts_as_todays_post():
    async def check():
        handler, config, channel = make_handler(settings(post=(777, 42)), now=utc(11, 6))

        assert await handler.post_now(GUILD_ID) == (True, f"Posted the calendar in <#{CHANNEL_ID}>.")
        assert config.updates == [recorded(date(2026, 11, 11), 1001)]
        assert channel.posts.deleted == [(777, 42)]
        # The scheduled post two hours later does not repeat it.
        assert await handler.post_due_digests(utc(11, 8)) == 0
        assert channel.send.await_count == 1

        # Two changes in a row: each post replaces the one before it.
        assert await asyncio.gather(handler.post_now(GUILD_ID), handler.post_now(GUILD_ID)) == [
            (True, f"Posted the calendar in <#{CHANNEL_ID}>.")
        ] * 2
        assert channel.posts.deleted == [(777, 42), (CHANNEL_ID, 1001), (CHANNEL_ID, 1002)]

        incomplete, _, incomplete_channel = make_handler(settings(kingdom=None))
        posted, message = await incomplete.post_now(GUILD_ID)
        assert posted is False and "Pick both a calendar channel and a kingdom" in message
        incomplete_channel.send.assert_not_awaited()

        config.get_settings = AsyncMock(side_effect=RuntimeError("database is down"))
        assert await handler.post_now(GUILD_ID) == (
            False, "Could not post the calendar right now. I will retry shortly."
        )

    asyncio.run(check())


def test_next_post_time_is_the_next_eight_oclock_utc():
    handler, _, _ = make_handler()

    assert handler.next_post_time(utc(11, 7, 59)) == utc(11, 8)
    assert handler.next_post_time(utc(11, 8)) == utc(12, 8)


def test_daily_task_reports_whether_it_runs():
    handler, _, _ = make_handler()

    assert handler.is_daily_post_running() is False
    handler.stop_daily_task()


def test_calendar_command_sends_no_setup_prompt_to_managers():
    """The daily post is set up in /settings; opening a calendar offers nothing extra."""

    async def check():
        handler, _, _ = make_handler(settings(channel_id=None))
        manager = make_interaction(user_id=2)
        manager.user.guild_permissions = SimpleNamespace(administrator=False, manage_guild=True)

        await handler._handle_calendar(manager)

        # Only the public calendar itself is sent.
        assert manager.followup.send.await_count == 1
        assert "view" in manager.followup.send.call_args.kwargs

    asyncio.run(check())


def test_calendar_command_registers_with_an_optional_kingdom():
    async def check():
        bot = discord.ext.commands.Bot(command_prefix="!", intents=discord.Intents.none())
        handler = CalendarHandler(FakeCalendarService(), bot)
        handler.register_commands()

        command = bot.tree.get_command("calendar")
        (kingdom,) = command.parameters
        assert (kingdom.name, kingdom.required, kingdom.min_value, kingdom.max_value) == ("kingdom", False, 1, 99999)
        assert kingdom.type is discord.AppCommandOptionType.integer
        assert len(command.description) <= 100

        handler.register_persistent_views()
        assert CalendarTabButton.handler is handler

    try:
        asyncio.run(check())
    finally:
        CalendarTabButton.handler = None


# ---------------------------------------------------------------- pictures


def test_pictures_fall_back_to_text_when_they_cannot_be_drawn(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("no font")

    monkeypatch.setattr("handlers.calendar_handler.render_calendar_cards", broken)

    async def check():
        handler, _, _ = make_handler()
        embeds, files = await handler.build_message(handler.service.calendar)

        assert files == [] and len(embeds) == 1
        assert "Starts today" in fields(embeds[0])
        assert embeds[0].image.url is None

    asyncio.run(check())


def test_daily_post_is_text_where_the_bot_cannot_attach_files():
    async def check():
        handler, _, channel = make_handler(settings())
        channel.guild.me = SimpleNamespace(id=1)
        channel.permissions_for = lambda member: SimpleNamespace(attach_files=False)

        assert await handler.post_due_digests(utc(11, 8)) == 1

        sent = channel.send.call_args.kwargs
        assert sent["files"] == [] and len(sent["embeds"]) == 1
        # The same week as an agenda, under the same title and lines.
        embed = sent["embeds"][0]
        assert embed.title == "Kingdom 795, Wednesday, Nov 11"
        assert embed.description.splitlines() == [
            f"KvK #21 starts {stamp(utc(30))}. Transfer #9: By invitation, ends {stamp(utc(13))}.",
            "",
            "**Running from earlier**",
            "**Swordland Summit League**, until Dec 14",
        ]
        assert list(fields(embed)) == ["Mon, Nov 9", "Tue, Nov 10", "Wed, Nov 11 (today)", "Fri, Nov 13"]
        assert embed.footer.text == "Game days (UTC). Events start at 00:00 unless a time is shown."

    asyncio.run(check())


def test_an_empty_day_is_a_single_text_embed():
    async def check():
        handler, _, _ = make_handler(service=FakeCalendarService(make_calendar([], kvk=None, transfer=None)))
        embeds, files = await handler.build_message(handler.service.calendar)

        assert files == [] and len(embeds) == 1
        assert embeds[0].description == "Nothing is scheduled for this kingdom right now."

    asyncio.run(check())


def test_a_picture_is_described_by_the_events_on_it():
    calendar = make_calendar()

    assert describe_cards(calendar, TAB_TODAY, NOW) == [
        "Running now: Champion's Way, Officer Project, Sanctuary Battle, Alliance Brawl, Hero Rally, "
        "Swordland Summit League.",
        "Up next: Mystic Divination. Packs: Master's Collection, Custom Selection, Enhance Gear.",
    ]
    assert describe_cards(calendar, TAB_NEXT, NOW, "uk") == [
        "Наступний тиждень: Hero Rally, Swordland Summit League, Golden Glaives, Eternity's Reach, Castle Battle."
    ]
    many = [event(f"Event {day}", CATEGORY_WAR, utc(10), utc(day)) for day in range(12, 24)]
    many += [event("Event 12", CATEGORY_WAR, utc(13), utc(14))]  # runs twice, is named once
    (described,) = describe_cards(make_calendar(many), TAB_WEEK, NOW)
    assert described.startswith("This week: Event 12, Event 13,") and described.endswith("Event 19 and 4 more.")

    async def check():
        handler, _, _ = make_handler()
        embeds, files = await handler.build_message(calendar, TAB_WEEK, locale="uk")
        assert [file.description for file in files] == describe_cards(calendar, TAB_WEEK, NOW, "uk")
        assert files[1].description == "Набори цього тижня: Custom Selection, Enhance Gear, Master's Collection."

    asyncio.run(check())


def test_every_picture_has_a_description_of_its_own():
    packs = [event("Enhance Gear", CATEGORY_PACK, utc(9), utc(16))]
    later = [event("Castle Battle", CATEGORY_WAR, utc(12, 12), utc(12, 17))]
    over = [event("Cesares Fury", CATEGORY_ALLIANCE, utc(7), utc(10))]
    for events in (None, [], packs, later, over, packs + over, later + packs):
        calendar = make_calendar(events)
        for tab in (TAB_TODAY, TAB_WEEK, TAB_NEXT):
            assert len(describe_cards(calendar, tab, NOW)) == len(render_calendar_cards(calendar, tab, NOW))


def test_cards_are_drawn_once_per_calendar_view_and_minute(monkeypatch):
    calls = []

    def fake_render(calendar, tab, now, extra_icons):
        calls.append((tab, extra_icons))
        return [b"png"]

    monkeypatch.setattr("handlers.calendar_handler.render_calendar_cards", fake_render)

    async def check():
        handler, _, _ = make_handler()
        calendar = handler.service.calendar

        assert await handler.render_cards(calendar, TAB_TODAY, utc(11, 8, 0)) == [b"png"]
        await handler.render_cards(calendar, TAB_TODAY, utc(11, 8, 0))
        assert len(calls) == 1
        await handler.render_cards(calendar, TAB_TODAY, utc(11, 8, 1))
        await handler.render_cards(calendar, TAB_WEEK, utc(11, 8, 1))
        assert len(calls) == 3

    asyncio.run(check())


def test_artwork_for_events_that_are_not_bundled_is_downloaded(monkeypatch):
    seen = {}

    def fake_render(calendar, tab, now, extra_icons):
        seen["extra_icons"] = extra_icons
        return [b"png"]

    monkeypatch.setattr("handlers.calendar_handler.render_calendar_cards", fake_render)

    async def check():
        # Keys are the API ids, which are also the artwork file names.
        calendar = KingdomCalendar(
            kingdom=KINGDOM,
            fetched_at=NOW,
            current_week=1,
            events=(
                CalendarEvent("sanctuary-battle", "Sanctuary Battle", CATEGORY_WAR, utc(10), utc(14)),
                CalendarEvent("brand-new-festival", "Brand New Festival", CATEGORY_SPECIAL, utc(10), utc(14)),
            ),
        )
        service = FakeCalendarService(calendar)
        service.get_event_icons = AsyncMock(return_value={"brand-new-festival": b"icon"})
        handler, _, _ = make_handler(service=service)

        await handler.render_cards(calendar, TAB_TODAY, NOW)

        service.get_event_icons.assert_awaited_once_with(["brand-new-festival"])
        assert seen["extra_icons"] == {"brand-new-festival": b"icon"}

    asyncio.run(check())
