"""How an alliance is named wherever people read or pick one."""

from __future__ import annotations

from typing import Any


def alliance_label(tag: Any, name: Any, aid: int | str) -> str:
    """``[TAG] Name``, or what is known of it."""
    tag, name = (value.strip() if isinstance(value, str) else "" for value in (tag, name))
    return " ".join(part for part in (f"[{tag}]" if tag else "", name) if part) or f"Alliance {aid}"
