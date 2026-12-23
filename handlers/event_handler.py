import asyncio
from dataclasses import dataclass
from datetime import datetime, UTC
import logging
import re
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord.ext import commands, tasks

from handlers.confirm_view import ConfirmView
from handlers.i18n import locale_of, plural_uk, tr
from handlers.permissions import AccessPolicy
from handlers.reminder_texts import rule_text
from handlers.ui import (
    EmbedColors,
    OwnedView,
    build_status_embed,
    card_files,
    edit_panel_message,
    render_card,
    send_nonce,
)
from services import reminder_card_renderer
from services.reminder_card_renderer import ReminderRow
from services.event_scheduler_service import (
    DEFAULT_GRACE_PERIOD,
    IEventSchedulerService,
    ScheduledEvent,
)
from handlers.calendar_ping_post import build_post, parse_details
from handlers.calendar_pings import PINGS_BUTTON_ID
from services.guild_configuration_service import DEFAULT_TIME_ZONE, canonical_time_zone
from services.reminder_rules import (
    EVERYONE_NAMES,
    HERE_NAMES,
    NO_PING,
    author_targets,
    bot_permission_problems,
    check_reminder,
    find_role,
    ping_labels,
)
from config.logging_config import describe_error

logger = logging.getLogger(__name__)

DISCORD_MESSAGE_LIMIT = 2000
# How much of a reminder the /reminders panel shows: a first line this long is its title,
# and only a text from before the form's limit is longer than the second number.
PANEL_TITLE_LIMIT = 80
PANEL_TEXT_LIMIT = 1900


def format_targets(role_names: list[str], locale=None) -> str:
    """Human-readable ping targets for previews and cards (never sent as a mention)."""
    labels = ping_labels(role_names)
    if not labels:
        return tr(locale, "nobody", "нікого")
    return discord.utils.escape_markdown(", ".join(labels))


