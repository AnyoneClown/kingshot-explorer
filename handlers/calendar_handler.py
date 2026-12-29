"""Kingdom event calendar: ``/calendar`` and the daily post.

The data comes from kingshot.net (``KingshotCalendarService``). There are three views:
**Today** (what starts, ends and runs on this game day), **This week** and **Next week** (a
timeline of the game week). Each is shown as pictures (``calendar_card_renderer``) attached
to embeds. Above them stands what a picture cannot show: today's hours on the reader's own
clock and the countdowns to the KvK and the transfer. The agendas below are the fallback for
when a picture cannot be made or attached: the same information as embed fields.

``/calendar`` posts the Today view. Servers that picked a calendar channel and a kingdom in
``/settings`` get this week's picture every day at ``DAILY_POST_TIME``, in place of the post of
the day before. The buttons under both are persistent: they keep working after restarts and
open a private copy (``CalendarView``) in the language of whoever presses them.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, UTC
from functools import partial

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from handlers.calendar_pings import open_ping_panel
from handlers.i18n import date_words, locale_of, tr
from handlers.kingdom_default import defer_for_kingdom, server_kingdom
from handlers.permissions import AccessPolicy, interaction_guild_id, send_denied
from handlers.setup_prompts import bot_can_attach
from handlers.ui import (
    EmbedColors,
    OwnedView,
    card_file,
    failure_embed,
    open_on_site,
    problem_embed,
    send_nonce,
    send_ui_error,
    site_button,
)
from services import calendar_card_renderer as card_renderer
from services.card_drawing import compact_number
from services.guild_configuration_service import ChannelPost
from services.kingshot_calendar_service import (
    MAX_KINGDOM_NUMBER,
    CalendarError,
    CalendarEvent,
    CalendarStatus,
    KingdomCalendar,
    KingdomNotTrackedError,
    build_digest,
    build_week,
    start_of_day,
    start_of_week,
)
from services.transfer_service import NextTransfer
from services.translation_languages import post_locale

logger = logging.getLogger(__name__)

# When the daily calendar is posted (game time is UTC; the game day starts at 00:00).
DAILY_POST_TIME = time(hour=8, minute=0, tzinfo=UTC)
# The loop wakes up on these marks: exactly at the post time, and every ten minutes to
# catch up after a restart, an outage of kingshot.net or a channel that was fixed.
_TICK_TIMES = [time(hour=hour, minute=minute, tzinfo=UTC) for hour in range(24) for minute in range(0, 60, 10)]

# Saving a post and deleting the ones before it are tried again this soon when they failed, then
# at growing intervals up to the longest.
SETTLE_AGAIN_SECONDS = 30.0
SETTLE_AGAIN_AT_MOST_SECONDS = 600.0

# Under Discord's 15-minute interaction token, so expired controls can still be disabled.
PANEL_TIMEOUT_SECONDS = 840.0
EMBED_TOTAL_LIMIT = 6000
EMBED_DESCRIPTION_LIMIT = 4096
EMBED_FIELD_LIMIT = 1024

TAB_TODAY = "today"
TAB_WEEK = "week"
TAB_NEXT = "next"
TAB_LABELS = {
    TAB_TODAY: ("Today", "Сьогодні"),
    TAB_WEEK: ("This week", "Цей тиждень"),
    TAB_NEXT: ("Next week", "Наступний тиждень"),
}

# The phases of a KvK or a transfer, in Ukrainian as on the site (web/src/pages/calendarTime.ts).
_PHASES = {
    "preparation": ("Preparation", "підготовка"),
    "battle": ("Battle", "битва"),
    "pre-transfer": ("Pre-transfer", "перед переселенням"),
    "invitational": ("By invitation", "за запрошенням"),
    "open": ("Open transfer", "вільне переселення"),
}
_WEEKDAYS_UK = ("понеділок", "вівторок", "середа", "четвер", "п'ятниця", "субота", "неділя")
_SHORT_WEEKDAYS_UK = ("пн", "вт", "ср", "чт", "пт", "сб", "нд")

# Events named in the sentence above the pictures and in a picture's description: the
# pictures have them all.
MAX_TODAY_EVENTS = 6
MAX_DESCRIBED_EVENTS = 8
# Rendered cards kept for the same calendar, view and minute: a daily post for many
# servers of one kingdom draws its pictures once.
CARD_CACHE_SIZE = 24


# ------------------------------------------------------------------ formatting


def _stamp(moment: datetime, style: str) -> str:
    """A Discord timestamp: every reader sees it in their own time zone."""
    return f"<t:{int(moment.timestamp())}:{style}>"


def _short_weekday(day: date, locale=None) -> str:
    return tr(locale, f"{day:%a}", _SHORT_WEEKDAYS_UK[day.weekday()])


def _day_name(day: date, locale=None) -> str:
    """The start of a line or a heading: ``Wed, Nov 11`` or ``Ср, 11 листопада``."""
    return f"{_short_weekday(day, locale).capitalize()}, {date_words(day, locale)}"


def _day_title(kingdom: int, day: date, locale=None) -> str:
    return tr(
        locale,
        f"Kingdom {kingdom}, {day:%A}, {date_words(day)}",
        f"Королівство {kingdom}, {_WEEKDAYS_UK[day.weekday()]}, {date_words(day, 'uk')}",
    )


def _week_title(kingdom: int, first: date, last: date, locale=None) -> str:
    """``Kingdom 795, Dec 28 – Jan 3``; the month is said once when it is the same."""
    if first.month == last.month:
        days = tr(locale, f"{first:%b} {first.day}–{last.day}", f"{first.day}–{date_words(last, 'uk')}")
    else:
        days = f"{date_words(first, locale)} – {date_words(last, locale)}"
    return tr(locale, f"Kingdom {kingdom}, {days}", f"Королівство {kingdom}, {days}")


def _title(event: CalendarEvent, locale=None, *, plain: bool = False) -> str:
    """Event name: main events bold, unconfirmed dates marked."""
    name = discord.utils.escape_markdown(event.display_title)
    if event.is_main and not plain:
        name = f"**{name}**"
    return f"{name} {tr(locale, '*(estimated)*', '*(орієнтовно)*')}" if event.estimated else name


def _join_lines(lines: Iterable[str], limit: int = EMBED_FIELD_LIMIT, locale=None) -> str:
    """Join lines without cutting one in half; say how many did not fit."""

    def more(count: int) -> str:
        return tr(locale, f"… and {count} more", f"… і ще {count}")

    lines = list(lines)
    kept: list[str] = []
    used = 0
    for index, line in enumerate(lines):
        remaining = len(lines) - index
        # Room for this line plus, unless it is the last one, the "more" note.
        reserve = 0 if remaining == 1 else len(f"\n{more(remaining - 1)}")
        if used + len(line) + (1 if kept else 0) + reserve > limit:
            kept.append(more(remaining))
            break
        kept.append(line)
        used += len(line) + (1 if len(kept) > 1 else 0)
    return "\n".join(kept)[:limit]


def _fit_embed(embed: discord.Embed, locale=None) -> discord.Embed:
    """Keep the embed under Discord's total size by dropping the last sections."""
    dropped = 0
    while len(embed) > EMBED_TOTAL_LIMIT - 80 and embed.fields:
        embed.remove_field(len(embed.fields) - 1)
        dropped += 1
    if dropped:
        embed.add_field(
            name=tr(locale, "More", "Решта"),
            value=tr(locale, "The rest did not fit here.", "Інші події сюди не вмістилися."),
            inline=False,
        )
    return embed


