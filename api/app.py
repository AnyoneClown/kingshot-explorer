"""The web site's backend: sign-in, a JSON API and the built site itself.

Run it with ``uvicorn api.app:create_app --factory --port 8100``.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import mimetypes
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, UTC
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from api import actions, images, queries
from api.cache import Kept
from api.access import Access, ServerAccess, View
from api.auth import AuthSettings, DiscordAuth, SignInFailed, SiteUser
from api.schemas import (
    AddPlayers,
    AllianceImport,
    AllianceLookup,
    BoardOption,
    BulkChange,
    BearTrapRow,
    CalendarPings,
    CalendarPingsChange,
    BulkResult,
    CodeDetail,
    CodeRow,
    Dashboard,
    EventChoiceRow,
    GameData,
    GuildDetail,
    GuildRow,
    JobView,
    Limits,
    Me,
    MovePlayers,
    MoveResult,
    NewReminder,
    Overview,
    PlayerChange,
    PlayerDetail,
    PlayerList,
    PlayerRow,
    PublicSignup,
    PublicSignupChange,
    PublicSignupSettings,
    Queued,
    RedemptionList,
    ReminderEdit,
    ReminderRow,
    RerunState,
    SearchResults,
    ServerOverview,
    ServerRef,
    ServerReminder,
    ServerReminders,
    ServerSettings,
    SettingsChange,
    TranslationRow,
    UserDetail,
    UserRow,
    user_avatar,
)
from config.logging_config import setup_logging
from db.session import DatabaseManager, read_with_retry
from services.leases import connect as connect_redis
from services import game_snapshots
from services.calendar_ping_service import (
    BEAR_TRAPS,
    DEFAULT_LEAD,
    LEAD_CHOICES,
    BearTrapTooFar,
    check_events,
    event_choices,
    parse_bear_trap_time,
    target_labels,
)
from services.leaderboard_service import BOARDS, BOARDS_BY_TYPE, DEFAULT_BOARD
from services.picture_store import PLAYERS, SERVERS, USERS
from services.player_registry_service import PlayerRegistryService
from services import public_signup
from services.public_signup import PublicSignupRules
from services.reminder_rules import ReminderProblem, check_reminder, split_when
from services.server_roles import MEMBER, OWNER
from services.server_settings import SETTING_FIELDS, plan_settings_change
from services.site_jobs import (
    ADD_PUBLIC_PLAYERS,
    CANCEL_REMINDER,
    GAME_REFRESH,
    IMPORT_ALLIANCE,
    LIST_ALLIANCES,
    MANAGER_KINDS,
    RERUN_CODE,
    SAVE_CALENDAR_PINGS,
    SAVE_REMINDER,
    UPDATE_SETTINGS,
    Job,
    JobRefused,
    SiteJobQueue,
)

# Python 3.12's own table has no .webp; with nosniff a picture must be sent as one.
mimetypes.add_type("image/webp", ".webp")

logger = logging.getLogger(__name__)

DEFAULT_SITE_DIR = Path(__file__).resolve().parent.parent / "web" / "dist"

CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "font-src 'self'",
        "connect-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "form-action 'self'",
    ]
)
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
}
LOCAL_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})
LOCAL_ADDRESSES = frozenset({"127.0.0.1", "::1"})
# Open to anyone: says only that the process is up, for the container's health check.
HEALTH_PATH = "/healthz"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Browsers keep to HTTPS for a year once they have seen the site over it.
STRICT_TRANSPORT = "max-age=31536000"
# A request slower than this is logged even when it only reads.
SLOW_REQUEST_SECONDS = 2.0
# The deepest page of a list: past it, narrow the list with a filter instead.
MAX_OFFSET = 10_000
# Pictures are files a page asks for by the dozen and the browser caches: not rate limited.
PICTURE_PATH = re.compile(r"^/api/(players/[^/]+/photo|users/[^/]+/avatar|servers/[^/]+/icon)$")
# How long a server's kingdom and time zone are kept in memory (api/cache.py). A change made
# on the site forgets them at once; one made with /settings in Discord shows within this.
GAME_FACTS_SECONDS = 30.0
# How long the home dashboard's numbers are kept: it asks every few minutes from every open tab.
DASHBOARD_SECONDS = 300.0
# The owners' overview, the same for every owner (api/cache.py), and how long it is kept.
OVERVIEW = ("overview",)
OVERVIEW_SECONDS = 30.0
# The largest request a page of the site sends is a list of player IDs, a few kilobytes.
MAX_BODY_BYTES = 64 * 1024
# The longest a fresh copy of game data is kept in memory; never past the moment it goes stale.
SNAPSHOT_SECONDS = 60.0
# Connections of the site's read pool kept open: a page's reads run at once (api/queries.py),
# twelve for the largest page (an owner's view of one server). A connection opened past it
# costs about a second (db/session.py).
READ_POOL_SIZE = 12
# Answers smaller than this go out as they are. Starlette leaves pictures and fonts alone.
GZIP_MINIMUM_BYTES = 1000
# Why a job was not queued (services/site_jobs.py), in words for the page.
JOB_REFUSALS = {
    "too_many_own": "You already have requests waiting for the bot. Wait until they are done.",
    "too_many": "The bot is busy with other requests. Try again in a minute.",
}


class RateLimiter:
    """A token bucket per visitor: ``burst`` requests at once, then ``per_second`` on average.

    Enough for anyone reading the site, too little to copy it out page by page. Buckets are
    kept in memory (one process serves the site) for the ``max_visitors`` most recent visitors.
    """

    def __init__(self, burst: int = 60, per_second: float = 2.0, max_visitors: int = 10_000, clock=time.monotonic):
        self.burst, self.per_second, self.max_visitors, self._clock = burst, per_second, max_visitors, clock
        self._buckets: dict[str, tuple[float, float]] = {}

    def wait(self, visitor: str) -> float:
        """0 when the request may go ahead; otherwise the seconds until it may."""
        now = self._clock()
        tokens, last = self._buckets.pop(visitor, (float(self.burst), now))
        tokens = min(float(self.burst), tokens + (now - last) * self.per_second)
        allowed = tokens >= 1
        self._buckets[visitor] = (tokens - 1 if allowed else tokens, now)
        while len(self._buckets) > self.max_visitors:
            # The least recently seen visitor; a dict keeps the order of insertion.
            self._buckets.pop(next(iter(self._buckets)))
        return 0.0 if allowed else (1 - tokens) / self.per_second


def _visitor(request: Request) -> str:
    """Who a request counts against: a signed-in account, or the address it came from."""
    user = getattr(request.state, "user", None)
    if user is not None:
        return f"user:{user.id}"
    # Behind the Cloudflare tunnel every request comes from cloudflared on this machine;
    # Cloudflare names the real address (only the tunnel can reach the port).
    address = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "")
    return f"address:{address}"


def _through_cloudflare(request: Request) -> bool:
    """True for a request from the internet: Cloudflare's tunnel adds these headers to each one."""
    return "cf-connecting-ip" in request.headers or "cf-ray" in request.headers


def _made_on_this_machine(request: Request) -> bool:
    """True for a request typed into a browser on this machine, never for one from the internet."""
    client = request.client.host if request.client else ""
    return not _through_cloudflare(request) and client in LOCAL_ADDRESSES and request.url.hostname in LOCAL_NAMES


def _from_this_site(request: Request) -> bool:
    """True when the page that sent the request is this site itself (browsers state it in Origin)."""
    origin = request.headers.get("origin")
    return bool(origin) and urlsplit(origin).netloc == request.headers.get("host")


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
        or _through_cloudflare(request)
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
    request.state.server = _found(server)
    return request.state.server


