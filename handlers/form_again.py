"""A form that could not be read is not lost: one button opens it again as it was typed.

Discord closes a form when it is submitted, so an answer without this button would make a
person type everything again because of one wrong character.
"""

from __future__ import annotations

from collections.abc import Callable

import discord

from handlers.ui import OwnedView, problem_embed

# A private message can be changed for 15 minutes, and a long text takes a while to type.
FORM_TIMEOUT_SECONDS = 840.0


class FormAgainView(OwnedView):
    """The problem's only button. ``make_form`` gives the form with the typed values in it; its
    ``reopened`` becomes this view, whose message the answer to that form takes over."""

    def __init__(self, author_id: int, label: str, make_form: Callable[[], discord.ui.Modal]):
        super().__init__(author_id, timeout=FORM_TIMEOUT_SECONDS)
        self._make_form = make_form
        self.open_again.label = label

    @discord.ui.button(label="Fix", style=discord.ButtonStyle.primary)
    async def open_again(self, interaction: discord.Interaction, button: discord.ui.Button):
        del button
        form = self._make_form()
        form.reopened = self
        await interaction.response.send_modal(form)


async def answer_form(
    interaction: discord.Interaction,
    *,
    reopened: FormAgainView | None,
    view: OwnedView,
    content: str | None = None,
    embed: discord.Embed | None = None,
) -> None:
    """Answer a submitted form privately. The answer to a form that was ``reopened`` from its
    problem takes that problem's place, so no solved problem stays above it."""
    nobody = discord.AllowedMentions.none()
    if reopened is not None:
        await interaction.response.edit_message(content=content, embed=embed, view=view, allowed_mentions=nobody)
        # The message is no longer its own: on its timeout it would put its button there again.
        reopened.stop()
    else:
        await interaction.response.send_message(
            content=content, embed=embed, view=view, ephemeral=True, allowed_mentions=nobody
        )
    view.message = await interaction.original_response()


async def offer_form_again(
    interaction: discord.Interaction,
    *,
    title: str,
    text: str,
    label: str,
    make_form: Callable[[], discord.ui.Modal],
    reopened: FormAgainView | None = None,
) -> None:
    """Say privately what is wrong with a form, with the button that opens it again."""
    await answer_form(
        interaction,
        reopened=reopened,
        embed=problem_embed(title, text),
        view=FormAgainView(interaction.user.id, label, make_form),
    )
