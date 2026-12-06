"""The web site's backend: sign-in, a JSON API and the built site itself.

Run it with ``uvicorn api.app:create_app --factory --port 8100``.
"""

from __future__ import annotations

import logging
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from pydantic import BaseModel
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from api import actions, images, queries
from api.auth import AuthSettings, DiscordAuth, SignInFailed, SiteUser
from api.schemas import (
    CodeDetail,
    CodeRow,
    GuildDetail,
    GuildRow,
    Me,
    Overview,
    PlayerDetail,
    PlayerList,
    PlayerRow,
    RedemptionList,
    ReminderRow,
    SearchResults,
    TranslationRow,
    UserDetail,
    UserRow,
)
from db.session import DatabaseManager
from services.picture_store import PLAYERS, SERVERS, USERS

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
# The deepest page of a list: past it, narrow the list with a filter instead.
MAX_OFFSET = 10_000
# Pictures are files a page asks for by the dozen and the browser caches: not rate limited.
PICTURE_PATH = re.compile(r"^/api/(players/[^/]+/photo|users/[^/]+/avatar|servers/[^/]+/icon)$")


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


def _made_on_this_machine(request: Request) -> bool:
    """True for a request typed into a browser on this machine, never for one from the internet."""
    through_cloudflare = "cf-connecting-ip" in request.headers or "cf-ray" in request.headers
    client = request.client.host if request.client else ""
    return not through_cloudflare and client in LOCAL_ADDRESSES and request.url.hostname in LOCAL_NAMES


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


def admin_only(request: Request) -> SiteUser:
    user = signed_in(request)
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admins only")
    return user


async def _read(request: Request, load):
    """Run one read against the database; what it does not find is a 404.

    Reads use the autocommit pool (``DatabaseManager.read_session``) and are tried once more
    when the connection they got turns out to be dead.
    """
    db = request.app.state.db
    for last_try in (False, True):
        try:
            async with db.read_session() as session:
                value = await load(session)
            break
        except DBAPIError as error:
            if last_try or not error.connection_invalidated:
                raise
    return _found(value)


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


def _private(request: Request) -> bool:
    return signed_in(request).is_admin


def _picture(request: Request, kind: str, owner: str, version: str) -> FileResponse:
    """A picture from the folder the bot fills; 404 until it is there."""
    found = request.app.state.pictures.find(kind, owner, version)
    if found is None:
        raise HTTPException(status_code=404, detail="No picture")
    path, media_type = found
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": images.BROWSER_CACHE})


# --- for every signed-in visitor: game data only ----------------------------------------

router = APIRouter(prefix="/api", dependencies=[Depends(signed_in)])


@router.get("/me", response_model=Me)
async def me(request: Request):
    user = signed_in(request)
    return Me(id=user.id, name=user.name, role=user.role)


@router.get("/overview", response_model=Overview)
async def overview(request: Request):
    private = _private(request)
    return await _read(request, lambda session: queries.get_overview(session, private=private))


@router.get("/players", response_model=PlayerList)
async def players(
    request: Request,
    q: str = "",
    kingdom: str = "",
    state: str = "",
    sort: str = "created",
    limit: int = 50,
    offset: int = 0,
):
    private = _private(request)
    return await _read(
        request,
        lambda session: queries.list_players(
            session,
            q=q.strip()[:100],
            kingdom=kingdom[:20],
            state=state,
            sort=sort,
            limit=_page_size(limit),
            offset=_offset(offset),
            private=private,
        ),
    )


@router.get("/players/{player_id}", response_model=PlayerDetail)
async def player(player_id: str, request: Request):
    private = _private(request)
    return await _read(request, lambda session: queries.get_player(session, player_id, private=private))


@router.get("/players/{player_id}/photo", include_in_schema=False)
async def player_photo(player_id: str, request: Request, v: str = ""):
    return _picture(request, PLAYERS, player_id, v)


class PhotoCheck(BaseModel):
    queued: bool


@router.post("/players/{player_id}/photo-check", response_model=PhotoCheck)
async def player_photo_check(player_id: str, request: Request):
    """The page opened this player: the bot checks the in-game photo soon (at most once a day)."""
    queued = _found(await actions.want_player_photo(request.app.state.db, player_id[:255]))
    return PhotoCheck(queued=queued)


