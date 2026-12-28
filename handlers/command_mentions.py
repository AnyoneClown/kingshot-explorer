"""Clickable command names for any text the bot writes: ``mention("settings")``.

Discord shows ``</settings:123>`` as a link that opens the command, which on a phone saves
typing it. The IDs come from the command sync (``HelpHandler.remember_commands``); until they
are known, and in the worker, which has no commands, the name is shown as code.

A mention works in message text, embed descriptions and fields and in text displays, but not
in embed titles and footers, button labels, menu options or forms: write the bare name there.
"""

from __future__ import annotations

from collections.abc import Iterable

_IDS: dict[str, int] = {}


def remember(synced: Iterable) -> None:
    """Keep the IDs of the synced top-level commands."""
    for command in synced or ():
        name, command_id = getattr(command, "name", None), getattr(command, "id", None)
        if name and command_id:
            _IDS[str(name)] = int(command_id)


def forget() -> None:
    """Drop every ID (tests)."""
    _IDS.clear()


def mention(name: str) -> str:
    """A clickable ``/name`` (``"giftadmin import"`` too), or the name as code when its ID is unknown."""
    command_id = _IDS.get(name.split()[0])
    return f"</{name}:{command_id}>" if command_id else f"`/{name}`"
