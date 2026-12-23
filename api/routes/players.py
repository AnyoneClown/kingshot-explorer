"""Game accounts on the gift-code list: the visitor's own, a server's, and every one for owners.

The same reads and changes sit behind the three kinds of address; the address decides the
``View`` (api/deps.py).
"""

from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response

from api import actions, queries
from api.access import View
from api.deps import (
    manager_router,
    own_view,
    owner_only,
    owner_router,
    owner_view,
    server_ref,
    server_router,
    server_view,
    signed_in,
    visitor_router,
)
from api.game_data import game_data, server_game_facts
from api.jobs import ask_bot, catch_up, job_queue, job_view, not_queued
from api.reads import id_or_404, page_offset, page_size, read
from api.schemas import (
    AddPlayers,
    AllianceImport,
    AllianceLookup,
    BulkChange,
    BulkResult,
    GameData,
    JobView,
    MovePlayers,
    MoveResult,
    PlayerChange,
    PlayerDetail,
    PlayerList,
    PlayerRow,
)
from services import game_snapshots
from services.player_registry_service import PlayerRegistryService
from services.site_jobs import IMPORT_ALLIANCE, LIST_ALLIANCES, JobRefused

visitor_routes = visitor_router()
member_routes = server_router()
manager_routes = manager_router()
owner_routes = owner_router()
routers = [visitor_routes, member_routes, manager_routes, owner_routes]


def _registry(request: Request) -> PlayerRegistryService:
    state = request.app.state
    if state.registry is None:
        state.registry = PlayerRegistryService(
            state.db,
            operator_ids=state.auth.settings.admin_ids,
            server_limit=state.limits.max_players_per_server,
        )
    return state.registry

# --- the same reads and changes behind three kinds of address ----------------------------
# A server's (its accounts), the owner's (every account) and the visitor's own. The
# address decides the ``View``; what a view may return is decided in api/queries.py and
# what it may change in api/actions.py.


async def _players(request: Request, view: View, q, kingdom, state, sort, limit, offset, server="", mine=False):
    return await read(
        request,
        lambda session: queries.list_players(
            session,
            view,
            q=q.strip()[:100],
            kingdom=kingdom[:20],
            state=state,
            sort=sort,
            limit=page_size(limit),
            offset=page_offset(offset),
            server=server[:20],
            mine=mine,
        ),
    )


async def _change(request: Request, view: View, player_ids: list[str], action: str) -> BulkResult:
    visitor = signed_in(request)
    result = await actions.change_players(
        request.app.state.db, _registry(request), visitor, view, player_ids, action
    )
    if result.changed and action == actions.ENABLE:
        await catch_up(request, visitor)
    return result


async def _change_one(request: Request, view: View, player_id: str, action: str) -> None:
    """One account: not found is a 404, an account of someone else a 403."""
    result = await _change(request, view, [player_id[:255]], action)
    if result.not_found:
        raise HTTPException(status_code=404, detail="Not found")
    if result.refused:
        raise HTTPException(status_code=403, detail="You can change only the accounts you added")


async def _switch(request: Request, view: View, player_id: str, enabled: bool) -> PlayerRow:
    await _change_one(request, view, player_id, actions.ENABLE if enabled else actions.DISABLE)
    return await read(request, lambda session: queries.get_player_row(session, view, player_id))


@visitor_routes.get("/me/players", response_model=PlayerList)
async def my_players(
    request: Request, q: str = "", kingdom: str = "", state: str = "", sort: str = "created",
    limit: int = 50, offset: int = 0,
):
    """The accounts the visitor added, whichever server they belong to (or none)."""
    return await _players(request, own_view(request), q, kingdom, state, sort, limit, offset)


@visitor_routes.post("/me/players/bulk", response_model=BulkResult)
async def change_my_players(body: BulkChange, request: Request):
    """Switch or remove several of the visitor's own accounts, whichever server they are in."""
    return await _change(request, own_view(request), body.player_ids, body.action)


@visitor_routes.get("/me/players/{player_id}", response_model=PlayerDetail)
async def my_player(player_id: str, request: Request):
    view = own_view(request)
    return await read(request, lambda session: queries.get_player(session, view, player_id))


@visitor_routes.patch("/me/players/{player_id}", response_model=PlayerRow)
async def change_my_player(player_id: str, change: PlayerChange, request: Request):
    return await _switch(request, own_view(request), player_id, change.enabled)


@visitor_routes.delete("/me/players/{player_id}", status_code=204)
async def remove_my_player(player_id: str, request: Request):
    await _change_one(request, own_view(request), player_id, actions.REMOVE)
    return Response(status_code=204)


@member_routes.get("/players", response_model=PlayerList)
async def server_players(
    request: Request, q: str = "", kingdom: str = "", state: str = "", sort: str = "created",
    mine: bool = False, limit: int = 50, offset: int = 0,
):
    listing = await _players(request, server_view(request), q, kingdom, state, sort, limit, offset, mine=mine)
    listing.server = server_ref(request.state.server)
    return listing


