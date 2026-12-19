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
  * ``ready``  — all stages completed (individual action drafts may be empty).
  * ``error``  — synthesis or categorization failed, or anything unexpected;
                 ``error`` holds the message and the trace has the details.

Re-running for the same week replaces that week's knowledge document and its
plan_items (and, via ON DELETE CASCADE, their generated_actions) — but only
after both synthesis and categorization succeeded, so a re-run that fails in
either LLM stage leaves the last good document and plan untouched.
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
from services.sources import Source, label_sources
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
            "id,source,title,snippet,author,ref_url,ts",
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

    # Both LLM stages succeeded. Only now overwrite this week's document, so a
    # re-run that fails above leaves the last good document and plan untouched.
    doc_id = await asyncio.to_thread(
        _upsert_knowledge_document,
        sb,
        project_id,
        week_start,
        week_end,
        doc,
        synthesis.note_ids,
        synthesis.context_ids,
    )
    try:
        items, inserted_actions = await _replace_plan_items(
            sb=sb,
            project_id=project_id,
            run_id=run_id,
            doc_id=doc_id,
            items=plan_items,
            repo=repo,
            emit=emit,
        )
    except Exception:
        await asyncio.to_thread(_set_doc_status, sb, doc_id, "error")
        raise

    # ── finalize ─────────────────────────────────────────────────────────
    await asyncio.to_thread(_set_doc_status, sb, doc_id, "ready")
    await asyncio.to_thread(runs.finish_run, sb, run_id)
    await emit(
        {
            "phase": "finalize",
            "kind": "end",
            "message": f"Done. {_plural(items, 'plan item')}, "
            f"{_plural(inserted_actions, 'action draft')}.",
            "percent": PCT_DONE,
            "extra": {"items": items, "actions": inserted_actions, "knowledge_document_id": doc_id},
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


async def _replace_plan_items(
    *,
    sb: Client,
    project_id: str,
    run_id: str,
    doc_id: str,
    items: list[dict[str, Any]],
    repo: Workspace | None,
    emit: EmitFn,
) -> tuple[int, int]:
    """Swap last run's items for ``items``, then draft actions for each (stage 3).
    Returns (plan items written, action drafts written)."""
    await asyncio.to_thread(_delete_plan_items_for_doc, sb, doc_id)
    await emit(
        {
            "phase": "categorize",
            "kind": "end",
            "message": f"{_plural(len(items), 'plan item')} drafted",
            "percent": PCT_AFTER_CATEGORIZE,
            "extra": {"items": len(items)},
        }
    )

    written_items = 0
    inserted_actions = 0
    for idx, item in enumerate(items):
        await emit(
            {
                "phase": "draft_actions",
                "kind": "progress",
                "message": f"Drafting actions for: {item.get('title') or '(untitled)'}",
                "percent": PCT_AFTER_CATEGORIZE
                + int((PCT_BEFORE_FINALIZE - PCT_AFTER_CATEGORIZE) * idx / len(items)),
                "extra": {"index": idx, "total": len(items)},
            }
        )
        refs = await code_refs.find(repo, item)
        try:
            plan_item_id = await asyncio.to_thread(
                _insert_plan_item, sb, project_id, run_id, doc_id, item, refs
            )
        except Exception as e:  # noqa: BLE001 — one bad row shouldn't sink the run
            log.warning("plan_items insert failed: %s", e)
            await emit({"phase": "draft_actions", "kind": "error", "message": f"plan_items insert failed: {e}"})
            continue
        written_items += 1

        drafts = await action_drafter.draft_actions(item=item, code_refs=refs, emit=emit)
        for draft in drafts:
            if draft["action_type"] == "github_pr":
                draft["payload"] = code_refs.ground(draft["payload"], repo, refs)
        inserted_actions += await asyncio.to_thread(
            _insert_action_drafts, sb, project_id, run_id, plan_item_id, drafts
        )
    return written_items, inserted_actions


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


def _upsert_knowledge_document(
    sb: Client,
    project_id: str,
    week_start: date,
    week_end: date,
    doc: dict[str, Any],
    note_ids: list[str],
    context_ids: list[str],
) -> str:
    row = {
        "project_id": project_id,
        "week_start": week_start.isoformat(),
        "week_end": week_end.isoformat(),
        "status": "generating",
        "summary": doc.get("summary") or "",
        "themes": doc.get("themes") or [],
        "decisions": doc.get("decisions") or [],
        "blockers": doc.get("blockers") or [],
        "open_questions": doc.get("open_questions") or [],
        "source_meeting_note_ids": note_ids,
        "source_project_context_ids": context_ids,
    }
    rows = (
        sb.table("knowledge_documents")
        .upsert(row, on_conflict="project_id,week_start")
        .execute()
        .data
        or []
    )
    if rows:
        return rows[0]["id"]
    doc_id = _lookup_doc_id(sb, project_id, week_start)
    if not doc_id:
        raise RuntimeError("knowledge_documents upsert returned no row")
    return doc_id


def _insert_plan_item(
    sb: Client,
    project_id: str,
    run_id: str,
    doc_id: str,
    item: dict[str, Any],
    refs: list[dict[str, Any]],
) -> str:
    rows = (
        sb.table("plan_items")
        .insert(
            {
                "knowledge_document_id": doc_id,
                "project_id": project_id,
                "generation_run_id": run_id,
                "category": item["category"],
                "title": item["title"],
                "description": item.get("description"),
                "code_refs": refs,
                "next_step": item.get("next_step"),
                "confidence": item.get("confidence"),
            }
        )
        .execute()
        .data
        or []
    )
    if not rows or not rows[0].get("id"):
        raise RuntimeError("plan_items insert returned no id")
    plan_item_id = str(rows[0]["id"])
    _insert_sources(sb, project_id, plan_item_id, item.get("sources") or [])
    return plan_item_id


def _insert_sources(sb: Client, project_id: str, plan_item_id: str, sources: list[Source]) -> None:
    """Link the item to the notes and documents it came from."""
    links = [
        {"project_id": project_id, "plan_item_id": plan_item_id,
         "meeting_note_id": None, "project_context_id": None, s.column: s.id}
        for s in sources
    ]
    if not links:
        return
    try:
        sb.table("plan_item_sources").insert(links).execute()
    except Exception as e:  # noqa: BLE001 — e.g. a note deleted meanwhile; keep the item
        log.warning("plan_item_sources insert failed for %s: %s", plan_item_id, e)


def _insert_action_drafts(
    sb: Client,
    project_id: str,
    run_id: str,
    plan_item_id: str,
    drafts: list[dict[str, Any]],
) -> int:
    """Insert every draft with status='draft' (human approval required).
    Returns how many were written; per-row failures are logged and skipped."""
    written = 0
    for draft in drafts:
        try:
            sb.table("generated_actions").insert(
                {
                    "plan_item_id": plan_item_id,
                    "project_id": project_id,
                    "generation_run_id": run_id,
                    "action_type": draft["action_type"],
                    "payload": draft["payload"],
                    "status": "draft",
                }
            ).execute()
            written += 1
        except Exception as e:  # noqa: BLE001
            log.warning("generated_actions insert failed: %s", e)
    return written


def _delete_plan_items_for_doc(sb: Client, doc_id: str) -> None:
    """Clear the last plan, except items whose action is running or done: those
    have a pull request (or are about to), and deleting them would lose its link.

    Unstarted actions go first, in one conditional delete, so a click on Execute
    at the same moment either claims the action (and keeps it) or finds it gone.
    """
    items = (
        sb.table("plan_items").select("id").eq("knowledge_document_id", doc_id).execute().data or []
    )
    ids = [i["id"] for i in items]
    if not ids:
        return
    sb.table("generated_actions").delete().in_("plan_item_id", ids).in_(
        "status", ["draft", "failed"]
    ).execute()
    kept = (
        sb.table("generated_actions").select("plan_item_id").in_("plan_item_id", ids).execute().data
        or []
    )
    unstarted = set(ids) - {a["plan_item_id"] for a in kept}
    if unstarted:
        sb.table("plan_items").delete().in_("id", sorted(unstarted)).execute()


def _set_doc_status(sb: Client, doc_id: str, status: str) -> None:
    try:
        sb.table("knowledge_documents").update({"status": status}).eq("id", doc_id).execute()
    except Exception as e:  # noqa: BLE001
        log.warning("failed to set knowledge_documents %s status=%s: %s", doc_id, status, e)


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
