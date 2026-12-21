"""POST /actions/{id}/execute: approve a drafted GitHub fix.

Every action is saved as a ``draft``; nothing happens until someone approves it
here. Claude then writes the change and the backend opens a draft pull request.
That takes minutes, so this endpoint only queues it and returns 202.

One approval starts one fix: ``enqueue_fix`` claims the action with a
conditional UPDATE and queues the job in the same transaction, so of two clicks
at the same moment one wins and the other gets a 409. ``worker.py`` does the
rest, surviving restarts, while ``progress`` and ``ci_status`` stream to the UI.

Linear tickets and Devin handoffs are drafts to copy. Sending them isn't built,
and the endpoint says so rather than pretending.
"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from supabase import Client

from dependencies import User, get_current_user, get_supabase
from services import access, code_fix, fix_jobs
from services.github_app import GitHubApp, get_github_app

router = APIRouter(prefix="/actions", tags=["actions"])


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


@router.post("/{action_id}/execute", response_model=ExecuteResponse)
async def execute_action(
    action_id: str,
    response: Response,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
    github: GitHubApp | None = Depends(get_github_app),
) -> ExecuteResponse:
    not_found = f"action {action_id} not found"
    action = await asyncio.to_thread(_get_action, sb, action_id)
    if action is None:
        raise HTTPException(404, not_found)
    await asyncio.to_thread(access.require_project, sb, user, action["project_id"], not_found=not_found)
    if action["status"] == "executed" and action.get("external_url"):
        return ExecuteResponse(externalUrl=action["external_url"], status="executed")
    if action["action_type"] != "github_pr":
        raise HTTPException(501, "only GitHub actions can be run; copy this draft instead")

    await _queue_fix(sb, github, user, action)
    response.status_code = 202
    return ExecuteResponse(status="executing")


async def _queue_fix(
    sb: Client, github: GitHubApp | None, user: User, action: dict[str, Any]
) -> None:
    if github is None:
        raise HTTPException(503, "GitHub isn't set up on this server")
    if missing := await asyncio.to_thread(code_fix.preflight, sb, user, action["project_id"]):
        raise HTTPException(409, missing)
    result = await asyncio.to_thread(fix_jobs.enqueue, sb, action["id"], user.id)
    if result == "too_many":
        raise HTTPException(429, f"you already have {fix_jobs.MAX_WRITING_PER_USER} fixes being written")
    if result == "over_budget":
        raise HTTPException(429, "your recent and unfinished fixes use up the daily spending limit; try again when one finishes, or tomorrow")
    if result != "queued":
        raise HTTPException(409, f"action {action['id']} is already running or done")