# ------------------------------------------------------- the lines above the pictures


def _today_sentence(events: Iterable[CalendarEvent], now: datetime, locale=None) -> str | None:
    """What starts or ends later today at an hour of its own, on the reader's clock.

    A picture can only say it in game time. What ends at the reset is left out, as most
    events do, and packs, which most readers only skim.
    """
    day_end = start_of_day(now) + timedelta(days=1)
    moments = []
    for event in events:
        if event.is_pack or event.day_precision or event.start >= day_end:
            continue
        starts, ends = event.start > now, now < event.end < day_end
        if starts or ends:
            moments.append((event.start if starts else event.end, event, starts, ends))
    if not moments:
        return None
    moments.sort(key=lambda moment: (moment[0], moment[1].title))

    parts = []
    said = None
    for moment, event, starts, ends in moments[:MAX_TODAY_EVENTS]:
        at = _stamp(moment, "t")
        if starts and ends:
            verb = None
            until = _stamp(event.end, "t")
            when = tr(locale, f"runs from {at} to {until}", f"з {at} до {until}")
        else:
            verb = tr(locale, "starts at", "почнеться о") if starts else tr(locale, "ends at", "закінчиться о")
            # "A ends at 20:00, B at 22:00": the same verb is said once.
            when = f"{tr(locale, 'at', 'о') if verb == said else verb} {at}"
        said = verb
        mark = tr(locale, " (estimated)", " (орієнтовно)") if event.estimated else ""
        parts.append(f"**{discord.utils.escape_markdown(event.display_title)}**{mark} {when}")
    left = len(moments) - len(parts)
    more = tr(locale, f" and {left} more", f" і ще {left}") if left else ""
    return f"{', '.join(parts)}{more}."


def _status_sentence(status: CalendarStatus | None, locale=None) -> str | None:
    """The running or next KvK or transfer, with a live countdown."""
    if status is None:
        return None
    name = "KvK" if status.kind == "kvk" else tr(locale, "Transfer", "Переселення")
    if status.number is not None:
        name = f"{name} #{status.number}"
    when = _stamp(status.target, "R") if status.target is not None else None
    if status.phase == "countdown":
        if when is None:
            return tr(locale, f"{name} has not started yet.", f"{name} ще попереду.")
        return tr(locale, f"{name} starts {when}.", f"{name} почнеться {when}.")
    if status.phase in _PHASES:
        phase = tr(locale, *_PHASES[status.phase])
    else:
        # A phase added later is shown as it is named there.
        phase = discord.utils.escape_markdown(status.phase_name or status.phase.replace("-", " ").title())
    if when is None:
        return f"{name}: {phase}."
    if status.kind == "kvk" and status.phase == "preparation":
        return tr(locale, f"{name}: {phase}, battle {when}.", f"{name}: {phase}, битва {when}.")
    return tr(locale, f"{name}: {phase}, ends {when}.", f"{name}: {phase}, закінчиться {when}.")


def _group_sentence(transfer: NextTransfer, locale=None) -> str:
    """Who is in the kingdom's group of the next transfer, and the power limit.

    The kingdom's place in the group and its chance to lead it are on the site and in
    ``/leaderboard``.
    """
    # Worked out by the source and not published by the game: nobody should spend passes on it.
    expected = tr(locale, " (expected)", " (орієнтовно)")
    first, last = transfer.first_kingdom, transfer.last_kingdom
    if last is not None:
        text = tr(locale, f"Kingdoms {first} to {last}", f"Королівства {first}–{last}")
    else:
        text = tr(locale, f"Kingdoms from {first} on", f"Королівства від {first}")
    if transfer.kingdoms_expected:
        text += expected
    if transfer.power_limit is not None:
        limit = compact_number(transfer.power_limit)
        text += tr(locale, f", up to {limit} power", f", сила до {limit}")
        if transfer.power_limit_expected:
            text += expected
    return f"{text}."


def _status_lines(calendar: KingdomCalendar, locale=None, transfer: NextTransfer | None = None) -> list[str]:
    """The KvK and the transfer ahead: one line, or two when the transfer's group is named."""
    kvk, coming = _status_sentence(calendar.kvk, locale), _status_sentence(calendar.transfer, locale)
    if coming and transfer is not None:
        return [line for line in (kvk, f"{coming} {_group_sentence(transfer, locale)}") if line]
    line = " ".join(sentence for sentence in (kvk, coming) if sentence)
    return [line] if line else []


# ---------------------------------------------------------------------- embeds


def _today_line(event: CalendarEvent, now: datetime, locale=None) -> str:
    title = _title(event, locale)
    if event.start > now:
        if event.day_precision:
            return f"{title}, {_hour_unknown(locale)}"
        return f"{title} {tr(locale, 'at', 'о')} {_stamp(event.start, 't')} ({_stamp(event.start, 'R')})"
    return f"{title}, {tr(locale, 'ends', 'закінчиться')} {_stamp(event.end, 'R')}"


