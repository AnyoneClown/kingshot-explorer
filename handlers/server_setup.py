"""Setting a server up: the welcome, its one form, and the kingdom asked for where it is missing.

A new server needs a kingdom, a channel and, if it likes, chat languages. The **Set up** form
asks for all of them; the welcome opens it, and so does ``/settings`` while there is no kingdom.
A command that needs a kingdom asks a manager for the kingdom alone
(``handlers.kingdom_default``). Everything is checked and saved by the same rules as in
``/settings`` and on the site (``services.server_settings``).

A form is answered with a private receipt: saving asks kingshot.net about the kingdom and
posts in the channel, which takes longer than Discord waits for an answer. The receipt goes
away when the result is visible, and becomes the explanation when there is something to say.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any

import discord

from handlers.gift_channel import Panel, move_panel
from handlers.gift_panel import PANEL_ADD_ID, panel_buttons
from handlers.i18n import locale_of, tr
from handlers.permissions import interaction_guild_id, send_denied
from handlers.settings_texts import allowed, language_name, outcome_notes, problem_text, works_line
from handlers.setup_prompts import missing_permissions
from handlers.ui import EmbedColors, OwnedView, failure_embed, problem_embed, send_ui_error
from services.server_settings import (
    TEXT_CHANNEL_KINDS,
    SettingsOutcome,
    apply_settings_change,
    is_set_up,
    parse_kingdom,
    plan_settings_change,
    server_facts,
)
from services.translation_languages import (
    MAX_SERVER_LANGUAGES,
    SERVER_LANGUAGES,
    languages_from_setting,
    post_locale,
)

logger = logging.getLogger(__name__)

SETUP_ID = "setup:open"
# Reading the settings before a form may not eat up the 3 seconds Discord gives.
SETTINGS_SECONDS = 1.5

WELCOME = (
    "The bot redeems gift codes for you, posts the kingdom's events and translates the chat. "
    "It needs your kingdom and a channel to start."
)
WELCOME_UK = (
    "Бот активує за вас подарункові коди, публікує події королівства й перекладає чат. "
    "Для початку йому потрібні королівство і канал."
)


class Result(Enum):
    """What became of a saved form, and so of its private receipt."""

    # The message the form was opened from shows it: the receipt can go.
    SHOWN = auto()
    # Nothing shows it, so the receipt says it.
    UNSEEN = auto()
    # A command ran with the new kingdom and answered in place of the receipt.
    ANSWERED = auto()


# Shows what was saved where the form was opened.
Done = Callable[[discord.Interaction, SettingsOutcome], Awaitable[Result]]


@dataclass(frozen=True)
class Draft:
    """What a manager typed and picked, so that a form can be opened again as it was."""

    kingdom: str = ""
    channel_id: int | None = None
    languages: tuple[str, ...] = ()
    # Only the kingdom is asked for, and this is saved with it.
    kingdom_only: bool = False
    also: dict[str, Any] = field(default_factory=dict)


class SetupForm(discord.ui.Modal, title="Set up"):
    """The kingdom; for the whole setup one channel and the chat languages too."""

    def __init__(self, setup: ServerSetup, draft: Draft, done: Done, *, guild=None, locale=None, receipt=None):
        super().__init__(
            timeout=600,
            title=tr(locale, "Server kingdom", "Королівство сервера")
            if draft.kingdom_only
            else tr(locale, "Set up", "Налаштувати бота"),
        )
        self._setup = setup
        self._draft = draft
        self._done = done
        # The interaction whose private message said what was wrong: it goes away on the next try.
        self._receipt = receipt
        self.kingdom = discord.ui.TextInput(
            placeholder=tr(locale, "For example 795", "Наприклад, 795"),
            default=draft.kingdom or None,
            min_length=1,
            max_length=5,
        )
        self.add_item(discord.ui.Label(text=tr(locale, "Kingdom number", "Номер королівства"), component=self.kingdom))
        self.channel: discord.ui.ChannelSelect | None = None
        self.languages: discord.ui.Select | None = None
        if draft.kingdom_only:
            return
        channel = guild.get_channel(draft.channel_id) if guild is not None and draft.channel_id else None
        self.channel = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            placeholder=tr(locale, "Pick a channel", "Оберіть канал"),
            required=True,
            # A channel the menu cannot show would make Discord refuse the form.
            default_values=[
                discord.SelectDefaultValue(id=channel.id, type=discord.SelectDefaultValueType.channel)
            ]
            if getattr(getattr(channel, "type", None), "name", None) in TEXT_CHANNEL_KINDS
            else [],
        )
        self.add_item(
            discord.ui.Label(
                text=tr(locale, "Channel for codes and events", "Канал для кодів і подій"), component=self.channel
            )
        )
        self.languages = discord.ui.Select(
            placeholder=tr(locale, "Chat is not translated", "Чат не перекладається"),
            required=False,
            min_values=0,
            max_values=MAX_SERVER_LANGUAGES,
            options=language_options(draft.languages, locale),
        )
        self.add_item(
            discord.ui.Label(
                text=tr(locale, "Chat languages (optional)", "Мови чату (необов'язково)"),
                description=tr(
                    locale,
                    f"Up to {MAX_SERVER_LANGUAGES}. The bot translates the chat between them.",
                    f"До {MAX_SERVER_LANGUAGES}. Бот перекладатиме чат між ними.",
                ),
                component=self.languages,
            )
        )

    def draft(self) -> Draft:
        """The form as it was sent."""
        channel = self.channel.values[0].id if self.channel is not None and self.channel.values else None
        return Draft(
            kingdom=str(self.kingdom.value).strip(),
            channel_id=channel,
            languages=tuple(self.languages.values) if self.languages is not None else (),
            kingdom_only=self._draft.kingdom_only,
            also=self._draft.also,
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self._setup.save(interaction, self.draft(), self._done, receipt=self._receipt)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await send_ui_error(interaction, error)


def language_options(chosen, locale=None) -> list[discord.SelectOption]:
    """The chat languages for a menu, with ``chosen`` codes picked."""
    return [
        discord.SelectOption(
            label=language_name(language, locale),
            value=language.code,
            description=language.native,
            emoji=language.flag,
            default=language.code in chosen,
        )
        for language in SERVER_LANGUAGES
    ]


class ReopenView(OwnedView):
    """Under an answer that says what was wrong with a form: opens it again, filled in."""

    def __init__(self, author_id: int, form: Callable[[], discord.ui.Modal], locale=None):
        super().__init__(author_id, timeout=600)
        self._form = form
        self.reopen_button.label = tr(locale, "Open the form again", "Відкрити форму ще раз")

    @discord.ui.button(label="Open the form again", style=discord.ButtonStyle.primary)
    async def reopen_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(self._form())


class SetKingdomView(OwnedView):
    """Under "This server has no kingdom yet": a manager sets it without leaving the command."""

    def __init__(self, setup: ServerSetup, author_id: int, done: Done, locale=None):
        super().__init__(author_id, timeout=600)
        self._setup = setup
        self._done = done
        self.set_button.label = tr(locale, "Set the kingdom", "Вказати королівство")

    @discord.ui.button(label="Set the kingdom", style=discord.ButtonStyle.primary)
    async def set_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._setup.open_kingdom_form(interaction, self._done)


class WelcomeView(discord.ui.View):
    """Under the welcome: **Set up** until the server is, and **Add my ID**.

    Persistent: one of these is registered at startup, so **Set up** answers for a welcome
    from before a restart. **Add my ID** belongs to the gift-code panel, which answers it.
    """

    def __init__(self, setup: ServerSetup, *, set_up: bool = False, locale=None):
        super().__init__(timeout=None)
        self._setup = setup
        self.setup_button.label = tr(locale, "Set up", "Налаштувати")
        if set_up:
            self.remove_item(self.setup_button)
        for button in panel_buttons(locale, (PANEL_ADD_ID,)):
            if not set_up:
                # One colored button per message, and that is the setup.
                button.style = discord.ButtonStyle.secondary
            self.add_item(button)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        await send_ui_error(interaction, error)

    @discord.ui.button(label="Set up", style=discord.ButtonStyle.primary, custom_id=SETUP_ID)
    async def setup_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._setup.press_welcome(interaction)


class ServerSetup:
    """Opens the forms, saves them and shows what came of it."""

    def __init__(self, *, access_policy, guild_configuration_service, calendar_handler=None, gift_handler=None):
        self._access = access_policy
        self._service = guild_configuration_service
        self._calendar = calendar_handler
        self._gift = gift_handler
        self._registered = False

    def register_persistent_views(self, bot) -> None:
        """Make **Set up** under welcomes posted earlier work again (call once, on ready)."""
        if not self._registered:
            bot.add_view(WelcomeView(self))
            self._registered = True

    # ------------------------------------------------------------------- the welcome

    async def send_welcome(self, guild: Any) -> None:
        """Greet a server that just added the bot, where the bot may write.

        A server the bot has been in before keeps its settings: it is told what is on
        instead of being asked to set up again.
        """
        channel = self._welcome_channel(guild)
        if channel is None:
            logger.info("No channel for the welcome in guild %s", guild.id)
            return
        try:
            settings = await self._service.get_or_create_for_guild(guild.id)
        except Exception:
            logger.warning("Could not read the settings of guild %s for its welcome", guild.id, exc_info=True)
            settings = None
        text, view = self._welcome(guild, settings)
        try:
            await channel.send(text, view=view, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            logger.warning("Could not post the welcome in guild %s", guild.id, exc_info=True)

    @staticmethod
    def _works(guild: Any, settings: Any) -> bool:
        """Whether the server is set up and a channel of that setup still exists."""
        return is_set_up(settings) and any(
            channel_id and guild.get_channel(channel_id) is not None
            for channel_id in (settings.gift_code_channel_id, settings.calendar_channel_id)
        )

    def _welcome(self, guild: Any, settings: Any) -> tuple[str, WelcomeView]:
        locale = post_locale(settings)
        if self._works(guild, settings):
            return works_line(settings, locale), WelcomeView(self, set_up=True, locale=locale)
        return tr(locale, WELCOME, WELCOME_UK), WelcomeView(self, locale=locale)

    @staticmethod
    def _welcome_channel(guild: Any):
        me = guild.me
        for channel in (guild.system_channel, *guild.text_channels):
            if channel is None or me is None:
                continue
            permissions = channel.permissions_for(me)
            # The welcome is plain text, so it needs no Embed Links.
            if permissions.view_channel and permissions.send_messages:
                return channel
        return None

    async def press_welcome(self, interaction: discord.Interaction) -> None:
        """**Set up** under the welcome: for managers, and only while there is something to set up."""
        if not await self._may_manage(interaction):
            return
        settings = await self._read_settings(interaction)
        if settings is None:
            return
        if self._works(interaction.guild, settings):
            # Done in /settings or on the site since: the welcome only did not know it.
            text, view = self._welcome(interaction.guild, settings)
            await interaction.response.edit_message(content=text, view=view)
            return
        await self._send_form(interaction, settings, self._show_in(interaction.message))

    def _show_in(self, welcome: discord.Message) -> Done:
        async def done(interaction: discord.Interaction, outcome: SettingsOutcome) -> Result:
            text, view = self._welcome(interaction.guild, outcome.settings)
            try:
                await welcome.edit(content=text, view=view, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                logger.info("Could not update the welcome in guild %s", interaction.guild_id, exc_info=True)
                return Result.UNSEEN
            return Result.SHOWN

        return done

    # --------------------------------------------------------------------- the forms

    async def open_form(self, interaction: discord.Interaction, done: Done) -> None:
        """The whole setup; ``done`` shows its result. The caller checked who asks."""
        settings = await self._read_settings(interaction)
        if settings is not None:
            await self._send_form(interaction, settings, done)

    async def _send_form(self, interaction: discord.Interaction, settings: Any, done: Done) -> None:
        kingdom = getattr(settings, "kingdom_id", None)
        draft = Draft(
            kingdom=str(kingdom) if kingdom else "",
            channel_id=_setup_channel(settings),
            languages=tuple(
                language.code for language in languages_from_setting(getattr(settings, "translation_languages", None))
            ),
        )
        await interaction.response.send_modal(self._form(interaction, draft, done))

    async def open_kingdom_form(
        self, interaction: discord.Interaction, done: Done, *, current: int | None = None, also: dict[str, Any] | None = None
    ) -> None:
        """Only the kingdom, with ``also`` saved together with it."""
        draft = Draft(kingdom=str(current) if current else "", kingdom_only=True, also=also or {})
        await interaction.response.send_modal(self._form(interaction, draft, done))

    def _form(self, interaction: discord.Interaction, draft: Draft, done: Done, receipt=None) -> SetupForm:
        return SetupForm(self, draft, done, guild=interaction.guild, locale=locale_of(interaction), receipt=receipt)

    async def may_set_kingdom(self, interaction: discord.Interaction) -> bool:
        """Whether whoever ran a command may set the kingdom it lacks. Says nothing."""
        return interaction_guild_id(interaction) is not None and await self._access.can_manage(interaction)

    async def _may_manage(self, interaction: discord.Interaction) -> bool:
        if self._access.is_banned(interaction.user.id):
            await send_denied(
                interaction, tr(interaction, "You can't use this bot.", "Ви не можете користуватися цим ботом.")
            )
            return False
        return await self._access.require_manager(interaction, "set up the bot", "налаштувати бота")

    async def _read_settings(self, interaction: discord.Interaction):
        """The server's settings, or None after saying that they could not be read."""
        try:
            async with asyncio.timeout(SETTINGS_SECONDS):
                return await self._service.get_or_create_for_guild(interaction_guild_id(interaction))
        except Exception:
            logger.warning("Could not read the settings of guild %s", interaction_guild_id(interaction), exc_info=True)
        await interaction.response.send_message(
            embed=failure_embed(
                tr(interaction, "The settings could not be loaded", "Не вдалося завантажити налаштування"),
                tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
            ),
            ephemeral=True,
        )
        return None

    async def save(self, interaction: discord.Interaction, draft: Draft, done: Done, *, receipt=None) -> None:
        """Check and save a sent form, post what belongs in the channel and show the result."""
        if not await self._may_manage(interaction):
            return
        await interaction.response.defer(thinking=True, ephemeral=True)
        if receipt is not None:
            await delete_receipt(receipt)
        guild = interaction.guild
        channel = guild.get_channel(draft.channel_id) if draft.channel_id else None
        if missing := missing_permissions(channel, locale=interaction):
            embed = problem_embed(
                tr(interaction, "I can't post in that channel", "Не можу писати в цьому каналі"),
                tr(
                    interaction,
                    f"Allow me {allowed(missing, interaction)} in {channel.mention}, or pick another channel.",
                    f"Дозвольте мені {allowed(missing, interaction)} у {channel.mention} або оберіть інший канал.",
                ),
            )
            await self._refuse(interaction, draft, done, embed)
            return

        async def follow(channel_id: int | None) -> tuple[bool, bool]:
            placed = await move_panel(guild, self._service, self._gift, channel_id)
            return placed is not Panel.FAILED, placed is not Panel.UNPINNED

        try:
            current = await self._service.get_or_create_for_guild(guild.id)
            plan = plan_settings_change(
                self._requested(draft, current),
                current=current,
                facts=server_facts(guild, may_change_manager_role=False),
            )
            outcome = await apply_settings_change(
                guild.id, plan, service=self._service, calendar=self._calendar, move_panel=follow
            )
        except Exception:
            logger.exception("Could not save the setup of guild %s", guild.id)
            embed = failure_embed(
                tr(interaction, "The settings could not be saved", "Не вдалося зберегти налаштування"),
                tr(interaction, "Try again in a minute.", "Спробуйте ще раз за хвилину."),
            )
            await self._refuse(interaction, draft, done, embed)
            return
        if not outcome.saved:
            embed = problem_embed(
                *problem_text(outcome.problems[0], interaction, kingdom=parse_kingdom(draft.kingdom))
            )
            await self._refuse(interaction, draft, done, embed)
            return
        logger.info("User %s set up guild %s: %s", interaction.user.id, guild.id, ", ".join(outcome.changed))
        result = await done(interaction, outcome)
        notes = outcome_notes(outcome, interaction)
        if notes:
            embed = problem_embed(
                tr(interaction, "Saved, but take a look", "Збережено, але зверніть увагу"), "\n".join(notes)
            )
            if result is Result.ANSWERED:
                await interaction.followup.send(embed=embed, ephemeral=True)
            else:
                await interaction.edit_original_response(embed=embed)
        elif result is Result.SHOWN:
            await delete_receipt(interaction)
        elif result is Result.UNSEEN:
            await interaction.edit_original_response(
                content=tr(interaction, "Saved. ", "Збережено. ") + works_line(outcome.settings, interaction)
            )

    @staticmethod
    def _requested(draft: Draft, current: Any) -> dict[str, Any]:
        """The settings the form asks for, by the names of ``SETTING_NAMES``.

        The channel is for codes and events both. One that was already set and stayed in the
        form is not a new choice: it only fills in the other setting where that is empty.
        """
        requested = {"kingdom": draft.kingdom, **draft.also}
        if draft.kingdom_only:
            return requested
        requested["translation_languages"] = list(draft.languages)
        names = ("gift_code_channel_id", "calendar_channel_id")
        kept = draft.channel_id == _setup_channel(current)
        for name in names:
            if not (kept and getattr(current, name, None)):
                requested[name] = draft.channel_id
        return requested

    async def _refuse(
        self, interaction: discord.Interaction, draft: Draft, done: Done, embed: discord.Embed
    ) -> None:
        """Say what was wrong, with a button that opens the form again as it was filled in."""
        view = ReopenView(
            interaction.user.id,
            lambda: self._form(interaction, draft, done, receipt=interaction),
            locale_of(interaction),
        )
        view.message = await interaction.edit_original_response(embed=embed, view=view)


