"""Clickable command names for any text the bot writes: ``mention("settings")``.

Discord shows ``</settings:123>`` as a link that opens the command, which on a phone saves
typing it. The bot learns the IDs from the command sync (``HelpHandler.remember_commands``);
where nothing was synced (the worker has no commands of its own) ``load`` reads them from
Discord. Until they are known the name is shown as code.

A mention works in message text, embed descriptions and fields and in text displays, but not
in embed titles and footers, button labels, menu options or forms: write the bare name there.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable

from discord import app_commands

logger = logging.getLogger(__name__)

LOAD_SECONDS = 5.0

_IDS: dict[str, int] = {}
# Commands that only hold others, like /giftadmin: Discord links their subcommands, not them.
_GROUPS: set[str] = set()
# "`/gift`" or "`/giftadmin import`" in a text.
_NAME_AS_CODE = re.compile(r"`/([a-z0-9_-]+(?: [a-z0-9_-]+)*)`")


def remember(synced: Iterable) -> None:
    """Keep the IDs of the synced top-level commands."""
    for command in synced or ():
        name, command_id = getattr(command, "name", None), getattr(command, "id", None)
        if name and command_id:
            _IDS[str(name)] = int(command_id)
            if any(isinstance(option, app_commands.AppCommandGroup) for option in getattr(command, "options", ())):
                _GROUPS.add(str(name))


def known() -> bool:
    """Whether the IDs are known."""
    return bool(_IDS)


def forget() -> None:
    """Drop every ID (tests)."""
    _IDS.clear()
    _GROUPS.clear()


async def load(client, timeout: float = LOAD_SECONDS) -> None:
    """Read the IDs from Discord unless they are known; needs only its REST API. Never raises."""
    application_id = getattr(client, "application_id", None)
    if known() or application_id is None:
        return
    try:
        commands = await asyncio.wait_for(client.http.get_global_commands(application_id), timeout)
        remember(app_commands.AppCommand(data=data, state=client._connection) for data in commands)
    except Exception:
        logger.info("Could not load the command IDs; commands are shown as text", exc_info=True)


def mention(name: str) -> str:
    """A clickable ``/name`` (``"giftadmin import"`` too), or the name as code when its ID is
    unknown or it is a group, which Discord cannot open."""
    command_id = None if name in _GROUPS else _IDS.get(name.split()[0])
    return f"</{name}:{command_id}>" if command_id else f"`/{name}`"


def link_names(text: str) -> str:
    """``text`` with the commands it names in backticks as mentions.

    For texts that are not written in the code. What Discord would not open stays code: an
    unknown command, a group without its subcommand, a command with a value typed after it.
    """

    def link(match: re.Match[str]) -> str:
        root, *rest = match[1].split()
        return mention(match[1]) if root in _IDS and (root in _GROUPS) == bool(rest) else match[0]

    return _NAME_AS_CODE.sub(link, text)
