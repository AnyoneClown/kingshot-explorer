"""Adding accounts to the gift-code list by Governor ID.

One implementation for the places a person does it: **Add my ID** in Discord
(``handlers/gift_roster.py``) and the web site, whose request the bot runs as a job
(``handlers/site_jobs.py``): in a server, or without one through the public sign-up
(``services/public_signup.py``). All get the same limits and the same answer.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any
from collections.abc import Iterable

from services.player_info_service import PlayerLookupUnavailable, uploaded_photo
from services.player_registry_service import RegistrationOutcome
from services.public_signup import PublicSignupRules
from config.logging_config import describe_error

logger = logging.getLogger(__name__)

# Governor IDs taken from one request; the rest are reported as ignored.
MAX_IDS_PER_REQUEST = 50
# Profiles asked for at the same time while a list of IDs is looked up.
LOOKUPS_AT_ONCE = 4
# The public sign-up looks up this many IDs more than the person has room for, in case some are
# mistyped or too low. Without an end, numbers that do not exist would cost a request each.
SPARE_LOOKUPS = 5
# After this long the accounts looked up so far are added and the rest are left unchecked: the
# site's job (handlers/site_jobs.py) has 10 minutes, and at its end everything read would be lost.
LOOKUPS_SECONDS = 7 * 60.0


@dataclass
class Enrollment:
    """What became of each Governor ID someone asked to add."""

    added: list[str] = field(default_factory=list)
    # Already on this server's list.
    already_here: list[str] = field(default_factory=list)
    # On the list of another server, or of none. Nothing more is said about those.
    already_elsewhere: list[str] = field(default_factory=list)
    # The person's own limit, and the server's, were reached.
    over_limit: list[str] = field(default_factory=list)
    over_server_limit: list[str] = field(default_factory=list)
    # The game knows no such player.
    not_found: list[str] = field(default_factory=list)
    # Public sign-up only: the account's Town Center is below the rule's level.
    castle_too_low: list[str] = field(default_factory=list)
    # The lookup service did not answer: try these again later.
    unchecked: list[str] = field(default_factory=list)
    # Not a number, and more IDs than one request takes.
    invalid: list[str] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    # Name and kingdom of the accounts looked up, by Governor ID.
    names: dict[str, str | None] = field(default_factory=dict)
    kingdoms: dict[str, str | None] = field(default_factory=dict)
    # How many accounts the person owns now, and may own (None: no personal limit).
    owned_after: int | None = None
    max_owned: int | None = None
    # Members may not add accounts on this bot at all: what is new is over their limit of none.
    self_registration_off: bool = False
    # No ID was given.
    empty: bool = False

    @property
    def already(self) -> list[str]:
        return self.already_here + self.already_elsewhere

    def is_only(self, player_id: str) -> bool:
        """Whether ``player_id``, already on the list, is all that was asked for."""
        return self.already == [player_id] and not (
            self.added or self.over_limit or self.over_server_limit or self.not_found or self.castle_too_low
            or self.unchecked or self.invalid or self.ignored
        )


def split_governor_ids(raw: str | Iterable[Any]) -> list[str]:
    """The IDs in what a person typed (commas, spaces, new lines) or a page sent, each once."""
    parts = re.split(r"[,\s]+", raw or "") if isinstance(raw, str) else [str(part) for part in raw or ()]
    return list(dict.fromkeys(part.strip() for part in parts if part and part.strip()))


def profile_from_lookup(player_id: str, player_info: dict[str, Any]) -> dict[str, Any]:
    """A row for ``PlayerRegistryService.register_players`` from a player lookup."""
    raw_uid = player_info.get("playerUid")
    level = player_info.get("level")
    return {
        "player_id": str(player_info.get("playerId") or player_id),
        "player_uid": str(raw_uid) if raw_uid not in (None, "", 0, "0") else None,
        "player_name": player_info.get("name"),
        "kingdom": str(player_info["kingdom"]) if player_info.get("kingdom") is not None else None,
        "castle_level": str(level) if level is not None else None,
        "avatar_url": uploaded_photo(player_info.get("_profile")),
    }


async def add_players_by_id(
    raw_ids: str | Iterable[Any],
    *,
    registry: Any,
    player_info_service: Any,
    user_id: int,
    guild_id: int | None,
    is_manager: bool,
    max_self_registered: int,
    public: PublicSignupRules | None = None,
) -> Enrollment:
    """Look the Governor IDs up in the game and add them to ``guild_id``'s list.

    A member may own ``max_self_registered`` accounts (0: members cannot add any); a
    manager has no personal limit. The server's own limit holds for both. The caller
    makes sure ``user_id`` has a ``users`` row first (the new accounts point at it).

    With ``public`` (and no ``guild_id``) the accounts are added through the public
    sign-up: without a server, within ``public.max_accounts`` per person (an owner, passed
    as ``is_manager``, has none), and only with a Town Center of ``public.min_castle_level``
    or more. "Already here" then means already among the person's own accounts.
    """
    raw = split_governor_ids(raw_ids)
    result = Enrollment(empty=not raw)
    if not raw:
        return result
    result.invalid = [value for value in raw if not (value.isascii() and value.isdigit())]
    candidates = [value for value in raw if value.isascii() and value.isdigit()]
    result.ignored = candidates[MAX_IDS_PER_REQUEST:]
    candidates = candidates[:MAX_IDS_PER_REQUEST]

    if public is not None:
        guild_id = None
        max_self_registered = public.max_accounts
    max_owned = None if is_manager else max_self_registered
    result.max_owned = max_owned

    # Skip lookups for accounts already listed and for accounts over the person's or the
    # server's limit; the registration transaction below checks all three again.
    existing = await registry.get_entries(candidates)
    if public is not None:
        here = {
            player_id for player_id, entry in existing.items() if getattr(entry, "added_by_user_id", None) == user_id
        }
    else:
        here = {
            player_id for player_id, entry in existing.items() if getattr(entry, "added_in_guild_id", None) == guild_id
        }
    new_ids = [player_id for player_id in candidates if player_id not in existing]
    if max_owned == 0:
        # They may still ask about an account somebody else added.
        result.self_registration_off = True
        result.already_here = [player_id for player_id in candidates if player_id in here]
        result.already_elsewhere = [
            player_id for player_id in candidates if player_id in existing and player_id not in here
        ]
        result.over_limit = new_ids
        return result
    owned = await registry.count_owned(user_id) if max_owned is not None else 0
    capacity = len(candidates) if max_owned is None else max(0, max_owned - owned)
    server_room = await registry.server_room(user_id, guild_id)
    # The public sign-up refuses some accounts only after their lookup (a low Town Center),
    # so it looks a few more IDs up until the person's room is filled.
    fill_room = public is not None and max_owned is not None
    tries = capacity + SPARE_LOOKUPS if fill_room and capacity else capacity
    to_lookup, over_limit = new_ids[:tries], new_ids[tries:]
    # Past the spare ones: what they are is said once it is known whether the room was filled.
    not_tried: list[str] = []
    if fill_room and capacity:
        not_tried, over_limit = over_limit, []
    over_server_limit: list[str] = []
    if server_room is not None:
        to_lookup, over_server_limit = to_lookup[:server_room], to_lookup[server_room:]

    profiles: list[dict[str, Any]] = []
    # Anyone may use the public sign-up, so it never takes the day's last requests from commands.
    index, down = 0, fill_room and not player_info_service.has_spare_budget()
    bulk = public is not None or len(to_lookup) > LOOKUPS_AT_ONCE
    failed_in_a_row, began = 0, time.monotonic()
    while index < len(to_lookup):
        room = capacity - len(profiles) if fill_room else LOOKUPS_AT_ONCE
        if room <= 0:
            over_limit = to_lookup[index:]
            break
        if down or time.monotonic() - began > LOOKUPS_SECONDS:
            result.unchecked += to_lookup[index:]
            break
        group = to_lookup[index:index + min(room, LOOKUPS_AT_ONCE)]
        index += len(group)
        answers = await asyncio.gather(
            *(player_info_service.get_player_info(player_id, bulk=bulk) for player_id in group), return_exceptions=True
        )
        # One player the service cannot read says nothing about the rest; several in a row do.
        nobody = all(isinstance(answer, PlayerLookupUnavailable) for answer in answers)
        failed_in_a_row = failed_in_a_row + len(group) if nobody else 0
        down = failed_in_a_row > 1
        for player_id, answer in zip(group, answers, strict=True):
            if isinstance(answer, PlayerLookupUnavailable):
                logger.warning("Player lookup unavailable while adding %s: %s", player_id, describe_error(answer))
                result.unchecked.append(player_id)
                continue
            if isinstance(answer, BaseException):
                raise answer
            if answer is None:
                result.not_found.append(player_id)
                continue
            profile = profile_from_lookup(player_id, answer)
            if public is not None and not is_manager and not public.castle_level_ok(profile.get("castle_level")):
                result.castle_too_low.append(player_id)
                continue
            profiles.append(profile)

    if fill_room and len(profiles) >= capacity:
        over_limit = over_limit + not_tried
    else:
        result.unchecked += not_tried

    outcome = RegistrationOutcome()
    if profiles:
        outcome = await registry.register_players(
            profiles,
            added_by_user_id=user_id,
            added_in_guild_id=guild_id,
            max_owned=max_owned,
            public_signup=public is not None,
        )
    # An account listed between the check above and the transaction is in the outcome.
    here.update(getattr(outcome, "already_here", ()))
    already = list(dict.fromkeys([player_id for player_id in candidates if player_id in existing] + outcome.already_registered))
    result.added = list(outcome.added)
    result.already_here = [player_id for player_id in already if player_id in here]
    result.already_elsewhere = [player_id for player_id in already if player_id not in here]
    result.over_limit = over_limit + outcome.over_limit
    result.over_server_limit = over_server_limit + outcome.over_server_limit
    result.names = {profile["player_id"]: profile.get("player_name") for profile in profiles}
    result.kingdoms = {profile["player_id"]: profile.get("kingdom") for profile in profiles}
    if max_owned is not None:
        result.owned_after = owned + len(result.added)
    return result