def _setup_channel(settings: Any) -> int | None:
    """The channel the form starts with where one is set already."""
    return getattr(settings, "gift_code_channel_id", None) or getattr(settings, "calendar_channel_id", None)


async def delete_receipt(interaction: discord.Interaction) -> None:
    """Remove an interaction's private answer; one that is gone already is fine."""
    try:
        await interaction.delete_original_response()
    except discord.HTTPException:
        logger.debug("Could not remove a private message", exc_info=True)


# ------------------------------------------------------- a command without a kingdom


class _AnsweredResponse:
    """The ``response`` of an interaction that has its private receipt already.

    Running a command starts with ``defer(thinking=True, ephemeral=True)``: here that was
    done when the form came in, and Discord takes only one.
    """

    def __init__(self, interaction: discord.Interaction):
        self._interaction = interaction
        self._deferred = False

    def is_done(self) -> bool:
        return self._deferred

    async def defer(self, **_: Any) -> None:
        self._deferred = True

    async def send_message(self, content: str | None = None, *, ephemeral: bool = False, **kwargs: Any) -> None:
        del ephemeral
        self._deferred = True
        await self._interaction.edit_original_response(content=content, **kwargs)


class AnsweredInteraction:
    """The interaction of a sent form for the command that runs again after it: everything as
    in the real one, and ``response.defer`` may be called once more."""

    def __init__(self, interaction: discord.Interaction):
        self._interaction = interaction
        self.response = _AnsweredResponse(interaction)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._interaction, name)


async def ask_for_kingdom(
    setup: ServerSetup,
    interaction: discord.Interaction,
    rerun: Callable[[Any, int], Awaitable[None]] | None,
) -> None:
    """Tell a manager that the server has no kingdom, with a button to set it.

    ``interaction`` is the command's, answered with a private receipt. With the kingdom set,
    ``rerun`` runs the command for it.
    """

    async def done(submitted: discord.Interaction, outcome: SettingsOutcome) -> Result:
        await delete_receipt(interaction)
        if rerun is None:
            return Result.UNSEEN
        await rerun(AnsweredInteraction(submitted), outcome.settings.kingdom_id)
        return Result.ANSWERED

    view = SetKingdomView(setup, interaction.user.id, done, locale_of(interaction))
    view.message = await interaction.edit_original_response(
        embed=discord.Embed(
            description=tr(interaction, "This server has no kingdom yet.", "Королівство сервера ще не вказано."),
            color=EmbedColors.WARNING,
        ),
        view=view,
    )
