"""Checks on the channels the bot posts in: may it send, attach, and is it a lasting target."""

from __future__ import annotations

import discord

from handlers.i18n import tr

# What the bot needs to post in a channel, by the names Discord shows for the permissions.
_NEEDED = (
    ("view_channel", "View Channel", "Переглядати канал"),
    ("send_messages", "Send Messages", "Надсилати повідомлення"),
    ("embed_links", "Embed Links", "Вбудовувати посилання"),
)
_FOR_PICTURES = ("attach_files", "Attach Files", "Прикріплювати файли")


def missing_permissions(channel, *, pictures: bool = False, locale=None) -> list[str]:
    """Names of the permissions the bot lacks to post in ``channel``; empty when it may.

    ``pictures`` counts Attach Files too. Empty as well when it cannot be checked.
    """
    me = getattr(getattr(channel, "guild", None), "me", None)
    if me is None or not hasattr(channel, "permissions_for"):
        return []
    permissions = channel.permissions_for(me)
    needed = (*_NEEDED, _FOR_PICTURES) if pictures else _NEEDED
    return [tr(locale, english, ukrainian) for name, english, ukrainian in needed if not getattr(permissions, name)]


def channel_problem(guild, channel_id: int | None, *, pictures: bool = False, locale=None) -> str | None:
    """Why the bot cannot post in a channel chosen in ``/settings``, in one sentence, or None.

    It names only what is missing. ``pictures``: the post has pictures; without Attach Files
    it still goes out, as text.
    """
    if not channel_id or guild is None:
        return None
    channel = guild.get_channel(channel_id)
    if channel is None:
        return tr(locale, "The channel was deleted.", "Канал видалено.")
    missing = missing_permissions(channel, locale=locale)
    if missing:
        names = ", ".join(missing)
        return tr(
            locale,
            f"I can't post in <#{channel_id}>. Missing: {names}.",
            f"Не можу писати в <#{channel_id}>. Бракує дозволів: {names}.",
        )
    if pictures and missing_permissions(channel, pictures=True):
        return tr(
            locale,
            f"In <#{channel_id}> it is posted without pictures. Missing: Attach Files.",
            f"У <#{channel_id}> пост виходить без картинок. Бракує дозволу: Прикріплювати файли.",
        )
    return None


def bot_send_permission(channel, permissions) -> bool:
    """The "may send here" bit: threads use Send Messages in Threads of their parent."""
    if isinstance(channel, discord.Thread):
        return bool(permissions.send_messages_in_threads)
    return bool(permissions.send_messages)


def bot_can_post(channel) -> bool:
    """Whether the bot can send embeds in ``channel`` (True when it cannot be checked)."""
    guild = getattr(channel, "guild", None)
    me = getattr(guild, "me", None)
    if me is None or not hasattr(channel, "permissions_for"):
        return True
    try:
        permissions = channel.permissions_for(me)
    except Exception:
        # For example a thread whose parent channel is not cached.
        return True
    return bool(permissions.view_channel and bot_send_permission(channel, permissions) and permissions.embed_links)


def bot_can_reply(channel) -> bool:
    """Whether the bot can answer a message of ``channel`` (True when it cannot be checked).

    A reply points at the message, for which Discord asks for Read Message History as well.
    """
    me = getattr(getattr(channel, "guild", None), "me", None)
    if me is None or not hasattr(channel, "permissions_for"):
        return True
    try:
        permissions = channel.permissions_for(me)
        return bool(bot_send_permission(channel, permissions) and permissions.read_message_history)
    except Exception:
        return True


def bot_can_attach(channel) -> bool:
    """Whether the bot may upload files in ``channel`` (True when it cannot be checked)."""
    guild = getattr(channel, "guild", None)
    me = getattr(guild, "me", None)
    if me is None or not hasattr(channel, "permissions_for"):
        return True
    try:
        return bool(channel.permissions_for(me).attach_files)
    except Exception:
        return True


def is_announcement_target(channel) -> bool:
    """Whether a channel may be saved as a gift-code or calendar channel.

    Threads archive (announcements would then be dropped silently) and voice
    channels are not what ``/settings`` offers, so only text and news channels count.
    Objects that are not discord channels (test doubles) are accepted.
    """
    if isinstance(channel, discord.abc.GuildChannel) or isinstance(channel, discord.Thread):
        return isinstance(channel, discord.TextChannel)
    return True