@member_routes.post("/players", response_model=JobView, status_code=202)
async def add_server_players(body: AddPlayers, request: Request):
    """Add Governor IDs to this server's list. The bot does it (it looks each ID up in the
    game); the answer is the job to ask about until it is done."""
    try:
        job = await actions.queue_add_players(
            job_queue(request), signed_in(request), request.state.server.id, body.player_ids
        )
    except JobRefused as refusal:
        return not_queued(refusal)
    return job_view(job)


@member_routes.post("/players/bulk", response_model=BulkResult)
async def change_server_players(body: BulkChange, request: Request):
    return await _change(request, server_view(request), body.player_ids, body.action)


@member_routes.get("/players/{player_id}", response_model=PlayerDetail)
async def server_player(player_id: str, request: Request):
    view = server_view(request)
    return await read(request, lambda session: queries.get_player(session, view, player_id))


@member_routes.get("/players/{player_id}/history", response_model=GameData)
async def server_player_history(player_id: str, request: Request):
    """An account of this server over time: power and kills, and its last KvK preparations.

    The copy is one for every server, so the account is looked up on this server's list first.
    An account with nothing stored is ``error: "empty"``, not a 404: a 404 says it is not here.
    """
    view = server_view(request)
    if not game_snapshots.valid_player(player_id):
        raise HTTPException(status_code=404, detail="Not found")
    await read(request, lambda session: queries.get_player_row(session, view, player_id))
    kingdom, time_zone = await server_game_facts(request)
    return await game_data(request, game_snapshots.player_history_key(player_id), kingdom=kingdom, time_zone=time_zone)


@member_routes.patch("/players/{player_id}", response_model=PlayerRow)
async def change_server_player(player_id: str, change: PlayerChange, request: Request):
    return await _switch(request, server_view(request), player_id, change.enabled)


@member_routes.delete("/players/{player_id}", status_code=204)
async def remove_server_player(player_id: str, request: Request):
    await _change_one(request, server_view(request), player_id, actions.REMOVE)
    return Response(status_code=204)


@manager_routes.post("/alliances/lookup", response_model=JobView, status_code=202)
async def look_up_alliances(body: AllianceLookup, request: Request):
    """The alliances of a kingdom to choose from: the bot asks the game's data service."""
    return await ask_bot(request, LIST_ALLIANCES, {"kingdom": body.kingdom})


@manager_routes.post("/alliances/import", response_model=JobView, status_code=202)
async def import_alliance(body: AllianceImport, request: Request):
    """Put an alliance's members on the server's list: ``/giftadmin import``."""
    return await ask_bot(request, IMPORT_ALLIANCE, {"kingdom": body.kingdom, "alliance": body.alliance.strip()})


@owner_routes.get("/players", response_model=PlayerList)
async def players(
    request: Request, q: str = "", kingdom: str = "", state: str = "", sort: str = "created",
    server: str = "", limit: int = 50, offset: int = 0,
):
    """Every account. ``server`` narrows it to one server's (its id), to those added before
    servers were recorded (``none``) or to the public sign-up's (``public``)."""
    return await _players(request, owner_view(request), q, kingdom, state, sort, limit, offset, server=server)


@owner_routes.post("/players/bulk", response_model=BulkResult)
async def change_players(body: BulkChange, request: Request):
    return await _change(request, owner_view(request), body.player_ids, body.action)


@owner_routes.post("/players/move", response_model=MoveResult)
async def move_players(body: MovePlayers, request: Request):
    """Give accounts to a server, or to none: how accounts added before servers owned
    them get one. Nothing moves when the server has no room for all of them."""
    owner = owner_only(request)
    guild_id = None
    if body.server_id is not None:
        guild_id = id_or_404(body.server_id)
        if not await read(request, lambda session: queries.is_present_server(session, guild_id)):
            raise HTTPException(status_code=404, detail="Not found")
    outcome = await actions.move_players(_registry(request), owner, body.player_ids, guild_id)
    if outcome.room is not None:
        return JSONResponse(
            {
                "error": f"This server has room for {outcome.room} more account(s) added by members.",
                "room": outcome.room,
            },
            status_code=409,
        )
    if outcome.moved:
        # Accounts the server's limit left out before may be redeemed for now.
        await catch_up(request, owner)
    return MoveResult(moved=outcome.moved, not_found=outcome.missing)


@owner_routes.get("/players/{player_id}", response_model=PlayerDetail)
async def player(player_id: str, request: Request):
    view = owner_view(request)
    return await read(request, lambda session: queries.get_player(session, view, player_id))


@owner_routes.patch("/players/{player_id}", response_model=PlayerRow)
async def change_player(player_id: str, change: PlayerChange, request: Request):
    return await _switch(request, owner_view(request), player_id, change.enabled)


@owner_routes.delete("/players/{player_id}", status_code=204)
async def remove_player(player_id: str, request: Request):
    await _change_one(request, owner_view(request), player_id, actions.REMOVE)
    return Response(status_code=204)