@router.get("/codes", response_model=list[CodeRow])
async def codes(request: Request):
    return await _read(request, queries.list_codes)


@router.get("/codes/{code}", response_model=CodeDetail)
async def code_detail(code: str, request: Request):
    private = _private(request)
    return await _read(request, lambda session: queries.get_code(session, code, private=private))


@router.get("/redemptions", response_model=RedemptionList)
async def redemptions(
    request: Request,
    code: str = "",
    player: str = "",
    result: str = "",
    error: str = "",
    limit: int = 50,
    offset: int = 0,
):
    private = _private(request)
    return await _read(
        request,
        lambda session: queries.list_redemptions(
            session,
            code=code.strip()[:100],
            player=player.strip()[:100],
            result=result,
            error=error[:100],
            limit=_page_size(limit),
            offset=_offset(offset),
            private=private,
        ),
    )


@router.get("/search", response_model=SearchResults)
async def search(request: Request, q: str = ""):
    term = q.strip()[:80]
    if len(term) < 2:
        return SearchResults(users=[], players=[], codes=[], guilds=[])
    private = _private(request)
    return await _read(request, lambda session: queries.search(session, term, private=private))


# --- for admins: Discord accounts, servers, message text, and changes -------------------

admin_router = APIRouter(prefix="/api", dependencies=[Depends(admin_only)])


@admin_router.get("/users", response_model=list[UserRow])
async def users(request: Request):
    return await _read(request, queries.list_users)


@admin_router.get("/users/{user_id}", response_model=UserDetail)
async def user(user_id: str, request: Request):
    number = _id(user_id)
    return await _read(request, lambda session: queries.get_user(session, number))


@admin_router.get("/users/{user_id}/avatar", include_in_schema=False)
async def user_avatar(user_id: str, request: Request, v: str = ""):
    return _picture(request, USERS, str(_id(user_id)), v)


@admin_router.get("/servers/{guild_id}/icon", include_in_schema=False)
async def server_icon(guild_id: str, request: Request, v: str = ""):
    return _picture(request, SERVERS, str(_id(guild_id)), v)


@admin_router.get("/servers", response_model=list[GuildRow])
async def servers(request: Request):
    return await _read(request, queries.list_guilds)


@admin_router.get("/servers/{guild_id}", response_model=GuildDetail)
async def server(guild_id: str, request: Request):
    number = _id(guild_id)
    return await _read(request, lambda session: queries.get_guild(session, number))


@admin_router.get("/reminders", response_model=list[ReminderRow])
async def reminders(request: Request):
    return await _read(request, queries.list_reminders)


@admin_router.get("/translations", response_model=list[TranslationRow])
async def translations(request: Request):
    return await _read(request, queries.list_translations)


class PlayerChange(BaseModel):
    enabled: bool


@admin_router.patch("/players/{player_id}", response_model=PlayerRow)
async def change_player(player_id: str, change: PlayerChange, request: Request):
    return _found(
        await actions.set_player_enabled(request.app.state.db, admin_only(request), player_id, change.enabled)
    )


@admin_router.post("/reminders/{reminder_id}/cancel", response_model=ReminderRow)
async def cancel_reminder(reminder_id: str, request: Request):
    return _found(await actions.cancel_reminder(request.app.state.db, admin_only(request), _id(reminder_id)))


fallback = APIRouter(prefix="/api")


