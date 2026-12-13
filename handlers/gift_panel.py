"""The gift-code panel: buttons members can use without knowing any command.

A manager posts it permanently in the server's gift-code channel (**Post the gift-code
panel** in ``/settings``), and ``/gift`` opens the same panel privately for whoever runs it.

The view is persistent (no timeout, fixed ``custom_id`` values), so the buttons of a
panel posted weeks ago keep working after restarts once ``bot.add_view`` has
registered it.

The posted panel is read by everyone, so it stays English. The copy ``/gift`` opens is
for one person and follows their Discord language, and so do the forms its buttons open
(``handlers.i18n``).
"""

from __future__ import annotations

import discord

from handlers.i18n import tr
from handlers.ui import EmbedColors, send_ui_error, site_button

PANEL_ADD_ID = "giftpanel:add"
PANEL_MINE_ID = "giftpanel:mine"
PANEL_CODES_ID = "giftpanel:codes"
PANEL_SUBMIT_ID = "giftpanel:submit"


def build_panel_embed(max_self_registered: int, locale=None) -> discord.Embed:
    """The panel's text; ``locale`` (an interaction or a locale) is the reader's language."""
    limit = max_self_registered > 0
    lines = [
        tr(
            locale,
            "New gift codes are redeemed automatically for every account on the list. "
            "Rewards arrive in your in-game mail.",
            "Нові подарункові коди активуються самі для кожного акаунта зі списку. "
            "Нагороди приходять на ігрову пошту.",
        ),
        "",
        tr(
            locale,
            "**Add my ID** — put your Governor ID on the list"
            + (f" (up to {max_self_registered} accounts)." if limit else ".")
            + " The codes active right now are redeemed for it too.",
            "**Додати свій ID** — внести ваш ID правителя до списку"
            + (f" (до {max_self_registered} акаунтів)." if limit else ".")
            + " Для нього одразу активуються й коди, чинні зараз.",
        ),
        tr(
            locale,
            "**My accounts** — see whether the latest codes reached your accounts; switch codes off or on, "
            "or remove an account.",
            "**Мої акаунти** — чи дійшли останні коди до ваших акаунтів; увімкнути чи вимкнути коди "
            "або вилучити акаунт.",
        ),
        tr(
            locale,
            "**Active codes** — codes that work right now, ready to copy.",
            "**Активні коди** — коди, які діють зараз, готові до копіювання.",
        ),
        tr(
            locale,
            "**Submit a code** — found a code the bot has not posted yet? Send it here; "
            "if it works, everyone on the list gets it.",
            "**Надіслати код** — знайшли код, якого бот ще не публікував? Надішліть його тут; "
            "якщо він діє, його отримають усі зі списку.",
        ),
        tr(
            locale,
            "**Web site** — this server's accounts on the web: add several IDs at once and see "
            "which codes reached each account.",
            "**Сайт** — акаунти цього сервера на сайті: додати кілька ID одразу й побачити, "
            "які коди дійшли до кожного акаунта.",
        ),
    ]
    embed = discord.Embed(
        title=tr(locale, "🎁 Gift codes", "🎁 Подарункові коди"), description="\n".join(lines), color=EmbedColors.SUCCESS
    )
    embed.set_footer(
        text=tr(
            locale,
            "Your Governor ID is in the game: tap your avatar, the ID is under your name.",
            "ID правителя є в грі: торкніться свого аватара, ID під вашим ім'ям.",
        )
    )
    return embed


class AddPlayerModal(discord.ui.Modal, title="Add my Governor ID"):
    player_ids = discord.ui.TextInput(
        label="Governor ID",
        placeholder="For example 123456789 (also called player ID). Several: separate with commas.",
        min_length=1,
        max_length=600,
    )

    def __init__(self, handler, after=None, locale=None):
        super().__init__(timeout=300, title=tr(locale, "Add my Governor ID", "Додати свій ID правителя"))
        self._handler = handler
        # Awaited after the IDs were handled, so the panel that opened the form can redraw.
        self._after = after
        self.player_ids.label = tr(locale, "Governor ID", "ID правителя")
        self.player_ids.placeholder = tr(
            locale,
            "For example 123456789 (also called player ID). Several: separate with commas.",
            "Наприклад, 123456789 (його ще називають ID гравця). Кілька — через кому.",
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self._handler._handle_add_player_slash(interaction, str(self.player_ids.value))
        if self._after is not None:
            await self._after()

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await send_ui_error(interaction, error)


class SubmitCodeModal(discord.ui.Modal, title="Submit a gift code"):
    code = discord.ui.TextInput(
        label="Gift code",
        placeholder="Exactly as published, for example KINGSHOT2026",
        min_length=1,
        max_length=64,
    )

    def __init__(self, handler, locale=None):
        super().__init__(timeout=300, title=tr(locale, "Submit a gift code", "Надіслати подарунковий код"))
        self._handler = handler
        self.code.label = tr(locale, "Gift code", "Подарунковий код")
        self.code.placeholder = tr(
            locale,
            "Exactly as published, for example KINGSHOT2026",
            "Точно як опубліковано, наприклад KINGSHOT2026",
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self._handler._handle_enter_code(interaction, str(self.code.value))

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        await send_ui_error(interaction, error)


class GiftPanelView(discord.ui.View):
    """Buttons under the panel message; everyone may press them.

    ``guild_id`` is the server the panel is shown in: its **Web site** link opens that
    server's accounts. The instance registered with ``bot.add_view`` only routes the
    buttons with a ``custom_id``, so it is built without one and keeps a generic link.
    ``locale`` labels the buttons of the private copy ``/gift`` opens; the routing by
    ``custom_id`` does not depend on the labels.
    """

    def __init__(self, handler, guild_id: int | None = None, locale=None):
        super().__init__(timeout=None)
        self._handler = handler
        self.add_button.label = tr(locale, "Add my ID", "Додати свій ID")
        self.mine_button.label = tr(locale, "My accounts", "Мої акаунти")
        self.codes_button.label = tr(locale, "Active codes", "Активні коди")
        self.submit_button.label = tr(locale, "Submit a code", "Надіслати код")
        # A link needs no custom_id: it survives restarts like the buttons above it.
        self.add_item(
            site_button(tr(locale, "Web site", "Сайт"), f"/s/{guild_id}/players" if guild_id else "/me/players")
        )

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return not await self._handler._reject_banned(interaction)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item) -> None:
        await send_ui_error(interaction, error)

    @discord.ui.button(label="Add my ID", style=discord.ButtonStyle.success, custom_id=PANEL_ADD_ID)
    async def add_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(AddPlayerModal(self._handler, locale=interaction))

    @discord.ui.button(label="My accounts", style=discord.ButtonStyle.primary, custom_id=PANEL_MINE_ID)
    async def mine_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._handler._handle_my_accounts(interaction)

    @discord.ui.button(label="Active codes", style=discord.ButtonStyle.secondary, custom_id=PANEL_CODES_ID)
    async def codes_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._handler._handle_active_codes(interaction)

    @discord.ui.button(label="Submit a code", style=discord.ButtonStyle.secondary, custom_id=PANEL_SUBMIT_ID)
    async def submit_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SubmitCodeModal(self._handler, locale=interaction))
