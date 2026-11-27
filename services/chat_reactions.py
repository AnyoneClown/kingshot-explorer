"""The emoji the bot may put under a chat message.

A chat model proposes a reaction; only an emoji from this list is ever sent to
Discord, so a model cannot make the bot react with something unexpected.
"""

from __future__ import annotations

import re
from typing import Optional

REACTIONS: tuple[str, ...] = (
    "😂", "🤣", "😅", "😭", "💀", "❤️", "🙏", "🤝", "👍", "👏",
    "💪", "🔥", "🎉", "👑", "😎", "🤔", "👀", "🫡", "🐻", "🤡",
)
REACTION_LIST = " ".join(REACTIONS)

# Variation selectors and skin tones do not change which emoji is meant.
_MODIFIERS = re.compile("[︎️\U0001f3fb-\U0001f3ff]")
_BY_BASE = {_MODIFIERS.sub("", emoji): emoji for emoji in REACTIONS}


def normalize_reaction(value: object) -> Optional[str]:
    """The allowed emoji a model answer means, or ``None``."""
    if not isinstance(value, str):
        return None
    # Models wrap or end the emoji with punctuation ("React 🔥.", "`❤️`").
    return _BY_BASE.get(_MODIFIERS.sub("", value.strip().strip("`'\".,!?;:()[]<>")))
