"""Discord UI for guild-wide bot configuration.

``/settings`` is private to the manager who opened it, so it is in their Discord
language (``handlers.i18n``); what it posts in channels stays English.

Its two panels are ``LayoutView``s: a message made of components only, in which each
setting's name and value stand beside the control that changes it. Discord allows 40
components and 4000 characters of text in such a message, and no embed.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import discord
from discord.ext import commands

from handlers.calendar_handler import DAILY_POST_TIME
from handlers.i18n import is_ukrainian, locale_of, tr
from handlers.permissions import AccessPolicy, manager_only_command, send_denied
from handlers.ui import OwnedLayout, edit_panel_message, send_ui_error, site_button
from handlers.update_news_handler import describe_destination
from services.alliances import alliance_label
from services.guild_configuration_service import DEFAULT_TIME_ZONE, GuildConfigurationService, canonical_time_zone
from services.server_settings import (
    ROLE_NOT_ASSIGNABLE,
    alliance_notice_changes,
    alliance_notice_channel_changes,
    kvk_post_channel_changes,
    check_kingdom,
    kingdom_changes,
    may_change_manager_role,
    parse_kingdom,
    post_calendar_now,
    role_is_assignable,
    update_news_channel_changes,
)
from services.text_utils import positive_int
from services.translation_languages import (
    MAX_SERVER_LANGUAGES,
    SERVER_LANGUAGES,
    Language,
    languages_from_setting,
    setting_from_codes,
)

logger = logging.getLogger(__name__)

_TEXT_CHANNEL_TYPES = [discord.ChannelType.text, discord.ChannelType.news]


def _translation_line(languages: tuple[Language, ...], locale=None) -> str:
    """What chat translation does with these languages; the menu under it shows which they are."""
    if not languages:
        return tr(
            locale,
            f"Off. Pick up to {MAX_SERVER_LANGUAGES} languages your members write in.",
            f"Вимкнено. Оберіть до {MAX_SERVER_LANGUAGES} мов, якими пишуть учасники.",
        )
    if len(languages) == 1:
        name = languages[0].name
        return tr(
            locale,
            f"Messages in other languages are translated into {name}.",
            "Повідомлення іншими мовами бот перекладає цією мовою.",
        )
    if len(languages) == 2:
        return tr(
            locale,
            "Each message is translated into the other language.",
            "Кожне повідомлення бот перекладає другою з цих мов.",
        )
    return tr(
        locale,
        "Each message is translated into the other languages.",
        "Кожне повідомлення бот перекладає рештою цих мов.",
    )


def _alliance_notice_summary(settings, locale=None) -> str:
    """Whose notices are posted and where, for the settings list."""
    aid = getattr(settings, "alliance_notice_aid", None)
    channel_id = getattr(settings, "alliance_notice_channel_id", None)
    if not aid:
        return tr(locale, "off", "вимкнено")
    name = discord.utils.escape_markdown(getattr(settings, "alliance_notice_name", None) or str(aid))
    if not channel_id:
        return tr(locale, f"{name}, no channel yet", f"{name}, ще без каналу")
    return tr(locale, f"{name} in <#{channel_id}>", f"{name} у <#{channel_id}>")


def _kvk_news_summary(settings, locale=None) -> str:
    """Where the KvK news go, for the settings list."""
    channel_id = getattr(settings, "kvk_post_channel_id", None)
    return tr(locale, f"in <#{channel_id}>", f"у <#{channel_id}>") if channel_id else tr(locale, "off", "вимкнено")


# Messages the shared settings code (``services.server_settings``, the calendar) writes in
# English for the site and the bot alike, said again in Ukrainian for the settings panel.
_SERVICE_MESSAGES_UK = (
    (re.compile(r"^Posted today's calendar in (<#\d+>)\.$"), r"Сьогоднішній календар опубліковано в \1."),
    (
        re.compile(r"^kingshot\.net is not answering, so kingdom (\d+) could not be checked\. It is saved anyway\.$"),
        r"kingshot.net не відповідає, тож королівство \1 не вдалося перевірити. Його все одно збережено.",
    ),
    (
        re.compile(r"^Could not post the calendar right now\. I will retry shortly\.$"),
        "Зараз не вдалося опублікувати календар. Спробую ще раз згодом.",
    ),
    (
        re.compile(r"^Pick both a calendar channel and a kingdom to start the daily post\.$"),
        "Оберіть і канал календаря, і королівство, щоб почалася щоденна публікація.",
    ),
    # Why a post failed (``CalendarHandler._send_digest``).
    *(
        (
            re.compile(rf"^Could not post the calendar: {reason}$"),
            rf"Не вдалося опублікувати календар: {ukrainian}",
        )
        for reason, ukrainian in (
            (r"kingdom (\d+) is not on the kingshot\.net calendar\.", r"королівства \1 немає в календарі kingshot.net."),
            (r"kingshot\.net is not answering .*", "kingshot.net зараз не відповідає. Спробую ще раз згодом."),
            (r"the calendar channel belongs to another server\.", "канал календаря належить іншому серверу."),
            (r"the calendar channel no longer exists\.", "каналу календаря вже немає."),
            (
                r"I need View Channel, Send Messages and Embed Links in (<#\d+>)\.",
                r"у \1 мені потрібні дозволи «Переглядати канал», «Надсилати повідомлення» й «Вбудовувати посилання».",
            ),
            (r"Discord rejected the message \((\d+)\)\.", r"Discord відхилив повідомлення (\1)."),
            (r"Discord could not be reached; .*", "Discord зараз недоступний. Спробую ще раз згодом."),
        )
    ),
    (re.compile(r"^Could not post the calendar: (.*)$", re.S), r"Не вдалося опублікувати календар: \1"),
    (
        re.compile("^" + re.escape(ROLE_NOT_ASSIGNABLE) + "$"),
        "Оберіть звичайну роль (не @everyone і не роль бота чи інтеграції).",
    ),
)


def _service_message(locale, message: str) -> str:
    """A message of the shared settings code in the manager's language."""
    if not is_ukrainian(locale):
        return message
    for pattern, ukrainian in _SERVICE_MESSAGES_UK:
        if pattern.match(message):
            return pattern.sub(ukrainian, message)
    return message


