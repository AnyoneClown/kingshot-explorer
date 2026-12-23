"""Discord UI for guild-wide bot configuration.

``/settings`` is private to the manager who opened it, so it is in their Discord
language (``handlers.i18n``); what it posts in channels stays English.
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

from handlers.alliance_notices import alliance_label
from handlers.calendar_handler import DAILY_POST_TIME
from handlers.i18n import is_ukrainian, locale_of, tr
from handlers.permissions import AccessPolicy, manager_only_command, send_denied
from handlers.ui import EmbedColors, OwnedView, build_status_embed, edit_panel_message, send_ui_error, site_url
from handlers.update_news_handler import describe_destination
from services.guild_configuration_service import DEFAULT_TIME_ZONE, GuildConfigurationService, canonical_time_zone
from services.server_settings import (
    ROLE_NOT_ASSIGNABLE,
    alliance_notice_changes,
    alliance_notice_channel_changes,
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


def _mention_channel(channel_id: int | None, locale=None) -> str:
    return f"<#{channel_id}>" if channel_id else tr(locale, "Not set", "Не вибрано")


def _mention_role(role_id: int | None, locale=None) -> str:
    return f"<@&{role_id}>" if role_id else tr(locale, "Not set", "Не вибрано")


def _translation_summary(languages: tuple[Language, ...], locale=None) -> str:
    """What chat translation does on this server, for the settings list."""
    if not languages:
        return tr(
            locale,
            "**Off** · pick the server's languages in the **Chat translation** menu",
            "**Вимкнено** · виберіть мови сервера в меню **Переклад чату**",
        )
    if len(languages) == 1:
        return tr(locale, f"other languages → **{languages[0].name}**", f"інші мови → **{languages[0].name}**")
    return "**" + " ↔ ".join(language.name for language in languages) + "**"


def _translation_note(languages: tuple[Language, ...], locale=None) -> str:
    """What changes in chat after the manager picked these languages."""
    if not languages:
        return tr(
            locale,
            "Chat translation is off. Members can still right-click a message → "
            "**Apps → Translate** to read it in their own language.",
            "Переклад чату вимкнено. Учасники й далі можуть клацнути повідомлення правою кнопкою → "
            "**Застосунки → Перекласти**, щоб прочитати його своєю мовою.",
        )
    if len(languages) == 1:
        name = languages[0].name
        return tr(
            locale,
            f"Chat messages in other languages now get a reply in **{name}**.",
            f"Повідомлення іншими мовами тепер отримують відповідь мовою **{name}**.",
        )
    names = " ↔ ".join(language.name for language in languages)
    return tr(
        locale,
        f"Chat is now translated between **{names}**: every message gets a reply in the "
        f"other language{'s' if len(languages) > 2 else ''}. No roles needed.",
        f"Тепер чат перекладається між **{names}**: кожне повідомлення отримує відповідь "
        f"{'іншими мовами' if len(languages) > 2 else 'іншою мовою'}. Ролі не потрібні.",
    )


def _alliance_notice_summary(settings, locale=None) -> str:
    """Whose notices are posted and where, for the settings list."""
    aid = getattr(settings, "alliance_notice_aid", None)
    channel_id = getattr(settings, "alliance_notice_channel_id", None)
    if not aid:
        return tr(
            locale,
            "**Off** · press **News & notices** to pick your alliance",
            "**Вимкнено** · натисніть **Новини й оголошення**, щоб вибрати свій альянс",
        )
    name = f"**{discord.utils.escape_markdown(getattr(settings, 'alliance_notice_name', None) or str(aid))}**"
    if not channel_id:
        return name + tr(
            locale,
            " · not posted yet: pick a channel in **News & notices**",
            " · ще не публікуються: виберіть канал у **Новини й оголошення**",
        )
    return f"{name} → <#{channel_id}>"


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
        "Виберіть і канал календаря, і королівство, щоб почалася щоденна публікація.",
    ),
    (re.compile(r"^Could not post the calendar: (.*)$", re.S), r"Не вдалося опублікувати календар: \1"),
    (
        re.compile("^" + re.escape(ROLE_NOT_ASSIGNABLE) + "$"),
        "Виберіть звичайну роль (не @everyone і не роль бота чи інтеграції).",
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


class ServerTimezoneModal(discord.ui.Modal, title="Server timezone"):
    """Asks for the timezone reminder times are entered in."""

    def __init__(self, view: GuildConfigView, *, current: str | None = None):
        super().__init__(timeout=300, title=tr(view.locale, "Server timezone", "Часовий пояс сервера"))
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
        self.add_item(discord.ui.Label(text=tr(view.locale, "Timezone", "Часовий пояс"), component=self.time_zone))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self._view.apply_time_zone(interaction, str(self.time_zone.value))

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await send_ui_error(interaction, error)


class GuildConfigView(OwnedView):
    """Ephemeral manager control panel for guild configuration.

    Until the server's kingdom, gift-code channel and calendar channel are all set,
    the panel opens with a three-step setup checklist; after that it lists the settings.
    """

    def __init__(
        self,
        *,
        guild_id: int,
        author_id: int,
        guild_name: str,
        guild_config_service,
        access_policy: AccessPolicy | None = None,
        guild: discord.Guild | None = None,
        calendar=None,
        gift=None,
        timeout: float = 600.0,
        locale=None,
    ):
        super().__init__(author_id, timeout=timeout)
        # The manager's Discord language: the panel is private to them.
        self.locale = locale
        self._guild_id = guild_id
        self._guild_name = guild_name
        self._guild_config_service = guild_config_service
        self._access = access_policy or AccessPolicy()
        self._guild = guild
        # The calendar handler: checks a kingdom and posts the first daily calendar.
        self._calendar = calendar
        # The gift-code handler: posts the gift-code panel in the gift-code channel.
        self._gift = gift
        # As last shown; lets the kingdom and timezone buttons open a form without a database read.
        self._kingdom: int | None = None
        self._time_zone: str | None = None
        # Whether this panel already posted the gift-code panel (nothing stores it).
        self._panel_posted = False
        self._warnings: list[str] = []
        self._notes: list[str] = []
        if not self._can_post_panel:
            self.remove_item(self.post_panel_button)
        self.post_panel_button.label = tr(locale, "Post the gift-code panel", "Опублікувати панель подарункових кодів")
        self.news_button.label = tr(locale, "News & notices", "Новини й оголошення")
        self.gift_channel_select.placeholder = tr(
            locale,
            "Gift-code channel (new codes, results and the gift-code panel)",
            "Канал подарункових кодів (нові коди, результати й панель)",
        )
        self.calendar_channel_select.placeholder = tr(
            locale,
            f"Event calendar channel (daily post at {DAILY_POST_TIME:%H:%M} UTC)",
            f"Канал календаря подій (щодня о {DAILY_POST_TIME:%H:%M} UTC)",
        )
        self.manager_role_select.placeholder = tr(
            locale, "Bot manager role (optional)", "Роль менеджера бота (необов'язково)"
        )
        self.translation_languages_select.placeholder = tr(
            locale,
            f"Chat translation: the server's languages (up to {MAX_SERVER_LANGUAGES}, none = off)",
            f"Переклад чату: мови сервера (до {MAX_SERVER_LANGUAGES}, жодної — вимкнено)",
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

    def _channel_warning(self, channel_id: int | None, label: str, *, pictures: bool = False) -> str | None:
        """Warn when the bot can't post in a configured channel (or can't attach its pictures)."""
        if not channel_id or self._guild is None:
            return None
        channel = self._guild.get_channel(channel_id)
        me = getattr(self._guild, "me", None)
        locale = self.locale
        if channel is None:
            return tr(locale, f"{label}: the channel no longer exists.", f"{label}: цього каналу вже немає.")
        if me is not None and hasattr(channel, "permissions_for"):
            permissions = channel.permissions_for(me)
            if not (permissions.view_channel and permissions.send_messages and permissions.embed_links):
                return tr(
                    locale,
                    f"{label}: I need View Channel, Send Messages and Embed Links in {channel.mention}.",
                    f"{label}: мені потрібні дозволи «Переглядати канал», «Надсилати повідомлення» й "
                    f"«Вбудовувати посилання» в {channel.mention}.",
                )
            if pictures and not permissions.attach_files:
                return tr(
                    locale,
                    f"{label}: without Attach Files in {channel.mention} it is posted as text, not pictures.",
                    f"{label}: без дозволу «Прикріплювати файли» в {channel.mention} він виходить текстом, без картинок.",
                )
        return None

    async def _event_pings_line(self, locale) -> str:
        """``Event pings: **On** · #channel · /reminders → Event pings``, or Off, or only where
        they are set when they cannot be read."""
        where = tr(locale, "`/reminders` → **Event pings**", "`/reminders` → **Сповіщення про події**")
        label = tr(locale, "Event pings", "Сповіщення про події")
        ping_service = getattr(self._calendar, "ping_service", None)
        if ping_service is None:
            return f"{label}: {where}"
        try:
            pings = await ping_service.get(self._guild_id)
        except Exception:
            logger.warning("Could not load the event pings of guild %s", self._guild_id, exc_info=True)
            return f"{label}: {where}"
        if pings is None or not pings.enabled:
            return f"{label}: **{tr(locale, 'Off', 'Вимкнено')}** · {where}"
        return f"{label}: **{tr(locale, 'On', 'Увімкнено')}** · <#{pings.channel_id}> · {where}"

    async def build_embed(self) -> discord.Embed:
        guild_config = await self._settings()
        locale = self.locale
        self._sync_random_replies_button(guild_config.use_random_replies)
        ai_replies_status = (
            tr(locale, "On", "Увімкнено") if guild_config.use_random_replies else tr(locale, "Off", "Вимкнено")
        )
        gift_channel = getattr(guild_config, "gift_code_channel_id", None)
        manager_role = getattr(guild_config, "manager_role_id", None)
        calendar_channel = getattr(guild_config, "calendar_channel_id", None)
        kingdom = getattr(guild_config, "kingdom_id", None)
        time_zone = getattr(guild_config, "time_zone", None) or DEFAULT_TIME_ZONE
        self._kingdom = kingdom
        self._time_zone = time_zone
        self._sync_kingdom_button(kingdom)
        self._sync_time_zone_button(time_zone)
        self._sync_panel_button(gift_channel)
        languages = languages_from_setting(getattr(guild_config, "translation_languages", None))
        self._sync_translation_menu(languages)
        # Show what is saved inside the menus too, instead of empty placeholders.
        # Only values the menu can hold: a deleted channel or role, or a channel of
        # another type, as a default would make Discord reject the whole panel.
        self.gift_channel_select.default_values = self._defaults(
            self._selectable_channel(gift_channel), discord.SelectDefaultValueType.channel
        )
        self.manager_role_select.default_values = self._defaults(
            self._selectable_role(manager_role), discord.SelectDefaultValueType.role
        )
        self.calendar_channel_select.default_values = self._defaults(
            self._selectable_channel(calendar_channel), discord.SelectDefaultValueType.channel
        )

        gift_label = tr(locale, "Gift-code announcements", "Оголошення подарункових кодів")
        calendar_label = tr(locale, "Event calendar", "Календар подій")
        news_label = tr(locale, "Update news", "Новини оновлень")
        notice_label = tr(locale, "Alliance notice", "Оголошення альянсу")
        other_settings = [
            tr(locale, "Bot manager role", "Роль менеджера бота") + f": {_mention_role(manager_role, locale)}",
            tr(locale, "Reminder timezone", "Часовий пояс нагадувань") + f": **{time_zone}**",
            tr(locale, "Chat translation", "Переклад чату") + f": {_translation_summary(languages, locale)}",
            f"{news_label}: {describe_destination(self._guild, guild_config, locale)}",
            f"{notice_label}: {_alliance_notice_summary(guild_config, locale)}",
            tr(locale, "AI replies", "Відповіді ШІ") + f": **{ai_replies_status}**",
            # Event pings have no room among these controls: say whether they are on and where
            # they are set.
            await self._event_pings_line(locale),
        ]
        lines = [tr(locale, "Server", "Сервер") + f": **{self._guild_name}**"]
        if kingdom and gift_channel and calendar_channel:
            lines += [
                tr(locale, "Kingdom", "Королівство") + f": **{kingdom}**",
                f"{gift_label}: {_mention_channel(gift_channel, locale)}",
                f"{calendar_label}: {self._calendar_summary(calendar_channel, kingdom)}",
                *other_settings,
                "",
                tr(
                    locale,
                    "Use the buttons and menus below to change a setting. Clear a menu's selection to unset it.",
                    "Змінюйте налаштування кнопками й меню нижче. Очистіть вибір у меню, щоб скасувати налаштування.",
                ),
            ]
        else:
            lines += ["", *self._checklist(kingdom, gift_channel, calendar_channel), "", *other_settings]
        warnings = [
            warning
            for warning in (
                self._channel_warning(gift_channel, gift_label),
                self._channel_warning(calendar_channel, calendar_label, pictures=True),
                self._channel_warning(
                    getattr(guild_config, "update_news_channel_id", None)
                    if getattr(guild_config, "update_news_enabled", True)
                    else None,
                    news_label,
                ),
                self._channel_warning(
                    getattr(guild_config, "alliance_notice_channel_id", None)
                    if getattr(guild_config, "alliance_notice_aid", None)
                    else None,
                    notice_label,
                ),
            )
            if warning
        ] + [_service_message(locale, warning) for warning in self._warnings]
        notes = [_service_message(locale, note) for note in self._notes]
        # The same settings on one page of the web site, easier on a phone than five rows of controls.
        link = site_url(f"/s/{self._guild_id}/settings")
        lines.extend(
            ["", tr(locale, f"Also on the web: [this server's settings]({link}).", f"Також на сайті: [налаштування цього сервера]({link}).")]
        )
        if notes:
            lines.extend(["", "✅ " + "\n✅ ".join(notes)])
        if warnings:
            lines.extend(["", "⚠️ " + "\n⚠️ ".join(warnings)])
        self._warnings = []
        self._notes = []
        return build_status_embed(
            title=tr(locale, "Bot settings", "Налаштування бота"),
            description="\n".join(lines),
            color=EmbedColors.NEUTRAL,
            footer=tr(
                locale,
                "Managers: Manage Server, the manager role, or the bot owners · "
                "Members with the manager role may also need the commands enabled in "
                "Server Settings → Integrations",
                "Менеджери: дозвіл «Керувати сервером», роль менеджера або власники бота · "
                "Учасникам із роллю менеджера, можливо, треба ще дозволити команди в "
                "Налаштуваннях сервера → Інтеграції",
            ),
        )

    def _checklist(self, kingdom: int | None, gift_channel: int | None, calendar_channel: int | None) -> list[str]:
        """The three setup steps: done ones with their value, the next one marked, each with what to press."""
        locale = self.locale
        gift_value = _mention_channel(gift_channel, locale)
        post_label = tr(locale, "Post the gift-code panel", "Опублікувати панель подарункових кодів")
        set_kingdom = tr(locale, "Set kingdom", "Вибрати королівство")
        if self._can_post_panel and not self._panel_posted:
            gift_value += tr(
                locale, f" · press **{post_label}** to put its buttons there", f" · натисніть **{post_label}**, щоб додати туди кнопки"
            )
        steps = (
            (
                bool(kingdom),
                tr(locale, "Kingdom", "Королівство"),
                f"**{kingdom}**",
                tr(
                    locale,
                    f"press **{set_kingdom}** and enter the kingdom this server plays in.",
                    f"натисніть **{set_kingdom}** і введіть королівство, у якому грає сервер.",
                ),
            ),
            (
                bool(gift_channel),
                tr(locale, "Gift codes", "Подарункові коди"),
                gift_value,
                tr(
                    locale,
                    "pick the channel for new codes and their results in the **Gift-code channel** menu"
                    + (", then post the gift-code panel there." if self._can_post_panel else "."),
                    "виберіть канал для нових кодів і їхніх результатів у меню **Канал подарункових кодів**"
                    + (", тоді опублікуйте там панель подарункових кодів." if self._can_post_panel else "."),
                ),
            ),
            (
                bool(calendar_channel),
                tr(locale, "Daily event calendar", "Щоденний календар подій"),
                self._calendar_summary(calendar_channel, kingdom),
                tr(
                    locale,
                    "pick its channel in the **Event calendar channel** menu.",
                    "виберіть для нього канал у меню **Канал календаря подій**.",
                ),
            ),
        )
        done = sum(1 for step in steps if step[0])
        lines = [
            tr(
                locale,
                f"**Setup: {done} of {len(steps)} steps done**",
                f"**Налаштування: виконано {done} з {len(steps)} кроків**",
            )
        ]
        next_marked = False
        for number, (is_done, name, value, todo) in enumerate(steps, 1):
            if is_done:
                lines.append(f"✅ **{number}. {name}** — {value}")
            elif not next_marked:
                next_marked = True
                lines.append(f"➡️ **{number}. {name}** — " + tr(locale, f"next: {todo}", f"далі: {todo}"))
            else:
                lines.append(f"⬜ **{number}. {name}** — {todo}")
        return lines

    def _calendar_summary(self, channel_id: int | None, kingdom: int | None) -> str:
        locale = self.locale
        if channel_id and kingdom:
            return tr(
                locale,
                f"<#{channel_id}> · every day at {DAILY_POST_TIME:%H:%M} UTC",
                f"<#{channel_id}> · щодня о {DAILY_POST_TIME:%H:%M} UTC",
            )
        if channel_id:
            set_kingdom = tr(locale, "Set kingdom", "Вибрати королівство")
            return tr(
                locale,
                f"<#{channel_id}> · not posted yet: press **{set_kingdom}**",
                f"<#{channel_id}> · ще не публікувався: натисніть **{set_kingdom}**",
            )
        return tr(locale, "Not set", "Не вибрано")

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

    def _sync_random_replies_button(self, enabled: bool) -> None:
        self.toggle_random_replies_button.style = discord.ButtonStyle.success if enabled else discord.ButtonStyle.secondary
        self.toggle_random_replies_button.label = (
            tr(self.locale, "AI replies: on", "Відповіді ШІ: увімк.") if enabled
            else tr(self.locale, "AI replies: off", "Відповіді ШІ: вимк.")
        )

    def _sync_kingdom_button(self, kingdom: int | None) -> None:
        self.kingdom_button.label = (
            tr(self.locale, f"Kingdom: {kingdom}", f"Королівство: {kingdom}") if kingdom
            else tr(self.locale, "Set kingdom", "Вибрати королівство")
        )
        # The first setup step stands out until it is done.
        self.kingdom_button.style = discord.ButtonStyle.secondary if kingdom else discord.ButtonStyle.primary

    def _sync_time_zone_button(self, time_zone: str) -> None:
        self.time_zone_button.label = tr(self.locale, f"Timezone: {time_zone}", f"Часовий пояс: {time_zone}")[:80]

    def _sync_translation_menu(self, languages: tuple[Language, ...]) -> None:
        # Fresh options for this panel: the ones on the class are shared by every panel.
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

    def _sync_panel_button(self, gift_channel: int | None) -> None:
        self.post_panel_button.disabled = not gift_channel
        self.post_panel_button.style = (
            discord.ButtonStyle.primary if gift_channel and not self._panel_posted else discord.ButtonStyle.secondary
        )

    # Not named ``_refresh``: that is discord.py's own View method, called with the
    # message's components when a message carrying the view is edited.
    async def _show(self, interaction: discord.Interaction) -> None:
        self.message = await interaction.edit_original_response(embed=await self.build_embed(), view=self)

    async def redraw(self) -> None:
        """Show the settings again after one was changed outside this panel's own controls."""
        if self.message is None:
            return
        try:
            await edit_panel_message(self.message, embed=await self.build_embed(), view=self)
        except discord.HTTPException:
            logger.debug("Could not redraw the settings panel", exc_info=True)

    @discord.ui.button(label="Set kingdom", emoji="🏰", style=discord.ButtonStyle.secondary, row=0)
    async def kingdom_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        del button
        await interaction.response.send_modal(ServerKingdomModal(self, current=self._kingdom))

    @discord.ui.button(label="Post the gift-code panel", emoji="🎁", style=discord.ButtonStyle.secondary, row=0)
    async def post_panel_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        """Post the gift-code panel in the server's gift-code channel: the one place to post it."""
        del button
        post_panel = getattr(self._gift, "post_panel", None)
        if not callable(post_panel):
            await interaction.response.send_message(
                tr(
                    interaction,
                    "The gift-code panel is unavailable right now.",
                    "Панель подарункових кодів зараз недоступна.",
                ),
                ephemeral=True,
            )
            return
        await interaction.response.defer()
        channel_id = getattr(await self._settings(), "gift_code_channel_id", None)
        guild = self._guild or getattr(interaction, "guild", None)
        get_channel = getattr(guild, "get_channel", None)
        channel = get_channel(channel_id) if channel_id and callable(get_channel) else None
        locale = self.locale
        if not channel_id:
            self._warnings.append(
                tr(
                    locale,
                    "Pick the gift-code channel first, then post the gift-code panel.",
                    "Спершу виберіть канал подарункових кодів, тоді опублікуйте панель.",
                )
            )
        elif channel is None:
            self._warnings.append(
                tr(
                    locale,
                    f"I can't find <#{channel_id}>. Pick the gift-code channel again.",
                    f"Не можу знайти <#{channel_id}>. Виберіть канал подарункових кодів ще раз.",
                )
            )
        else:
            try:
                await post_panel(channel)
            except discord.HTTPException:
                logger.info("Could not post the gift-code panel in channel %s", channel_id, exc_info=True)
                self._warnings.append(
                    tr(
                        locale,
                        f"I could not post the gift-code panel in <#{channel_id}>. "
                        "I need View Channel, Send Messages and Embed Links there.",
                        f"Не вдалося опублікувати панель подарункових кодів у <#{channel_id}>. Мені потрібні там "
                        "дозволи «Переглядати канал», «Надсилати повідомлення» й «Вбудовувати посилання».",
                    )
                )
            else:
                self._panel_posted = True
                self._notes.append(
                    tr(
                        locale,
                        f"The gift-code panel is posted in <#{channel_id}>. Pin it so members can always find it.",
                        f"Панель подарункових кодів опубліковано в <#{channel_id}>. Закріпіть її, щоб учасники "
                        "завжди могли її знайти.",
                    )
                )
        await self._show(interaction)

    @discord.ui.button(label="Timezone: UTC", emoji="🕒", style=discord.ButtonStyle.secondary, row=0)
    async def time_zone_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        del button
        await interaction.response.send_modal(ServerTimezoneModal(self, current=self._time_zone))

    @discord.ui.button(label="AI Replies", style=discord.ButtonStyle.secondary, row=0)
    async def toggle_random_replies_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        del button
        await interaction.response.defer()
        guild_config = await self._settings()
        updated = await self._guild_config_service.set_use_random_replies_for_guild(
            self._guild_id,
            not guild_config.use_random_replies,
        )
        self._sync_random_replies_button(updated.use_random_replies)
        await self._show(interaction)

    @discord.ui.button(label="News & notices", emoji="📰", style=discord.ButtonStyle.secondary, row=0)
    async def news_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        """Open the small panel for the bot's update news and the alliance's notices."""
        del button
        view = NewsView(self)
        await interaction.response.send_message(embed=await view.build_embed(), view=view, ephemeral=True)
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
        if warning:
            self._warnings.append(warning)
        changes = kingdom_changes(kingdom, await self._settings())
        if "alliance_notice_aid" in changes:
            self._warnings.append(
                tr(
                    self.locale,
                    "Alliance notices are off: the alliance was in the old kingdom. Press **News & notices** to pick a new one.",
                    "Оголошення альянсу вимкнено: альянс був зі старого королівства. "
                    "Натисніть **Новини й оголошення**, щоб вибрати новий.",
                )
            )
        if pending_channel_id:
            changes["calendar_channel_id"] = pending_channel_id
        await self._guild_config_service.update_for_guild(self._guild_id, **changes)
        await self._post_calendar_now()
        await self._show(interaction)

    async def apply_time_zone(self, interaction: discord.Interaction, raw_time_zone: str) -> None:
        """Save the timezone reminder times are entered in, from the modal."""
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
                    f"`{shown}` is not a timezone I know. Use a name from the tz database, such as "
                    "`Europe/Kyiv`, `America/New_York`, `Asia/Tokyo` or `UTC`. A city alone, like `Kyiv`, works too.",
                    f"`{shown}` — невідомий мені часовий пояс. Вкажіть назву з бази tz, наприклад "
                    "`Europe/Kyiv`, `America/New_York`, `Asia/Tokyo` або `UTC`. Підійде й саме місто англійською, як `Kyiv`.",
                ),
                ephemeral=True,
            )
            return
        await interaction.response.defer()
        await self._guild_config_service.update_for_guild(self._guild_id, time_zone=time_zone)
        local_now = datetime.now(ZoneInfo(time_zone))
        self._notes.append(
            tr(
                self.locale,
                f"Reminder times are entered in **{time_zone}** (it is {local_now:%H:%M} there now).",
                f"Час нагадувань вводиться за поясом **{time_zone}** (там зараз {local_now:%H:%M}).",
            )
        )
        await self._show(interaction)

    async def _post_calendar_now(self) -> None:
        """Post today's calendar once the daily post is fully set up, as a visible check."""
        result = await post_calendar_now(self._calendar, self._guild_config_service, self._guild_id)
        if result is not None:
            posted, message = result
            (self._notes if posted else self._warnings).append(message)

    async def _update(self, interaction: discord.Interaction, **changes) -> None:
        await interaction.response.defer()
        await self._guild_config_service.update_for_guild(self._guild_id, **changes)
        await self._show(interaction)

    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=_TEXT_CHANNEL_TYPES,
        placeholder="Gift-code channel (new codes, results and the gift-code panel)",
        min_values=0,
        max_values=1,
        row=1,
    )
    async def gift_channel_select(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        channel_id = select.values[0].id if select.values else None
        if channel_id and self._can_post_panel:
            # A new channel has no panel yet: point at the button that posts one.
            self._panel_posted = False
            self._notes.append(
                tr(
                    self.locale,
                    f"New gift codes are announced in <#{channel_id}>. "
                    "Press **Post the gift-code panel** to put its buttons there.",
                    f"Нові подарункові коди оголошуються в <#{channel_id}>. "
                    "Натисніть **Опублікувати панель подарункових кодів**, щоб додати туди кнопки.",
                )
            )
        await self._update(interaction, gift_code_channel_id=channel_id)

    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=_TEXT_CHANNEL_TYPES,
        placeholder=f"Event calendar channel (daily post at {DAILY_POST_TIME:%H:%M} UTC)",
        min_values=0,
        max_values=1,
        row=2,
    )
    async def calendar_channel_select(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        channel_id = select.values[0].id if select.values else None
        if channel_id is None:
            await self._update(interaction, calendar_channel_id=None)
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

    @discord.ui.select(
        cls=discord.ui.RoleSelect,
        placeholder="Bot manager role (optional)",
        min_values=0,
        max_values=1,
        row=3,
    )
    async def manager_role_select(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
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
        role = select.values[0] if select.values else None
        if role is not None and not role_is_assignable(role):
            self._warnings.append(ROLE_NOT_ASSIGNABLE)
            await interaction.response.defer()
            await self._show(interaction)
            return
        await self._update(interaction, manager_role_id=role.id if role is not None else None)

    @discord.ui.select(
        placeholder=f"Chat translation: the server's languages (up to {MAX_SERVER_LANGUAGES}, none = off)",
        min_values=0,
        max_values=MAX_SERVER_LANGUAGES,
        options=[discord.SelectOption(label=language.name, value=language.code) for language in SERVER_LANGUAGES],
        row=4,
    )
    async def translation_languages_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        """Chat is translated between the picked languages; with none picked it is off."""
        setting = setting_from_codes(select.values)
        self._notes.append(_translation_note(languages_from_setting(setting), self.locale))
        await self._update(interaction, translation_languages=setting)


class NewsView(OwnedView):
    """What the bot tells a server by itself: its own update news, and the notices of the
    server's alliance in the game.

    Opened from the settings panel, whose five rows are taken; every change here is
    shown there too.
    """

    ALLIANCE_LIST_SECONDS = 25.0
    # Discord's limit for one menu.
    MAX_ALLIANCES = 25

    def __init__(self, parent: GuildConfigView, timeout: float = 300.0):
        super().__init__(parent.author_id, timeout=timeout)
        self._parent = parent
        # The alliances the menu offers, of which kingdom, and whether they are still coming.
        self._alliances: list[dict[str, Any]] = []
        self._alliances_of: int | None = None
        self._loading = True
        self._note: str | None = None
        locale = parent.locale
        self.channel_select.placeholder = tr(
            locale,
            "Update news channel (none = the server's general channel)",
            "Канал новин оновлень (жодного — загальний канал сервера)",
        )
        self.notice_channel_select.placeholder = tr(
            locale, "Channel for the alliance's notices", "Канал для оголошень альянсу"
        )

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
        if self.message is None:
            return
        try:
            await edit_panel_message(self.message, embed=await self.build_embed(), view=self)
        except discord.HTTPException:
            logger.debug("Could not show the alliances in the news panel", exc_info=True)

    def _sync_alliance_menu(self, settings) -> None:
        locale = self._parent.locale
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
            placeholder = tr(locale, "Alliance: set the server's kingdom first", "Альянс: спершу виберіть королівство сервера")
        elif self._loading:
            placeholder = tr(locale, "Loading the kingdom's alliances…", "Завантажую альянси королівства…")
        elif not options:
            placeholder = tr(
                locale,
                "The list of alliances did not load: open this again later",
                "Список альянсів не завантажився: відкрийте це ще раз пізніше",
            )
        else:
            placeholder = tr(
                locale, "Alliance whose notices are posted (none = off)", "Альянс, чиї оголошення публікувати (жодного — вимкнено)"
            )
        self.alliance_select.placeholder = placeholder
        self.alliance_select.disabled = not options
        # A menu cannot be sent without options, even one that is switched off.
        self.alliance_select.options = options or [discord.SelectOption(label="—", value="none")]

    async def build_embed(self) -> discord.Embed:
        settings = await self._parent._settings()
        enabled = getattr(settings, "update_news_enabled", True)
        locale = self._parent.locale
        self.toggle_button.label = (
            tr(locale, "Turn off update news", "Вимкнути новини оновлень") if enabled
            else tr(locale, "Turn on update news", "Увімкнути новини оновлень")
        )
        self.toggle_button.style = discord.ButtonStyle.secondary if enabled else discord.ButtonStyle.success
        notice_channel = getattr(settings, "alliance_notice_channel_id", None)
        for select, channel_id in (
            (self.channel_select, getattr(settings, "update_news_channel_id", None)),
            (self.notice_channel_select, notice_channel),
        ):
            select.default_values = GuildConfigView._defaults(
                self._parent._selectable_channel(channel_id), discord.SelectDefaultValueType.channel
            )
        self._sync_alliance_menu(settings)
        posted_in = tr(locale, "Posted in", "Де публікується")
        alliance = getattr(settings, "alliance_notice_name", None)
        notice_label = tr(locale, "Alliance notice", "Оголошення альянсу")
        lines = [
            "**" + tr(locale, "Update news", "Новини оновлень") + "**",
            tr(
                locale,
                "When the bot learns something new, it posts a short note about it, "
                "written in the server's chat languages.",
                "Коли бот навчається чогось нового, він публікує коротку замітку про це "
                "мовами чату сервера.",
            ),
            f"{posted_in}: {describe_destination(self._parent._guild, settings, locale)}",
            "",
            f"**{notice_label}**",
            tr(
                locale,
                "When an R4 or R5 writes a new notice in the game, the bot posts it in this server, "
                "translated into the server's chat languages.",
                "Коли R4 або R5 пише в грі нове оголошення, бот публікує його на цьому сервері "
                "із перекладом мовами чату сервера.",
            ),
            tr(locale, "Alliance", "Альянс")
            + f": {'**' + discord.utils.escape_markdown(alliance) + '**' if alliance else tr(locale, 'Not set', 'Не вибрано')}",
            f"{posted_in}: {_mention_channel(notice_channel, locale)}",
            "",
            tr(
                locale,
                "Pick from the menus below. Clear the update news channel to use the server's general "
                "channel; clear the alliance to stop its notices.",
                "Вибирайте в меню нижче. Очистіть канал новин оновлень, щоб публікувати їх у загальному "
                "каналі сервера; очистіть альянс, щоб зупинити його оголошення.",
            ),
        ]
        if self._note:
            lines += ["", f"✅ {self._note}"]
        warning = self._parent._channel_warning(notice_channel, notice_label)
        if warning:
            lines += ["", f"⚠️ {warning}"]
        self._note = None
        return build_status_embed(
            title=tr(locale, "News & notices", "Новини й оголошення"),
            description="\n".join(lines),
            color=EmbedColors.NEUTRAL,
        )

    async def _save(self, interaction: discord.Interaction, **changes) -> None:
        if not interaction.response.is_done():
            await interaction.response.defer()
        settings = await self._parent._guild_config_service.update_for_guild(self._parent._guild_id, **changes)
        channel_id = getattr(settings, "alliance_notice_channel_id", None)
        if "alliance_notice_last" in changes and channel_id and getattr(settings, "alliance_notice_aid", None):
            locale = self._parent.locale
            self._note = tr(
                locale,
                f"The alliance's current notice appears in <#{channel_id}> in a few minutes, then every new one.",
                f"Поточне оголошення альянсу з'явиться в <#{channel_id}> за кілька хвилин, а далі — кожне нове.",
            )
        self.message = await interaction.edit_original_response(embed=await self.build_embed(), view=self)
        await self._parent.redraw()

    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=_TEXT_CHANNEL_TYPES,
        placeholder="Update news channel (none = the server's general channel)",
        min_values=0,
        max_values=1,
        row=0,
    )
    async def channel_select(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        channel_id = select.values[0].id if select.values else None
        await self._save(interaction, **update_news_channel_changes(channel_id))

    @discord.ui.select(
        placeholder="Alliance whose notices are posted (none = off)",
        min_values=0,
        max_values=1,
        options=[discord.SelectOption(label="—", value="none")],
        row=1,
    )
    async def alliance_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        aid = positive_int(select.values[0]) if select.values else None
        if aid is None:
            await self._save(interaction, **alliance_notice_changes(None, None))
            return
        await interaction.response.defer()
        settings = await self._parent._settings()
        if self._alliances_of is not None and getattr(settings, "kingdom_id", None) != self._alliances_of:
            # The kingdom was changed while this panel was open: offer that one's alliances.
            await self.load_alliances()
            return
        name = next((option.label for option in select.options if option.value == str(aid)), f"Alliance {aid}")
        await self._save(interaction, **alliance_notice_changes(aid, name))

    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=_TEXT_CHANNEL_TYPES,
        placeholder="Channel for the alliance's notices",
        min_values=0,
        max_values=1,
        row=2,
    )
    async def notice_channel_select(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        channel_id = select.values[0].id if select.values else None
        await self._save(interaction, **alliance_notice_channel_changes(channel_id))

    @discord.ui.button(label="Turn off update news", style=discord.ButtonStyle.secondary, row=3)
    async def toggle_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        del button
        settings = await self._parent._settings()
        await self._save(interaction, update_news_enabled=not getattr(settings, "update_news_enabled", True))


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
        # Posts the gift-code panel for the setup checklist (``post_panel(channel)``).
        self._gift_handler = gift_handler
        self._admin_user_ids = admin_user_ids or set()
        self._access = access_policy or AccessPolicy(
            self._admin_user_ids,
            guild_configuration_service=guild_config_service,
        )
        logger.info("GuildConfigHandler initialized")

    def register_commands(self):
        @self._bot.tree.command(name="settings", description="Server settings: kingdom, channels, translation, update news, timezone, manager role, AI replies")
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
            guild_name=interaction.guild.name,
            guild_config_service=self._guild_config_service,
            access_policy=self._access,
            guild=interaction.guild if isinstance(interaction.guild, discord.Guild) else None,
            calendar=self._calendar_handler,
            gift=self._gift_handler,
            locale=locale_of(interaction),
        )
        view.message = await interaction.edit_original_response(
            embed=await view.build_embed(),
            view=view,
        )
