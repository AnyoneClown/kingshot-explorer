"""The gift-code panel: buttons members can use without knowing any command.

A manager posts it permanently in the server's gift-code channel (**Post the gift-code
panel** in ``/settings``), and ``/gift`` opens the same panel privately for whoever has no account yet.

The view is persistent (no timeout, fixed ``custom_id`` values), so the buttons of a
panel posted weeks ago keep working after restarts once ``bot.add_view`` has
registered it.

The posted panel is read by everyone, so it is in the server's language
(``services.translation_languages.post_locale``). The copy ``/gift`` opens is for one person
and follows their Discord language, and so do the forms its buttons open (``handlers.i18n``).

A panel posted by an older bot becomes today's when somebody presses one of its buttons
(``refresh_panel``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from typing import Any

import discord

from handlers.i18n import plural, plural_uk, tr
from handlers.ui import EmbedColors, send_ui_error
from services.translation_languages import post_locale

logger = logging.getLogger(__name__)

PANEL_ADD_ID = "giftpanel:add"
PANEL_MINE_ID = "giftpanel:mine"
PANEL_CODES_ID = "giftpanel:codes"
PANEL_SUBMIT_ID = "giftpanel:submit"
# What a panel is called in both languages; until 2026-12-23 a present stood before it.
PANEL_TITLES = frozenset({"Gift codes", "Подарункові коди", "🎁 Gift codes", "🎁 Подарункові коди"})
# Discord's limit is 4000; an ID has nine digits, so this is about fifty of them.
MAX_TYPED_IDS = 600


def build_panel_embed(max_self_registered: int, locale=None) -> discord.Embed:
    """The panel's text; ``locale`` (an interaction or a locale) is the reader's language.

    It says what the bot does for the reader and nothing about the buttons: their labels do.
    """
    text = tr(
        locale,
        "Add your Governor ID and the bot redeems every new code for you. "
        "The rewards come to your in-game mail.",
        "Додайте свій ID правителя, і бот сам активує для вас кожен новий код. "
        "Нагороди прийдуть на ігрову пошту.",
    )
    if max_self_registered > 0:
        text += tr(
            locale,
            f" You can add up to {plural(max_self_registered, 'account')}.",
            f" Можна додати до {plural_uk(max_self_registered, 'акаунта', 'акаунтів', 'акаунтів')}.",
        )
    embed = discord.Embed(
        title=tr(locale, "Gift codes", "Подарункові коди"), description=text, color=EmbedColors.SUCCESS
    )
    embed.set_footer(
        text=tr(
            locale,
            "To find the ID, tap your avatar in the game: it is under your name.",
            "Де взяти ID: торкніться свого аватара в грі, він під вашим ім'ям.",
        )
    )
    return embed


class _PanelButton(discord.ui.Button):
    """A panel button under another message.

    discord.py keeps the controls of a message this process sent and asks them first when one
    is pressed. This one has nothing to answer, so it is not kept: the registered panel does.
    """

    def is_dispatchable(self) -> bool:
        return False


def panel_buttons(locale=None, ids: Iterable[str] = (PANEL_ADD_ID, PANEL_MINE_ID)) -> list[discord.ui.Button]:
    """The panel's own buttons for another message (a new code's post, the welcome).

    They carry the panel's ``custom_id``, so the registered ``GiftPanelView`` answers them,
    after a restart too; whoever adds them needs no callback, and the worker, which gets no
    interactions, can post them.
    """
    labels = {
        PANEL_ADD_ID: tr(locale, "Add my ID", "Додати свій ID"),
        PANEL_MINE_ID: tr(locale, "My accounts", "Мої акаунти"),
        PANEL_CODES_ID: tr(locale, "Active codes", "Активні коди"),
        PANEL_SUBMIT_ID: tr(locale, "Submit a code", "Надіслати код"),
    }
    return [
        _PanelButton(
            label=labels[custom_id],
            style=discord.ButtonStyle.primary if custom_id == PANEL_ADD_ID else discord.ButtonStyle.secondary,
            custom_id=custom_id,
        )
        for custom_id in ids
    ]


async def pin_panel(message: Any) -> bool:
    """Pin the panel where the bot may; False when it stays unpinned."""
    channel = getattr(message, "channel", None)
    me = getattr(getattr(channel, "guild", None), "me", None)
    try:
        if me is None or not channel.permissions_for(me).pin_messages:
            return False
        await message.pin()
    except (discord.HTTPException, AttributeError):
        logger.info("Could not pin the gift-code panel", exc_info=True)
        return False
    return True


async def remove_panel(guild: Any, settings: Any) -> None:
    """Delete the panel the server's settings remember, if it is still there. Never raises."""
    channel_id = getattr(settings, "gift_panel_channel_id", None)
    message_id = getattr(settings, "gift_panel_message_id", None)
    channel = guild.get_channel(channel_id) if channel_id and message_id else None
    if channel is None:
        return
    try:
        await channel.get_partial_message(message_id).delete()
    except discord.HTTPException:
        logger.debug("Could not delete the previous gift-code panel", exc_info=True)


