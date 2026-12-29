import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, UTC
import logging
import re
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord.ext import commands, tasks

from handlers.command_mentions import mention
from handlers.confirm_view import ConfirmView
from handlers.form_again import FORM_TIMEOUT_SECONDS, FormAgainView, answer_form, offer_form_again
from handlers.i18n import locale_of, tr
from handlers.permissions import AccessPolicy
from handlers.reminder_texts import (
    DISCORD_CODES,
    bot_cannot_mention,
    cannot_mention,
    form_problem,
    last_problem,
    mentioned,
    reminder_name,
    repeat_words,
)
from handlers.ui import (
    EmbedColors,
    OwnedView,
    card_files,
    edit_panel_message,
    failure_embed,
    problem_embed,
    render_card,
    send_nonce,
)
from services import reminder_card_renderer
from services.reminder_card_renderer import ReminderRow
from services.event_scheduler_service import (
    DEFAULT_GRACE_PERIOD,
    IEventSchedulerService,
    PostedPing,
    ScheduledEvent,
)
from handlers.calendar_ping_post import ArtworkLoader, build_post, parse_details
from handlers.calendar_pings import PINGS_BUTTON_ID
from services.calendar_ping_service import post_removal_time
from services.guild_configuration_service import DEFAULT_TIME_ZONE, canonical_time_zone
from services.time_zones import time_zone_label
from services.reminder_rules import (
    EVERYONE_NAMES,
    HERE_NAMES,
    NO_PING,
    ReminderProblem,
    author_targets,
    bot_permission_problems,
    check_reminder,
    find_role,
    ping_labels,
    role_target,
    typed_when,
)
from services.translation_languages import post_locale
from config.logging_config import describe_error

logger = logging.getLogger(__name__)

DISCORD_MESSAGE_LIMIT = 2000
# How much of a reminder the /reminders panel shows: a first line this long is its title,
# and only a text from before the form's limit is longer than the second number.
PANEL_TITLE_LIMIT = 80
PANEL_TEXT_LIMIT = 1900


# Roles one reminder may mention: the form's menu holds as many.
MAX_MENTIONED_ROLES = 5


# Line starts and mentions that Discord formats in a text but not in an embed's title.
_NOT_IN_A_TITLE = re.compile(rf"^\s*(#{{1,3}} |-# |>|```)|{DISCORD_CODES.pattern}|</[^<>]+:\d+>|\]\(")


def split_title(message: str) -> tuple[str | None, str]:
    """A reminder's first line as the panel's title, and the rest of its text under it.

    So the text is read once. Without a title when the first line is too long for one, or
    holds what Discord shows as typed in a title (a heading, a quote, a mention, a time) or formatting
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
    # The message an event ping was posted as, to remove it when its events are over.
    message_id: int | None = None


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


def seconds_to_next_minute(now: datetime) -> float:
    return 60.2 - now.second - now.microsecond / 1_000_000


def when_label(time_zone: str, locale=None) -> str:
    """Label of the form's date/time field; it names the timezone (Discord allows 45 characters)."""
    zone = time_zone_label(time_zone)
    label = tr(locale, f"Date and time ({zone})", f"Дата й час ({zone})")
    return label if len(label) <= 45 else tr(locale, f"When ({zone})", f"Коли ({zone})")[:45]


def _missing_roles(missing: list[str]) -> str:
    """What is stored about roles that no longer exist (``reminder_texts.last_problem`` shows it).

    A role picked in the form is stored by its id, which names nothing once it is deleted."""
    names = [name for name in missing if not name.isdigit()]
    parts = ["Its role was deleted, so it was not pinged."] if len(names) < len(missing) else []
    if names:
        parts.append(f"{'Role' if len(names) == 1 else 'Roles'} not found, so not pinged: {', '.join(names)}")
    return " ".join(parts)


def _clocks_change(zone: ZoneInfo, moment: datetime) -> bool:
    """Whether the clocks of ``zone`` are moved during a year, so a repeat shifts by an hour there."""
    return len({(moment + timedelta(days=days)).astimezone(zone).utcoffset() for days in range(0, 360, 60)}) > 1


@dataclass(frozen=True)
class TypedReminder:
    """The reminder form as it was sent, to open it again when it cannot be saved."""

    when: str
    message: str
    repeat: str
    role_ids: tuple[int, ...]


