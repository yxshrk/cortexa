"""POST /actions/{id}/execute — dispatch a generated_action to its executor.

Every drafted action is inserted with ``status='draft'``; nothing reaches an
external system until a human calls this endpoint.

Exactly-once dispatch is enforced by the database, not by a read-then-check:
the row is *claimed* with a single conditional UPDATE

    UPDATE generated_actions SET status='executing'
     WHERE id = :id AND status IN ('draft','failed')
    RETURNING *

and only the request that gets the row back runs the executor. A concurrent
second click gets nothing back and receives either the stored URL (if the
first already finished) or 409. ``failed`` rows can be retried.

If the server dies between the claim and the final write, the row would stay
'executing' forever. Claims older than ``STALE_CLAIM_AFTER`` are therefore
released back to 'failed' (and so become retryable). In that crash case the
guarantee degrades from exactly-once to at-least-once for executors without an
idempotency key on the external API.

``github_pr`` is real: Claude writes the change and the backend opens a draft
PR (services/code_fix.py). That takes minutes, so the request claims the action
and returns 202, and a background task finishes it while ``progress`` streams
to the UI over Realtime. Its branch name contains the action id, so a retry
after a crash returns the PR that already exists instead of opening another.

The Linear and Devin executors are stubs that log the payload and return a
placeholder URL (services/executors.py).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from pydantic import BaseModel
from supabase import Client

from dependencies import User, get_current_user, get_supabase
from services import access, code_fix, executors, runs
from services.code_agent import CodeAgentError
from services.github_app import GitHubApp, GitHubError, get_github_app

router = APIRouter(prefix="/actions", tags=["actions"])
log = logging.getLogger(__name__)

CLAIMABLE_STATUSES = ("draft", "failed")
# Hard cap on writing a fix (asyncio.timeout below).
MAX_FIX_DURATION = timedelta(minutes=15)
# Anything claimed for longer was abandoned by a crash or restart.
STALE_CLAIM_AFTER = timedelta(minutes=20)
assert STALE_CLAIM_AFTER > MAX_FIX_DURATION
# Each fix holds a repository in memory and spends Claude credit.
MAX_FIXES_PER_USER = 2
MAX_FIXES_AT_ONCE = 4
_fix_slots = asyncio.Semaphore(MAX_FIXES_AT_ONCE)


class ExecuteResponse(BaseModel):
    externalUrl: str | None = None
    status: str


def _get_action(sb: Client, action_id: str) -> dict[str, Any] | None:
    rows = (
        sb.table("generated_actions")
        .select("*")
        .eq("id", action_id)
        .limit(1)
        .execute()
        .data
        or []
    )
    return rows[0] if rows else None


def _release_stale_claim(sb: Client, action_id: str) -> None:
    """Return a claim abandoned by a crashed request to 'failed'."""
    cutoff = (datetime.now(UTC) - STALE_CLAIM_AFTER).isoformat()
    released = (
        sb.table("generated_actions")
        .update({"status": "failed", "progress": None, "error": "interrupted by a server restart"})
        .eq("id", action_id)
        .eq("status", "executing")
        .lt("claimed_at", cutoff)
        .execute()
        .data
    )
    if released:
        log.warning("released stale execution claim on action %s", action_id)


def _running_fixes(sb: Client, user: User) -> int:
    cutoff = (datetime.now(UTC) - STALE_CLAIM_AFTER).isoformat()
    rows = (
        sb.table("generated_actions")
        .select("id")
        .eq("executed_by", user.id)
        .eq("action_type", "github_pr")
        .eq("status", "executing")
        .gte("claimed_at", cutoff)
        .execute()
        .data
    )
    return len(rows or [])


def _claim(sb: Client, action_id: str, user: User) -> str | None:
    """Atomically move a draft/failed action to 'executing'.

    Returns the claim's timestamp if we won, which later writes must match."""
    claimed_at = runs.now_iso()
    claimed = (
        sb.table("generated_actions")
        .update(
            {
                "status": "executing",
                "claimed_at": claimed_at,
                "executed_by": user.id,
                "error": None,
                "progress": None,
            }
        )
        .eq("id", action_id)
        .in_("status", list(CLAIMABLE_STATUSES))
        .execute()
        .data
        or []
    )
    return claimed_at if claimed else None


def _update_claimed(sb: Client, action_id: str, claim: str, fields: dict[str, Any]) -> None:
    """Write only while we still hold the claim, so a job that outlived it can't
    overwrite whoever took over."""
    updated = (
        sb.table("generated_actions")
        .update(fields)
        .eq("id", action_id)
        .eq("status", "executing")
        .eq("claimed_at", claim)
        .execute()
        .data
    )
    if not updated:
        log.warning("action %s: claim %s no longer held; dropped %s", action_id, claim, fields)


