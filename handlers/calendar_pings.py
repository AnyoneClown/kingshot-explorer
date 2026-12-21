"""**Event pings** of ``/calendar``: a server manager picks calendar events, a channel, how
early and whom to ping; the bot pings before each start (``services/calendar_ping_service.py``).

Its button is on the ``/reminders`` panel, where managers look for pings, like the
web site's Reminders page, and under ``/calendar``, where the events are: the menu offers
the events of the calendar. ``/settings`` has no free place left (Discord allows five rows
of controls, and it uses all of them). Members who press the button see what the server
is pinged about, without the controls.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, UTC
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Any
from collections.abc import Iterable

import discord

from handlers.calendar_ping_post import BEAR_EMOJI, build_post, emoji_for, parse_details
from handlers.i18n import locale_of, plural_uk, tr
from handlers.permissions import AccessPolicy, interaction_guild_id
from handlers.reminder_texts import rule_text
from handlers.ui import EmbedColors, OwnedView, build_status_embed
from services.calendar_ping_service import (
    BEAR_TRAP_EVERY,
    BEAR_TRAPS,
    DEFAULT_LEAD,
    LEAD_CHOICES,
    BearTrap,
    CalendarPingService,
    EventChoice,
    PingSettings,
    bear_trap_of,
    bear_trap_slot,
    check_ping_settings,
    event_choices,
    first_ping,
    parse_bear_trap_time,
    target_labels,
    title_of_slot,
)
from services.guild_configuration_service import DEFAULT_TIME_ZONE, canonical_time_zone
from services.kingshot_calendar_service import KingdomCalendar

logger = logging.getLogger(__name__)

PANEL_TIMEOUT_SECONDS = 840.0
_TEXT_CHANNEL_TYPES = [discord.ChannelType.text, discord.ChannelType.news]
PINGS_BUTTON_ID = "calendar:pings"
# Lines of the "Next pings" field.
NEXT_PINGS = 5


def _role_names(guild: Any) -> dict[int, str]:
    return {role.id: role.name for role in getattr(guild, "roles", None) or ()}


def _choice_emoji(choice: EventChoice) -> str:
    return BEAR_EMOJI if bear_trap_of(choice.slot) is not None else emoji_for(choice.category)


def events_by_category(slots: Iterable[str], choices: dict[str, EventChoice]) -> str:
    """The chosen events, one line per category: ``⚔️ Castle Battle · KvK battle``."""
    lines: dict[str, list[str]] = {}
    for slot in slots:
        choice = choices.get(slot) or EventChoice(slot, title_of_slot(slot), "SPECIAL")
        lines.setdefault(_choice_emoji(choice), []).append(choice.title)
    text = "\n".join(f"{emoji} {' · '.join(names)}" for emoji, names in lines.items())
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


def bear_trap_lines(traps: Iterable[BearTrap], now: datetime, locale=None, time_zone: str | None = None) -> str:
    """Each trap's time in game time (UTC), which is how it is typed, and on the server's
    clock too, which is how reminders are typed."""
    known = {trap.trap: trap for trap in traps}
    zone = _zone(time_zone)
    days = BEAR_TRAP_EVERY.days
    every = tr(locale, f"every {days} days at", f"кожні {plural_uk(days, 'день', 'дні', 'днів')} о")
    lines = []
    for number in BEAR_TRAPS:
        trap = known.get(number)
        name = tr(locale, f"**Trap {number}**", f"**Пастка {number}**")
        if trap is None:
            lines.append(name + tr(locale, " · not set", " · не задано"))
        else:
            start = trap.next_start(now)
            stamp = int(start.timestamp())
            local = f" ({start.astimezone(zone):%H:%M} {time_zone})" if zone is not None else ""
            lines.append(
                f"{name} · {every} {trap.start.astimezone(UTC):%H:%M} UTC{local} · "
                + tr(locale, f"next <t:{stamp}:R>", f"наступна <t:{stamp}:R>")
            )
    return "\n".join(lines)


def _when(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def next_ping_lines(rows: Iterable[Any], locale=None) -> str:
    """``<t:…:R> · Castle Battle, Swordland Showdown`` for the next reminders."""
    lines = []
    for row in list(rows)[:NEXT_PINGS]:
        details = parse_details(getattr(row, "calendar_details", None))
        if details is not None:
            names = ", ".join(f"{emoji_for(item.category, item.art)} {item.title}" for item in details.items)
            start = details.start
        else:
            names = row.message.split(" · ")[0].removeprefix("⏰ ")
            start = _when(row.expires_at) if getattr(row, "expires_at", None) else _when(row.reminder_time)
        ping = int(_when(row.reminder_time).timestamp())
        lines.append(
            f"<t:{int(start.timestamp())}:R> · {names[:150]} · " + tr(locale, f"ping <t:{ping}:t>", f"сповіщення <t:{ping}:t>")
        )
    return "\n".join(lines)[:1024]


def describe_settings(
    settings: PingSettings | None,
    choices: dict[str, EventChoice],
    guild: Any,
    upcoming: list[Any] | None = None,
    time_zone: str = DEFAULT_TIME_ZONE,
    now: datetime | None = None,
    locale=None,
) -> discord.Embed:
    """What the server is pinged about, for anyone who asks (privately, in ``locale``)."""
    now = now or datetime.now(UTC)
    on = settings is not None and settings.enabled
    embed = discord.Embed(
        title=tr(locale, "🔔 Event pings", "🔔 Сповіщення про події"),
        color=EmbedColors.SUCCESS if on else EmbedColors.NEUTRAL,
    )
    if not on:
        embed.description = tr(
            locale,
            "**Off.** The bot can ping before the kingdom's calendar events and the alliance's "
            "Bear Traps, with the event's picture and a countdown. A server manager sets it up here.",
            "**Вимкнено.** Бот може сповіщати перед подіями календаря королівства й Bear Traps "
            "альянсу, з картинкою події та зворотним відліком. Налаштовує це менеджер сервера тут.",
        )
    else:
        whom = ", ".join(target_labels(settings.targets, _role_names(guild))) or tr(
            locale, "nobody (no mention)", "нікого (без згадки)"
        )
        minutes = settings.lead_minutes
        embed.description = tr(
            locale,
            f"🟢 **On** · <#{settings.channel_id}> · **{minutes} min** before each start · {whom}",
            f"🟢 **Увімкнено** · <#{settings.channel_id}> · за **{minutes} хв** до кожного початку · {whom}",
        )
        embed.add_field(
            name=tr(locale, f"📅 Events · {len(settings.events)}", f"📅 Події · {len(settings.events)}"),
            value=events_by_category(settings.events, choices) or tr(locale, "none", "жодної"),
            inline=False,
        )
    if settings is not None and settings.bear_traps:
        embed.add_field(
            name="🐻 Bear Trap", value=bear_trap_lines(settings.bear_traps, now, locale, time_zone), inline=False
        )
    if on and upcoming:
        embed.add_field(
            name=tr(locale, "⏭️ Next pings", "⏭️ Найближчі сповіщення"), value=next_ping_lines(upcoming, locale), inline=False
        )
    return embed


class BearTrapModal(discord.ui.Modal, title="Bear Trap times"):
    """The next opening of each trap, in game time (UTC); empty turns a trap's pings off."""

    def __init__(self, view: CalendarPingView):
        super().__init__(timeout=PANEL_TIMEOUT_SECONDS, title=tr(view.locale, "Bear Trap times", "Час Bear Trap"))
        self.view = view
        now = view.service.now()
        known = {trap.trap: trap for trap in view.bear_traps}
        # The form takes game time (UTC) only, while reminders are typed on the server's clock:
        # the hint says how the two stand (the label has no room, Discord allows 45 characters).
        offset = utc_offset_note(view.time_zone, now)
        self.inputs: dict[int, discord.ui.TextInput] = {}
        for number in BEAR_TRAPS:
            trap = known.get(number)
            field = discord.ui.TextInput(
                placeholder=(
                    tr(
                        view.locale,
                        "19:30, or 2026-12-11 19:30 · empty: no pings",
                        "19:30 або 2026-12-11 19:30 · порожньо: без сповіщень",
                    )
                    + (f" · {offset}" if offset else "")
                )[:100],
                default=f"{trap.next_start(now):%Y-%m-%d %H:%M}" if trap else None,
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
        view = self.view
        now = view.service.now()
        traps, problems = [], []
        for number, field in self.inputs.items():
            try:
                start = parse_bear_trap_time(field.value, now)
            except ValueError as error:
                problems.append(tr(interaction, f"Trap {number}: ", f"Пастка {number}: ") + rule_text(interaction, str(error)))
                continue
            if start is not None:
                traps.append(BearTrap(number, start))
        if problems:
            view.notes = problems + [tr(interaction, "Nothing was saved.", "Нічого не збережено.")]
            await view._redraw(interaction)
            return
        view.set_bear_traps(traps)
        await view._save(interaction, list(view.events))


class CalendarPingView(OwnedView):
    """A manager's private panel: events, channel, minutes before, role; Save, Bear Trap,
    Preview or Turn off."""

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
        locale=None,
    ):
        super().__init__(author_id, timeout=PANEL_TIMEOUT_SECONDS)
        # The manager's Discord language: the panel is private to them.
        self.locale = locale
        self.event_select.placeholder = tr(locale, "Events to ping before", "Події, перед якими сповіщати")
        self.channel_select.placeholder = tr(locale, "Channel for the pings", "Канал для сповіщень")
        self.lead_select.placeholder = tr(locale, "How many minutes before", "За скільки хвилин")
        self.role_select.placeholder = tr(locale, "Role to ping (empty: @everyone)", "Яку роль кликати (порожньо: @everyone)")
        self.save_button.label = tr(locale, "Save", "Зберегти")
        self.preview_button.label = tr(locale, "Preview", "Перегляд")
        self.off_button.label = tr(locale, "Turn off", "Вимкнути")
        self.service = service
        self.access = access
        self.guild = guild
        self.time_zone = time_zone
        self.settings = settings
        self.notes: list[str] = []
        # The next pings as saved: read when the panel opens and after a save.
        self._upcoming: list[Any] | None = None
        self.calendar = calendar
        self.bear_traps: list[BearTrap] = list(settings.bear_traps) if settings is not None else []
        keep = settings.events if settings is not None else ()
        self._offer(keep)
        known = set(self.choices_by_slot)
        self.events: list[str] = [slot for slot in keep if slot in known]
        self.channel_id = settings.channel_id if settings is not None else default_channel_id
        self.lead = settings.lead_minutes if settings is not None else DEFAULT_LEAD
        self.role_id = settings.role_id if settings is not None else None
        self._sync()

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

    def _dirty(self) -> bool:
        saved = self.settings
        if saved is None:
            return bool(self.events)
        return (
            list(saved.events) != self.events
            or saved.channel_id != self.channel_id
            or saved.lead_minutes != self.lead
            or saved.role_id != self.role_id
        )

    def _sync(self) -> None:
        self.event_select.options = [
            discord.SelectOption(
                label=choice.title[:100],
                value=choice.slot,
                emoji=_choice_emoji(choice),
                description=(
                    tr(self.locale, f"Next: {choice.next_start:%a %d %b, %H:%M} UTC", f"Наступна: {choice.next_start:%d.%m, %H:%M} UTC")
                    if choice.next_start
                    else tr(self.locale, "Running now", "Триває зараз")
                    if choice.running
                    else tr(self.locale, "Not on the calendar right now", "Зараз немає в календарі")
                )[:100],
                default=choice.slot in self.events,
            )
            for choice in self.choices
        ] or [discord.SelectOption(label=tr(self.locale, "No events on the calendar", "У календарі немає подій"), value="none")]
        self.event_select.max_values = max(1, len(self.choices))
        self.event_select.disabled = not self.choices
        self.lead_select.options = [
            discord.SelectOption(
                label=tr(self.locale, f"{minutes} minutes before", f"За {minutes} хв"),
                value=str(minutes),
                default=minutes == self.lead,
            )
            for minutes in LEAD_CHOICES
        ]
        self.channel_select.default_values = (
            [discord.SelectDefaultValue(id=self.channel_id, type=discord.SelectDefaultValueType.channel)]
            if self.channel_id
            else []
        )
        self.role_select.default_values = (
            [discord.SelectDefaultValue(id=self.role_id, type=discord.SelectDefaultValueType.role)]
            if self.role_id
            else []
        )
        self.off_button.disabled = self.settings is None or not self.settings.enabled
        self.preview_button.disabled = not self.events

    async def build_embed(self) -> discord.Embed:
        if self._upcoming is None:
            enabled = self.settings is not None and self.settings.enabled
            self._upcoming = await self.service.upcoming(self.guild.id) if enabled else []
        upcoming = self._upcoming
        now = self.service.now()
        locale = self.locale
        embed = describe_settings(
            self.settings, self.choices_by_slot, self.guild, upcoming, self.time_zone, now, locale=locale
        )
        if not any(field.name == "🐻 Bear Trap" for field in embed.fields):
            embed.add_field(
                name="🐻 Bear Trap",
                value=bear_trap_lines(self.bear_traps, now, locale, self.time_zone)
                + tr(locale, "\nSet the times with **🐻 Bear Trap**.", "\nЧас задається кнопкою **🐻 Bear Trap**."),
                inline=False,
            )
        if self._dirty():
            role = (
                f"<@&{self.role_id}>" if self.role_id
                else tr(locale, "@everyone (when you may mention it)", "@everyone (якщо вам можна його згадувати)")
            )
            events = events_by_category(self.events, self.choices_by_slot) or tr(
                locale, "No events: Save turns pings off.", "Жодної події: «Зберегти» вимкне сповіщення."
            )
            channel = f"<#{self.channel_id}>" if self.channel_id else tr(locale, "pick a channel", "виберіть канал")
            embed.add_field(
                name=tr(locale, "✏️ Not saved yet · press Save", "✏️ Ще не збережено · натисніть «Зберегти»"),
                value=(
                    f"{events}\n📣 {channel} · "
                    + tr(locale, f"**{self.lead} min** before", f"за **{self.lead} хв**")
                    + f" · {role}"
                )[:1024],
                inline=False,
            )
        if self.notes:
            embed.add_field(name=tr(locale, "ℹ️ Note", "ℹ️ Примітка"), value="\n".join(self.notes)[:1024], inline=False)
        embed.set_footer(
            text=tr(
                locale,
                "Each ping shows the start in every reader's own time. Events that start together "
                "share one ping. Cancel a single ping in /reminders.",
                "Кожне сповіщення показує початок у часі кожного читача. Події, що починаються разом, "
                "мають одне сповіщення. Скасувати окреме сповіщення можна в /reminders.",
            )
        )
        return embed

    async def _redraw(self, interaction: discord.Interaction) -> None:
        self._sync()
        embed = await self.build_embed()
        if interaction.response.is_done():
            self.message = await interaction.edit_original_response(embed=embed, view=self)
        else:
            await interaction.response.edit_message(embed=embed, view=self)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await super().interaction_check(interaction):
            return False
        # The role may have been taken away while the panel was open.
        return await self.access.require_manager(
            interaction, action="set event pings", action_uk="налаштовувати сповіщення про події"
        )

    @discord.ui.select(placeholder="Events to ping before", min_values=0, max_values=1, row=0)
    async def event_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        self.events = [value for value in select.values if value in self.choices_by_slot]
        self.notes = []
        await self._redraw(interaction)

    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=_TEXT_CHANNEL_TYPES,
        placeholder="Channel for the pings",
        min_values=1,
        max_values=1,
        row=1,
    )
    async def channel_select(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        self.channel_id = select.values[0].id if select.values else None
        self.notes = []
        await self._redraw(interaction)

    @discord.ui.select(placeholder="How many minutes before", min_values=1, max_values=1, row=2)
    async def lead_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        self.lead = int(select.values[0])
        await self._redraw(interaction)

    @discord.ui.select(
        cls=discord.ui.RoleSelect, placeholder="Role to ping (empty: @everyone)", min_values=0, max_values=1, row=3
    )
    async def role_select(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        role = select.values[0] if select.values else None
        self.role_id = None if role is None or role.is_default() else role.id
        await self._redraw(interaction)

    @discord.ui.button(label="Save", emoji="💾", style=discord.ButtonStyle.primary, row=4)
    async def save_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        del button
        await self._save(interaction, list(self.events))

    @discord.ui.button(label="Bear Trap", emoji="🐻", style=discord.ButtonStyle.secondary, row=4)
    async def bear_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        del button
        await interaction.response.send_modal(BearTrapModal(self))

    @discord.ui.button(label="Preview", emoji="👁️", style=discord.ButtonStyle.secondary, row=4)
    async def preview_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        del button
        await self._preview(interaction)

    @discord.ui.button(label="Turn off", style=discord.ButtonStyle.danger, row=4)
    async def off_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        del button
        await self._save(interaction, [])

    async def _preview(self, interaction: discord.Interaction) -> None:
        """The post the next ping of the picked events would make, shown only to the manager."""
        now = self.service.now()
        planned = first_ping(self.calendar, self.events, now, self.time_zone, self.bear_traps)
        details = parse_details(planned.details) if planned is not None else None
        if details is None:
            await interaction.response.send_message(
                tr(
                    interaction,
                    "None of the picked events starts in the next two weeks, so there is nothing to preview.",
                    "Жодна з вибраних подій не починається найближчі два тижні, тож показувати нічого.",
                ),
                ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        mention = f"<@&{self.role_id}>" if self.role_id else "@everyone"
        # Drawn as it will be posted, the set lead time before the start.
        post = await build_post(details, mention, details.start - timedelta(minutes=self.lead))
        kwargs: dict[str, Any] = {"embed": post.embed}
        file = post.file()
        if file is not None:
            kwargs["file"] = file
        await interaction.followup.send(
            tr(
                interaction,
                "**Preview** of the next ping (only you see this):",
                "**Перегляд** наступного сповіщення (бачите лише ви):",
            )
            + f"\n{post.content}",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
            **kwargs,
        )

    async def _save(self, interaction: discord.Interaction, events: list[str]) -> None:
        guild = interaction.guild or self.guild
        channel = guild.get_channel(self.channel_id) if self.channel_id else None
        if channel is None:
            self.notes = [tr(interaction, "Pick the channel the pings go to.", "Виберіть канал для сповіщень.")]
            await self._redraw(interaction)
            return
        member = guild.get_member(interaction.user.id) or interaction.user
        permissions = channel.permissions_for(member) if hasattr(member, "roles") else None
        check = check_ping_settings(
            permissions=permissions,
            guild=guild,
            channel=channel,
            me=guild.me,
            role_id=self.role_id,
            events=events,
            lead_minutes=self.lead,
        )
        if not check.ok:
            self.notes = [rule_text(interaction, check.message) if check.message else tr(interaction, "This can't be saved.", "Це не можна зберегти.")]
            await self._redraw(interaction)
            return
        await interaction.response.defer()
        self.settings = await self.service.save(
            guild.id,
            channel_id=channel.id,
            lead_minutes=self.lead,
            role_id=self.role_id,
            targets=check.targets,
            events=events,
            user_id=interaction.user.id,
            bear_traps=list(self.bear_traps),
        )
        self.events = list(self.settings.events)
        self._upcoming = None
        if not events:
            self.notes = [
                tr(
                    interaction,
                    "Event pings are off. Pings already due may still go out.",
                    "Сповіщення про події вимкнено. Ті, що вже на черзі, ще можуть вийти.",
                )
            ]
        else:
            self.notes = [
                tr(
                    interaction,
                    "✅ Saved. The next pings are listed above; **👁️ Preview** shows how they look.",
                    "✅ Збережено. Найближчі сповіщення вгорі; **👁️ Перегляд** показує, який вигляд вони матимуть.",
                )
            ] + [
                rule_text(interaction, message) for _, message in check.warnings
            ]
        await self._redraw(interaction)


async def open_ping_panel(
    interaction: discord.Interaction,
    *,
    service: CalendarPingService,
    access: AccessPolicy,
    guild_configuration_service=None,
) -> None:
    """The **Event pings** button: a manager gets the controls, anyone else what is set."""
    guild_id = interaction_guild_id(interaction)
    if guild_id is None or interaction.guild is None:
        await interaction.response.send_message(
            tr(
                interaction,
                "Event pings are set per server: use this in a server.",
                "Сповіщення про події налаштовуються для сервера: скористайтеся цим на сервері.",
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
    chosen = settings.events if settings is not None else ()
    traps = settings.bear_traps if settings is not None else ()
    choices = {
        choice.slot: choice for choice in event_choices(calendar, datetime.now(UTC), chosen, traps)
    }

    if not await access.can_manage(interaction):
        upcoming = await service.upcoming(guild_id) if settings and settings.enabled else []
        embed = describe_settings(settings, choices, interaction.guild, upcoming, time_zone, locale=interaction)
        await interaction.followup.send(embed=embed, ephemeral=True)
        return
    if kingdom is None:
        await interaction.followup.send(
            embed=build_status_embed(
                title=tr(interaction, "Set the server's kingdom first", "Спершу виберіть королівство сервера"),
                description=tr(
                    interaction,
                    "Event pings follow the server's kingdom. Set it in `/settings`, then come back here.",
                    "Сповіщення про події йдуть за королівством сервера. Виберіть його в `/settings` і поверніться сюди.",
                ),
                color=EmbedColors.WARNING,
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
        locale=locale_of(interaction),
    )
    if calendar is None:
        view.notes.append(
            tr(
                interaction,
                "The calendar did not load, so only the events chosen before are offered. Try again later.",
                "Календар не завантажився, тож пропонуються лише події, вибрані раніше. Спробуйте пізніше.",
            )
        )
    view.message = await interaction.followup.send(embed=await view.build_embed(), view=view, ephemeral=True, wait=True)
