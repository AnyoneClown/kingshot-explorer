"""The **Event pings** panel: a server manager picks calendar events, a channel, how early and
whom to mention; the bot pings before each start (``services/calendar_ping_service.py``).

Its button is on the ``/reminders`` panel, where managers look for pings, like the
web site's Reminders page. ``/settings`` says whether the pings are on and points here: with these menus too it would go over the 40
components Discord allows in a message. Members who press the button see what the server is
pinged about, without the controls.

The panel is a private message made of components, each control under its own heading. Nothing
in it saves but **Save**: the Bear Trap form only fills the panel.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, UTC
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Any
from collections.abc import Iterable

import discord

from handlers.calendar_ping_post import build_post, parse_details
from handlers.command_mentions import mention
from handlers.form_again import FORM_TIMEOUT_SECONDS, FormAgainView, offer_form_again
from handlers.i18n import locale_of, plural_uk, tr
from handlers.permissions import AccessPolicy, interaction_guild_id
from handlers.reminder_texts import mentioned, ping_problem, ping_warning
from handlers.ui import EmbedColors, OwnedLayout, edit_panel_message, failure_embed, problem_embed
from services.calendar_ping_service import (
    BEAR_TRAP_EVERY,
    BEAR_TRAPS,
    DEFAULT_LEAD,
    LEAD_CHOICES,
    BearTrap,
    BearTrapTooFar,
    CalendarPingService,
    EventChoice,
    PingSettings,
    PlannedPing,
    bear_trap_of,
    bear_trap_slot,
    check_ping_settings,
    event_choices,
    first_ping,
    parse_bear_trap_time,
    title_of_slot,
)
from services.guild_configuration_service import DEFAULT_TIME_ZONE, canonical_time_zone
from services.kingshot_calendar_service import KingdomCalendar
from services.reminder_rules import NO_PING
from services.translation_languages import post_locale

logger = logging.getLogger(__name__)

# A private message can be changed for 15 minutes only.
PANEL_TIMEOUT_SECONDS = 840.0
_TEXT_CHANNEL_TYPES = [discord.ChannelType.text, discord.ChannelType.news]
PINGS_BUTTON_ID = "calendar:pings"


# --- what the pings are, in words ----------------------------------------------------------


def event_names(slots: Iterable[str], choices: dict[str, EventChoice], locale=None) -> str:
    """``Bear Trap 1 and 2, Castle Battle``: the chosen events, the traps first."""
    slots = list(slots)
    traps = sorted(trap for trap in map(bear_trap_of, slots) if trap is not None)
    names = ["Bear Trap " + tr(locale, " and ", " і ").join(map(str, traps))] if traps else []
    names += [
        choices[slot].title if slot in choices else title_of_slot(slot)
        for slot in slots
        if bear_trap_of(slot) is None
    ]
    text = ", ".join(names)
    return text if len(text) <= 1000 else text[:999] + "…"


def _zone(time_zone: str | None) -> ZoneInfo | None:
    """The server's time zone, or None for UTC (nothing to convert) or a name Python lacks."""
    if not time_zone or time_zone == "UTC":
        return None
    try:
        return ZoneInfo(time_zone)
    except (ZoneInfoNotFoundError, ValueError):
        return None


