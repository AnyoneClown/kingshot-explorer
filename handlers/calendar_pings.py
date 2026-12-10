"""**Event pings** of ``/calendar``: a server manager picks calendar events, a channel, how
early and whom to ping; the bot pings before each start (``services/calendar_ping_service.py``).

It lives under ``/calendar`` because that is where the events are: the menu offers the
events of the calendar on screen. ``/settings`` has no free place left (Discord allows
five rows of controls, and it uses all of them). Members who press the button see what
the server is pinged about, without the controls.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Optional

import discord

from handlers.calendar_ping_post import BEAR_EMOJI, build_post, emoji_for, parse_details
from handlers.permissions import AccessPolicy, interaction_guild_id
from handlers.ui import EmbedColors, OwnedView, build_status_embed
from services.calendar_ping_service import (
    BEAR_TRAPS,
    DEFAULT_LEAD,
    LEAD_CHOICES,
    BearTrap,
    CalendarPingService,
    EventChoice,
    PingSettings,
    bear_trap_label,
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


def bear_trap_lines(traps: Iterable[BearTrap], now: datetime) -> str:
    known = {trap.trap: trap for trap in traps}
    lines = []
    for number in BEAR_TRAPS:
        trap = known.get(number)
        if trap is None:
            lines.append(f"**Trap {number}** · not set")
        else:
            stamp = int(trap.next_start(now).timestamp())
            lines.append(f"**Trap {number}** · {bear_trap_label(trap)} · next <t:{stamp}:R>")
    return "\n".join(lines)


def _when(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def next_ping_lines(rows: Iterable[Any]) -> str:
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
        lines.append(f"<t:{int(start.timestamp())}:R> · {names[:150]} · ping <t:{ping}:t>")
    return "\n".join(lines)[:1024]


def describe_settings(
    settings: Optional[PingSettings],
    choices: dict[str, EventChoice],
    guild: Any,
    upcoming: list[Any] | None = None,
    time_zone: str = DEFAULT_TIME_ZONE,
    now: Optional[datetime] = None,
) -> discord.Embed:
    """What the server is pinged about, for anyone who asks."""
    now = now or datetime.now(timezone.utc)
    on = settings is not None and settings.enabled
    embed = discord.Embed(title="🔔 Event pings", color=EmbedColors.SUCCESS if on else EmbedColors.NEUTRAL)
    if not on:
        embed.description = (
            "**Off.** The bot can ping before the kingdom's calendar events and the alliance's "
            "Bear Traps, with the event's picture and a countdown. A server manager sets it up here."
        )
    else:
        whom = ", ".join(target_labels(settings.targets, _role_names(guild))) or "nobody (no mention)"
        embed.description = (
            f"🟢 **On** · <#{settings.channel_id}> · **{settings.lead_minutes} min** before each start · {whom}"
        )
        embed.add_field(
            name=f"📅 Events · {len(settings.events)}",
            value=events_by_category(settings.events, choices) or "none",
            inline=False,
        )
    if settings is not None and settings.bear_traps:
        embed.add_field(name="🐻 Bear Trap", value=bear_trap_lines(settings.bear_traps, now), inline=False)
    if on and upcoming:
        embed.add_field(name="⏭️ Next pings", value=next_ping_lines(upcoming), inline=False)
    return embed


class BearTrapModal(discord.ui.Modal, title="Bear Trap times"):
    """The next opening of each trap, in game time (UTC); empty turns a trap's pings off."""

    def __init__(self, view: "CalendarPingView"):
        super().__init__(timeout=PANEL_TIMEOUT_SECONDS)
        self.view = view
        now = view.service.now()
        known = {trap.trap: trap for trap in view.bear_traps}
        self.inputs: dict[int, discord.ui.TextInput] = {}
        for number in BEAR_TRAPS:
            trap = known.get(number)
            field = discord.ui.TextInput(
                label=f"Bear Trap {number}: next opening (UTC)",
                placeholder="19:30, or 2026-12-11 19:30 · empty: no pings",
                default=f"{trap.next_start(now):%Y-%m-%d %H:%M}" if trap else None,
                required=False,
                max_length=20,
            )
            self.inputs[number] = field
            self.add_item(field)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        view = self.view
        now = view.service.now()
        traps, problems = [], []
        for number, field in self.inputs.items():
            try:
                start = parse_bear_trap_time(field.value, now)
            except ValueError as error:
                problems.append(f"Trap {number}: {error}")
                continue
            if start is not None:
                traps.append(BearTrap(number, start))
        if problems:
            view.notes = problems + ["Nothing was saved."]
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
        calendar: Optional[KingdomCalendar],
        settings: Optional[PingSettings],
        default_channel_id: Optional[int],
        time_zone: str,
    ):
        super().__init__(author_id, timeout=PANEL_TIMEOUT_SECONDS)
        self.service = service
        self.access = access
        self.guild = guild
        self.time_zone = time_zone
        self.settings = settings
        self.notes: list[str] = []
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
                    f"Next: {choice.next_start:%a %d %b, %H:%M} UTC" if choice.next_start else "Running now"
                )[:100],
                default=choice.slot in self.events,
            )
            for choice in self.choices
        ] or [discord.SelectOption(label="No events on the calendar", value="none")]
        self.event_select.max_values = max(1, len(self.choices))
        self.event_select.disabled = not self.choices
        self.lead_select.options = [
            discord.SelectOption(label=f"{minutes} minutes before", value=str(minutes), default=minutes == self.lead)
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
        upcoming = await self.service.upcoming(self.guild.id) if self.settings and self.settings.enabled else []
        now = self.service.now()
        embed = describe_settings(self.settings, self.choices_by_slot, self.guild, upcoming, self.time_zone, now)
        if not any(field.name == "🐻 Bear Trap" for field in embed.fields):
            embed.add_field(
                name="🐻 Bear Trap",
                value=bear_trap_lines(self.bear_traps, now) + "\nSet the times with **🐻 Bear Trap**.",
                inline=False,
            )
        if self._dirty():
            role = f"<@&{self.role_id}>" if self.role_id else "@everyone (when you may mention it)"
            embed.add_field(
                name="✏️ Not saved yet · press Save",
                value=(
                    f"{events_by_category(self.events, self.choices_by_slot) or 'No events: Save turns pings off.'}\n"
                    f"📣 {f'<#{self.channel_id}>' if self.channel_id else 'pick a channel'} · "
                    f"**{self.lead} min** before · {role}"
                )[:1024],
                inline=False,
            )
        if self.notes:
            embed.add_field(name="ℹ️ Note", value="\n".join(self.notes)[:1024], inline=False)
        embed.set_footer(
            text="Each ping shows the start in every reader's own time. Events that start together "
            "share one ping. Cancel a single ping in /reminders."
        )
        return embed

    async def _redraw(self, interaction: discord.Interaction) -> None:
        self._sync()
        embed = await self.build_embed()
        if interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=self)
        else:
            await interaction.response.edit_message(embed=embed, view=self)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await super().interaction_check(interaction):
            return False
        # The role may have been taken away while the panel was open.
        return await self.access.require_manager(interaction, action="set event pings")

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
                "None of the picked events starts in the next two weeks, so there is nothing to preview.",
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
            f"**Preview** of the next ping (only you see this):\n{post.content}",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
            **kwargs,
        )

    async def _save(self, interaction: discord.Interaction, events: list[str]) -> None:
        guild = interaction.guild or self.guild
        channel = guild.get_channel(self.channel_id) if self.channel_id else None
        if channel is None:
            self.notes = ["Pick the channel the pings go to."]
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
            self.notes = [check.message or "This can't be saved."]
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
        if not events:
            self.notes = ["Event pings are off. Pings already due may still go out."]
        else:
            self.notes = ["✅ Saved. The next pings are listed above; **👁️ Preview** shows how they look."] + [
                message for _, message in check.warnings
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
        await interaction.response.send_message("Event pings are set per server: use this in a server.", ephemeral=True)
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
        choice.slot: choice for choice in event_choices(calendar, datetime.now(timezone.utc), chosen, traps)
    }

    if not await access.can_manage(interaction):
        upcoming = await service.upcoming(guild_id) if settings and settings.enabled else []
        embed = describe_settings(settings, choices, interaction.guild, upcoming, time_zone)
        await interaction.followup.send(embed=embed, ephemeral=True)
        return
    if kingdom is None:
        await interaction.followup.send(
            embed=build_status_embed(
                title="Set the server's kingdom first",
                description="Event pings follow the server's kingdom. Set it in `/settings`, then come back here.",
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
    )
    if calendar is None:
        view.notes.append("The calendar did not load, so only the events chosen before are offered. Try again later.")
    view.message = await interaction.followup.send(embed=await view.build_embed(), view=view, ephemeral=True, wait=True)