def _hour_unknown(locale=None) -> str:
    return tr(locale, "hour not announced", "година невідома")


def _names(events: Iterable[CalendarEvent], locale=None) -> str:
    return ", ".join(_title(event, locale, plain=True) for event in events)


def _range_label(event: CalendarEvent, week_end: datetime, locale=None) -> str:
    """How long an event runs, in game time (UTC), for the week agenda."""
    if event.day_precision:
        return _hour_unknown(locale)
    midnight = time(0, 0)
    starts_at_reset = event.start.time() == midnight
    ends_at_reset = event.end.time() == midnight
    last_day = (event.end - timedelta(seconds=1)).date()
    if last_day == event.start.date():
        if starts_at_reset and ends_at_reset:
            return tr(locale, "1 day", "1 день")
        return f"{event.start:%H:%M}–{event.end:%H:%M} UTC"
    # Through the last full day, like the game shows it. A weekday is enough when the
    # end is near; a date is clearer for long events.
    is_near = event.end <= week_end or last_day - event.start.date() < timedelta(days=7)
    end = f"{_short_weekday(last_day, locale)} {last_day.day}" if is_near else date_words(last_day, locale)
    if not ends_at_reset:
        end = f"{end}, {event.end:%H:%M} UTC"
    start = "" if starts_at_reset else tr(locale, f"from {event.start:%H:%M} UTC ", f"з {event.start:%H:%M} UTC ")
    return f"{start}{tr(locale, 'until', 'до')} {end}"


def _week_line(event: CalendarEvent, now: datetime, week_end: datetime, locale=None) -> str:
    name = f"~~{_title(event, locale, plain=True)}~~" if event.has_ended(now) else _title(event, locale)
    return f"{name}, {_range_label(event, week_end, locale)}"


def _agenda_lines(events: Iterable[CalendarEvent], now: datetime, week_end: datetime, locale=None) -> list[str]:
    """A line for each event, then one for the packs."""
    events = list(events)
    lines = [_week_line(event, now, week_end, locale) for event in events if not event.is_pack]
    packs = [event for event in events if event.is_pack]
    if packs:
        lines.append(f"{tr(locale, 'Packs', 'Набори')}: {_names(packs, locale)}")
    return lines


def _empty_week(calendar: KingdomCalendar, week_start: datetime, now: datetime, locale=None) -> str:
    if week_start <= now:
        return tr(
            locale,
            "Nothing is scheduled for the rest of this week.",
            "До кінця цього тижня нічого не заплановано.",
        )
    if not calendar.includes_next_week:
        return tr(
            locale,
            "Next week did not load. Try again in a minute.",
            "Наступний тиждень не завантажився. Спробуйте ще раз за хвилину.",
        )
    return tr(locale, "There are no dates for next week yet.", "Дат на наступний тиждень ще немає.")


def _day_color(events: Iterable[CalendarEvent], now: datetime) -> discord.Color:
    """Gold on the day a main event starts."""
    today = start_of_day(now)
    main_start = any(event.is_main and start_of_day(event.start) == today and not event.has_ended(now) for event in events)
    return EmbedColors.HIGHLIGHT if main_start else EmbedColors.NEUTRAL


def build_today_embed(
    calendar: KingdomCalendar,
    now: datetime,
    *,
    locale=None,
    pictures: bool = False,
    transfer: NextTransfer | None = None,
) -> discord.Embed:
    """What is on in the kingdom on the game day of ``now``.

    With ``pictures`` the sections are left out: they are shown as attached cards.
    """
    digest = build_digest(calendar.events, now)
    embed = discord.Embed(
        title=_day_title(calendar.kingdom, digest.day, locale), color=_day_color(calendar.events, now)
    )
    # The sections of the text say the same hours.
    today = _today_sentence(calendar.events, now, locale) if pictures else None
    lines = [*([today] if today else []), *_status_lines(calendar, locale, transfer)]
    if digest.is_empty:
        lines.append(
            tr(
                locale,
                "Nothing is scheduled for this kingdom right now.",
                "Для цього королівства зараз нічого не заплановано.",
            )
        )
    embed.description = "\n".join(lines)[:EMBED_DESCRIPTION_LIMIT] or None
    if pictures:
        shown = (
            *digest.starting_today,
            *digest.ending_today,
            *digest.running,
            *(event for _, day_events in digest.upcoming for event in day_events),
            *digest.packs_starting,
            *digest.packs_ending,
            *digest.packs_running,
        )
        if any(event.estimated for event in shown):
            embed.set_footer(
                text=tr(
                    locale,
                    "EST. dates are estimated, not confirmed.",
                    "Дати з позначкою EST. орієнтовні, їх ще не підтверджено.",
                )
            )
        return embed

    for name, events in (
        (tr(locale, "Starts today", "Починаються сьогодні"), digest.starting_today),
        (tr(locale, "Last day", "Останній день"), digest.ending_today),
        (tr(locale, "Running", "Тривають"), digest.running),
    ):
        if events:
            value = _join_lines((_today_line(event, now, locale) for event in events), locale=locale)
            embed.add_field(name=name, value=value, inline=False)
    if digest.upcoming:
        embed.add_field(
            name=tr(locale, "Coming up", "Далі"),
            value=_join_lines(
                (
                    f"**{_day_name(day, locale)}:** " + ", ".join(_title(event, locale) for event in day_events)
                    for day, day_events in digest.upcoming
                ),
                locale=locale,
            ),
            inline=False,
        )
    pack_lines = [
        f"**{label}:** {_names(packs, locale)}"
        for label, packs in (
            (tr(locale, "New today", "Нові сьогодні"), digest.packs_starting),
            (tr(locale, "Last day", "Останній день"), digest.packs_ending),
            (tr(locale, "Also on sale", "Також у продажу"), digest.packs_running),
        )
        if packs
    ]
    if pack_lines:
        embed.add_field(name=tr(locale, "Packs", "Набори"), value=_join_lines(pack_lines, locale=locale), inline=False)
    return _fit_embed(embed, locale)


