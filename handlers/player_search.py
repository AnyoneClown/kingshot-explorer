"""Finding a player without the Governor ID: what ``/player`` suggests while somebody types.

A player is found among the person's accounts on the gift-code list, and by name in the
rankings of the server's kingdom that the bot has in memory (read for ``/leaderboard`` or the
site). The game is asked nothing here: Discord waits three seconds for suggestions.
"""

from __future__ import annotations

import functools
import logging
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from discord import app_commands

from handlers.i18n import tr
from services.player_info_service import MAX_ID_DIGITS
from services.player_registry_service import RosterEntry

logger = logging.getLogger(__name__)

# What Discord allows for one option.
MAX_CHOICES = 25
# A choice has room for 100 characters: the name, the kingdom and, when two look the same, the ID.
MAX_CHOICE_NAME = 60
# A shorter number is still being typed, so it is not offered as an ID.
MIN_ID_DIGITS = 5


@functools.lru_cache(maxsize=8192)
def search_key(text: str) -> str:
    """``text`` for comparing names: without case, accents and the letters of decorative fonts.

    A Korean syllable falls apart into its letters, so a name is found while its last syllable
    is still being typed.
    """
    letters = unicodedata.normalize("NFKD", unicodedata.normalize("NFKD", text).casefold())
    return " ".join("".join(letter for letter in letters if unicodedata.category(letter) != "Mn").split())


def as_governor_id(typed: str) -> str | None:
    """The Governor ID somebody typed or pasted, or None when the text is no number."""
    digits = "".join(typed.split())
    return digits if digits.isascii() and digits.isdigit() else None


@dataclass(frozen=True)
class KnownPlayer:
    """A player the bot can name without asking the game."""

    player_id: str
    name: str = ""
    tag: str = ""
    kingdom: str = ""

    @property
    def full_name(self) -> str:
        """``[KOR] gixx`` on one line; the ID stands in for a name that is not known."""
        name = "".join(" " if unicodedata.category(letter) == "Cc" else letter for letter in self.name)
        name = " ".join(name.split()) or f"ID {self.player_id}"
        return f"[{self.tag}] {name}" if self.tag else name

    def label(self, locale, *, with_id: bool = False) -> str:
        """The player as a choice of the command: ``[KOR] gixx, kingdom 830``."""
        name = self.full_name
        if len(name) > MAX_CHOICE_NAME:
            name = name[: MAX_CHOICE_NAME - 1].rstrip() + "…"
        parts = [name]
        if self.kingdom:
            parts.append(tr(locale, f"kingdom {self.kingdom}", f"королівство {self.kingdom}"))
        if with_id:
            parts.append(f"ID {self.player_id}")
        return ", ".join(parts)[:100]


def may_view(entry: Any, user_id: int, guild_id: int | None, bot: Any) -> bool:
    """The members of an account's server may see its name and results, and nobody else.

    ``guild_id``: the server the person is in now.
    """
    added_in = getattr(entry, "added_in_guild_id", None)
    if added_in is None or added_in == guild_id:
        return added_in is not None
    guild = bot.get_guild(added_in)
    return guild is not None and guild.get_member(user_id) is not None


async def own_accounts(
    player_registry_service, user_id: int, guild_id: int | None, bot: Any
) -> list[RosterEntry] | None:
    """The accounts a person added to the gift-code list; None when they could not be read.

    Somebody who added none may still be on the list, for example with an imported alliance:
    then these are the accounts they asked about in ``/gift``. Not beside accounts of their
    own, because one they asked about can be a friend's.
    """
    if player_registry_service is None:
        return []
    try:
        owned = await player_registry_service.list_owned_entries(user_id)
        if owned:
            return owned
        viewed = await player_registry_service.list_viewed_entries(user_id)
        return [entry for entry in viewed if may_view(entry, user_id, guild_id, bot)]
    except Exception:
        logger.warning("Could not read the accounts of user %s", user_id, exc_info=True)
        return None


def from_accounts(entries: Iterable[RosterEntry]) -> list[KnownPlayer]:
    return [KnownPlayer(entry.player_id, entry.player_name or "", kingdom=entry.kingdom or "") for entry in entries]


def from_rankings(entries: Iterable[Any], kingdom: int) -> list[KnownPlayer]:
    """The players named in rankings of ``kingdom`` (``BoardEntry`` or ``EventEntry``), each once."""
    players: dict[str, KnownPlayer] = {}
    for entry in entries:
        if entry.player_id and entry.name:
            players.setdefault(entry.player_id, KnownPlayer(entry.player_id, entry.name, entry.tag, str(kingdom)))
    return list(players.values())


def matching(players: Iterable[KnownPlayer], typed: str) -> list[KnownPlayer]:
    """The players the text fits by name, alliance tag or the start of the ID; the names that begin with it first."""
    key = search_key(typed)
    words = key.split()
    found = [
        player
        for player in players
        if player.player_id.startswith(key) or all(word in search_key(player.full_name) for word in words)
    ]
    return sorted(found, key=lambda player: not search_key(player.name).startswith(key))


def named(players: Iterable[KnownPlayer], typed: str) -> list[KnownPlayer]:
    """The players the text means: those of exactly this name, else all it fits."""
    players, key = list(players), search_key(typed)
    exact = [player for player in players if key in (search_key(player.name), search_key(player.full_name))]
    return exact or matching(players, typed)


def suggest(own: list[KnownPlayer], ranked: list[KnownPlayer], typed: str, locale) -> list[app_commands.Choice[str]]:
    """The choices for the text typed so far: the person's own accounts, then the ranked players."""
    mine = {player.player_id for player in own}
    others = [player for player in ranked if player.player_id not in mine]
    found = [*matching(own, typed), *matching(others, typed)][:MAX_CHOICES]
    labels = [player.label(locale) for player in found]
    choices = [
        app_commands.Choice(
            name=label if labels.count(label) == 1 else player.label(locale, with_id=True), value=player.player_id
        )
        for player, label in zip(found, labels, strict=True)
    ]
    number = as_governor_id(typed)
    if number is None or not MIN_ID_DIGITS <= len(number) <= MAX_ID_DIGITS or number in (choice.value for choice in choices):
        return choices
    # Without this Discord says that nothing matches an ID that is perfectly good.
    typed_id = app_commands.Choice(name=tr(locale, f"Governor ID {number}", f"ID правителя {number}"), value=number)
    return [*choices[: MAX_CHOICES - 1], typed_id]
