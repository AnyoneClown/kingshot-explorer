"""Work the site hands to the bot and the worker (services/site_jobs.py), and the answers about it."""

from __future__ import annotations

import logging
import os

from fastapi import Request
from fastapi.responses import JSONResponse

from api import actions
from api.auth import SiteUser
from api.deps import signed_in
from api.schemas import JobView
from services.leases import connect as connect_redis
from services.site_jobs import Job, JobRefused, SiteJobQueue

logger = logging.getLogger(__name__)

# Why a job was not queued (services/site_jobs.py), in words for the page.
JOB_REFUSALS = {
    "too_many_own": "You already have requests waiting for the bot. Wait until they are done.",
    "too_many": "The bot is busy with other requests. Try again in a minute.",
}


class QueueUnavailable(Exception):
    """The jobs cannot be reached: ``REDIS_URL`` is not set, or Redis does not answer."""


def job_queue(request: Request) -> SiteJobQueue:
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


async def catch_up(request: Request, visitor: SiteUser) -> None:
    """Ask for the active codes for accounts just switched on; never fails the change itself."""
    try:
        jobs = job_queue(request)
    except QueueUnavailable:
        return
    await actions.queue_catch_up(jobs, visitor)


def job_view(job: Job) -> JobView:
    return JobView(
        id=job.id, kind=job.kind, status=job.status, progress=job.progress if job.status == "running" else None,
        result=job.result, error=job.error, message=job.message,
        created_at=job.created_at, started_at=job.started_at, finished_at=job.finished_at,
    )


def not_queued(refusal: JobRefused) -> JSONResponse:
    return JSONResponse(
        {"error": JOB_REFUSALS.get(refusal.code, "Try again in a minute."), "code": refusal.code},
        status_code=429,
        headers={"Retry-After": "15"},
    )


def refused(message: str, code: str, status_code: int = 422, **more) -> JSONResponse:
    """A form the bot need not be asked about: the same ``code`` the job would fail with."""
    return JSONResponse({"error": message, "code": code, **more}, status_code=status_code)


async def ask_bot(request: Request, kind: str, payload: dict):
    """Queue a manager's request for the bot; the answer is the job to ask about."""
    try:
        job = await actions.ask_bot(job_queue(request), kind, signed_in(request), request.state.server.id, payload)
    except JobRefused as refusal:
        return not_queued(refusal)
    return job_view(job)