def build_week_embed(
    calendar: KingdomCalendar,
    week_start: datetime,
    now: datetime,
    *,
    locale=None,
    daily: bool = False,
    pictures: bool = False,
) -> discord.Embed:
    """A day-by-day agenda of the game week that starts on ``week_start``.

    With ``pictures`` the agenda is left out: it is shown as attached timelines. ``daily`` is
    the post of the calendar channel: it is titled by its day and opens with what happens
    today and what is ahead.
    """
    week = build_week(calendar.events, week_start)
    today = start_of_day(now).date()
    lines: list[str] = []
    if daily:
        embed = discord.Embed(
            title=_day_title(calendar.kingdom, today, locale), color=_day_color(calendar.events, now)
        )
        sentence = _today_sentence(calendar.events, now, locale)
        lines = [*([sentence] if sentence else []), *_status_lines(calendar, locale)]
    else:
        last_day = (week.end - timedelta(days=1)).date()
        embed = discord.Embed(
            title=_week_title(calendar.kingdom, week.start.date(), last_day, locale), color=EmbedColors.NEUTRAL
        )
    # Events from earlier weeks that are already over would only add noise.
    carried = [event for event in week.carried_over if not event.has_ended(now)]
    starting = [event for _, day_events in week.days for event in day_events]
    if not carried and not starting:
        lines.append(_empty_week(calendar, week.start, now, locale))
    if pictures:
        embed.description = _join_lines(lines, EMBED_DESCRIPTION_LIMIT, locale) or None
        if any(event.estimated and not event.has_ended(now) for event in (*carried, *starting)):
            embed.set_footer(
                text=tr(
                    locale,
                    "The hatched dates are estimated, not confirmed.",
                    "Заштриховані дати орієнтовні, їх ще не підтверджено.",
                )
            )
        return embed

    earlier = _agenda_lines(carried, now, week.end, locale)
    if earlier:
        if lines:
            lines.append("")
        lines += [f"**{tr(locale, 'Running from earlier', 'Почалися раніше')}**", *earlier]
    embed.description = _join_lines(lines, EMBED_DESCRIPTION_LIMIT, locale) or None
    for day, day_events in week.days:
        day_lines = _agenda_lines(day_events, now, week.end, locale)
        if day_lines:
            embed.add_field(
                name=f"{_day_name(day, locale)}{tr(locale, ' (today)', ' (сьогодні)') if day == today else ''}",
                value=_join_lines(day_lines, locale=locale),
                inline=False,
            )
    if carried or starting:
        embed.set_footer(
            text=tr(
                locale,
                "Game days (UTC). Events start at 00:00 unless a time is shown.",
                "Ігрові дні за UTC. Події починаються о 00:00, якщо не вказано іншого часу.",
            )
        )
    return _fit_embed(embed, locale)


def build_calendar_embed(
    calendar: KingdomCalendar,
    tab: str,
    now: datetime,
    *,
    locale=None,
    daily: bool = False,
    pictures: bool = False,
    transfer: NextTransfer | None = None,
) -> discord.Embed:
    if tab == TAB_TODAY:
        return build_today_embed(calendar, now, locale=locale, pictures=pictures, transfer=transfer)
    week_start = start_of_week(now) + timedelta(days=7 if tab == TAB_NEXT else 0)
    return build_week_embed(calendar, week_start, now, locale=locale, daily=daily, pictures=pictures)


# -------------------------------------------------------------------- pictures


def render_calendar_cards(calendar: KingdomCalendar, tab: str, now: datetime, extra_icons=None) -> list[bytes]:
    """PNG cards for a view. Synchronous and CPU-bound: run it in a thread."""
    if tab == TAB_WEEK:
        return card_renderer.render_week_cards(build_week(calendar.events, start_of_week(now)), now, extra_icons)
    if tab == TAB_NEXT:
        week = build_week(calendar.events, start_of_week(now) + timedelta(days=7))
        return card_renderer.render_week_cards(week, now, extra_icons, title="Next week")
    return card_renderer.render_today_cards(build_digest(calendar.events, now), now, extra_icons)


def describe_cards(calendar: KingdomCalendar, tab: str, now: datetime, locale=None) -> list[str]:
    """What a screen reader says for each picture of a view: the events on it.

    The same cards in the same order as ``render_calendar_cards`` draws them.
    """

    def described(label: str, events: Iterable[CalendarEvent]) -> str:
        names = list(dict.fromkeys(event.display_title for event in events))
        if not names:
            return ""
        left = len(names) - MAX_DESCRIBED_EVENTS
        more = tr(locale, f" and {left} more", f" і ще {left}") if left > 0 else ""
        return f"{label}: {', '.join(names[:MAX_DESCRIBED_EVENTS])}{more}."

    if tab == TAB_TODAY:
        digest = build_digest(calendar.events, now)
        today = (*digest.starting_today, *digest.ending_today, *digest.running)
        later = [event for event in digest.starting_today if event.start > now]
        later += [event for _, day_events in digest.upcoming for event in day_events]
        packs = (*digest.packs_starting, *digest.packs_ending, *digest.packs_running)
        running = described(tr(locale, "Running now", "Зараз тривають"), (event for event in today if event.is_active(now)))
        ahead = [
            described(tr(locale, "Up next", "Далі"), later),
            described(tr(locale, "Packs", "Набори"), packs),
        ]
        return [text for text in (running, " ".join(part for part in ahead if part)) if text]

    week = build_week(calendar.events, start_of_week(now) + timedelta(days=7 if tab == TAB_NEXT else 0))
    events = [event for event in week.carried_over if not event.has_ended(now)]
    events += [event for _, day_events in week.days for event in day_events]
    label, packs_label = (
        (tr(locale, "Next week", "Наступний тиждень"), tr(locale, "Packs next week", "Набори наступного тижня"))
        if tab == TAB_NEXT
        else (tr(locale, "This week", "Цей тиждень"), tr(locale, "Packs this week", "Набори цього тижня"))
    )
    described_cards = (
        described(label, (event for event in events if not event.is_pack)),
        described(packs_label, (event for event in events if event.is_pack)),
    )
    return [text for text in described_cards if text]