async def managers_only(server: ServerAccess = Depends(in_server)) -> ServerAccess:
    """A server's settings, reminders, alliance import and code re-runs are for its
    managers and the owners. A member knows the server is there, so the answer is a 403."""
    if not server.manages:
        raise HTTPException(status_code=403, detail="Managers only")
    return server


def _server_view(request: Request) -> View:
    """Reads and changes of a server address: that server's accounts, as the visitor's role there."""
    server: ServerAccess = request.state.server
    return View(signed_in(request).id, server.role, guild_id=server.id)


def _owner_view(request: Request) -> View:
    return View(owner_only(request).id, OWNER)


def _own_view(request: Request) -> View:
    """The accounts the visitor added, in any server or none."""
    user = signed_in(request)
    return View(user.id, OWNER if user.is_owner else MEMBER, own_only=True)


async def _read(request: Request, load):
    """Run one read against the database; what it does not find is a 404.

    Reads use the autocommit pool (``DatabaseManager.read_session``) and are tried once more
    when the connection they got turns out to be dead.
    """
    db = request.app.state.db

    async def run(session):
        if getattr(db, "parallel_reads", False):
            session.info[queries.PARALLEL] = db
        return await load(session)

    return _found(await read_with_retry(db, run))


def _found(value):
    if value is None:
        raise HTTPException(status_code=404, detail="Not found")
    return value


def _id(value: str) -> int:
    return _found(queries.parse_id(value))


def _page_size(limit: int) -> int:
    return min(max(limit, 1), 200)


def _offset(offset: int) -> int:
    return min(max(offset, 0), MAX_OFFSET)


def _picture(request: Request, kind: str, owner: str, version: str) -> FileResponse:
    """A picture from the folder the bot fills; 404 until it is there."""
    found = request.app.state.pictures.find(kind, owner, version)
    if found is None:
        raise HTTPException(status_code=404, detail="No picture")
    path, media_type = found
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": images.BROWSER_CACHE})


def _registry(request: Request) -> PlayerRegistryService:
    state = request.app.state
    if state.registry is None:
        state.registry = PlayerRegistryService(
            state.db,
            operator_ids=state.auth.settings.admin_ids,
            server_limit=state.limits.max_players_per_server,
        )
    return state.registry


class QueueUnavailable(Exception):
    """The jobs cannot be reached: ``REDIS_URL`` is not set, or Redis does not answer."""


def _jobs(request: Request) -> SiteJobQueue:
    """The jobs for the bot and the worker, in Redis (``REDIS_URL``)."""
    state = request.app.state
    if state.jobs is None:
        url = os.environ.get("REDIS_URL")
        if not url:
            logger.error("REDIS_URL is not set: the site cannot hand work to the bot")
            raise QueueUnavailable()
        state.redis = connect_redis(url)
        state.jobs = SiteJobQueue(state.redis)
    return state.jobs


async def _catch_up(request: Request, visitor: SiteUser) -> None:
    """Ask for the active codes for accounts just switched on; never fails the change itself."""
    try:
        jobs = _jobs(request)
    except QueueUnavailable:
        return
    await actions.queue_catch_up(jobs, visitor)


def _limits(request: Request) -> Limits:
    limits = request.app.state.limits
    return Limits(max_owned=limits.max_self_registered, server_limit=limits.max_players_per_server)


def _server_ref(server: ServerAccess) -> ServerRef:
    return ServerRef(id=server.id, name=server.name, icon_hash=server.icon_hash, role=server.role)


# --- the same reads and changes behind three kinds of address ----------------------------
# A server's (its accounts), the owner's (every account) and the visitor's own. The
# address decides the ``View``; what a view may return is decided in api/queries.py and
# what it may change in api/actions.py.


async def _players(request: Request, view: View, q, kingdom, state, sort, limit, offset, server="", mine=False):
    return await _read(
        request,
        lambda session: queries.list_players(
            session,
            view,
            q=q.strip()[:100],
            kingdom=kingdom[:20],
            state=state,
            sort=sort,
            limit=_page_size(limit),
            offset=_offset(offset),
            server=server[:20],
            mine=mine,
        ),
    )


async def _redemptions(request: Request, view: View, code, player, result, error, limit, offset, mine=False):
    return await _read(
        request,
        lambda session: queries.list_redemptions(
            session,
            view,
            code=code.strip()[:100],
            player=player.strip()[:100],
            result=result,
            error=error[:100],
            mine=mine,
            limit=_page_size(limit),
            offset=_offset(offset),
        ),
    )


async def _search(request: Request, view: View, q: str):
    term = q.strip()[:80]
    if len(term) < 2:
        return SearchResults(users=[], players=[], codes=[], guilds=[])
    return await _read(request, lambda session: queries.search(session, view, term))


async def _change(request: Request, view: View, player_ids: list[str], action: str) -> BulkResult:
    visitor = signed_in(request)
    result = await actions.change_players(
        request.app.state.db, _registry(request), visitor, view, player_ids, action
    )
    if result.changed and action == actions.ENABLE:
        await _catch_up(request, visitor)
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
    return await _read(request, lambda session: queries.get_player_row(session, view, player_id))


# --- for every signed-in visitor: who they are, their own accounts, pictures -------------

router = APIRouter(prefix="/api", dependencies=[Depends(signed_in)])


@router.get("/me", response_model=Me)
async def me(request: Request):
    user = signed_in(request)

    async def load(session):
        return await queries.together(
            session,
            lambda own: queries.user_avatar_hash(own, user.id),
            public_signup.read_state,
            lambda own: queries.count_owned(own, user.id),
        )

    # Every page asks for this first: the reads and the visitor's servers all at once.
    servers, (avatar_hash, state, owned) = await asyncio.gather(
        request.app.state.access.servers(request.app.state.db, user), _read(request, load)
    )
    return Me(
        id=user.id,
        name=user.name,
        avatar=user_avatar(user.id, avatar_hash),
        is_owner=user.is_owner,
        servers=[_server_ref(server) for server in servers],
        limits=_limits(request),
        public_signup=_public_signup(request, user, state, owned),
    )


def _public_signup(request: Request, user: SiteUser, state, owned: int) -> PublicSignup:
    """The public sign-up as it is for this visitor; an owner is held to none of its rules."""
    rules: PublicSignupRules = request.app.state.public_rules
    can_add = user.is_owner or (
        state.open and rules.account_old_enough(user.id) and owned < rules.max_accounts
    )
    return PublicSignup(
        open=state.open,
        redeem=state.redeem,
        max_accounts=rules.max_accounts,
        min_account_days=rules.min_account_days,
        min_castle_level=rules.min_castle_level,
        owned=owned,
        account_allowed_from=rules.account_allowed_from(user.id),
        can_add=can_add,
    )


@router.post("/me/players", response_model=JobView, status_code=202)
async def add_my_players(body: AddPlayers, request: Request):
    """Add the visitor's own Governor IDs without a server: the public sign-up
    (services/public_signup.py). The bot looks them up in the game, as for a server."""
    user = signed_in(request)
    rules: PublicSignupRules = request.app.state.public_rules
    if not user.is_owner:
        state = await _read(request, public_signup.read_state)
        if not state.open:
            return _refused("The public sign-up is closed right now. Try again later.", "signup_closed", 403)
        if not rules.account_old_enough(user.id):
            return _refused(
                f"Your Discord account must be at least {rules.min_account_days} days old to sign up.",
                "account_too_new",
                403,
                allowedFrom=rules.account_allowed_from(user.id).isoformat(),
            )
    try:
        job = await actions.ask_bot(_jobs(request), ADD_PUBLIC_PLAYERS, user, None, {"playerIds": list(dict.fromkeys(body.player_ids))})
    except JobRefused as refusal:
        return _not_queued(refusal)
    return _job_view(job)


