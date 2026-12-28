"""Who the visitor is, a server's overview, search, jobs and settings, and the owners' lists."""

from __future__ import annotations

import asyncio

from fastapi import HTTPException, Request

from api import queries
from api.access import ServerAccess, View
from api.deps import (
    dashboard_router,
    list_limits,
    manager_router,
    owner_router,
    owner_view,
    server_ref,
    server_router,
    server_view,
    signed_in,
    visitor_router,
)
from api.jobs import ask_bot, job_queue, job_view, refused
from api.reads import found, id_or_404, read
from api.routes.signup import public_signup_of
from api.schemas import (
    Dashboard,
    GuildDetail,
    GuildRow,
    JobView,
    Me,
    Overview,
    SearchResults,
    ServerOverview,
    ServerSettings,
    SettingsChange,
    TranslationRow,
    UserDetail,
    UserRow,
    user_avatar,
)
from services import public_signup
from services.server_roles import OWNER
from services.server_settings import SETTING_FIELDS, plan_settings_change
from services.site_jobs import MANAGER_KINDS, UPDATE_SETTINGS

visitor_routes = visitor_router()
member_routes = server_router()
manager_routes = manager_router()
owner_routes = owner_router()
dashboard_routes = dashboard_router()
routers = [visitor_routes, member_routes, manager_routes, owner_routes, dashboard_routes]

# The owners' overview, the same for every owner (api/cache.py), and how long it is kept.
OVERVIEW = ("overview",)
OVERVIEW_SECONDS = 30.0
# How long the home dashboard's numbers are kept: it asks every few minutes from every open tab.
DASHBOARD_SECONDS = 300.0


@visitor_routes.get("/me", response_model=Me)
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
        request.app.state.access.servers(request.app.state.db, user), read(request, load)
    )
    return Me(
        id=user.id,
        name=user.name,
        avatar=user_avatar(user.id, avatar_hash),
        is_owner=user.is_owner,
        servers=[server_ref(server) for server in servers],
        limits=list_limits(request),
        public_signup=public_signup_of(request, user, state, owned),
    )


async def _search(request: Request, view: View, q: str):
    term = q.strip()[:80]
    if len(term) < 2:
        return SearchResults(users=[], players=[], codes=[], guilds=[])
    return await read(request, lambda session: queries.search(session, view, term))


@member_routes.get("/overview", response_model=ServerOverview)
async def server_overview(request: Request):
    view = server_view(request)
    operators = request.app.state.auth.settings.admin_ids
    # The server's managers are told which settings are still missing; members are not.
    manages = request.state.server.manages
    totals, by_day, recent_codes, setup = await read(
        request,
        lambda session: queries.get_server_overview(session, view, operator_ids=operators, with_setup=manages),
    )
    return ServerOverview(
        server=server_ref(request.state.server),
        limits=list_limits(request),
        totals=totals,
        redemptions_by_day=by_day,
        recent_codes=recent_codes,
        setup=setup,
    )


@member_routes.get("/search", response_model=SearchResults)
async def server_search(request: Request, q: str = ""):
    return await _search(request, server_view(request), q)


@member_routes.get("/jobs/{job_id}", response_model=JobView)
async def server_job(job_id: str, request: Request):
    """A job this visitor asked for in this server (an owner: anyone's).

    What a manager asked for is read by a manager: someone who has stopped managing the
    server since gets the same 403 as from the address that queued it.
    """
    user = signed_in(request)
    server: ServerAccess = request.state.server
    job = found(await job_queue(request).get(id_or_404(job_id)))
    if job.guild_id != server.id or (job.requested_by_user_id != user.id and not user.is_owner):
        raise HTTPException(status_code=404, detail="Not found")
    if job.kind in MANAGER_KINDS and not server.manages:
        raise HTTPException(status_code=403, detail="Managers only")
    if job.kind == UPDATE_SETTINGS and job.status == "done":
        # The kingdom or the time zone may have changed: the game pages read them again.
        request.app.state.kept.forget(("facts", server.id))
    return job_view(job)


