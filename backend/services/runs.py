"""Shared helpers for ``generation_runs`` job rows (plan + ingest).

Both background jobs follow the same lifecycle:

    insert status='running'  →  background task  →  status='ready' | 'error'

The partial unique index ``generation_runs_one_active_uniq`` on
``(project_id, week_start, kind) WHERE status IN ('queued','running')`` is the
idempotency guard: a second concurrent start for the same window fails with
Postgres 23505, which the routers turn into a 409.

Jobs run in-process (FastAPI ``BackgroundTasks``), so a restart or crash while
a job is running leaves its row stuck in 'running'. Because of the index above,
that orphan would block every retry for the window. ``reap_stale_runs`` closes
that hole by flipping runs that have been active for longer than any real run
takes to 'error', which also releases the index slot.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from supabase import Client

log = logging.getLogger(__name__)

ACTIVE_STATUSES = ("queued", "running")

# Longest a healthy run could plausibly take. A plan run is at most ten LLM
# calls; an ingest is three capped Hyperspell pulls plus one embedding call.
# Both finish in a few minutes, so anything past this is an orphan.
STALE_RUN_AFTER = timedelta(minutes=30)


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def is_unique_violation(err: Exception) -> bool:
    """True if a PostgREST error wraps Postgres 23505 (unique_violation)."""
    text = repr(err).lower()
    return "23505" in text or "duplicate key" in text or "unique constraint" in text


def finish_run(sb: Client, run_id: str) -> None:
    sb.table("generation_runs").update(
        {"status": "ready", "finished_at": now_iso()}
    ).eq("id", run_id).execute()


def mark_run_error(sb: Client, run_id: str, msg: str) -> None:
    """Best-effort: flip a run to 'error'. Never raises."""
    try:
        sb.table("generation_runs").update(
            {"status": "error", "error": msg[:1000], "finished_at": now_iso()}
        ).eq("id", run_id).execute()
    except Exception as e:  # noqa: BLE001
        log.warning("failed to mark generation_runs %s as error: %s", run_id, e)


def reap_stale_runs(
    sb: Client,
    *,
    project_id: str | None = None,
    kind: str | None = None,
    older_than: timedelta = STALE_RUN_AFTER,
) -> int:
    """Flip active runs that started more than ``older_than`` ago to 'error'.

    Returns the number of rows reaped. Safe to call with multiple server
    processes: it only touches rows far older than any live run.
    """
    cutoff = (datetime.now(UTC) - older_than).isoformat()
    q = (
        sb.table("generation_runs")
        .update(
            {
                "status": "error",
                "error": f"abandoned: still active after {older_than} "
                "(server restarted or crashed mid-run)",
                "finished_at": now_iso(),
            }
        )
        .in_("status", list(ACTIVE_STATUSES))
        .lt("started_at", cutoff)
    )
    if project_id is not None:
        q = q.eq("project_id", project_id)
    if kind is not None:
        q = q.eq("kind", kind)
    reaped = len(q.execute().data or [])
    if reaped:
        log.warning(
            "reaped %d stale generation_runs (project=%s kind=%s)", reaped, project_id, kind
        )
    return reaped


def select_active_run(
    sb: Client, *, project_id: str, kind: str, week_start: str | None = None
) -> dict | None:
    q = (
        sb.table("generation_runs")
        .select("id,status")
        .eq("project_id", project_id)
        .eq("kind", kind)
        .in_("status", list(ACTIVE_STATUSES))
    )
    if week_start is not None:
        q = q.eq("week_start", week_start)
    rows = q.limit(1).execute().data or []
    return rows[0] if rows else None