def _short_label(message: str, limit: int = 60) -> str:
    text = " ".join(str(message).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# Line starts and mentions that Discord formats in a text but not in an embed's title.
_NOT_IN_A_TITLE = re.compile(r"^\s*(#{1,3} |-# |>|```)|<(@[!&]?|#)\d+>")


def split_title(message: str) -> tuple[str | None, str]:
    """A reminder's first line as the panel's title, and the rest of its text under it.

    So the text is read once. Without a title when the first line is too long for one, or
    holds what Discord shows as typed in a title (a heading, a quote, a mention) or formatting
    that goes on in the next line: the whole text is then in the second part.
    """
    first, _, rest = message.strip().partition("\n")
    if 0 < len(first.strip()) <= PANEL_TITLE_LIMIT and not _NOT_IN_A_TITLE.search(first) and first.count("**") % 2 == 0:
        return first.strip(), rest.strip()
    return None, message.strip()


def _chunk_message(content: str, limit: int = DISCORD_MESSAGE_LIMIT) -> list[str]:
    """Split long legacy reminders into Discord-sized messages, preferring line breaks."""
    chunks = []
    while len(content) > limit:
        cut = content.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(content[:cut])
        content = content[cut:].lstrip("\n")
    if content:
        chunks.append(content)
    return chunks


@dataclass(frozen=True)
class DeliveryOutcome:
    """Result of one attempt to post a reminder."""

    delivered: bool
    error: str | None = None
    retry: bool = False
    # The channel is gone for good: stop the reminder even if it repeats.
    deactivate: bool = False


@dataclass(frozen=True)
class SchedulerHealth:
    """Reminder scheduler state since the bot process started."""

    running: bool
    last_run_at: datetime | None
    last_success_at: datetime | None
    last_error: str | None
    last_error_at: datetime | None
    failed_count: int
    sent_count: int
    missed_count: int

    def summary(self) -> str:
        """Compact multi-line text for a status embed field (under 1024 characters).

        Error text can contain database details and other servers' reminder IDs, so
        ``/status`` shows this to the bot owners only.
        """
        lines = []
        if self.last_run_at is None:
            lines.append("No run yet")
        else:
            lines.append(f"Last run <t:{int(self.last_run_at.timestamp())}:R>")
        lines.append(f"Sent {self.sent_count} · Failed {self.failed_count} · Missed {self.missed_count}")
        if self.last_error:
            when = f" (<t:{int(self.last_error_at.timestamp())}:R>)" if self.last_error_at else ""
            lines.append(f"Last error{when}: {self.last_error[:300]}")
        return "\n".join(lines)


def seconds_to_next_minute(now: datetime) -> float:
    return 60.2 - now.second - now.microsecond / 1_000_000


def when_label(time_zone: str, locale=None) -> str:
    """Label of the form's date/time field; it names the timezone (Discord allows 45 characters)."""
    label = tr(locale, f"Date and time ({time_zone})", f"Дата й час ({time_zone})")
    return label if len(label) <= 45 else tr(locale, f"When ({time_zone})", f"Коли ({time_zone})")[:45]


def _missing_roles(missing: list[str]) -> str:
    """The reminder's "Last problem" about roles that no longer exist (stored, shown in English)."""
    noun = "Role" if len(missing) == 1 else "Roles"
    return f"{noun} not found, so not pinged: {', '.join(missing)}"


class EventForm(discord.ui.Modal):
    """Create or edit a reminder: when it is posted, what it says, how often it repeats.

    The date and time are entered in the server's timezone (``/settings``), passed in
    as ``time_zone`` so the label, the default and the parsing all use the same one.
    """

    def __init__(
        self,
        handler,
        author_id: int,
        channel_id: int,
        *,
        event: ScheduledEvent | None = None,
        time_zone: str = DEFAULT_TIME_ZONE,
        panel: "EventListView | None" = None,
        locale=None,
    ):
        super().__init__(
            title=(
                tr(locale, "Edit reminder", "Змінити нагадування") if event
                else tr(locale, "Create reminder", "Створити нагадування")
            ),
            timeout=300,
        )
        self.handler, self.author_id, self.channel_id, self.event = (
            handler,
            author_id,
            channel_id,
            event,
        )
        self.time_zone = time_zone
        # The /reminders panel this form was opened from; it is redrawn after saving.
        self.panel = panel
        message = event.message if event else ""
        repeat_every_days = event.repeat_every_days if event else None
        self.when_default = (
            event.event_time.astimezone(ZoneInfo(time_zone)).strftime("%Y-%m-%d %H:%M") if event else None
        )
        self.when = discord.ui.TextInput(
            placeholder=tr(
                locale, "YYYY-MM-DD HH:MM, for example 2026-12-24 18:30", "РРРР-ММ-ДД ГГ:ХХ, наприклад 2026-12-24 18:30"
            ),
            default=self.when_default,
            max_length=16,
        )
        self.message_input = discord.ui.TextInput(
            style=discord.TextStyle.paragraph,
            default=message or None,
            max_length=4000 if event and len(message) > 1900 else 1900,
        )
        self.repeat = discord.ui.TextInput(
            required=False,
            default=str(repeat_every_days) if repeat_every_days else None,
            max_length=3,
        )
        for text, field in (
            (when_label(time_zone, locale), self.when),
            (tr(locale, "Reminder message", "Текст нагадування"), self.message_input),
            (tr(locale, "Repeat every N days (blank = once)", "Повторювати кожні N днів (порожньо — раз)"), self.repeat),
        ):
            self.add_item(discord.ui.Label(text=text, component=field))

    async def on_submit(self, interaction: discord.Interaction):
        if not await self.handler._can_manage(interaction, self.author_id, self.channel_id):
            return
        when = self.when.value.strip()
        try:
            date, time = when.split()
            repeat = int(self.repeat.value) if self.repeat.value.strip() else None
        except ValueError:
            await self.handler._send_error(
                interaction,
                tr(
                    interaction,
                    "Use YYYY-MM-DD HH:MM for the date and time, and a whole number of days to repeat.",
                    "Вкажіть дату й час як РРРР-ММ-ДД ГГ:ХХ, а повтор — цілим числом днів.",
                ),
            )
            return
        event = self.event
        if event is not None:
            # The reminder as it is now: it may have been posted, or changed on the site,
            # since the panel was drawn.
            event = await self.handler.current_reminder(self.channel_id, event)
            if event is None or event.from_calendar:
                await self.handler._send_error(interaction, self.handler._no_longer_active(interaction))
                return
        # An untouched time keeps the stored instant: a local time inside a
        # clock-change hour could not be entered again.
        keep_time = event.event_time if event is not None and when == self.when_default else None
        await self.handler._show_preview(
            interaction,
            date,
            time,
            self.message_input.value,
            repeat,
            self.time_zone,
            event=event,
            panel=self.panel,
            keep_time=keep_time,
        )

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        logger.error("Reminder form failed", exc_info=(type(error), error, error.__traceback__))
        await self.handler._send_error(
            interaction,
            tr(
                interaction,
                "The reminder could not be prepared. Reopen /reminders.",
                "Не вдалося підготувати нагадування. Відкрийте /reminders знову.",
            ),
        )


class EventPreview(OwnedView):
    def __init__(
        self,
        handler,
        author_id: int,
        channel_id: int,
        event: ScheduledEvent,
        embed: discord.Embed,
        panel: "EventListView | None" = None,
        locale=None,
    ):
        super().__init__(author_id)
        self.handler, self.channel_id, self.event, self.embed = (
            handler,
            channel_id,
            event,
            embed,
        )
        self.panel = panel
        self.locale = locale
        self.saving = False
        self.save.label = tr(locale, "Save reminder", "Зберегти нагадування")
        self.discard.label = tr(locale, "Discard", "Відкинути")

    @staticmethod
    async def _already_submitted(interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            tr(interaction, "This preview has already been submitted.", "Цей перегляд уже надіслано."),
            ephemeral=True,
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await super().interaction_check(interaction) and await self.handler._can_manage(
            interaction,
            self.author_id,
            self.channel_id,
        )

    @discord.ui.button(label="Save reminder", style=discord.ButtonStyle.success)
    async def save(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self.handler._can_manage(interaction, self.author_id, self.channel_id):
            return
        if self.saving:
            await self._already_submitted(interaction)
            return
        problem, targets, _ = self.handler._author_targets(interaction, self.event.role_names)
        if problem or targets != list(self.event.role_names):
            await self.handler._send_error(
                interaction,
                rule_text(interaction, problem) if problem
                else tr(
                    interaction,
                    "Your permissions in this channel changed. Open the reminder form again.",
                    "Ваші дозволи в цьому каналі змінилися. Відкрийте форму нагадування знову.",
                ),
            )
            return
        self.saving = True
        await interaction.response.defer()
        event = self.event
        try:
            if event.id is None:
                saved = await self.handler._scheduler_service.schedule_event(
                    self.channel_id,
                    event.event_time,
                    event.role_names,
                    event.message,
                    event.repeat_every_days,
                    guild_id=getattr(interaction, "guild_id", None),
                    created_by_user_id=interaction.user.id,
                )
            else:
                saved = await self.handler._scheduler_service.update_event(
                    self.channel_id,
                    event.id,
                    event.event_time,
                    event.message,
                    event.repeat_every_days,
                    role_names=event.role_names,
                )
        except Exception:
            logger.exception("Could not save reminder for channel %s", self.channel_id)
            self.saving = False
            await self.handler._send_error(
                interaction,
                tr(
                    interaction,
                    "The reminder could not be saved right now. Press Save reminder again in a moment.",
                    "Зараз не вдалося зберегти нагадування. Натисніть «Зберегти нагадування» ще раз за мить.",
                ),
            )
            return
        if not saved:
            self.saving = False
            await self.handler._send_error(
                interaction,
                tr(
                    interaction,
                    "This reminder is no longer active or its time has passed. Reopen /reminders.",
                    "Це нагадування вже неактивне або його час минув. Відкрийте /reminders знову.",
                ),
            )
            return
        self.stop()
        self.embed.title = (
            tr(interaction, "Reminder updated", "Нагадування змінено") if event.id is not None
            else tr(interaction, "Reminder saved", "Нагадування збережено")
        )
        self.embed.description = tr(
            interaction, "Saved. Edit or cancel it in `/reminders`.", "Збережено. Змінити чи скасувати його можна в `/reminders`."
        )
        self.embed.color = EmbedColors.SUCCESS
        await interaction.edit_original_response(
            embed=self.embed, view=None, allowed_mentions=discord.AllowedMentions.none()
        )
        if self.panel is not None:
            await self.panel.reload(select=event)

    @discord.ui.button(label="Discard", style=discord.ButtonStyle.secondary)
    async def discard(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self.handler._can_manage(interaction, self.author_id, self.channel_id):
            return
        if self.saving:
            await self._already_submitted(interaction)
            return
        self.stop()
        self.saving = True
        await interaction.response.edit_message(
            embed=build_status_embed(
                title=tr(interaction, "Draft discarded", "Чернетку відкинуто"),
                description=tr(interaction, "No reminder was changed.", "Жодне нагадування не змінено."),
            ),
            view=None,
        )


class EventListView(OwnedView):
    """The channel's reminders in one message: a menu, and for managers edit, cancel and create.

    It also serves a channel without reminders, where managers still get **Create reminder**.
    In a server it carries **Event pings** too, the server's pings before calendar events
    and Bear Traps (``handlers/calendar_pings.py``): reminders are where managers look for
    them. Anyone may press that one; anyone else who presses another control gets their
    own private copy of the panel.

    ``locale`` is the reader's language for a panel only they see (the empty state, a
    private copy); the panel posted in the channel is English (``handlers.i18n``).
    """

    PANEL_TIMEOUT_SECONDS = 900.0
    # Discord allows 25 options per menu. A longer list is shown 23 at a time, with an
    # "earlier" and a "later" entry to move through it.
    MENU_SIZE = 25
    MENU_PAGE_SIZE = 23
    PAGE_PREFIX = "page:"

    def __init__(
        self,
        handler,
        author_id: int,
        channel_id: int,
        events: list[ScheduledEvent],
        can_manage: bool,
        *,
        pings: bool = False,
        locale=None,
    ):
        super().__init__(author_id, timeout=self.PANEL_TIMEOUT_SECONDS)
        self.handler, self.channel_id, self.events = handler, channel_id, list(events)
        self.can_manage = can_manage
        self.locale = locale
        self.index = 0
        self.select_event.placeholder = tr(locale, "Choose a reminder", "Оберіть нагадування")
        self.edit.label = tr(locale, "Edit reminder", "Змінити нагадування")
        self.cancel.label = tr(locale, "Cancel reminder", "Скасувати нагадування")
        self.create.label = tr(locale, "Create reminder", "Створити нагадування")
        self.pings_button: discord.ui.Button | None = None
        if pings:
            self.pings_button = discord.ui.Button(
                label=tr(locale, "Event pings", "Сповіщення про події"),
                style=discord.ButtonStyle.secondary,
                custom_id=PINGS_BUTTON_ID,
                row=1,
            )
            self.pings_button.callback = self._open_pings
        self._refresh_controls()

    async def _open_pings(self, interaction: discord.Interaction) -> None:
        await self.handler.open_pings(interaction)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        # Anyone may look at the server's pings; only a manager gets their controls.
        if (getattr(interaction, "data", None) or {}).get("custom_id") == PINGS_BUTTON_ID:
            return True
        return await super().interaction_check(interaction)

    async def send_private_copy(self, interaction: discord.Interaction) -> bool:
        """Someone else's press: their own panel at the same reminder, privately.

        A manager's copy has the edit, cancel and create controls, a member's only the menu.
        """
        await interaction.response.defer(thinking=True, ephemeral=True)
        copy = EventListView(
            self.handler,
            interaction.user.id,
            self.channel_id,
            self.events,
            await self.handler._access.can_manage(interaction),
            pings=self.pings_button is not None,
            locale=locale_of(interaction),
        )
        copy.index = self.index
        copy._refresh_controls()
        embed, files = await copy.build_message()
        copy.message = await interaction.followup.send(
            embed=embed,
            view=copy,
            files=files,
            ephemeral=True,
            wait=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        return True

    def _menu_start(self) -> int:
        if len(self.events) <= self.MENU_SIZE:
            return 0
        return self.index // self.MENU_PAGE_SIZE * self.MENU_PAGE_SIZE

    def _refresh_controls(self):
        self.index = min(max(0, self.index), max(0, len(self.events) - 1))
        # Members only browse; an empty channel has nothing to pick, edit or cancel.
        wanted = [self.select_event] if self.events else []
        if self.can_manage:
            wanted += [self.edit, self.cancel] if self.events else []
            wanted.append(self.create)
        if self.pings_button is not None:
            wanted.append(self.pings_button)
        if list(self.children) != wanted:
            self.clear_items()
            for item in wanted:
                self.add_item(item)
        if not self.events:
            return
        event_id = self.events[self.index].id
        # A ping before a calendar event is set in **Event pings**; here it can be cancelled.
        self.edit.disabled = self.events[self.index].from_calendar
        self.edit.custom_id = f"event:edit:{event_id}"
        self.cancel.custom_id = f"event:cancel:{event_id}"
        paged = len(self.events) > self.MENU_SIZE
        start = self._menu_start()
        end = min(len(self.events), start + (self.MENU_PAGE_SIZE if paged else self.MENU_SIZE))
        options = []
        if start > 0:
            first = start - self.MENU_PAGE_SIZE
            options.append(
                discord.SelectOption(
                    label=tr(self.locale, f"Earlier reminders ({first + 1}–{start})", f"Раніші нагадування ({first + 1}–{start})"),
                    value=f"{self.PAGE_PREFIX}{first}",
                    emoji="⬆️",
                )
            )
        options.extend(
            discord.SelectOption(
                label=f"#{index + 1} · {_short_label(event.message, 80)}"[:100],
                value=str(event.id),
                default=index == self.index,
            )
            for index, event in enumerate(self.events[start:end], start)
        )
        if end < len(self.events):
            last = min(len(self.events), end + self.MENU_PAGE_SIZE)
            options.append(
                discord.SelectOption(
                    label=tr(self.locale, f"Later reminders ({end + 1}–{last})", f"Пізніші нагадування ({end + 1}–{last})"),
                    value=f"{self.PAGE_PREFIX}{end}",
                    emoji="⬇️",
                )
            )
        self.select_event.options = options

    def card_rows(self) -> list[ReminderRow]:
        """Every reminder of the channel as a row of the dashboard card."""
        return [
            ReminderRow(
                number=number,
                when=event.event_time,
                message=event.message,
                repeat_every_days=event.repeat_every_days,
                has_problem=bool(event.last_error),
            )
            for number, event in enumerate(self.events, 1)
        ]

    async def build_message(self) -> tuple[discord.Embed, list[discord.File]]:
        """The selected reminder's embed with the dashboard card of all reminders.

        The card is drawn again for every selection (it highlights the selected
        reminder); without one the embed stands on its own. A single reminder gets no
        card: it would only draw what the embed says.
        """
        if not self.events:
            return self.empty_embed(), []
        embed = self.embed()
        if len(self.events) == 1:
            return embed, []
        card = await render_card(
            reminder_card_renderer.render_reminders_card,
            self.card_rows(),
            datetime.now(UTC),
            selected=self.index,
        )
        if card:
            embed.set_image(url=f"attachment://{reminder_card_renderer.CARD_FILENAME}")
        return embed, card_files(
            card,
            reminder_card_renderer.CARD_FILENAME,
            tr(self.locale, "The reminders of this channel", "Нагадування цього каналу"),
        )

    def empty_embed(self) -> discord.Embed:
        locale = self.locale
        hint = (
            tr(locale, "Press **Create reminder** to add one.", "Натисніть **Створити нагадування**, щоб додати.")
            if self.can_manage
            else tr(
                locale,
                "A server manager can create one with `/reminders`.",
                "Менеджер сервера може створити його через `/reminders`.",
            )
        )
        return build_status_embed(
            title=tr(locale, "No reminders in this channel", "У цьому каналі немає нагадувань"),
            description=tr(locale, f"Nothing is scheduled here. {hint}", f"Тут нічого не заплановано. {hint}"),
        )

    def embed(self) -> discord.Embed:
        """The selected reminder: its text, when it comes, whom it pings and what went wrong."""
        if not self.events:
            return self.empty_embed()
        locale = self.locale
        event = self.events[self.index]
        title, text = split_title(event.message)
        if len(text) > PANEL_TEXT_LIMIT:
            text = text[: PANEL_TEXT_LIMIT - 1] + "…"
        embed = discord.Embed(
            title=title or tr(locale, f"Reminder #{self.index + 1}", f"Нагадування #{self.index + 1}"),
            description=text or None,
            color=EmbedColors.WARNING if event.last_error else EmbedColors.INFO,
        )
        embed.add_field(
            name=tr(locale, "Next time", "Наступний раз"),
            value=self.handler._format_discord_timestamp(event.event_time),
            inline=True,
        )
        embed.add_field(
            name=tr(locale, "Repeat", "Повтор"),
            value=self.handler._format_repeat(event.repeat_every_days, locale),
            inline=True,
        )
        embed.add_field(
            name=tr(locale, "Pings", "Згадки"), value=format_targets(event.role_names, locale)[:1024], inline=True
        )
        if event.last_sent_at is not None:
            embed.add_field(
                name=tr(locale, "Last sent", "Востаннє надіслано"),
                value=self.handler._format_discord_timestamp(event.last_sent_at),
                inline=False,
            )
        if event.last_error:
            embed.add_field(name=tr(locale, "Last problem", "Остання проблема"), value=event.last_error[:1024], inline=False)
        if len(self.events) > self.MENU_SIZE:
            embed.set_footer(
                text=tr(
                    locale,
                    f"The menu shows {self.MENU_PAGE_SIZE} reminders at a time.",
                    f"У меню по {self.MENU_PAGE_SIZE} нагадування за раз.",
                )
            )
        return embed

    async def _render(self, interaction: discord.Interaction):
        self._refresh_controls()
        embed, files = await self.build_message()
        await interaction.response.edit_message(
            embed=embed,
            view=self,
            attachments=files,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def reload(self, *, select: ScheduledEvent | None = None, notice: str | None = None) -> None:
        """Load the channel's reminders again and redraw the panel's message.

        Called after a reminder was saved or cancelled from another (private) message,
        so it never raises: a failure leaves the panel as it was. ``select`` picks the
        reminder to show (by ID, or for a new one by its time and message).
        """
        try:
            self.events = await self.handler._scheduler_service.get_events_for_channel(self.channel_id)
        except Exception:
            logger.warning("Could not reload the reminders of channel %s", self.channel_id, exc_info=True)
            return
        if select is not None:
            self.index = next(
                (
                    index
                    for index, event in enumerate(self.events)
                    if (event.id == select.id if select.id is not None
                        else (event.event_time, event.message) == (select.event_time, select.message))
                ),
                self.index,
            )
        await self._redraw(notice)

    async def _redraw(self, notice: str | None = None) -> None:
        self._refresh_controls()
        if self.message is None:
            return
        try:
            embed, files = await self.build_message()
            if notice:
                embed.description = "\n\n".join(part for part in (notice, embed.description) if part)
            await edit_panel_message(
                self.message,
                embed=embed,
                view=self if self.children else None,
                attachments=files,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            logger.debug("Could not redraw the reminders panel", exc_info=True)

    @discord.ui.select(placeholder="Choose a reminder", row=0)
    async def select_event(self, interaction: discord.Interaction, select: discord.ui.Select):
        value = select.values[0]
        if value.startswith(self.PAGE_PREFIX):
            self.index = int(value[len(self.PAGE_PREFIX):])
        else:
            self.index = next(
                (index for index, event in enumerate(self.events) if event.id == int(value)), self.index
            )
        await self._render(interaction)

    @discord.ui.button(label="Edit reminder", style=discord.ButtonStyle.primary, row=1)
    async def edit(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self.handler._can_manage(interaction, self.author_id, self.channel_id):
            return
        event_id = int(interaction.data["custom_id"].rsplit(":", 1)[1])
        event = next((event for event in self.events if event.id == event_id), None)
        if event is not None:
            event = await self.handler.current_reminder(self.channel_id, event)
        if event is None:
            await self.handler._send_error(interaction, self.handler._no_longer_active(interaction))
            return
        if event.from_calendar:
            await self.handler._send_error(
                interaction,
                tr(
                    interaction,
                    "This ping comes from the server's event pings. Change its time, channel or role under "
                    "**Event pings**; here it can only be cancelled.",
                    "Це сповіщення створене налаштуванням «Сповіщення про події». Час, канал чи роль змінюйте там; "
                    "тут його можна лише скасувати.",
                ),
            )
            return
        if len(event.message) > 4000:
            await self.handler._send_error(
                interaction,
                tr(
                    interaction,
                    "This legacy message exceeds the form limit. Create a shorter reminder, then cancel this one.",
                    "Цей старий текст задовгий для форми. Створіть коротше нагадування, а це скасуйте.",
                ),
            )
            return
        await interaction.response.send_modal(
            EventForm(
                self.handler,
                self.author_id,
                self.channel_id,
                event=event,
                time_zone=await self.handler._time_zone(interaction),
                panel=self,
                locale=interaction,
            )
        )

    @discord.ui.button(label="Cancel reminder", style=discord.ButtonStyle.danger, row=1)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self.handler._can_manage(interaction, self.author_id, self.channel_id):
            return
        event_id = int(interaction.data["custom_id"].rsplit(":", 1)[1])
        event = next((event for event in self.events if event.id == event_id), None)
        if event is None:
            await self.handler._send_error(interaction, self.handler._no_longer_active(interaction))
            return

        async def confirm(confirm_interaction: discord.Interaction):
            await self._confirm_cancel(confirm_interaction, event_id, label)

        label = discord.utils.escape_markdown(_short_label(event.message))
        prompt = ConfirmView(
            interaction.user.id,
            on_confirm=confirm,
            confirm_label=tr(interaction, "Cancel reminder", "Скасувати нагадування"),
            keep_label=tr(interaction, "Keep", "Залишити"),
            kept_title=tr(interaction, "Reminder kept", "Нагадування залишено"),
            kept_description=tr(
                interaction, f"“{label}” is still scheduled.", f"«{label}» і далі заплановане."
            ),
        )
        await interaction.response.send_message(
            embed=build_status_embed(
                title=tr(interaction, f"Cancel “{label}”?", f"Скасувати «{label}»?")[:256],
                description=tr(
                    interaction,
                    "It will not be posted again and cannot be brought back.",
                    "Нагадування більше не надійде, і повернути його не можна.",
                ),
                color=EmbedColors.WARNING,
            ),
            view=prompt,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        try:
            prompt.message = await interaction.original_response()
        except discord.HTTPException:
            logger.debug("Could not load the cancel confirmation message", exc_info=True)

    async def _confirm_cancel(self, interaction: discord.Interaction, event_id: int, label: str):
        if not await self.handler._can_manage(interaction, self.author_id, self.channel_id):
            return
        await interaction.response.defer()
        not_cancelled = tr(interaction, "Reminder not cancelled", "Нагадування не скасовано")
        try:
            cancelled = await self.handler._scheduler_service.cancel_event(self.channel_id, event_id)
        except Exception:
            logger.exception("Could not cancel reminder %s", event_id)
            await interaction.edit_original_response(
                embed=build_status_embed(
                    title=not_cancelled,
                    description=tr(
                        interaction,
                        "The reminder could not be cancelled right now. Try again in a moment.",
                        "Зараз не вдалося скасувати нагадування. Спробуйте ще раз за мить.",
                    ),
                    color=EmbedColors.WARNING,
                ),
                view=None,
            )
            return
        if not cancelled:
            await interaction.edit_original_response(
                embed=build_status_embed(
                    title=not_cancelled,
                    description=self.handler._no_longer_active(interaction),
                    color=EmbedColors.WARNING,
                ),
                view=None,
            )
            return
        await interaction.edit_original_response(
            embed=build_status_embed(
                title=tr(interaction, "Reminder cancelled", "Нагадування скасовано"),
                description=tr(interaction, f"“{label}” was cancelled.", f"«{label}» скасовано."),
                color=EmbedColors.SUCCESS,
            ),
            view=None,
        )
        await self._refresh_after_cancel(event_id, label)

    async def _refresh_after_cancel(self, event_id: int, label: str):
        """Update the list after a cancellation; a failed reload drops the reminder locally."""
        try:
            self.events = await self.handler._scheduler_service.get_events_for_channel(self.channel_id)
        except Exception:
            logger.warning("Could not refresh reminders after cancelling %s", event_id, exc_info=True)
            self.events = [event for event in self.events if event.id != event_id]
        await self._redraw(
            tr(
                self.locale,
                f"“{label}” is cancelled. Reminders left: {len(self.events)}.",
                f"«{label}» скасовано. Лишилося нагадувань: {len(self.events)}.",
            )
            if self.events
            else None
        )

    @discord.ui.button(label="Create reminder", style=discord.ButtonStyle.success, row=1)
    async def create(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handler.open_reminder_form(interaction, panel=self)


class EventHandler:
    """Handles event scheduling Discord commands and the reminder scheduler."""

    GRACE_PERIOD = DEFAULT_GRACE_PERIOD
    SCHEDULER_RESTART_DELAY_SECONDS = 30.0

    def __init__(
        self,
        scheduler_service: IEventSchedulerService,
        bot: commands.Bot,
        admin_user_ids: set[int] | None = None,
        access_policy: AccessPolicy | None = None,
        guild_configuration_service=None,
    ):
        self._scheduler_service, self._bot = scheduler_service, bot
        # Opens **Event pings** (``CalendarHandler.open_pings``) from the reminders panel;
        # None: the bot has no event pings, and the panel no button for them.
        self.open_pings_panel = None
        # Source of the server's timezone, in which reminder times are entered.
        self._guild_configuration_service = guild_configuration_service
        self._admin_user_ids = admin_user_ids or set()
        self._access = access_policy or AccessPolicy(self._admin_user_ids)
        self._scheduler_loop = None
        self._scheduler_stopped = False
        # Occurrences already posted whose bookkeeping could not be saved yet;
        # they are recorded again without being re-posted.
        self._delivered_pending: dict[tuple[int, datetime], DeliveryOutcome] = {}
        self._iteration_active = False
        self._last_run_at: datetime | None = None
        self._last_success_at: datetime | None = None
        self._last_error: str | None = None
        self._last_error_at: datetime | None = None
        self._failed_count = 0
        self._sent_count = 0
        self._missed_count = 0

    async def current_reminder(self, channel_id: int, event: ScheduledEvent) -> ScheduledEvent | None:
        """``event`` as it is stored now, or None when it is no longer active; as it was
        when it cannot be read (saving checks it again)."""
        try:
            active = await self._scheduler_service.get_events_for_channel(channel_id)
        except Exception:
            logger.warning("Could not read reminder %s again", event.id, exc_info=True)
            return event
        return next((found for found in active if found.id == event.id), None)

    async def _send_error(
        self,
        interaction: discord.Interaction,
        description: str,
        *,
        title: str | None = None,
    ):
        """A private problem, ``description`` already in the reader's language."""
        send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
        await send(
            embed=build_status_embed(
                title=title or tr(interaction, "Reminder not saved", "Нагадування не збережено"),
                description=description,
                color=EmbedColors.WARNING,
            ),
            ephemeral=True,
        )

    async def _can_manage(
        self,
        interaction: discord.Interaction,
        author_id: int | None = None,
        channel_id: int | None = None,
    ) -> bool:
        if not await self._access.require_manager(
            interaction, action="manage reminders", action_uk="керувати нагадуваннями"
        ):
            return False
        if author_id is not None and interaction.user.id != author_id:
            await self._send_error(
                interaction,
                tr(
                    interaction,
                    "Only the person who opened this form can submit it.",
                    "Надіслати цю форму може лише той, хто її відкрив.",
                ),
            )
            return False
        if interaction.channel_id is None or (channel_id is not None and interaction.channel_id != channel_id):
            await self._send_error(
                interaction, tr(interaction, "Use this in the reminder's channel.", "Скористайтеся цим у каналі нагадування.")
            )
            return False
        return True

    @staticmethod
    def _no_longer_active(interaction) -> str:
        return tr(
            interaction,
            "This reminder is no longer active. Reopen /reminders.",
            "Це нагадування вже неактивне. Відкрийте /reminders знову.",
        )

    def register_commands(self):
        @self._bot.tree.command(
            name="reminders",
            description="This channel's reminders; server managers create, edit and cancel them",
        )
        async def list_events(interaction: discord.Interaction):
            await self._handle_list_events(interaction)

    async def _time_zone(self, interaction: discord.Interaction) -> str:
        """The server's timezone from ``/settings`` (UTC when unset or unavailable).

        Reminder times are entered in it; the form and the preview name it, so a
        fallback to UTC is visible before anything is saved.
        """
        return await self.server_time_zone(getattr(interaction, "guild_id", None))

    async def open_reminder_form(self, interaction: discord.Interaction, *, panel: EventListView | None = None):
        """Open the empty "Create reminder" form (managers only)."""
        allowed = (
            await self._can_manage(interaction, panel.author_id, panel.channel_id)
            if panel is not None
            else await self._can_manage(interaction)
        )
        if allowed:
            await interaction.response.send_modal(
                EventForm(
                    self,
                    interaction.user.id,
                    interaction.channel_id,
                    time_zone=await self._time_zone(interaction),
                    panel=panel,
                    locale=interaction,
                )
            )

    async def _show_preview(
        self,
        interaction: discord.Interaction,
        date: str,
        time: str,
        message: str,
        repeat_every_days: int | None,
        time_zone: str = DEFAULT_TIME_ZONE,
        *,
        event: ScheduledEvent | None = None,
        panel: EventListView | None = None,
        keep_time: datetime | None = None,
    ):
        """Show what will be saved. ``date`` and ``time`` are when the reminder is posted, in ``time_zone``."""
        if not await self._can_manage(interaction):
            return
        try:
            draft, embed = self.build_preview(
                permissions=getattr(interaction, "permissions", None),
                guild=getattr(interaction, "guild", None),
                channel=getattr(interaction, "channel", None),
                date=date,
                time=time,
                message=message,
                repeat_every_days=repeat_every_days,
                time_zone=time_zone,
                event=event,
                keep_time=keep_time,
                locale=interaction,
            )
        except ValueError as error:
            await self._send_error(interaction, rule_text(interaction, str(error)))
            return
        view = EventPreview(
            self, interaction.user.id, interaction.channel_id, draft, embed, panel=panel, locale=locale_of(interaction)
        )
        await interaction.response.send_message(
            embed=embed,
            view=view,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        view.message = await interaction.original_response()

    def build_preview(
        self,
        *,
        permissions,
        guild,
        channel,
        date: str,
        time: str,
        message: str,
        repeat_every_days: int | None,
        time_zone: str = DEFAULT_TIME_ZONE,
        event: ScheduledEvent | None = None,
        keep_time: datetime | None = None,
        now: datetime | None = None,
        locale=None,
    ) -> tuple[ScheduledEvent, discord.Embed]:
        """(the reminder as it would be saved, its preview), or ``ValueError`` with the reason.

        ``permissions`` are the author's in ``channel``, where the reminder is posted.
        The caller checks that the author may manage reminders. The preview is private,
        in ``locale``; the reasons come from ``services.reminder_rules`` in English.
        """
        message, reminder_time = check_reminder(
            message, repeat_every_days, date=date, time=time, time_zone=time_zone, keep_time=keep_time, now=now
        )
        in_thread = isinstance(channel, discord.Thread)
        problem, role_names, dropped = author_targets(
            permissions, guild, event.role_names if event else ["everyone"], in_thread=in_thread
        )
        if problem:
            raise ValueError(problem)
        blocked, permission_warning = bot_permission_problems(
            channel, getattr(guild, "me", None), role_names, in_thread=in_thread
        )
        if blocked:
            raise ValueError(blocked)
        warnings = [rule_text(locale, permission_warning)] if permission_warning else []
        if dropped and event is None:
            warnings.append(
                tr(
                    locale,
                    "You can't mention @everyone in this channel, so the reminder will be posted without a ping. "
                    "A member who may mention @everyone here can create it with one.",
                    "Ви не можете згадувати @everyone у цьому каналі, тож нагадування вийде без сповіщення. "
                    "Учасник, якому тут можна згадувати @everyone, може створити його зі сповіщенням.",
                )
            )
        elif dropped:
            warnings.append(
                tr(
                    locale,
                    f"You can't mention {format_targets(dropped)} in this channel, so saving turns that ping off. "
                    "Press Discard to keep the reminder as it is.",
                    f"Ви не можете згадувати {format_targets(dropped)} у цьому каналі, тож збереження вимкне це "
                    "сповіщення. Натисніть «Відкинути», щоб залишити нагадування як є.",
                )
            )
        draft = ScheduledEvent(
            event.id if event else None,
            reminder_time,
            role_names,
            message,
            repeat_every_days,
        )
        targets = format_targets(role_names, locale)
        embed = build_status_embed(
            title=(
                tr(locale, "Preview reminder changes", "Перегляд змін нагадування") if event
                else tr(locale, "Preview reminder", "Перегляд нагадування")
            ),
            description=tr(locale, "Check the time and the message, then save. ", "Перевірте час і текст, тоді збережіть. ")
            + (
                tr(locale, f"The reminder will ping {targets}.", f"Нагадування сповістить {targets}.")
                if role_names != [NO_PING]
                else tr(locale, "The reminder will be posted without a ping.", "Нагадування вийде без сповіщення.")
            ),
        )
        embed.add_field(
            name=tr(locale, "Posted", "Коли вийде"),
            value=self._format_discord_timestamp(reminder_time),
            inline=False,
        )
        embed.add_field(
            name=tr(locale, "Server time", "Час сервера"),
            value=f"{reminder_time.astimezone(ZoneInfo(time_zone)):%Y-%m-%d %H:%M %Z} · {time_zone}",
            inline=False,
        )
        repeat = self._format_repeat(repeat_every_days, locale)
        if repeat_every_days is not None:
            # Said here, where the time is chosen, and not again every time the reminder is shown.
            repeat += tr(
                locale,
                ", always at the same UTC time. Local time moves by an hour when the clocks change.",
                ", завжди в той самий час за UTC. Коли годинники переводять, місцевий час зсувається на годину.",
            )
        embed.add_field(name=tr(locale, "Repeat", "Повтор"), value=repeat, inline=False)
        if warnings:
            embed.color = EmbedColors.WARNING
            embed.add_field(
                name=tr(locale, "No ping", "Без сповіщення"), value="\n\n".join(warnings)[:1024], inline=False
            )
        for offset in range(0, len(message), 950):
            embed.add_field(
                name=tr(locale, "Message", "Текст") if offset == 0 else tr(locale, "Message (continued)", "Текст (далі)"),
                value=message[offset : offset + 950],
                inline=False,
            )
        embed.set_footer(
            text=tr(
                locale,
                "The server's time zone is set in /settings.",
                "Часовий пояс сервера задають у /settings.",
            )
        )
        return draft, embed

    async def server_time_zone(self, guild_id: int | None) -> str:
        """The server's timezone from ``/settings`` (UTC when unset or unavailable)."""
        service = self._guild_configuration_service
        if guild_id is None or service is None:
            return DEFAULT_TIME_ZONE
        try:
            settings = await service.get_settings(guild_id)
        except Exception:
            logger.warning("Could not load the timezone of guild %s; using UTC", guild_id, exc_info=True)
            return DEFAULT_TIME_ZONE
        return canonical_time_zone(getattr(settings, "time_zone", None)) or DEFAULT_TIME_ZONE

    async def open_pings(self, interaction: discord.Interaction) -> None:
        """The reminders panel's **Event pings** button."""
        if self.open_pings_panel is None:
            await self._send_error(
                interaction,
                tr(interaction, "Event pings are unavailable right now.", "Сповіщення про події зараз недоступні."),
                title=tr(interaction, "Event pings unavailable", "Сповіщення про події недоступні"),
            )
            return
        await self.open_pings_panel(interaction)

    async def can_manage_member(self, member, guild_id: int | None) -> bool:
        """Whether ``member`` may create reminders in ``guild_id`` (a server manager)."""
        return await self._access.is_guild_manager(member, guild_id)

    def preview_view(self, author_id: int, channel_id: int, draft: ScheduledEvent, embed: discord.Embed) -> "EventPreview":
        """Save and Discard buttons for a preview, usable only by ``author_id``."""
        return EventPreview(self, author_id, channel_id, draft, embed)

    def _author_targets(self, interaction, role_names) -> tuple[str | None, list[str], list[str]]:
        """(blocking problem, targets the author may ping, targets dropped) for whoever
        saves a reminder: ``services.reminder_rules.author_targets`` with the author's
        permissions in the channel the command was used in."""
        return author_targets(
            getattr(interaction, "permissions", None),
            getattr(interaction, "guild", None),
            role_names,
            in_thread=isinstance(getattr(interaction, "channel", None), discord.Thread),
        )

    @staticmethod
    def _channel_permission_problems(interaction, role_names) -> tuple[str | None, str | None]:
        """(blocking problem, warning) about the bot's permissions where the reminder will post.

        Slash commands work in channels the bot cannot write to, so without this check
        a reminder could be saved that can never be delivered.
        """
        channel = getattr(interaction, "channel", None)
        return bot_permission_problems(
            channel,
            getattr(getattr(interaction, "guild", None), "me", None),
            role_names,
            in_thread=isinstance(channel, discord.Thread),
        )

    async def _handle_list_events(self, interaction: discord.Interaction):
        unavailable = tr(interaction, "Reminders unavailable", "Нагадування недоступні")
        if interaction.channel_id is None:
            await self._send_error(
                interaction, tr(interaction, "Use /reminders in a channel.", "Скористайтеся /reminders у каналі."), title=unavailable
            )
            return
        # Defer privately so errors stay private; the panel itself is posted publicly.
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            events = await self._scheduler_service.get_events_for_channel(interaction.channel_id)
        except Exception:
            logger.exception("Could not load reminders for channel %s", interaction.channel_id)
            await self._send_error(
                interaction,
                tr(
                    interaction,
                    "The reminders could not be loaded right now. Try /reminders again in a moment.",
                    "Зараз не вдалося завантажити нагадування. Спробуйте /reminders ще раз за мить.",
                ),
                title=unavailable,
            )
            return
        view = EventListView(
            self,
            interaction.user.id,
            interaction.channel_id,
            events,
            await self._access.can_manage(interaction),
            pings=self.open_pings_panel is not None and getattr(interaction, "guild_id", None) is not None,
            # Without reminders the panel stays private, in the reader's language; the list
            # is posted in the channel, in English.
            locale=None if events else locale_of(interaction),
        )
        embed, files = await view.build_message()
        if not events:
            # Nothing to show the channel: the empty state stays private. Managers get
            # the Create button, and the message turns into the list once one is saved.
            if view.children:
                view.message = await interaction.edit_original_response(embed=embed, view=view)
            else:
                await interaction.edit_original_response(embed=embed)
            return
        await interaction.edit_original_response(content=tr(interaction, "Reminders ready.", "Нагадування готові."))
        view.message = await interaction.followup.send(
            embed=embed,
            view=view,
            wait=True,
            ephemeral=False,
            files=files,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            logger.debug("Could not remove the private reminders receipt", exc_info=True)

    # ------------------------------------------------------------------ scheduler

    def start_scheduler_task(self):
        if self._scheduler_loop and self._scheduler_loop.is_running():
            return
        self._scheduler_stopped = False

        @tasks.loop(minutes=1)
        async def check_scheduled_events():
            # The next pass right after the next full minute, where reminders are set: a
            # minute counted from the start would post every one of them up to 59 s late.
            check_scheduled_events.change_interval(seconds=seconds_to_next_minute(datetime.now(UTC)))
            await self.run_scheduler_iteration()

        @check_scheduled_events.error
        async def on_scheduler_error(error: Exception):
            # Safety net: iterations catch their own errors, but never let the loop die.
            self._note_failure(f"Scheduler loop stopped unexpectedly: {error!r}")
            logger.error(
                "Event scheduler loop crashed; restarting in %.0fs",
                self.SCHEDULER_RESTART_DELAY_SECONDS,
                exc_info=(type(error), error, error.__traceback__),
            )
            asyncio.get_running_loop().call_later(self.SCHEDULER_RESTART_DELAY_SECONDS, self._restart_scheduler)

        self._scheduler_loop = check_scheduled_events
        check_scheduled_events.start()

    def stop_scheduler_task(self):
        self._scheduler_stopped = True
        if self._scheduler_loop is not None:
            self._scheduler_loop.cancel()

    async def shutdown_scheduler(self, timeout: float = 10.0) -> None:
        """Stop the scheduler, letting a running pass finish first.

        Cancelling between "the ping was posted" and "the delivery was recorded" would
        make the restarted bot post the same @everyone ping again.
        """
        self._scheduler_stopped = True
        deadline = asyncio.get_running_loop().time() + timeout
        while self._iteration_active and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.05)
        if self._scheduler_loop is not None:
            self._scheduler_loop.cancel()

    def _restart_scheduler(self):
        if self._scheduler_stopped or self._scheduler_loop is None or self._scheduler_loop.is_running():
            return
        try:
            self._scheduler_loop.start()
            logger.info("Event scheduler loop restarted")
        except RuntimeError:
            logger.exception("Could not restart the event scheduler loop")

    def is_scheduler_running(self) -> bool:
        return bool(self._scheduler_loop and self._scheduler_loop.is_running())

    def scheduler_health(self) -> SchedulerHealth:
        return SchedulerHealth(
            running=self.is_scheduler_running(),
            last_run_at=self._last_run_at,
            last_success_at=self._last_success_at,
            last_error=self._last_error,
            last_error_at=self._last_error_at,
            failed_count=self._failed_count,
            sent_count=self._sent_count,
            missed_count=self._missed_count,
        )

    def _note_failure(self, message: str):
        self._failed_count += 1
        self._last_error = message[:500]
        self._last_error_at = datetime.now(UTC)

    async def run_scheduler_iteration(self) -> None:
        """One scheduler pass. Never raises: every failure is logged and recorded."""
        self._iteration_active = True
        try:
            await self._run_scheduler_iteration()
        finally:
            self._iteration_active = False

    async def _run_scheduler_iteration(self) -> None:
        self._last_run_at = datetime.now(UTC)
        try:
            batch = await self._scheduler_service.claim_due_events(self.GRACE_PERIOD)
        except Exception as error:
            self._note_failure(f"Could not load due reminders: {error}")
            logger.exception("Could not load due reminders; retrying next minute")
            return
        for event in batch.missed:
            self._missed_count += 1
            logger.warning(
                "Reminder #%s in channel %s was not posted: %s",
                event.id,
                event.channel_id,
                event.last_error,
            )
        due_keys = {(event.id, event.event_time) for event in batch.due}
        self._delivered_pending = {key: value for key, value in self._delivered_pending.items() if key in due_keys}
        for event in batch.due:
            if self._scheduler_stopped and self._scheduler_loop is not None:
                # Shutting down: leave the rest due; they are sent after the restart.
                break
            try:
                await self._deliver(event)
            except Exception as error:
                self._note_failure(f"Reminder #{event.id}: {error}")
                logger.exception("Unexpected failure while delivering reminder #%s", event.id)
        self._last_success_at = datetime.now(UTC)

    async def _deliver(self, event: ScheduledEvent) -> None:
        key = (event.id, event.event_time)
        outcome = self._delivered_pending.get(key)
        if outcome is None:
            outcome = await self._attempt_send(event)
            if outcome.delivered:
                self._sent_count += 1
                self._delivered_pending[key] = outcome
            else:
                self._note_failure(f"Reminder #{event.id}: {outcome.error}")
                log = logger.warning if outcome.retry else logger.error
                log(
                    "Reminder #%s in channel %s failed (%s): %s",
                    event.id,
                    event.channel_id,
                    "will retry" if outcome.retry else "not retrying",
                    outcome.error,
                )
        try:
            await self._scheduler_service.record_delivery(
                event,
                delivered=outcome.delivered,
                error=outcome.error,
                retry=outcome.retry,
                deactivate=outcome.deactivate,
            )
        except Exception as error:
            self._note_failure(f"Could not record reminder #{event.id}: {error}")
            logger.exception("Could not record delivery of reminder #%s; retrying next minute", event.id)
            return
        self._delivered_pending.pop(key, None)

    async def _resolve_channel(self, channel_id: int | None):
        """Return (channel, failure outcome)."""
        if channel_id is None:
            return None, DeliveryOutcome(False, "Reminder has no channel.", retry=False)
        channel = self._bot.get_channel(channel_id)
        if channel is not None:
            return channel, None
        try:
            return await self._bot.fetch_channel(channel_id), None
        except discord.NotFound:
            return None, DeliveryOutcome(False, "The channel no longer exists.", deactivate=True)
        except discord.Forbidden:
            return None, DeliveryOutcome(False, "The bot can no longer access this channel.", retry=False)
        except discord.HTTPException as error:
            return None, self._http_failure(error, "loading the channel")
        except (TimeoutError, aiohttp.ClientError, OSError) as error:
            return None, DeliveryOutcome(False, f"Network error while loading the channel: {error}", retry=True)

    @staticmethod
    def _http_failure(error: discord.HTTPException, action: str) -> DeliveryOutcome:
        status = getattr(error, "status", 0) or 0
        transient = status >= 500 or status == 429
        detail = getattr(error, "text", "") or str(error)
        return DeliveryOutcome(False, f"Discord error {status} while {action}: {detail}", retry=transient)

    async def _attempt_send(self, event: ScheduledEvent) -> DeliveryOutcome:
        channel, failure = await self._resolve_channel(event.channel_id)
        if failure is not None:
            return failure
        if not hasattr(channel, "send"):
            return DeliveryOutcome(False, "This channel cannot receive messages.", retry=False)
        # The same for every attempt at this occurrence: when Discord posted the ping but its
        # answer was lost, the next attempt gets that message instead of pinging again.
        nonce = send_nonce("reminder", event.id, event.event_time.timestamp())
        try:
            details = parse_details(event.calendar_details) if event.from_calendar else None
            if details is not None:
                warning = await self._send_calendar_ping(channel, event.role_names, details, nonce)
            else:
                warning = await self._send_event_notification(channel, event.role_names, event.message, nonce)
        except discord.Forbidden:
            return DeliveryOutcome(False, "Missing permission to send messages in this channel.", retry=False)
        except discord.NotFound:
            return DeliveryOutcome(False, "The channel no longer exists.", deactivate=True)
        except discord.HTTPException as error:
            return self._http_failure(error, "sending the reminder")
        except (TimeoutError, aiohttp.ClientError, OSError) as error:
            return DeliveryOutcome(False, f"Network error while sending the reminder: {error}", retry=True)
        except Exception as error:
            logger.exception("Unexpected error while sending reminder #%s", event.id)
            return DeliveryOutcome(False, f"Unexpected error while sending the reminder: {error}", retry=True)
        return DeliveryOutcome(True, warning)

    @staticmethod
    def _find_role(guild, name: str):
        return find_role(guild, name)

    def _resolve_mentions(self, guild, role_names: list[str]):
        """Return (mention text, allowed mentions, missing role names)."""
        names = [str(name).strip() for name in role_names or () if str(name).strip()] or ["everyone"]
        parts, roles, missing = [], [], []
        everyone = False
        for name in names:
            lowered = name.casefold()
            if lowered == NO_PING:
                continue
            if lowered in EVERYONE_NAMES or lowered in HERE_NAMES:
                everyone = True
                parts.append("@here" if lowered in HERE_NAMES else "@everyone")
                continue
            role = self._find_role(guild, name)
            if role is None:
                missing.append(name)
            elif getattr(role, "is_default", lambda: False)():
                everyone = True
                parts.append("@everyone")
            elif role not in roles:
                roles.append(role)
                parts.append(role.mention)
        allowed = discord.AllowedMentions(
            everyone=everyone,
            users=False,
            roles=roles if roles else False,
            replied_user=False,
        )
        return " ".join(dict.fromkeys(parts)), allowed, missing

    async def _send_event_notification(
        self,
        channel: discord.abc.Messageable,
        role_names: list[str],
        message: str,
        nonce: int | None = None,
    ) -> str | None:
        """Post a reminder pinging its roles (or @everyone). Returns a warning, if any."""
        mentions, allowed, missing = self._resolve_mentions(getattr(channel, "guild", None), role_names)
        content = f"{mentions}\n{message}" if mentions else message
        chunks = _chunk_message(content)
        # The first chunk carries the ping; failures there propagate so the send is retried.
        await channel.send(chunks[0], allowed_mentions=allowed, nonce=nonce)
        warnings = []
        for chunk in chunks[1:]:
            try:
                await channel.send(chunk, allowed_mentions=discord.AllowedMentions.none())
            except Exception as error:
                # Once the ping went out, a retry would ping everyone again: treat the
                # reminder as delivered and record the partial post instead.
                logger.warning("Reminder continuation could not be posted: %s", describe_error(error))
                warnings.append(f"Only part of the reminder was posted: {error}")
                break
        if missing:
            warnings.append(_missing_roles(missing))
        return " ".join(warnings)[:500] or None

    async def _send_calendar_ping(
        self, channel, role_names: list[str], details, nonce: int | None = None
    ) -> str | None:
        """Post a calendar ping with its picture (``handlers/calendar_ping_post.py``)."""
        mentions, allowed, missing = self._resolve_mentions(getattr(channel, "guild", None), role_names)
        post = await build_post(details, mentions)
        warnings = []
        file = post.file()
        if file is None:
            await channel.send(post.content, embed=post.embed, allowed_mentions=allowed, nonce=nonce)
        else:
            try:
                await channel.send(post.content, embed=post.embed, file=file, allowed_mentions=allowed, nonce=nonce)
            except discord.Forbidden:
                # Most likely no Attach Files here: nothing was posted, so posting again
                # without the picture pings once. Without Send Messages this raises again.
                await channel.send(post.content, embed=post.plain_embed, allowed_mentions=allowed, nonce=nonce)
                warnings.append("Posted without the picture: the bot may not attach files in this channel.")
        if missing:
            warnings.append(_missing_roles(missing))
        return " ".join(warnings)[:500] or None

    @staticmethod
    def _format_discord_timestamp(value: datetime) -> str:
        unix_ts = int(value.timestamp())
        return f"<t:{unix_ts}:F> (<t:{unix_ts}:R>)"

    @staticmethod
    def _format_repeat(repeat_every_days: int | None, locale=None) -> str:
        if repeat_every_days is None:
            return tr(locale, "Does not repeat", "Не повторюється")
        if repeat_every_days == 1:
            return tr(locale, "Every day", "Щодня")
        days = plural_uk(repeat_every_days, "день", "дні", "днів")
        return tr(
            locale, f"Every {repeat_every_days} days", ("Кожен " if days.endswith("день") else "Кожні ") + days
        )
