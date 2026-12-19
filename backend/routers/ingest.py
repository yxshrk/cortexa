"""POST /ingest/hyperspell: copy Slack, Drive and Notion into Postgres.

For each source: list what Hyperspell has, fetch the documents, split the new
and changed ones into passages, embed those and save them. Unchanged documents
are skipped, and documents deleted at the source are removed here.

A source that fails is reported and the others carry on. If every source fails,
the run ends in ``error``: "nothing to sync" must mean just that.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel
from supabase import Client

from dependencies import User, get_current_user, get_supabase
from services import access, chunks, embeddings, hyperspell, progress, runs, supabase_writer
from services.llm import EmitFn

router = APIRouter(prefix="/ingest", tags=["ingest"])
log = logging.getLogger(__name__)

PCT_START = 5
PCT_END = 95
SNIPPET_CHARS = 500
RUN_KIND = "ingest"


class IngestBody(BaseModel):
    projectId: str


class IngestStartResponse(BaseModel):
    runId: str
    status: str
    started_at: str


class DeleteDocumentResponse(BaseModel):
    deleted: bool
    id: str


@router.delete(
    "/document/{document_id}",
    response_model=DeleteDocumentResponse,
)
def delete_project_context_document(
    document_id: str,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
) -> DeleteDocumentResponse:
    """Delete a single project_context row.

    Service-role only so RLS doesn't block, and we can confirm the row
    existed before reporting success. Re-running ingest will re-pull it
    from Hyperspell, which is the intended escape hatch.
    """
    existing = sb.table("project_context").select("project_id").eq("id", document_id).limit(1).execute()
    if not (existing.data or []):
        raise HTTPException(404, f"document {document_id} not found")
    access.require_project(sb, user, existing.data[0]["project_id"])
    sb.table("project_context").delete().eq("id", document_id).execute()
    return DeleteDocumentResponse(deleted=True, id=document_id)


# At most this many documents per source. A source with more says so in the trace.
MAX_DOCUMENTS = 500
# Documents written at once. Each is one embedding call and one transaction.
SAVE_CONCURRENCY = 4

SOURCES: tuple[str, ...] = tuple(sorted(hyperspell.HS_TO_DB_SOURCE.values()))


@dataclass
class SourceResult:
    source: str
    new: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    failed: int = 0
    passages: int = 0
    error: str | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def documents(self) -> int:
        return self.new + self.updated + self.unchanged

    def summary(self) -> str:
        if self.error:
            return f"{self.source}: failed ({self.error})"
        parts = [f"{self.new} new", f"{self.updated} updated", f"{self.unchanged} unchanged"]
        parts += [f"{n} {what}" for n, what in ((self.removed, "removed"), (self.failed, "failed")) if n]
        return f"{self.source}: " + ", ".join([*parts, *self.notes])


@router.post(
    "/hyperspell",
    response_model=IngestStartResponse,
)
async def ingest_hyperspell(
    body: IngestBody,
    bg: BackgroundTasks,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
) -> IngestStartResponse:
    """Kick off a Hyperspell ingest. Returns ``runId`` immediately; the pipeline
    runs in a background task and emits live phase events onto
    ``generation_runs.progress`` (kind='ingest') so the frontend can render a
    real-time progress card via Supabase realtime.

    Idempotent via the partial unique index ``generation_runs_one_active_uniq``
    on ``(project_id, week_start, kind)`` for ``status in ('queued','running')``.
    Ingest runs are keyed by today's UTC date in ``week_start``, so in practice
    that's one active ingest per project per day.
    """
    project = await asyncio.to_thread(access.require_project, sb, user, body.projectId)

    user_id = project.get("hyperspell_user_id") or f"pri-{body.projectId}"
    if not project.get("hyperspell_user_id"):
        await asyncio.to_thread(
            supabase_writer.set_hyperspell_user_id, sb, body.projectId, user_id
        )

    # Release the index slot held by any run orphaned by a restart/crash.
    await asyncio.to_thread(
        runs.reap_stale_runs, sb, project_id=body.projectId, kind=RUN_KIND
    )

    started_at = runs.now_iso()
    try:
        run_id = await asyncio.to_thread(_insert_run, sb, body.projectId, started_at)
    except Exception as e:
        if not runs.is_unique_violation(e):
            log.exception("generation_runs insert (kind=ingest) failed")
            raise HTTPException(500, f"generation_runs insert failed: {e}") from e
        existing = await asyncio.to_thread(
            runs.select_active_run, sb, project_id=body.projectId, kind=RUN_KIND
        )
        raise HTTPException(
            status_code=409,
            detail={
                "runId": existing.get("id") if existing else None,
                "status": existing.get("status") if existing else "running",
                "message": "another ingest is already in flight for this project",
            },
        ) from e

    bg.add_task(
        _run_ingest_pipeline_safe,
        project_id=body.projectId,
        run_id=str(run_id),
        hyperspell_user_id=user_id,
    )

    return IngestStartResponse(runId=str(run_id), status="running", started_at=started_at)


# ─── pipeline (background) ────────────────────────────────────────────────────
async def _run_ingest_pipeline_safe(
    *,
    project_id: str,
    run_id: str,
    hyperspell_user_id: str,
) -> None:
    """Top-level wrapper that always finalizes the run row, even on crash."""
    sb = get_supabase()

    async def emit(event: dict[str, Any]) -> None:
        await progress.append_event_async(sb, run_id, progress.safe_event(event))

    try:
        await emit(
            {
                "phase": "load",
                "kind": "start",
                "message": "Ingest starting",
                "percent": PCT_START,
            }
        )
        await asyncio.wait_for(
            _run_ingest_pipeline(
                sb=sb,
                project_id=project_id,
                run_id=run_id,
                hyperspell_user_id=hyperspell_user_id,
                emit=emit,
            ),
            timeout=runs.MAX_RUN_DURATION.total_seconds(),
        )
    except TimeoutError:
        log.error("ingest pipeline exceeded %s (run=%s)", runs.MAX_RUN_DURATION, run_id)
        msg = f"Ingest exceeded {runs.MAX_RUN_DURATION} and was stopped"
        await emit({"phase": "finalize", "kind": "error", "message": msg})
        await asyncio.to_thread(runs.mark_run_error, sb, run_id, msg)
    except Exception as e:
        log.exception("ingest pipeline failed")
        try:
            await emit(
                {
                    "phase": "finalize",
                    "kind": "error",
                    "message": f"Ingest failed: {e}",
                }
            )
        finally:
            await asyncio.to_thread(runs.mark_run_error, sb, run_id, str(e))


async def _run_ingest_pipeline(
    *, sb: Client, project_id: str, run_id: str, hyperspell_user_id: str, emit: EmitFn
) -> None:
    results: list[SourceResult] = []
    syncs = [_sync_source(sb, project_id, hyperspell_user_id, source) for source in SOURCES]
    for done in asyncio.as_completed(syncs):
        result = await done
        results.append(result)
        await emit(
            {
                "phase": "load",
                "kind": "error" if result.error else "progress",
                "message": result.summary(),
                "percent": PCT_START + (PCT_END - PCT_START) * len(results) // len(SOURCES),
                "extra": {"source": result.source, "items": result.documents},
            }
        )

    if all(r.error for r in results):
        raise RuntimeError("; ".join(r.summary() for r in results))

    total = {k: sum(getattr(r, k) for r in results) for k in ("new", "updated", "unchanged", "removed", "failed")}
    if any(total.values()):
        message = "Done. " + ", ".join(f"{n} {what}" for what, n in total.items() if n or what == "new")
    else:
        message = "Nothing to sync yet. Connect a source, or give Hyperspell time to index it."
    # Before the run is marked finished: the UI reads the result from this event
    # as soon as it sees a finished run.
    await emit(
        {
            "phase": "finalize",
            "kind": "end",
            "message": message,
            "percent": 100,
            "extra": {
                "by_source": {r.source: r.documents for r in results if r.documents},
                "errors": {r.source: r.error for r in results if r.error},
                "notes": [f"{r.source}: {n}" for r in results if not r.error for n in r.notes],
                "counts": {"inserted": total["new"], "updated": total["updated"],
                           "unchanged": total["unchanged"], "removed": total["removed"], "errors": total["failed"]},
                "passages": sum(r.passages for r in results),
            },
        }
    )
    await asyncio.to_thread(runs.finish_run, sb, run_id)


async def _sync_source(sb: Client, project_id: str, hyperspell_user_id: str, source: str) -> SourceResult:
    result = SourceResult(source)
    try:
        listing = await hyperspell.list_source(
            hyperspell_user_id=hyperspell_user_id, db_source=source, max_items=MAX_DOCUMENTS
        )
        stored = await asyncio.to_thread(supabase_writer.document_hashes, sb, project_id, source)
        ready = [r for r in listing.resources if r.status in (None, "completed")]
        fetched = await hyperspell.fetch_documents(hyperspell_user_id=hyperspell_user_id, resources=ready)
        items, result.failed = fetched.items, fetched.failed
        if result.failed and not items:
            raise RuntimeError(f"none of its {result.failed} documents could be read")
        if stored and fetched.empty and not items:
            # More likely the format changed than that everyone emptied everything.
            raise RuntimeError(f"all {len(fetched.empty)} of its documents came back empty")
        if not listing.complete:
            result.notes.append(f"only the first {MAX_DOCUMENTS} were synced")

        slots = asyncio.Semaphore(SAVE_CONCURRENCY)

        async def save(item: hyperspell.HyperspellItem) -> None:
            content_hash = _content_hash(item)
            if stored.get(item.external_id) == content_hash:
                result.unchanged += 1
                return
            async with slots:
                try:
                    is_new, passages = await _save(sb, project_id, item, content_hash)
                except Exception as e:  # noqa: BLE001 — one bad document shouldn't lose the rest
                    log.warning("saving %s %s failed: %s", source, item.external_id, e)
                    result.failed += 1
                    result.notes = [f"last error: {e}"[:200]]
                    return
            result.passages += passages
            if is_new:
                result.new += 1
            else:
                result.updated += 1

        await asyncio.gather(*(save(i) for i in items))
        if result.failed and not result.documents:
            raise RuntimeError(", ".join(result.notes) or "no document could be saved")

        # Remove documents whose text was cleared, and those that are gone. Only
        # a complete list can show the second. An empty list more likely means
        # the account was disconnected, so keep the documents.
        gone = stored.keys() & fetched.empty
        if listing.complete and listing.resources:
            gone |= stored.keys() - {r.resource_id for r in listing.resources}
        await asyncio.to_thread(supabase_writer.delete_documents, sb, project_id, source, sorted(gone))
        result.removed = len(gone)
    except Exception as e:  # noqa: BLE001 — reported per source
        log.warning("syncing %s failed for project %s: %s", source, project_id, e)
        result.error = f"{e or type(e).__name__}"[:200]
    return result


def _content_hash(item: hyperspell.HyperspellItem) -> str:
    """Changes whenever anything we store changes."""
    return hashlib.sha256(json.dumps(asdict(item), sort_keys=True).encode()).hexdigest()


async def _save(
    sb: Client, project_id: str, item: hyperspell.HyperspellItem, content_hash: str
) -> tuple[bool, int]:
    passages = chunks.split(item.full_text)
    # The title tells a passage from the middle of a document what it is about.
    vectors = await embeddings.embed_many([f"{item.title or ''}\n\n{p}".strip() for p in passages])
    document = {
        **asdict(item),
        "project_id": project_id,
        "content_hash": content_hash,
        "snippet": " ".join(item.full_text.split())[:SNIPPET_CHARS],
        # When the document changed, not when we fetched it: the weekly plan
        # reads the last seven days by this.
        "ts": item.source_updated_at or item.source_created_at,
    }
    rows = [{"text": p, "embedding": v} for p, v in zip(passages, vectors, strict=True)]
    return await asyncio.to_thread(supabase_writer.save_document, sb, document, rows), len(passages)


def _insert_run(sb: Client, project_id: str, started_at: str) -> str:
    rows = (
        sb.table("generation_runs")
        .insert(
            {
                "project_id": project_id,
                "kind": RUN_KIND,
                "week_start": datetime.now(UTC).date().isoformat(),
                "idempotency_key": str(uuid4()),
                "status": "running",
                "started_at": started_at,
            }
        )
        .execute()
        .data
        or []
    )
    if not rows or not rows[0].get("id"):
        raise RuntimeError("generation_runs insert returned no id")
    return str(rows[0]["id"])
