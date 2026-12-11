"""The public sign-up: gift codes for any KingShot player, not only the bot's servers.

Anyone who signs in to the web site with Discord may add their own accounts to the
gift-code list, without a server (docs/web.md, "Public sign-up"). Such an account is marked
``registered_players.public_signup`` and has no server. Three rules keep it from being
abused, and two switches let the owners stop it at any moment:

- **Rules** (environment, the same for the site and the bot): how many accounts one
  person may add (``PUBLIC_SIGNUP_MAX_ACCOUNTS``, counted over every account they added
  anywhere), how old their Discord account must be (``PUBLIC_SIGNUP_MIN_ACCOUNT_DAYS``, read
  from the Discord id itself), and the lowest Town Center level of a game account
  (``PUBLIC_SIGNUP_MIN_CASTLE_LEVEL``, checked when the bot looks the account up).
- **Switches** (``site_settings``, changed by an owner on the site, read on every use):
  ``open`` lets new people sign up and add accounts; ``redeem`` redeems codes for the
  public accounts at all. With ``redeem`` off the accounts stay on the list, each with its
  own on/off state, and get nothing until it is on again.

Public accounts go last in every code run, after the accounts of the servers
(``services.player_registry_service.order_redeem_targets``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional

from sqlalchemy import select

from db.models import SiteSetting

OPEN_KEY = "public_signup.open"
REDEEM_KEY = "public_signup.redeem"
# Without a row a switch is on: the feature works from the first deploy.
DEFAULTS = {OPEN_KEY: True, REDEEM_KEY: True}

# Discord ids are snowflakes: the top bits are milliseconds since the start of 2015.
DISCORD_EPOCH_MS = 1_420_070_400_000

DEFAULT_MAX_ACCOUNTS = 3
DEFAULT_MIN_ACCOUNT_DAYS = 30
DEFAULT_MIN_CASTLE_LEVEL = 10


@dataclass(frozen=True)
class PublicSignupRules:
    """What a person and a game account need for the public sign-up (environment)."""

    max_accounts: int = DEFAULT_MAX_ACCOUNTS
    min_account_days: int = DEFAULT_MIN_ACCOUNT_DAYS
    min_castle_level: int = DEFAULT_MIN_CASTLE_LEVEL

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "PublicSignupRules":
        def number(name: str, default: int) -> int:
            value = str(env.get(name, "") or "").strip()
            return int(value) if value.isdigit() else default

        return cls(
            max_accounts=number("PUBLIC_SIGNUP_MAX_ACCOUNTS", DEFAULT_MAX_ACCOUNTS),
            min_account_days=number("PUBLIC_SIGNUP_MIN_ACCOUNT_DAYS", DEFAULT_MIN_ACCOUNT_DAYS),
            min_castle_level=number("PUBLIC_SIGNUP_MIN_CASTLE_LEVEL", DEFAULT_MIN_CASTLE_LEVEL),
        )

    def account_allowed_from(self, user_id: int) -> datetime:
        """When this Discord account is old enough to sign up."""
        return discord_created_at(user_id) + timedelta(days=self.min_account_days)

    def account_old_enough(self, user_id: int, now: Optional[datetime] = None) -> bool:
        return (now or datetime.now(timezone.utc)) >= self.account_allowed_from(user_id)

    def castle_level_ok(self, level: Any) -> bool:
        """Whether a game account's Town Center is high enough. An unknown level passes:
        the game did not say, and the account exists (the lookup found it)."""
        number = castle_level_number(level)
        return number is None or number >= self.min_castle_level


@dataclass(frozen=True)
class PublicSignupState:
    """The owners' two switches, and who changed them last."""

    open: bool = True
    redeem: bool = True
    updated_at: Optional[datetime] = None
    updated_by_user_id: Optional[int] = None


def discord_created_at(user_id: int) -> datetime:
    """When a Discord account was made, read from its id."""
    return datetime.fromtimestamp(((int(user_id) >> 22) + DISCORD_EPOCH_MS) / 1000, tz=timezone.utc)


_LEADING_NUMBER = re.compile(r"\d+")


def castle_level_number(level: Any) -> Optional[int]:
    """A stored Town Center level as a number: ``"25"`` is 25; past 30 the game counts on
    (``"55"``), and a Truegold label (``"TG3"``) is above every plain level."""
    if level is None:
        return None
    if isinstance(level, int):
        return level
    text = str(level).strip().upper()
    if not text:
        return None
    if text.startswith("TG"):
        found = _LEADING_NUMBER.search(text)
        return 30 + (int(found.group()) if found else 0)
    found = _LEADING_NUMBER.search(text)
    return int(found.group()) if found else None


def _aware(moment: Optional[datetime]) -> datetime:
    """A time to compare: none is the earliest, and one without a zone is UTC (SQLite)."""
    if moment is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def _as_bool(value: Optional[str], default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


async def read_state(session) -> PublicSignupState:
    """The switches as they are now: one read of ``site_settings``."""
    rows = (
        await session.execute(select(SiteSetting).where(SiteSetting.key.in_([OPEN_KEY, REDEEM_KEY])))
    ).scalars().all()
    found = {row.key: row for row in rows}
    latest = max(found.values(), key=lambda row: _aware(row.updated_at), default=None)
    return PublicSignupState(
        open=_as_bool(getattr(found.get(OPEN_KEY), "value", None), DEFAULTS[OPEN_KEY]),
        redeem=_as_bool(getattr(found.get(REDEEM_KEY), "value", None), DEFAULTS[REDEEM_KEY]),
        updated_at=getattr(latest, "updated_at", None),
        updated_by_user_id=getattr(latest, "updated_by_user_id", None),
    )


async def save_state(
    session, *, user_id: int, open: Optional[bool] = None, redeem: Optional[bool] = None
) -> list[str]:
    """Set the switches that are given; returns the keys that changed."""
    wanted = {key: value for key, value in ((OPEN_KEY, open), (REDEEM_KEY, redeem)) if value is not None}
    if not wanted:
        return []
    rows = {
        row.key: row
        for row in (
            await session.execute(select(SiteSetting).where(SiteSetting.key.in_(list(wanted))))
        ).scalars().all()
    }
    now = datetime.now(timezone.utc)
    changed: list[str] = []
    for key, value in wanted.items():
        text = "true" if value else "false"
        row = rows.get(key)
        if row is None:
            session.add(SiteSetting(key=key, value=text, updated_by_user_id=user_id, updated_at=now))
            if value != DEFAULTS[key]:
                changed.append(key)
        elif row.value != text:
            row.value, row.updated_by_user_id, row.updated_at = text, user_id, now
            changed.append(key)
    await session.flush()
    return changed


def is_public_account(player: Any) -> bool:
    """An account of the public sign-up that no owner has given to a server since."""
    return bool(getattr(player, "public_signup", False)) and getattr(player, "added_in_guild_id", None) is None
