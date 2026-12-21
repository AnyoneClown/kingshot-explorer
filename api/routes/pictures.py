"""Pictures of players, people and servers, from the folder the bot fills (api/images.py)."""

from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse

from api import actions, images
from api.deps import signed_in, visitor_router
from api.reads import found, id_or_404
from api.schemas import Queued
from services.picture_store import PLAYERS, SERVERS, USERS

visitor_routes = visitor_router()
routers = [visitor_routes]


def _picture(request: Request, kind: str, owner: str, version: str) -> FileResponse:
    """A picture from the folder the bot fills; 404 until it is there."""
    picture = request.app.state.pictures.find(kind, owner, version)
    if picture is None:
        raise HTTPException(status_code=404, detail="No picture")
    path, media_type = picture
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": images.BROWSER_CACHE})


async def _sees_player(request: Request, player_id: str) -> None:
    """A player's pictures are not under a server: any server of the visitor that has the
    account, or the account being their own, lets them have it. Otherwise it is a 404.
    Answered from ``Access.pictures``: a page asks for dozens of photos at once."""
    user = signed_in(request)
    if user.is_owner:
        return
    if player_id not in (await request.app.state.access.pictures(request.app.state.db, user)).players:
        raise HTTPException(status_code=404, detail="Not found")


@visitor_routes.get("/players/{player_id}/photo", include_in_schema=False)
async def player_photo(player_id: str, request: Request, v: str = ""):
    await _sees_player(request, player_id[:255])
    return _picture(request, PLAYERS, player_id, v)


@visitor_routes.post("/players/{player_id}/photo-check", response_model=Queued)
async def player_photo_check(player_id: str, request: Request):
    """The page opened this player: the bot checks the in-game photo soon (at most once a day)."""
    await _sees_player(request, player_id[:255])
    queued = found(await actions.want_player_photo(request.app.state.db, player_id[:255]))
    return Queued(queued=queued)


@visitor_routes.get("/users/{user_id}/avatar", include_in_schema=False)
async def user_avatar_picture(user_id: str, request: Request, v: str = ""):
    """A Discord account's picture: their own for anyone, for a manager also of who added
    an account in a server they manage, for an owner everyone's."""
    user, number = signed_in(request), id_or_404(user_id)
    if not user.is_owner and number != user.id:
        if number not in (await request.app.state.access.pictures(request.app.state.db, user)).users:
            raise HTTPException(status_code=404, detail="Not found")
    return _picture(request, USERS, str(number), v)


@visitor_routes.get("/servers/{guild_id}/icon", include_in_schema=False)
async def server_icon(guild_id: str, request: Request, v: str = ""):
    number = id_or_404(guild_id)
    user = signed_in(request)
    # An owner also sees the icons of servers the bot has left (they stay in the logs).
    if not user.is_owner:
        found(await request.app.state.access.server(request.app.state.db, user, number))
    return _picture(request, SERVERS, str(number), v)
