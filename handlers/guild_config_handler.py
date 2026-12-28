"""Discord UI for guild-wide bot configuration: ``/settings``.

The panel is private to the manager who opened it, so it is in their Discord language
(``handlers.i18n``). It is one message that changes: a summary in sentences, and behind its
buttons **Channels**, **Chat** and **General**, each with **Back**. The summary and the lines
under the settings are written in ``handlers.settings_texts``.

The panel is a ``LayoutView``: a message made of components only, in which each setting's
name and value stand beside the control that changes it. Discord allows 40 components and
4000 characters of text in such a message, and no embed.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import discord
from discord.ext import commands

from handlers.calendar_handler import DAILY_POST_TIME
from handlers.command_mentions import mention
from handlers.gift_channel import Panel, move_panel, panel_is_there
from handlers.i18n import locale_of, tr
from handlers.permissions import AccessPolicy, manager_only_command, send_denied
from handlers.server_setup import ReopenView, Result, ServerSetup, delete_receipt, language_options
from handlers.settings_texts import (
    Place,
    ai_replies_line,
    closed_channels,
    joined,
    places,
    reminders_line,
    service_message,
    summary_lines,
    translation_line,
)
from handlers.setup_prompts import channel_problem
from handlers.ui import (
    EmbedColors,
    OwnedLayout,
    edit_panel_message,
    open_on_site,
    problem_embed,
    send_ui_error,
    site_button,
)
from handlers.update_news_handler import news_channel
from services.alliances import alliance_label
from services.guild_configuration_service import (
    DEFAULT_TIME_ZONE,
    GuildConfigurationService,
    canonical_time_zone,
    format_channel_ids,
    parse_channel_ids,
)
from services.reminder_rules import NO_PING
from services.server_settings import (
    MAX_SKIP_CHANNELS,
    ROLE_NOT_ASSIGNABLE,
    SettingsOutcome,
    alliance_notice_changes,
    alliance_notice_channel_changes,
    kvk_post_channel_changes,
    may_change_manager_role,
    post_calendar_now,
    role_is_assignable,
    update_news_channel_changes,
)
from services.text_utils import positive_int
from services.time_zones import MENU_ZONES, clock_in, time_zone_label
from services.translation_languages import MAX_SERVER_LANGUAGES, languages_from_setting, setting_from_codes

logger = logging.getLogger(__name__)

_TEXT_CHANNEL_TYPES = [discord.ChannelType.text, discord.ChannelType.news]

SUMMARY, CHANNELS, CHAT, GENERAL = "summary", "channels", "chat", "general"


class TimeZoneForm(discord.ui.Modal, title="Another time zone"):
    """For a clock that is not in the menu."""

    def __init__(self, view: GuildConfigView, *, typed: str = "", again: bool = False, locale=None):
        super().__init__(timeout=300, title=tr(locale, "Another time zone", "Інший часовий пояс"))
        self._view = view
        # Opened again from the message that said what was wrong, not from the panel.
        self._again = again
        self.time_zone = discord.ui.TextInput(
            placeholder=tr(locale, "For example Kyiv, Europe/Warsaw or UTC+2", "Наприклад, Київ, Europe/Warsaw або UTC+2"),
            default=typed or None,
            min_length=1,
            max_length=64,
        )
        self.add_item(
            discord.ui.Label(text=tr(locale, "City or offset", "Місто або різниця з UTC"), component=self.time_zone)
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self._view.apply_time_zone(interaction, str(self.time_zone.value), again=self._again)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await send_ui_error(interaction, error)


class GuildConfigView(OwnedLayout):
    """The settings panel of one manager.

    The controls are made once and keep their ids, so a press that arrives while the panel is
    being redrawn still finds its control; ``build`` puts the ones of the open screen in place
    around fresh text.
    """

    ALLIANCE_LIST_SECONDS = 25.0
    # Discord's limit for one menu.
    MAX_ALLIANCES = 25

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
        joins_the_chat: bool = False,
        timeout: float = 600.0,
        locale=None,
    ):
        super().__init__(author_id, timeout, locale)
        self._guild_id = guild_id
        self._guild_config_service = guild_config_service
        self._access = access_policy or AccessPolicy()
        self._guild = guild
        # The calendar handler: checks a kingdom, posts the calendar and owns the event pings.
        self._calendar = calendar
        # The gift-code handler: posts the gift-code panel and lists a kingdom's alliances.
        self._gift = gift
        # Whether AI replies also come without a mention (``RANDOM_REPLY_CHANCE``).
        self._joins_the_chat = joins_the_chat
        self._setup = ServerSetup(
            access_policy=self._access,
            guild_configuration_service=guild_config_service,
            calendar_handler=calendar,
            gift_handler=gift,
        )
        self._screen = SUMMARY
        # What there is to say about the last change, by the setting's key. It stays until the
        # next press: the panel is also redrawn when nobody touched it (the alliances arrive).
        self._said: dict[str, list[str]] = {}
        # As last shown: lets the kingdom form open without a database read.
        self._kingdom: int | None = None
        # Whether the gift-code panel is in the gift-code channel, asked when Channels opens.
        self._panel_there = True
        # The alliances the menu offers, of which kingdom, and whether they are still coming.
        self._alliances: list[dict[str, Any]] = []
        self._alliances_of: int | None = None
        self._loading = False
        self._background: set[asyncio.Task] = set()

        self.setup_button = self._button(
            self._open_setup, label=tr(locale, "Set up", "Налаштувати"), style=discord.ButtonStyle.primary
        )
        self.channels_button = self._button(self._open(CHANNELS), label=tr(locale, "Channels", "Канали"))
        self.chat_button = self._button(self._open(CHAT), label=tr(locale, "Chat", "Чат"))
        self.general_button = self._button(self._open(GENERAL), label=tr(locale, "General", "Загальне"))
        self.back_button = self._button(self._open(SUMMARY), label=tr(locale, "Back", "Назад"))

        self.gift_channel_select = self._channel_menu(self._pick_gift_channel)
        self.post_panel_button = self._button(
            self._post_panel, label=tr(locale, "Post the gift-code panel", "Опублікувати панель подарункових кодів")
        )
        self.calendar_channel_select = self._channel_menu(self._pick_calendar_channel)
        self.kvk_channel_select = self._channel_menu(self._pick_kvk_channel)
        self.alliance_select = self._menu(discord.ui.Select(min_values=0, max_values=1), self._pick_alliance)
        self.notice_channel_select = self._channel_menu(self._pick_notice_channel)
        self.news_channel_select = self._channel_menu(self._pick_news_channel)
        self.pings_button = self._button(self._open_pings)

        self.translation_languages_select = self._menu(
            discord.ui.Select(
                placeholder=tr(locale, "Off. Pick languages", "Вимкнено. Оберіть мови"),
                min_values=0,
                max_values=MAX_SERVER_LANGUAGES,
            ),
            self._pick_languages,
        )
        self.skip_channels_select = self._channel_menu(
            self._pick_skip_channels,
            placeholder=tr(locale, "Channels without translation", "Канали без перекладу"),
            max_values=MAX_SKIP_CHANNELS,
        )
        self.toggle_random_replies_button = self._button(self._toggle_ai_replies)

        self.kingdom_button = self._button(self._ask_kingdom)
        self.time_zone_select = self._menu(
            discord.ui.Select(placeholder=tr(locale, "Pick a time zone", "Оберіть часовий пояс")), self._pick_time_zone
        )
        self.time_zone_button = self._button(self._ask_time_zone, label=tr(locale, "Another one", "Інший пояс"))
        self.manager_role_select = self._menu(
            discord.ui.RoleSelect(placeholder=tr(locale, "Pick a role", "Оберіть роль"), min_values=0, max_values=1),
            self._pick_manager_role,
        )

    # -------------------------------------------------------------- the controls' making

    def _button(self, pressed, **kwargs) -> discord.ui.Button:
        button = discord.ui.Button(**kwargs)
        button.callback = self._afresh(pressed)
        return button

    def _menu(self, select, picked):
        select.callback = self._afresh(picked)
        return select

    def _afresh(self, answer: Callable[[discord.Interaction], Awaitable[None]]):
        """A press says only what came of it, not of the one before."""

        async def pressed(interaction: discord.Interaction) -> None:
            self._said = {}
            await answer(interaction)

        return pressed

    def _channel_menu(self, picked, *, placeholder: str | None = None, max_values: int = 1) -> discord.ui.ChannelSelect:
        """A menu of channels. A setting with a channel is on, and an empty menu says that it is off."""
        select = discord.ui.ChannelSelect(
            channel_types=_TEXT_CHANNEL_TYPES,
            placeholder=placeholder or tr(self.locale, "Off. Pick a channel", "Вимкнено. Оберіть канал"),
            min_values=0,
            max_values=max_values,
        )
        return self._menu(select, picked)

    def _open(self, screen: str) -> Callable[[discord.Interaction], Awaitable[None]]:
        async def pressed(interaction: discord.Interaction) -> None:
            await interaction.response.defer()
            self._screen = screen
            if screen == CHANNELS:
                await self._look_for_panel()
            await self._show(interaction)
            if screen == CHANNELS:
                # The list of alliances can take longer than anyone waits for a screen.
                await self.load_alliances()

        return pressed

    # ----------------------------------------------------------------- drawing the panel

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """The panel can stay open for a long time: re-check manager rights on every click."""
        if not await super().interaction_check(interaction):
            return False
        return await self._access.require_manager(interaction, "configure the bot", "налаштовувати бота")

    async def on_timeout(self) -> None:
        """Controls off, and a line that says why."""
        self.add_item(
            discord.ui.TextDisplay(
                tr(
                    self.locale,
                    f"This panel has expired. Open {mention('settings')} again.",
                    f"Час цієї панелі минув. Відкрийте {mention('settings')} ще раз.",
                )
            )
        )
        await super().on_timeout()

    # Not named ``_refresh``: that is discord.py's own view method, called with the
    # message's components when a message carrying the view is edited.
    async def _show(self, interaction: discord.Interaction) -> None:
        await self.build()
        self.message = await interaction.edit_original_response(view=self)

    async def redraw(self) -> bool:
        """Show the settings again after something changed outside this panel's own controls."""
        # An expired panel says so and has its controls off: it stays that way.
        if self.message is None or self.is_finished():
            return False
        try:
            await self.build()
            await edit_panel_message(self.message, view=self)
        except Exception:
            # What changed is saved: a panel that cannot show it is no failure of the change.
            logger.info("Could not redraw the settings panel", exc_info=True)
            return False
        return True

    def _saved(self, key: str, more: str = "") -> None:
        """Say under a setting that it is saved, and what follows from it.

        In place of what was said there: two changes may be on their way at once, and a form
        that was opened again is no press on this panel.
        """
        self._said[key] = ["-# " + tr(self.locale, "Saved.", "Збережено.") + (f" {more}" if more else "")]

    def _warn(self, key: str, message: str) -> None:
        said = self._said.setdefault(key, [])
        if message not in said:
            said.append(message)

    def _text(self, key: str, name: str, *lines: str | None) -> discord.ui.TextDisplay:
        """A setting's name, what it does now, and what there is to say about the last change."""
        return discord.ui.TextDisplay(
            "\n".join([f"**{name}**", *(line for line in lines if line), *self._said.get(key, [])])
        )

    async def _settings(self):
        return await self._guild_config_service.get_or_create_for_guild(self._guild_id)

    async def _pings(self):
        """The event pings' settings; None when there are none or they cannot be read."""
        service = getattr(self._calendar, "ping_service", None)
        if service is None:
            return None
        try:
            return await service.get(self._guild_id)
        except Exception:
            logger.warning("Could not load the event pings of guild %s", self._guild_id, exc_info=True)
            return None

    def _news_channel_id(self, settings) -> int | None:
        """Where the bot news go now: the chosen channel, or the one they go to without a choice."""
        if not getattr(settings, "update_news_enabled", True):
            return None
        chosen = getattr(settings, "update_news_channel_id", None)
        if chosen or self._guild is None:
            return chosen
        return getattr(news_channel(self._guild, settings), "id", None)

    async def build(self) -> None:
        """Read the settings and lay the open screen out again."""
        settings = await self._settings()
        pings = await self._pings() if self._screen in (SUMMARY, CHANNELS) else None
        locale = self.locale
        self._kingdom = getattr(settings, "kingdom_id", None)
        found = places(settings, bot_news_channel_id=self._news_channel_id(settings), pings=pings, locale=locale)
        warnings = closed_channels(self._guild, found, locale) if self._screen in (SUMMARY, CHANNELS) else []
        items = {
            SUMMARY: lambda: self._summary(settings, found),
            CHANNELS: lambda: self._channels(settings, pings, found),
            CHAT: lambda: self._chat(settings),
            GENERAL: lambda: self._general(settings),
        }[self._screen]()
        self.clear_items()
        if warnings:
            self.add_item(discord.ui.Container(discord.ui.TextDisplay("\n".join(warnings)), accent_colour=EmbedColors.WARNING))
        self.add_item(discord.ui.Container(*items))

    def _heading(self, text: str) -> discord.ui.TextDisplay:
        return discord.ui.TextDisplay(f"## {text}")

    def _summary(self, settings, found: list[Place]) -> list[discord.ui.Item]:
        locale = self.locale
        return [
            self._heading(tr(locale, "Server settings", "Налаштування сервера")),
            discord.ui.TextDisplay("\n".join([*summary_lines(settings, found, locale), *self._said.get("kingdom", [])])),
            discord.ui.ActionRow(
                *([] if self._kingdom else [self.setup_button]),
                self.channels_button,
                self.chat_button,
                self.general_button,
                # The same settings on one page of the web site, with room for longer explanations.
                site_button(open_on_site(locale), f"/s/{self._guild_id}/settings"),
            ),
        ]

    # ------------------------------------------------------------------------- channels

    def _channels(self, settings, pings, found: list[Place]) -> list[discord.ui.Item]:
        locale, row = self.locale, discord.ui.ActionRow
        gift = getattr(settings, "gift_code_channel_id", None)
        calendar = getattr(settings, "calendar_channel_id", None)
        kvk = getattr(settings, "kvk_post_channel_id", None)
        notices = getattr(settings, "alliance_notice_channel_id", None)
        for select, channel_id in (
            (self.gift_channel_select, gift),
            (self.calendar_channel_select, calendar),
            (self.kvk_channel_select, kvk),
            (self.notice_channel_select, notices),
            (self.news_channel_select, self._news_channel_id(settings)),
        ):
            self._show_channels(select, [channel_id])
        self._sync_alliance_menu(settings)
        no_panel = bool(gift) and not self._panel_there and self._channel(gift) is not None
        return [
            self._heading(tr(locale, "Channels", "Канали")),
            self._text(
                "gift",
                tr(locale, "Gift codes", "Подарункові коди"),
                self._not_in_the_menu(gift)
                if gift
                else tr(locale, "New codes and their results.", "Нові коди та їхні результати."),
                tr(locale, "Members have no buttons there now.", "Кнопок для учасників там зараз немає.")
                if no_panel
                else None,
            ),
            row(self.gift_channel_select),
            *([row(self.post_panel_button)] if no_panel else []),
            self._text(
                "calendar",
                tr(locale, "Daily event calendar", "Щоденний календар подій"),
                self._calendar_line(calendar),
                self._not_in_the_menu(calendar),
            ),
            row(self.calendar_channel_select),
            self._text(
                "kvk",
                tr(locale, "KvK news", "Новини KvK"),
                tr(locale, "The opponent, the daily score and the winner.", "Суперник, щоденний рахунок і переможець."),
                tr(locale, "Nothing is posted until the kingdom is set.", "Поки не вказано королівство, нічого не публікується.")
                if kvk and not self._kingdom
                else None,
                self._not_in_the_menu(kvk),
            ),
            row(self.kvk_channel_select),
            self._text(
                "notices",
                tr(locale, "Alliance notices", "Оголошення альянсу"),
                tr(locale, "The alliance's notice from the game, translated.", "Оголошення альянсу з гри, з перекладом."),
                self._half_set_notices(settings),
                self._not_in_the_menu(notices),
            ),
            row(self.alliance_select),
            row(self.notice_channel_select),
            self._text(
                "news",
                tr(locale, "Bot news", "Новини бота"),
                tr(locale, "What is new in the bot.", "Що нового в боті."),
                self._not_in_the_menu(getattr(settings, "update_news_channel_id", None)),
            ),
            row(self.news_channel_select),
            discord.ui.Section(
                self._text("pings", tr(locale, "Event pings", "Сповіщення про події"), self._pings_line(pings)),
                accessory=self.pings_button,
            ),
            row(self.back_button),
        ]

    def _calendar_line(self, channel_id: int | None) -> str | None:
        locale = self.locale
        # Discord shows it on the reader's own clock.
        at = f"<t:{int(datetime.combine(datetime.now(UTC).date(), DAILY_POST_TIME).timestamp())}:t>"
        if not channel_id:
            return tr(locale, f"The week's events, every day at {at}.", f"Події тижня, щодня о {at}.")
        if not self._kingdom:
            return tr(
                locale,
                "Nothing is posted until the kingdom is set.",
                "Поки не вказано королівство, нічого не публікується.",
            )
        if channel_problem(self._guild, channel_id):
            # Nothing goes out: the warning on top says why.
            return None
        return tr(locale, f"Posted every day at {at}.", f"Публікується щодня о {at}.")

    def _half_set_notices(self, settings) -> str | None:
        """The notices need an alliance and a channel: says which one is missing."""
        alliance = getattr(settings, "alliance_notice_aid", None)
        channel_id = getattr(settings, "alliance_notice_channel_id", None)
        if alliance and not channel_id:
            return tr(self.locale, "Pick a channel for them too.", "Оберіть для них і канал.")
        if channel_id and not alliance:
            return tr(self.locale, "Pick the alliance too.", "Оберіть і альянс.")
        return None

    def _pings_line(self, pings) -> str:
        locale = self.locale
        on = pings is not None and pings.enabled
        self.pings_button.label = tr(locale, "Change", "Змінити") if on else tr(locale, "Set up", "Налаштувати")
        self.pings_button.disabled = not callable(getattr(self._calendar, "open_pings", None))
        if not on:
            return tr(locale, "Off.", "Вимкнено.")
        whom = joined(
            [
                f"<@&{target}>" if str(target).isdigit() else f"@{str(target).lstrip('@')}"
                for target in pings.targets
                if str(target).casefold() != NO_PING
            ],
            locale,
        )
        line = tr(
            locale,
            f"In <#{pings.channel_id}>, {pings.lead_minutes} min before",
            f"У <#{pings.channel_id}>, за {pings.lead_minutes} хв",
        )
        return line + (tr(locale, f", pings {whom}.", f", згадує {whom}.") if whom else ".")

    def _channel(self, channel_id: int | None):
        return self._guild.get_channel(channel_id) if channel_id and self._guild is not None else None

    def _selectable(self, channel_id: int | None) -> bool:
        """Whether a menu can show the channel: a deleted one, or one of another type, as a
        default would make Discord reject the whole panel."""
        if not channel_id:
            return False
        return self._guild is None or getattr(self._channel(channel_id), "type", None) in _TEXT_CHANNEL_TYPES

    def _show_channels(self, select: discord.ui.ChannelSelect, channel_ids) -> None:
        select.default_values = [
            discord.SelectDefaultValue(id=int(channel_id), type=discord.SelectDefaultValueType.channel)
            for channel_id in channel_ids
            if self._selectable(channel_id)
        ]

    def _not_in_the_menu(self, channel_id: int | None) -> str | None:
        """Names a saved channel that the menu cannot show (a thread, say); it looks empty then."""
        if self._selectable(channel_id) or self._channel(channel_id) is None:
            return None
        return tr(self.locale, f"Now in <#{channel_id}>.", f"Зараз у <#{channel_id}>.")

    async def _look_for_panel(self) -> None:
        channel_id = getattr(await self._settings(), "gift_code_channel_id", None)
        if channel_id and self._guild is not None:
            self._panel_there = await panel_is_there(self._guild, self._guild_config_service, channel_id)

    async def _place_panel(self, channel_id: int | None) -> Panel:
        """Have the gift-code panel follow the channel, and remember whether members have it."""
        placed = Panel.FAILED
        if self._guild is not None:
            placed = await move_panel(self._guild, self._guild_config_service, self._gift, channel_id)
        self._panel_there = placed is not Panel.FAILED
        return placed

    def _panel_note(self, channel_id: int, placed: Panel) -> str:
        """What members can do in the gift-code channel now; "" when the panel is not there."""
        if placed is Panel.FAILED:
            return ""
        return tr(
            self.locale,
            f"Members can add their Governor ID in <#{channel_id}> now.",
            f"Учасники вже можуть додати свій ID правителя в <#{channel_id}>.",
        ) + (
            tr(self.locale, " Pin the panel so they can always find it.", " Закріпіть панель, щоб її завжди було легко знайти.")
            if placed is Panel.UNPINNED
            else ""
        )

    async def _pick_gift_channel(self, interaction: discord.Interaction) -> None:
        values = self.gift_channel_select.values
        channel_id = values[0].id if values else None
        await interaction.response.defer()
        await self._guild_config_service.update_for_guild(self._guild_id, gift_code_channel_id=channel_id)
        placed = await self._place_panel(channel_id)
        self._saved("gift", self._panel_note(channel_id, placed) if channel_id else "")
        await self._show(interaction)

    async def _post_panel(self, interaction: discord.Interaction) -> None:
        """Post the gift-code panel where it is missing: someone deleted it, or it could not be posted."""
        await interaction.response.defer()
        channel_id = getattr(await self._settings(), "gift_code_channel_id", None)
        if channel_id:
            placed = await self._place_panel(channel_id)
            if note := self._panel_note(channel_id, placed):
                self._said["gift"] = [f"-# {note}"]
            elif not channel_problem(self._guild, channel_id):
                # A closed channel is explained on top; anything else passes.
                self._warn(
                    "gift",
                    tr(
                        self.locale,
                        "The panel could not be posted. Try again in a minute.",
                        "Не вдалося опублікувати панель. Спробуйте ще раз за хвилину.",
                    ),
                )
        await self._show(interaction)

    async def _pick_calendar_channel(self, interaction: discord.Interaction) -> None:
        values = self.calendar_channel_select.values
        channel_id = values[0].id if values else None
        if channel_id is None:
            await self._update(interaction, "calendar", calendar_channel_id=None)
            return
        if not self._kingdom:
            # The post needs a kingdom: ask for it now and save both together.
            await self._setup.open_kingdom_form(
                interaction, self._after_form, also={"calendar_channel_id": channel_id}
            )
            # Until the form is sent the channel is not saved: the menu must not show it.
            await self.redraw()
            return
        await interaction.response.defer()
        await self._guild_config_service.update_for_guild(
            self._guild_id, calendar_channel_id=channel_id, calendar_last_posted_on=None
        )
        # Posted right away, as a visible check.
        result = await post_calendar_now(self._calendar, self._guild_config_service, self._guild_id)
        posted, message = result or (True, "")
        message = service_message(self.locale, message)
        self._saved("calendar", message if posted else "")
        if not posted:
            self._warn("calendar", message)
        await self._show(interaction)

    async def _pick_kvk_channel(self, interaction: discord.Interaction) -> None:
        values = self.kvk_channel_select.values
        more = tr(
            self.locale,
            "During a KvK its latest news appears there in a few minutes, otherwise after the next draw.",
            "Під час KvK остання новина з'явиться там за кілька хвилин, інакше після наступного жеребкування.",
        )
        await self._update(
            interaction,
            "kvk",
            more if values and self._kingdom else "",
            **kvk_post_channel_changes(values[0].id if values else None),
        )

    async def _pick_news_channel(self, interaction: discord.Interaction) -> None:
        values = self.news_channel_select.values
        await self._update(interaction, "news", **update_news_channel_changes(values[0].id if values else None))

    async def _open_pings(self, interaction: discord.Interaction) -> None:
        await self._calendar.open_pings(interaction, on_saved=self.redraw)

    # ----------------------------------------------------------------- alliance notices

    async def load_alliances(self) -> None:
        """Fill the menu with the strongest alliances of the server's kingdom, then show it."""
        look_up = getattr(self._gift, "look_up_alliances", None)
        kingdom = self._kingdom
        if not kingdom or self._loading or (self._alliances and self._alliances_of == kingdom):
            return
        self._loading = True
        found: list[dict[str, Any]] = []
        try:
            if callable(look_up):
                found = (await asyncio.wait_for(look_up(kingdom), self.ALLIANCE_LIST_SECONDS)).alliances
        except Exception:
            logger.warning("Could not list the alliances of kingdom %s", kingdom, exc_info=True)
        finally:
            self._loading = False
        self._alliances = [alliance for alliance in found if positive_int(alliance.get("aid")) is not None]
        self._alliances_of = kingdom
        if self._kingdom != kingdom:
            # Changed while the list was on its way.
            await self.load_alliances()
            return
        if self._screen == CHANNELS:
            await self.redraw()

    def _sync_alliance_menu(self, settings) -> None:
        locale = self.locale
        chosen = getattr(settings, "alliance_notice_aid", None)
        # Those of the old kingdom are not offered while the new one's are on their way.
        listed = self._alliances if self._alliances_of == self._kingdom else []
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
            for alliance in listed[: self.MAX_ALLIANCES]
        ]
        if chosen and not any(option.default for option in options):
            # Not among the strongest now, or the list did not come: it can still be cleared.
            name = getattr(settings, "alliance_notice_name", None) or f"Alliance {chosen}"
            options = [
                discord.SelectOption(label=name[:100], value=str(chosen), default=True),
                *options[: self.MAX_ALLIANCES - 1],
            ]
        if not self._kingdom:
            placeholder = tr(locale, "Set the server's kingdom first", "Спершу вкажіть королівство сервера")
        elif self._alliances_of != self._kingdom:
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

    async def _save_notices(self, interaction: discord.Interaction, **changes) -> None:
        settings = await self._guild_config_service.update_for_guild(self._guild_id, **changes)
        channel_id = getattr(settings, "alliance_notice_channel_id", None)
        self._saved(
            "notices",
            tr(
                self.locale,
                f"The current notice appears in <#{channel_id}> in a few minutes, then every new one.",
                f"Поточне оголошення з'явиться в <#{channel_id}> за кілька хвилин, далі кожне нове.",
            )
            if channel_id and getattr(settings, "alliance_notice_aid", None)
            else "",
        )
        await self._show(interaction)

    async def _pick_alliance(self, interaction: discord.Interaction) -> None:
        values = self.alliance_select.values
        aid = positive_int(values[0]) if values else None
        await interaction.response.defer()
        if aid is None:
            await self._save_notices(interaction, **alliance_notice_changes(None, None))
            return
        self._kingdom = getattr(await self._settings(), "kingdom_id", None)
        if self._alliances_of is not None and self._kingdom != self._alliances_of:
            # The kingdom was changed while this panel was open: offer that one's alliances.
            await self._show(interaction)
            await self.load_alliances()
            return
        options = self.alliance_select.options
        name = next((option.label for option in options if option.value == str(aid)), f"Alliance {aid}")
        await self._save_notices(interaction, **alliance_notice_changes(aid, name))

    async def _pick_notice_channel(self, interaction: discord.Interaction) -> None:
        values = self.notice_channel_select.values
        await interaction.response.defer()
        await self._save_notices(interaction, **alliance_notice_channel_changes(values[0].id if values else None))

    # ----------------------------------------------------------------------------- chat

    def _chat(self, settings) -> list[discord.ui.Item]:
        locale, row = self.locale, discord.ui.ActionRow
        languages = languages_from_setting(getattr(settings, "translation_languages", None))
        self.translation_languages_select.options = language_options({language.code for language in languages}, locale)
        skipped = sorted(
            channel_id
            for channel_id in parse_channel_ids(getattr(settings, "translation_skip_channel_ids", None))
            if self._selectable(channel_id)
        )
        self._show_channels(self.skip_channels_select, skipped[:MAX_SKIP_CHANNELS])
        ai_replies = bool(getattr(settings, "use_random_replies", False))
        self.toggle_random_replies_button.label = (
            tr(locale, "Turn off", "Вимкнути") if ai_replies else tr(locale, "Turn on", "Увімкнути")
        )
        return [
            self._heading(tr(locale, "Chat", "Чат")),
            self._text(
                "translation", tr(locale, "Chat translation", "Переклад чату"), translation_line(languages, locale)
            ),
            row(self.translation_languages_select),
            *(
                [
                    # The menu's own words are gone once it shows channels.
                    *(
                        [discord.ui.TextDisplay(tr(locale, "Chat is not translated here:", "Тут чат не перекладається:"))]
                        if skipped
                        else []
                    ),
                    row(self.skip_channels_select),
                ]
                if languages
                else []
            ),
            discord.ui.Section(
                self._text(
                    "ai", tr(locale, "AI replies", "Відповіді ШІ"), ai_replies_line(ai_replies, self._joins_the_chat, locale)
                ),
                accessory=self.toggle_random_replies_button,
            ),
            row(self.back_button),
        ]

    async def _pick_languages(self, interaction: discord.Interaction) -> None:
        """Chat is translated between the picked languages; with none picked it is off."""
        setting = setting_from_codes(self.translation_languages_select.values)
        more = tr(
            self.locale,
            "Members can still translate one message for themselves: Apps → Translate.",
            "Окреме повідомлення учасники й далі можуть перекласти для себе: Застосунки → Перекласти.",
        )
        await self._update(interaction, "translation", "" if setting else more, translation_languages=setting)

    async def _pick_skip_channels(self, interaction: discord.Interaction) -> None:
        picked = [channel.id for channel in self.skip_channels_select.values]
        await self._update(interaction, "translation", translation_skip_channel_ids=format_channel_ids(picked))

    async def _toggle_ai_replies(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        settings = await self._settings()
        await self._guild_config_service.set_use_random_replies_for_guild(
            self._guild_id, not settings.use_random_replies
        )
        self._saved("ai")
        await self._show(interaction)

    # -------------------------------------------------------------------------- general

    def _general(self, settings) -> list[discord.ui.Item]:
        locale, row = self.locale, discord.ui.ActionRow
        kingdom, role_id = self._kingdom, getattr(settings, "manager_role_id", None)
        self.kingdom_button.label = tr(locale, "Change", "Змінити") if kingdom else tr(locale, "Set", "Вказати")
        time_zone = canonical_time_zone(getattr(settings, "time_zone", None)) or DEFAULT_TIME_ZONE
        self.time_zone_select.options = self._zone_options(time_zone)
        role_exists = bool(role_id) and (self._guild is None or self._guild.get_role(role_id) is not None)
        self.manager_role_select.default_values = (
            [discord.SelectDefaultValue(id=int(role_id), type=discord.SelectDefaultValueType.role)] if role_exists else []
        )
        return [
            self._heading(tr(locale, "General", "Загальне")),
            discord.ui.Section(
                self._text(
                    "kingdom",
                    tr(locale, "Kingdom", "Королівство"),
                    str(kingdom) if kingdom else tr(locale, "Not set.", "Не вказано."),
                ),
                accessory=self.kingdom_button,
            ),
            discord.ui.Section(
                self._text(
                    "time_zone",
                    tr(locale, "Time zone", "Часовий пояс"),
                    reminders_line(time_zone, locale)
                    + (
                        ""
                        if getattr(settings, "time_zone", None)
                        else tr(locale, " Pick your own time zone.", " Оберіть свій часовий пояс.")
                    ),
                ),
                accessory=self.time_zone_button,
            ),
            row(self.time_zone_select),
            self._text(
                "role",
                tr(locale, "Manager role", "Роль менеджера"),
                tr(
                    locale,
                    f"They can use the site now. For {mention('settings')} and {mention('giftadmin')}, allow this role "
                    "in Server Settings → Integrations.",
                    f"Сайт їм уже доступний. Щоб працювали {mention('settings')} і {mention('giftadmin')}, дозвольте "
                    "цю роль у Налаштуваннях сервера → Інтеграції.",
                )
                if role_exists
                else tr(locale, "The role was deleted. Pick another one.", "Роль видалено. Оберіть іншу.")
                if role_id
                else tr(locale, "Lets your R4s manage the bot.", "Щоб ботом могли керувати ваші R4."),
            ),
            row(self.manager_role_select),
            row(self.back_button),
        ]

    def _zone_options(self, current: str) -> list[discord.SelectOption]:
        """The clocks to choose from with the time on them now, and the server's own in any case."""
        now, locale = datetime.now(UTC), self.locale
        zones = [(zone, tr(locale, cities, cities_uk)) for zone, cities, cities_uk in MENU_ZONES]
        if current not in {zone for zone, _ in zones}:
            zones.insert(0, (current, time_zone_label(current)))
        return [
            discord.SelectOption(
                label=f"{name} ({tr(locale, 'now', 'зараз')} {clock_in(zone, now)})", value=zone, default=zone == current
            )
            for zone, name in zones
        ]

    async def _ask_kingdom(self, interaction: discord.Interaction) -> None:
        await self._setup.open_kingdom_form(interaction, self._after_form, current=self._kingdom)

    async def _open_setup(self, interaction: discord.Interaction) -> None:
        await self._setup.open_form(interaction, self._after_form)

    async def _after_form(self, interaction: discord.Interaction, outcome: SettingsOutcome) -> Result:
        """The kingdom or the whole setup was saved: show it here."""
        del interaction
        key = "calendar" if self._screen == CHANNELS else "kingdom"
        posted = service_message(self.locale, outcome.calendar_message or "") if outcome.calendar_posted else ""
        self._saved(key, posted)
        if self._screen == CHANNELS:
            await self._look_for_panel()
        shown = await self.redraw()
        if self._screen == CHANNELS:
            # Not waited for: the form's receipt goes away first.
            task = asyncio.create_task(self.load_alliances())
            self._background.add(task)
            task.add_done_callback(self._background.discard)
        return Result.SHOWN if shown else Result.UNSEEN

    async def _pick_time_zone(self, interaction: discord.Interaction) -> None:
        await self._update(interaction, "time_zone", time_zone=self.time_zone_select.values[0])

    async def _ask_time_zone(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(TimeZoneForm(self, locale=self.locale))

    async def apply_time_zone(self, interaction: discord.Interaction, typed: str, *, again: bool = False) -> None:
        """Save the time zone somebody typed: a city, a tz database name or an offset."""
        if not await self.interaction_check(interaction):
            return
        time_zone = canonical_time_zone(typed)
        if time_zone is None:
            shown = discord.utils.escape_markdown(typed.strip()[:40])
            embed = problem_embed(
                tr(interaction, f"There is no time zone “{shown}”", f"Часового поясу «{shown}» немає"),
                tr(
                    interaction,
                    "Write the nearest big city in English, or the difference from UTC, for example `UTC+2`.",
                    "Напишіть найближче велике місто англійською або різницю з UTC, наприклад `UTC+2`.",
                ),
            )
            view = ReopenView(
                self.author_id, lambda: TimeZoneForm(self, typed=typed, again=True, locale=self.locale), self.locale
            )
            if again:
                await interaction.response.edit_message(embed=embed, view=view)
            else:
                await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
            view.message = await interaction.original_response()
            return
        if not again:
            await self._update(interaction, "time_zone", time_zone=time_zone)
            return
        await interaction.response.defer()
        await self._guild_config_service.update_for_guild(self._guild_id, time_zone=time_zone)
        self._saved("time_zone")
        if await self.redraw():
            await delete_receipt(interaction)
        else:
            text = tr(interaction, "Saved. ", "Збережено. ") + reminders_line(time_zone, interaction)
            await interaction.edit_original_response(content=text, embed=None, view=None)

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
            # The menu shows the picked role until it is drawn again.
            await self.redraw()
            return
        values = self.manager_role_select.values
        role = values[0] if values else None
        if role is not None and not role_is_assignable(role):
            self._warn("role", service_message(self.locale, ROLE_NOT_ASSIGNABLE))
            await interaction.response.defer()
            await self._show(interaction)
            return
        await self._update(interaction, "role", manager_role_id=role.id if role is not None else None)

    async def _update(self, interaction: discord.Interaction, key: str, more: str = "", **changes) -> None:
        await interaction.response.defer()
        await self._guild_config_service.update_for_guild(self._guild_id, **changes)
        self._saved(key, more)
        await self._show(interaction)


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
        joins_the_chat: bool = False,
    ):
        self._bot = bot
        self._guild_config_service = guild_config_service
        self._calendar_handler = calendar_handler
        # Posts the gift-code panel in the gift-code channel (``post_panel(channel)``).
        self._gift_handler = gift_handler
        self._joins_the_chat = joins_the_chat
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
            await send_denied(
                interaction,
                tr(
                    interaction,
                    "This command can only be used in a server.",
                    "Цією командою можна користуватися лише на сервері.",
                ),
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
            joins_the_chat=self._joins_the_chat,
            locale=locale_of(interaction),
        )
        await view.build()
        view.message = await interaction.edit_original_response(view=view)