@router.get("/me/jobs/{job_id}", response_model=JobView)
async def my_job(job_id: str, request: Request):
    """A request of the visitor's own that belongs to no server (the public sign-up's)."""
    user = signed_in(request)
    job = _found(await _jobs(request).get(_id(job_id)))
    if job.guild_id is not None or job.kind != ADD_PUBLIC_PLAYERS or job.requested_by_user_id != user.id:
        raise HTTPException(status_code=404, detail="Not found")
    return _job_view(job)


@router.get("/me/players", response_model=PlayerList)
async def my_players(
    request: Request, q: str = "", kingdom: str = "", state: str = "", sort: str = "created",
    limit: int = 50, offset: int = 0,
):
    """The accounts the visitor added, whichever server they belong to (or none)."""
    return await _players(request, _own_view(request), q, kingdom, state, sort, limit, offset)


@router.post("/me/players/bulk", response_model=BulkResult)
async def change_my_players(body: BulkChange, request: Request):
    """Switch or remove several of the visitor's own accounts, whichever server they are in."""
    return await _change(request, _own_view(request), body.player_ids, body.action)


@router.get("/me/players/{player_id}", response_model=PlayerDetail)
async def my_player(player_id: str, request: Request):
    view = _own_view(request)
    return await _read(request, lambda session: queries.get_player(session, view, player_id))


@router.patch("/me/players/{player_id}", response_model=PlayerRow)
async def change_my_player(player_id: str, change: PlayerChange, request: Request):
    return await _switch(request, _own_view(request), player_id, change.enabled)


@router.delete("/me/players/{player_id}", status_code=204)
async def remove_my_player(player_id: str, request: Request):
    await _change_one(request, _own_view(request), player_id, actions.REMOVE)
    return Response(status_code=204)


async def _sees_player(request: Request, player_id: str) -> None:
    """A player's pictures are not under a server: any server of the visitor that has the
    account, or the account being their own, lets them have it. Otherwise it is a 404.
    Answered from ``Access.pictures``: a page asks for dozens of photos at once."""
    user = signed_in(request)
    if user.is_owner:
        return
    if player_id not in (await request.app.state.access.pictures(request.app.state.db, user)).players:
        raise HTTPException(status_code=404, detail="Not found")


@router.get("/players/{player_id}/photo", include_in_schema=False)
async def player_photo(player_id: str, request: Request, v: str = ""):
    await _sees_player(request, player_id[:255])
    return _picture(request, PLAYERS, player_id, v)


@router.post("/players/{player_id}/photo-check", response_model=Queued)
async def player_photo_check(player_id: str, request: Request):
    """The page opened this player: the bot checks the in-game photo soon (at most once a day)."""
    await _sees_player(request, player_id[:255])
    queued = _found(await actions.want_player_photo(request.app.state.db, player_id[:255]))
    return Queued(queued=queued)


@router.get("/users/{user_id}/avatar", include_in_schema=False)
async def user_avatar_picture(user_id: str, request: Request, v: str = ""):
    """A Discord account's picture: their own for anyone, for a manager also of who added
    an account in a server they manage, for an owner everyone's."""
    user, number = signed_in(request), _id(user_id)
    if not user.is_owner and number != user.id:
        if number not in (await request.app.state.access.pictures(request.app.state.db, user)).users:
            raise HTTPException(status_code=404, detail="Not found")
    return _picture(request, USERS, str(number), v)


@router.get("/servers/{guild_id}/icon", include_in_schema=False)
async def server_icon(guild_id: str, request: Request, v: str = ""):
    number = _id(guild_id)
    user = signed_in(request)
    # An owner also sees the icons of servers the bot has left (they stay in the logs).
    if not user.is_owner:
        _found(await request.app.state.access.server(request.app.state.db, user, number))
    return _picture(request, SERVERS, str(number), v)


# --- a server, for the people in it -----------------------------------------------------

server_router = APIRouter(prefix="/api/servers/{guild_id}", dependencies=[Depends(in_server)])


@server_router.get("/overview", response_model=ServerOverview)
async def server_overview(request: Request):
    view = _server_view(request)
    operators = request.app.state.auth.settings.admin_ids
    # The server's managers are told which settings are still missing; members are not.
    manages = request.state.server.manages
    totals, by_day, recent_codes, setup = await _read(
        request,
        lambda session: queries.get_server_overview(session, view, operator_ids=operators, with_setup=manages),
    )
    return ServerOverview(
        server=_server_ref(request.state.server),
        limits=_limits(request),
        totals=totals,
        redemptions_by_day=by_day,
        recent_codes=recent_codes,
        setup=setup,
    )


@server_router.get("/players", response_model=PlayerList)
async def server_players(
    request: Request, q: str = "", kingdom: str = "", state: str = "", sort: str = "created",
    mine: bool = False, limit: int = 50, offset: int = 0,
):
    listing = await _players(request, _server_view(request), q, kingdom, state, sort, limit, offset, mine=mine)
    listing.server = _server_ref(request.state.server)
    return listing


@server_router.post("/players", response_model=JobView, status_code=202)
async def add_server_players(body: AddPlayers, request: Request):
    """Add Governor IDs to this server's list. The bot does it (it looks each ID up in the
    game); the answer is the job to ask about until it is done."""
    try:
        job = await actions.queue_add_players(
            _jobs(request), signed_in(request), request.state.server.id, body.player_ids
        )
    except JobRefused as refusal:
        return _not_queued(refusal)
    return _job_view(job)


@server_router.post("/players/bulk", response_model=BulkResult)
async def change_server_players(body: BulkChange, request: Request):
    return await _change(request, _server_view(request), body.player_ids, body.action)


@server_router.get("/players/{player_id}", response_model=PlayerDetail)
async def server_player(player_id: str, request: Request):
    view = _server_view(request)
    return await _read(request, lambda session: queries.get_player(session, view, player_id))


@server_router.patch("/players/{player_id}", response_model=PlayerRow)
async def change_server_player(player_id: str, change: PlayerChange, request: Request):
    return await _switch(request, _server_view(request), player_id, change.enabled)


@server_router.delete("/players/{player_id}", status_code=204)
async def remove_server_player(player_id: str, request: Request):
    await _change_one(request, _server_view(request), player_id, actions.REMOVE)
    return Response(status_code=204)


@server_router.get("/codes", response_model=list[CodeRow])
async def server_codes(request: Request):
    view = _server_view(request)
    return await _read(request, lambda session: queries.list_codes(session, view))


@server_router.get("/codes/{code}", response_model=CodeDetail)
async def server_code(code: str, request: Request):
    view = _server_view(request)
    return await _read(request, lambda session: queries.get_code(session, view, code))


@server_router.get("/redemptions", response_model=RedemptionList)
async def server_redemptions(
    request: Request, code: str = "", player: str = "", result: str = "", error: str = "",
    mine: bool = False, limit: int = 50, offset: int = 0,
):
    """The log of this server's accounts; ``mine``: only the accounts the visitor added."""
    return await _redemptions(request, _server_view(request), code, player, result, error, limit, offset, mine)


@server_router.get("/search", response_model=SearchResults)
async def server_search(request: Request, q: str = ""):
    return await _search(request, _server_view(request), q)


def _job_view(job: Job) -> JobView:
    return JobView(
        id=job.id, kind=job.kind, status=job.status, progress=job.progress if job.status == "running" else None,
        result=job.result, error=job.error, message=job.message,
        created_at=job.created_at, started_at=job.started_at, finished_at=job.finished_at,
    )


def _not_queued(refusal: JobRefused) -> JSONResponse:
    return JSONResponse(
        {"error": JOB_REFUSALS.get(refusal.code, "Try again in a minute."), "code": refusal.code},
        status_code=429,
        headers={"Retry-After": "15"},
    )


