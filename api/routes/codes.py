"""Gift codes and their redemptions, and running a code again for a server."""

from __future__ import annotations

from fastapi import Request

from api import queries
from api.access import View
from api.deps import (
    manager_router,
    owner_router,
    owner_view,
    server_router,
    server_view,
    signed_in,
)
from api.jobs import ask_bot, refused
from api.reads import page_offset, page_size, read
from api.schemas import CodeDetail, CodeRow, JobView, RedemptionList, RerunState
from services.site_jobs import RERUN_CODE

member_routes = server_router()
manager_routes = manager_router()
owner_routes = owner_router()
routers = [member_routes, manager_routes, owner_routes]


async def _redemptions(request: Request, view: View, code, player, result, error, limit, offset, mine=False):
    return await read(
        request,
        lambda session: queries.list_redemptions(
            session,
            view,
            code=code.strip()[:100],
            player=player.strip()[:100],
            result=result,
            error=error[:100],
            mine=mine,
            limit=page_size(limit),
            offset=page_offset(offset),
        ),
    )


@member_routes.get("/codes", response_model=list[CodeRow])
async def server_codes(request: Request):
    view = server_view(request)
    return await read(request, lambda session: queries.list_codes(session, view))


@member_routes.get("/codes/{code}", response_model=CodeDetail)
async def server_code(code: str, request: Request):
    view = server_view(request)
    return await read(request, lambda session: queries.get_code(session, view, code))


@member_routes.get("/redemptions", response_model=RedemptionList)
async def server_redemptions(
    request: Request, code: str = "", player: str = "", result: str = "", error: str = "",
    mine: bool = False, limit: int = 50, offset: int = 0,
):
    """The log of this server's accounts; ``mine``: only the accounts the visitor added."""
    return await _redemptions(request, server_view(request), code, player, result, error, limit, offset, mine)


@manager_routes.get("/codes/{code}/rerun", response_model=RerunState)
async def code_rerun_state(code: str, request: Request):
    """Whether this code may be run again now, and when the next run is allowed."""
    guild_id, is_owner = request.state.server.id, signed_in(request).is_owner
    return await read(
        request, lambda session: queries.get_rerun_state(session, code[:255], guild_id, is_owner=is_owner)
    )


@manager_routes.post("/codes/{code}/rerun", response_model=JobView, status_code=202)
async def rerun_code(code: str, request: Request):
    """Run a code the bot has again for this server's accounts that do not have it."""
    guild_id, is_owner = request.state.server.id, signed_in(request).is_owner
    state = await read(
        request, lambda session: queries.get_rerun_state(session, code[:255], guild_id, is_owner=is_owner)
    )
    if state.next_rerun_at is not None:
        return refused(
            "This code was run again less than an hour ago.",
            "too_soon",
            409,
            nextRerunAt=state.next_rerun_at.isoformat(),
        )
    return await ask_bot(request, RERUN_CODE, {"code": state.code})


@owner_routes.get("/codes", response_model=list[CodeRow])
async def codes(request: Request):
    view = owner_view(request)
    return await read(request, lambda session: queries.list_codes(session, view))


@owner_routes.get("/codes/{code}", response_model=CodeDetail)
async def code_detail(code: str, request: Request):
    view = owner_view(request)
    return await read(request, lambda session: queries.get_code(session, view, code))


@owner_routes.get("/redemptions", response_model=RedemptionList)
async def redemptions(
    request: Request, code: str = "", player: str = "", result: str = "", error: str = "",
    mine: bool = False, limit: int = 50, offset: int = 0,
):
    return await _redemptions(request, owner_view(request), code, player, result, error, limit, offset, mine)
