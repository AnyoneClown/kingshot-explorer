"""The gift-code panel: buttons members can use without knowing any command.

A manager posts it permanently in the server's gift-code channel (**Post the gift-code
panel** in ``/settings``), and ``/gift`` opens the same panel privately for whoever runs it.

The view is persistent (no timeout, fixed ``custom_id`` values), so the buttons of a
panel posted weeks ago keep working after restarts once ``bot.add_view`` has
registered it.

The posted panel is read by everyone, so it is in the server's language
(``services.translation_languages.post_locale``). The copy ``/gift`` opens is for one person
and follows their Discord language, and so do the forms its buttons open (``handlers.i18n``).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

import discord

from handlers.i18n import plural, plural_uk, tr
from handlers.ui import EmbedColors, send_ui_error

logger = logging.getLogger(__name__)

PANEL_ADD_ID = "giftpanel:add"
PANEL_MINE_ID = "giftpanel:mine"
PANEL_CODES_ID = "giftpanel:codes"
PANEL_SUBMIT_ID = "giftpanel:submit"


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


class AddPlayerModal(discord.ui.Modal, title="Add my Governor ID"):
    def __init__(self, handler, after=None, locale=None):
        super().__init__(timeout=300, title=tr(locale, "Add my Governor ID", "Додати свій ID правителя"))
        self._handler = handler
        # Awaited after the IDs were handled, so the panel that opened the form can redraw.
        self._after = after
        self.player_ids = discord.ui.TextInput(
            placeholder=tr(
                locale,
                "For example 123456789 (also called player ID). Several: separate with commas.",
                "Наприклад, 123456789 (його ще називають ID гравця). Кілька ID розділіть комами.",
            ),
            min_length=1,
            max_length=600,
        )
        self.add_item(discord.ui.Label(text=tr(locale, "Governor ID", "ID правителя"), component=self.player_ids))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        # Opened from "My accounts", the form redraws that message: no need to offer it again.
        await self._handler._handle_add_player_slash(
            interaction, str(self.player_ids.value), offer_accounts=self._after is None
        )
        if self._after is not None:
            await self._after()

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
    the panel is for, so it alone has a color. ``locale`` labels the buttons of the private
    copy ``/gift`` opens; the routing by ``custom_id`` does not depend on the labels or
    rows, so panels posted with an older layout keep working.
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

    @discord.ui.button(label="My accounts", style=discord.ButtonStyle.secondary, custom_id=PANEL_MINE_ID, row=0)
    async def mine_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._handler._handle_my_accounts(interaction)

    @discord.ui.button(label="Active codes", style=discord.ButtonStyle.secondary, custom_id=PANEL_CODES_ID, row=1)
    async def codes_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._handler._handle_active_codes(interaction)

    @discord.ui.button(label="Submit a code", style=discord.ButtonStyle.secondary, custom_id=PANEL_SUBMIT_ID, row=1)
    async def submit_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SubmitCodeModal(self._handler, locale=interaction))
