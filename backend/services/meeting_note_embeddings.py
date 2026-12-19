"""Service-role backfill: re-embed meeting_notes rows whose embedding column is NULL.

The voice client inserts ``embedding`` directly. This is a repair layer: if a
note arrives without one (or was inserted by the seed script), the backend
fills it in before ``/context/query`` runs the pgvector RPC, since
``search_project`` finds a note without an embedding only by its words.

Caller pattern:

    await backfill_missing_meeting_note_embeddings(sb, project_id, limit=25)

The Supabase client is synchronous, so all database I/O here runs in a worker
thread to keep the event loop free.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from supabase import Client

from services import embeddings

log = logging.getLogger(__name__)


async def backfill_missing_meeting_note_embeddings(
    sb: Client, project_id: str, *, limit: int = 25
) -> dict[str, int]:
    """Find ≤limit meeting_notes rows missing an embedding and fill them in.

    Returns ``{"updated": int}``. Never raises: we'd rather serve a slightly
    stale /context/query than fail it because the repair couldn't run.
    """
    try:
        rows = await asyncio.to_thread(_select_missing, sb, project_id, limit)
        if not rows:
            return {"updated": 0}
        vectors = await embeddings.embed_many([str(r.get("text") or "") for r in rows])
        updated = await asyncio.to_thread(_write_embeddings, sb, rows, vectors)
    except Exception as e:  # noqa: BLE001
        log.warning("backfill failed (project=%s): %s", project_id, e)
        return {"updated": 0}
    if updated:
        log.info(
            "backfill: updated %d/%d meeting_notes embeddings (project=%s)",
            updated,
            len(rows),
            project_id,
        )
    return {"updated": updated}


def _select_missing(sb: Client, project_id: str, limit: int) -> list[dict[str, Any]]:
    return (
        sb.table("meeting_notes")
        .select("id,text")
        .eq("project_id", project_id)
        .is_("embedding", "null")
        .limit(limit)
        .execute()
        .data
        or []
    )


def _write_embeddings(
    sb: Client, rows: list[dict[str, Any]], vectors: list[list[float]]
) -> int:
    updated = 0
    for row, vec in zip(rows, vectors, strict=True):
        try:
            sb.table("meeting_notes").update({"embedding": vec}).eq("id", row["id"]).execute()
            updated += 1
        except Exception as e:  # noqa: BLE001 — per-row, keep going
            log.warning("backfill: update %s failed: %s", row.get("id"), e)
    return updated