class EventForm(discord.ui.Modal):
    """Create or edit a reminder: when it is posted, what it says, whom it mentions, how often
    it repeats.

    The date and time are entered in the server's timezone (``/settings``), passed in
    as ``time_zone`` so the label, the default and the parsing all use the same one.
    ``typed`` are the values of a form that could not be saved: it opens again with them.
    """

    def __init__(
        self,
        handler,
        author_id: int,
        channel_id: int,
        *,
        event: ScheduledEvent | None = None,
        time_zone: str = DEFAULT_TIME_ZONE,
        guild=None,
        panel: "EventListView | None" = None,
        typed: TypedReminder | None = None,
        locale=None,
    ):
        super().__init__(
            title=(
                tr(locale, "Edit reminder", "Змінити нагадування") if event
                else tr(locale, "Create reminder", "Створити нагадування")
            ),
            timeout=FORM_TIMEOUT_SECONDS,
        )
        self.handler, self.author_id, self.channel_id, self.event = (
            handler,
            author_id,
            channel_id,
            event,
        )
        self.time_zone = time_zone
        self.guild = guild
        # The /reminders panel this form was opened from; it is redrawn after saving.
        self.panel = panel
        self.locale = locale_of(locale)
        # The problem this form was opened again from (``FormAgainView``).
        self.reopened: FormAgainView | None = None
        zone = ZoneInfo(time_zone)
        # How the form shows the stored time: sent back unchanged, it keeps the stored moment.
        self.stored_when = event.event_time.astimezone(zone).strftime("%Y-%m-%d %H:%M") if event else None
        self.tomorrow = datetime.now(zone) + timedelta(days=1)
        if typed is None:
            typed = TypedReminder(
                when=self.stored_when or "",
                message=event.message if event else "",
                repeat=str(event.repeat_every_days or "") if event else "",
                role_ids=self._stored_roles(),
            )
        self.when = discord.ui.TextInput(
            placeholder=tr(locale, f"20:00 or {self.tomorrow:%d.%m} 20:00", f"20:00 або {self.tomorrow:%d.%m} 20:00"),
            default=typed.when or None,
            max_length=20,
        )
        self.message_input = discord.ui.TextInput(
            style=discord.TextStyle.paragraph,
            default=typed.message or None,
            max_length=4000 if len(typed.message) > 1900 else 1900,
        )
        self.roles = discord.ui.RoleSelect(
            placeholder="@here" if self._mentions_here() else tr(locale, "Nobody", "Нікого"),
            min_values=0,
            max_values=max(MAX_MENTIONED_ROLES, len(typed.role_ids)),
            required=False,
            default_values=[
                discord.SelectDefaultValue(id=role_id, type=discord.SelectDefaultValueType.role)
                for role_id in typed.role_ids
            ],
        )
        self.repeat = discord.ui.TextInput(required=False, default=typed.repeat or None, max_length=3)
        for text, field in (
            (when_label(time_zone, locale), self.when),
            (tr(locale, "Reminder message", "Текст нагадування"), self.message_input),
            (tr(locale, "Who to mention (empty: nobody)", "Кого згадати (порожньо — нікого)"), self.roles),
            (tr(locale, "Repeat every N days (empty: once)", "Повтор кожні N днів (порожньо — один раз)"), self.repeat),
        ):
            self.add_item(discord.ui.Label(text=text, component=field))

    def _stored_roles(self) -> tuple[int, ...]:
        """The roles the edited reminder mentions, as the menu shows them. @everyone is a role
        there too, with the server's id. A role that was deleted is not offered again."""
        if self.event is None or self.guild is None:
            return ()
        found = []
        for name in self.event.role_names or ["everyone"]:
            if name.strip().casefold() in EVERYONE_NAMES:
                found.append(self.guild.id)
            elif name.strip().casefold() not in (NO_PING, *HERE_NAMES):
                role = find_role(self.guild, name)
                if role is not None:
                    found.append(role.id)
        return tuple(dict.fromkeys(found))

    def _mentions_here(self) -> bool:
        """An old reminder to @here, which no menu offers: it stays while the menu is empty."""
        return self.event is not None and any(name.casefold() in HERE_NAMES for name in self.event.role_names)

    def _targets(self) -> list[str]:
        picked = [role_target(role) for role in self.roles.values]
        return picked or (["@here"] if self._mentions_here() else [NO_PING])

    async def on_submit(self, interaction: discord.Interaction):
        if not await self.handler._can_manage(interaction, self.author_id, self.channel_id):
            return
        when, repeat = self.when.value.strip(), self.repeat.value.strip()
        event = self.event
        if event is not None:
            # The reminder as it is now: it may have been posted, or changed on the site,
            # since the panel was drawn.
            event = await self.handler.current_reminder(self.channel_id, event)
            if event is None or event.from_calendar:
                await self.handler._send_gone(interaction)
                return
        # An untouched time keeps the stored instant: a local time inside a
        # clock-change hour could not be entered again.
        keep_time = event.event_time if event is not None and when == self.stored_when else None
        try:
            try:
                days = int(repeat) if repeat else None
            except ValueError:
                raise ReminderProblem("invalid_repeat", "Repeat must be a whole number of days.") from None
            date, time = ("", "") if keep_time else typed_when(when, self.time_zone)
            draft, warnings = self.handler.build_draft(
                permissions=getattr(interaction, "permissions", None),
                guild=getattr(interaction, "guild", None),
                channel=getattr(interaction, "channel", None),
                date=date,
                time=time,
                message=self.message_input.value,
                repeat_every_days=days,
                time_zone=self.time_zone,
                role_names=self._targets(),
                event=event,
                keep_time=keep_time,
                locale=interaction,
            )
        except ReminderProblem as problem:
            await self._explain(interaction, problem, when, repeat)
            return
        await self.handler._show_preview(
            interaction, draft, warnings, self.time_zone, panel=self.panel, reopened=self.reopened
        )

    async def _explain(self, interaction, problem: ReminderProblem, when: str, repeat: str) -> None:
        """Say what is wrong, with the form as it was typed one press away."""
        typed = TypedReminder(
            self.when.value, self.message_input.value, self.repeat.value, tuple(role.id for role in self.roles.values)
        )
        title, text = form_problem(interaction, problem, when=when, repeat=repeat, tomorrow=self.tomorrow)
        about_time = problem.code in {"invalid_time", "time_in_past", "time_does_not_exist", "time_is_ambiguous"}
        await offer_form_again(
            interaction,
            title=title,
            text=text + tr(interaction, " Your text is kept.", " Ваш текст збережено."),
            label=(
                tr(interaction, "Fix the time", "Виправити час") if about_time
                else tr(interaction, "Open the form again", "Відкрити форму знову")
            ),
            make_form=lambda: EventForm(
                self.handler,
                self.author_id,
                self.channel_id,
                event=self.event,
                time_zone=self.time_zone,
                guild=self.guild,
                panel=self.panel,
                typed=typed,
                locale=interaction,
            ),
            reopened=self.reopened,
        )

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        logger.error("Reminder form failed", exc_info=(type(error), error, error.__traceback__))
        await self.handler._send_error(
            interaction,
            tr(interaction, "The reminder was not saved", "Нагадування не збережено"),
            tr(interaction, "Something failed on my side. Try again in a minute.", "Збій на моєму боці. Спробуйте ще раз за хвилину."),
            failed=True,
        )


