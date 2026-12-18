"""Approve a github_pr action -> Claude edits -> draft PR, over fake HTTP."""
from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dependencies import get_supabase
from routers import actions
from services import code_agent, code_fix
from services.github_app import get_github_app
from tests.conftest import AUTH
from tests.fakes import FakeClaude, FakeGitHub

FILES = {"app/login.py": "def go():\n    return redirect('/')\n", "run.sh": "echo hi\n",
         ".github/workflows/ci.yml": "on: push\n"}
EDIT = ("edit_file", {"path": "app/login.py", "old_text": "redirect('/')", "new_text": "redirect('/home')"})
DONE = ("finish", {"outcome": "fixed", "summary": "Login looped.", "how_to_verify": "Run the login tests."})


@pytest.fixture
def gh():
    return FakeGitHub(FILES)


@pytest.fixture
def ready(sb):
    """p1 is linked to acme/web, u1 has connected GitHub, one draft fix waits."""
    sb.tables["project_repositories"] = [{"project_id": "p1", "installation_id": 7, "repo_id": 42,
                                          "full_name": "acme/web"}]
    sb.tables["github_accounts"] = [{"user_id": "u1", "github_user_id": 99, "login": "octocat"}]
    sb.tables["plan_items"] = [{"id": "i1", "category": "bug_fix", "description": "Safari loops"}]
    sb.tables["generated_actions"] = [{
        "id": "0a1b2c3d-4e5f-6789-0000-000000000000", "project_id": "p1", "plan_item_id": "i1",
        "action_type": "github_pr", "status": "draft",
        "payload": {"title": "Fix Safari login", "body": "It loops.", "branch": "x",
                    "files_to_touch": ["src/guess.ts"]}}]
    return sb


@pytest.fixture
def execute(ready, gh, monkeypatch):
    def _execute(claude: FakeClaude):
        monkeypatch.setattr(code_agent, "make_client", claude.client)
        app = FastAPI()
        app.include_router(actions.router)
        app.dependency_overrides[get_supabase] = lambda: ready
        app.dependency_overrides[get_github_app] = gh.app
        action = ready.tables["generated_actions"][0]
        r = TestClient(app).post(f"/actions/{action['id']}/execute", headers=AUTH)
        return r, ready.tables["generated_actions"][0]

    return _execute


BRANCH = "cortexa/0a1b2c3d4e5f-fix-safari-login"


def test_approved_fix_becomes_a_draft_pr(execute, gh):
    claude = FakeClaude([("search_code", {"text": "REDIRECT", "prefix": ""})], [EDIT], [DONE])
    r, row = execute(claude)

    assert r.status_code == 202 and r.json() == {"externalUrl": None, "status": "executing"}
    assert row["status"] == "executed" and row["external_url"] == "https://github.com/acme/web/pull/1"
    assert row["executed_by"] == "u1" and row["progress"] is None and row["error"] is None
    # Only the edited file is committed, to our own branch, as a draft.
    assert gh.committed == {"app/login.py": "def go():\n    return redirect('/home')\n"}
    assert gh.branches == {BRANCH: "c1"}
    pr = gh.pulls[0]
    assert pr["draft"] is True and pr["base"] == "main" and pr["head"] == BRANCH
    assert "Login looped." in pr["body"] and "Nothing was run" in pr["body"]
    assert "It loops." in pr["body"]


def test_public_repo_pr_leaves_out_the_internal_task(execute, gh):
    gh.private = False
    execute(FakeClaude([EDIT], [DONE]))
    assert "Login looped." in gh.pulls[0]["body"] and "It loops." not in gh.pulls[0]["body"]


def test_tokens_are_scoped_and_never_reach_claude(execute, gh):
    claude = FakeClaude([EDIT], [DONE])
    execute(claude)
    assert gh.token_request == {
        "repository_ids": [42], "permissions": {"contents": "write", "pull_requests": "write", "metadata": "read"},
    }
    assert "inst-tok" not in str(claude.requests)


def test_request_sent_to_claude(execute):
    claude = FakeClaude([("read_file", {"path": "app/login.py", "start_line": 1})], [EDIT], [DONE])
    execute(claude)
    first, second = claude.requests[0], claude.requests[1]
    assert first["model"] == "claude-opus-5-5" and first["output_config"] == {"effort": "high"}
    assert first["fallbacks"] == "default"
    assert code_agent.FALLBACK_BETA in claude.headers[0]["anthropic-beta"]
    assert "tool_choice" not in first and "thinking" not in first  # both can 400 on this model
    assert all(t["strict"] and t["input_schema"]["additionalProperties"] is False for t in first["tools"])
    assert "Safari loops" in first["messages"][0]["content"]
    # History only ever grows, with the model's reasoning handed back untouched.
    assert second["messages"][: len(first["messages"])] == first["messages"]
    assert second["messages"][1]["content"][0] == {"type": "thinking", "thinking": "", "signature": "sig1"}
    assert "1\tdef go():" in claude.tool_results(1)[0]["content"]


def test_bad_tool_calls_are_reported_back_not_fatal(execute, gh):
    claude = FakeClaude(
        [DONE],  # nothing changed yet
        [("create_file", {"path": ".github/workflows/x.yml", "content": "on: push"}), ("rm", {}),
         ("read_file", {"path": "app/login.py"})],
        "thinking out loud",
        [EDIT], [DONE],
    )
    _, row = execute(claude)
    assert row["status"] == "executed" and list(gh.committed) == ["app/login.py"]
    assert "nothing has been changed" in claude.tool_results(1)[0]["content"]
    second = claude.tool_results(2)
    assert len(second) == 3 and all(x["is_error"] for x in second)


