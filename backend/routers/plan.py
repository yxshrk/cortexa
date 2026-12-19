"""POST /plan/generate — synthesize → categorize → draft actions.

Asynchronous: the request returns ``{runId, week_start, status:"running"}`` as
soon as the generation_runs row is written. The pipeline runs in a FastAPI
background task and persists structured progress events onto
``generation_runs.progress`` (jsonb array) at every phase. The frontend
subscribes via Supabase Realtime and renders a live trace.

Idempotency is enforced by the database: the partial unique index
``generation_runs_one_active_uniq`` admits at most one row with status in
('queued','running') per (project_id, week_start, kind). A second concurrent
/plan/generate for the same week trips the index → 409. A client-supplied
``idempotency_key`` that was already used for this week returns the original
run with 200 instead.

Run outcome:
  * ``ready``  — the plan is saved (an item may have no drafts if drafting failed).
  * ``error``  — a stage or the save failed, or the run took too long;
                 ``error`` holds the message and the trace has the details.

The plan is written from the notes and documents of the last seven days and filed
under the current ISO week. Generating again in the same week replaces it, in one
transaction at the very end (``save_plan``), so a run that fails or times out at
any stage leaves the last plan as it was.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from supabase import Client

from dependencies import User, get_current_user, get_supabase
from services import (
    access,
    action_drafter,
    categorizer,
    code_refs,
    progress,
    runs,
    synthesizer,
)
from services.github_app import GitHubError, get_github_app
from services.llm import EmitFn
from services.sources import label_sources
from services.workspace import Workspace

router = APIRouter(prefix="/plan", tags=["plan"])
log = logging.getLogger(__name__)

RUN_KIND = "plan"
LOOKBACK_DAYS = 7
LOAD_LIMIT = 200

# Coarse phase weights so the percent advances smoothly across the run.
PCT_AFTER_LOAD = 10
PCT_AFTER_SYNTH = 35
PCT_AFTER_CATEGORIZE = 50
PCT_BEFORE_FINALIZE = 95
PCT_DONE = 100
DRAFT_CONCURRENCY = 4


# ─── request / response ───────────────────────────────────────────────────────
class GenerateBody(BaseModel):
    projectId: str
    idempotency_key: str | None = Field(
        default=None,
        description=(
            "Optional client-supplied idempotency key. A repeat request with the "
            "same (project, week, key) returns the original run instead of 409ing."
        ),
    )


class GenerateResponse(BaseModel):
    runId: str
    week_start: str
    status: str
    knowledgeDocumentId: str | None = None


# ─── helpers ──────────────────────────────────────────────────────────────────
def current_iso_week_bounds(today: date | None = None) -> tuple[date, date]:
    """Monday..Sunday of the ISO week containing ``today`` (UTC by default)."""
    today = today or datetime.now(UTC).date()
    monday = today - timedelta(days=today.weekday())
    return monday, monday + timedelta(days=6)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# ─── endpoint ─────────────────────────────────────────────────────────────────
@router.post(
    "/generate",
    response_model=GenerateResponse,
)
async def generate_plan(
    body: GenerateBody,
    bg: BackgroundTasks,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
) -> GenerateResponse:
    await asyncio.to_thread(access.require_project, sb, user, body.projectId)

    week_start, week_end = current_iso_week_bounds()

    if body.idempotency_key:
        prior = await asyncio.to_thread(
            _select_run_by_idem_key, sb, body.projectId, week_start, body.idempotency_key
        )
        if prior:
            doc_id = await asyncio.to_thread(_lookup_doc_id, sb, body.projectId, week_start)
            return GenerateResponse(
                runId=str(prior["id"]),
                week_start=week_start.isoformat(),
                status=str(prior["status"]),
                knowledgeDocumentId=doc_id,
            )

    # Release the index slot held by any run orphaned by a restart/crash.
    await asyncio.to_thread(
        runs.reap_stale_runs, sb, project_id=body.projectId, kind=RUN_KIND
    )

    try:
        run_id = await asyncio.to_thread(
            _insert_run,
            sb,
            body.projectId,
            week_start,
            body.idempotency_key or str(uuid4()),
        )
    except Exception as e:
        if not runs.is_unique_violation(e):
            log.exception("generation_runs insert failed")
            raise HTTPException(500, f"generation_runs insert failed: {e}") from e
        existing = await asyncio.to_thread(
            runs.select_active_run,
            sb,
            project_id=body.projectId,
            kind=RUN_KIND,
            week_start=week_start.isoformat(),
        )
        raise HTTPException(
            status_code=409,
            detail={
                "runId": existing.get("id") if existing else None,
                "status": existing.get("status") if existing else "running",
                "message": "another plan generation is already in flight for this week",
            },
        ) from e

    bg.add_task(
        _run_pipeline_safe,
        project_id=body.projectId,
        user_id=user.id,
        run_id=run_id,
        week_start=week_start,
        week_end=week_end,
    )
    return GenerateResponse(
        runId=run_id,
        week_start=week_start.isoformat(),
        status="running",
    )


# ─── pipeline (background) ────────────────────────────────────────────────────
async def _run_pipeline_safe(
    *,
    project_id: str,
    user_id: str,
    run_id: str,
    week_start: date,
    week_end: date,
) -> None:
    """Top-level wrapper that always finalizes the run row, even on crash."""
    # get_supabase() is lru_cached, so this is the same client the request used.
    sb = get_supabase()

    async def emit(event: dict[str, Any]) -> None:
        await progress.append_event_async(sb, run_id, event)

    try:
        await emit({"phase": "load", "kind": "start", "message": "Plan generation started", "percent": 0})
        await asyncio.wait_for(
            _run_pipeline(
                sb=sb,
                project_id=project_id,
                user_id=user_id,
                run_id=run_id,
                week_start=week_start,
                week_end=week_end,
                emit=emit,
            ),
            timeout=runs.MAX_RUN_DURATION.total_seconds(),
        )
    except TimeoutError:
        log.error("plan pipeline exceeded %s (run=%s)", runs.MAX_RUN_DURATION, run_id)
        msg = f"Pipeline exceeded {runs.MAX_RUN_DURATION} and was stopped"
        await emit({"phase": "finalize", "kind": "error", "message": msg})
        await asyncio.to_thread(runs.mark_run_error, sb, run_id, msg)
    except Exception as e:
        log.exception("plan pipeline failed (run=%s)", run_id)
        await emit({"phase": "finalize", "kind": "error", "message": f"Pipeline failed: {e}"})
        await asyncio.to_thread(runs.mark_run_error, sb, run_id, str(e))


async def _run_pipeline(
    *,
    sb: Client,
    project_id: str,
    user_id: str,
    run_id: str,
    week_start: date,
    week_end: date,
    emit: EmitFn,
) -> None:
    cutoff = (datetime.now(UTC) - timedelta(days=LOOKBACK_DAYS)).isoformat()

    # ── load ─────────────────────────────────────────────────────────────
    notes, context = await asyncio.gather(
        asyncio.to_thread(_select_recent, sb, "meeting_notes", "id,type,text,ts", project_id, cutoff),
        asyncio.to_thread(
            _select_recent,
            sb,
            "project_context",
            "id,source,title,snippet,full_text,author",
            project_id,
            cutoff,
        ),
    )
    await emit(
        {
            "phase": "load",
            "kind": "end",
            "message": f"Loaded {_plural(len(notes), 'meeting note')} and "
            f"{_plural(len(context), 'project_context row')}",
            "percent": PCT_AFTER_LOAD,
            "extra": {"notes": len(notes), "context": len(context)},
        }
    )

    # ── synthesize (raises on LLM failure → run ends 'error') ─────────────
    await emit(
        {
            "phase": "synthesize",
            "kind": "start",
            "message": "Synthesizing weekly summary, themes, decisions, blockers, open questions",
            "percent": PCT_AFTER_LOAD,
        }
    )
    synthesis = await synthesizer.synthesize(notes=notes, context=context, emit=emit)
    doc = synthesis.document
    await emit(
        {
            "phase": "synthesize",
            "kind": "end",
            "message": "Synthesis ready: "
            + ", ".join(
                _plural(len(doc.get(key) or []), label)
                for key, label in (
                    ("themes", "theme"),
                    ("decisions", "decision"),
                    ("blockers", "blocker"),
                    ("open_questions", "open question"),
                )
            ),
            "percent": PCT_AFTER_SYNTH,
        }
    )

    # ── categorize (raises on LLM failure → run ends 'error') ─────────────
    await emit(
        {
            "phase": "categorize",
            "kind": "start",
            "message": "Categorizing into bug fixes / new features / maintenance",
            "percent": PCT_AFTER_SYNTH,
        }
    )
    sources = label_sources(
        notes, context, shown={*synthesis.note_ids, *synthesis.context_ids}
    )
    plan_items = await categorizer.categorize(doc, sources, emit=emit)
    repo = await _load_repository(sb, project_id, user_id, emit)

    await emit(
        {
            "phase": "categorize",
            "kind": "end",
            "message": f"{_plural(len(plan_items), 'plan item')} found",
            "percent": PCT_AFTER_CATEGORIZE,
            "extra": {"items": len(plan_items)},
        }
    )

    # ── draft actions, then save everything at once ──────────────────────
    items = await _draft_all(plan_items, repo, emit)
    document = {
        **doc,
        "source_meeting_note_ids": synthesis.note_ids,
        "source_project_context_ids": synthesis.context_ids,
    }
    params = {"p_run_id": run_id, "p_week_end": week_end.isoformat(), "p_document": document, "p_items": items}
    doc_id = (await asyncio.to_thread(sb.rpc("save_plan", params).execute)).data
    if not doc_id:
        raise RuntimeError("the run was stopped before its plan was saved")

    actions = sum(len(i["actions"]) for i in items)
    await emit(
        {
            "phase": "finalize",
            "kind": "end",
            "message": f"Done. {_plural(len(items), 'plan item')}, {_plural(actions, 'action draft')}.",
            "percent": PCT_DONE,
            "extra": {"items": len(items), "actions": actions, "knowledge_document_id": doc_id},
        }
    )


async def _load_repository(sb: Client, project_id: str, user_id: str, emit: EmitFn) -> Workspace | None:
    """The linked repository, for file suggestions. The plan is still useful
    without them, so a failure is reported and skipped."""
    try:
        return await code_refs.load(sb, get_github_app(), project_id, user_id)
    except GitHubError as e:
        log.warning("project %s: no file suggestions: %s", project_id, e)
        reason = str(e)
    except Exception:
        log.exception("project %s: no file suggestions", project_id)
        reason = "the repository couldn't be read"
    await emit({"phase": "draft_actions", "kind": "info", "message": f"No file suggestions: {reason}"})
    return None


async def _draft_all(
    plan_items: list[dict[str, Any]], repo: Workspace | None, emit: EmitFn
) -> list[dict[str, Any]]:
    """Stage 3: add related files and action drafts to each item, a few at a time.
    Returns the items in the form ``save_plan`` takes."""
    slots = asyncio.Semaphore(DRAFT_CONCURRENCY)
    done = 0

    async def draft(item: dict[str, Any]) -> dict[str, Any]:
        nonlocal done
        async with slots:
            refs = await code_refs.find(repo, item)
            drafts = await action_drafter.draft_actions(item=item, code_refs=refs, emit=emit)
        for d in drafts:
            if d["action_type"] == "github_pr":
                d["payload"] = code_refs.ground(d["payload"], repo, refs)
        done += 1
        await emit(
            {
                "phase": "draft_actions",
                "kind": "progress",
                "message": f"Drafted actions for: {item['title']}",
                "percent": PCT_AFTER_CATEGORIZE
                + (PCT_BEFORE_FINALIZE - PCT_AFTER_CATEGORIZE) * done // len(plan_items),
                "extra": {"index": done, "total": len(plan_items)},
            }
        )
        return {
            **{k: item[k] for k in ("category", "title", "description", "next_step", "confidence")},
            "code_refs": refs,
            "sources": [{s.column: s.id} for s in item["sources"]],
            "actions": drafts,
        }

    return list(await asyncio.gather(*(draft(i) for i in plan_items)))


# ─── DB helpers (sync; always called via asyncio.to_thread) ───────────────────
def _insert_run(sb: Client, project_id: str, week_start: date, idem_key: str) -> str:
    rows = (
        sb.table("generation_runs")
        .insert(
            {
                "project_id": project_id,
                "kind": RUN_KIND,
                "week_start": week_start.isoformat(),
                "idempotency_key": idem_key,
                "status": "running",
                "started_at": runs.now_iso(),
            }
        )
        .execute()
        .data
        or []
    )
    if not rows or not rows[0].get("id"):
        raise RuntimeError("generation_runs insert returned no id")
    return str(rows[0]["id"])


def _select_run_by_idem_key(
    sb: Client, project_id: str, week_start: date, idem_key: str
) -> dict[str, Any] | None:
    rows = (
        sb.table("generation_runs")
        .select("id,status")
        .eq("project_id", project_id)
        .eq("week_start", week_start.isoformat())
        .eq("idempotency_key", idem_key)
        .limit(1)
        .execute()
        .data
        or []
    )
    return rows[0] if rows else None


def _select_recent(
    sb: Client, table: str, columns: str, project_id: str, cutoff_iso: str
) -> list[dict[str, Any]]:
    return (
        sb.table(table)
        .select(columns)
        .eq("project_id", project_id)
        .gte("ts", cutoff_iso)
        .order("ts", desc=True)
        .limit(LOAD_LIMIT)
        .execute()
        .data
        or []
    )


def _lookup_doc_id(sb: Client, project_id: str, week_start: date) -> str | None:
    rows = (
        sb.table("knowledge_documents")
        .select("id")
        .eq("project_id", project_id)
        .eq("week_start", week_start.isoformat())
        .limit(1)
        .execute()
        .data
        or []
    )
    return rows[0]["id"] if rows else None
