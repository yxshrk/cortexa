"""Small reads and writes of projects and documents that several modules share.

Writes that must happen together are SQL functions (``save_document`` here,
``save_plan``, the fix queue's) so they run in one transaction.
"""
from __future__ import annotations

from typing import Any

from supabase import Client

PAGE = 1000  # PostgREST returns at most this many rows
DELETE_BATCH = 40


def document_hashes(sb: Client, project_id: str, source: str) -> dict[str, str | None]:
    """external_id -> content_hash of every document stored for a source."""
    out: dict[str, str | None] = {}
    start = 0
    while True:
        rows = (
            sb.table("project_context")
            .select("external_id,content_hash")
            .eq("project_id", project_id)
            .eq("source", source)
            .order("id")
            .range(start, start + PAGE - 1)
            .execute()
            .data
            or []
        )
        out |= {r["external_id"]: r["content_hash"] for r in rows if r["external_id"]}
        if len(rows) < PAGE:
            return out
        start += PAGE


def save_document(sb: Client, document: dict[str, Any], chunks: list[dict[str, Any]]) -> bool:
    """Write a document and its passages in one transaction. True if it is new."""
    return bool(sb.rpc("save_document", {"p_document": document, "p_chunks": chunks}).execute().data)


def delete_documents(sb: Client, project_id: str, source: str, external_ids: list[str]) -> None:
    for i in range(0, len(external_ids), DELETE_BATCH):  # the ids go into the URL
        (
            sb.table("project_context")
            .delete()
            .eq("project_id", project_id)
            .eq("source", source)
            .in_("external_id", external_ids[i : i + DELETE_BATCH])
            .execute()
        )


def get_project(sb: Client, project_id: str) -> dict[str, Any] | None:
    # Avoid .maybe_single() — supabase-py returns None instead of a response
    # when no rows match (rather than an empty .data list), which crashes downstream.
    r = sb.table("projects").select("*").eq("id", project_id).limit(1).execute()
    rows = r.data or []
    return rows[0] if rows else None


def set_hyperspell_user_id(sb: Client, project_id: str, hyperspell_user_id: str) -> None:
    sb.table("projects").update({"hyperspell_user_id": hyperspell_user_id}).eq(
        "id", project_id
    ).execute()


def project_context_sources_present(sb: Client, project_id: str) -> set[str]:
    """Heuristic for /connect/status when Hyperspell SDK doesn't expose it."""
    r = (
        sb.table("project_context")
        .select("source")
        .eq("project_id", project_id)
        .execute()
    )
    return {row["source"] for row in (r.data or [])}
