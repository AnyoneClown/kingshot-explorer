"""The game pages of a server: calendar, KvK and rankings, for its own kingdom."""

from __future__ import annotations

import re

from fastapi import Request

from api.deps import server_router
from api.game_data import game_data, server_game_facts
from api.jobs import refused
from api.schemas import BoardOption, GameData
from services import game_snapshots
from services.leaderboard_service import BOARDS, BOARDS_BY_TYPE, DEFAULT_BOARD

member_routes = server_router()
routers = [member_routes]


@member_routes.get("/calendar", response_model=GameData)
async def server_calendar(request: Request):
    """The events of the server's kingdom this week and next (``/calendar``)."""
    kingdom, time_zone = await server_game_facts(request)
    key = game_snapshots.calendar_key(kingdom) if kingdom else None
    return await game_data(request, key, kingdom=kingdom, time_zone=time_zone)


@member_routes.get("/kvk", response_model=GameData)
async def server_kvk(request: Request):
    """The KvK record and history of the server's kingdom (``/kvk``)."""
    kingdom, time_zone = await server_game_facts(request)
    key = game_snapshots.kvk_key(kingdom) if kingdom else None
    return await game_data(request, key, kingdom=kingdom, time_zone=time_zone)


@member_routes.get("/kvk/{opponent}", response_model=GameData)
async def server_kvk_compare(opponent: str, request: Request):
    """The server's kingdom side by side with another one."""
    number = int(opponent) if re.fullmatch(r"[0-9]{1,5}", opponent) else None
    if not game_snapshots.valid_kingdom(number):
        return refused("Enter a kingdom number from 1 to 99999.", "invalid_kingdom")
    kingdom, time_zone = await server_game_facts(request)
    if kingdom and number == kingdom:
        return refused("Pick another kingdom than the server's own.", "same_kingdom")
    key = game_snapshots.compare_key(kingdom, number) if kingdom else None
    return await game_data(request, key, kingdom=kingdom, time_zone=time_zone)


@member_routes.get("/leaderboard", response_model=GameData)
async def server_leaderboard(request: Request, board: int = DEFAULT_BOARD.type, scope: str = "kingdom"):
    """A ranking (the top 100) of the server's kingdom, or with ``scope=all`` of all kingdoms."""
    if board not in BOARDS_BY_TYPE or scope not in ("kingdom", "all"):
        return refused("This ranking does not exist.", "invalid_board")
    kingdom, time_zone = await server_game_facts(request)
    if scope == "all":
        key = game_snapshots.board_key(board, None)
    else:
        key = game_snapshots.board_key(board, kingdom) if kingdom else None
    answer = await game_data(request, key, kingdom=kingdom, time_zone=time_zone)
    answer.boards = [BoardOption(type=item.type, name=item.name, alliance=item.alliance) for item in BOARDS]
    return answer