class EventPreview(OwnedView):
    """Save or discard a draft. Its message becomes one sentence once that is decided.

    ``saved_text`` is that sentence after saving. ``in_chat``: the draft was asked for in the
    chat, so everyone sees it, in an embed under the bot's reply.
    """

    def __init__(
        self,
        handler,
        author_id: int,
        channel_id: int,
        event: ScheduledEvent,
        saved_text: str,
        *,
        panel: "EventListView | None" = None,
        in_chat: bool = False,
        locale=None,
    ):
        super().__init__(author_id, timeout=FORM_TIMEOUT_SECONDS)
        self.handler, self.channel_id, self.event = handler, channel_id, event
        self.saved_text = saved_text
        self.panel = panel
        self.in_chat = in_chat
        self.locale = locale
        self.saving = False
        self.save.label = tr(locale, "Save reminder", "Зберегти нагадування")
        self.discard.label = tr(locale, "Discard", "Відкинути")

    def _ended(self, text: str) -> dict:
        """The message with ``text`` instead of the draft; the chat reply above it stays."""
        if self.in_chat:
            return {"embed": discord.Embed(description=text, color=EmbedColors.INFO), "view": None}
        return {"content": text, "embed": None, "view": None}

    def _not_saved(self) -> str:
        return tr(self.locale, "The reminder was not saved.", "Нагадування не збережено.")

    async def on_timeout(self) -> None:
        if not self.in_chat or self.message is None:
            await super().on_timeout()
            return
        # Everyone reads this one: without its buttons it would look like a saved reminder.
        try:
            await edit_panel_message(self.message, **self._ended(self._not_saved()))
        except discord.HTTPException:
            logger.debug("Could not close an expired reminder draft", exc_info=True)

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

    @discord.ui.button(label="Save reminder", style=discord.ButtonStyle.primary)
    async def save(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self.handler._can_manage(interaction, self.author_id, self.channel_id):
            return
        if self.saving:
            await self._already_submitted(interaction)
            return
        not_saved = tr(interaction, "The reminder was not saved", "Нагадування не збережено")
        problem, targets, _ = self.handler._author_targets(interaction, self.event.role_names)
        if problem or targets != list(self.event.role_names):
            await self.handler._send_error(
                interaction,
                not_saved,
                tr(
                    interaction,
                    f"Your permissions in this channel changed. Create the reminder again in {mention('reminders')}.",
                    f"Ваші дозволи в цьому каналі змінилися. Створіть нагадування знову в {mention('reminders')}.",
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
                not_saved,
                tr(
                    interaction,
                    "Something failed on my side. Press **Save reminder** again in a minute.",
                    "Збій на моєму боці. Натисніть **Зберегти нагадування** ще раз за хвилину.",
                ),
                failed=True,
            )
            return
        if not saved:
            self.saving = False
            if event.event_time <= datetime.now(UTC):
                await self.handler._send_error(
                    interaction,
                    not_saved,
                    tr(
                        interaction,
                        f"Its time passed while this preview was open. Create it again in {mention('reminders')}.",
                        f"Його час минув, поки перегляд був відкритий. Створіть його знову в {mention('reminders')}.",
                    ),
                )
            else:
                await self.handler._send_gone(interaction)
            return
        self.stop()
        await interaction.edit_original_response(
            **self._ended(self.saved_text), allowed_mentions=discord.AllowedMentions.none()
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
        await interaction.response.edit_message(**self._ended(self._not_saved()))


class EventListView(OwnedView):
    """The channel's reminders in one private message: a menu, and for managers create, edit
    and cancel.

    It also serves a channel without reminders, where managers still get **Create reminder**.
    In a server it carries **Event pings** too, the server's pings before calendar events
    and Bear Traps (``handlers/calendar_pings.py``): reminders are where managers look for
    them, and members may see what is set there.

    ``locale`` is the reader's language (``handlers.i18n``); the picture is English.
    """

    # A private message can be changed for 15 minutes only.
    PANEL_TIMEOUT_SECONDS = 840.0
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
        guild=None,
        pings: bool = False,
        locale=None,
    ):
        super().__init__(author_id, timeout=self.PANEL_TIMEOUT_SECONDS)
        self.handler, self.channel_id, self.events = handler, channel_id, list(events)
        self.can_manage = can_manage
        # Names the roles, which reminders keep by their ids.
        self.guild = guild
        self.locale = locale
        self.index = 0
        self.select_event.placeholder = tr(locale, "Choose a reminder", "Оберіть нагадування")
        self.create.label = tr(locale, "Create reminder", "Створити нагадування")
        self.edit.label = tr(locale, "Edit reminder", "Змінити нагадування")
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

    def _name(self, event: ScheduledEvent) -> str:
        """What the reminder is called in the menu, a question and the picture."""
        return reminder_name(event) or tr(self.locale, "Reminder", "Нагадування")

    def _menu_start(self) -> int:
        if len(self.events) <= self.MENU_SIZE:
            return 0
        return self.index // self.MENU_PAGE_SIZE * self.MENU_PAGE_SIZE

    def _refresh_controls(self):
        self.index = min(max(0, self.index), max(0, len(self.events) - 1))
        # Members only browse; an empty channel has nothing to pick, edit or cancel.
        shown = self.events[self.index] if self.events else None
        wanted = [self.select_event] if shown is not None else []
        if self.can_manage:
            wanted.append(self.create)
            # A ping before an event is set under **Event pings**; here it can be cancelled.
            if shown is not None and not shown.from_calendar:
                wanted.append(self.edit)
            if shown is not None:
                wanted.append(self.cancel)
        if self.pings_button is not None:
            wanted.append(self.pings_button)
        if list(self.children) != wanted:
            self.clear_items()
            for item in wanted:
                self.add_item(item)
        if shown is None:
            return
        self.edit.custom_id = f"event:edit:{shown.id}"
        self.cancel.custom_id = f"event:cancel:{shown.id}"
        self.cancel.label = (
            tr(self.locale, "Cancel this ping", "Скасувати це сповіщення") if shown.from_calendar
            else tr(self.locale, "Cancel reminder", "Скасувати нагадування")
        )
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
                )
            )
        options.extend(
            discord.SelectOption(
                label=f"#{index + 1} {self._option(event)}"[:100],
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
                )
            )
        self.select_event.options = options

    def _option(self, event: ScheduledEvent) -> str:
        if not event.from_calendar:
            return self._name(event)
        kind = tr(self.locale, "event ping", "сповіщення про подію")
        return f"{reminder_name(event, 60) or tr(self.locale, 'Reminder', 'Нагадування')} ({kind})"

    def card_rows(self) -> list[ReminderRow]:
        """Every reminder of the channel as a row of the dashboard card, in plain English words."""
        return [
            ReminderRow(
                number=number,
                when=event.event_time,
                message=reminder_name(event, 160),
                repeat_every_days=event.repeat_every_days,
                targets=", ".join(ping_labels(event.role_names, self.guild)) or "nobody",
                has_problem=bool(event.last_error),
            )
            for number, event in enumerate(self.events, 1)
        ]

    async def build_message(self) -> tuple[discord.Embed, list[discord.File]]:
        """The selected reminder's text with the dashboard card of all reminders.

        The card is drawn again for every selection (it highlights the selected
        reminder); without one the text says what the card would.
        """
        if not self.events:
            return self.empty_embed(), []
        card = await render_card(
            reminder_card_renderer.render_reminders_card,
            self.card_rows(),
            datetime.now(UTC),
            selected=self.index,
        )
        embed = self.embed(with_card=card is not None)
        if card:
            embed.set_image(url=f"attachment://{reminder_card_renderer.CARD_FILENAME}")
        return embed, card_files(
            card,
            reminder_card_renderer.CARD_FILENAME,
            tr(self.locale, "The reminders of this channel", "Нагадування цього каналу"),
        )

    def empty_embed(self) -> discord.Embed:
        return discord.Embed(
            title=tr(self.locale, "No reminders in this channel", "У цьому каналі немає нагадувань"),
            description=(
                None if self.can_manage
                else tr(self.locale, "A server manager can create one.", "Створити його може менеджер сервера.")
            ),
            color=EmbedColors.INFO,
        )

    def embed(self, *, with_card: bool = True) -> discord.Embed:
        """The selected reminder: its whole text, when it comes, whom it mentions and what went
        wrong. ``with_card``: the picture beside it already says how often it repeats, except
        for one that went wrong, where it says ``problem`` in that place."""
        if not self.events:
            return self.empty_embed()
        locale = self.locale
        event = self.events[self.index]
        moment = f"<t:{int(event.event_time.timestamp())}"
        whom = mentioned(event.role_names, self.guild, locale)
        whom = (
            tr(locale, f"mentions {whom}", f"згадує {whom}") if whom
            else tr(locale, "mentions nobody", "нікого не згадує")
        )
        if event.from_calendar:
            title = discord.utils.escape_markdown(self._name(event))
            text = ""
            facts = [
                f"{moment}:F>, {moment}:R>, {whom}",
                tr(locale, "Set under Event pings.", "Налаштовано у «Сповіщеннях про події».")
                + (
                    tr(locale, " Here you can cancel this one.", " Тут можна скасувати лише це сповіщення.")
                    if self.can_manage
                    else ""
                ),
            ]
        else:
            title, text = split_title(event.message)
            if len(text) > PANEL_TEXT_LIMIT:
                text = text[: PANEL_TEXT_LIMIT - 1] + "…"
            repeat = "" if with_card and not event.last_error else repeat_words(event.repeat_every_days, locale)
            facts = [
                tr(locale, "Next time: ", "Наступний раз: ")
                + ", ".join(part for part in (f"{moment}:F>", repeat, whom) if part)
            ]
        if event.last_error:
            problem = discord.utils.escape_markdown(last_problem(locale, event.last_error))[:600]
            facts.append(tr(locale, "Last time it went wrong: ", "Минулого разу не вдалося: ") + problem)
        return discord.Embed(
            title=title or tr(locale, f"Reminder #{self.index + 1}", f"Нагадування #{self.index + 1}"),
            description="\n\n".join(part for part in (text, "\n".join(facts)) if part),
            color=EmbedColors.WARNING if event.last_error else EmbedColors.INFO,
        )

    async def _render(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self._refresh_controls()
        embed, files = await self.build_message()
        # Kept fresh: a private message is edited through the last press for 15 minutes only.
        self.message = await interaction.edit_original_response(
            embed=embed,
            view=self,
            attachments=files,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def reload(self, *, select: ScheduledEvent | None = None) -> None:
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
        await self._redraw()

    async def _redraw(self) -> None:
        self._refresh_controls()
        if self.message is None:
            return
        try:
            embed, files = await self.build_message()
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

    @discord.ui.button(label="Create reminder", style=discord.ButtonStyle.primary, row=1)
    async def create(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.handler.open_reminder_form(interaction, panel=self)

    @discord.ui.button(label="Edit reminder", style=discord.ButtonStyle.secondary, row=1)
    async def edit(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self.handler._can_manage(interaction, self.author_id, self.channel_id):
            return
        event_id = int(interaction.data["custom_id"].rsplit(":", 1)[1])
        event = next((event for event in self.events if event.id == event_id), None)
        if event is not None:
            event = await self.handler.current_reminder(self.channel_id, event)
        if event is None or event.from_calendar:
            await self.handler._send_gone(interaction)
            return
        if len(event.message) > 4000:
            await self.handler._send_error(
                interaction,
                tr(interaction, "This text is too long for the form", "Цей текст задовгий для форми"),
                tr(
                    interaction,
                    "Create a shorter reminder, then cancel this one.",
                    "Створіть коротше нагадування, а це скасуйте.",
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
                guild=getattr(interaction, "guild", None),
                panel=self,
                locale=interaction,
            )
        )

    @discord.ui.button(label="Cancel reminder", style=discord.ButtonStyle.secondary, row=1)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self.handler._can_manage(interaction, self.author_id, self.channel_id):
            return
        event_id = int(interaction.data["custom_id"].rsplit(":", 1)[1])
        event = next((event for event in self.events if event.id == event_id), None)
        if event is None:
            await self.handler._send_gone(interaction)
            return

        async def confirm(confirm_interaction: discord.Interaction):
            await self._confirm_cancel(confirm_interaction, event)

        name = discord.utils.escape_markdown(self._name(event))
        if event.from_calendar:
            title = tr(interaction, f"Cancel the ping for {name}?", f"Скасувати сповіщення про {name}?")
            text = tr(
                interaction,
                "Only this ping is cancelled. The next ones go out as usual.",
                "Скасується лише це сповіщення. Наступні вийдуть, як завжди.",
            )
            confirm_label = tr(interaction, "Cancel this ping", "Скасувати це сповіщення")
            kept = (
                tr(interaction, "Ping kept", "Сповіщення залишено"),
                tr(interaction, f"The ping for {name} goes out as planned.", f"Сповіщення про {name} вийде за планом."),
            )
        else:
            title = tr(interaction, f"Cancel “{name}”?", f"Скасувати «{name}»?")
            text = tr(
                interaction,
                "It will not be posted again and cannot be brought back.",
                "Нагадування більше не надійде, і повернути його не можна.",
            )
            confirm_label = tr(interaction, "Cancel reminder", "Скасувати нагадування")
            kept = (
                tr(interaction, "Reminder kept", "Нагадування залишено"),
                tr(interaction, f"“{name}” is still scheduled.", f"«{name}» і далі заплановане."),
            )
        prompt = ConfirmView(
            interaction.user.id,
            on_confirm=confirm,
            confirm_label=confirm_label,
            keep_label=tr(interaction, "Keep", "Залишити"),
            kept_title=kept[0],
            kept_description=kept[1],
        )
        await interaction.response.send_message(
            embed=problem_embed(title[:256], text),
            view=prompt,
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        try:
            prompt.message = await interaction.original_response()
        except discord.HTTPException:
            logger.debug("Could not load the cancel confirmation message", exc_info=True)

    async def _confirm_cancel(self, interaction: discord.Interaction, event: ScheduledEvent):
        if not await self.handler._can_manage(interaction, self.author_id, self.channel_id):
            return
        await interaction.response.defer()
        try:
            cancelled = await self.handler._scheduler_service.cancel_event(self.channel_id, event.id)
        except Exception:
            logger.exception("Could not cancel reminder %s", event.id)
            await interaction.edit_original_response(
                embed=failure_embed(
                    tr(interaction, "The reminder was not cancelled", "Нагадування не скасовано"),
                    tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
                ),
                view=None,
            )
            return
        name = discord.utils.escape_markdown(self._name(event))
        answer = (
            discord.Embed(
                title=(
                    tr(interaction, "Ping cancelled", "Сповіщення скасовано") if event.from_calendar
                    else tr(interaction, "Reminder cancelled", "Нагадування скасовано")
                ),
                description=tr(interaction, f"“{name}” will not be posted.", f"«{name}» не вийде."),
                color=EmbedColors.SUCCESS,
            )
            if cancelled
            else problem_embed(*self.handler._no_longer_active(interaction))
        )
        await interaction.edit_original_response(embed=answer, view=None)
        await self._refresh_after_cancel(event.id)

    async def _refresh_after_cancel(self, event_id: int):
        """Update the list after a cancellation; a failed reload drops the reminder locally."""
        try:
            self.events = await self.handler._scheduler_service.get_events_for_channel(self.channel_id)
        except Exception:
            logger.warning("Could not refresh reminders after cancelling %s", event_id, exc_info=True)
            self.events = [event for event in self.events if event.id != event_id]
        await self._redraw()


class EventHandler:
    """Handles event scheduling Discord commands and the reminder scheduler."""

    GRACE_PERIOD = DEFAULT_GRACE_PERIOD
    # Posts of old event pings removed in one pass, so a backlog never holds up the reminders.
    OLD_PINGS_PER_PASS = 5
    # A post Discord fails to remove for this long is left where it is.
    GIVE_UP_REMOVING_AFTER = timedelta(days=1)
    SCHEDULER_RESTART_DELAY_SECONDS = 30.0

    def __init__(
        self,
        scheduler_service: IEventSchedulerService,
        bot: commands.Bot,
        admin_user_ids: set[int] | None = None,
        access_policy: AccessPolicy | None = None,
        guild_configuration_service=None,
        load_artwork: ArtworkLoader | None = None,
    ):
        self._scheduler_service, self._bot = scheduler_service, bot
        # Pictures of events that are not bundled with the bot, for the event pings.
        self._load_artwork = load_artwork
        # Opens **Event pings** (``CalendarHandler.open_pings``) from the reminders panel;
        # None: the bot has no event pings, and the panel no button for them.
        self.open_pings_panel = None
        # Source of the server's timezone, in which reminder times are entered.
        self._guild_configuration_service = guild_configuration_service
        self._admin_user_ids = admin_user_ids or set()
        self._access = access_policy or AccessPolicy(self._admin_user_ids)
        self._scheduler_loop = None
        self._scheduler_stopped = False
        # Occurrences already posted whose bookkeeping could not be saved yet: they are
        # recorded again, without being re-posted, until it works.
        self._delivered_pending: dict[tuple[int, datetime], tuple[ScheduledEvent, DeliveryOutcome]] = {}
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

    @staticmethod
    async def _send_error(interaction: discord.Interaction, title: str, text: str, *, failed: bool = False):
        """A private refusal in the reader's language: what happened, then what to do.
        ``failed``: the bot or a service is at fault, not the reader."""
        send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
        await send(embed=(failure_embed if failed else problem_embed)(title, text), ephemeral=True)

    @staticmethod
    def _no_longer_active(interaction) -> tuple[str, str]:
        reminders = mention("reminders")
        return (
            tr(interaction, "This reminder is over", "Цього нагадування вже немає"),
            tr(interaction, f"Run {reminders} to see the current ones.", f"Актуальні нагадування: {reminders}."),
        )

    async def _send_gone(self, interaction: discord.Interaction) -> None:
        await self._send_error(interaction, *self._no_longer_active(interaction))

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
                tr(interaction, "This reminder is someone else's draft", "Це чернетка іншої людини"),
                tr(
                    interaction,
                    f"Create your own in {mention('reminders')}.",
                    f"Створіть власне нагадування в {mention('reminders')}.",
                ),
            )
            return False
        if interaction.channel_id is None or (channel_id is not None and interaction.channel_id != channel_id):
            await self._send_error(
                interaction,
                tr(interaction, "This reminder is in another channel", "Це нагадування іншого каналу"),
                tr(
                    interaction,
                    f"Run {mention('reminders')} in the channel where it is posted.",
                    f"Виконайте {mention('reminders')} у каналі, де воно виходить.",
                ),
            )
            return False
        return True

    def register_commands(self):
        @self._bot.tree.command(
            name="reminders",
            description="Reminders of this channel and pings before the kingdom's events",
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
                    guild=getattr(interaction, "guild", None),
                    panel=panel,
                    locale=interaction,
                )
            )

    async def _show_preview(
        self,
        interaction: discord.Interaction,
        draft: ScheduledEvent,
        warnings: list[str],
        time_zone: str = DEFAULT_TIME_ZONE,
        *,
        panel: EventListView | None = None,
        reopened: FormAgainView | None = None,
    ):
        """The reminder as its channel will read it, and under it when it comes and what to know."""
        guild = getattr(interaction, "guild", None)
        stamp = f"<t:{int(draft.event_time.timestamp())}:F>"
        view = EventPreview(
            self,
            interaction.user.id,
            interaction.channel_id,
            draft,
            tr(interaction, f"Saved. It is posted {stamp}.", f"Збережено. Вийде {stamp}."),
            panel=panel,
            locale=locale_of(interaction),
        )
        chunks, _, _ = self._post_text(guild, draft.role_names, draft.message)
        embed = discord.Embed(
            description=self._when_text(interaction, draft, time_zone),
            color=EmbedColors.WARNING if warnings else EmbedColors.INFO,
        )
        if len(chunks) > 1:
            warnings = [
                tr(
                    interaction,
                    "The text and the mentions do not fit one message: the rest comes in a second one.",
                    "Текст зі згадками не вміщається в одне повідомлення: решта вийде другим.",
                ),
                *warnings,
            ]
        if warnings:
            embed.description += "\n\n" + "\n\n".join(warnings)
        await answer_form(interaction, reopened=reopened, content=chunks[0], embed=embed, view=view)

    @staticmethod
    def _when_text(source, draft: ScheduledEvent, time_zone: str) -> str:
        """``Posted <t:…:F> (20:00 Europe/Kyiv), then every 2 days``, and what a clock change
        does to a repeat."""
        zone = ZoneInfo(time_zone)
        repeat = repeat_words(draft.repeat_every_days, source)
        stamp = f"<t:{int(draft.event_time.timestamp())}:F> ({draft.event_time.astimezone(zone):%H:%M} {time_zone_label(time_zone)})"
        text = tr(source, f"Posted {stamp}", f"Вийде {stamp}")
        if repeat:
            text += tr(source, f", then {repeat}", f", далі {repeat}")
            if _clocks_change(zone, draft.event_time):
                text += "\n" + tr(
                    source,
                    "It keeps its UTC time: when the clocks change, it comes an hour earlier or later.",
                    "Час за UTC не змінюється: коли годинники переводять, воно виходить на годину раніше чи пізніше.",
                )
        return text

    def build_draft(
        self,
        *,
        permissions,
        guild,
        channel,
        date: str,
        time: str,
        message: str,
        repeat_every_days: int | None,
        role_names: list[str],
        time_zone: str = DEFAULT_TIME_ZONE,
        event: ScheduledEvent | None = None,
        keep_time: datetime | None = None,
        now: datetime | None = None,
        locale=None,
    ) -> tuple[ScheduledEvent, list[str]]:
        """(the reminder as it would be saved, what its author should know), or ``ReminderProblem``.

        ``permissions`` are the author's in ``channel``, where the reminder is posted, and
        ``role_names`` whom they want to mention (``[NO_PING]``: nobody). The caller checks that
        the author may manage reminders. The warnings are in ``locale``.
        """
        message, reminder_time = check_reminder(
            message, repeat_every_days, date=date, time=time, time_zone=time_zone, keep_time=keep_time, now=now
        )
        in_thread = isinstance(channel, discord.Thread)
        problem, targets, dropped = author_targets(permissions, guild, role_names, in_thread=in_thread)
        if problem:
            raise ReminderProblem("cannot_post", problem)
        blocked, bot_warning = bot_permission_problems(
            channel, getattr(guild, "me", None), targets, guild=guild, in_thread=in_thread
        )
        if blocked:
            raise ReminderProblem("bot_cannot_post", blocked)
        warnings = [bot_cannot_mention(locale)] if bot_warning else []
        if dropped:
            warnings.append(cannot_mention(locale, mentioned(dropped, guild, locale)))
        return ScheduledEvent(event.id if event else None, reminder_time, targets, message, repeat_every_days), warnings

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
                tr(interaction, "Event pings are not available now", "Сповіщення про події зараз недоступні"),
                tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
                failed=True,
            )
            return
        await self.open_pings_panel(interaction)

    async def can_manage_member(self, member, guild_id: int | None) -> bool:
        """Whether ``member`` may create reminders in ``guild_id`` (a server manager)."""
        return await self._access.is_guild_manager(member, guild_id)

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

    async def _handle_list_events(self, interaction: discord.Interaction):
        """``/reminders``: the panel, for the person who asked only."""
        if interaction.channel_id is None:
            await self._send_error(
                interaction,
                tr(interaction, "Reminders belong to a channel", "Нагадування належать каналу"),
                tr(interaction, "Run the command in a channel of a server.", "Виконайте команду в каналі сервера."),
            )
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        try:
            events = await self._scheduler_service.get_events_for_channel(interaction.channel_id)
        except Exception:
            logger.exception("Could not load reminders for channel %s", interaction.channel_id)
            await self._send_error(
                interaction,
                tr(interaction, "The reminders did not load", "Нагадування не завантажилися"),
                tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
                failed=True,
            )
            return
        view = EventListView(
            self,
            interaction.user.id,
            interaction.channel_id,
            events,
            await self._access.can_manage(interaction),
            guild=getattr(interaction, "guild", None),
            pings=self.open_pings_panel is not None and getattr(interaction, "guild_id", None) is not None,
            locale=locale_of(interaction),
        )
        embed, files = await view.build_message()
        message = await interaction.edit_original_response(
            embed=embed,
            attachments=files,
            allowed_mentions=discord.AllowedMentions.none(),
            # A member in a channel without reminders gets nothing to press.
            **({"view": view} if view.children else {}),
        )
        if view.children:
            view.message = message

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
        make the restarted bot post the same @everyone ping again. What was posted and not
        recorded gets one more try, because only this process knows it.
        """
        self._scheduler_stopped = True
        deadline = asyncio.get_running_loop().time() + timeout
        while self._iteration_active and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.05)
        if self._scheduler_loop is not None:
            self._scheduler_loop.cancel()
        try:
            async with asyncio.timeout_at(deadline):
                await self._record_delivered()
        except TimeoutError:
            logger.warning("Posted reminders were still not recorded at shutdown")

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
        await self._record_delivered()
        try:
            batch = await self._scheduler_service.claim_due_events(
                self.GRACE_PERIOD, delivered=self._delivered_pending.keys()
            )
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
        for event in batch.due:
            if self._scheduler_stopped and self._scheduler_loop is not None:
                # Shutting down: leave the rest due; they are sent after the restart.
                break
            try:
                await self._deliver(event)
            except Exception as error:
                self._note_failure(f"Reminder #{event.id}: {error}")
                logger.exception("Unexpected failure while delivering reminder #%s", event.id)
        await self._remove_old_pings()
        self._last_success_at = datetime.now(UTC)

    async def _remove_old_pings(self) -> None:
        """Remove a few posts of event pings whose events are over: "starts in 10 min" is no
        news then. Reminders that somebody wrote stay. Never raises."""
        try:
            for post in await self._scheduler_service.posts_to_remove(self.OLD_PINGS_PER_PASS):
                if self._scheduler_stopped and self._scheduler_loop is not None:
                    return
                if not await self._remove_post(post):
                    if datetime.now(UTC) - post.due_at < self.GIVE_UP_REMOVING_AFTER:
                        # Discord does not answer: the others can wait for the next pass too.
                        return
                    logger.warning("Giving up on removing event ping %s", post.message_id)
                await self._scheduler_service.forget_post(post)
        except Exception:
            logger.warning("Could not remove old event pings; trying again next minute", exc_info=True)

    async def _remove_post(self, post: PostedPing) -> bool:
        """Delete a posted ping. True when nothing is left to do: it is gone, or the bot can no
        longer get at it. False when Discord failed and it is worth another try."""
        channel, failure = await self._resolve_channel(post.channel_id)
        if failure is not None:
            return not failure.retry
        try:
            # The bot needs no permission to delete a message of its own.
            await channel.get_partial_message(post.message_id).delete()
        except (discord.NotFound, discord.Forbidden) as error:
            logger.info("Event ping %s could not be removed: %s", post.message_id, describe_error(error))
        except discord.HTTPException as error:
            return not self._http_failure(error, "removing an event ping").retry
        except (TimeoutError, aiohttp.ClientError, OSError):
            return False
        return True

    async def _deliver(self, event: ScheduledEvent) -> None:
        outcome = await self._attempt_send(event)
        if outcome.delivered:
            self._sent_count += 1
            self._delivered_pending[(event.id, event.event_time)] = (event, outcome)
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
        await self._record(event, outcome)

    async def _record_delivered(self) -> None:
        """Record what was posted while the database did not answer."""
        for event, outcome in list(self._delivered_pending.values()):
            await self._record(event, outcome)

    async def _record(self, event: ScheduledEvent, outcome: DeliveryOutcome) -> None:
        try:
            await self._scheduler_service.record_delivery(
                event,
                delivered=outcome.delivered,
                error=outcome.error,
                retry=outcome.retry,
                deactivate=outcome.deactivate,
                message_id=outcome.message_id,
                remove_at=(
                    post_removal_time(event.calendar_details, event.expires_at or event.event_time)
                    if outcome.message_id
                    else None
                ),
            )
        except Exception as error:
            self._note_failure(f"Could not record reminder #{event.id}: {error}")
            logger.exception("Could not record delivery of reminder #%s; retrying next minute", event.id)
            return
        self._delivered_pending.pop((event.id, event.event_time), None)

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
                locale = await self._post_locale(event.guild_id)
                sent, warning = await self._send_calendar_ping(channel, event.role_names, details, nonce, locale)
            else:
                sent, warning = await self._send_event_notification(channel, event.role_names, event.message, nonce)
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
        return DeliveryOutcome(True, warning, message_id=getattr(sent, "id", None) if event.from_calendar else None)

    async def _post_locale(self, guild_id: int | None) -> str:
        """The language of what the bot posts by itself in this server; English when it is unknown."""
        service = self._guild_configuration_service
        if guild_id is None or service is None:
            return "en"
        try:
            return post_locale(await service.get_settings(guild_id))
        except Exception:
            logger.warning("Could not load the languages of guild %s; posting in English", guild_id, exc_info=True)
            return "en"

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
            role = find_role(guild, name)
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

    def _post_text(self, guild, role_names: list[str], message: str):
        """(the messages a reminder is posted as, allowed mentions, missing role names)."""
        mentions, allowed, missing = self._resolve_mentions(guild, role_names)
        return _chunk_message(f"{mentions}\n{message}" if mentions else message), allowed, missing

    async def _send_event_notification(
        self,
        channel: discord.abc.Messageable,
        role_names: list[str],
        message: str,
        nonce: int | None = None,
    ) -> tuple[discord.Message | None, str | None]:
        """Post a reminder pinging its roles (or @everyone): (its first message, a warning if any)."""
        chunks, allowed, missing = self._post_text(getattr(channel, "guild", None), role_names, message)
        # The first chunk carries the ping; failures there propagate so the send is retried.
        sent = await channel.send(chunks[0], allowed_mentions=allowed, nonce=nonce)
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
        return sent, " ".join(warnings)[:500] or None

    async def _send_calendar_ping(
        self, channel, role_names: list[str], details, nonce: int | None = None, locale: str = "en"
    ) -> tuple[discord.Message | None, str | None]:
        """Post a calendar ping with its picture (``handlers/calendar_ping_post.py``): (its
        message, a warning if any)."""
        mentions, allowed, missing = self._resolve_mentions(getattr(channel, "guild", None), role_names)
        post = await build_post(details, mentions, locale=locale, load_artwork=self._load_artwork)
        warnings = []
        file = post.file()
        if file is None:
            sent = await channel.send(post.plain_content, allowed_mentions=allowed, nonce=nonce)
        else:
            try:
                sent = await channel.send(post.content, file=file, allowed_mentions=allowed, nonce=nonce)
            except discord.Forbidden:
                # Most likely no Attach Files here: nothing was posted, so posting again
                # without the picture pings once. Without Send Messages this raises again.
                sent = await channel.send(post.plain_content, allowed_mentions=allowed, nonce=nonce)
                warnings.append("Posted without the picture: the bot may not attach files in this channel.")
        if missing:
            warnings.append(_missing_roles(missing))
        return sent, " ".join(warnings)[:500] or None
