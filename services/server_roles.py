"""The three roles, the same in the bot and on the web site.

* **Owner**: a bot operator (``ADMIN_USER_IDS``). Sees and may do everything, in every
  server.
* **Manager** of a server: a member with Discord's *Administrator* or *Manage Server*
  permission, or with the manager role chosen in ``/settings``.
* **Member**: anyone else in that server.

The bot decides from the live Discord member (``handlers.permissions.AccessPolicy``);
the site reads what the bot wrote into ``discord_members``. Both go through
``is_server_manager``, so they cannot disagree about who a manager is.
"""

from __future__ import annotations

from typing import Any

OWNER = "owner"
MANAGER = "manager"
MEMBER = "member"


def _has_permission(member: Any, name: str) -> bool:
    permissions = getattr(member, "guild_permissions", None)
    return getattr(permissions, name, False) is True


def is_server_manager(member: Any, manager_role_id: int | None) -> bool:
    """Whether a Discord member manages the bot in their server.

    ``manager_role_id`` is the role chosen in the server's settings, or None. Operators
    are not decided here: they are owners everywhere, whatever server they are in.
    """
    if member is None:
        return False
    if _has_permission(member, "administrator") or _has_permission(member, "manage_guild"):
        return True
    if manager_role_id is None:
        return False
    return any(getattr(role, "id", None) == manager_role_id for role in getattr(member, "roles", None) or ())


def may_manage_account(
    entry: Any, *, user_id: int, is_owner: bool = False, managed_guild_id: int | None = None
) -> bool:
    """Whether someone may switch, remove or re-enable one account of the gift-code list.

    Whoever added the account may; so may a manager of the server it was added from
    (``managed_guild_id`` is the server ``user_id`` acts in *as a manager*, None for a
    plain member) and an owner. Nobody else: not managers of other servers, and not a
    server set to the account's kingdom.
    """
    if is_owner or getattr(entry, "added_by_user_id", None) == user_id:
        return True
    return managed_guild_id is not None and getattr(entry, "added_in_guild_id", None) == managed_guild_id
