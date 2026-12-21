"""The web site's backend: sign-in, a JSON API and the built site itself.

Run it with ``uvicorn api.app:create_app --factory --port 8100``.
"""

from __future__ import annotations

import logging
import mimetypes
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from api import actions, images, queries
from api.access import Access
from api.auth import AuthSettings, DiscordAuth, SignInFailed
from api.cache import Kept
from api.deps import made_on_this_machine
from api.jobs import QueueUnavailable
from api.routes import (
    calendar_pings,
    codes,
    game,
    pictures,
    players,
    reminders,
    servers,
    signup,
)
from api.routes.servers import OVERVIEW
from config.logging_config import setup_logging
from db.session import DatabaseManager, read_with_retry
from services import public_signup
from services.public_signup import PublicSignupRules
from services.site_jobs import SiteJobQueue

# Python 3.12's own table has no .webp; with nosniff a picture must be sent as one.
mimetypes.add_type("image/webp", ".webp")

logger = logging.getLogger(__name__)

AREAS = (servers, signup, players, pictures, codes, game, calendar_pings, reminders)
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
# Open to anyone: says only that the process is up, for the container's health check.
HEALTH_PATH = "/healthz"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# Browsers keep to HTTPS for a year once they have seen the site over it.
STRICT_TRANSPORT = "max-age=31536000"
# A request slower than this is logged even when it only reads.
SLOW_REQUEST_SECONDS = 2.0
# Pictures are files a page asks for by the dozen and the browser caches: not rate limited.
PICTURE_PATH = re.compile(r"^/api/(players/[^/]+/photo|users/[^/]+/avatar|servers/[^/]+/icon)$")
# The largest request a page of the site sends is a list of player IDs, a few kilobytes.
MAX_BODY_BYTES = 64 * 1024
# Connections of the site's read pool kept open: a page's reads run at once (api/queries.py),
# twelve for the largest page (an owner's view of one server). A connection opened past it
# costs about a second (db/session.py).
READ_POOL_SIZE = 12
# Answers smaller than this go out as they are. Starlette leaves pictures and fonts alone.
GZIP_MINIMUM_BYTES = 1000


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


def _from_this_site(request: Request) -> bool:
    """True when the page that sent the request is this site itself (browsers state it in Origin)."""
    origin = request.headers.get("origin")
    return bool(origin) and urlsplit(origin).netloc == request.headers.get("host")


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
        if request.state.user is None and made_on_this_machine(request):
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

    for area in AREAS:
        for router in area.routers:
            app.include_router(router)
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
