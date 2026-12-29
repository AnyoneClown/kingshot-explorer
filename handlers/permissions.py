"""Shared access policy for bot commands and panels.

Three levels are used across the bot and the web site (``services.server_roles``):

* **Bot owners** (``ADMIN_USER_IDS``, "operators" in the code) can do everything in every
  server: the shared knowledge base, accounts without a server, any server's roster.
* **Server managers** can manage the bot inside one server: members with the
  Discord *Manage Server* or *Administrator* permission, members holding the
  manager role chosen in ``/settings``, and the bot owners.
* Everyone else can use member features.

Slash commands that only managers should see are additionally hidden with
``manager_only_command`` (``default_permissions(manage_guild=True)``). Server
owners can still expose them to other roles in *Server Settings → Integrations*.
The runtime check below always runs, so hiding is a convenience, not the guard.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable

import discord
from discord import app_commands

from handlers.i18n import tr
from handlers.ui import EmbedColors
from services.server_roles import is_server_manager

logger = logging.getLogger(__name__)

MANAGER_ROLE_LOOKUP_TIMEOUT_SECONDS = 2.0

# Hide manager commands from members by default (runtime checks still apply).
manager_only_command = app_commands.default_permissions(manage_guild=True)
# Hide operator-only commands from everyone except server administrators.
operator_only_command = app_commands.default_permissions(administrator=True)


def interaction_guild_id(interaction) -> int | None:
    """Guild ID of an interaction (tolerates lightweight test doubles)."""
    guild_id = getattr(interaction, "guild_id", None)
    if guild_id is None:
        guild_id = getattr(getattr(interaction, "guild", None), "id", None)
    return guild_id


def build_denied_embed(description: str, locale=None) -> discord.Embed:
    """The refusal embed; ``locale`` (an interaction or a locale) picks the title's language."""
    return discord.Embed(
        title=tr(locale, "Not allowed", "Немає доступу"), description=description, color=EmbedColors.WARNING
    )


async def send_denied(interaction: discord.Interaction, description: str) -> None:
    """Send the standard ephemeral permission denial, whatever the response state.

    ``description`` is already in the reader's language (``handlers.i18n.tr``).
    """
    embed = build_denied_embed(description, interaction)
    try:
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)
    except discord.HTTPException:
        logger.debug("Could not deliver permission denial", exc_info=True)


async def reject_banned(interaction: discord.Interaction, access: AccessPolicy | None) -> bool:
    """True when a banned person ran or pressed something, after telling them so."""
    if access is None or not access.is_banned(interaction.user.id):
        return False
    logger.info("Ignored interaction from banned user %s", interaction.user.id)
    await send_denied(interaction, tr(interaction, "You can't use this bot.", "Ви не можете користуватися цим ботом."))
    return True


class RefusesBanned:
    """The ban check of a persistent button: every ``DynamicItem`` of the bot has this before it.

    A press does not go through the command tree, which stops a banned person's commands.
    """

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        tree = getattr(interaction.client, "tree", None)
        return not await reject_banned(interaction, getattr(tree, "access_policy", None))


class AccessPolicy:
    """Decides who may run manager and operator actions."""

    def __init__(
        self,
        super_admin_ids: Iterable[int] | None = None,
        *,
        guild_configuration_service=None,
        banned_user_ids: Iterable[int] | None = None,
    ):
        self._super_admin_ids = {int(user_id) for user_id in (super_admin_ids or ())}
        self._guild_configuration_service = guild_configuration_service
        self._banned_user_ids = {int(user_id) for user_id in (banned_user_ids or ())}

    @property
    def super_admin_ids(self) -> frozenset[int]:
        return frozenset(self._super_admin_ids)

    def is_super_admin(self, user_id: int | None) -> bool:
        return user_id is not None and int(user_id) in self._super_admin_ids

    def is_banned(self, user_id: int | None) -> bool:
        return user_id is not None and int(user_id) in self._banned_user_ids

    async def manager_role_id(self, guild_id: int | None) -> int | None:
        if guild_id is None or self._guild_configuration_service is None:
            return None
        try:
            service = self._guild_configuration_service
            loader = getattr(service, "get_settings", None) or service.get_or_create_for_guild
            # Bounded: this runs before many interactions are acknowledged (3-second
            # deadline). A slow database must cost the manager role for a moment, not
            # make every command fail with "The application did not respond".
            settings = await asyncio.wait_for(loader(guild_id), timeout=MANAGER_ROLE_LOOKUP_TIMEOUT_SECONDS)
        except Exception:
            logger.warning("Could not load manager role for guild %s", guild_id, exc_info=True)
            return None
        return getattr(settings, "manager_role_id", None)

    async def is_guild_manager(self, member, guild_id: int | None) -> bool:
        """Return True when ``member`` may manage the bot in ``guild_id``."""
        if member is None:
            return False
        if self.is_super_admin(getattr(member, "id", None)):
            return True
        if guild_id is None:
            return False
        # Asked without the manager role first: Discord's own permissions need no
        # database read, and most managers have them.
        if is_server_manager(member, None):
            return True
        return is_server_manager(member, await self.manager_role_id(guild_id))

    async def can_manage(self, interaction: discord.Interaction) -> bool:
        return await self.is_guild_manager(interaction.user, interaction_guild_id(interaction))

    async def require_manager(
        self, interaction: discord.Interaction, action: str = "do this", action_uk: str = "зробити це"
    ) -> bool:
        """Return True if allowed; otherwise send the standard denial and return False.

        ``action`` finishes "You need ... to", ``action_uk`` finishes "Щоб ..." (an infinitive).
        """
        if interaction_guild_id(interaction) is None and not self.is_super_admin(interaction.user.id):
            await send_denied(interaction, tr(interaction, "Use this in a server.", "Скористайтеся цим на сервері."))
            return False
        if await self.can_manage(interaction):
            return True
        await send_denied(
            interaction,
            tr(
                interaction,
                f"You need **Manage Server** or the bot manager role to {action}.",
                f"Щоб {action_uk}, потрібен дозвіл **Керувати сервером** або роль менеджера бота.",
            ),
        )
        return False