@fallback.api_route("/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
async def unknown(rest: str, request: Request):
    if request.method != "GET":
        raise HTTPException(status_code=405, detail="Method not allowed")
    raise HTTPException(status_code=404, detail="Not found")


def create_app(
    *,
    db=None,
    auth: DiscordAuth | None = None,
    site_dir: Path | None = DEFAULT_SITE_DIR,
    pictures: images.PictureFiles | None = None,
    limiter: RateLimiter | None = None,
) -> FastAPI:
    """Build the application.

    ``db``, ``auth``, ``pictures`` and ``limiter`` are given by tests; left out, they come from the
    environment (``COCKROACHDB_URL`` and the settings in docs/web.md) or the defaults.
    """
    load_dotenv()
    # Does nothing when logging is already set up (the bot's process, tests).
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        created = None
        if getattr(app.state, "db", None) is None:
            database_url = os.environ.get("COCKROACHDB_URL")
            if not database_url:
                raise RuntimeError("COCKROACHDB_URL is not set")
            created = app.state.db = DatabaseManager(database_url)
        try:
            yield
        finally:
            if created is not None:
                await created.close()

    app = FastAPI(title="KingShot site", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db = db
    # The folder the bot fills (PICTURES_DIR); the site only reads it.
    app.state.pictures = pictures or images.PictureFiles()
    auth = auth or DiscordAuth(AuthSettings.from_env(dict(os.environ)))
    limiter = limiter or RateLimiter()
    settings = auth.settings
    if not settings.configured:
        logger.warning(
            "Discord sign-in is not configured: nobody can sign in%s.",
            " except the development user on this machine" if settings.dev_user_id is not None else "",
        )
    elif not settings.admin_ids:
        logger.warning("ADMIN_USER_IDS is empty: nobody is an admin of the site.")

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

        request.state.user = auth.read_session(request.cookies.get(auth.session_cookie))
        if request.state.user is None and _made_on_this_machine(request):
            request.state.user = auth.dev_user()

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
        response.headers.update(SECURITY_HEADERS)
        if settings.secure:
            response.headers["Strict-Transport-Security"] = STRICT_TRANSPORT
        if path.startswith("/assets/") and response.status_code == 200:
            # File names carry a hash of their content.
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif response.headers.get("Cache-Control") == images.BROWSER_CACHE and response.status_code == 200:
            pass  # a picture: its address changes with it (api/images.py)
        else:
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException):
        return JSONResponse({"error": str(error.detail)}, status_code=error.status_code)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, error: SQLAlchemyError):
        logger.error("Database request failed on %s: %s", request.url.path, type(error).__name__)
        return JSONResponse({"error": "The database did not answer. Try again in a moment."}, status_code=503)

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

    @app.get("/auth/callback", include_in_schema=False)
    async def callback(request: Request, code: str | None = None, state: str | None = None):
        try:
            user, landing = await auth.finish(
                code=code, state=state, cookie=request.cookies.get(auth.sign_in_cookie)
            )
        except SignInFailed as failure:
            # The page explains the code in words (web/src/components/SignIn.tsx).
            return back_to_site(f"/?signin={failure}")
        if not user.is_admin:
            # The site is for people who use the bot: an account it has never met stays out.
            try:
                async with request.app.state.db.read_session() as session:
                    known = await queries.is_known_user(session, user.id)
            except SQLAlchemyError as error:
                logger.error("Could not check a sign-in against the database: %s", type(error).__name__)
                return back_to_site("/?signin=busy")
            if not known:
                logger.info("Sign-in refused, unknown to the bot: %s (%s)", user.id, user.name)
                return back_to_site("/?signin=unknown")
        logger.info("Signed in: %s (%s) as %s", user.id, user.name, user.role)
        response = back_to_site(landing)
        cookie(response, auth.session_cookie, auth.issue_session(user), max_age=settings.session_days * 86400)
        return response

    @app.post("/auth/logout", include_in_schema=False)
    async def logout():
        response = Response(status_code=204)
        response.delete_cookie(auth.session_cookie, path="/", httponly=True, secure=settings.secure, samesite="lax")
        return response

    app.include_router(router)
    app.include_router(admin_router)
    app.include_router(fallback)

    # --- the built site: open to anyone, it holds no data ------------------------------

    index = site_dir / "index.html" if site_dir else None
    if index is not None and index.is_file():
        root = site_dir.resolve()

        @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
        async def site(path: str):
            # A file of the built site, or the page itself for any address the page routes.
            candidate = (root / path).resolve()
            if path and candidate.is_file() and candidate.is_relative_to(root):
                return FileResponse(candidate)
            if "." in path.rsplit("/", 1)[-1]:
                # A file name that is not there, not a page.
                raise HTTPException(status_code=404, detail="Not found")
            return FileResponse(index)

    elif site_dir is not None:
        logger.warning("No built site at %s: only the API is served.", site_dir)

    return app