def _refused(message: str, code: str, status_code: int = 422, **more) -> JSONResponse:
    """A form the bot need not be asked about: the same ``code`` the job would fail with."""
    return JSONResponse({"error": message, "code": code, **more}, status_code=status_code)


async def _ask_bot(request: Request, kind: str, payload: dict):
    """Queue a manager's request for the bot; the answer is the job to ask about."""
    try:
        job = await actions.ask_bot(_jobs(request), kind, signed_in(request), request.state.server.id, payload)
    except JobRefused as refusal:
        return _not_queued(refusal)
    return _job_view(job)


@server_router.get("/jobs/{job_id}", response_model=JobView)
async def server_job(job_id: str, request: Request):
    """A job this visitor asked for in this server (an owner: anyone's).

    What a manager asked for is read by a manager: someone who has stopped managing the
    server since gets the same 403 as from the address that queued it.
    """
    user = signed_in(request)
    server: ServerAccess = request.state.server
    job = _found(await _jobs(request).get(_id(job_id)))
    if job.guild_id != server.id or (job.requested_by_user_id != user.id and not user.is_owner):
        raise HTTPException(status_code=404, detail="Not found")
    if job.kind in MANAGER_KINDS and not server.manages:
        raise HTTPException(status_code=403, detail="Managers only")
    if job.kind == UPDATE_SETTINGS and job.status == "done":
        # The kingdom or the time zone may have changed: the game pages read them again.
        request.app.state.kept.forget(("facts", server.id))
    return _job_view(job)


# --- a server, for its managers ---------------------------------------------------------
# What changes Discord or needs the game goes to the bot as a job (202 and a JobView to ask
# about at ``jobs/{id}``); the bot checks the manager against the live server again. Forms
# are checked here first against what the bot wrote down, so a wrong field is answered at
# once (422) and the bot is not asked.

manager_router = APIRouter(prefix="/api/servers/{guild_id}", dependencies=[Depends(managers_only)])

# Ids in a form that name nothing: checked like an id that is not the server's.
_NO_SUCH_ID = -1
_ID_SETTINGS = ("gift_code_channel_id", "calendar_channel_id", "update_news_channel_id", "manager_role_id")
# Settings that are not taken away, only changed: null is the same as not sent.
_VALUE_SETTINGS = ("update_news_enabled", "translation_languages", "time_zone", "ai_replies")


def _requested_settings(body: SettingsChange) -> dict:
    """The fields a settings form sent, as ``services.server_settings`` names and takes them."""
    requested = {}
    for name in body.model_fields_set:
        value = getattr(body, name)
        if name in _ID_SETTINGS and value is not None:
            number = queries.parse_id(value)
            value = _NO_SUCH_ID if number is None else number
        if value is None and name in _VALUE_SETTINGS:
            continue
        requested[name] = value
    return requested


@manager_router.get("/settings", response_model=ServerSettings)
async def server_settings(request: Request):
    server: ServerAccess = request.state.server
    return await _read(
        request,
        lambda session: queries.get_server_settings(
            session, server.id, can_change_manager_role=server.manages_server
        ),
    )


@manager_router.patch("/settings", response_model=JobView, status_code=202)
async def change_server_settings(body: SettingsChange, request: Request):
    """Change what ``/settings`` changes in Discord. The bot saves it, so its own copy of
    the settings is current at once."""
    server: ServerAccess = request.state.server
    requested = _requested_settings(body)
    if not requested:
        return _refused("Nothing to change.", "nothing_to_change")

    async def check(session):
        current, facts = await queries.together(
            session,
            lambda own: queries.get_stored_settings(own, server.id),
            lambda own: queries.get_server_facts(own, server.id, may_change_manager_role=server.manages_server),
        )
        return plan_settings_change(requested, current=current, facts=facts)

    plan = await _read(request, check)
    if plan.problems:
        return _refused(
            plan.problems[0].message,
            "invalid_settings",
            problems=[
                {"field": SETTING_FIELDS[problem.field], "code": problem.code, "message": problem.message}
                for problem in plan.problems
            ],
        )
    return await _ask_bot(request, UPDATE_SETTINGS, {"changes": requested})


@manager_router.get("/reminders", response_model=ServerReminders)
async def server_reminders(request: Request, state: str = "active"):
    """The server's reminders: the active ones, or with ``state=all`` the finished ones too."""
    guild_id = request.state.server.id
    return await _read(
        request, lambda session: queries.list_server_reminders(session, guild_id, active_only=state != "all")
    )


@manager_router.get("/reminders/{reminder_id}", response_model=ServerReminder)
async def server_reminder(reminder_id: str, request: Request):
    guild_id, number = request.state.server.id, _id(reminder_id)
    return await _read(request, lambda session: queries.get_server_reminder(session, guild_id, number))


def _reminder_problem(message: str, repeat: int | None, when: str | None, time_zone: str, keep_time=None):
    """Why a reminder form cannot be saved (a 422), or None. The bot checks it again."""
    date, clock = split_when(when)
    try:
        check_reminder(message, repeat, date=date, time=clock, time_zone=time_zone, keep_time=keep_time)
    except ReminderProblem as problem:
        return _refused(str(problem), problem.code)
    return None


@manager_router.post("/reminders", response_model=JobView, status_code=202)
async def create_server_reminder(body: NewReminder, request: Request):
    """Schedule a reminder in one of the server's channels. The bot saves it after it has
    checked what the author may do in that channel."""
    guild_id = request.state.server.id
    channel_id = queries.parse_id(body.channel_id)

    async def is_channel(session) -> bool:
        return channel_id is not None and await queries.is_text_channel_of(session, guild_id, channel_id)

    async def load(session):
        return await queries.together(session, is_channel, lambda own: queries.get_time_zone(own, guild_id))

    known, time_zone = await _read(request, load)
    if not known:
        return _refused("Pick a text channel of this server.", "unknown_channel")
    problem = _reminder_problem(body.message, body.repeat_every_days, body.when, time_zone)
    if problem is not None:
        return problem
    return await _ask_bot(
        request,
        SAVE_REMINDER,
        {
            "reminderId": None,
            "channelId": channel_id,
            "when": body.when,
            "message": body.message,
            "repeatEveryDays": body.repeat_every_days,
            "preview": body.preview,
        },
    )


@manager_router.patch("/reminders/{reminder_id}", response_model=JobView, status_code=202)
async def change_server_reminder(reminder_id: str, body: ReminderEdit, request: Request):
    guild_id, number = request.state.server.id, _id(reminder_id)
    reminder = await _read(request, lambda session: queries.get_server_reminder(session, guild_id, number))
    if not reminder.is_active:
        return _refused("This reminder is no longer active.", "reminder_gone", 409)
    if reminder.from_calendar:
        return _refused("This ping follows the calendar: change it under Event pings.", "calendar_ping", 409)
    keep_time = reminder.reminder_time if not split_when(body.when)[0] else None
    problem = _reminder_problem(body.message, body.repeat_every_days, body.when, reminder.time_zone, keep_time)
    if problem is not None:
        return problem
    return await _ask_bot(
        request,
        SAVE_REMINDER,
        {
            "reminderId": number,
            "channelId": int(reminder.channel_id),
            "when": body.when,
            "message": body.message,
            "repeatEveryDays": body.repeat_every_days,
            "preview": body.preview,
        },
    )


@manager_router.post("/reminders/{reminder_id}/cancel", response_model=JobView, status_code=202)
async def cancel_server_reminder(reminder_id: str, request: Request):
    """Stop a reminder for good, as **Cancel** in ``/reminders`` does. The bot does it
    after it has checked what the manager may do in the reminder's channel, as for a change."""
    guild_id, number = request.state.server.id, _id(reminder_id)
    reminder = await _read(request, lambda session: queries.get_server_reminder(session, guild_id, number))
    if not reminder.is_active:
        return _refused("This reminder is no longer active.", "reminder_gone", 409)
    return await _ask_bot(request, CANCEL_REMINDER, {"reminderId": number, "channelId": int(reminder.channel_id)})


