"""Commands whose ``kingdom`` option falls back to the server's kingdom.

``/scout`` and ``/kvk`` post a public answer. They always acknowledge privately: a
problem (no kingdom set, a kingdom the game does not know, a failed lookup) is for the
caller only, whether the kingdom was typed or came from the server's settings, so a typo
never ends up in the channel. The answer itself is posted publicly as a follow-up and
the private receipt is removed.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

import discord

from handlers.command_mentions import mention
from handlers.i18n import tr
from handlers.permissions import interaction_guild_id
from handlers.server_setup import ServerSetup, ask_for_kingdom
from handlers.ui import EmbedColors, build_status_embed, problem_embed

logger = logging.getLogger(__name__)

# How the commands below ask a manager for the kingdom; the bot sets it once at startup.
_setup: ServerSetup | None = None


def use_setup(setup: ServerSetup | None) -> None:
    """Let ``answer_no_kingdom`` offer managers the form that sets the kingdom."""
    global _setup
    _setup = setup


async def server_kingdom(guild_configuration_service, guild_id: int | None) -> int | None:
    """The kingdom chosen in the server's ``/settings``, or None."""
    if guild_id is None or guild_configuration_service is None:
        return None
    try:
        settings = await guild_configuration_service.get_settings(guild_id)
    except Exception:
        logger.warning("Could not load settings for guild %s", guild_id, exc_info=True)
        return None
    return getattr(settings, "kingdom_id", None)


class PublicReply:
    """Sends a command's answer after a defer that was public or private.

    ``private`` is the usual case: problems replace the private receipt and only the
    answer is public. ``from_settings`` says the kingdom was not typed but taken from the
    server's settings, so a problem can say so.
    """

    def __init__(
        self,
        interaction: discord.Interaction,
        *,
        private: bool,
        receipt: str = "Ready.",
        from_settings: bool = False,
    ):
        self._interaction = interaction
        self.private = private
        self._receipt = receipt
        self.from_settings = from_settings

    async def send(self, **kwargs):
        """Post the public answer and return its message."""
        interaction = self._interaction
        if not self.private:
            return await interaction.followup.send(**kwargs)
        # Complete the private defer first: the first follow-up would otherwise take
        # its place and stay private.
        await interaction.edit_original_response(content=self._receipt)
        message = await interaction.followup.send(**kwargs)
        try:
            await interaction.delete_original_response()
        except discord.HTTPException:
            logger.debug("Could not remove the private receipt", exc_info=True)
        return message

    async def fail(self, embed: discord.Embed) -> None:
        """Report a problem: in place of the private receipt, or as the public answer."""
        if self.private:
            # content=None also clears a receipt text that was already shown.
            await self._interaction.edit_original_response(content=None, embed=embed)
        else:
            await self._interaction.followup.send(embed=embed)


def which_kingdom_embed(interaction, example: str, command: str, in_guild: bool):
    """The private "Which kingdom?" answer of a command that needs a kingdom number.

    ``example`` is the command with a number.
    """
    hint = (
        tr(
            interaction,
            f" A server manager can set this server's kingdom in {mention('settings')}, "
            f"then {mention(command)} works without a number.",
            f" Менеджер сервера може вказати королівство сервера в {mention('settings')}, "
            f"і тоді {mention(command)} працює без номера.",
        )
        if in_guild
        else ""
    )
    return build_status_embed(
        title=tr(interaction, "Which kingdom?", "Яке королівство?"),
        description=tr(
            interaction,
            f"Add the kingdom number: {example}.{hint}",
            f"Додайте номер королівства: {example}.{hint}",
        ),
        color=EmbedColors.INFO,
    )


# Runs the command again for the kingdom that was just set: ``await rerun(interaction, kingdom)``
# with the interaction of the submitted form. It has a private receipt, like a command after
# ``defer(thinking=True, ephemeral=True)``; a command that defers itself may still do so.
Rerun = Callable[[discord.Interaction, int], Awaitable[None]]


async def answer_no_kingdom(interaction: discord.Interaction, *, command: str, rerun: Rerun | None = None) -> None:
    """Say privately that ``/command`` needs a kingdom, in place of the private receipt.

    A manager gets a button that sets the server's kingdom and then runs the command with
    ``rerun``; everyone else is told how to name one. ``interaction`` is already deferred,
    privately.
    """
    if _setup is not None and await _setup.may_set_kingdom(interaction):
        await ask_for_kingdom(_setup, interaction, rerun)
        return
    await interaction.edit_original_response(
        embed=problem_embed(
            tr(interaction, "Which kingdom?", "Яке королівство?"),
            tr(
                interaction,
                f"Add the kingdom number, for example `/{command} kingdom:830`.",
                f"Додайте номер королівства, наприклад `/{command} kingdom:830`.",
            ),
        )
    )


async def defer_for_kingdom(
    interaction: discord.Interaction,
    kingdom: int | None,
    guild_configuration_service,
    *,
    command: str,
    receipt: str,
    rerun: Rerun | None = None,
) -> tuple[int | None, PublicReply | None]:
    """Acknowledge the command privately and settle its kingdom.

    Returns ``(kingdom, reply)``. Without a kingdom in the command or in the server's
    settings, the caller is told privately how to give one and ``(None, None)`` is
    returned. ``receipt`` is the private acknowledgement, in the caller's language.
    """
    # Acknowledge first: the settings lookup below may wait on the database.
    await interaction.response.defer(thinking=True, ephemeral=True)
    if kingdom is not None:
        return kingdom, PublicReply(interaction, private=True, receipt=receipt)

    guild_id = interaction_guild_id(interaction)
    kingdom = await server_kingdom(guild_configuration_service, guild_id)
    if kingdom is None:
        await answer_no_kingdom(interaction, command=command, rerun=rerun)
        return None, None
    return int(kingdom), PublicReply(interaction, private=True, receipt=receipt, from_settings=True)
