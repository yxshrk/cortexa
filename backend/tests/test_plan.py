"""/plan/generate: idempotency, crash recovery, and the 3-stage pipeline."""
from __future__ import annotations

import asyncio
import gzip
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dependencies import get_supabase
from routers import plan
from services import categorizer, llm, runs, synthesizer
from tests import fakes
from tests.conftest import AUTH
from tests.fakes import FakeGitHub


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
    out = asyncio.run(synthesizer.synthesize(notes=notes, documents=[]))
    assert len(out.note_ids) == synthesizer.MAX_INPUT_ROWS
    assert out.document["themes"] == ["a"]  # JSON-string list is repaired


def test_the_model_reads_what_documents_say_not_just_their_titles(sb, monkeypatch):
    prompts = {}
    answer = _fake_llm()

    async def record(*, tool_name, user, **k):
        prompts.setdefault(tool_name, user)
        return await answer(tool_name=tool_name, **k)

    sb.tables["project_context"] = [
        {"id": "c1", "project_id": "p1", "source": "drive", "title": "Auth RFC", "snippet": "Rotate keys",
         "full_text": "Rotate keys every 30 days.", "ts": runs.now_iso()}]
    _run(sb, monkeypatch, llm_call=record)
    assert "Auth RFC\nRotate keys every 30 days." in prompts[synthesizer.TOOL_NAME]
    assert "D1 [drive] Auth RFC: Rotate keys" in prompts[categorizer.TOOL_NAME]


def test_long_documents_share_the_prompt_and_short_ones_fit_whole(monkeypatch):
    monkeypatch.setattr(synthesizer, "DOCUMENT_BUDGET", 1000)
    out = synthesizer.excerpts(["a" * 5000, "short", "b" * 5000, ""])
    assert out[1] == "short" and out[3] == ""
    assert sum(map(len, out)) <= 1000 and min(len(out[0]), len(out[2])) > 450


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
                               "next_step": "n", "confidence": 0.9, "code_query": "Safari login",
                               "sources": ["D1", "N1", "N9", "D1"]}]}
        return {"linear": {"title": "Fix Safari login"}, "devin": {"task": "Fix it"},
                "github_pr": {"title": "Fix it", "files_to_touch": ["login.py", "src/made-up.ts"]}}

    return call_with_tool


def _run(sb, monkeypatch, fail_stage=None, llm_call=None):
    monkeypatch.setattr(llm, "call_with_tool", llm_call or _fake_llm(fail_stage))
    monkeypatch.setattr(plan, "get_supabase", lambda: sb)
    monday, sunday = plan.current_iso_week_bounds()
    sb.tables.setdefault("generation_runs", []).append(
        {"id": "r1", "project_id": "p1", "status": "running", "week_start": monday.isoformat(), "progress": []}
    )
    asyncio.run(
        plan._run_pipeline_safe(
            project_id="p1", user_id="u1", run_id="r1", week_start=monday, week_end=sunday,
        )
    )
    return next(r for r in sb.tables["generation_runs"] if r["id"] == "r1")


def test_pipeline_writes_drafts_that_need_approval(sb, monkeypatch):
    run = _run(sb, monkeypatch)
    assert run["status"] == "ready"
    assert [i["title"] for i in sb.tables["plan_items"]] == ["Safari login"]
    actions = sb.tables["generated_actions"]
    assert {a["action_type"] for a in actions} == {"linear_ticket", "devin_handoff", "github_pr"}
    assert all(a["status"] == "draft" for a in actions)
    assert sb.tables["knowledge_documents"][0]["status"] == "ready"
    assert run["progress"][-1]["message"].startswith("Done. 1 plan item, 3 action drafts")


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


def with_old_plan(sb):
    monday, _ = plan.current_iso_week_bounds()
    sb.tables["knowledge_documents"] = [
        {"id": "d1", "project_id": "p1", "week_start": monday.isoformat(), "status": "ready", "summary": "old"}]
    sb.tables["plan_items"] = [{"id": "old", "knowledge_document_id": "d1", "title": "keep me"}]
    return [dict(d) for d in sb.tables["knowledge_documents"]]


