"""Constants and small helpers shared by the gift-code modules."""

import re
from typing import Any
from collections.abc import Iterable

import discord

from handlers.i18n import tr
from services.player_enrollment_service import MAX_IDS_PER_REQUEST as MAX_IDS_PER_ADDPLAYER  # noqa: F401

EMBED_FIELD_LIMIT = 1024
# Lists in multi-field embeds stay well below the 6000-character embed total.
EMBED_LIST_LIMIT = 500
# Values of the autocomplete choices that say why there is no list yet: the alliances
# still load, or neither the command nor the server names a kingdom.
ALLIANCE_LOADING_VALUE = "__loading__"
ALLIANCE_NO_KINGDOM_VALUE = "__no_kingdom__"
GIFT_CODE_PATTERN = re.compile(r"^[^\s`@<>]{1,64}$")
# A probe that fails with one of these still proves the code itself exists.
CODE_VALID_ERROR_CODES = frozenset({"CASTLE_LEVEL_TOO_LOW", "SPEND_REQUIREMENT_NOT_MET", "VIP_REQUIREMENT_NOT_MET"})
JOB_PROBE = "probe"
ACCOUNT_ERROR_HINTS = {
    "KINGDOM_MISMATCH": "kingdom does not match",
    "INVALID_PLAYER_ID": "Governor ID not found",
    "INVALID_USER_ID": "Governor ID not found",
    "CASTLE_LEVEL_TOO_LOW": "Town Center level too low",
    "SPEND_REQUIREMENT_NOT_MET": "spending requirement not met",
    "VIP_REQUIREMENT_NOT_MET": "VIP requirement not met",
}
# The same reasons in Ukrainian, for what one member reads privately (``handlers.i18n``).
ACCOUNT_ERROR_HINTS_UK = {
    "KINGDOM_MISMATCH": "королівство не збігається",
    "INVALID_PLAYER_ID": "ID правителя не знайдено",
    "INVALID_USER_ID": "ID правителя не знайдено",
    "CASTLE_LEVEL_TOO_LOW": "замалий рівень Ратуші",
    "SPEND_REQUIREMENT_NOT_MET": "не виконано умову щодо покупок",
    "VIP_REQUIREMENT_NOT_MET": "не виконано умову VIP",
}
AUTO_REDEEM_PENDING = "pending"
AUTO_REDEEM_REJECTED = "rejected"  # the game refuses the code for everyone


def bounded_join(
    items: Iterable[Any],
    *,
    separator: str = "\n",
    limit: int = EMBED_FIELD_LIMIT,
    empty: str = "None",
    locale: Any = None,
) -> str:
    """Join ``items`` within ``limit`` characters, ending with "…and N more" if cut.

    ``locale`` is the language of that ending: the reader's in a private reply, English
    (the default) in a channel.
    """

    def rest(count: int) -> str:
        return f"{separator}{tr(locale, f'…and {count} more', f'…і ще {count}')}"

    values = [str(item) for item in items]
    if not values:
        return empty
    joined = ""
    for index, value in enumerate(values):
        left = len(values) - index - 1
        reserve = len(rest(left)) if left else 0
        if not joined and len(value) + reserve > limit:
            value = value[: max(1, limit - reserve - 1)] + "…"
        candidate = value if not joined else f"{joined}{separator}{value}"
        if len(candidate) + reserve > limit:
            return f"{joined}{rest(len(values) - index)}"
        joined = candidate
    return joined


def _player_label(player_id: str, name: str | None) -> str:
    """How a reply names an account: "ShadowKnight (`118234560`)", or the ID alone."""
    if not name:
        return f"`{player_id}`"
    return f"{discord.utils.escape_markdown(str(name)[:60])} (`{player_id}`)"
