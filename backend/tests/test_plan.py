"""/plan/generate: idempotency, crash recovery, and the 3-stage pipeline."""
from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dependencies import get_supabase
from routers import plan
from services import categorizer, llm, runs, synthesizer
from tests.conftest import AUTH


# ─── pure helpers ─────────────────────────────────────────────────────────────
@pytest.mark.parametrize("day", [date(2026, 11, 30), date(2026, 12, 3), date(2026, 12, 6)])
def test_iso_week_bounds_are_monday_to_sunday(day):
    monday, sunday = plan.current_iso_week_bounds(day)
    assert monday == date(2026, 11, 30) and sunday == date(2026, 12, 6)


def test_categorizer_validates_meaning_not_just_shape():
    raw = [
        {"category": "bug_fix", "title": "  Safari login loop ", "confidence": 7},
        {"category": "refactor", "title": "not an enum value"},
        {"category": "maintenance", "title": "", "confidence": "high"},
        "garbage",
    ]
    out = categorizer.clean_items(raw)
    assert [i["category"] for i in out] == ["bug_fix", "maintenance"]
    assert out[0]["title"] == "Safari login loop" and out[0]["confidence"] == 1.0
    assert out[1]["title"] == "(untitled)" and out[1]["confidence"] == 0.5
    assert categorizer.clean_items(None) == []
    assert len(categorizer.clean_items([{"category": "bug_fix"}] * 20)) == categorizer.MAX_ITEMS


def test_synthesizer_records_only_rows_the_model_saw(monkeypatch):
    async def fake_llm(**_k):
        return {"summary": "s", "themes": '["a"]', "decisions": [], "blockers": [], "open_questions": []}

    monkeypatch.setattr(llm, "call_with_tool", fake_llm)
    notes = [{"id": f"n{i}", "type": "fyi", "text": "t"} for i in range(100)]
    out = asyncio.run(synthesizer.synthesize(notes=notes, context=[]))
    assert len(out.note_ids) == synthesizer.MAX_INPUT_ROWS
    assert out.document["themes"] == ["a"]  # JSON-string list is repaired


# ─── endpoint ─────────────────────────────────────────────────────────────────
@pytest.fixture
def client(sb, monkeypatch):
    sb.tables["projects"] = [{"id": "p1", "hyperspell_user_id": None}]

    async def no_pipeline(**_k):
        return None

    monkeypatch.setattr(plan, "_run_pipeline_safe", no_pipeline)
    app = FastAPI()
    app.include_router(plan.router)
    app.dependency_overrides[get_supabase] = lambda: sb
    return TestClient(app)


def test_second_concurrent_generate_gets_409_with_active_run(client, sb):
    first = client.post("/plan/generate", json={"projectId": "p1"}, headers=AUTH)
    assert first.status_code == 200
    second = client.post("/plan/generate", json={"projectId": "p1"}, headers=AUTH)
    assert second.status_code == 409
    assert second.json()["detail"]["runId"] == first.json()["runId"]


def test_repeat_idempotency_key_returns_original_run(client):
    body = {"projectId": "p1", "idempotency_key": "k1"}
    a = client.post("/plan/generate", json=body, headers=AUTH)
    b = client.post("/plan/generate", json=body, headers=AUTH)
    assert b.status_code == 200 and b.json()["runId"] == a.json()["runId"]


def test_orphaned_run_is_reaped_instead_of_blocking_forever(client, sb):
    monday, _ = plan.current_iso_week_bounds()
    long_ago = (datetime.now(UTC) - runs.STALE_RUN_AFTER - timedelta(minutes=1)).isoformat()
    sb.tables["generation_runs"] = [
        {"id": "orphan", "project_id": "p1", "kind": "plan", "status": "running",
         "week_start": monday.isoformat(), "started_at": long_ago},
    ]
    r = client.post("/plan/generate", json={"projectId": "p1"}, headers=AUTH)
    assert r.status_code == 200
    orphan = next(x for x in sb.tables["generation_runs"] if x["id"] == "orphan")
    assert orphan["status"] == "error" and "abandoned" in orphan["error"]


def test_reaper_leaves_live_runs_alone(sb):
    sb.tables["generation_runs"] = [
        {"id": "live", "status": "running", "started_at": runs.now_iso()},
        {"id": "done", "status": "ready", "started_at": "2020-01-01T00:00:00+00:00"},
    ]
    assert runs.reap_stale_runs(sb) == 0
    assert {r["id"]: r["status"] for r in sb.tables["generation_runs"]} == {
        "live": "running",
        "done": "ready",
    }


def test_late_finish_cannot_resurrect_a_reaped_run(sb):
    sb.tables["generation_runs"] = [{"id": "r", "status": "error", "error": "abandoned"}]
    runs.finish_run(sb, "r")
    assert sb.tables["generation_runs"][0]["status"] == "error"


def test_reap_threshold_exceeds_max_run_duration():
    # Guarantees a reaped run is dead, not merely slow.
    assert runs.STALE_RUN_AFTER > runs.MAX_RUN_DURATION


