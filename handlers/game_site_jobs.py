"""The site jobs that need the game or the server's calendar pings.

- ``game.refresh``: fetch a calendar, a KvK record or comparison, a ranking or the rankings of
  events for the site's game pages and save the copy (``services/game_snapshots.py``). Any member of the
  server may ask, and only for the server's kingdom (a comparison also with another one).
  A player's history is fetched the same way, for the accounts on the server's list only.
- ``calendar_pings.save``: a manager's choice of pings before calendar events, checked
  against their permissions in Discord now exactly as in ``/calendar``
  (``services/calendar_ping_service.py``).

The checks of who asks are those of the other jobs (``handlers/site_jobs.SiteJobs``).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import discord

from services import game_snapshots as snapshots
from services.calendar_ping_service import BearTrap, check_ping_settings, parse_bear_traps, target_labels
from services.kingshot_calendar_service import CalendarError, KingdomNotTrackedError
from services.kvk_forecast_service import KvkForecast
from services.kvk_tracker import KvkRecord, add_prep_points, details_payload, fill_result, latest_played
from services.leaderboard_service import BOARDS_BY_TYPE
from services.site_jobs import GAME_REFRESH, SAVE_CALENDAR_PINGS, Job, JobFailed, SiteJobRunner

logger = logging.getLogger(__name__)

UNAVAILABLE = "unavailable"
FETCH_SECONDS = 50  # the job itself may take 60
LEDGER_SECONDS = 30  # of them, for the details of a KvK and the next one
TRANSFER_SECONDS = 20  # of them, for the kingdom's group in the next transfer


def _bear_traps(value: Any) -> list[BearTrap] | None:
    """The traps the site sent (checked by the API), or None to keep them."""
    if value is None:
        return None
    return list(parse_bear_traps(json.dumps(value)))


def _id(value: Any) -> int | None:
    text = str(value).strip() if value is not None else ""
    return int(text) if text.isdigit() and len(text) < 21 else None


class GameSiteJobs:
    def __init__(
        self,
        site_jobs,
        *,
        store: snapshots.SnapshotStore,
        calendar_service,
        kvk_service,
        leaderboard_service,
        kvk_details=None,
        kvk_forecast=None,
        transfer_service=None,
        player_history=None,
        event_boards=None,
        ping_service,
        guild_configuration_service,
    ):
        # ``handlers.site_jobs.SiteJobs``: who the visitor is in the server, and may they.
        self._jobs = site_jobs
        self._store = store
        self._calendar = calendar_service
        self._kvk = kvk_service
        # ``services.kvk_tracker.KvkDetails``: prep points and the running KvK, if any.
        self._kvk_details = kvk_details
        # ``services.kvk_forecast_service.KvkForecastService``: the next KvK, until its draw.
        self._kvk_forecast = kvk_forecast
        # ``services.transfer_service.TransferService``: who may move where in the next transfer.
        self._transfers = transfer_service
        # ``services.player_history_service.PlayerHistoryService``: one account over time.
        self._player_history = player_history
        # ``services.event_boards_service.EventBoardsService``: the rankings of special events.
        self._event_boards = event_boards
        self._boards = leaderboard_service
        self._pings = ping_service
        self._settings = guild_configuration_service

    def register(self, runner: SiteJobRunner) -> None:
        runner.register(GAME_REFRESH, self.refresh, timeout=60)
        runner.register(SAVE_CALENDAR_PINGS, self.save_pings, timeout=60)

    async def _kingdom(self, guild_id: int) -> int | None:
        settings = await self._settings.get_settings(guild_id) if self._settings is not None else None
        return getattr(settings, "kingdom_id", None)

    async def _is_on_the_list(self, guild_id: int, player_id: str) -> bool:
        entry = await self._jobs._registry.get_entry(player_id)
        return entry is not None and entry.added_in_guild_id == guild_id

    # --- game data ----------------------------------------------------------------------

    async def refresh(self, job: Job) -> dict[str, Any]:
        """Payload: ``{"what": "calendar"|"kvk"|"kvk-compare"|"leaderboard"|"event-boards", "kingdom": n,
        "opponent": n, "board": n}``, or ``{"what": "player-history", "player": "id"}``.
        Saves the copy, or the failure, and returns its key."""
        await self._jobs._visitor(job)
        request = job.payload
        key = snapshots.key_for(request)
        if key is None:
            raise JobFailed("invalid", "This can't be looked up.")
        kingdom = await self._kingdom(job.guild_id)
        asked = request.get("kingdom")
        if asked is not None and asked != kingdom:
            raise JobFailed("other_kingdom", "This server's pages show its own kingdom only.")
        # No kingdom is asked for here: without this check a member could have any player looked up.
        if request["what"] == snapshots.PLAYER_HISTORY and not await self._is_on_the_list(job.guild_id, request["player"]):
            raise JobFailed("not_on_list", "This player is not on this server's list.")

        current = await self._store.get(key)
        now = self._store.now()
        if current is not None and (current.is_fresh(now) or current.failed_recently(now)):
            # Another visitor's job saved it a moment ago.
            return {"key": key, "ok": current.error is None}
        try:
            # Ends before the job does, so the page gets "unavailable" and not a job that ran out of time.
            async with asyncio.timeout(FETCH_SECONDS):
                payload = await self._fetch(request)
        except Exception:
            logger.warning("Could not fetch %s for the web site", key, exc_info=True)
            payload, error = None, UNAVAILABLE
        else:
            error = None if isinstance(payload, dict) else str(payload)
            payload = payload if isinstance(payload, dict) else None
        await self._store.save(key, payload, error)
        return {"key": key, "ok": payload is not None}

    async def _fetch(self, request: dict[str, Any]) -> dict[str, Any] | str:
        """The copy, or a short reason (``not_tracked``, ``unavailable``, ``empty``)."""
        what = request["what"]
        if what == snapshots.CALENDAR:
            try:
                calendar = await self._calendar.get_calendar(request["kingdom"])
            except KingdomNotTrackedError:
                return "not_tracked"
            except CalendarError:
                return UNAVAILABLE
            transfer = None
            if self._transfers is not None:
                transfer = await self._transfers.beside(calendar.kingdom, calendar.transfer, wait=TRANSFER_SECONDS)
            return snapshots.calendar_payload(calendar, transfer)
        if what == snapshots.KVK:
            result = await self._kvk.get_kingdom_stats(request["kingdom"])
            if not result.get("success"):
                return UNAVAILABLE
            summary = result["data"]
            records, forecast = await asyncio.gather(
                self._kvk_seasons(request["kingdom"]), self._next_kvk(request["kingdom"])
            )
            add_prep_points(summary.get("history") or [], records)
            latest = latest_played(records)
            fill_result(latest, summary.get("history") or [])
            return snapshots.kvk_payload(summary, details_payload(latest), forecast)
        if what == snapshots.KVK_COMPARE:
            result = await self._kvk.compare_kingdoms(request["kingdom"], request["opponent"])
            return snapshots.compare_payload(result["data"]) if result.get("success") else UNAVAILABLE
        if what == snapshots.PLAYER_HISTORY:
            if self._player_history is None:
                return UNAVAILABLE
            history = await self._player_history.get_history(request["player"])
            return history.error or snapshots.player_history_payload(history)
        if what == snapshots.EVENT_BOARDS:
            if self._event_boards is None:
                return UNAVAILABLE
            found = await self._event_boards.get_boards(request["kingdom"])
            return found.error or snapshots.event_boards_payload(found)
        snapshot = await self._boards.get_board(BOARDS_BY_TYPE[request["board"]], request["kingdom"])
        if snapshot.unknown_kingdom:
            return "not_tracked"
        if snapshot.error:
            return UNAVAILABLE
        return "empty" if snapshot.empty else snapshots.board_payload(snapshot)

    async def _kvk_seasons(self, kingdom: int) -> list[KvkRecord]:
        return await self._kvk_details.seasons(kingdom, wait=LEDGER_SECONDS) if self._kvk_details is not None else []

    async def _next_kvk(self, kingdom: int) -> KvkForecast | None:
        if self._kvk_forecast is None:
            return None
        return await self._kvk_forecast.next_kvk(kingdom, wait=LEDGER_SECONDS)

    # --- pings before calendar events ---------------------------------------------------

    async def save_pings(self, job: Job) -> dict[str, Any]:
        """Payload: ``{"channelId": id, "leadMinutes": n, "roleId": id or None, "nobody": bool,
        "events": [...], "bearTraps": [{"trap": 1, "start": ISO}] or None}``. Without a role the
        pings mention @everyone, or ``nobody``; ``events`` empty turns the pings off,
        ``bearTraps`` None keeps the traps' times."""
        guild, _, is_operator = await self._jobs._manager(job)
        payload = job.payload
        if not payload.get("events"):
            # Turning off posts nothing, so it needs no channel, kingdom or permission check
            # (the channel may be gone: that is a reason to turn them off).
            await self._pings.turn_off(guild.id)
            logger.info("User %s turned calendar pings off in guild %s from the web site", job.requested_by_user_id, guild.id)
            current = await self._pings.get(guild.id)
            roles = {role.id: role.name for role in getattr(guild, "roles", None) or ()}
            return {
                "saved": True,
                "events": [],
                "channelId": str(current.channel_id) if current is not None else None,
                "leadMinutes": current.lead_minutes if current is not None else payload.get("leadMinutes"),
                "roleId": str(current.role_id) if current is not None and current.role_id is not None else None,
                "pings": target_labels(current.targets, roles) if current is not None else [],
                "warnings": [],
            }
        if await self._kingdom(guild.id) is None:
            raise JobFailed("no_kingdom", "Set the server's kingdom first: the pings follow its calendar.")
        channel = self._jobs._reminder_channel(guild, _id(payload.get("channelId")))
        if isinstance(channel, discord.Thread) or not hasattr(channel, "permissions_for"):
            raise JobFailed("channel_gone", "Pick a text channel of this server.")
        role_value = payload.get("roleId")
        role_id = _id(role_value)
        if role_value not in (None, "") and role_id is None:
            raise JobFailed("unknown_role", "Pick a role of this server.")
        check = check_ping_settings(
            permissions=self._jobs._permissions_in(guild, channel, job.requested_by_user_id, is_operator),
            guild=guild,
            channel=channel,
            me=getattr(guild, "me", None),
            role_id=role_id,
            nobody=payload.get("nobody") is True,
            events=payload.get("events"),
            lead_minutes=payload.get("leadMinutes"),
        )
        if not check.ok:
            raise JobFailed(check.code, check.message)
        saved = await self._pings.save(
            guild.id,
            channel_id=int(channel.id),
            lead_minutes=payload["leadMinutes"],
            role_id=role_id,
            targets=check.targets,
            events=list(payload["events"]),
            user_id=job.requested_by_user_id,
            bear_traps=_bear_traps(payload.get("bearTraps")),
        )
        logger.info(
            "User %s set %s calendar pings in channel %s of guild %s from the web site",
            job.requested_by_user_id, len(saved.events), channel.id, guild.id,
        )
        roles = {role.id: role.name for role in getattr(guild, "roles", None) or ()}
        return {
            "saved": True,
            "events": list(saved.events),
            "channelId": str(saved.channel_id),
            "leadMinutes": saved.lead_minutes,
            "roleId": str(saved.role_id) if saved.role_id is not None else None,
            "pings": target_labels(saved.targets, roles),
            "warnings": [{"code": code, "message": message} for code, message in check.warnings],
        }