def is_posted_panel(message: Any) -> bool:
    """Whether ``message`` is a panel in a channel, of today or of an older bot.

    A new code's post and the welcome carry the panel's buttons as well, but not its title,
    and the copy ``/gift`` opens is private.
    """
    embeds = getattr(message, "embeds", None)
    if not embeds or getattr(getattr(message, "flags", None), "ephemeral", False):
        return False
    return embeds[0].title in PANEL_TITLES


def _panel_shown(message: Any) -> tuple:
    """The text and the buttons of a posted panel, to compare with ``_panel_wanted``."""
    rows = [
        [
            (getattr(button, "custom_id", None), button.label, button.style.value, button.emoji is not None)
            for button in getattr(row, "children", ())
        ]
        for row in message.components
    ]
    return _panel_text(message.embeds[0]), rows


def _panel_wanted(embed: discord.Embed, view: discord.ui.View) -> tuple:
    rows = [
        [
            (button.get("custom_id"), button.get("label"), button["style"], "emoji" in button)
            for button in row["components"]
        ]
        for row in view.to_components()
    ]
    return _panel_text(embed), rows


def _panel_text(embed: discord.Embed) -> tuple:
    return embed.title, embed.description, embed.footer.text, [(field.name, field.value) for field in embed.fields]


# The panels being brought up to date, by message ID: the event loop itself does not keep a task alive.
_refreshing: dict[int, asyncio.Task] = {}


def refresh_panel(handler, interaction: discord.Interaction) -> None:
    """Give the posted panel whose button was pressed today's text and buttons, if it has older ones.

    Called once the press is answered, and it runs on its own: the answer neither waits for
    it nor fails with it.
    """
    message, guild_id = getattr(interaction, "message", None), getattr(interaction, "guild_id", None)
    if guild_id is None or not is_posted_panel(message) or message.id in _refreshing:
        return
    author_id = getattr(message.author, "id", None)
    if author_id != getattr(getattr(interaction.client, "user", None), "id", None):
        return
    task = asyncio.create_task(_bring_up_to_date(handler, guild_id, message), name=f"gift-panel-{message.id}")
    _refreshing[message.id] = task
    task.add_done_callback(lambda _: _refreshing.pop(message.id, None))


async def _bring_up_to_date(handler, guild_id: int, message: Any) -> None:
    service = handler._guild_configuration_service
    try:
        settings = await service.get_or_create_for_guild(guild_id)
        locale = post_locale(settings)
        embed, view = build_panel_embed(handler._max_self_registered, locale), GiftPanelView(handler, locale=locale)
        if _panel_shown(message) != _panel_wanted(embed, view):
            await message.edit(embed=embed, view=view)
            logger.info("Brought the gift-code panel %s of guild %s up to date", message.id, guild_id)
        if getattr(settings, "gift_panel_message_id", None) is None:
            # Posted before the bot kept its place: the next panel can now replace it.
            await service.update_for_guild(
                guild_id, gift_panel_channel_id=message.channel.id, gift_panel_message_id=message.id
            )
    except Exception:
        logger.warning("Could not bring the gift-code panel of guild %s up to date", guild_id, exc_info=True)


