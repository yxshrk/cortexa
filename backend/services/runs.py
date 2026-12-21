"""Shared helpers for ``generation_runs`` job rows (plan + ingest).

Both background jobs follow the same lifecycle:

    insert status='running'  →  background task  →  status='ready' | 'error'

A sync's run is marked ready by ``finish_run``. A plan's is marked ready by the
SQL function ``save_plan``, in the same transaction that saves the plan, so a
plan can't be half saved under a finished run.

``week_start`` is the window a run belongs to: a plan's ISO week, or for a
sync, the day it started.

The partial unique index ``generation_runs_one_active_uniq`` on
``(project_id, week_start, kind) WHERE status IN ('queued','running')`` is the
idempotency guard: a second concurrent start for the same window fails with
Postgres 23505, which the routers turn into a 409.

Jobs run in-process (FastAPI ``BackgroundTasks``), so a restart or crash while
a job is running leaves its row stuck in 'running'. Because of the index above,
that orphan would block every retry for the window. Two rules close that hole:

  * every pipeline runs under a hard wall-clock cap, ``MAX_RUN_DURATION``;
  * ``reap_stale_runs`` flips runs active for longer than ``STALE_RUN_AFTER``
    (strictly greater than the cap) to 'error', releasing the index slot.

So a reaped run is guaranteed to be dead, never merely slow. As a second
guard, terminal status writes only transition rows that are still 'running',
so a late writer can't resurrect a reaped run.
"""
from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from supabase import Client

log = logging.getLogger(__name__)

ACTIVE_STATUSES = ("queued", "running")

# Hard cap enforced on every pipeline (asyncio.wait_for in the routers). Typical
# runs take 1-3 minutes; this only bounds pathological retry/timeouts chains.
MAX_RUN_DURATION = timedelta(minutes=20)
# Anything still active after this is an orphan from a crash or restart.
STALE_RUN_AFTER = timedelta(minutes=30)
assert STALE_RUN_AFTER > MAX_RUN_DURATION


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def is_unique_violation(err: Exception) -> bool:
    """True if a PostgREST error wraps Postgres 23505 (unique_violation)."""
    text = repr(err).lower()
    return "23505" in text or "duplicate key" in text or "unique constraint" in text


def insert_run(sb: Client, project_id: str, kind: str, week_start: date, idempotency_key: str | None = None) -> str:
    """Insert a running run and return its id. Raises a unique violation (see
    ``is_unique_violation``) if the project already has an active run of this
    kind in this window."""
    rows = (
        sb.table("generation_runs")
        .insert(
            {
                "project_id": project_id,
                "kind": kind,
                "week_start": week_start.isoformat(),
                "idempotency_key": idempotency_key or str(uuid4()),
                "status": "running",
                "started_at": now_iso(),
            }
        )
        .execute()
        .data
        or []
    )
    if not rows or not rows[0].get("id"):
        raise RuntimeError("generation_runs insert returned no id")
    return str(rows[0]["id"])


def finish_run(sb: Client, run_id: str) -> None:
    sb.table("generation_runs").update(
        {"status": "ready", "finished_at": now_iso()}
    ).eq("id", run_id).in_("status", list(ACTIVE_STATUSES)).execute()


def mark_run_error(sb: Client, run_id: str, msg: str) -> None:
    """Best-effort: flip an active run to 'error'. Never raises."""
    try:
        sb.table("generation_runs").update(
            {"status": "error", "error": msg[:1000], "finished_at": now_iso()}
        ).eq("id", run_id).in_("status", list(ACTIVE_STATUSES)).execute()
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
