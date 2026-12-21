"""Append-only stage events on ``generation_runs.progress``.

Background pipelines call ``append_event_async(sb, run_id, event)`` after each
phase. The frontend subscribes to ``generation_runs`` over Supabase Realtime
and renders the array as a live trace, so the loading state *is* the log.

Appends go through the ``append_generation_run_event`` SQL function
(supabase/migrations/20261130120100_*), which does
``progress = progress || event`` in a single UPDATE and caps the array, so
concurrent writers can't lose events.

Telemetry must never take down the work it measures: every path here is
best-effort and never raises.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from supabase import Client

log = logging.getLogger(__name__)

# How a pipeline reports a step: ``await emit({"phase", "kind", "message", ...})``.
EmitFn = Callable[[dict[str, Any]], Awaitable[None]]

# Cap progress array size so a runaway emitter can't blow up the row.
MAX_EVENTS = 200
APPEND_RPC = "append_generation_run_event"

def _stamp(event: dict[str, Any]) -> dict[str, Any]:
    e = dict(event)
    e.setdefault("ts", datetime.now(UTC).isoformat())
    return e


def append_event(sb: Client, run_id: str, event: dict[str, Any]) -> None:
    """Append one event to the run's progress array. Never raises."""
    stamped = safe_event(_stamp(event))
    try:
        sb.rpc(APPEND_RPC, {"p_run_id": run_id, "p_event": stamped, "p_max_events": MAX_EVENTS}).execute()
    except Exception as e:  # noqa: BLE001
        log.warning(
            "progress.append_event failed (run=%s phase=%s kind=%s): %s",
            run_id,
            event.get("phase"),
            event.get("kind"),
            e,
        )


async def append_event_async(sb: Client, run_id: str, event: dict[str, Any]) -> None:
    """Run the (synchronous, HTTP-bound) append in a worker thread so the
    event loop keeps serving requests while the trace is written."""
    await asyncio.to_thread(append_event, sb, run_id, event)


def safe_event(event: dict[str, Any]) -> dict[str, Any]:
    """Return a JSON-serializable copy of the event. Values that can't be
    encoded are replaced with their ``repr`` so one bad value doesn't drop the
    whole event."""
    try:
        json.dumps(event)
        return event
    except TypeError:
        out: dict[str, Any] = {}
        for k, v in event.items():
            try:
                json.dumps(v)
                out[k] = v
            except TypeError:
                out[k] = repr(v)
        return out
