"""Shared Discord UI helpers."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from collections.abc import Iterable
from io import BytesIO

import discord

from handlers.i18n import tr
from services.card_theme import active_theme

logger = logging.getLogger(__name__)

# The bot's web site (docs/web.md). The site's own setting names it; the bot falls back to
# the address it runs at, so no setting is needed for the links below.
DEFAULT_SITE_URL = "https://kingshot.anyoneclown.com"

# Just under Discord's limit for all embeds of one message together.
MESSAGE_EMBED_CHARS = 5800


def site_url(path: str = "") -> str:
    """An address on the web site: ``site_url("/me/players")``."""
    base = (os.environ.get("WEB_PUBLIC_URL") or DEFAULT_SITE_URL).strip().rstrip("/")
    return f"{base}{path}"


def open_on_site(locale=None) -> str:
    """The one label of a link that shows the same thing on the site as the message does."""
    return tr(locale, "Open on the site", "Відкрити на сайті")


def site_button(label: str = "Open the site", path: str = "") -> discord.ui.Button:
    """A link button to the web site: Discord opens it, the bot gets no interaction."""
    return discord.ui.Button(style=discord.ButtonStyle.link, label=label, url=site_url(path))


def site_view(label: str = "Open the site", path: str = "") -> discord.ui.View:
    """A message's only button: a link to the web site."""
    view = discord.ui.View(timeout=None)
    view.add_item(site_button(label, path))
    return view


class OwnedControls:
    """Controls belong to their requester and visibly expire: the part that ``OwnedView`` and
    ``OwnedLayout`` share.

    A public panel overrides ``send_private_copy``: anyone else who presses one of its
    controls then gets their own private copy of the panel, as it is shown, instead of
    a refusal (the way the daily calendar post works).
    """

    author_id: int
    message: discord.Message | None = None
    # A public panel sets this: when it expires its controls go away and only the links stay,
    # so no grey buttons are left in the channel. A private one keeps them, disabled, which
    # tells its reader why nothing happens. For a view under a message only: the controls of a
    # layout stand between its texts, so they are disabled there in any case.
    remove_when_expired: bool = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            if not await self.send_private_copy(interaction):
                await interaction.response.send_message(
                    tr(
                        interaction,
                        "Only the person who opened this panel can use its buttons.",
                        "Кнопками цієї панелі може користуватися лише той, хто її відкрив.",
                    ),
                    ephemeral=True,
                )
            return False
        return True

    async def send_private_copy(self, interaction: discord.Interaction) -> bool:
        """Answer someone else's press with a private copy; False when the panel has none."""
        del interaction
        return False

    async def on_timeout(self) -> None:
        if self.remove_when_expired and isinstance(self, discord.ui.View):
            for item in list(self.children):
                if getattr(item, "url", None) is None:
                    self.remove_item(item)
        # In a layout the controls are inside rows and sections, not directly in the view.
        for item in self.walk_children():
            # A link to the site needs no bot to answer it, so it keeps working.
            if hasattr(item, "disabled") and getattr(item, "url", None) is None:
                item.disabled = True
        if self.message is not None:
            try:
                await edit_panel_message(self.message, view=self)
            except discord.HTTPException:
                logger.debug("Could not disable expired controls", exc_info=True)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        await send_ui_error(interaction, error)


class OwnedView(OwnedControls, discord.ui.View):
    """Buttons and menus under a message (``OwnedControls``)."""

    def __init__(self, author_id: int, timeout: float = 180.0):
        super().__init__(timeout=timeout)
        self.author_id = author_id


class OwnedLayout(OwnedControls, discord.ui.LayoutView):
    """A whole message made of components (``OwnedControls``), each control beside its text.

    ``locale`` is the Discord language of the person the message is for (``handlers.i18n``).
    """

    def __init__(self, author_id: int, timeout: float = 180.0, locale=None):
        super().__init__(timeout=timeout)
        self.author_id = author_id
        self.locale = locale


def send_nonce(*parts: object) -> int:
    """A number for ``send(nonce=…)`` that is the same for the same ``parts``.

    Discord remembers a message's nonce for a few minutes: a second send with it, after an
    answer that was lost on the way, returns the first message and posts nothing."""
    digest = hashlib.blake2b("\x1f".join(map(str, parts)).encode(), digest_size=8).digest()
    return int.from_bytes(digest)