class AddPlayerModal(discord.ui.Modal, title="Add my Governor ID"):
    """The form for Governor IDs. ``typed`` is what a refused form had in it ("Try again")."""

    def __init__(self, handler, after=None, locale=None, typed: str = ""):
        super().__init__(timeout=300, title=tr(locale, "Add my Governor ID", "Додати свій ID правителя"))
        self._handler = handler
        # Awaited by the handler once the reply is sent, so the panel that opened the form can redraw.
        self._after = after
        if len(typed) > MAX_TYPED_IDS:
            # Whole IDs only: a part of one is somebody else's ID.
            typed = typed[:MAX_TYPED_IDS + 1].rpartition(",")[0]
        self.player_ids = discord.ui.TextInput(
            placeholder=tr(locale, "123456789, or several with commas", "123456789 або кілька через кому"),
            default=typed or None,
            min_length=1,
            max_length=MAX_TYPED_IDS,
        )
        self.add_item(
            discord.ui.Label(
                text=tr(locale, "Governor ID", "ID правителя"),
                description=tr(
                    locale,
                    "In the game, tap your avatar: the ID is under your name.",
                    "У грі торкніться свого аватара: ID під вашим ім'ям.",
                ),
                component=self.player_ids,
            )
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self._handler._handle_add_player_slash(interaction, str(self.player_ids.value), after=self._after)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await send_ui_error(interaction, error)


class SubmitCodeModal(discord.ui.Modal, title="Submit a gift code"):
    def __init__(self, handler, locale=None):
        super().__init__(timeout=300, title=tr(locale, "Submit a gift code", "Надіслати подарунковий код"))
        self._handler = handler
        self.code = discord.ui.TextInput(
            placeholder=tr(
                locale,
                "Exactly as published, for example KINGSHOT2026",
                "Точно як опубліковано, наприклад KINGSHOT2026",
            ),
            min_length=1,
            max_length=64,
        )
        self.add_item(discord.ui.Label(text=tr(locale, "Gift code", "Подарунковий код"), component=self.code))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self._handler._handle_enter_code(interaction, str(self.code.value))

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await send_ui_error(interaction, error)


class GiftPanelView(discord.ui.View):
    """Buttons under the panel message; everyone may press them.

    Two rows of two, because a phone fits no more than two in a line. Adding an ID is what
    the panel is for, so it alone has a color. ``locale`` labels the buttons; the routing by
    ``custom_id`` does not depend on the labels or rows, so panels posted with an older layout
    keep working, and so do the panel's buttons under other messages (``panel_buttons``).
    """

    def __init__(self, handler, locale=None):
        super().__init__(timeout=None)
        self._handler = handler
        self.add_button.label = tr(locale, "Add my ID", "Додати свій ID")
        self.mine_button.label = tr(locale, "My accounts", "Мої акаунти")
        self.codes_button.label = tr(locale, "Active codes", "Активні коди")
        self.submit_button.label = tr(locale, "Submit a code", "Надіслати код")

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return not await self._handler._reject_banned(interaction)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        await send_ui_error(interaction, error)

    @discord.ui.button(label="Add my ID", style=discord.ButtonStyle.primary, custom_id=PANEL_ADD_ID, row=0)
    async def add_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(AddPlayerModal(self._handler, locale=interaction))
        refresh_panel(self._handler, interaction)

    @discord.ui.button(label="My accounts", style=discord.ButtonStyle.secondary, custom_id=PANEL_MINE_ID, row=0)
    async def mine_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._handler._handle_my_accounts(interaction)
        refresh_panel(self._handler, interaction)

    @discord.ui.button(label="Active codes", style=discord.ButtonStyle.secondary, custom_id=PANEL_CODES_ID, row=1)
    async def codes_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._handler._handle_active_codes(interaction)
        refresh_panel(self._handler, interaction)

    @discord.ui.button(label="Submit a code", style=discord.ButtonStyle.secondary, custom_id=PANEL_SUBMIT_ID, row=1)
    async def submit_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SubmitCodeModal(self._handler, locale=interaction))
        refresh_panel(self._handler, interaction)
