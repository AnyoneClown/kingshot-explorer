"""The gift-code runs belong to the worker (``worker.py``); the bot asks it through Redis.

A run keeps state between polls in the process that runs it: the job running for each
code, the codes to run once more, the servers that asked for a re-run. So exactly one
process, the worker, holds them, and everything that touches them goes there:

- ``WorkerGiftJobs`` (the worker): the job kinds that reach the runs: redeem the active
  codes for accounts added just now, check a code a member entered, run a code again.
- ``RemoteGiftRuns`` (the bot): what ``GiftCodeHandler`` calls instead of its own runs
  (``GiftCodeHandler.use_remote_runs``). It queues the job for the worker and waits a
  few seconds for the answer; the Discord replies stay the bot's.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import timedelta
from typing import Any

from handlers.gift_members import (
    CHECK_UNAVAILABLE,
    RERUN_UNAVAILABLE,
    CodeRerun,
)
from services.site_jobs import CATCH_UP_CODES, CHECK_CODE, DONE, GIFT_RERUN, Job, SiteJobQueue, SiteJobRunner

logger = logging.getLogger(__name__)


class WorkerGiftJobs:
    """The worker's job kinds over the gift-code runs it holds."""

    def __init__(self, gift_code_handler):
        self._gift = gift_code_handler

    def register(self, runner: SiteJobRunner) -> None:
        runner.register(CATCH_UP_CODES, self.catch_up, timeout=60)
        # Up to three test redemptions, each waiting for its turn at the gift-code server.
        runner.register(CHECK_CODE, self.check_code, timeout=120)
        runner.register(GIFT_RERUN, self.rerun, timeout=60)

    async def catch_up(self, job: Job) -> dict[str, Any]:
        """Redeem the codes active now for accounts switched on, moved or added just now.

        Queued by the site after such a change and by the bot after the same change in
        Discord; never refused.
        """
        return {"codes": await self._gift.catch_up_new_accounts()}

    async def check_code(self, job: Job) -> dict[str, Any]:
        """A code the bot does not have, entered in Discord: test it and queue it for everyone.

        Payload: ``{"code": "...", "channelId": id or None}``; the server and the member
        are the job's.
        """
        payload = job.payload
        return await self._gift.check_new_code(
            str(payload.get("code") or ""),
            guild_id=job.guild_id,
            requester_id=job.requested_by_user_id,
            channel_id=payload.get("channelId"),
        )

    async def rerun(self, job: Job) -> dict[str, Any]:
        """A manager runs a code the bot has again. Payload: ``{"code": "...", "isOperator": bool}``."""
        rerun = await self._gift.request_rerun(
            str(job.payload.get("code") or ""), job.guild_id, is_operator=bool(job.payload.get("isOperator"))
        )
        return asdict(rerun)


class RemoteGiftRuns:
    """The bot's way to the worker's gift-code runs."""

    # How long the bot waits for each answer. A slower answer is not lost: the job still
    # runs, only the reply in Discord (or on the site) does not know how it went.
    CATCH_UP_WAIT_SECONDS = 8.0
    RERUN_WAIT_SECONDS = 30.0
    CHECK_WAIT_SECONDS = 110.0
    CATCH_UP_PICKUP = timedelta(minutes=30)

    def __init__(self, queue: SiteJobQueue):
        self._queue = queue

    async def _ask(self, kind: str, payload: dict[str, Any], *, wait: float, **job) -> Job | None:
        try:
            return await self._queue.call(kind, payload, timeout=wait, **job)
        except Exception:
            logger.warning("Could not ask the worker for %s", kind, exc_info=True)
            return None

    async def catch_up(self) -> int:
        """How many active codes are queued for the new accounts; 0 when the worker did not say.

        The request waits for a worker that is restarting (``CATCH_UP_PICKUP``): the
        accounts were added in Discord either way and should still get today's codes.
        """
        job = await self._ask(
            CATCH_UP_CODES, {}, wait=self.CATCH_UP_WAIT_SECONDS, once=True, pickup_timeout=self.CATCH_UP_PICKUP
        )
        if job is None or job.status != DONE:
            return 0
        return int((job.result or {}).get("codes") or 0)

    async def rerun(self, gift_code: str, guild_id: int, *, is_operator: bool) -> CodeRerun:
        job = await self._ask(
            GIFT_RERUN, {"code": gift_code, "isOperator": is_operator}, wait=self.RERUN_WAIT_SECONDS, guild_id=guild_id
        )
        if job is None or job.status != DONE or not job.result:
            return CodeRerun(RERUN_UNAVAILABLE)
        names = ("status", "missing", "total", "wait_seconds", "run_seconds")
        fields = {name: job.result[name] for name in names if name in job.result}
        return CodeRerun(**fields)

    async def check_code(
        self, gift_code: str, *, guild_id: int, requester_id: int, channel_id: int | None = None
    ) -> dict[str, Any]:
        job = await self._ask(
            CHECK_CODE,
            {"code": gift_code, "channelId": channel_id},
            wait=self.CHECK_WAIT_SECONDS,
            guild_id=guild_id,
            user_id=requester_id,
        )
        if job is None or job.status != DONE or not job.result:
            return {"status": CHECK_UNAVAILABLE}
        return job.result