@pytest.mark.parametrize("problem", ["hangs while drafting", "save fails", "stopped meanwhile"])
def test_a_rerun_that_fails_late_keeps_the_last_plan(sb, monkeypatch, problem):
    before = with_old_plan(sb)
    if problem == "hangs while drafting":
        async def hang(**_k):
            await asyncio.sleep(5)

        monkeypatch.setattr(runs, "MAX_RUN_DURATION", timedelta(seconds=0.3))
        monkeypatch.setattr(plan.action_drafter, "draft_actions", hang)
    elif problem == "save fails":
        del sb.rpcs["save_plan"]
    else:
        sb.rpcs["save_plan"] = lambda _p: None
    assert _run(sb, monkeypatch)["status"] == "error"
    assert sb.tables["knowledge_documents"] == before
    assert [i["id"] for i in sb.tables["plan_items"]] == ["old"]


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
            project_id="p1", user_id="u1", run_id="r1", week_start=monday, week_end=sunday,
        )
    )
    run = sb.tables["generation_runs"][0]
    assert run["status"] == "error" and "exceeded" in run["error"]


# ─── where an item came from, and which files it is about ─────────────────────
def github_payload(sb):
    return next(a for a in sb.tables["generated_actions"] if a["action_type"] == "github_pr")["payload"]


def test_items_are_linked_to_the_conversations_they_came_from(sb, monkeypatch):
    now = runs.now_iso()
    sb.tables["meeting_notes"] = [{"id": "n1", "project_id": "p1", "type": "blocker", "text": "Safari loops", "ts": now}]
    sb.tables["project_context"] = [{"id": "c1", "project_id": "p1", "source": "slack", "title": "bugs", "ts": now}]
    _run(sb, monkeypatch)
    item = sb.tables["plan_items"][0]["id"]
    links = [(x["plan_item_id"], x["meeting_note_id"], x["project_context_id"]) for x in sb.tables["plan_item_sources"]]
    assert links == [(item, None, "c1"), (item, "n1", None)]  # invented and repeated labels are dropped


def link_repository(sb):
    sb.tables["project_repositories"] = [{"project_id": "p1", "installation_id": 7, "repo_id": 42}]
    sb.tables["github_accounts"] = [{"user_id": "u1", "github_user_id": 99, "login": "octocat"}]


@pytest.mark.parametrize("reason", ["no account", "no access", "renamed login"])
def test_planning_never_reads_a_repository_its_user_cannot_access(sb, monkeypatch, reason):
    gh = FakeGitHub({"app/login.py": "def login():\n    pass\n"})
    monkeypatch.setattr(plan, "get_github_app", gh.app)
    link_repository(sb)
    if reason == "no account":
        sb.tables["github_accounts"][0]["user_id"] = "someone-else"
    elif reason == "no access":
        gh.permission = "read"
    else:
        gh.permission_user_id = 12345
    run = _run(sb, monkeypatch)
    assert run["status"] == "ready" and any("No file suggestions" in e["message"] for e in run["progress"])
    assert not sb.tables["plan_items"][0]["code_refs"] and github_payload(sb)["files_to_touch"] == []
    assert not any("/tarball" in path or "/git/" in path for _, path, _ in gh.log)


def test_file_suggestions_come_from_the_linked_repository(sb, monkeypatch):
    gh = FakeGitHub({"app/login.py": "def login():\n    pass  # secret sauce\n", "app/other.py": "x = 1\n"})
    monkeypatch.setattr(plan, "get_github_app", gh.app)
    link_repository(sb)
    _run(sb, monkeypatch)
    assert sb.tables["plan_items"][0]["code_refs"] == [{"path": "app/login.py", "lines": "1-2", "symbol": "login"}]
    assert github_payload(sb)["files_to_touch"] == ["app/login.py"]  # the invented path is gone
    assert gh.token_request["permissions"] == {"contents": "read", "metadata": "read"}


@pytest.mark.parametrize("problem", ["down", "truncated"])
def test_plan_survives_an_unreadable_repository(sb, monkeypatch, problem):
    gh = FakeGitHub({})
    gh.down = problem == "down"
    if problem == "truncated":
        monkeypatch.setattr(fakes, "make_tarball", lambda _files: gzip.compress(b"x" * 9000)[:30])
    monkeypatch.setattr(plan, "get_github_app", gh.app)
    link_repository(sb)
    run = _run(sb, monkeypatch)
    assert run["status"] == "ready" and any("No file suggestions" in e["message"] for e in run["progress"])
    assert github_payload(sb)["files_to_touch"] == []
