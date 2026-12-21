"""Who is asking: the dependencies of the site's addresses and the ``View`` each one reads with.

Four kinds of address, each with its own router: any signed-in visitor's, a server's
people's, a server's managers' and the owners'.
"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, HTTPException, Request

from api import queries
from api.access import ServerAccess, View
from api.auth import SiteUser
from api.reads import found
from api.schemas import Limits, ServerRef
from services.server_roles import MEMBER, OWNER

SERVER_PREFIX = "/api/servers/{guild_id}"
LOCAL_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})
LOCAL_ADDRESSES = frozenset({"127.0.0.1", "::1"})


def through_cloudflare(request: Request) -> bool:
    """True for a request from the internet: Cloudflare's tunnel adds these headers to each one."""
    return "cf-connecting-ip" in request.headers or "cf-ray" in request.headers


def made_on_this_machine(request: Request) -> bool:
    """True for a request typed into a browser on this machine, never for one from the internet."""
    client = request.client.host if request.client else ""
    return not through_cloudflare(request) and client in LOCAL_ADDRESSES and request.url.hostname in LOCAL_NAMES

# --- who is asking ----------------------------------------------------------------------


def signed_in(request: Request) -> SiteUser:
    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in first")
    return user


def owner_only(request: Request) -> SiteUser:
    user = signed_in(request)
    if not user.is_owner:
        raise HTTPException(status_code=403, detail="Owners only")
    return user


def dashboard_only(request: Request) -> None:
    """The home dashboard (Homepage on the same machine): it sends a token, not a session.

    The token does not work from the internet. Every refusal is the one a visitor without a
    session gets anywhere, so the address does not tell that it takes a token.
    """
    token = request.app.state.auth.settings.dashboard_token
    scheme, _, given = request.headers.get("authorization", "").partition(" ")
    if (
        not token
        or through_cloudflare(request)
        or scheme.lower() != "bearer"
        or not hmac.compare_digest(given.strip().encode(), token.encode())
    ):
        raise HTTPException(status_code=401, detail="Sign in first")


async def in_server(guild_id: str, request: Request) -> ServerAccess:
    """The visitor in the server an address names.

    Someone who is not in it gets the answer of a server that does not exist, so the
    site does not tell which servers the bot is in.
    """
    user = signed_in(request)
    number = queries.parse_id(guild_id)
    server = None
    if number is not None:
        server = await request.app.state.access.server(request.app.state.db, user, number)
    request.state.server = found(server)
    return request.state.server


async def managers_only(server: ServerAccess = Depends(in_server)) -> ServerAccess:
    """A server's settings, reminders, alliance import and code re-runs are for its
    managers and the owners. A member knows the server is there, so the answer is a 403."""
    if not server.manages:
        raise HTTPException(status_code=403, detail="Managers only")
    return server


# --- a router for each kind of address -------------------------------------------------


def visitor_router() -> APIRouter:
    """For every signed-in visitor: who they are, their own accounts, pictures."""
    return APIRouter(prefix="/api", dependencies=[Depends(signed_in)])


def server_router() -> APIRouter:
    """A server, for the people in it."""
    return APIRouter(prefix=SERVER_PREFIX, dependencies=[Depends(in_server)])


def manager_router() -> APIRouter:
    """A server, for its managers.

    What changes Discord or needs the game goes to the bot as a job (202 and a JobView to ask
    about at ``jobs/{id}``); the bot checks the manager against the live server again. Forms
    are checked here first against what the bot wrote down, so a wrong field is answered at
    once (422) and the bot is not asked.
    """
    return APIRouter(prefix=SERVER_PREFIX, dependencies=[Depends(managers_only)])


def owner_router() -> APIRouter:
    """For owners: everything, across servers."""
    return APIRouter(prefix="/api", dependencies=[Depends(owner_only)])


def dashboard_router() -> APIRouter:
    """For the home dashboard: totals only."""
    return APIRouter(prefix="/api", dependencies=[Depends(dashboard_only)])


def server_view(request: Request) -> View:
    """Reads and changes of a server address: that server's accounts, as the visitor's role there."""
    server: ServerAccess = request.state.server
    return View(signed_in(request).id, server.role, guild_id=server.id)


def owner_view(request: Request) -> View:
    return View(owner_only(request).id, OWNER)


def own_view(request: Request) -> View:
    """The accounts the visitor added, in any server or none."""
    user = signed_in(request)
    return View(user.id, OWNER if user.is_owner else MEMBER, own_only=True)


def server_ref(server: ServerAccess) -> ServerRef:
    return ServerRef(id=server.id, name=server.name, icon_hash=server.icon_hash, role=server.role)


def list_limits(request: Request) -> Limits:
    limits = request.app.state.limits
    return Limits(max_owned=limits.max_self_registered, server_limit=limits.max_players_per_server)