def _already_executed(action: dict[str, Any]) -> ExecuteResponse | None:
    if action.get("status") == "executed" and action.get("external_url"):
        return ExecuteResponse(externalUrl=action["external_url"], status="executed")
    return None


@router.post("/{action_id}/execute", response_model=ExecuteResponse)
async def execute_action(
    action_id: str,
    bg: BackgroundTasks,
    response: Response,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
    github: GitHubApp | None = Depends(get_github_app),
) -> ExecuteResponse:
    action = await asyncio.to_thread(_get_action, sb, action_id)
    if action is None:
        raise HTTPException(404, f"action {action_id} not found")
    await asyncio.to_thread(access.require_project, sb, user, action["project_id"])
    if done := _already_executed(action):
        return done

    is_fix = action.get("action_type") == "github_pr"
    handler = executors.DISPATCH.get(action.get("action_type"))
    if is_fix:
        if github is None:
            raise HTTPException(503, "GitHub isn't set up on this server")
        if missing := await asyncio.to_thread(code_fix.preflight, sb, user, action["project_id"]):
            raise HTTPException(409, missing)
        if await asyncio.to_thread(_running_fixes, sb, user) >= MAX_FIXES_PER_USER:
            raise HTTPException(429, f"you already have {MAX_FIXES_PER_USER} fixes running")
    elif handler is None:
        raise HTTPException(400, f"unknown action_type: {action.get('action_type')!r}")

    if action.get("status") == "executing":
        await asyncio.to_thread(_release_stale_claim, sb, action_id)
    claim = await asyncio.to_thread(_claim, sb, action_id, user)
    if claim is None:
        # Lost the race (or the row isn't in a claimable state). Re-read so a
        # late duplicate click still gets the URL the winner stored.
        current = await asyncio.to_thread(_get_action, sb, action_id)
        if current and (done := _already_executed(current)):
            return done
        status = (current or {}).get("status")
        raise HTTPException(409, f"action {action_id} is {status!r}; not executable")

    if is_fix:
        bg.add_task(_run_fix, sb=sb, app=github, user=user, action=action, claim=claim)
        response.status_code = 202
        return ExecuteResponse(status="executing")

    try:
        url = await handler(action.get("payload") or {})
    except Exception as e:
        log.exception("action %s execution failed", action_id)
        await asyncio.to_thread(
            _update_claimed, sb, action_id, claim, {"status": "failed", "error": str(e)[:1000]}
        )
        raise HTTPException(502, f"executor failed: {e}") from e

    try:
        await asyncio.to_thread(
            _update_claimed, sb, action_id, claim, {"status": "executed", "external_url": url}
        )
    except Exception as e:
        # The external side effect happened; make sure the URL isn't lost.
        log.exception("action %s executed (%s) but recording it failed", action_id, url)
        raise HTTPException(500, f"executed ({url}) but failed to record status: {e}") from e
    return ExecuteResponse(externalUrl=url, status="executed")


async def _run_fix(
    *, sb: Client, app: GitHubApp, user: User, action: dict[str, Any], claim: str
) -> None:
    """Background half of a github_pr execution. Always ends the claim."""
    action_id = action["id"]

    async def write(fields: dict[str, Any]) -> None:
        await asyncio.to_thread(_update_claimed, sb, action_id, claim, fields)

    async def on_progress(message: str) -> None:
        try:
            await write({"progress": message[:200]})
        except Exception as e:  # noqa: BLE001 — cosmetic; must not sink the fix
            log.warning("action %s: progress update failed: %s", action_id, e)

    try:
        # The wait for a slot counts towards the cap, so the claim can't go stale.
        async with asyncio.timeout(MAX_FIX_DURATION.total_seconds()), _fix_slots:
            url = await code_fix.run(
                sb=sb, app=app, user=user, action=action, on_progress=on_progress
            )
        result = {"status": "executed", "external_url": url}
    except (GitHubError, CodeAgentError) as e:
        log.info("action %s: no fix: %s", action_id, e)
        result = {"status": "failed", "error": str(e)[:1000]}
    except TimeoutError:
        log.error("action %s: fix exceeded %s", action_id, MAX_FIX_DURATION)
        result = {"status": "failed", "error": f"took longer than {MAX_FIX_DURATION} and was stopped"}
    except Exception:
        log.exception("action %s: fix crashed", action_id)
        result = {"status": "failed", "error": "something went wrong on the server"}
    try:
        await write({**result, "progress": None})
    except Exception:
        # The stale-claim release makes it retryable, and a retry finds the PR.
        log.exception("action %s finished (%s) but recording it failed", action_id, result)