def card_filenames(tab: str, count: int) -> list[str]:
    return [f"calendar-{tab}-{index}.png" for index in range(1, count + 1)]


def attach_cards(embed: discord.Embed, filenames: list[str]) -> list[discord.Embed]:
    """Show each card in an embed of its own, so Discord does not shrink them into one box.

    The first card goes into ``embed``; the footer moves under the last card.
    """
    if not filenames:
        return [embed]
    embed.set_image(url=f"attachment://{filenames[0]}")
    embeds = [embed]
    for filename in filenames[1:]:
        extra = discord.Embed(color=embed.color)
        extra.set_image(url=f"attachment://{filename}")
        embeds.append(extra)
    if len(embeds) > 1:
        last = embeds[-1]
        if embed.footer.text:
            last.set_footer(text=embed.footer.text)
            embed.remove_footer()
    return embeds


def _error_words(error: Exception, kingdom: int, locale=None) -> tuple[str, str]:
    """What happened and what to do about it."""
    if isinstance(error, KingdomNotTrackedError):
        return (
            tr(
                locale,
                f"Kingdom {kingdom} is not on the event calendar",
                f"Королівства {kingdom} немає в календарі подій",
            ),
            tr(
                locale,
                "Check the number. Very new kingdoms appear on kingshot.net a little later.",
                "Перевірте номер. Зовсім нові королівства з'являються на kingshot.net трохи пізніше.",
            ),
        )
    return (
        tr(locale, "The event calendar did not load", "Календар подій не завантажився"),
        tr(
            locale,
            "kingshot.net is not answering. Try again in a minute.",
            "kingshot.net не відповідає. Спробуйте ще раз за хвилину.",
        ),
    )


def calendar_error_message(error: Exception, kingdom: int, locale=None) -> str:
    """The problem in plain text, for the chat model."""
    return "{}. {}".format(*_error_words(error, kingdom, locale))


def calendar_error_embed(error: Exception, kingdom: int, locale=None) -> discord.Embed:
    """The problem as one person sees it."""
    build = problem_embed if isinstance(error, KingdomNotTrackedError) else failure_embed
    return build(*_error_words(error, kingdom, locale))


def _banned(interaction) -> str:
    return tr(interaction, "You can't use this bot.", "Ви не можете користуватися цим ботом.")


# ----------------------------------------------------------------------- views


class CalendarTabButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"calendar:(?P<tab>today|week|next):(?P<kingdom>[0-9]{1,5})",
):
    """Button under a public calendar. The kingdom travels in the ``custom_id``, so the
    button of a post from weeks ago still opens the right calendar after a restart."""

    handler: CalendarHandler | None = None

    def __init__(self, tab: str, kingdom: int, locale=None):
        super().__init__(
            discord.ui.Button(
                label=tr(locale, *TAB_LABELS[tab]),
                style=discord.ButtonStyle.secondary,
                custom_id=f"calendar:{tab}:{kingdom}",
            )
        )
        self.tab = tab
        self.kingdom = kingdom

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match):
        del interaction, item
        return cls(match["tab"], int(match["kingdom"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        handler = type(self).handler
        if handler is None:
            await interaction.response.send_message(
                embed=failure_embed(
                    tr(interaction, "The calendar is still starting", "Календар ще запускається"),
                    tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
                ),
                ephemeral=True,
            )
            return
        try:
            await handler.send_private_panel(interaction, self.kingdom, self.tab)
        except Exception as error:
            await send_ui_error(interaction, error)


def build_digest_view(
    kingdom: int, guild_id: int | None = None, *, shown: str = TAB_TODAY, locale=None
) -> discord.ui.View:
    """Buttons under a public calendar for the views it does not show; anyone may press them.

    In a server whose kingdom this is (``guild_id``), a link to its calendar on the site
    follows (a link needs no custom_id to survive a restart)."""
    view = discord.ui.View(timeout=None)
    for tab in TAB_LABELS:
        if tab != shown:
            view.add_item(CalendarTabButton(tab, kingdom, locale))
    if guild_id is not None:
        view.add_item(site_button(open_on_site(locale), f"/s/{guild_id}/calendar"))
    return view


class CalendarView(OwnedView):
    """Somebody's private copy: Today, This week and Next week, in their language."""

    def __init__(self, handler: CalendarHandler, kingdom: int, author_id: int, tab: str = TAB_TODAY, *, locale=None):
        super().__init__(author_id, timeout=PANEL_TIMEOUT_SECONDS)
        self.handler = handler
        self.kingdom = kingdom
        self.tab = tab
        self.locale = locale
        self.tab_buttons: dict[str, discord.ui.Button] = {}
        for name, labels in TAB_LABELS.items():
            button = discord.ui.Button(label=tr(locale, *labels))
            button.callback = partial(self._open_tab, name)
            self.tab_buttons[name] = button
            self.add_item(button)
        self._mark_open_tab()

    def _mark_open_tab(self) -> None:
        for name, button in self.tab_buttons.items():
            button.disabled = name == self.tab
            button.style = discord.ButtonStyle.primary if button.disabled else discord.ButtonStyle.secondary

    async def _open_tab(self, tab: str, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        try:
            calendar = await self.handler.service.get_calendar(self.kingdom)
        except CalendarError as error:
            await interaction.followup.send(
                embed=calendar_error_embed(error, self.kingdom, interaction), ephemeral=True
            )
            return
        embeds, files = await self.handler.build_message(calendar, tab, locale=self.locale)
        self.tab = tab
        self._mark_open_tab()
        # Each press gives a private message 15 more minutes of edits: ``on_timeout`` needs the newest.
        self.message = await interaction.edit_original_response(embeds=embeds, attachments=files, view=self)


# --------------------------------------------------------------------- handler


@dataclass(frozen=True)
class UnsavedPost:
    """A calendar that is in its channel, while the database does not know it yet."""

    post: ChannelPost
    day: date
    kingdom: int


def _last_post(settings) -> ChannelPost | None:
    """Where the server's last calendar post is, as its settings remember it."""
    channel_id = getattr(settings, "calendar_post_channel_id", None)
    message_id = getattr(settings, "calendar_post_message_id", None)
    return ChannelPost(channel_id, message_id) if channel_id and message_id else None


class CalendarHandler:
    """``/calendar`` and the daily calendar post."""

    def __init__(
        self,
        calendar_service,
        bot: commands.Bot,
        *,
        guild_configuration_service=None,
        access_policy: AccessPolicy | None = None,
        now_provider=None,
        ping_service=None,
        transfer_service=None,
    ):
        self.service = calendar_service
        # The groups of the next transfer (services/transfer_service.py); None: only the countdown.
        self._transfers = transfer_service
        # Pings before calendar events (services/calendar_ping_service.py), set in ``open_pings``;
        # None in the worker, which gets no interactions.
        self.ping_service = ping_service
        self._bot = bot
        self._guild_configuration_service = guild_configuration_service
        self._access = access_policy or AccessPolicy(guild_configuration_service=guild_configuration_service)
        self._now_provider = now_provider or (lambda: datetime.now(UTC))
        self._persistent_views_registered = False
        self._post_lock = asyncio.Lock()
        self._stopping = False
        # The last post of a server while it is not saved in the database: it is not posted again
        # that day, and saving it is tried again.
        self._unsaved: dict[int, UnsavedPost] = {}
        # Posts whose place another one took: deleted once that one is saved, and tried again
        # when Discord does not answer.
        self._replaced: dict[int, list[ChannelPost]] = {}
        self._settling: asyncio.Task | None = None
        # Last reason a server's post failed, so a broken channel is logged once.
        self._post_failures: dict[int, str] = {}
        self._background_tasks: set[asyncio.Task] = set()
        self._card_cache: dict[tuple, list[bytes]] = {}
        logger.info("CalendarHandler initialized")

    def now(self) -> datetime:
        return self._now_provider()

    # ------------------------------------------------------------- pictures

    async def render_cards(self, calendar: KingdomCalendar, tab: str, now: datetime) -> list[bytes]:
        """The view as PNG cards, or an empty list when they cannot be drawn."""
        key = (calendar.kingdom, calendar.fetched_at, tab, now.replace(second=0, microsecond=0))
        cached = self._card_cache.get(key)
        if cached is not None:
            return cached
        try:
            missing = await asyncio.to_thread(card_renderer.missing_icon_keys, calendar.events)
            loader = getattr(self.service, "get_event_icons", None)
            extra_icons = await loader(missing) if missing and loader is not None else None
            cards = await asyncio.to_thread(render_calendar_cards, calendar, tab, now, extra_icons)
        except Exception:
            logger.warning("Could not draw the %s calendar of kingdom %s", tab, calendar.kingdom, exc_info=True)
            return []
        while len(self._card_cache) >= CARD_CACHE_SIZE:
            self._card_cache.pop(next(iter(self._card_cache)))
        self._card_cache[key] = cards
        return cards

    async def build_message(
        self,
        calendar: KingdomCalendar,
        tab: str = TAB_TODAY,
        *,
        now: datetime | None = None,
        locale=None,
        daily: bool = False,
        pictures: bool = True,
    ) -> tuple[list[discord.Embed], list[discord.File]]:
        """Embeds and attachments for a view: picture cards, or text when there are none.

        The words are in ``locale``; the pictures and the names of the events are in English.
        """
        now = now or self.now()
        cards = await self.render_cards(calendar, tab, now) if pictures else []
        transfer = None
        if self._transfers is not None and tab == TAB_TODAY:
            transfer = await self._transfers.beside(calendar.kingdom, calendar.transfer, places=False)
        embed = build_calendar_embed(
            calendar, tab, now, locale=locale, daily=daily, pictures=bool(cards), transfer=transfer
        )
        filenames = card_filenames(tab, len(cards))
        described = describe_cards(calendar, tab, now, locale)
        if len(described) != len(cards):
            described = [embed.title] * len(cards)
        files = [card_file(*card) for card in zip(cards, filenames, described)]
        return attach_cards(embed, filenames), files

    # ------------------------------------------------------------ commands

    def register_commands(self) -> None:
        @self._bot.tree.command(
            name="calendar",
            description="Kingdom event calendar: what is on today, this week and next week",
        )
        @app_commands.describe(kingdom="Kingdom number. Leave empty to use this server's kingdom")
        @app_commands.checks.cooldown(4, 30.0)
        async def calendar(
            interaction: discord.Interaction,
            kingdom: app_commands.Range[int, 1, MAX_KINGDOM_NUMBER] | None = None,
        ):
            await self._handle_calendar(interaction, kingdom)

    def register_persistent_views(self) -> None:
        """Make the buttons of calendars posted earlier work again (call once, on ready)."""
        add_dynamic_items = getattr(self._bot, "add_dynamic_items", None)
        if self._persistent_views_registered or not callable(add_dynamic_items):
            return
        CalendarTabButton.handler = self
        add_dynamic_items(CalendarTabButton)
        self._persistent_views_registered = True

    async def _handle_calendar(self, interaction: discord.Interaction, kingdom: int | None = None) -> None:
        """Post today's calendar; it is public, so in English like every command's public answer."""
        kingdom, reply = await defer_for_kingdom(
            interaction,
            kingdom,
            self._guild_configuration_service,
            command="calendar",
            receipt=tr(interaction, "Calendar ready.", "Календар готовий."),
            rerun=self._handle_calendar,
        )
        if reply is None:
            return
        guild_id = interaction_guild_id(interaction)
        try:
            calendar = await self.service.get_calendar(kingdom)
            embeds, files = await self.build_message(calendar)
        except CalendarError as error:
            await reply.fail(calendar_error_embed(error, kingdom, interaction))
            return
        except Exception as error:
            await send_ui_error(interaction, error)
            return
        # The site shows the calendar of the server's own kingdom only.
        own = reply.from_settings or await server_kingdom(self._guild_configuration_service, guild_id) == kingdom
        await reply.send(embeds=embeds, files=files, view=build_digest_view(kingdom, guild_id if own else None))

    async def send_private_panel(self, interaction: discord.Interaction, kingdom: int, tab: str = TAB_TODAY) -> None:
        """Open a private copy of the calendar for whoever pressed a button."""
        if self._access.is_banned(interaction.user.id):
            await send_denied(interaction, _banned(interaction))
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            calendar = await self.service.get_calendar(kingdom)
        except CalendarError as error:
            await interaction.followup.send(embed=calendar_error_embed(error, kingdom, interaction), ephemeral=True)
            return
        locale = locale_of(interaction)
        view = CalendarView(self, kingdom, interaction.user.id, tab, locale=locale)
        embeds, files = await self.build_message(calendar, tab, locale=locale)
        view.message = await interaction.followup.send(
            embeds=embeds, files=files, view=view, ephemeral=True, wait=True
        )

    async def open_pings(self, interaction: discord.Interaction) -> None:
        """**Event pings**: the server's pings before calendar events."""
        if self._access.is_banned(interaction.user.id):
            await send_denied(interaction, _banned(interaction))
            return
        try:
            await open_ping_panel(
                interaction,
                service=self.ping_service,
                access=self._access,
                guild_configuration_service=self._guild_configuration_service,
            )
        except Exception as error:
            await send_ui_error(interaction, error)

    # ---------------------------------------------------------- daily post

    async def verify_kingdom(self, kingdom: int) -> None:
        """Raise ``CalendarError`` when the kingdom's calendar cannot be loaded."""
        await self.service.get_calendar(kingdom)

    def next_post_time(self, now: datetime | None = None) -> datetime:
        now = (now or self.now()).astimezone(UTC)
        today = datetime.combine(now.date(), DAILY_POST_TIME)
        return today if now < today else today + timedelta(days=1)

    async def _current_settings(self, guild_id: int):
        """The server's settings as they are in the database now.

        The bot (after a change in ``/settings``) and the worker (every day) both post and
        remember the post there, each with a cache of its own.
        """
        self._guild_configuration_service.invalidate(guild_id)
        return await self._guild_configuration_service.get_settings(guild_id)

    async def post_now(self, guild_id: int) -> tuple[bool, str]:
        """Post the calendar of one server right away (after its settings changed).

        Returns whether it was posted and a sentence for the manager. The day counts as
        posted, so the scheduled post does not repeat it a few hours later.
        """
        async with self._post_lock:
            try:
                settings = await self._current_settings(guild_id)
            except Exception:
                logger.warning("Could not load calendar settings for guild %s", guild_id, exc_info=True)
                return False, "Could not post the calendar right now. I will retry shortly."
            channel_id = getattr(settings, "calendar_channel_id", None)
            if not channel_id or not getattr(settings, "kingdom_id", None):
                return False, "Pick both a calendar channel and a kingdom to start the daily post."
            problem = await self._replace_post(settings, self.now().astimezone(UTC))
        if problem:
            return False, f"Could not post the calendar: {problem}"
        return True, f"Posted the calendar in <#{channel_id}>."

    def _is_due(self, settings, today: date) -> bool:
        """Whether the server has a calendar channel and a kingdom, and no post of ``today`` yet."""
        if not getattr(settings, "calendar_channel_id", None) or not getattr(settings, "kingdom_id", None):
            return False
        if getattr(settings, "calendar_last_posted_on", None) == today:
            return False
        unsaved = self._unsaved.get(settings.guild_id)
        return unsaved is None or unsaved.day != today

    async def post_due_digests(self, now: datetime | None = None) -> int:
        """Post the calendar to every server that is due. Returns how many were posted."""
        if self._guild_configuration_service is None:
            return 0
        # First what the last pass could not save: until then a restart would post it again.
        await self._settle_all()
        now = (now or self.now()).astimezone(UTC)
        if now.timetz() < DAILY_POST_TIME:
            return 0
        today = now.date()
        connected = {guild.id for guild in getattr(self._bot, "guilds", None) or ()}
        posted = 0
        async with self._post_lock:
            for listed in await self._guild_configuration_service.list_all():
                guild_id = listed.guild_id
                if guild_id not in connected or not self._is_due(listed, today):
                    continue
                if self._stopping:
                    break
                try:
                    # Again, just before its turn: the bot may have posted since the list was read.
                    settings = await self._current_settings(guild_id)
                    if not self._is_due(settings, today):
                        continue
                    if await self._replace_post(settings, now) is None:
                        posted += 1
                except Exception:
                    logger.exception("The daily calendar for guild %s failed; the others go on", guild_id)
        return posted

    async def _replace_post(self, settings, now: datetime) -> str | None:
        """Post the calendar, save where it is, then delete the post before it.

        Returns the problem, or None when it was posted. A post that could not be made or
        saved leaves the one before it where it is.
        """
        guild_id, channel_id, kingdom = settings.guild_id, settings.calendar_channel_id, settings.kingdom_id
        seen = _last_post(settings)
        # The same number for every attempt to put this calendar in the place of that post, here
        # and in the other process: when Discord posted it but the answer was lost, or both
        # post at once, there is one message. After a post it is another number, because Discord
        # would answer with a message that may be deleted by then.
        nonce = send_nonce("calendar", guild_id, now.date(), channel_id, kingdom, seen and seen.message_id)
        message_id, problem = await self._send_post(settings, now, nonce)
        if problem is not None:
            if self._post_failures.get(guild_id) != problem:
                logger.warning("Daily calendar for guild %s was not posted: %s", guild_id, problem)
            self._post_failures[guild_id] = problem
            return problem
        self._post_failures.pop(guild_id, None)
        if (earlier := self._unsaved.get(guild_id)) is not None:
            self._replaced.setdefault(guild_id, []).append(earlier.post)
        self._unsaved[guild_id] = UnsavedPost(ChannelPost(channel_id, message_id), now.date(), kingdom)
        await self._settle(guild_id)
        self._settle_later()
        return None

    async def _settle(self, guild_id: int) -> None:
        """Save the server's last post, then delete the ones it took the place of. What fails
        stays for the next call."""
        unsaved, replaced = self._unsaved.get(guild_id), self._replaced.get(guild_id, [])
        if unsaved is not None:
            try:
                before = _last_post(await self._current_settings(guild_id))
                if before is not None and before not in replaced:
                    # Kept here before it is replaced there: the database may do that and its
                    # answer be lost, and then nothing else would know this post.
                    replaced = self._replaced[guild_id] = [before, *replaced]
                kept = await self._guild_configuration_service.record_calendar_post(
                    guild_id, post=unsaved.post, replaces=before, day=unsaved.day, kingdom=unsaved.kingdom
                )
            except Exception:
                logger.warning("Could not record the calendar post for guild %s", guild_id, exc_info=True)
                return
            del self._unsaved[guild_id]
            # The other process may have posted meanwhile: one of the two posts goes, which may
            # be this one.
            replaced = self._replaced[guild_id] = [post for post in (*replaced, unsaved.post) if post != kept]
        left = [post for post in dict.fromkeys(replaced) if not await self._delete_post(guild_id, post)]
        if left:
            self._replaced[guild_id] = left
        else:
            self._replaced.pop(guild_id, None)

    async def _settle_all(self) -> None:
        async with self._post_lock:
            for guild_id in {*self._unsaved, *self._replaced}:
                try:
                    await self._settle(guild_id)
                except Exception:
                    logger.exception("The last calendar post of guild %s is not settled; the others go on", guild_id)

    def _settle_later(self) -> None:
        """Try again in the background while something is left: the bot has no daily pass."""
        if self._stopping or not (self._unsaved or self._replaced):
            return
        if self._settling is None or self._settling.done():
            self._settling = asyncio.create_task(self._settle_until_done())

    async def _settle_until_done(self) -> None:
        delay = SETTLE_AGAIN_SECONDS
        while self._unsaved or self._replaced:
            await asyncio.sleep(delay)
            await self._settle_all()
            delay = min(delay * 2, SETTLE_AGAIN_AT_MOST_SECONDS)

    async def _send_post(self, settings, now: datetime, nonce: int | None) -> tuple[int | None, str | None]:
        """Send the calendar to the server's channel: the message's id, or what went wrong."""
        guild_id, channel_id, kingdom = settings.guild_id, settings.calendar_channel_id, settings.kingdom_id
        try:
            calendar = await self.service.get_calendar(kingdom)
        except KingdomNotTrackedError:
            return None, f"kingdom {kingdom} is not on the kingshot.net calendar."
        except CalendarError:
            return None, "kingshot.net is not answering right now; I will retry shortly."
        locale = post_locale(settings)
        try:
            channel = self._bot.get_channel(channel_id) or await self._bot.fetch_channel(channel_id)
            channel_guild_id = getattr(getattr(channel, "guild", None), "id", None)
            if channel_guild_id is not None and channel_guild_id != guild_id:
                return None, "the calendar channel belongs to another server."

            async def send() -> discord.Message:
                # Without Attach Files the pictures would make Discord reject the whole post.
                embeds, files = await self.build_message(
                    calendar, TAB_WEEK, now=now, locale=locale, daily=True, pictures=bot_can_attach(channel)
                )
                return await channel.send(
                    embeds=embeds,
                    files=files,
                    view=build_digest_view(kingdom, guild_id, shown=TAB_WEEK, locale=locale),
                    allowed_mentions=discord.AllowedMentions.none(),
                    nonce=nonce,
                )

            try:
                message = await send()
            except (TimeoutError, aiohttp.ClientError, OSError):
                # Discord may have posted it and only the answer was lost. Asked again at once it
                # answers with that message; at the next pass it may have forgotten the nonce.
                message = await send()
        except discord.NotFound:
            return None, "the calendar channel no longer exists."
        except discord.Forbidden:
            return None, f"I need View Channel, Send Messages and Embed Links in <#{channel_id}>."
        except discord.HTTPException as error:
            return None, f"Discord rejected the message ({error.status})."
        except (TimeoutError, aiohttp.ClientError, OSError):
            return None, "Discord could not be reached; I will retry shortly."
        return getattr(message, "id", None), None

    async def _delete_post(self, guild_id: int, post: ChannelPost) -> bool:
        """Delete an earlier post. False when Discord failed and it is worth another try; one the
        bot may not delete (it does not see the channel any more) stays."""
        try:
            await self._bot.get_partial_messageable(post.channel_id).get_partial_message(post.message_id).delete()
        except discord.NotFound:
            pass  # somebody deleted it, or its channel
        except discord.HTTPException as error:
            logger.warning("Could not delete the previous calendar post of guild %s: %s", guild_id, error)
            return error.status < 500 and error.status != 429
        except (TimeoutError, aiohttp.ClientError, OSError) as error:
            logger.warning("Could not delete the previous calendar post of guild %s: %s", guild_id, error)
            return False
        return True

    def _run_in_background(self, coroutine) -> None:
        task = asyncio.create_task(coroutine)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _run_due_pass(self) -> None:
        try:
            posted = await self.post_due_digests()
            if posted:
                logger.info("Posted the daily calendar in %s server(s)", posted)
        except Exception:
            logger.exception("Posting daily calendars failed")

    def start_daily_task(self) -> None:
        if self._daily_loop.is_running():
            return
        self._daily_loop.start()
        # The loop first wakes on the next ten-minute mark; catch up right away after a restart.
        self._run_in_background(self._run_due_pass())
        logger.info("Daily calendar task started (posts at %s UTC)", f"{DAILY_POST_TIME:%H:%M}")

    def stop_daily_task(self) -> None:
        if self._daily_loop.is_running():
            self._daily_loop.cancel()

    async def shutdown(self, timeout: float = 10.0) -> None:
        """Stop the daily posts, letting the one being sent be recorded: cut off between the
        two, it would be posted again after the restart. A post that could not be recorded
        before gets one more try, because only this process knows it."""
        self._stopping = True
        if self._settling is not None:
            self._settling.cancel()
        try:
            async with asyncio.timeout(timeout):
                await self._settle_all()
        except TimeoutError:
            logger.warning("A daily calendar was still being posted at shutdown")
        self.stop_daily_task()

    def is_daily_post_running(self) -> bool:
        return self._daily_loop.is_running()

    @tasks.loop(time=_TICK_TIMES)
    async def _daily_loop(self):
        await self._run_due_pass()

    @_daily_loop.before_loop
    async def _before_daily_loop(self):
        await self._bot.wait_until_ready()
