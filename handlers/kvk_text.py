"""Words and rows for a KvK that ``/kvk`` and the KvK news (``handlers/kvk_posts.py``) share.

``locale`` is the language of whoever reads the text (``handlers/i18n.py``): the server's for
the news, the person's for a private copy, and none, which is English, for a public answer.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import discord

from handlers.i18n import plural_uk, tr
from services.card_drawing import as_number, compact_number
from services.kvk_tracker import PREP_DAYS, KvkRecord
from services.ranking_card_renderer import RankedRow

EMBED_TOTAL_LIMIT = 6000
EMBED_FIELD_LIMIT = 1024


def listed(items: list[str]) -> str:
    """``1``, ``1 and 2``, ``1, 2 and 3``."""
    return " and ".join(part for part in (", ".join(items[:-1]), *items[-1:]) if part)


def stamp(moment: datetime, style: str) -> str:
    """A time each reader sees on their own clock."""
    return f"<t:{int(moment.timestamp())}:{style}>"


def has_both(score: dict[str, Any]) -> bool:
    return score.get("points") is not None and score.get("opponentPoints") is not None


def score_line(record: KvkRecord, score: dict[str, Any]) -> str:
    """``K830 **559.87M**, K914 **1.43B**``: each number beside its kingdom."""
    return (
        f"K{record.kingdom} **{compact(score.get('points'))}**, "
        f"K{record.opponent} **{compact(score.get('opponentPoints'))}**"
    )


def result_lines(record: KvkRecord, locale=None) -> list[str]:
    """How the castle battle ended for its winner, and the preparation before it."""
    lines = []
    if record.winner is not None and record.attack_side is not None:
        lines.append(
            tr(locale, f"K{record.winner} attacked and took the castle", f"K{record.winner} атакувало й узяло замок")
            if record.winner == record.attack_side
            else tr(locale, f"K{record.winner} defended its castle", f"K{record.winner} захистило свій замок")
        )
    lines.append(preparation_line(record, locale))
    return [line for line in lines if line]


def preparation_winner(record: KvkRecord) -> int | None:
    """Who won the finished preparation, by the points of all days. Its winner attacks, so when the
    game names the other kingdom as the attacker the points on record are wrong: nobody is named."""
    leader = (record.prep or {}).get("leader")
    return leader if record.attack_side in (None, leader) else None


def preparation_line(record: KvkRecord, locale=None) -> str:
    """Who won the whole preparation, on how many days and by how much; empty without the points."""
    prep = record.prep or {}
    if not has_both(prep):
        return ""
    score, winner = score_line(record, prep), preparation_winner(record)
    if not winner:
        return tr(locale, f"Preparation: {score}", f"Підготовка: {score}")
    won = tr(locale, f"K{winner} won the preparation", f"K{winner} виграло підготовку")
    days = sum(1 for row in prep.get("days") or [] if row.get("leader") == winner)
    if days:
        won += tr(locale, f", {days} of {PREP_DAYS} days", f", {days} з {PREP_DAYS} днів")
    return f"{won}: {score}"


def is_ahead(match: dict[str, Any], now: datetime | None = None) -> bool:
    """Whether a match from kingshot.net is the KvK that is drawn or running: the site may list it
    before its end. Its castle battle has no winner, and the day of that battle is not over. The
    preparation may have one: it ends as the battle starts."""
    if match.get("castleResult") in {"win", "loss"}:
        return False
    try:
        day = date.fromisoformat(str(match.get("season_date"))[:10])
    except ValueError:
        return match.get("prepResult") not in {"win", "loss"}
    return day >= (now or datetime.now(UTC)).date()


def dossier_meetings(dossier: dict[str, Any]) -> dict[str, Any]:
    """The meetings in a dossier (``KvKDossierService``) as ``direct_matchups`` takes them."""
    section = dossier.get("head_to_head") or {}
    data = section.get("data") or {}
    return {
        "available": bool(section.get("ok")),
        "kingdom_a": {**(data.get("kingdom_a") or {}), "matchCount": data.get("match_count") or 0},
        "matches": data.get("recent"),
    }


def direct_matchups(
    kingdom_a: int, kingdom_b: int, h2h: dict[str, Any], locale=None, *, now: datetime | None = None
) -> str:
    """How often two kingdoms met before, who won what, and how the last meeting ended."""
    summary = h2h.get("kingdom_a") or {}
    count = summary.get("matchCount") if h2h.get("available") else None
    if count is None:
        return tr(locale, "Their direct matches did not load.", "Їхні попередні зустрічі не завантажилися.")
    matches = h2h.get("matches") or []
    if matches and is_ahead(matches[0], now):
        # Its preparation may be decided and counted already.
        counted = {"win": "prepWins", "loss": "prepLosses"}.get(matches[0].get("prepResult"))
        if counted and summary.get(counted):
            summary = {**summary, counted: summary[counted] - 1}
        matches, count = matches[1:], count - 1
    if not count:
        return tr(locale, "They have not met in a KvK yet.", "У KvK вони ще не зустрічалися.")
    latest = (matches or [{}])[0]
    season = latest.get("season_id")
    ending = _winners(kingdom_a, kingdom_b, latest, locale)
    if count == 1:
        number = season if season is not None else "?"
        return tr(
            locale, f"They met once, in KvK #{number}: {ending}.", f"Вони зустрічалися один раз, у KvK #{number}: {ending}."
        )
    lines = [tr(locale, f"They met {count} times.", f"Вони зустрічалися {plural_uk(count, 'раз', 'рази', 'разів')}.")]
    # Each match has one winner, so what one kingdom lost the other one won.
    for label, wins, losses in (
        (tr(locale, "Castle", "Битви за замок"), "wins", "losses"),
        (tr(locale, "Preparation", "Підготовки"), "prepWins", "prepLosses"),
    ):
        if summary.get(wins) is not None and summary.get(losses) is not None:
            won = tr(locale, "won", "виграло")
            lines.append(f"{label}: K{kingdom_a} {won} {summary[wins]}, K{kingdom_b} {won} {summary[losses]}")
    if season is not None:
        lines.append(tr(locale, f"The last was KvK #{season}: {ending}.", f"Востаннє у KvK #{season}: {ending}."))
    return "\n".join(lines)


def _winners(kingdom_a: int, kingdom_b: int, match: dict[str, Any], locale) -> str:
    """Who won what in one meeting of the two (``match`` is told from the first one's side)."""
    sides = {"win": f"K{kingdom_a}", "loss": f"K{kingdom_b}"}
    castle, prep = sides.get(match.get("castleResult")), sides.get(match.get("prepResult"))
    if castle and castle == prep:
        return tr(
            locale,
            f"{castle} won both the castle battle and the preparation",
            f"{castle} виграло і битву за замок, і підготовку",
        )
    known = []
    if castle:
        known.append(tr(locale, f"{castle} won the castle battle", f"{castle} виграло битву за замок"))
    if prep:
        known.append(tr(locale, f"{prep} won the preparation", f"{prep} виграло підготовку"))
    return ", ".join(known) or tr(locale, "no result yet", "результату ще немає")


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


def record_lines(stats: dict[str, Any], locale=None) -> list[str]:
    """``Castle 8-4, won the last 2`` and ``Preparation 6-6``; a count nobody knows is left out."""
    streak = str(stats.get("currentStreak") or "")
    run = ""
    if streak[:1] in {"W", "L"} and streak[1:].isdigit():
        won, one = streak[0] == "W", streak[1:] == "1"
        run = tr(
            locale,
            f", {'won' if won else 'lost'} the last {'one' if one else streak[1:]}",
            f", {'останню' if one else f'останні {streak[1:]}'} {'виграно' if won else 'програно'}",
        )
    lines = []
    for label, wins, losses, tail in (
        (tr(locale, "Castle", "Битви за замок"), "wins", "losses", run),
        (tr(locale, "Preparation", "Підготовка"), "prepWins", "prepLosses", ""),
    ):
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
