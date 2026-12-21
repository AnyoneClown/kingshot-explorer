"""The public sign-up: a visitor adds their own accounts without a server; owners open and close it."""

from __future__ import annotations

import logging

from fastapi import HTTPException, Request

from api import actions, queries
from api.auth import SiteUser
from api.deps import owner_only, owner_router, signed_in, visitor_router
from api.jobs import catch_up, job_queue, job_view, not_queued, refused
from api.reads import found, id_or_404, read
from api.schemas import (
    AddPlayers,
    JobView,
    PublicSignup,
    PublicSignupChange,
    PublicSignupSettings,
)
from services import public_signup
from services.public_signup import PublicSignupRules
from services.site_jobs import ADD_PUBLIC_PLAYERS, JobRefused

logger = logging.getLogger(__name__)

visitor_routes = visitor_router()
owner_routes = owner_router()
routers = [visitor_routes, owner_routes]


def public_signup_of(request: Request, user: SiteUser, state, owned: int) -> PublicSignup:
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


@visitor_routes.post("/me/players", response_model=JobView, status_code=202)
async def add_my_players(body: AddPlayers, request: Request):
    """Add the visitor's own Governor IDs without a server: the public sign-up
    (services/public_signup.py). The bot looks them up in the game, as for a server."""
    user = signed_in(request)
    rules: PublicSignupRules = request.app.state.public_rules
    if not user.is_owner:
        state = await read(request, public_signup.read_state)
        if not state.open:
            return refused("The public sign-up is closed right now. Try again later.", "signup_closed", 403)
        if not rules.account_old_enough(user.id):
            return refused(
                f"Your Discord account must be at least {rules.min_account_days} days old to sign up.",
                "account_too_new",
                403,
                allowedFrom=rules.account_allowed_from(user.id).isoformat(),
            )
    try:
        job = await actions.ask_bot(job_queue(request), ADD_PUBLIC_PLAYERS, user, None, {"playerIds": list(dict.fromkeys(body.player_ids))})
    except JobRefused as refusal:
        return not_queued(refusal)
    return job_view(job)


@visitor_routes.get("/me/jobs/{job_id}", response_model=JobView)
async def my_job(job_id: str, request: Request):
    """A request of the visitor's own that belongs to no server (the public sign-up's)."""
    user = signed_in(request)
    job = found(await job_queue(request).get(id_or_404(job_id)))
    if job.guild_id is not None or job.kind != ADD_PUBLIC_PLAYERS or job.requested_by_user_id != user.id:
        raise HTTPException(status_code=404, detail="Not found")
    return job_view(job)


@owner_routes.get("/public-signup", response_model=PublicSignupSettings)
async def public_signup_settings(request: Request):
    """The public sign-up: the two switches, the rules and its accounts."""
    rules: PublicSignupRules = request.app.state.public_rules

    async def load(session):
        state, counts = await queries.together(session, public_signup.read_state, queries.public_signup_counts)
        name = await queries.user_name(session, state.updated_by_user_id) if state.updated_by_user_id else None
        return state, counts, name

    state, (accounts, enabled, people), name = await read(request, load)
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


@owner_routes.put("/public-signup", response_model=PublicSignupSettings)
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
        await catch_up(request, owner)
    return await public_signup_settings(request)
