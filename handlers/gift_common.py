"""Constants and small helpers shared by the gift-code modules."""

import re
from typing import Any
from collections.abc import Iterable

import discord

from services.kingshot_api import HOSTNAME as GIFT_CODE_SITE
from services.player_enrollment_service import MAX_IDS_PER_REQUEST as MAX_IDS_PER_ADDPLAYER  # noqa: F401

EMBED_FIELD_LIMIT = 1024
# Lists in multi-field embeds stay well below the 6000-character embed total.
EMBED_LIST_LIMIT = 500
# Value of the placeholder autocomplete choice shown while alliances still load.
ALLIANCE_LOADING_VALUE = "__loading__"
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
RERUN_NOTE = "Run again by a server manager for the accounts that did not have this code yet."
REDEEM_HOW_TO = (
    f"To claim a code yourself, enter your Governor ID and the code at <{GIFT_CODE_SITE}>; "
    "rewards arrive in your in-game mail."
)
REDEEM_HOW_TO_UK = (
    f"Щоб активувати код самостійно, введіть свій ID правителя й код на <{GIFT_CODE_SITE}>; "
    "нагороди прийдуть на ігрову пошту."
)


def bounded_join(
    items: Iterable[Any],
    *,
    separator: str = "\n",
    limit: int = EMBED_FIELD_LIMIT,
    empty: str = "None",
) -> str:
    """Join ``items`` within ``limit`` characters, ending with "…and N more" if cut."""
    values = [str(item) for item in items]
    if not values:
        return empty
    joined = ""
    for index, value in enumerate(values):
        left = len(values) - index - 1
        reserve = len(f"{separator}…and {left} more") if left else 0
        if not joined and len(value) + reserve > limit:
            value = value[: max(1, limit - reserve - 1)] + "…"
        candidate = value if not joined else f"{joined}{separator}{value}"
        if len(candidate) + reserve > limit:
            return f"{joined}{separator}…and {len(values) - index} more"
        joined = candidate
    return joined


def _player_label(player_id: str, name: str | None) -> str:
    safe_name = discord.utils.escape_markdown(str(name)[:60]) if name else None
    return f"`{player_id}`" + (f" ({safe_name})" if safe_name else "")
