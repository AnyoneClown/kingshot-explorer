"""Words and rows for a KvK that ``/kvk`` and the KvK news (``handlers/kvk_posts.py``) share.

What a channel sees is in English, whoever asked for it.
"""

from __future__ import annotations

from typing import Any

import discord

from services.card_drawing import as_number, compact_number
from services.ranking_card_renderer import RankedRow

EMBED_TOTAL_LIMIT = 6000
EMBED_FIELD_LIMIT = 1024


def listed(items: list[str]) -> str:
    """``1``, ``1 and 2``, ``1, 2 and 3``."""
    return " and ".join(part for part in (", ".join(items[:-1]), *items[-1:]) if part)


def direct_matchups(kingdom_a: int, kingdom_b: int, h2h: dict[str, Any]) -> str:
    """How often two kingdoms met, who won what, and how the last meeting ended."""
    summary = h2h.get("kingdom_a") or {}
    count = summary.get("matchCount") if h2h.get("available") else None
    if count is None:
        return "Their direct matches did not load."
    if not count:
        return "They have not met in a KvK yet."
    latest = (h2h.get("matches") or [{}])[0]
    season = latest.get("season_id")
    ending = _winners(kingdom_a, kingdom_b, latest)
    if count == 1:
        return f"They met once, in KvK #{season if season is not None else '?'}: {ending}."
    lines = [f"They met {count} times."]
    # Each match has one winner, so what one kingdom lost the other one won.
    for label, wins, losses in (("Castle", "wins", "losses"), ("Preparation", "prepWins", "prepLosses")):
        if summary.get(wins) is not None and summary.get(losses) is not None:
            lines.append(f"{label}: K{kingdom_a} won {summary[wins]}, K{kingdom_b} won {summary[losses]}")
    if season is not None:
        lines.append(f"The last was KvK #{season}: {ending}.")
    return "\n".join(lines)


def _winners(kingdom_a: int, kingdom_b: int, match: dict[str, Any]) -> str:
    """Who won what in one meeting of the two (``match`` is told from the first one's side)."""
    sides = {"win": f"K{kingdom_a}", "loss": f"K{kingdom_b}"}
    castle, prep = sides.get(match.get("castleResult")), sides.get(match.get("prepResult"))
    if castle and castle == prep:
        return f"{castle} won both the castle battle and preparation"
    known = [f"{winner} won {what}" for winner, what in ((castle, "the castle battle"), (prep, "preparation")) if winner]
    return ", ".join(known) or "no result yet"


def ranked_rows(section: dict[str, Any] | None, value_key: str) -> list[RankedRow] | None:
    """Rows of a dossier ranking for a card; None when the source did not respond."""
    if not section or not section.get("ok"):
        return None
    rows = []
    for index, row in enumerate(section["data"] or [], 1):
        try:
            value = float(row.get(value_key))
        except (TypeError, ValueError):
            value = None
        rank = row.get("rank") if isinstance(row.get("rank"), int) else index
        rows.append(
            RankedRow(
                name=shown_name(row.get("name"), row.get("player_id")),
                value=value,
                rank=rank,
                tag=str(row.get("abbr") or ""),
                stand_in=f"ID {row['player_id']}" if row.get("player_id") else "",
            )
        )
    return rows


def shown_name(name: Any, player_id: Any = None) -> str:
    """A name; without one the Governor ID, which ``/player`` finds. The game's internal
    number is never shown: people would read it as a Governor ID."""
    return str(name or (f"ID {player_id}" if player_id else "No name"))


def escape(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return discord.utils.escape_markdown(discord.utils.escape_mentions(text))


def compact(value: Any) -> str:
    return "?" if as_number(value) is None else compact_number(value)


def record_lines(stats: dict[str, Any]) -> list[str]:
    """``Castle 8-4, won the last 2`` and ``Preparation 6-6``; a count nobody knows is left out."""
    streak = str(stats.get("currentStreak") or "")
    run = ""
    if streak[:1] in {"W", "L"} and streak[1:].isdigit():
        run = f", {'won' if streak[0] == 'W' else 'lost'} the last {'one' if streak[1:] == '1' else streak[1:]}"
    lines = []
    for label, wins, losses, tail in (("Castle", "wins", "losses", run), ("Preparation", "prepWins", "prepLosses", "")):
        if stats.get(wins) is not None and stats.get(losses) is not None:
            lines.append(f"{label} {stats[wins]}-{stats[losses]}{tail}")
    return lines


def fit_embed(embed: discord.Embed) -> discord.Embed:
    """Keep every field and the total inside Discord's embed limits."""
    for index, field in enumerate(embed.fields):
        value = str(field.value) or "–"
        if len(value) > EMBED_FIELD_LIMIT:
            value = value[: EMBED_FIELD_LIMIT - 1] + "…"
        embed.set_field_at(index, name=str(field.name)[:256], value=value, inline=field.inline)
    while len(embed) > EMBED_TOTAL_LIMIT and embed.fields:
        index, field = max(enumerate(embed.fields), key=lambda item: len(str(item[1].value)))
        value = str(field.value)
        if len(value) <= 1:
            break
        keep = max(1, len(value) - (len(embed) - EMBED_TOTAL_LIMIT) - 1)
        embed.set_field_at(index, name=field.name, value=value[:keep] + "…", inline=field.inline)
    return embed