# --- game data: the calendar, KvK and rankings, for every member ----------------------
# The site does not ask the game: it serves the copy the bot saved and, when that is
# missing or old, asks the bot for a new one (a ``game.refresh`` job). The page shows what
# it got and asks again while ``refreshing`` is true (services/game_snapshots.py).


async def _always(awaitable):
    """``_read`` answers 404 for None; these reads always answer."""
    return await awaitable


async def _game_data(request: Request, key: str | None, *, kingdom: int | None, time_zone: str) -> GameData:
    if key is None:
        return GameData(kingdom=kingdom, time_zone=time_zone)
    now = datetime.now(UTC)
    request_payload = game_snapshots.request_for(key) or {}

    async def load(session):
        # In a tuple: ``_read`` answers 404 for None, and a missing copy is no 404.
        return (await game_snapshots.read_snapshot(session, key),)

    def keep_for(found) -> float:
        # Only a fresh copy is kept, and not past the moment it goes stale.
        snapshot = found[0]
        if snapshot is None or not snapshot.is_fresh(datetime.now(UTC)):
            return 0.0
        left = (snapshot.fetched_at + game_snapshots.ttl_of(key) - datetime.now(UTC)).total_seconds()
        return min(SNAPSHOT_SECONDS, left)

    (snapshot,) = await request.app.state.kept.get(
        ("snapshot", key), lambda: _read(request, lambda session: _always(load(session))), keep_for
    )
    answer = GameData(
        kingdom=kingdom,
        time_zone=time_zone,
        data=snapshot.payload if snapshot is not None else None,
        fetched_at=snapshot.fetched_at if snapshot is not None else None,
    )
    if snapshot is not None and snapshot.is_fresh(now):
        return answer
    if snapshot is not None and snapshot.failed_recently(now):
        answer.error = snapshot.error
        return answer
    try:
        jobs = _jobs(request)
        # An open job for the same copy is not asked twice.
        if not await jobs.has_open(GAME_REFRESH, request_payload):
            await jobs.enqueue(
                GAME_REFRESH, user_id=signed_in(request).id, guild_id=request.state.server.id, payload=request_payload
            )
    except JobRefused:
        # Too many requests are waiting for the bot: this one was not added to them.
        answer.error = "busy"
        return answer
    except (QueueUnavailable, RedisError):
        # The copy there is still answers; a new one waits until the bot can be asked. Not
        # "busy": nobody's requests are to blame, and waiting for them would not help.
        logger.warning("Could not ask for fresh game data: the job queue is unavailable")
        answer.error = "queue_down"
        return answer
    answer.refreshing = True
    return answer


async def _server_game_facts(request: Request) -> tuple[int | None, str]:
    """The server's kingdom and time zone, kept for ``GAME_FACTS_SECONDS``."""
    guild_id = request.state.server.id
    return await request.app.state.kept.get(
        ("facts", guild_id),
        lambda: _read(request, lambda session: _always(queries.get_game_facts(session, guild_id))),
        lambda _: GAME_FACTS_SECONDS,
    )


@server_router.get("/calendar", response_model=GameData)
async def server_calendar(request: Request):
    """The events of the server's kingdom this week and next (``/calendar``)."""
    kingdom, time_zone = await _server_game_facts(request)
    key = game_snapshots.calendar_key(kingdom) if kingdom else None
    return await _game_data(request, key, kingdom=kingdom, time_zone=time_zone)


@server_router.get("/kvk", response_model=GameData)
async def server_kvk(request: Request):
    """The KvK record and history of the server's kingdom (``/kvk``)."""
    kingdom, time_zone = await _server_game_facts(request)
    key = game_snapshots.kvk_key(kingdom) if kingdom else None
    return await _game_data(request, key, kingdom=kingdom, time_zone=time_zone)


@server_router.get("/kvk/{opponent}", response_model=GameData)
async def server_kvk_compare(opponent: str, request: Request):
    """The server's kingdom side by side with another one."""
    number = int(opponent) if re.fullmatch(r"[0-9]{1,5}", opponent) else None
    if not game_snapshots.valid_kingdom(number):
        return _refused("Enter a kingdom number from 1 to 99999.", "invalid_kingdom")
    kingdom, time_zone = await _server_game_facts(request)
    if kingdom and number == kingdom:
        return _refused("Pick another kingdom than the server's own.", "same_kingdom")
    key = game_snapshots.compare_key(kingdom, number) if kingdom else None
    return await _game_data(request, key, kingdom=kingdom, time_zone=time_zone)


@server_router.get("/leaderboard", response_model=GameData)
async def server_leaderboard(request: Request, board: int = DEFAULT_BOARD.type, scope: str = "kingdom"):
    """A ranking (the top 100) of the server's kingdom, or with ``scope=all`` of all kingdoms."""
    if board not in BOARDS_BY_TYPE or scope not in ("kingdom", "all"):
        return _refused("This ranking does not exist.", "invalid_board")
    kingdom, time_zone = await _server_game_facts(request)
    if scope == "all":
        key = game_snapshots.board_key(board, None)
    else:
        key = game_snapshots.board_key(board, kingdom) if kingdom else None
    answer = await _game_data(request, key, kingdom=kingdom, time_zone=time_zone)
    answer.boards = [BoardOption(type=item.type, name=item.name, alliance=item.alliance) for item in BOARDS]
    return answer


# --- pings before calendar events, for managers ---------------------------------------


@manager_router.get("/calendar-pings", response_model=CalendarPings)
async def server_calendar_pings(request: Request):
    """What ``/calendar`` -> Event pings shows a manager: the choice, and what to choose from."""
    guild_id = request.state.server.id
    now = datetime.now(UTC)

    kingdom, time_zone = await _server_game_facts(request)

    async def load(session):
        return await queries.together(
            session,
            lambda own: queries.get_calendar_ping_setting(own, guild_id),
            lambda own: queries.list_text_channels(own, guild_id),
            lambda own: queries.list_roles(own, guild_id),
            lambda own: queries.list_calendar_pings(own, guild_id, time_zone, now),
        )

    (setting, channels, roles, upcoming), calendar = await asyncio.gather(
        _read(request, lambda session: _always(load(session))),
        _game_data(
            request, game_snapshots.calendar_key(kingdom) if kingdom else None, kingdom=kingdom, time_zone=time_zone
        ),
    )
    chosen = setting.events if setting is not None else ()
    traps = setting.bear_traps if setting is not None else ()
    choices = event_choices(game_snapshots.calendar_from_payload(calendar.data), now, chosen, traps)
    known_traps = {trap.trap: trap for trap in traps}
    trap_rows = []
    for number in BEAR_TRAPS:
        trap = known_traps.get(number)
        upcoming_start = trap.next_start(now) if trap is not None else None
        trap_rows.append(
            BearTrapRow(
                trap=number,
                next_start=upcoming_start,
                value=f"{upcoming_start:%Y-%m-%d %H:%M}" if upcoming_start else "",
            )
        )
    role_names = {int(role.id): role.name for role in roles}
    return CalendarPings(
        kingdom=kingdom,
        time_zone=time_zone,
        enabled=bool(setting is not None and setting.enabled),
        events=list(chosen),
        channel_id=str(setting.channel_id) if setting is not None else None,
        lead_minutes=setting.lead_minutes if setting is not None else DEFAULT_LEAD,
        role_id=str(setting.role_id) if setting is not None and setting.role_id is not None else None,
        pings=target_labels(setting.targets, role_names) if setting is not None else [],
        choices=[
            EventChoiceRow(slot=choice.slot, title=choice.title, category=choice.category, next_start=choice.next_start)
            for choice in choices
        ],
        lead_choices=list(LEAD_CHOICES),
        channels=channels,
        roles=roles,
        upcoming=upcoming,
        refreshing=calendar.refreshing,
        bear_traps=trap_rows,
    )


