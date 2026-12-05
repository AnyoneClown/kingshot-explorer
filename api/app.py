"""The web site's backend: a read-only JSON API and the built site itself.

Run it with ``uvicorn api.app:create_app --factory --port 8100``.
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from api import queries
from api.auth import AccessDenied, AccessSettings, AccessVerifier
from api.schemas import (
    CodeDetail,
    CodeRow,
    GuildDetail,
    GuildRow,
    Me,
    Overview,
    PlayerDetail,
    PlayerList,
    RedemptionList,
    ReminderRow,
    SearchResults,
    TranslationRow,
    UserDetail,
    UserRow,
)
from db.session import DatabaseManager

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


def _made_on_this_machine(request: Request) -> bool:
    """True for a request typed into a browser on this machine, never for one from the internet."""
    through_cloudflare = "cf-connecting-ip" in request.headers or "cf-ray" in request.headers
    client = request.client.host if request.client else ""
    return not through_cloudflare and client in LOCAL_ADDRESSES and request.url.hostname in LOCAL_NAMES


async def _read(request: Request, load):
    """Run one read against the database; what it does not find is a 404."""
    async with request.app.state.db.session() as session:
        value = await load(session)
    if value is None:
        raise HTTPException(status_code=404, detail="Not found")
    return value


def _id(value: str) -> int:
    number = queries.parse_id(value)
    if number is None:
        raise HTTPException(status_code=404, detail="Not found")
    return number


def _page_size(limit: int) -> int:
    return min(max(limit, 1), 200)


router = APIRouter(prefix="/api")


@router.get("/me", response_model=Me)
async def me(request: Request):
    return Me(email=request.state.email)


@router.get("/overview", response_model=Overview)
async def overview(request: Request):
    return await _read(request, queries.get_overview)


@router.get("/users", response_model=list[UserRow])
async def users(request: Request):
    return await _read(request, queries.list_users)


@router.get("/users/{user_id}", response_model=UserDetail)
async def user(user_id: str, request: Request):
    number = _id(user_id)
    return await _read(request, lambda session: queries.get_user(session, number))


@router.get("/servers", response_model=list[GuildRow])
async def servers(request: Request):
    return await _read(request, queries.list_guilds)


@router.get("/servers/{guild_id}", response_model=GuildDetail)
async def server(guild_id: str, request: Request):
    number = _id(guild_id)
    return await _read(request, lambda session: queries.get_guild(session, number))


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
    return await _read(
        request,
        lambda session: queries.list_players(
            session,
            q=q.strip()[:100],
            kingdom=kingdom[:20],
            state=state,
            sort=sort,
            limit=_page_size(limit),
            offset=max(offset, 0),
        ),
    )


@router.get("/players/{player_id}", response_model=PlayerDetail)
async def player(player_id: str, request: Request):
    return await _read(request, lambda session: queries.get_player(session, player_id))


@router.get("/codes", response_model=list[CodeRow])
async def codes(request: Request):
    return await _read(request, queries.list_codes)


@router.get("/codes/{code}", response_model=CodeDetail)
async def code_detail(code: str, request: Request):
    return await _read(request, lambda session: queries.get_code(session, code))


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
    return await _read(
        request,
        lambda session: queries.list_redemptions(
            session,
            code=code.strip()[:100],
            player=player.strip()[:100],
            result=result,
            error=error[:100],
            limit=_page_size(limit),
            offset=max(offset, 0),
        ),
    )


@router.get("/reminders", response_model=list[ReminderRow])
async def reminders(request: Request):
    return await _read(request, queries.list_reminders)


@router.get("/translations", response_model=list[TranslationRow])
async def translations(request: Request):
    return await _read(request, queries.list_translations)


@router.get("/search", response_model=SearchResults)
async def search(request: Request, q: str = ""):
    term = q.strip()[:80]
    if len(term) < 2:
        return SearchResults(users=[], players=[], codes=[], guilds=[])
    return await _read(request, lambda session: queries.search(session, term))


@router.api_route("/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
async def unknown(rest: str, request: Request):
    # The site only reads.
    if request.method != "GET":
        raise HTTPException(status_code=405, detail="Method not allowed")
    raise HTTPException(status_code=404, detail="Not found")


def create_app(
    *,
    db=None,
    verifier: AccessVerifier | None = None,
    site_dir: Path | None = DEFAULT_SITE_DIR,
) -> FastAPI:
    """Build the application.

    ``db`` and ``verifier`` are given by tests; left out, they come from the environment
    (``COCKROACHDB_URL`` and the ``WEB_*`` settings in docs/web.md).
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
    access = verifier or AccessVerifier(AccessSettings.from_env(dict(os.environ)))
    if not access.settings.configured:
        logger.warning(
            "Cloudflare Access is not configured: every request is refused%s.",
            " except the development sign-in on this machine" if access.settings.dev_email else "",
        )

    # Nothing but the health check is served to a request that has not passed Cloudflare Access.
    @app.middleware("http")
    async def gate(request: Request, call_next):
        path = request.url.path
        if path == HEALTH_PATH:
            return await call_next(request)
        try:
            request.state.email = await access.authenticate(
                request.headers.get("cf-access-jwt-assertion"), local=_made_on_this_machine(request)
            )
        except AccessDenied as denied:
            logger.warning("Request refused: %s (%s)", denied, path)
            return PlainTextResponse(f"403 Forbidden: {denied}", 403, headers={"Cache-Control": "no-store"})

        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        if path.startswith("/assets/") and response.status_code == 200:
            # File names carry a hash of their content.
            response.headers["Cache-Control"] = "private, max-age=31536000, immutable"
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

    app.include_router(router)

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