def test_cannot_fix_explains_itself_and_pushes_nothing(execute, gh):
    reason = {"outcome": "cannot_fix", "summary": "No Safari code here.", "how_to_verify": ""}
    _, row = execute(FakeClaude([("finish", reason)]))
    assert row["status"] == "failed" and "No Safari code here." in row["error"]
    assert gh.writes() == []


@pytest.mark.parametrize(("claude", "error"), [
    (FakeClaude([EDIT], stop_reason="max_tokens"), "too large"),
    (FakeClaude([EDIT], stop_reason="refusal"), "declined"),
    (FakeClaude(401), "credentials"),
    (FakeClaude(429), "rate limited"),
    (FakeClaude(500), "Claude API error (500)"),
    (FakeClaude([("list_files", {"prefix": ""})]), "didn't finish"),
])
def test_claude_failures_end_the_action_and_push_nothing(execute, gh, claude, error):
    _, row = execute(claude)
    assert row["status"] == "failed" and error in row["error"]
    assert gh.writes() == []


def test_push_access_is_rechecked_at_execute_time(execute, gh):
    claude = FakeClaude([EDIT], [DONE])
    gh.permission = "read"
    _, row = execute(claude)
    assert row["status"] == "failed" and "can't push" in row["error"]
    gh.permission, gh.permission_user_id = "admin", 12345  # login now belongs to someone else
    _, row = execute(claude)
    assert row["status"] == "failed" and "can't push" in row["error"]
    assert claude.requests == [] and gh.writes() == []


def test_retry_after_a_crash_returns_the_existing_pr(execute, gh):
    gh.pulls = [{"head": BRANCH, "html_url": "https://github.com/acme/web/pull/5"}]
    claude = FakeClaude([EDIT], [DONE])
    _, row = execute(claude)
    assert row["external_url"].endswith("/pull/5")
    assert claude.requests == [] and len(gh.pulls) == 1


def test_retry_reuses_a_branch_left_without_a_pr(execute, gh):
    gh.branches = {BRANCH: "old"}
    _, row = execute(FakeClaude([EDIT], [DONE]))
    assert row["status"] == "executed" and gh.branches == {BRANCH: "c1"}


def test_repos_without_draft_support_get_a_marked_pr(execute, gh):
    gh.drafts_allowed = False
    _, row = execute(FakeClaude([EDIT], [DONE]))
    assert row["status"] == "executed" and gh.pulls[0]["title"] == "[Draft] Fix Safari login"


def test_executable_bit_is_kept(execute, gh):
    edit = ("edit_file", {"path": "run.sh", "old_text": "hi", "new_text": "bye"})
    execute(FakeClaude([edit], [DONE]))
    assert gh.modes == {"run.sh": "100755"}


@pytest.mark.parametrize(("table", "hint"), [
    ("project_repositories", "Link a GitHub repository"), ("github_accounts", "Connect your own GitHub"),
])
def test_missing_setup_is_explained_without_claiming(execute, ready, table, hint):
    ready.tables[table] = []
    r, row = execute(FakeClaude([DONE]))
    assert r.status_code == 409 and hint in r.json()["detail"]
    assert row["status"] == "draft"


def test_hung_fix_is_stopped(execute, monkeypatch):
    async def hang(**_k):
        await asyncio.sleep(5)

    monkeypatch.setattr(code_fix, "run", hang)
    monkeypatch.setattr(actions, "MAX_FIX_DURATION", timedelta(seconds=0.05))
    _, row = execute(FakeClaude([DONE]))
    assert row["status"] == "failed" and "stopped" in row["error"]


def test_job_that_lost_its_claim_cannot_overwrite_the_row(ready):
    row = ready.tables["generated_actions"][0]
    row.update(status="executing", claimed_at="2026-01-02")
    actions._update_claimed(ready, row["id"], "2026-01-01", {"status": "failed"})
    assert ready.tables["generated_actions"][0]["status"] == "executing"


def test_tool_calls_cut_off_by_a_model_fallback_are_not_run(execute, gh):
    cut_off = ("create_file", {"path": "half.py", "content": "def unfin"})
    claude = FakeClaude([cut_off, ("fallback", {"model": "claude-opus-4-8"}), EDIT], [DONE])
    _, row = execute(claude)
    assert row["status"] == "executed" and list(gh.committed) == ["app/login.py"]
    # Neither the dropped call nor the reasoning before the handover is sent back.
    sent = claude.requests[1]["messages"][1]["content"]
    assert [b["type"] for b in sent] == ["fallback", "tool_use"]
    assert [r["tool_use_id"] for r in claude.tool_results(1)] == [sent[1]["id"]]


def test_each_user_can_only_run_a_few_fixes_at_once(execute, ready):
    now = actions.runs.now_iso()
    running = {"project_id": "p1", "action_type": "github_pr", "status": "executing", "executed_by": "u1"}
    ready.tables["generated_actions"] += [{**running, "id": "r1", "claimed_at": now},
                                          {**running, "id": "r2", "claimed_at": now}]
    r, row = execute(FakeClaude([EDIT], [DONE]))
    assert r.status_code == 429 and row["status"] == "draft"
    ready.tables["generated_actions"][1]["claimed_at"] = "2026-01-01"  # abandoned, doesn't count
    r, _ = execute(FakeClaude([EDIT], [DONE]))
    assert r.status_code == 202