@manager_router.put("/calendar-pings", response_model=JobView, status_code=202)
async def change_server_calendar_pings(body: CalendarPingsChange, request: Request):
    """Save the server's event pings; ``events: []`` turns them off. The bot saves it after
    it has checked what the manager may post and mention in the channel, as in Discord."""
    guild_id = request.state.server.id
    channel_id = queries.parse_id(body.channel_id)
    role_id = queries.parse_id(body.role_id) if body.role_id else None
    bear_traps = None
    if body.bear_traps is not None:
        bear_traps, now = [], datetime.now(UTC)
        for change in body.bear_traps:
            if change.trap not in BEAR_TRAPS or any(item["trap"] == change.trap for item in bear_traps):
                return _refused("Bear Trap 1 or 2.", "invalid_bear_trap")
            try:
                start = parse_bear_trap_time(change.start, now)
            except ValueError as error:
                # ``trap`` names the field, so the form shows the sentence under the right one;
                # ``reason`` says whether the time could not be read or is too far away.
                return _refused(
                    f"Bear Trap {change.trap}: {error}",
                    "invalid_bear_trap",
                    trap=change.trap,
                    reason="too_far" if isinstance(error, BearTrapTooFar) else "format",
                )
            if start is not None:
                bear_traps.append({"trap": change.trap, "start": start.isoformat()})
    if not body.events:
        # Off: nothing is posted, so the channel (perhaps deleted) and the role are not checked.
        return await _ask_bot(
            request,
            SAVE_CALENDAR_PINGS,
            {"channelId": channel_id, "leadMinutes": body.lead_minutes, "roleId": None, "events": [],
             "bearTraps": bear_traps},
        )
    if body.lead_minutes not in LEAD_CHOICES:
        return _refused("Pick how many minutes before.", "invalid_lead")
    problem = check_events(body.events)
    if problem:
        return _refused(problem, "invalid_events")

    async def is_channel(session) -> bool:
        return channel_id is not None and await queries.is_text_channel_of(session, guild_id, channel_id)

    async def is_role(session) -> bool:
        return not body.role_id or (role_id is not None and await queries.is_role_of(session, guild_id, role_id))

    async def load(session):
        return await queries.together(
            session, lambda own: queries.get_kingdom(own, guild_id), is_channel, is_role
        )

    kingdom, channel_known, role_known = await _read(request, lambda session: _always(load(session)))
    if not kingdom:
        return _refused("Set the server's kingdom first: the pings follow its calendar.", "no_kingdom")
    if not channel_known:
        return _refused("Pick a text channel of this server.", "unknown_channel")
    if not role_known:
        return _refused("Pick a role of this server.", "unknown_role")
    return await _ask_bot(
        request,
        SAVE_CALENDAR_PINGS,
        {
            "channelId": channel_id,
            "leadMinutes": body.lead_minutes,
            "roleId": role_id,
            "events": list(body.events),
            "bearTraps": bear_traps,
        },
    )


@manager_router.post("/alliances/lookup", response_model=JobView, status_code=202)
async def look_up_alliances(body: AllianceLookup, request: Request):
    """The alliances of a kingdom to choose from: the bot asks the game's data service."""
    return await _ask_bot(request, LIST_ALLIANCES, {"kingdom": body.kingdom})


@manager_router.post("/alliances/import", response_model=JobView, status_code=202)
async def import_alliance(body: AllianceImport, request: Request):
    """Put an alliance's members on the server's list: ``/giftadmin import``."""
    return await _ask_bot(request, IMPORT_ALLIANCE, {"kingdom": body.kingdom, "alliance": body.alliance.strip()})


@manager_router.get("/codes/{code}/rerun", response_model=RerunState)
async def code_rerun_state(code: str, request: Request):
    """Whether this code may be run again now, and when the next run is allowed."""
    guild_id, is_owner = request.state.server.id, signed_in(request).is_owner
    return await _read(
        request, lambda session: queries.get_rerun_state(session, code[:255], guild_id, is_owner=is_owner)
    )


@manager_router.post("/codes/{code}/rerun", response_model=JobView, status_code=202)
async def rerun_code(code: str, request: Request):
    """Run a code the bot has again for this server's accounts that do not have it."""
    guild_id, is_owner = request.state.server.id, signed_in(request).is_owner
    state = await _read(
        request, lambda session: queries.get_rerun_state(session, code[:255], guild_id, is_owner=is_owner)
    )
    if state.next_rerun_at is not None:
        return _refused(
            "This code was run again less than an hour ago.",
            "too_soon",
            409,
            nextRerunAt=state.next_rerun_at.isoformat(),
        )
    return await _ask_bot(request, RERUN_CODE, {"code": state.code})


# --- for owners: everything, across servers ---------------------------------------------

owner_router = APIRouter(prefix="/api", dependencies=[Depends(owner_only)])


@owner_router.get("/overview", response_model=Overview)
async def overview(request: Request):
    view = _owner_view(request)
    # Counts over whole tables: kept for half a minute, or until something is changed here.
    return await request.app.state.kept.get(
        OVERVIEW,
        lambda: _read(request, lambda session: queries.get_overview(session, view)),
        lambda _: OVERVIEW_SECONDS,
    )


@owner_router.get("/public-signup", response_model=PublicSignupSettings)
async def public_signup_settings(request: Request):
    """The public sign-up: the two switches, the rules and its accounts."""
    rules: PublicSignupRules = request.app.state.public_rules

    async def load(session):
        state, counts = await queries.together(session, public_signup.read_state, queries.public_signup_counts)
        name = await queries.user_name(session, state.updated_by_user_id) if state.updated_by_user_id else None
        return state, counts, name

    state, (accounts, enabled, people), name = await _read(request, load)
    return PublicSignupSettings(
        open=state.open,
        redeem=state.redeem,
        updated_at=state.updated_at,
        updated_by_id=state.updated_by_user_id,
        updated_by_name=name,
        max_accounts=rules.max_accounts,
        min_account_days=rules.min_account_days,
        min_castle_level=rules.min_castle_level,
        accounts=accounts,
        enabled=enabled,
        people=people,
    )


@owner_router.put("/public-signup", response_model=PublicSignupSettings)
async def change_public_signup(body: PublicSignupChange, request: Request):
    """Open or close the public sign-up, and switch the codes of its accounts on or off.

    The bot and the worker read the switches on every use: the next code run, and the next
    request to add an account, follow them. Switching codes on asks for the codes active now.
    """
    owner = owner_only(request)

    async def save(session):
        return await public_signup.save_state(session, user_id=owner.id, open=body.open, redeem=body.redeem)

    changed = await request.app.state.db.run_in_transaction(save)
    if changed:
        logger.info(
            "Site: owner %s (%s) set the public sign-up: %s",
            owner.id, owner.name, ", ".join(f"{key}={'on' if getattr(body, key.rsplit('.', 1)[-1]) else 'off'}" for key in changed),
        )
    if public_signup.REDEEM_KEY in changed and body.redeem:
        await _catch_up(request, owner)
    return await public_signup_settings(request)


@owner_router.get("/players", response_model=PlayerList)
async def players(
    request: Request, q: str = "", kingdom: str = "", state: str = "", sort: str = "created",
    server: str = "", limit: int = 50, offset: int = 0,
):
    """Every account. ``server`` narrows it to one server's (its id), to those added before
    servers were recorded (``none``) or to the public sign-up's (``public``)."""
    return await _players(request, _owner_view(request), q, kingdom, state, sort, limit, offset, server=server)


