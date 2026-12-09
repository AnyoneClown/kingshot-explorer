"""**Event pings** of ``/calendar``: a server manager picks calendar events, a channel, how
early and whom to ping; the bot pings before each start (``services/calendar_ping_service.py``).

It lives under ``/calendar`` because that is where the events are: the menu offers the
events of the calendar on screen. ``/settings`` has no free place left (Discord allows
five rows of controls, and it uses all of them). Members who press the button see what
the server is pinged about, without the controls.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

import discord

from handlers.permissions import AccessPolicy, interaction_guild_id
from handlers.ui import EmbedColors, OwnedView, build_status_embed
from services.calendar_ping_service import (
    DEFAULT_LEAD,
    LEAD_CHOICES,
    CalendarPingService,
    PingSettings,
    check_ping_settings,
    event_choices,
    target_labels,
    title_of_slot,
)
from services.guild_configuration_service import DEFAULT_TIME_ZONE, canonical_time_zone
from services.kingshot_calendar_service import KingdomCalendar

logger = logging.getLogger(__name__)

PANEL_TIMEOUT_SECONDS = 840.0
_TEXT_CHANNEL_TYPES = [discord.ChannelType.text, discord.ChannelType.news]
PINGS_BUTTON_ID = "calendar:pings"


def _events_line(slots, titles: dict[str, str]) -> str:
    names = [titles.get(slot) or title_of_slot(slot) for slot in slots]
    text = ", ".join(names) if names else "none"
    return text if len(text) <= 1000 else text[:999] + "…"


def _role_names(guild: Any) -> dict[int, str]:
    return {role.id: role.name for role in getattr(guild, "roles", None) or ()}


def describe_settings(
    settings: Optional[PingSettings],
    titles: dict[str, str],
    guild: Any,
    upcoming: list[Any] | None = None,
    time_zone: str = DEFAULT_TIME_ZONE,
) -> discord.Embed:
    """What the server is pinged about, for anyone who asks."""
    embed = discord.Embed(title="🔔 Event pings", color=EmbedColors.INFO)
    if settings is None or not settings.enabled:
        embed.description = (
            "This server gets no pings before calendar events. A server manager can turn them on here: "
            "pick events, a channel, how many minutes before, and optionally a role."
        )
        return embed
    whom = ", ".join(target_labels(settings.targets, _role_names(guild))) or "nobody (posted without a ping)"
    embed.description = (
        f"Before each start of **{_events_line(settings.events, titles)}**, "
        f"{settings.lead_minutes} minutes early, in <#{settings.channel_id}>, pinging {whom}."
    )
    if upcoming:
        zone = ZoneInfo(time_zone)
        lines = []
        for row in upcoming:
            when = row.reminder_time if row.reminder_time.tzinfo else row.reminder_time.replace(tzinfo=timezone.utc)
            lines.append(f"<t:{int(when.timestamp())}:f> ({when.astimezone(zone):%H:%M} {time_zone}) · {row.message.split(' · ')[0][2:][:120]}")
        embed.add_field(name="Next pings", value="\n".join(lines)[:1024], inline=False)
    return embed


class CalendarPingView(OwnedView):
    """A manager's private panel: events, channel, minutes before, role; Save or Turn off."""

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
        now = service.now()
        keep = settings.events if settings is not None else ()
        self.choices = event_choices(calendar, now, keep)
        self.titles = {choice.slot: choice.title for choice in self.choices}
        known = {choice.slot for choice in self.choices}
        self.events: list[str] = [slot for slot in keep if slot in known]
        self.channel_id = settings.channel_id if settings is not None else default_channel_id
        self.lead = settings.lead_minutes if settings is not None else DEFAULT_LEAD
        self.role_id = settings.role_id if settings is not None else None
        self._sync()

    def _sync(self) -> None:
        self.event_select.options = [
            discord.SelectOption(
                label=choice.title[:100],
                value=choice.slot,
                description=(
                    f"Next: {choice.next_start:%a %d %b %H:%M} UTC" if choice.next_start else "Running now"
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

    async def build_embed(self) -> discord.Embed:
        upcoming = await self.service.upcoming(self.guild.id) if self.settings and self.settings.enabled else []
        embed = describe_settings(self.settings, self.titles, self.guild, upcoming, self.time_zone)
        role = f"<@&{self.role_id}>" if self.role_id else "@everyone (when you may mention it)"
        embed.add_field(
            name="Your choice (press Save)",
            value=(
                f"Events: {_events_line(self.events, self.titles)}\n"
                f"Channel: {f'<#{self.channel_id}>' if self.channel_id else 'pick one'}\n"
                f"When: {self.lead} minutes before each start\nPing: {role}"
            )[:1024],
            inline=False,
        )
        if self.notes:
            embed.add_field(name="Note", value="\n".join(self.notes)[:1024], inline=False)
        embed.set_footer(
            text=f"Times on the pings are in the server's timezone ({self.time_zone}). "
            "Events that start together share one ping. Cancel one ping in /reminders."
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
        self.events = [value for value in select.values if value in self.titles]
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

    @discord.ui.button(label="Turn off", style=discord.ButtonStyle.danger, row=4)
    async def off_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        del button
        await self._save(interaction, [])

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
        )
        self.events = list(self.settings.events)
        if not events:
            self.notes = ["Event pings are off. Pings already due may still go out."]
        else:
            self.notes = ["Saved. The next pings are listed above."] + [message for _, message in check.warnings]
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
    titles = {choice.slot: choice.title for choice in event_choices(calendar, datetime.now(timezone.utc))}

    if not await access.can_manage(interaction):
        upcoming = await service.upcoming(guild_id) if settings and settings.enabled else []
        embed = describe_settings(settings, titles, interaction.guild, upcoming, time_zone)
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
