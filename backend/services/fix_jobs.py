"""The queue of code fixes, as the API and the worker see it.

The rules (one active job per action, leases, limits) live in SQL functions, in
``supabase/migrations/20261219090000_fix_jobs.sql``, so they hold however many
API and worker processes there are.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from supabase import Client

from services.code_agent import Budget
from settings import get_settings

log = logging.getLogger(__name__)

LEASE_SECONDS = 120
HEARTBEAT_SECONDS = 30
SAVE_TIMEOUT_SECONDS = 20
SAVE_RETRIES = (1, 3, 6)
# When a worker dies, another takes its job over, at most this many times in a
# row: the third crash ends the job. Finishing a stage resets the count.
MAX_CRASHES = 2
MAX_WRITING_PER_USER = 2


class LeaseLost(Exception):
    """Another worker has this job now, or its action was deleted."""


def enqueue(sb: Client, action_id: str, user_id: str) -> str:
    """'queued', 'not_claimable', 'too_many' or 'over_budget'."""
    settings = get_settings()
    return sb.rpc(
        "enqueue_fix",
        {
            "p_action_id": action_id,
            "p_user_id": user_id,
            "p_max_writing": MAX_WRITING_PER_USER,
            "p_max_fix_usd": settings.max_usd_per_fix,
            "p_max_daily_usd": settings.max_usd_per_user_per_day,
        },
    ).execute().data


class Job:
    """A leased job. Every write checks that the lease is still ours."""

    def __init__(self, sb: Client, row: dict[str, Any]):
        self.sb = sb
        self.row = row
        self.budget = Budget(get_settings().max_usd_per_fix, float(row.get("cost_usd") or 0))

    @classmethod
    async def claim(cls, sb: Client) -> Job | None:
        params = {"p_lease_seconds": LEASE_SECONDS, "p_max_crashes": MAX_CRASHES}
        rows = (await asyncio.to_thread(sb.rpc("claim_fix_job", params).execute)).data
        return cls(sb, rows[0]) if rows else None

    @property
    def id(self) -> str:
        return self.row["id"]

    async def save(
        self, job: dict[str, Any] | None = None, action: dict[str, Any] | None = None, *, delay: int = 0
    ) -> None:
        """Update the job and its action together, and renew the lease. Tries
        again if the database is briefly away: these results are worth keeping."""
        for pause in SAVE_RETRIES:
            try:
                return await self._save(job, action, delay)
            except LeaseLost:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("job %s: saving failed, trying again: %r", self.id, e)
                await asyncio.sleep(pause)
        await self._save(job, action, delay)

    async def renew(self) -> None:
        """Keep the lease for longer. Raises LeaseLost if it is gone."""
        await self._save({}, {}, 0)

    async def progress(self, message: str) -> None:
        """Tell the user what is happening. Losing one of these is harmless."""
        try:
            await self._save({}, {"progress": message[:200]}, 0)
        except LeaseLost:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("job %s: progress update failed: %r", self.id, e)

    async def _save(self, job: dict[str, Any] | None, action: dict[str, Any] | None, delay: int) -> None:
        job = {**(job or {}), "cost_usd": round(self.budget.spent_usd, 4)}
        params = {
            "p_job_id": self.id,
            "p_lease": self.row["lease"],
            "p_lease_seconds": LEASE_SECONDS,
            "p_job": job,
            "p_action": action or {},
            "p_delay_seconds": delay,
        }
        # A request that hangs must not outlive the lease unnoticed.
        async with asyncio.timeout(SAVE_TIMEOUT_SECONDS):
            result = await asyncio.to_thread(self.sb.rpc("save_fix_job", params).execute)
        if not result.data:
            raise LeaseLost(self.id)
        self.row.update(job)