@owner_router.post("/players/bulk", response_model=BulkResult)
async def change_players(body: BulkChange, request: Request):
    return await _change(request, _owner_view(request), body.player_ids, body.action)


@owner_router.post("/players/move", response_model=MoveResult)
async def move_players(body: MovePlayers, request: Request):
    """Give accounts to a server, or to none: how accounts added before servers owned
    them get one. Nothing moves when the server has no room for all of them."""
    owner = owner_only(request)
    guild_id = None
    if body.server_id is not None:
        guild_id = _id(body.server_id)
        if not await _read(request, lambda session: queries.is_present_server(session, guild_id)):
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
        await _catch_up(request, owner)
    return MoveResult(moved=outcome.moved, not_found=outcome.missing)


@owner_router.get("/players/{player_id}", response_model=PlayerDetail)
async def player(player_id: str, request: Request):
    view = _owner_view(request)
    return await _read(request, lambda session: queries.get_player(session, view, player_id))


@owner_router.patch("/players/{player_id}", response_model=PlayerRow)
async def change_player(player_id: str, change: PlayerChange, request: Request):
    return await _switch(request, _owner_view(request), player_id, change.enabled)


@owner_router.delete("/players/{player_id}", status_code=204)
async def remove_player(player_id: str, request: Request):
    await _change_one(request, _owner_view(request), player_id, actions.REMOVE)
    return Response(status_code=204)


@owner_router.get("/codes", response_model=list[CodeRow])
async def codes(request: Request):
    view = _owner_view(request)
    return await _read(request, lambda session: queries.list_codes(session, view))


@owner_router.get("/codes/{code}", response_model=CodeDetail)
async def code_detail(code: str, request: Request):
    view = _owner_view(request)
    return await _read(request, lambda session: queries.get_code(session, view, code))


@owner_router.get("/redemptions", response_model=RedemptionList)
async def redemptions(
    request: Request, code: str = "", player: str = "", result: str = "", error: str = "",
    mine: bool = False, limit: int = 50, offset: int = 0,
):
    return await _redemptions(request, _owner_view(request), code, player, result, error, limit, offset, mine)


@owner_router.get("/search", response_model=SearchResults)
async def search(request: Request, q: str = ""):
    return await _search(request, _owner_view(request), q)


@owner_router.get("/users", response_model=list[UserRow])
async def users(request: Request):
    return await _read(request, queries.list_users)


@owner_router.get("/users/{user_id}", response_model=UserDetail)
async def user(user_id: str, request: Request):
    number, view = _id(user_id), _owner_view(request)
    return await _read(request, lambda session: queries.get_user(session, view, number))


@owner_router.get("/servers", response_model=list[GuildRow])
async def servers(request: Request):
    return await _read(request, queries.list_guilds)


@owner_router.get("/servers/{guild_id}", response_model=GuildDetail)
async def server(guild_id: str, request: Request):
    number = _id(guild_id)
    return await _read(request, lambda session: queries.get_guild(session, number))


@owner_router.get("/reminders", response_model=list[ReminderRow])
async def reminders(request: Request):
    return await _read(request, queries.list_reminders)


@owner_router.get("/translations", response_model=list[TranslationRow])
async def translations(request: Request):
    return await _read(request, queries.list_translations)


@owner_router.post("/reminders/{reminder_id}/cancel", response_model=ReminderRow)
async def cancel_reminder(reminder_id: str, request: Request):
    return _found(await actions.cancel_reminder(request.app.state.db, owner_only(request), _id(reminder_id)))


# --- for the home dashboard: totals only ------------------------------------------------


dashboard_router = APIRouter(prefix="/api", dependencies=[Depends(dashboard_only)])


@dashboard_router.get("/dashboard", response_model=Dashboard)
async def dashboard(request: Request):
    # Nobody's own view: the totals cover every server, and the answer names no person.
    view = View(0, OWNER)
    return await request.app.state.kept.get(
        "dashboard",
        lambda: _read(request, lambda session: queries.get_dashboard(session, view)),
        lambda _: DASHBOARD_SECONDS,
    )


fallback = APIRouter(prefix="/api")