class ServerKingdomModal(discord.ui.Modal, title="Server kingdom"):
    """Asks which kingdom this server plays in (one per server)."""

    def __init__(self, view: GuildConfigView, *, current: int | None = None, pending_channel_id: int | None = None):
        super().__init__(timeout=300, title=tr(view.locale, "Server kingdom", "Королівство сервера"))
        self._view = view
        self._pending_channel_id = pending_channel_id
        self.kingdom = discord.ui.TextInput(
            placeholder=tr(
                view.locale,
                "The kingdom this server plays in, for example 795",
                "Королівство, у якому грає сервер, наприклад 795",
            ),
            default=str(current) if current else None,
            min_length=1,
            max_length=5,
        )
        self.add_item(
            discord.ui.Label(text=tr(view.locale, "Kingdom number", "Номер королівства"), component=self.kingdom)
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self._view.apply_kingdom(interaction, str(self.kingdom.value), self._pending_channel_id)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await send_ui_error(interaction, error)


class ServerTimezoneModal(discord.ui.Modal, title="Server time zone"):
    """Asks for the time zone reminder times are entered in."""

    def __init__(self, view: GuildConfigView, *, current: str | None = None):
        super().__init__(timeout=300, title=tr(view.locale, "Server time zone", "Часовий пояс сервера"))
        self._view = view
        self.time_zone = discord.ui.TextInput(
            placeholder=tr(
                view.locale,
                "For example Europe/Kyiv, America/New_York or UTC",
                "Наприклад Europe/Kyiv, America/New_York або UTC",
            ),
            default=current or DEFAULT_TIME_ZONE,
            min_length=1,
            max_length=64,
        )
        self.add_item(discord.ui.Label(text=tr(view.locale, "Time zone", "Часовий пояс"), component=self.time_zone))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self._view.apply_time_zone(interaction, str(self.time_zone.value))

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await send_ui_error(interaction, error)


class SettingsLayout(OwnedLayout):
    """What ``/settings`` and its News & notices share: private messages made of components.

    The controls are made once and keep their ids, so a press that arrives while the panel is
    being redrawn still finds its control; ``_lay_out`` puts them in place around fresh text.
    """

    def __init__(self, author_id: int, timeout: float, locale=None):
        super().__init__(author_id, timeout=timeout, locale=locale)
        # What to say under a setting the next time the panel is drawn, by the setting's key.
        self._said: dict[str, list[str]] = {}

    async def build(self) -> None:
        """Read the settings and lay the panel out again."""
        raise NotImplementedError

    # Not named ``_refresh``: that is discord.py's own view method, called with the
    # message's components when a message carrying the view is edited.
    async def _show(self, interaction: discord.Interaction) -> None:
        await self.build()
        self.message = await interaction.edit_original_response(view=self)

    async def redraw(self) -> None:
        """Show the settings again after something changed outside this panel's own controls."""
        if self.message is None:
            return
        await self.build()
        try:
            await edit_panel_message(self.message, view=self)
        except discord.HTTPException:
            logger.debug("Could not redraw the settings panel", exc_info=True)

    def _saved(self, key: str, more: str = "") -> None:
        """Say under a setting that it is saved, and what follows from it."""
        self._said.setdefault(key, []).append("-# " + tr(self.locale, "Saved.", "Збережено.") + (f" {more}" if more else ""))

    def _warn(self, key: str, message: str) -> None:
        self._said.setdefault(key, []).append(f"⚠️ {message}")

    def _text(self, key: str, name: str, *lines: str | None) -> discord.ui.TextDisplay:
        """A setting's name, what it does now, and what there is to say about the last change."""
        return discord.ui.TextDisplay(
            "\n".join([f"**{name}**", *(line for line in lines if line), *self._said.pop(key, [])])
        )

    def _lay_out(self, *items: discord.ui.Item) -> None:
        self.clear_items()
        self.add_item(discord.ui.Container(*items))
        # Said once; a message about a setting that is not on this panel is not kept for later.
        self._said = {}

    @staticmethod
    def _button(pressed, **kwargs) -> discord.ui.Button:
        button = discord.ui.Button(**kwargs)
        button.callback = pressed
        return button

    @staticmethod
    def _menu(select, picked):
        select.callback = picked
        return select

    def _channel_menu(self, picked) -> discord.ui.ChannelSelect:
        select = discord.ui.ChannelSelect(
            channel_types=_TEXT_CHANNEL_TYPES,
            placeholder=tr(self.locale, "Pick a channel", "Оберіть канал"),
            min_values=0,
            max_values=1,
        )
        return self._menu(select, picked)


class GuildConfigView(SettingsLayout):
    """Ephemeral manager control panel for guild configuration.

    The kingdom, the gift-code channel and the calendar channel come first: until all three
    are set, the next one says that it is the next step.
    """

    def __init__(
        self,
        *,
        guild_id: int,
        author_id: int,
        guild_config_service,
        access_policy: AccessPolicy | None = None,
        guild: discord.Guild | None = None,
        calendar=None,
        gift=None,
        timeout: float = 600.0,
        locale=None,
    ):
        super().__init__(author_id, timeout, locale)
        self._guild_id = guild_id
        self._guild_config_service = guild_config_service
        self._access = access_policy or AccessPolicy()
        self._guild = guild
        # The calendar handler: checks a kingdom and posts the first daily calendar.
        self._calendar = calendar
        # The gift-code handler: posts the gift-code panel in the gift-code channel.
        self._gift = gift
        # As last shown; lets the kingdom and time zone buttons open a form without a database read.
        self._kingdom: int | None = None
        self._time_zone: str | None = None
        # The gift-code channel was just picked here, so it has no gift-code panel yet
        # (nothing stores whether an older channel has one).
        self._panel_due = False

        self.kingdom_button = self._button(self._ask_kingdom)
        self.gift_channel_select = self._channel_menu(self._pick_gift_channel)
        self.post_panel_button = self._button(
            self._post_panel, label=tr(locale, "Post the gift-code panel", "Опублікувати панель кодів")
        )
        self.calendar_channel_select = self._channel_menu(self._pick_calendar_channel)
        self.news_button = self._button(self._open_news, label=tr(locale, "Change", "Змінити"))
        self.translation_languages_select = self._menu(
            discord.ui.Select(
                placeholder=tr(locale, "Pick languages", "Оберіть мови"), min_values=0, max_values=MAX_SERVER_LANGUAGES
            ),
            self._pick_languages,
        )
        self.time_zone_button = self._button(self._ask_time_zone, label=tr(locale, "Change", "Змінити"))
        self.toggle_random_replies_button = self._button(self._toggle_ai_replies)
        self.manager_role_select = self._menu(
            discord.ui.RoleSelect(placeholder=tr(locale, "Pick a role", "Оберіть роль"), min_values=0, max_values=1),
            self._pick_manager_role,
        )

    @property
    def _can_post_panel(self) -> bool:
        return callable(getattr(self._gift, "post_panel", None))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """The panel can stay open for a long time: re-check manager rights on every click."""
        if not await super().interaction_check(interaction):
            return False
        return await self._access.require_manager(interaction, "configure the bot", "налаштовувати бота")

    async def _settings(self):
        return await self._guild_config_service.get_or_create_for_guild(self._guild_id)

    def _channel_warning(self, channel_id: int | None, *, pictures: bool = False) -> str | None:
        """Why the bot can't post in a configured channel (or can't attach its pictures there)."""
        if not channel_id or self._guild is None:
            return None
        channel = self._guild.get_channel(channel_id)
        me = getattr(self._guild, "me", None)
        locale = self.locale
        if channel is None:
            return tr(locale, "The channel was deleted. Pick another one.", "Канал видалено. Оберіть інший.")
        if me is not None and hasattr(channel, "permissions_for"):
            permissions = channel.permissions_for(me)
            if not (permissions.view_channel and permissions.send_messages and permissions.embed_links):
                return tr(
                    locale,
                    f"I can't post in {channel.mention}: I need View Channel, Send Messages and Embed Links there.",
                    f"Не можу писати в {channel.mention}: потрібні дозволи «Переглядати канал», «Надсилати "
                    "повідомлення» й «Вбудовувати посилання».",
                )
            if pictures and not permissions.attach_files:
                return tr(
                    locale,
                    f"Without Attach Files in {channel.mention} it is posted as text, not pictures.",
                    f"Без дозволу «Прикріплювати файли» в {channel.mention} він виходить текстом, без картинок.",
                )
        return None

    async def _event_pings_line(self) -> str:
        """Whether event pings are on and where they are set: they have no control here."""
        locale = self.locale
        ping_service = getattr(self._calendar, "ping_service", None)
        try:
            pings = await ping_service.get(self._guild_id) if ping_service is not None else None
        except Exception:
            logger.warning("Could not load the event pings of guild %s", self._guild_id, exc_info=True)
            ping_service = None
        if ping_service is None:
            return tr(locale, "Set them up in `/reminders`.", "Налаштувати: `/reminders`.")
        if pings is None or not pings.enabled:
            return tr(locale, "Off. Set them up in `/reminders`.", "Вимкнено. Налаштувати: `/reminders`.")
        return tr(
            locale,
            f"On, in <#{pings.channel_id}>. Change them in `/reminders`.",
            f"Увімкнено, у <#{pings.channel_id}>. Змінити: `/reminders`.",
        )

    async def build(self) -> None:
        settings = await self._settings()
        event_pings = await self._event_pings_line()
        locale = self.locale
        kingdom = self._kingdom = getattr(settings, "kingdom_id", None)
        time_zone = self._time_zone = getattr(settings, "time_zone", None) or DEFAULT_TIME_ZONE
        gift_channel = getattr(settings, "gift_code_channel_id", None)
        calendar_channel = getattr(settings, "calendar_channel_id", None)
        manager_role = getattr(settings, "manager_role_id", None)
        languages = languages_from_setting(getattr(settings, "translation_languages", None))
        ai_replies = settings.use_random_replies
        self._sync_controls(kingdom, languages, ai_replies)
        # The menus show what is saved, but only what they can hold: a deleted channel or role,
        # or a channel of another type, as a default would make Discord reject the whole panel.
        for select, channel_id in (
            (self.gift_channel_select, gift_channel),
            (self.calendar_channel_select, calendar_channel),
        ):
            select.default_values = self._defaults(
                self._selectable_channel(channel_id), discord.SelectDefaultValueType.channel
            )
        self.manager_role_select.default_values = self._defaults(
            self._selectable_role(manager_role), discord.SelectDefaultValueType.role
        )
        self._warn_about_places(settings, gift_channel, calendar_channel, manager_role)

        steps = {"kingdom": kingdom, "gift": gift_channel, "calendar": calendar_channel}
        next_step = next((step for step, value in steps.items() if not value), None)
        row, section = discord.ui.ActionRow, discord.ui.Section
        self._lay_out(
            discord.ui.TextDisplay("## " + tr(locale, "Server settings", "Налаштування сервера")),
            section(
                self._text(
                    "kingdom",
                    tr(locale, "Kingdom", "Королівство"),
                    str(kingdom) if kingdom else tr(
                        locale,
                        "Start here: the calendar, KvK and the list of alliances need it.",
                        "Почніть звідси: воно потрібне календарю, KvK і списку альянсів.",
                    ),
                ),
                accessory=self.kingdom_button,
            ),
            self._text(
                "gift",
                tr(locale, "Gift codes", "Подарункові коди"),
                self._gift_line(gift_channel, is_next=next_step == "gift"),
            ),
            row(self.gift_channel_select),
            *([row(self.post_panel_button)] if gift_channel and self._can_post_panel else []),
            self._text(
                "calendar",
                tr(locale, "Daily event calendar", "Щоденний календар подій"),
                self._calendar_line(calendar_channel, kingdom, is_next=next_step == "calendar"),
            ),
            row(self.calendar_channel_select),
            section(
                self._text(
                    "news",
                    tr(locale, "News & notices", "Новини й оголошення"),
                    tr(locale, "Bot news", "Новини бота") + f": {describe_destination(self._guild, settings, locale)}",
                    tr(locale, "Alliance notices", "Оголошення альянсу") + f": {_alliance_notice_summary(settings, locale)}",
                    tr(locale, "KvK news", "Новини KvK") + f": {_kvk_news_summary(settings, locale)}",
                ),
                accessory=self.news_button,
            ),
            self._text("pings", tr(locale, "Event pings", "Сповіщення про події"), event_pings),
            discord.ui.Separator(),
            self._text(
                "translation", tr(locale, "Chat translation", "Переклад чату"), _translation_line(languages, locale)
            ),
            row(self.translation_languages_select),
            section(
                self._text(
                    "time_zone",
                    tr(locale, "Time zone", "Часовий пояс"),
                    tr(locale, f"{time_zone}, for reminders", f"{time_zone}, для нагадувань"),
                ),
                accessory=self.time_zone_button,
            ),
            section(
                self._text(
                    "ai",
                    tr(locale, "AI replies", "Відповіді ШІ"),
                    tr(
                        locale,
                        "On. The bot answers mentions and sometimes joins the chat.",
                        "Увімкнено. Бот відповідає на згадки й часом сам пише в чат.",
                    )
                    if ai_replies
                    else tr(locale, "Off. The bot ignores mentions.", "Вимкнено. На згадки бот не відповідає."),
                ),
                accessory=self.toggle_random_replies_button,
            ),
            self._text(
                "role",
                tr(locale, "Manager role", "Роль менеджера"),
                None if manager_role else tr(
                    locale,
                    "Optional. Its members manage the bot without Manage Server.",
                    "Необов'язково. З нею керують ботом без дозволу «Керувати сервером».",
                ),
            ),
            row(self.manager_role_select),
            # The same settings on one page of the web site, with room for longer explanations.
            row(site_button(tr(locale, "Settings on the site", "Налаштування на сайті"), f"/s/{self._guild_id}/settings")),
        )

    def _sync_controls(self, kingdom: int | None, languages: tuple[Language, ...], ai_replies: bool) -> None:
        locale = self.locale
        self.kingdom_button.label = tr(locale, "Change", "Змінити") if kingdom else tr(locale, "Set", "Вказати")
        # The first setup step stands out until it is done.
        self.kingdom_button.style = discord.ButtonStyle.secondary if kingdom else discord.ButtonStyle.primary
        self.post_panel_button.style = (
            discord.ButtonStyle.primary if self._panel_due else discord.ButtonStyle.secondary
        )
        self.toggle_random_replies_button.label = (
            tr(locale, "Turn off", "Вимкнути") if ai_replies else tr(locale, "Turn on", "Увімкнути")
        )
        chosen = {language.code for language in languages}
        self.translation_languages_select.options = [
            discord.SelectOption(
                label=language.name,
                value=language.code,
                description=language.native,
                emoji=language.flag,
                default=language.code in chosen,
            )
            for language in SERVER_LANGUAGES
        ]

    def _warn_about_places(
        self, settings, gift_channel: int | None, calendar_channel: int | None, manager_role: int | None
    ) -> None:
        """Say under a setting that its channel or role is gone or closed to the bot."""
        locale = self.locale
        news_channel = getattr(settings, "update_news_channel_id", None)
        notice_channel = getattr(settings, "alliance_notice_channel_id", None)
        for key, name, warning in (
            ("gift", "", self._channel_warning(gift_channel)),
            ("calendar", "", self._channel_warning(calendar_channel, pictures=True)),
            (
                "news",
                tr(locale, "Bot news. ", "Новини бота. "),
                self._channel_warning(news_channel) if getattr(settings, "update_news_enabled", True) else None,
            ),
            (
                "news",
                tr(locale, "Alliance notices. ", "Оголошення альянсу. "),
                self._channel_warning(notice_channel) if getattr(settings, "alliance_notice_aid", None) else None,
            ),
            (
                "news",
                tr(locale, "KvK news. ", "Новини KvK. "),
                self._channel_warning(getattr(settings, "kvk_post_channel_id", None), pictures=True),
            ),
        ):
            if warning:
                self._warn(key, name + warning)
        if manager_role and self._selectable_role(manager_role) is None:
            self._warn("role", tr(locale, "The role was deleted. Pick another one.", "Роль видалено. Оберіть іншу."))

    def _gift_line(self, channel_id: int | None, *, is_next: bool) -> str | None:
        locale = self.locale
        if channel_id:
            return self._not_in_the_menu(channel_id)
        if is_next:
            return tr(
                locale,
                "Next: pick the channel for new codes and their results.",
                "Далі: оберіть канал для нових кодів і їхніх результатів.",
            )
        return tr(
            locale,
            "The channel for new codes and their results.",
            "Канал для нових кодів і їхніх результатів.",
        )

    def _calendar_line(self, channel_id: int | None, kingdom: int | None, *, is_next: bool) -> str | None:
        locale = self.locale
        at = f"{DAILY_POST_TIME:%H:%M} UTC"
        if channel_id and self._guild is not None and self._guild.get_channel(channel_id) is None:
            # Nothing is posted there: the warning under the name says why.
            return None
        if channel_id and not kingdom:
            return tr(
                locale, "Not posted yet: set the kingdom first.", "Ще не публікується: спершу вкажіть королівство."
            )
        if channel_id:
            elsewhere = self._not_in_the_menu(channel_id)
            return tr(locale, f"Posted every day at {at}.", f"Публікується щодня о {at}.") + (
                f" {elsewhere}" if elsewhere else ""
            )
        if is_next:
            return tr(
                locale,
                f"Next: pick its channel. It is posted every day at {at}.",
                f"Далі: оберіть для нього канал. Публікується щодня о {at}.",
            )
        return tr(locale, f"The day's events, every day at {at}.", f"Події дня, щодня о {at}.")

    def _not_in_the_menu(self, channel_id: int) -> str | None:
        """Names a saved channel that the menu cannot show (a thread, say); it looks empty then."""
        if self._selectable_channel(channel_id) or self._guild is None or self._guild.get_channel(channel_id) is None:
            return None
        return tr(self.locale, f"Now in <#{channel_id}>.", f"Зараз у <#{channel_id}>.")

    def _selectable_channel(self, channel_id: int | None) -> int | None:
        if not channel_id:
            return None
        if self._guild is None:
            return channel_id
        channel = self._guild.get_channel(channel_id)
        return channel_id if getattr(channel, "type", None) in _TEXT_CHANNEL_TYPES else None

    def _selectable_role(self, role_id: int | None) -> int | None:
        if not role_id:
            return None
        if self._guild is None:
            return role_id
        return role_id if self._guild.get_role(role_id) is not None else None

    @staticmethod
    def _defaults(object_id: int | None, kind: discord.SelectDefaultValueType) -> list[discord.SelectDefaultValue]:
        return [discord.SelectDefaultValue(id=int(object_id), type=kind)] if object_id else []

    # ------------------------------------------------------------- the controls

    async def _ask_kingdom(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ServerKingdomModal(self, current=self._kingdom))

    async def _post_panel(self, interaction: discord.Interaction) -> None:
        """Post the gift-code panel in the server's gift-code channel: the one place to post it."""
        await interaction.response.defer()
        channel_id = getattr(await self._settings(), "gift_code_channel_id", None)
        guild = self._guild or getattr(interaction, "guild", None)
        get_channel = getattr(guild, "get_channel", None)
        channel = get_channel(channel_id) if channel_id and callable(get_channel) else None
        locale = self.locale
        if channel is None:
            # Cleared or deleted since the panel was drawn. A deleted channel is warned about anyway.
            if not channel_id:
                self._warn("gift", tr(locale, "Pick the channel first.", "Спершу оберіть канал."))
            elif self._channel_warning(channel_id) is None:
                self._warn("gift", tr(locale, "I can't find the channel. Pick it again.", "Не можу знайти канал. Оберіть його ще раз."))
            await self._show(interaction)
            return
        try:
            await self._gift.post_panel(channel)
        except discord.HTTPException:
            logger.info("Could not post the gift-code panel in channel %s", channel_id, exc_info=True)
            self._warn(
                "gift",
                tr(
                    locale,
                    f"I could not post the panel in <#{channel_id}>. "
                    "I need View Channel, Send Messages and Embed Links there.",
                    f"Не вдалося опублікувати панель у <#{channel_id}>. Мені потрібні там дозволи «Переглядати "
                    "канал», «Надсилати повідомлення» й «Вбудовувати посилання».",
                ),
            )
        else:
            self._panel_due = False
            self._said.setdefault("gift", []).append(
                "-# "
                + tr(
                    locale,
                    f"The panel is posted in <#{channel_id}>. Pin it so members can always find it.",
                    f"Панель опубліковано в <#{channel_id}>. Закріпіть її, щоб учасники завжди могли її знайти.",
                )
            )
        await self._show(interaction)

    async def _ask_time_zone(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ServerTimezoneModal(self, current=self._time_zone))

    async def _toggle_ai_replies(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        settings = await self._settings()
        await self._guild_config_service.set_use_random_replies_for_guild(
            self._guild_id, not settings.use_random_replies
        )
        self._saved("ai")
        await self._show(interaction)

    async def _open_news(self, interaction: discord.Interaction) -> None:
        """Open the small panel for the bot's news and the alliance's notices."""
        view = NewsView(self)
        await view.build()
        await interaction.response.send_message(view=view, ephemeral=True)
        view.message = await interaction.original_response()
        # The list of alliances can take longer than Discord waits for an answer.
        await view.load_alliances()

    async def apply_kingdom(
        self, interaction: discord.Interaction, raw_kingdom: str, pending_channel_id: int | None = None
    ) -> None:
        """Save the server's kingdom from the modal (and the calendar channel that asked for it)."""
        if interaction.user.id != self.author_id or not await self._access.require_manager(
            interaction, "configure the bot", "налаштовувати бота"
        ):
            return
        kingdom = parse_kingdom(raw_kingdom)
        if kingdom is None:
            await interaction.response.send_message(
                tr(interaction, "Enter the kingdom number, for example `795`.", "Введіть номер королівства, наприклад `795`."),
                ephemeral=True,
            )
            return
        await interaction.response.defer()
        accepted, warning = await check_kingdom(self._calendar, kingdom)
        if not accepted:
            await interaction.followup.send(
                tr(
                    interaction,
                    f"Kingdom **{kingdom}** is not on the kingshot.net calendar. Check the number; "
                    "very new kingdoms appear there a little later.",
                    f"Королівства **{kingdom}** немає в календарі kingshot.net. Перевірте номер; "
                    "зовсім нові королівства з'являються там трохи згодом.",
                ),
                ephemeral=True,
            )
            await self._show(interaction)
            return
        changes = kingdom_changes(kingdom, await self._settings())
        if pending_channel_id:
            changes["calendar_channel_id"] = pending_channel_id
        await self._guild_config_service.update_for_guild(self._guild_id, **changes)
        self._saved("kingdom")
        if warning:
            self._warn("kingdom", _service_message(self.locale, warning))
        if "alliance_notice_aid" in changes:
            self._warn(
                "news",
                tr(
                    self.locale,
                    "Alliance notices are off: the alliance was in the old kingdom. Pick a new one.",
                    "Оголошення альянсу вимкнено: альянс був зі старого королівства. Оберіть новий.",
                ),
            )
        await self._post_calendar_now()
        await self._show(interaction)

    async def apply_time_zone(self, interaction: discord.Interaction, raw_time_zone: str) -> None:
        """Save the time zone reminder times are entered in, from the modal."""
        if interaction.user.id != self.author_id or not await self._access.require_manager(
            interaction, "configure the bot", "налаштовувати бота"
        ):
            return
        time_zone = canonical_time_zone(raw_time_zone)
        if time_zone is None:
            shown = raw_time_zone.strip().replace("`", "")[:40]
            await interaction.response.send_message(
                tr(
                    interaction,
                    f"I don't know the time zone `{shown}`. Write it like `Europe/Kyiv`, `America/New_York` or "
                    "`UTC`. A city alone, like `Kyiv`, works too.",
                    f"Не знаю часового поясу `{shown}`. Напишіть його так: `Europe/Kyiv`, `America/New_York` або "
                    "`UTC`. Підійде й саме місто англійською, як `Kyiv`.",
                ),
                ephemeral=True,
            )
            return
        await interaction.response.defer()
        await self._guild_config_service.update_for_guild(self._guild_id, time_zone=time_zone)
        local_now = datetime.now(ZoneInfo(time_zone))
        self._saved("time_zone", tr(self.locale, f"It is {local_now:%H:%M} there now.", f"Там зараз {local_now:%H:%M}."))
        await self._show(interaction)

    async def _post_calendar_now(self) -> None:
        """Post today's calendar once the daily post is fully set up, as a visible check."""
        result = await post_calendar_now(self._calendar, self._guild_config_service, self._guild_id)
        if result is None:
            return
        posted, message = result
        message = _service_message(self.locale, message)
        if posted:
            self._saved("calendar", message)
        else:
            self._warn("calendar", message)

    async def _update(self, interaction: discord.Interaction, key: str, more: str = "", **changes) -> None:
        await interaction.response.defer()
        await self._guild_config_service.update_for_guild(self._guild_id, **changes)
        self._saved(key, more)
        await self._show(interaction)

    async def _pick_gift_channel(self, interaction: discord.Interaction) -> None:
        values = self.gift_channel_select.values
        # A new channel has no panel yet: point at the button that posts one.
        self._panel_due = bool(values) and self._can_post_panel
        more = tr(
            self.locale,
            "Post the panel there too: its buttons are how members add their Governor ID.",
            "Опублікуйте там і панель: її кнопками учасники додають свій ID правителя.",
        )
        await self._update(
            interaction, "gift", more if self._panel_due else "", gift_code_channel_id=values[0].id if values else None
        )

    async def _pick_calendar_channel(self, interaction: discord.Interaction) -> None:
        values = self.calendar_channel_select.values
        channel_id = values[0].id if values else None
        if channel_id is None:
            await self._update(interaction, "calendar", calendar_channel_id=None)
            return
        if not self._kingdom:
            # The post needs a kingdom: ask for it now and save both together.
            await interaction.response.send_modal(ServerKingdomModal(self, pending_channel_id=channel_id))
            return
        await interaction.response.defer()
        await self._guild_config_service.update_for_guild(
            self._guild_id, calendar_channel_id=channel_id, calendar_last_posted_on=None
        )
        await self._post_calendar_now()
        await self._show(interaction)

    async def _pick_manager_role(self, interaction: discord.Interaction) -> None:
        if not may_change_manager_role(
            interaction.user, is_operator=self._access.is_super_admin(interaction.user.id)
        ):
            await send_denied(
                interaction,
                tr(
                    interaction,
                    "Only members with **Manage Server** can change the bot manager role.",
                    "Змінювати роль менеджера бота можуть лише учасники з дозволом **Керувати сервером**.",
                ),
            )
            return
        values = self.manager_role_select.values
        role = values[0] if values else None
        if role is not None and not role_is_assignable(role):
            self._warn("role", _service_message(self.locale, ROLE_NOT_ASSIGNABLE))
            await interaction.response.defer()
            await self._show(interaction)
            return
        if role is None:
            await self._update(interaction, "role", manager_role_id=None)
            return
        more = tr(
            self.locale,
            "If its members don't see the commands, allow them in Server Settings → Integrations.",
            "Якщо учасники з нею не бачать команд, дозвольте їх у Налаштуваннях сервера → Інтеграції.",
        )
        await self._update(interaction, "role", more, manager_role_id=role.id)

    async def _pick_languages(self, interaction: discord.Interaction) -> None:
        """Chat is translated between the picked languages; with none picked it is off."""
        setting = setting_from_codes(self.translation_languages_select.values)
        more = tr(
            self.locale,
            "Members can still translate one message for themselves: Apps → Translate.",
            "Окреме повідомлення учасники й далі можуть перекласти для себе: Застосунки → Перекласти.",
        )
        await self._update(interaction, "translation", "" if setting else more, translation_languages=setting)


class NewsView(SettingsLayout):
    """What the bot tells a server by itself: its own news, the notices of the server's
    alliance in the game, and the news of its KvK.

    Opened from the settings panel, which has no room for four more menus; every change
    here is shown there too.
    """

    ALLIANCE_LIST_SECONDS = 25.0
    # Discord's limit for one menu.
    MAX_ALLIANCES = 25

    def __init__(self, parent: GuildConfigView, timeout: float = 300.0):
        super().__init__(parent.author_id, timeout, parent.locale)
        self._parent = parent
        # The alliances the menu offers, of which kingdom, and whether they are still coming.
        self._alliances: list[dict[str, Any]] = []
        self._alliances_of: int | None = None
        self._loading = True
        self.toggle_button = self._button(self._toggle_news)
        self.channel_select = self._channel_menu(self._pick_news_channel)
        self.alliance_select = self._menu(discord.ui.Select(min_values=0, max_values=1), self._pick_alliance)
        self.notice_channel_select = self._channel_menu(self._pick_notice_channel)
        self.kvk_channel_select = self._channel_menu(self._pick_kvk_channel)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await self._parent.interaction_check(interaction)

    async def load_alliances(self) -> None:
        """Fill the menu with the strongest alliances of the server's kingdom, then show it."""
        look_up = getattr(self._parent._gift, "look_up_alliances", None)
        kingdom = getattr(await self._parent._settings(), "kingdom_id", None)
        found: list[dict[str, Any]] = []
        if kingdom and callable(look_up):
            try:
                found = (await asyncio.wait_for(look_up(kingdom), self.ALLIANCE_LIST_SECONDS)).alliances
            except Exception:
                logger.warning("Could not list the alliances of kingdom %s", kingdom, exc_info=True)
        self._alliances = [alliance for alliance in found if positive_int(alliance.get("aid")) is not None]
        self._alliances_of = kingdom
        self._loading = False
        await self.redraw()

    def _sync_alliance_menu(self, settings) -> None:
        locale = self.locale
        chosen = getattr(settings, "alliance_notice_aid", None)
        options = [
            discord.SelectOption(
                label=alliance_label(alliance.get("abbr"), alliance.get("name"), alliance["aid"])[:100],
                value=str(alliance["aid"]),
                description=(
                    tr(locale, f"{alliance['member_count']} members", f"Учасників: {alliance['member_count']}")
                    if alliance.get("member_count")
                    else None
                ),
                default=str(alliance["aid"]) == str(chosen),
            )
            for alliance in self._alliances[: self.MAX_ALLIANCES]
        ]
        if chosen and not any(option.default for option in options):
            # Not among the strongest now, or the list did not come: it can still be cleared.
            name = getattr(settings, "alliance_notice_name", None) or f"Alliance {chosen}"
            options = [
                discord.SelectOption(label=name[:100], value=str(chosen), default=True),
                *options[: self.MAX_ALLIANCES - 1],
            ]
        if not getattr(settings, "kingdom_id", None):
            placeholder = tr(locale, "Set the server's kingdom first", "Спершу вкажіть королівство сервера")
        elif self._loading:
            placeholder = tr(locale, "Loading the kingdom's alliances…", "Завантажую альянси королівства…")
        elif not options:
            placeholder = tr(
                locale, "The list did not load. Try again later", "Список не завантажився. Спробуйте пізніше"
            )
        else:
            placeholder = tr(locale, "Pick an alliance", "Оберіть альянс")
        self.alliance_select.placeholder = placeholder
        self.alliance_select.disabled = not options
        # A menu cannot be sent without options, even one that is switched off.
        self.alliance_select.options = options or [discord.SelectOption(label="—", value="none")]

    async def build(self) -> None:
        parent, locale = self._parent, self.locale
        settings = await parent._settings()
        enabled = getattr(settings, "update_news_enabled", True)
        self.toggle_button.label = tr(locale, "Turn off", "Вимкнути") if enabled else tr(locale, "Turn on", "Увімкнути")
        news_channel = getattr(settings, "update_news_channel_id", None)
        notice_channel = getattr(settings, "alliance_notice_channel_id", None)
        kvk_channel = getattr(settings, "kvk_post_channel_id", None)
        for select, channel_id in (
            (self.channel_select, news_channel),
            (self.notice_channel_select, notice_channel),
            (self.kvk_channel_select, kvk_channel),
        ):
            select.default_values = parent._defaults(
                parent._selectable_channel(channel_id), discord.SelectDefaultValueType.channel
            )
        self._sync_alliance_menu(settings)
        for key, warning in (
            ("news", parent._channel_warning(news_channel) if enabled else None),
            ("notices", parent._channel_warning(notice_channel)),
            ("kvk", parent._channel_warning(kvk_channel, pictures=True)),
        ):
            if warning:
                self._warn(key, warning)

        alliance = getattr(settings, "alliance_notice_aid", None)
        if alliance and notice_channel:
            state = tr(locale, "To stop them, clear the alliance.", "Щоб вимкнути, зніміть вибір альянсу.")
        elif alliance:
            state = tr(
                locale, "Nothing is posted until you pick a channel.", "Поки не обрано канал, нічого не публікується."
            )
        else:
            state = None
        self._lay_out(
            discord.ui.TextDisplay("## " + tr(locale, "News & notices", "Новини й оголошення")),
            discord.ui.Section(
                self._text(
                    "news",
                    tr(locale, "Bot news", "Новини бота"),
                    tr(locale, "Short notes about what is new in the bot.", "Короткі повідомлення про нове в боті."),
                    # The menu shows a chosen channel; anything else has to be said.
                    None
                    if enabled and parent._selectable_channel(news_channel)
                    else tr(locale, "Now: ", "Зараз: ") + describe_destination(parent._guild, settings, locale),
                ),
                accessory=self.toggle_button,
            ),
            discord.ui.ActionRow(self.channel_select),
            discord.ui.Separator(),
            self._text(
                "notices",
                tr(locale, "Alliance notices", "Оголошення альянсу"),
                tr(
                    locale,
                    "When an R4 or R5 changes the alliance's notice in the game, the bot posts it in the "
                    "channel you pick below, in your chat languages.",
                    "Коли R4 або R5 змінює оголошення альянсу в грі, бот публікує його в каналі, який ви оберете "
                    "нижче, мовами вашого чату.",
                ),
                state,
                parent._not_in_the_menu(notice_channel) if notice_channel else None,
            ),
            discord.ui.ActionRow(self.alliance_select),
            discord.ui.ActionRow(self.notice_channel_select),
            discord.ui.Separator(),
            self._text(
                "kvk",
                tr(locale, "KvK news", "Новини KvK"),
                tr(
                    locale,
                    "The opponent after the draw, the score and the top players after each preparation day, and who "
                    "won the castle battle.",
                    "Суперник після жеребкування, рахунок і найкращі гравці після кожного дня підготовки та хто "
                    "виграв битву за замок.",
                ),
                None
                if getattr(settings, "kingdom_id", None)
                else tr(
                    locale,
                    "Set the server's kingdom too: the news are about it.",
                    "Вкажіть і королівство сервера: новини будуть про нього.",
                ),
                parent._not_in_the_menu(kvk_channel) if kvk_channel else None,
            ),
            discord.ui.ActionRow(self.kvk_channel_select),
        )

    async def _save(self, interaction: discord.Interaction, key: str, **changes) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer()
        settings = await self._parent._guild_config_service.update_for_guild(self._parent._guild_id, **changes)
        follows = ""
        notice_channel = getattr(settings, "alliance_notice_channel_id", None)
        if "alliance_notice_last" in changes and notice_channel and getattr(settings, "alliance_notice_aid", None):
            follows = tr(
                self.locale,
                f"The current notice appears in <#{notice_channel}> in a few minutes, then every new one.",
                f"Поточне оголошення з'явиться в <#{notice_channel}> за кілька хвилин, далі кожне нове.",
            )
        elif changes.get("kvk_post_channel_id"):
            follows = tr(
                self.locale,
                "During a KvK its latest news appears there in a few minutes, otherwise after the next draw.",
                "Під час KvK остання новина з'явиться там за кілька хвилин, інакше після наступного жеребкування.",
            )
        self._saved(key, follows)
        await self._show(interaction)
        await self._parent.redraw()

    async def _pick_news_channel(self, interaction: discord.Interaction) -> None:
        values = self.channel_select.values
        await self._save(interaction, "news", **update_news_channel_changes(values[0].id if values else None))

    async def _pick_alliance(self, interaction: discord.Interaction) -> None:
        values = self.alliance_select.values
        aid = positive_int(values[0]) if values else None
        if aid is None:
            await self._save(interaction, "notices", **alliance_notice_changes(None, None))
            return
        await interaction.response.defer()
        settings = await self._parent._settings()
        if self._alliances_of is not None and getattr(settings, "kingdom_id", None) != self._alliances_of:
            # The kingdom was changed while this panel was open: offer that one's alliances.
            await self.load_alliances()
            return
        options = self.alliance_select.options
        name = next((option.label for option in options if option.value == str(aid)), f"Alliance {aid}")
        await self._save(interaction, "notices", **alliance_notice_changes(aid, name))

    async def _pick_notice_channel(self, interaction: discord.Interaction) -> None:
        values = self.notice_channel_select.values
        await self._save(interaction, "notices", **alliance_notice_channel_changes(values[0].id if values else None))

    async def _pick_kvk_channel(self, interaction: discord.Interaction) -> None:
        values = self.kvk_channel_select.values
        await self._save(interaction, "kvk", **kvk_post_channel_changes(values[0].id if values else None))

    async def _toggle_news(self, interaction: discord.Interaction) -> None:
        settings = await self._parent._settings()
        await self._save(interaction, "news", update_news_enabled=not getattr(settings, "update_news_enabled", True))


class GuildConfigHandler:
    """Manager-only guild configuration command handler."""

    def __init__(
        self,
        bot: commands.Bot,
        guild_config_service: GuildConfigurationService,
        admin_user_ids: set[int] | None = None,
        access_policy: AccessPolicy | None = None,
        calendar_handler=None,
        gift_handler=None,
    ):
        self._bot = bot
        self._guild_config_service = guild_config_service
        self._calendar_handler = calendar_handler
        # Posts the gift-code panel in the gift-code channel (``post_panel(channel)``).
        self._gift_handler = gift_handler
        self._admin_user_ids = admin_user_ids or set()
        self._access = access_policy or AccessPolicy(
            self._admin_user_ids,
            guild_configuration_service=guild_config_service,
        )
        logger.info("GuildConfigHandler initialized")

    def register_commands(self):
        @self._bot.tree.command(name="settings", description="Server settings: kingdom, channels, translation, bot news, time zone, manager role, AI replies")
        @manager_only_command
        async def configure(interaction: discord.Interaction):
            await self._handle_configure(interaction)

    async def _handle_configure(self, interaction: discord.Interaction):
        if not interaction.guild:
            await interaction.response.send_message(
                tr(
                    interaction,
                    "This command can only be used in a server.",
                    "Цією командою можна користуватися лише на сервері.",
                ),
                ephemeral=True,
            )
            return

        if not await self._access.require_manager(interaction, "configure the bot", "налаштовувати бота"):
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        view = GuildConfigView(
            guild_id=interaction.guild.id,
            author_id=interaction.user.id,
            guild_config_service=self._guild_config_service,
            access_policy=self._access,
            guild=interaction.guild if isinstance(interaction.guild, discord.Guild) else None,
            calendar=self._calendar_handler,
            gift=self._gift_handler,
            locale=locale_of(interaction),
        )
        await view.build()
        view.message = await interaction.edit_original_response(view=view)
