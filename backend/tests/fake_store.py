"""In-memory versions of save_document and save_plan, for FakeSupabase.

The real ones, and search_project, are tested on Postgres in
supabase/tests/test_search.py.
"""
from __future__ import annotations

from typing import Any
from uuid import uuid4


def install(sb: Any) -> None:
    def rows(table: str) -> list[dict]:
        return sb.tables.setdefault(table, [])

    def save_document(p: dict) -> bool:
        doc, key = p["p_document"], ("project_id", "source", "external_id")
        old = next((r for r in rows("project_context") if all(r.get(k) == doc[k] for k in key)), None)
        row = old if old is not None else {"id": str(uuid4())}
        row.update(doc, chunk_count=len(p["p_chunks"]))
        if old is None:
            rows("project_context").append(row)
        sb.tables["document_chunks"] = [c for c in rows("document_chunks") if c["document_id"] != row["id"]] + [
            {**c, "document_id": row["id"]} for c in p["p_chunks"]
        ]
        return old is None

    def save_plan(p: dict) -> str | None:
        run = next((r for r in rows("generation_runs") if r["id"] == p["p_run_id"] and r["status"] == "running"), None)
        if run is None:
            return None
        key = {"project_id": run["project_id"], "week_start": run["week_start"]}
        doc = next((d for d in rows("knowledge_documents") if all(d[k] == v for k, v in key.items())), None)
        if doc is None:
            doc = {"id": str(uuid4()), **key}
            rows("knowledge_documents").append(doc)
        doc.update(p["p_document"], status="ready")
        sb.tables["plan_items"] = [i for i in rows("plan_items") if i["knowledge_document_id"] != doc["id"]]
        for item in p["p_items"]:
            fields = {k: v for k, v in item.items() if k not in ("sources", "actions")}
            item_id = str(uuid4())
            rows("plan_items").append({"id": item_id, "knowledge_document_id": doc["id"], **fields})
            rows("plan_item_sources").extend(
                {"plan_item_id": item_id, "meeting_note_id": None, "project_context_id": None, **s}
                for s in item["sources"]
            )
            rows("generated_actions").extend({"plan_item_id": item_id, "status": "draft", **a} for a in item["actions"])
        run["status"] = "ready"
        return doc["id"]

    sb.rpcs.update(save_document=save_document, save_plan=save_plan)