# Ids in a form that name nothing: checked like an id that is not the server's.
_NO_SUCH_ID = -1
_ID_SETTINGS = (
    "gift_code_channel_id", "calendar_channel_id", "update_news_channel_id", "manager_role_id",
    "alliance_notice_aid", "alliance_notice_channel_id", "kvk_post_channel_id",
)
# Settings that are not taken away, only changed: null is the same as not sent.
_VALUE_SETTINGS = (
    "update_news_enabled", "translation_languages", "translation_skip_channel_ids", "time_zone", "ai_replies",
)


def _requested_settings(body: SettingsChange) -> dict:
    """The fields a settings form sent, as ``services.server_settings`` names and takes them."""

    def number(value: str) -> int:
        parsed = queries.parse_id(value)
        return _NO_SUCH_ID if parsed is None else parsed

    requested = {}
    for name in body.model_fields_set:
        value = getattr(body, name)
        if name in _ID_SETTINGS and value is not None:
            value = number(value)
        if name == "translation_skip_channel_ids" and value is not None:
            value = [number(channel_id) for channel_id in value]
        if value is None and name in _VALUE_SETTINGS:
            continue
        requested[name] = value
    return requested


@manager_routes.get("/settings", response_model=ServerSettings)
async def server_settings(request: Request):
    server: ServerAccess = request.state.server
    return await read(
        request,
        lambda session: queries.get_server_settings(
            session, server.id, can_change_manager_role=server.manages_server
        ),
    )


@manager_routes.patch("/settings", response_model=JobView, status_code=202)
async def change_server_settings(body: SettingsChange, request: Request):
    """Change what ``/settings`` changes in Discord. The bot saves it, so its own copy of
    the settings is current at once."""
    server: ServerAccess = request.state.server
    requested = _requested_settings(body)
    if not requested:
        return refused("Nothing to change.", "nothing_to_change")

    async def check(session):
        current, facts = await queries.together(
            session,
            lambda own: queries.get_stored_settings(own, server.id),
            lambda own: queries.get_server_facts(own, server.id, may_change_manager_role=server.manages_server),
        )
        return plan_settings_change(requested, current=current, facts=facts)

    plan = await read(request, check)
    if plan.problems:
        return refused(
            plan.problems[0].message,
            "invalid_settings",
            problems=[
                {"field": SETTING_FIELDS[problem.field], "code": problem.code, "message": problem.message}
                for problem in plan.problems
            ],
        )
    return await ask_bot(request, UPDATE_SETTINGS, {"changes": requested})


@owner_routes.get("/overview", response_model=Overview)
async def overview(request: Request):
    view = owner_view(request)
    # Counts over whole tables: kept for half a minute, or until something is changed here.
    return await request.app.state.kept.get(
        OVERVIEW,
        lambda: read(request, lambda session: queries.get_overview(session, view)),
        lambda _: OVERVIEW_SECONDS,
    )


@owner_routes.get("/search", response_model=SearchResults)
async def search(request: Request, q: str = ""):
    return await _search(request, owner_view(request), q)


@owner_routes.get("/users", response_model=list[UserRow])
async def users(request: Request):
    return await read(request, queries.list_users)


@owner_routes.get("/users/{user_id}", response_model=UserDetail)
async def user(user_id: str, request: Request):
    number, view = id_or_404(user_id), owner_view(request)
    return await read(request, lambda session: queries.get_user(session, view, number))


@owner_routes.get("/servers", response_model=list[GuildRow])
async def servers(request: Request):
    return await read(request, queries.list_guilds)


@owner_routes.get("/servers/{guild_id}", response_model=GuildDetail)
async def server(guild_id: str, request: Request):
    number = id_or_404(guild_id)
    return await read(request, lambda session: queries.get_guild(session, number))


@owner_routes.get("/translations", response_model=list[TranslationRow])
async def translations(request: Request):
    return await read(request, queries.list_translations)


@dashboard_routes.get("/dashboard", response_model=Dashboard)
async def dashboard(request: Request):
    # Nobody's own view: the totals cover every server, and the answer names no person.
    view = View(0, OWNER)
    return await request.app.state.kept.get(
        "dashboard",
        lambda: read(request, lambda session: queries.get_dashboard(session, view)),
        lambda _: DASHBOARD_SECONDS,
    )
