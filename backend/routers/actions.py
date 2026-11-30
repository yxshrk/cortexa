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
guarantee degrades from exactly-once to at-least-once, which is the honest
best without an idempotency key on the external API.

The Linear / GitHub / Devin executors are stubs that log the payload and
return a placeholder URL (see services/executors.py).
"""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from supabase import Client

from dependencies import get_supabase, require_demo_token
from services import executors, runs

router = APIRouter(prefix="/actions", tags=["actions"])
log = logging.getLogger(__name__)

CLAIMABLE_STATUSES = ("draft", "failed")
# Executors are single HTTP calls; nothing legitimate holds a claim this long.
STALE_CLAIM_AFTER = timedelta(minutes=10)


class ExecuteResponse(BaseModel):
    externalUrl: str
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
        .update({"status": "failed"})
        .eq("id", action_id)
        .eq("status", "executing")
        .lt("claimed_at", cutoff)
        .execute()
        .data
    )
    if released:
        log.warning("released stale execution claim on action %s", action_id)


def _claim(sb: Client, action_id: str) -> bool:
    """Atomically move a draft/failed action to 'executing'. True if we won."""
    claimed = (
        sb.table("generated_actions")
        .update({"status": "executing", "claimed_at": runs.now_iso()})
        .eq("id", action_id)
        .in_("status", list(CLAIMABLE_STATUSES))
        .execute()
        .data
        or []
    )
    return bool(claimed)


def _set_status(sb: Client, action_id: str, fields: dict[str, Any]) -> None:
    sb.table("generated_actions").update(fields).eq("id", action_id).execute()


def _already_executed(action: dict[str, Any]) -> ExecuteResponse | None:
    if action.get("status") == "executed" and action.get("external_url"):
        return ExecuteResponse(externalUrl=action["external_url"], status="executed")
    return None


@router.post(
    "/{action_id}/execute",
    response_model=ExecuteResponse,
    dependencies=[Depends(require_demo_token)],
)
async def execute_action(
    action_id: str, sb: Client = Depends(get_supabase)
) -> ExecuteResponse:
    action = await asyncio.to_thread(_get_action, sb, action_id)
    if action is None:
        raise HTTPException(404, f"action {action_id} not found")
    if done := _already_executed(action):
        return done

    handler = executors.DISPATCH.get(action.get("action_type"))
    if handler is None:
        raise HTTPException(400, f"unknown action_type: {action.get('action_type')!r}")

    if action.get("status") == "executing":
        await asyncio.to_thread(_release_stale_claim, sb, action_id)
    if not await asyncio.to_thread(_claim, sb, action_id):
        # Lost the race (or the row isn't in a claimable state). Re-read so a
        # late duplicate click still gets the URL the winner stored.
        current = await asyncio.to_thread(_get_action, sb, action_id)
        if current and (done := _already_executed(current)):
            return done
        status = (current or {}).get("status")
        raise HTTPException(409, f"action {action_id} is {status!r}; not executable")

    try:
        url = await handler(action.get("payload") or {})
    except Exception as e:
        log.exception("action %s execution failed", action_id)
        await asyncio.to_thread(_set_status, sb, action_id, {"status": "failed"})
        raise HTTPException(502, f"executor failed: {e}") from e

    try:
        await asyncio.to_thread(
            _set_status, sb, action_id, {"status": "executed", "external_url": url}
        )
    except Exception as e:
        # The external side effect happened; make sure the URL isn't lost.
        log.exception("action %s executed (%s) but recording it failed", action_id, url)
        raise HTTPException(500, f"executed ({url}) but failed to record status: {e}") from e
    return ExecuteResponse(externalUrl=url, status="executed")