@fallback.api_route("/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
async def unknown(rest: str, request: Request):
    if request.method != "GET":
        raise HTTPException(status_code=405, detail="Method not allowed")
    raise HTTPException(status_code=404, detail="Not found")


def _log_request(request: Request, status: int, seconds: float) -> None:
    """One line for every change, failure, refusal for speed and slow read; other reads stay
    out of the log (uvicorn's access log is off). The query string is never logged."""
    changed = request.method not in SAFE_METHODS
    failed = status >= 500
    slow = seconds >= SLOW_REQUEST_SECONDS
    if not (changed or failed or slow or status == 429):
        return
    user = getattr(request.state, "user", None)
    logger.log(
        logging.WARNING if failed or slow else logging.INFO,
        "Site %s %s -> %s in %d ms (user %s)",
        request.method,
        request.url.path,
        status,
        round(seconds * 1000),
        user.id if user is not None else "-",
    )


def create_app(
    *,
    db=None,
    auth: DiscordAuth | None = None,
    site_dir: Path | None = DEFAULT_SITE_DIR,
    pictures: images.PictureFiles | None = None,
    limiter: RateLimiter | None = None,
    access: Access | None = None,
    limits: actions.ListLimits | None = None,
    jobs: SiteJobQueue | None = None,
    public_rules: PublicSignupRules | None = None,
) -> FastAPI:
    """Build the application.

    Everything but ``site_dir`` is given by tests; left out, it comes from the environment
    (``COCKROACHDB_URL`` and the settings in docs/web.md) or the defaults.
    """
    load_dotenv()
    log_level = os.environ.get("LOG_LEVEL", "INFO")
    if os.environ.get("BOT_INSTANCE"):
        # The site's container (BOT_INSTANCE=web): also to logs/web.log, which a volume keeps.
        setup_logging(log_level)
    else:
        # Does nothing when logging is already set up (tests).
        logging.basicConfig(level=log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        created = None
        if getattr(app.state, "db", None) is None:
            database_url = os.environ.get("COCKROACHDB_URL")
            if not database_url:
                raise RuntimeError("COCKROACHDB_URL is not set")
            created = app.state.db = DatabaseManager(database_url, read_pool_size=READ_POOL_SIZE, keep_warm=True)
            # The reads of one page run at once, each on its own connection (api/queries.py),
            # and the connections stay open between visits (db/session.py).
            created.parallel_reads = True
            created.start_keep_warm()
        try:
            yield
        finally:
            if created is not None:
                await created.close()
            if getattr(app.state, "redis", None) is not None:
                await app.state.redis.aclose()

    app = FastAPI(
        title="KingShot site", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
        # A larger body is refused before it is read into memory.
        max_body_size=MAX_BODY_BYTES,
    )
    app.state.db = db
    # The folder the bot fills (PICTURES_DIR); the site only reads it.
    app.state.pictures = pictures or images.PictureFiles()
    auth = app.state.auth = auth or DiscordAuth(AuthSettings.from_env(dict(os.environ)))
    limiter = limiter or RateLimiter()
    access = app.state.access = access or Access()
    app.state.limits = limits or actions.ListLimits.from_env(dict(os.environ))
    # The public sign-up's rules; the bot reads the same variables (services/public_signup.py).
    app.state.public_rules = public_rules or PublicSignupRules.from_env(os.environ)
    # Made on first use: the database may be opened only when the application starts.
    app.state.jobs = jobs
    # The Redis client behind ``jobs`` when the application made it (REDIS_URL).
    app.state.redis = None
    app.state.registry = None
    # Answers shared by every visitor, kept for seconds (api/cache.py).
    app.state.kept = Kept()
    settings = auth.settings
    if not settings.configured:
        logger.warning(
            "Discord sign-in is not configured: nobody can sign in%s.",
            " except the development user on this machine" if settings.dev_user_id is not None else "",
        )
    elif not settings.admin_ids:
        logger.warning("ADMIN_USER_IDS is empty: nobody is an owner on the site.")

    def cookie(response: Response, name: str, value: str, max_age: int) -> None:
        response.set_cookie(
            name, value, max_age=max_age, path="/", httponly=True, secure=settings.secure, samesite="lax"
        )

    @app.middleware("http")
    async def gate(request: Request, call_next):
        path = request.url.path
        # A change may only come from the site's own pages, never from a form on another site.
        if request.method not in SAFE_METHODS and not _from_this_site(request):
            return JSONResponse({"error": "Cross-site request refused"}, 403, headers={"Cache-Control": "no-store"})

        request.state.site_file = False  # set by ``site`` for a file of the built site
        request.state.user = auth.read_session(request.cookies.get(auth.session_cookie))
        if request.state.user is None and _made_on_this_machine(request):
            request.state.user = auth.dev_user()

        started = time.monotonic()
        try:
            if path.startswith(("/api/", "/auth/")) and not PICTURE_PATH.match(path):
                wait = limiter.wait(_visitor(request))
                if wait:
                    response = JSONResponse(
                        {"error": "Too many requests. Wait a few seconds."},
                        429,
                        headers={"Retry-After": str(max(1, round(wait)))},
                    )
                else:
                    response = await call_next(request)
            else:
                response = await call_next(request)
        except Exception:
            # Uvicorn logs the traceback; this line says whose request it was.
            _log_request(request, 500, time.monotonic() - started)
            raise
        _log_request(request, response.status_code, time.monotonic() - started)
        if request.method not in SAFE_METHODS and response.status_code < 400:
            app.state.kept.forget(OVERVIEW)
        response.headers.update(SECURITY_HEADERS)
        if settings.secure:
            response.headers["Strict-Transport-Security"] = STRICT_TRANSPORT
        if path.startswith("/assets/") and response.status_code == 200:
            # File names carry a hash of their content.
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif response.headers.get("Cache-Control") == images.BROWSER_CACHE and response.status_code == 200:
            pass  # a picture: its address changes with it (api/images.py)
        elif request.state.site_file and response.status_code == 200:
            # The page itself and the files beside it (favicon): it holds no data, so the
            # browser may keep it (and the back button may restore the page), asking anew
            # on every visit.
            response.headers["Cache-Control"] = "no-cache"
        else:
            response.headers["Cache-Control"] = "no-store"
        return response

    # Outside ``gate``: what leaves the process is compressed. Cloudflare's tunnel carries
    # the answer to its edge over the home connection as the process sent it.
    app.add_middleware(GZipMiddleware, minimum_size=GZIP_MINIMUM_BYTES, compresslevel=6)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException):
        return JSONResponse({"error": str(error.detail)}, status_code=error.status_code)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError):
        # The same shape as every other refusal; the page sends only what its own forms allow.
        return JSONResponse({"error": "The request is not valid."}, status_code=422)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, error: SQLAlchemyError):
        logger.error("Database request failed on %s: %s", request.url.path, type(error).__name__)
        return JSONResponse({"error": "The database did not answer. Try again in a moment."}, status_code=503)

    @app.exception_handler(RedisError)
    @app.exception_handler(QueueUnavailable)
    async def queue_error(request: Request, error: Exception):
        # The jobs live in Redis: nothing was queued, and nothing else is affected.
        logger.error("The job queue failed on %s: %s", request.url.path, type(error).__name__)
        return JSONResponse(
            {"error": "The bot cannot be reached right now. Try again in a minute.", "code": "queue_unavailable"},
            status_code=503,
        )

    @app.get(HEALTH_PATH, include_in_schema=False)
    async def health():
        return PlainTextResponse("ok")

    # --- sign-in -------------------------------------------------------------------------

    def back_to_site(address: str) -> RedirectResponse:
        response = RedirectResponse(address, status_code=303)
        response.delete_cookie(auth.sign_in_cookie, path="/", httponly=True, secure=settings.secure, samesite="lax")
        return response

    @app.get("/auth/login", include_in_schema=False)
    async def login(request: Request, next: str | None = None):
        if not settings.configured:
            return back_to_site("/?signin=unavailable")
        address, waiting = auth.begin(next)
        response = RedirectResponse(address, status_code=303)
        cookie(response, auth.sign_in_cookie, waiting, max_age=600)
        return response

    @app.get("/auth/invite", include_in_schema=False)
    async def invite():
        # Only the client ID is needed: the bot's application is the site's.
        if not settings.client_id:
            return back_to_site("/?signin=unavailable")
        return RedirectResponse(auth.invite_address(), status_code=303)

    @app.get("/auth/callback", include_in_schema=False)
    async def callback(request: Request, code: str | None = None, state: str | None = None):
        try:
            user, landing = await auth.finish(
                code=code, state=state, cookie=request.cookies.get(auth.sign_in_cookie)
            )
        except SignInFailed as failure:
            # The page explains the code in words (web/src/components/SignIn.tsx).
            return back_to_site(f"/?signin={failure}")
        # The site is for the people of the servers the bot is in (an owner, or a member of
        # at least one of them) and, while the public sign-up is open, for anyone else who
        # comes to add their own accounts. Someone who added accounts that way keeps signing
        # in to see them after it closes. Asked afresh, not from what was remembered.
        access.forget(user.id)
        try:
            servers = await access.servers(request.app.state.db, user)
            if not servers and not user.is_owner:
                async def sign_up_state(session):
                    signup = await public_signup.read_state(session)
                    return signup.open, await queries.count_owned(session, user.id) if not signup.open else 0

                is_open, owned = await read_with_retry(request.app.state.db, sign_up_state)
                if not is_open and owned == 0:
                    logger.info("Sign-in refused, in no server with the bot and the sign-up is closed: %s (%s)", user.id, user.name)
                    return back_to_site("/?signin=signup_closed")
            # Before anything they do on the site can point at their row in ``users``.
            await actions.remember_user(request.app.state.db, user)
        except SQLAlchemyError as error:
            logger.error("Could not check a sign-in against the database: %s", type(error).__name__)
            return back_to_site("/?signin=busy")
        logger.info(
            "Signed in: %s (%s), %s, %s server(s)",
            user.id, user.name, "owner" if user.is_owner else "visitor", len(servers),
        )
        response = back_to_site(landing)
        cookie(response, auth.session_cookie, auth.issue_session(user), max_age=settings.session_days * 86400)
        return response

    @app.post("/auth/logout", include_in_schema=False)
    async def logout():
        response = Response(status_code=204)
        response.delete_cookie(auth.session_cookie, path="/", httponly=True, secure=settings.secure, samesite="lax")
        return response

    app.include_router(router)
    app.include_router(server_router)
    app.include_router(manager_router)
    app.include_router(owner_router)
    app.include_router(dashboard_router)
    app.include_router(fallback)

    # --- the built site: open to anyone, it holds no data ------------------------------

    index = site_dir / "index.html" if site_dir else None
    if index is not None and index.is_file():
        root = site_dir.resolve()

        @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
        async def site(path: str, request: Request):
            # A file of the built site, or the page itself for any address the page routes.
            request.state.site_file = True
            try:
                candidate = (root / path).resolve()
                found = bool(path) and candidate.is_file() and candidate.is_relative_to(root)
            except (OSError, ValueError):
                found = False  # Not a name a file can have: too long, or with a zero byte.
            if found:
                return FileResponse(candidate)
            if "." in path.rsplit("/", 1)[-1]:
                # A file name that is not there, not a page.
                raise HTTPException(status_code=404, detail="Not found")
            return FileResponse(index)

    elif site_dir is not None:
        logger.warning("No built site at %s: only the API is served.", site_dir)

    return app