async def edit_panel_message(message, **kwargs):
    """Edit a panel message, surviving an expired interaction token.

    Followup/original-response messages are edited through the interaction webhook,
    whose token expires after 15 minutes, while panels may stay active longer. Public
    messages are then edited through the bot token instead (ephemeral ones cannot be).
    """
    try:
        return await message.edit(**kwargs)
    except discord.HTTPException as error:
        channel = getattr(message, "channel", None)
        flags = getattr(message, "flags", None)
        if (
            getattr(error, "status", None) not in (401, 404)
            or channel is None
            or not hasattr(channel, "get_partial_message")
            or getattr(flags, "ephemeral", False)
        ):
            raise
        return await channel.get_partial_message(message.id).edit(**kwargs)


async def send_ui_error(interaction: discord.Interaction, error: Exception) -> None:
    logger.error("Panel action failed", exc_info=(type(error), error, error.__traceback__))
    send = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    await send(
        tr(
            interaction,
            "That action could not be completed. Try again or reopen the command.",
            "Не вдалося це зробити. Спробуйте ще раз або відкрийте команду знову.",
        ),
        ephemeral=True,
    )


class _ThemeColor:
    """A class attribute that is a color of the theme at the moment it is read."""

    def __init__(self, name: str):
        self._name = name

    def __get__(self, instance: object, owner: type) -> discord.Color:
        return discord.Color(getattr(active_theme(), self._name))


class EmbedColors:
    """Consistent embed colors across commands, from the active theme.

    Read them when a message is built: one kept in a constant or a default argument stays
    behind when the theme changes with the date.
    """

    SUCCESS = _ThemeColor("embed_success")
    WARNING = _ThemeColor("embed_warning")
    ERROR = _ThemeColor("embed_error")
    INFO = _ThemeColor("embed_info")
    NEUTRAL = _ThemeColor("embed_neutral")
    # Days that deserve attention, such as the start of a main event.
    HIGHLIGHT = _ThemeColor("embed_highlight")


def build_status_embed(
    *,
    title: str,
    description: str,
    color: discord.Color | None = None,
    footer: str | None = None,
) -> discord.Embed:
    """Build a compact status embed with optional footer text; blue unless ``color`` says otherwise."""
    embed = discord.Embed(
        title=title, description=description, color=EmbedColors.INFO if color is None else color
    )
    if footer:
        embed.set_footer(text=footer)
    return embed


def problem_embed(title: str, description: str) -> discord.Embed:
    """What the reader can put right: the title says what happened, the text what to do."""
    return discord.Embed(title=title, description=description, color=EmbedColors.WARNING)


def failure_embed(title: str, description: str) -> discord.Embed:
    """What the reader cannot help, because the bot or a service failed. Same shape, in red."""
    return discord.Embed(title=title, description=description, color=EmbedColors.ERROR)


def fit_messages(embeds: Iterable[discord.Embed]) -> list[list[discord.Embed]]:
    """The embeds in as few messages as Discord's size limit for one message allows, in order."""
    messages: list[list[discord.Embed]] = [[]]
    for embed in embeds:
        if messages[-1] and sum(len(item) for item in messages[-1]) + len(embed) > MESSAGE_EMBED_CHARS:
            messages.append([])
        messages[-1].append(embed)
    return messages


def status_value(ok: bool, success_text: str = "Online", failure_text: str = "Unavailable") -> str:
    """Format a boolean health state for embeds."""
    return f"✅ {success_text}" if ok else f"⚠️ {failure_text}"


async def render_card(render, *args, **kwargs) -> bytes | None:
    """Draw a picture card off the event loop; None when it cannot be drawn.

    A card is decoration over information the embed can also show as text, so a
    failure here must never fail the command.
    """
    try:
        return await asyncio.to_thread(render, *args, **kwargs)
    except Exception:
        logger.warning("Could not draw a card with %s", getattr(render, "__name__", render), exc_info=True)
        return None


def card_file(png: bytes, filename: str, description: str | None = None) -> discord.File:
    """A fresh attachment for ``png``: a File can be sent only once.

    ``description`` is what a screen reader says instead of the picture.
    """
    return discord.File(BytesIO(png), filename=filename, description=description)


def card_files(png: bytes | None, filename: str, description: str | None = None) -> list[discord.File]:
    return [card_file(png, filename, description)] if png else []