def utc_offset_note(time_zone: str | None, now: datetime) -> str:
    """``Europe/Kyiv = UTC+2``: how the server's clock, where reminders are typed, stands to
    the game's (Bear Trap times are game time). Empty for a server on UTC."""
    zone = _zone(time_zone)
    if zone is None:
        return ""
    offset = now.astimezone(zone).utcoffset() or timedelta(0)
    minutes = int(offset.total_seconds() // 60)
    sign = "+" if minutes >= 0 else "−"
    hours, rest = divmod(abs(minutes), 60)
    return f"{time_zone} = UTC{sign}{hours}" + (f":{rest:02d}" if rest else "")


def bear_trap_lines(traps: Iterable[BearTrap], now: datetime, locale=None) -> str:
    """The traps' times in game time, which is how they are typed, and the next opening of each
    in the reader's own time: the day it falls on is half of what was typed."""
    traps = sorted(traps, key=lambda trap: trap.trap)
    if not traps:
        return tr(locale, "No times yet.", "Часу ще не вказано.")
    joined = tr(locale, " and ", " і ")
    days = BEAR_TRAP_EVERY.days
    clocks = joined.join(f"{trap.start.astimezone(UTC):%H:%M}" for trap in traps)
    if len(traps) == 1:
        clocks = tr(locale, f"{traps[0].title} at {clocks}", f"{traps[0].title} о {clocks}")
    every = tr(locale, f"every {days} days", f"кожні {plural_uk(days, 'день', 'дні', 'днів')}")
    openings = joined.join(f"<t:{int(trap.next_start(now).timestamp())}:f>" for trap in traps)
    return f"{clocks} UTC, {every}\n" + tr(locale, f"Next: {openings}", f"Наступні: {openings}" if len(traps) > 1 else f"Наступна: {openings}")


def _ping_names(ping: PlannedPing) -> str:
    text = ", ".join(occurrence.title for occurrence in ping.occurrences)
    return text if len(text) <= 300 else text[:299] + "…"


def _moment(ping: PlannedPing) -> str:
    return f"<t:{int(ping.reminder_time.timestamp())}:F>"


def _no_next_ping(locale, *, calendar_missing: bool) -> str:
    """Why no next ping is named although the pings are on."""
    if calendar_missing:
        return tr(
            locale,
            "The calendar did not load, so the next ping is not known.",
            "Календар не завантажився, тож наступне сповіщення невідоме.",
        )
    # About the pings, not the events: one may start soon whose ping went out or was cancelled.
    return tr(locale, "No pings in the next two weeks.", "Найближчі два тижні сповіщень не буде.")


def _calendar_missing(settings: PingSettings, calendar: KingdomCalendar | None) -> bool:
    return calendar is None and any(bear_trap_of(slot) is None for slot in settings.events)


def describe_settings(
    settings: PingSettings | None,
    choices: dict[str, EventChoice],
    guild: Any,
    upcoming: PlannedPing | None = None,
    now: datetime | None = None,
    *,
    calendar_missing: bool = False,
    locale=None,
) -> discord.Embed:
    """What the server is pinged about, for a member who asks (privately, in ``locale``)."""
    on = settings is not None and settings.enabled
    embed = discord.Embed(
        title=tr(locale, "Event pings", "Сповіщення про події"),
        color=EmbedColors.INFO if on else EmbedColors.NEUTRAL,
    )
    if not on:
        embed.description = tr(
            locale, "Off. A server manager can turn them on.", "Вимкнено. Увімкнути їх може менеджер сервера."
        )
        return embed
    whom = mentioned(settings.targets, guild, locale)
    minutes = settings.lead_minutes
    lines = [
        tr(
            locale,
            f"In <#{settings.channel_id}>, {minutes} min before each start, "
            + (f"mentions {whom}." if whom else "mentions nobody."),
            f"У <#{settings.channel_id}>, за {minutes} хв до початку, "
            + (f"згадує {whom}." if whom else "нікого не згадує."),
        ),
        (
            tr(
                locale,
                f"Next ping {_moment(upcoming)}: {_ping_names(upcoming)}",
                f"Наступне {_moment(upcoming)}: {_ping_names(upcoming)}",
            )
            if upcoming is not None
            else _no_next_ping(locale, calendar_missing=calendar_missing)
        ),
    ]
    embed.description = "\n".join(lines)
    embed.add_field(name=tr(locale, "Events", "Події"), value=event_names(settings.events, choices, locale), inline=False)
    traps = [trap for trap in settings.bear_traps if trap.slot in settings.events]
    if traps:
        embed.add_field(name="Bear Trap", value=bear_trap_lines(traps, now or datetime.now(UTC), locale), inline=False)
    return embed


# --- the Bear Trap form --------------------------------------------------------------------


class BearTrapModal(discord.ui.Modal, title="Bear Trap times"):
    """The next opening of each trap, in game time (UTC); an empty field is a trap without pings.

    ``typed`` are the values of a form that could not be read: it opens again with them.
    """

    def __init__(self, view: CalendarPingView, typed: dict[int, str] | None = None):
        super().__init__(timeout=FORM_TIMEOUT_SECONDS, title=tr(view.locale, "Bear Trap times", "Час Bear Trap"))
        self.view = view
        # The problem this form was opened again from.
        self.reopened: FormAgainView | None = None
        now = view.service.now()
        self.tomorrow = now.astimezone(UTC) + timedelta(days=1)
        if typed is None:
            typed = {trap.trap: f"{trap.next_start(now):%Y-%m-%d %H:%M}" for trap in view.bear_traps}
        # The form takes game time (UTC) only, while reminders are typed on the server's clock:
        # the hint says how the two stand (the label has no room, Discord allows 45 characters).
        offset = utc_offset_note(view.time_zone, now)
        self.inputs: dict[int, discord.ui.TextInput] = {}
        for number in BEAR_TRAPS:
            field = discord.ui.TextInput(
                placeholder=(
                    tr(
                        view.locale,
                        f"19:30 or {self.tomorrow:%d.%m} 19:30. Empty: no pings.",
                        f"19:30 або {self.tomorrow:%d.%m} 19:30. Порожньо: без сповіщень.",
                    )
                    + (f" {offset}" if offset else "")
                )[:100],
                default=typed.get(number) or None,
                required=False,
                max_length=20,
            )
            self.inputs[number] = field
            self.add_item(
                discord.ui.Label(
                    text=tr(
                        view.locale,
                        f"Bear Trap {number}: next opening (UTC, game time)",
                        f"Bear Trap {number}: наступне відкриття (UTC)",
                    ),
                    component=field,
                )
            )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        now = self.view.service.now()
        traps: list[BearTrap] = []
        unreadable, too_far = [], []
        for number, field in self.inputs.items():
            try:
                start = parse_bear_trap_time(field.value, now)
            except BearTrapTooFar:
                too_far.append(field.value.strip())
            except ValueError:
                unreadable.append(field.value.strip())
            else:
                if start is not None:
                    traps.append(BearTrap(number, start))
        if unreadable or too_far:
            await self._explain(interaction, unreadable, too_far)
            return
        self.view.set_bear_traps(traps)
        await self.view.show(interaction, from_problem=self.reopened)

    async def _explain(self, interaction: discord.Interaction, unreadable: list[str], too_far: list[str]) -> None:
        """Say which time is wrong, with the form as it was typed one press away."""
        if unreadable:
            values = tr(interaction, "” and “", "» і «").join(unreadable)
            title = tr(interaction, f"I can't read the time “{values}”", f"Не вдалося прочитати час «{values}»")
            day = self.tomorrow
            text = tr(
                interaction,
                f"Write 19:30, {day:%d.%m} 19:30 or {day:%Y-%m-%d} 19:30, in game time (UTC).",
                f"Напишіть 19:30, {day:%d.%m} 19:30 або {day:%Y-%m-%d} 19:30, за ігровим часом (UTC).",
            )
        else:
            title = tr(interaction, "That opening is too far away", "Це відкриття надто далеко")
            text = tr(interaction, "Give the nearest one.", "Вкажіть найближче.")
        typed = {number: field.value for number, field in self.inputs.items()}
        await offer_form_again(
            interaction,
            title=title,
            text=text,
            label=tr(interaction, "Fix the time", "Виправити час"),
            make_form=lambda: BearTrapModal(self.view, typed),
            reopened=self.reopened,
        )

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await self.view.on_error(interaction, error, self.view.bear_button)


# --- the panel -----------------------------------------------------------------------------


class CalendarPingView(OwnedLayout):
    """A manager's private panel: Bear Trap times, events, channel, minutes before, whom to
    mention; Save, Preview, Turn off.

    The controls are made once and keep their ids, so a press that arrives while the panel is
    being redrawn still finds its control; ``build`` puts them in place around fresh text.
    """

    def __init__(
        self,
        service: CalendarPingService,
        access: AccessPolicy,
        *,
        author_id: int,
        guild: Any,
        calendar: KingdomCalendar | None,
        settings: PingSettings | None,
        default_channel_id: int | None,
        time_zone: str,
        posts_in: str = "en",
        locale=None,
        on_saved=None,
    ):
        super().__init__(author_id, timeout=PANEL_TIMEOUT_SECONDS, locale=locale)
        # Awaited after a change is saved: the panel of ``/settings`` says what the pings are now.
        self._on_saved = on_saved
        self.service = service
        self.access = access
        self.guild = guild
        self.time_zone = time_zone
        # The language of the server's posts, for the preview.
        self.posts_in = posts_in
        self.settings = settings
        self.calendar = calendar
        # What the last press did, said once instead of whether the pings are on.
        self._said: list[str] = []
        self.bear_traps: list[BearTrap] = list(settings.bear_traps) if settings is not None else []
        keep = settings.events if settings is not None else ()
        self._offer(keep)
        self.events: list[str] = [slot for slot in keep if slot in self.choices_by_slot]
        self.channel_id = settings.channel_id if settings is not None else default_channel_id
        self.lead = settings.lead_minutes if settings is not None else DEFAULT_LEAD
        self.role_id = settings.role_id if settings is not None else None
        # Without a role the pings mention @everyone, or nobody.
        self.nobody = self._saved_nobody()
        self._make_controls()

    def _saved_nobody(self) -> bool:
        saved = self.settings
        return saved is not None and saved.role_id is None and saved.mentions_nobody

    def _make_controls(self) -> None:
        locale = self.locale

        def button(pressed, label: str, style=discord.ButtonStyle.secondary) -> discord.ui.Button:
            made = discord.ui.Button(label=label, style=style)
            made.callback = pressed
            return made

        def menu(made, picked):
            made.callback = picked
            return made

        self.bear_button = button(self._ask_bear_traps, tr(locale, "Change times", "Змінити час"))
        self.event_select = menu(
            discord.ui.Select(placeholder=tr(locale, "Choose events", "Оберіть події"), min_values=0), self._pick_events
        )
        self.channel_select = menu(
            discord.ui.ChannelSelect(
                channel_types=_TEXT_CHANNEL_TYPES, placeholder=tr(locale, "Choose a channel", "Оберіть канал")
            ),
            self._pick_channel,
        )
        self.lead_select = menu(discord.ui.Select(), self._pick_lead)
        self.role_select = menu(
            discord.ui.RoleSelect(placeholder=tr(locale, "Nobody", "Нікого"), min_values=0), self._pick_role
        )
        self.save_button = button(self._save, tr(locale, "Save", "Зберегти"), discord.ButtonStyle.primary)
        self.preview_button = button(self._preview, tr(locale, "Preview", "Перегляд"))
        self.off_button = button(self._turn_off, tr(locale, "Turn off", "Вимкнути"))

    # --- the choice ---------------------------------------------------------------------

    def _offer(self, keep: Iterable[str]) -> None:
        self.choices = event_choices(self.calendar, self.service.now(), keep, self.bear_traps)
        self.choices_by_slot = {choice.slot: choice for choice in self.choices}

    def set_bear_traps(self, traps: list[BearTrap]) -> None:
        """New trap times: a trap that got a time is picked, one that lost it is dropped."""
        before = {trap.trap for trap in self.bear_traps}
        self.bear_traps = sorted(traps, key=lambda trap: trap.trap)
        after = {trap.trap for trap in self.bear_traps}
        events = [slot for slot in self.events if bear_trap_of(slot) is None or bear_trap_of(slot) in after]
        events = [bear_trap_slot(trap) for trap in sorted(after - before)] + events
        self._offer(events)
        self.events = [slot for slot in events if slot in self.choices_by_slot]

    def _trap_openings(self, traps: Iterable[BearTrap]) -> list[tuple[int, datetime]]:
        """The same whichever opening of a trap was typed: all of them are two days apart."""
        now = self.service.now()
        return sorted((trap.trap, trap.next_start(now)) for trap in traps)

    def _dirty(self) -> bool:
        saved = self.settings
        if saved is None:
            return bool(self.events or self.bear_traps)
        return (
            set(saved.events) != set(self.events)
            or saved.channel_id != self.channel_id
            or saved.lead_minutes != self.lead
            or saved.role_id != self.role_id
            or self._saved_nobody() != self.nobody
            or self._trap_openings(saved.bear_traps) != self._trap_openings(self.bear_traps)
        )

    # --- drawing ------------------------------------------------------------------------

    def _option_note(self, choice: EventChoice) -> str:
        """When an event starts, on the server's clock: a menu shows no ``<t:…>``."""
        locale = self.locale
        if choice.next_start is not None:
            start = choice.next_start.astimezone(_zone(self.time_zone) or UTC)
            clock = f"{start:%H:%M} {self.time_zone if _zone(self.time_zone) else 'UTC'}"
            return tr(locale, f"Next: {start:%a %d %b}, {clock}", f"Наступна: {start:%d.%m}, {clock}")[:100]
        if choice.running:
            return tr(locale, "Running now", "Триває зараз")
        return tr(locale, "Not on the calendar right now", "Зараз немає в календарі")

    def _sync(self) -> None:
        """What the controls show: the choice as it stands."""
        locale = self.locale
        self.event_select.options = [
            discord.SelectOption(
                label=choice.title[:100],
                value=choice.slot,
                description=self._option_note(choice),
                default=choice.slot in self.events,
            )
            for choice in self.choices
        ] or [discord.SelectOption(label="-", value="none")]
        self.event_select.max_values = max(1, len(self.choices))
        self.event_select.disabled = not self.choices
        self.lead_select.options = [
            discord.SelectOption(
                label=tr(locale, f"{minutes} minutes", f"{minutes} хвилин"),
                value=str(minutes),
                default=minutes == self.lead,
            )
            for minutes in LEAD_CHOICES
        ]
        # Only what the menus can hold: a deleted channel or role as a default would make
        # Discord refuse the whole panel.
        channel = self.guild.get_channel(self.channel_id) if self.channel_id else None
        self.channel_select.default_values = (
            [discord.SelectDefaultValue(id=channel.id, type=discord.SelectDefaultValueType.channel)] if channel else []
        )
        role_id = self.guild.id if self.role_id is None and not self.nobody else self.role_id
        known = {role.id for role in getattr(self.guild, "roles", None) or ()} | {self.guild.id}
        self.role_select.default_values = (
            [discord.SelectDefaultValue(id=role_id, type=discord.SelectDefaultValueType.role)] if role_id in known else []
        )
        enabled = self.settings is not None and self.settings.enabled
        self.save_button.disabled = not self.events and not self._dirty()
        self.preview_button.disabled = not self.events
        self.off_button.disabled = not enabled

    async def _next_ping(self) -> PlannedPing | None:
        return await self.service.next_ping(self.settings, self.calendar, self.time_zone)

    async def _state_line(self) -> str:
        """Whether the pings are on and which comes next."""
        locale, saved = self.locale, self.settings
        if saved is None or not saved.enabled:
            off = tr(locale, "Off.", "Вимкнено.")
            return off if self.events else off + tr(locale, " Choose the events first.", " Спершу оберіть події.")
        ping = await self._next_ping()
        if ping is None:
            return tr(locale, "On. ", "Увімкнено. ") + _no_next_ping(
                locale, calendar_missing=_calendar_missing(saved, self.calendar)
            )
        return tr(
            locale,
            f"On, next ping {_moment(ping)}: {_ping_names(ping)}",
            f"Увімкнено, наступне {_moment(ping)}: {_ping_names(ping)}",
        )

    def _unsaved_line(self) -> str | None:
        """What **Save** would change to: said until it is pressed."""
        locale = self.locale
        if not self._dirty():
            return None
        if not self.events:
            if self.settings is not None and self.settings.enabled:
                return tr(
                    locale,
                    "Not saved yet: no events, so saving turns the pings off.",
                    "Ще не збережено: жодної події, тож збереження вимкне сповіщення.",
                )
            return tr(locale, "Not saved yet: no events chosen.", "Ще не збережено: подій не обрано.")
        whom = mentioned(self._wanted(), self.guild, locale) or tr(locale, "nobody mentioned", "без згадки")
        parts = [
            event_names(self.events, self.choices_by_slot, locale),
            f"<#{self.channel_id}>" if self.channel_id else tr(locale, "no channel", "без каналу"),
            tr(locale, f"{self.lead} min before", f"за {self.lead} хв"),
            whom,
        ]
        return tr(locale, "Not saved yet: ", "Ще не збережено: ") + ", ".join(parts)

    def _wanted(self) -> list[str]:
        """Whom the choice asks to mention, as a reminder stores it."""
        if self.role_id is not None:
            return [str(self.role_id)]
        return [NO_PING if self.nobody else "everyone"]

    def _events_heading(self) -> str:
        locale = self.locale
        heading = "**" + tr(locale, "Events", "Події") + "**"
        if self.calendar is None:
            return heading + "\n" + tr(
                locale,
                "The calendar did not load, so only the events chosen before are offered. Open the panel again in a minute.",
                "Календар не завантажився, тож пропонуються лише обрані раніше події. Відкрийте панель знову за хвилину.",
            )
        if not self.choices:
            return heading + "\n" + tr(locale, "The calendar has no events now.", "Зараз у календарі немає подій.")
        return heading

    def _role_heading(self) -> str:
        locale, saved = self.locale, self.settings
        heading = "**" + tr(locale, "Who to mention", "Кого згадати") + "**"
        # Whoever saved it may not mention that role there: the menu shows a role nobody hears.
        if saved is not None and saved.enabled and saved.mentions_nobody and saved.role_id == self.role_id is not None:
            heading += "\n" + tr(
                locale,
                "Nobody is mentioned now: whoever saved this may not mention that role there.",
                "Зараз нікого не згадано: той, хто це зберіг, не може згадувати там цю роль.",
            )
        return heading

    async def build(self) -> None:
        """Lay the panel out for the choice as it stands."""
        self._sync()
        locale = self.locale
        said, self._said = self._said, []
        state = "\n".join(said) if said else await self._state_line()
        unsaved = self._unsaved_line()
        text, row = discord.ui.TextDisplay, discord.ui.ActionRow
        self.bear_button.label = (
            tr(locale, "Change times", "Змінити час") if self.bear_traps else tr(locale, "Set times", "Вказати час")
        )
        self.clear_items()
        self.add_item(
            discord.ui.Container(
                text("## " + tr(locale, "Event pings", "Сповіщення про події") + f"\n{state}"),
                discord.ui.Section(
                    text("**Bear Trap**\n" + bear_trap_lines(self.bear_traps, self.service.now(), locale)),
                    accessory=self.bear_button,
                ),
                text(self._events_heading()),
                row(self.event_select),
                text("**" + tr(locale, "Channel", "Канал") + "**"),
                row(self.channel_select),
                text("**" + tr(locale, "Minutes before the start", "За скільки хвилин") + "**"),
                row(self.lead_select),
                text(self._role_heading()),
                row(self.role_select),
                *([text(unsaved)] if unsaved else []),
                row(self.save_button, self.preview_button, self.off_button),
            )
        )

    async def show(self, interaction: discord.Interaction, *, from_problem: FormAgainView | None = None) -> None:
        """Redraw the panel. ``from_problem``: the press came from a form that was opened again
        from its problem, whose message is done with."""
        if not interaction.response.is_done():
            await interaction.response.defer()
        await self.build()
        if from_problem is not None:
            await interaction.delete_original_response()
            from_problem.stop()
            if self.message is not None:
                await edit_panel_message(self.message, view=self)
        else:
            # Kept fresh: a private message is edited through the last press for 15 minutes only.
            self.message = await interaction.edit_original_response(view=self)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await super().interaction_check(interaction):
            return False
        # The role may have been taken away while the panel was open.
        return await self.access.require_manager(
            interaction, action="set event pings", action_uk="налаштовувати сповіщення про події"
        )

    # --- the controls -------------------------------------------------------------------

    async def _ask_bear_traps(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(BearTrapModal(self))

    async def _pick_events(self, interaction: discord.Interaction) -> None:
        self.events = [value for value in self.event_select.values if value in self.choices_by_slot]
        await self.show(interaction)

    async def _pick_channel(self, interaction: discord.Interaction) -> None:
        self.channel_id = self.channel_select.values[0].id if self.channel_select.values else None
        await self.show(interaction)

    async def _pick_lead(self, interaction: discord.Interaction) -> None:
        self.lead = int(self.lead_select.values[0])
        await self.show(interaction)

    async def _pick_role(self, interaction: discord.Interaction) -> None:
        role = self.role_select.values[0] if self.role_select.values else None
        self.nobody = role is None
        self.role_id = None if role is None or role.is_default() else role.id
        await self.show(interaction)

    async def _preview(self, interaction: discord.Interaction) -> None:
        """The post the next ping of the picked events would make, shown only to the manager."""
        now = self.service.now()
        planned = first_ping(self.calendar, self.events, now, self.time_zone, self.bear_traps)
        details = parse_details(planned.details) if planned is not None else None
        if details is None:
            await interaction.response.send_message(
                embed=problem_embed(
                    tr(interaction, "There is nothing to preview", "Показувати нічого"),
                    tr(
                        interaction,
                        "None of the chosen events starts in the next two weeks.",
                        "Найближчі два тижні жодна з обраних подій не починається.",
                    ),
                ),
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        whom = {"everyone": "@everyone", NO_PING: ""}.get(self._wanted()[0], f"<@&{self.role_id}>")
        # Drawn as it will be posted, the set lead time before the start.
        post = await build_post(
            details, whom, details.start - timedelta(minutes=self.lead), self.posts_in, self.service.load_artwork
        )
        file = post.file()
        await interaction.followup.send(
            post.content,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
            **({"file": file} if file is not None else {}),
        )

    async def _refuse(self, interaction: discord.Interaction, title: str, text: str) -> None:
        await interaction.response.send_message(embed=problem_embed(title, text), ephemeral=True)

    async def _failed(self, interaction: discord.Interaction) -> None:
        logger.exception("Could not save the event pings of guild %s", self.guild.id)
        await interaction.followup.send(
            embed=failure_embed(
                tr(interaction, "The event pings were not saved", "Сповіщення про події не збережено"),
                tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
            ),
            ephemeral=True,
        )

    async def _save(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild or self.guild
        channel = guild.get_channel(self.channel_id) if self.channel_id else None
        if channel is None:
            await self._refuse(
                interaction,
                tr(interaction, "The pings have no channel", "Сповіщенням бракує каналу"),
                tr(interaction, "Choose one under **Channel**, then save.", "Оберіть його в меню **Канал** і збережіть."),
            )
            return
        member = guild.get_member(interaction.user.id) or interaction.user
        check = check_ping_settings(
            permissions=channel.permissions_for(member) if hasattr(member, "roles") else None,
            guild=guild,
            channel=channel,
            me=guild.me,
            role_id=self.role_id,
            nobody=self.nobody,
            events=self.events,
            lead_minutes=self.lead,
        )
        if not check.ok:
            await self._refuse(interaction, *ping_problem(interaction, check.code, channel.id))
            return
        await interaction.response.defer()
        try:
            self.settings = await self.service.save(
                guild.id,
                channel_id=channel.id,
                lead_minutes=self.lead,
                role_id=self.role_id,
                targets=check.targets,
                events=self.events,
                user_id=interaction.user.id,
                bear_traps=list(self.bear_traps),
            )
        except Exception:
            await self._failed(interaction)
            return
        self.events = list(self.settings.events)
        if self.events:
            ping = await self._next_ping()
            saved = tr(interaction, "Saved. ", "Збережено. ")
            if ping is not None:
                saved += tr(
                    interaction,
                    f"Next ping: {_ping_names(ping)}, {_moment(ping)}.",
                    f"Наступне сповіщення: {_ping_names(ping)}, {_moment(ping)}.",
                )
            else:
                saved += _no_next_ping(interaction, calendar_missing=_calendar_missing(self.settings, self.calendar))
            self._said = [saved, *(ping_warning(interaction, code) for code, _ in check.warnings)]
        else:
            self._said = [self._off_line(interaction)]
        await self._show_saved(interaction)

    async def _show_saved(self, interaction: discord.Interaction) -> None:
        await self.show(interaction)
        if self._on_saved is not None:
            await self._on_saved()

    @staticmethod
    def _off_line(source) -> str:
        return tr(source, "Event pings are off.", "Сповіщення про події вимкнено.")

    async def _turn_off(self, interaction: discord.Interaction) -> None:
        """Off with everything else as it was saved: picks not saved yet are not saved with it."""
        await interaction.response.defer()
        try:
            await self.service.turn_off(self.guild.id)
            self.settings = await self.service.get(self.guild.id)
        except Exception:
            await self._failed(interaction)
            return
        self.events = []
        self._said = [self._off_line(interaction)]
        await self._show_saved(interaction)


async def open_ping_panel(
    interaction: discord.Interaction,
    *,
    service: CalendarPingService,
    access: AccessPolicy,
    guild_configuration_service=None,
    on_saved=None,
) -> None:
    """The **Event pings** button: a manager gets the controls, anyone else what is set."""
    guild_id = interaction_guild_id(interaction)
    if guild_id is None or interaction.guild is None:
        await interaction.response.send_message(
            embed=problem_embed(
                tr(interaction, "Event pings belong to a server", "Сповіщення про події належать серверу"),
                tr(interaction, "Open them in a server.", "Відкрийте їх на сервері."),
            ),
            ephemeral=True,
        )
        return
    await interaction.response.defer(thinking=True, ephemeral=True)
    settings = await service.get(guild_id)
    kingdom, calendar = await service.calendar_for(guild_id)
    stored = None
    if guild_configuration_service is not None:
        try:
            stored = await guild_configuration_service.get_settings(guild_id)
        except Exception:
            logger.warning("Could not read the settings of guild %s", guild_id, exc_info=True)
    time_zone = canonical_time_zone(getattr(stored, "time_zone", None)) or DEFAULT_TIME_ZONE

    if not await access.can_manage(interaction):
        now = service.now()
        chosen, traps = (settings.events, settings.bear_traps) if settings is not None else ((), ())
        choices = {choice.slot: choice for choice in event_choices(calendar, now, chosen, traps)}
        on = settings is not None and settings.enabled
        embed = describe_settings(
            settings,
            choices,
            interaction.guild,
            await service.next_ping(settings, calendar, time_zone) if on else None,
            now,
            calendar_missing=on and _calendar_missing(settings, calendar),
            locale=interaction,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)
        return
    if kingdom is None:
        await interaction.followup.send(
            embed=problem_embed(
                tr(interaction, "The server has no kingdom yet", "Сервер ще не має королівства"),
                tr(
                    interaction,
                    f"The pings follow its calendar. Set it in {mention('settings')}, then open them again.",
                    f"Сповіщення йдуть за його календарем. Вкажіть його в {mention('settings')} і відкрийте їх знову.",
                ),
            ),
            ephemeral=True,
        )
        return
    view = CalendarPingView(
        service,
        access,
        author_id=interaction.user.id,
        guild=interaction.guild,
        calendar=calendar,
        settings=settings,
        default_channel_id=interaction.channel_id,
        time_zone=time_zone,
        posts_in=post_locale(stored),
        locale=locale_of(interaction),
        on_saved=on_saved,
    )
    await view.build()
    view.message = await interaction.followup.send(view=view, ephemeral=True, wait=True)