# ─── pipeline (background task) ───────────────────────────────────────────────
def _fake_llm(fail_stage: str | None = None):
    async def call_with_tool(*, tool_name, **_k):
        if tool_name == fail_stage:
            raise RuntimeError(f"{tool_name} exploded")
        if tool_name == synthesizer.TOOL_NAME:
            return {"summary": "Week", "themes": ["auth"], "decisions": [], "blockers": [],
                    "open_questions": []}
        if tool_name == categorizer.TOOL_NAME:
            return {"items": [{"category": "bug_fix", "title": "Safari login", "description": "d",
                               "next_step": "n", "confidence": 0.9, "code_query": "Safari login"}]}
        return {"linear": {"title": "Fix Safari login"}, "devin": {"task": "Fix it"}}

    return call_with_tool


def _run(sb, monkeypatch, fail_stage=None):
    monkeypatch.setattr(llm, "call_with_tool", _fake_llm(fail_stage))
    monkeypatch.setattr(plan, "get_supabase", lambda: sb)
    monday, sunday = plan.current_iso_week_bounds()
    sb.tables.setdefault("generation_runs", []).append(
        {"id": "r1", "project_id": "p1", "status": "running", "progress": []}
    )
    asyncio.run(
        plan._run_pipeline_safe(
            project_id="p1", run_id="r1", week_start=monday, week_end=sunday,
            hyperspell_user_id=None,
        )
    )
    return next(r for r in sb.tables["generation_runs"] if r["id"] == "r1")


def test_pipeline_writes_drafts_that_need_approval(sb, monkeypatch):
    run = _run(sb, monkeypatch)
    assert run["status"] == "ready"
    assert [i["title"] for i in sb.tables["plan_items"]] == ["Safari login"]
    actions = sb.tables["generated_actions"]
    assert {a["action_type"] for a in actions} == {"linear_ticket", "devin_handoff"}
    assert all(a["status"] == "draft" for a in actions)
    assert sb.tables["knowledge_documents"][0]["status"] == "ready"
    assert run["progress"][-1]["message"].startswith("Done. 1 plan item, 2 action drafts")


def test_failed_synthesis_ends_in_error_not_ready(sb, monkeypatch):
    run = _run(sb, monkeypatch, fail_stage=synthesizer.TOOL_NAME)
    assert run["status"] == "error" and "exploded" in run["error"]
    assert "plan_items" not in sb.tables


def test_failed_categorize_keeps_last_good_plan(sb, monkeypatch):
    monday, _ = plan.current_iso_week_bounds()
    good_doc = {"id": "d1", "project_id": "p1", "week_start": monday.isoformat(),
                "status": "ready", "summary": "last good summary", "themes": ["billing"]}
    sb.tables["knowledge_documents"] = [dict(good_doc)]
    sb.tables["plan_items"] = [{"id": "old", "knowledge_document_id": "d1", "title": "keep me"}]
    run = _run(sb, monkeypatch, fail_stage=categorizer.TOOL_NAME)
    assert run["status"] == "error"
    assert [i["id"] for i in sb.tables["plan_items"]] == ["old"]
    # The document must still match the plan items it owns: the failed run's
    # synthesis is discarded rather than written over the last good one.
    assert sb.tables["knowledge_documents"] == [good_doc]


def test_failed_drafting_after_replace_marks_doc_error(sb, monkeypatch):
    """Once the new plan has started replacing the old one, a crash leaves a
    partial plan, so the document is flagged instead of shown as ready."""

    def boom(*_a, **_k):
        raise RuntimeError("db down")

    monkeypatch.setattr(plan, "_delete_plan_items_for_doc", boom)
    run = _run(sb, monkeypatch)
    assert run["status"] == "error" and "db down" in run["error"]
    assert sb.tables["knowledge_documents"][0]["status"] == "error"


def test_hung_pipeline_is_stopped_and_marked_error(sb, monkeypatch):
    async def hang(**_k):
        await asyncio.sleep(5)

    monkeypatch.setattr(runs, "MAX_RUN_DURATION", timedelta(seconds=0.2))
    monkeypatch.setattr(llm, "call_with_tool", hang)
    monkeypatch.setattr(plan, "get_supabase", lambda: sb)
    monday, sunday = plan.current_iso_week_bounds()
    sb.tables["generation_runs"] = [{"id": "r1", "project_id": "p1", "status": "running", "progress": []}]
    asyncio.run(
        plan._run_pipeline_safe(
            project_id="p1", run_id="r1", week_start=monday, week_end=sunday,
            hyperspell_user_id=None,
        )
    )
    run = sb.tables["generation_runs"][0]
    assert run["status"] == "error" and "exceeded" in run["error"]


def test_regenerating_keeps_items_with_a_running_or_finished_action(sb):
    sb.tables["plan_items"] = [{"id": i, "knowledge_document_id": "d1"} for i in ("a", "b", "c", "d")]
    sb.tables["generated_actions"] = [
        {"id": "1", "plan_item_id": "a", "status": "executing"},
        {"id": "2", "plan_item_id": "a", "status": "draft"},
        {"id": "3", "plan_item_id": "b", "status": "executed"},
        {"id": "4", "plan_item_id": "c", "status": "failed"},
    ]
    plan._delete_plan_items_for_doc(sb, "d1")
    assert [i["id"] for i in sb.tables["plan_items"]] == ["a", "b"]
    assert [a["id"] for a in sb.tables["generated_actions"]] == ["1", "3"]
