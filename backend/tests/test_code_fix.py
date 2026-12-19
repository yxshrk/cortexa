"""Approve a github_pr action -> Claude edits -> draft PR, over fake HTTP."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import worker
from dependencies import get_supabase
from routers import actions
from services import code_agent, code_fix, fix_jobs
from services.fix_jobs import Job
from services.github_app import get_github_app
from settings import get_settings
from tests.conftest import AUTH
from tests.fakes import FakeClaude, FakeGitHub

FILES = {"app/login.py": "def go():\n    return redirect('/')\n", "run.sh": "echo hi\n",
         ".github/workflows/ci.yml": "on: push\n"}
EDIT = ("edit_file", {"path": "app/login.py", "old_text": "redirect('/')", "new_text": "redirect('/home')"})
DONE = ("finish", {"outcome": "fixed", "summary": "Login looped.", "how_to_verify": "Run the login tests."})


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(code_fix, "PUSH_RETRIES", (0, 0))
    monkeypatch.setattr(fix_jobs, "SAVE_RETRIES", (0, 0))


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
        if r.status_code == 202:
            work(ready, gh)
        return r, ready.tables["generated_actions"][0]

    return _execute


def work(sb, gh) -> bool:
    """Have a worker do the next job that is due."""
    async def once():
        if job := await Job.claim(sb):
            await worker.run_job(job, gh.app())
        return job is not None

    return asyncio.run(once())


def later(sb, **ago) -> None:
    """Let time pass: the job is due, and its last push was ``ago``."""
    job = sb.tables["fix_jobs"][-1]
    job["run_at"] = datetime.now(UTC)
    job["pushed_at"] = (datetime.now(UTC) - timedelta(**(ago or {"minutes": 2}))).isoformat()


BRANCH = "cortexa/0a1b2c3d4e5f-fix-safari-login"


def test_approved_fix_becomes_a_draft_pr(execute, gh):
    claude = FakeClaude([("search_code", {"text": "REDIRECT", "prefix": ""})], [EDIT], [DONE])
    r, row = execute(claude)

    assert r.status_code == 202 and r.json() == {"externalUrl": None, "status": "executing"}
    assert row["status"] == "executed" and row["external_url"] == "https://github.com/acme/web/pull/1"
    assert row["executed_by"] == "u1" and row["progress"] is None and row["error"] is None
    assert row["changed_files"] == ["app/login.py"] and row["ci_status"] == "pending"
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
    assert gh.token_requests == [{
        "repository_ids": [42], "permissions": {"contents": "write", "pull_requests": "write", "metadata": "read"},
    }] * 2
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
    gh.pulls = [{"head": BRANCH, "number": 5, "html_url": "https://github.com/acme/web/pull/5"}]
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
    async def hang(*_a):
        await asyncio.sleep(5)

    monkeypatch.setitem(code_fix.STAGES, "write", hang)
    monkeypatch.setattr(worker, "MAX_STAGE_DURATION", timedelta(seconds=0.05))
    _, row = execute(FakeClaude([DONE]))
    assert row["status"] == "failed" and "stopped" in row["error"]


def test_tool_calls_cut_off_by_a_model_fallback_are_not_run(execute, gh):
    cut_off = ("create_file", {"path": "half.py", "content": "def unfin"})
    claude = FakeClaude([cut_off, ("fallback", {"model": "claude-opus-4-8"}), EDIT], [DONE])
    _, row = execute(claude)
    assert row["status"] == "executed" and list(gh.committed) == ["app/login.py"]
    # Neither the dropped call nor the reasoning before the handover is sent back.
    sent = claude.requests[1]["messages"][1]["content"]
    assert [b["type"] for b in sent] == ["fallback", "tool_use"]
    assert [r["tool_use_id"] for r in claude.tool_results(1)] == [sent[1]["id"]]


# ─── limits ───────────────────────────────────────────────────────────────────
def test_each_user_can_only_run_a_few_fixes_at_once(execute, ready):
    running = {"id": "other", "user_id": "u1", "action_id": "x", "status": "running", "stage": "write", "cost_usd": 0}
    ready.tables["fix_jobs"] += [dict(running), dict(running)]
    r, row = execute(FakeClaude([EDIT], [DONE]))
    assert r.status_code == 429 and row["status"] == "draft"
    for job in ready.tables["fix_jobs"]:
        job["stage"] = "ci"  # waiting for checks doesn't hold up the next fix
    assert execute(FakeClaude([EDIT], [DONE]))[0].status_code == 202


def test_daily_spending_limit(execute, ready):
    spent = get_settings().max_usd_per_user_per_day - get_settings().max_usd_per_fix + 0.01
    ready.tables["fix_jobs"].append({"user_id": "u1", "action_id": None, "status": "done", "stage": "ci",
                                     "cost_usd": spent})
    r, row = execute(FakeClaude([EDIT], [DONE]))
    assert r.status_code == 429 and "spending limit" in r.json()["detail"] and row["status"] == "draft"


def test_a_fix_stops_at_its_own_limit_and_records_the_cost(execute, ready, gh, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_usd_per_fix", 0.0002)  # each fake reply costs $0.000104
    claude = FakeClaude([("list_files", {"prefix": ""})])
    _, row = execute(claude)
    assert row["status"] == "failed" and "spending limit" in row["error"]
    assert len(claude.requests) == 2 and gh.writes() == []
    assert ready.tables["fix_jobs"][0]["cost_usd"] > 0


# ─── checks on the edits ──────────────────────────────────────────────────────
def test_code_that_does_not_parse_never_gets_out(execute, gh):
    broken = ("edit_file", {"path": "app/login.py", "old_text": "redirect('/')", "new_text": "redirect('/'"})
    claude = FakeClaude([broken], [DONE], [DONE],
                        [("edit_file", {"path": "app/login.py", "old_text": "redirect('/'", "new_text": "redirect('/home')"})],
                        [DONE])
    _, row = execute(claude)
    assert row["status"] == "executed" and gh.committed["app/login.py"].endswith("redirect('/home')\n")
    for request in (2, 3):  # finishing twice doesn't talk it round
        assert "syntax error" in claude.tool_results(request)[0]["content"]


def test_breaking_another_file_is_caught_and_an_overruled_warning_is_shown(execute, gh):
    gh.files["app/views.py"] = b"from app.login import go\n"
    rename = ("edit_file", {"path": "app/login.py", "old_text": "def go", "new_text": "def start"})
    claude = FakeClaude([rename], [DONE], [DONE])
    execute(claude)
    assert "app/views.py:1 imports 'go'" in claude.tool_results(2)[0]["content"]
    assert "Please check" in gh.pulls[0]["body"] and "app/views.py:1" in gh.pulls[0]["body"]


# ─── following the checks ─────────────────────────────────────────────────────
@pytest.fixture
def opened(execute, ready, gh):
    """The PR is open at c1 and its checks are about to be looked at."""
    _, row = execute(FakeClaude([EDIT], [DONE]))
    assert row["status"] == "executed"
    later(ready)
    return row


def row_of(sb):
    return sb.tables["generated_actions"][0]


def test_passing_checks_end_the_job(opened, ready, gh):
    gh.check("c1", "tests", "success")
    gh.check("c1", "lint", "skipped")
    gh.suites["c1"] = [{"app": {"name": "Vercel"}, "status": "queued", "latest_check_runs_count": 0}]
    assert work(ready, gh)
    assert (row_of(ready)["ci_status"], row_of(ready)["ci_summary"]) == ("passing", "1 check passed")
    assert ready.tables["fix_jobs"][0]["status"] == "done" and not work(ready, gh)
    assert gh.token_request["permissions"] == {
        "contents": "read", "metadata": "read", "pull_requests": "read",
        "checks": "read", "statuses": "read", "actions": "read"}


@pytest.mark.parametrize("setup", [
    lambda gh: gh.check("c1", "tests", None),
    lambda gh: gh.statuses.update(c1=[{"context": "deploy", "state": "pending"}]),
    # The first job passed, but the workflow has more to come.
    lambda gh: (gh.check("c1", "lint", "success"),
                gh.suites.update(c1=[{"app": {"name": "Actions"}, "status": "in_progress",
                                      "latest_check_runs_count": 1}])),
])
def test_unfinished_checks_are_looked_at_again(opened, ready, gh, setup):
    setup(gh)
    work(ready, gh)
    job = ready.tables["fix_jobs"][0]
    assert row_of(ready)["ci_status"] == "pending" and job["status"] == "queued"
    assert job["run_at"] > datetime.now(UTC)
    later(ready, hours=2)
    work(ready, gh)
    assert row_of(ready)["ci_status"] == "unknown" and "an hour" in row_of(ready)["ci_summary"]


def test_a_repository_without_checks_says_so(opened, ready, gh):
    work(ready, gh)
    assert row_of(ready)["ci_status"] == "pending"
    later(ready, minutes=5)
    work(ready, gh)
    assert row_of(ready)["ci_status"] == "none"


def test_skipped_checks_do_not_count_as_passing(opened, ready, gh):
    gh.check("c1", "tests", "skipped")
    gh.check("c1", "lint", "skipped")
    work(ready, gh)
    assert row_of(ready)["ci_status"] == "none" and "skipped" in row_of(ready)["ci_summary"]


def test_checks_from_a_deleted_app_are_readable(opened, ready, gh):
    gh.suites["c1"] = [{"app": None, "status": "in_progress", "latest_check_runs_count": 1}]
    work(ready, gh)
    assert row_of(ready)["ci_status"] == "pending"


def test_unlinking_the_repository_ends_the_watch(opened, ready, gh):
    ready.tables["project_repositories"] = []
    work(ready, gh)
    assert ready.tables["fix_jobs"][0]["status"] == "done" and row_of(ready)["ci_status"] == "unknown"


FIX_AGAIN = ("edit_file", {"path": "app/login.py", "old_text": "'/home'", "new_text": "'/me'"})
LOG = "\ufeff2026-12-18T08:05:39.4156601Z \x1b[31mFAILED test_login\x1b[0m\n##[error]exit code 1\nCleaning up\n"


def test_failing_checks_are_corrected_on_the_same_pr(opened, ready, gh, monkeypatch):
    gh.check("c1", "tests", "failure", LOG)
    claude = FakeClaude([FIX_AGAIN], [DONE])
    monkeypatch.setattr(code_agent, "make_client", claude.client)
    work(ready, gh)

    prompt = claude.requests[0]["messages"][0]["content"]
    assert "FAILED test_login\\n##[error]exit code 1" in prompt
    assert "Cleaning up" not in prompt and "x1b" not in prompt and "2026-12-18T" not in prompt
    assert "redirect('/home')" in prompt  # what it did last time
    assert gh.branches == {BRANCH: "c2"} and gh.commits["c2"]["parents"] == ["c1"] and len(gh.pulls) == 1
    assert row_of(ready)["ci_status"] == "pending" and "correction 1" in row_of(ready)["ci_summary"]

    later(ready)
    gh.check("c2", "tests", "success")
    work(ready, gh)
    assert row_of(ready)["ci_status"] == "passing" and row_of(ready)["progress"] is None


@pytest.mark.parametrize(("path", "statuses", "pushed"), [
    ("/git/blobs", [503], True),
    (f"/git/refs/heads/{BRANCH}", [503, 503], True),
    ("/git/blobs", [403], False),
    ("/git/blobs", [503, 503, 503], False),
])
def test_a_finished_correction_is_not_thrown_away_or_paid_for_twice(
    opened, ready, gh, monkeypatch, path, statuses, pushed
):
    gh.check("c1", "tests", "failure", LOG)
    claude = FakeClaude([FIX_AGAIN], [DONE])
    monkeypatch.setattr(code_agent, "make_client", claude.client)
    gh.fail[path] = statuses
    work(ready, gh)
    row = row_of(ready)
    assert len(claude.requests) == 2 and row["progress"] is None
    if pushed:
        assert gh.branches == {BRANCH: "c2"} and row["ci_status"] == "pending"
    else:
        assert "couldn't be pushed" in row["ci_summary"] and ready.tables["fix_jobs"][0]["status"] == "done"


def test_gives_up_after_two_corrections(opened, ready, gh, monkeypatch):
    claude = FakeClaude([FIX_AGAIN], [DONE], [("edit_file", {"path": "app/login.py", "old_text": "'/me'",
                                                              "new_text": "'/you'"})], [DONE])
    monkeypatch.setattr(code_agent, "make_client", claude.client)
    for sha in ("c1", "c2", "c3"):
        gh.check(sha, "tests", "failure", LOG)
        work(ready, gh)
        later(ready)
    assert row_of(ready)["ci_status"] == "failing" and "still fails after 2" in row_of(ready)["ci_summary"]
    assert row_of(ready)["status"] == "executed" and len(gh.commits) == 4 and len(claude.requests) == 4


def test_failures_that_are_not_ours_are_left_alone(opened, ready, gh, monkeypatch):
    claude = FakeClaude([DONE])
    monkeypatch.setattr(code_agent, "make_client", claude.client)
    gh.check("c0", "flaky", "failure")
    gh.check("c1", "flaky", "failure", LOG)
    work(ready, gh)
    assert "also fails without this change" in row_of(ready)["ci_summary"] and claude.requests == []


def test_stops_when_a_person_takes_over(opened, ready, gh):
    gh.check("c1", "tests", "failure", LOG)
    gh.commits["c2"] = {"message": "my own fix", "parents": ["c1"], "files": gh.files}
    gh.branches[BRANCH] = "c2"
    work(ready, gh)
    assert row_of(ready)["ci_status"] == "unknown" and "Someone else" in row_of(ready)["ci_summary"]


def test_a_push_during_the_correction_is_never_overwritten(opened, ready, gh, monkeypatch):
    gh.check("c1", "tests", "failure", LOG)

    async def meanwhile(**kw):
        gh.commits["c2"] = {"message": "mine", "parents": ["c1"], "files": gh.files}
        gh.branches[BRANCH] = "c2"
        kw["ws"].edit("app/login.py", "'/home'", "'/me'")
        return code_agent.Fix("s", "v")

    monkeypatch.setattr(code_agent, "repair", meanwhile)
    work(ready, gh)
    assert gh.branches == {BRANCH: "c2"} and "Someone else" in row_of(ready)["ci_summary"]


def test_correction_pushed_just_before_a_crash_is_recognised(opened, ready, gh):
    job = ready.tables["fix_jobs"][0]
    gh.commits["c2"] = {"message": f"Correct\n\nCortexa-Fix: {job['id']}/1", "parents": ["c1"], "files": gh.files}
    gh.branches[BRANCH] = "c2"
    work(ready, gh)
    assert job["head_sha"] == "c2" and job["repairs"] == 1 and job["status"] == "queued"


def test_closed_pr_is_no_longer_watched(opened, ready, gh):
    gh.pulls[0]["state"] = "closed"
    work(ready, gh)
    assert ready.tables["fix_jobs"][0]["status"] == "done" and row_of(ready)["ci_status"] is None


def test_app_without_permission_to_read_checks(opened, ready, gh):
    gh.denied = {"checks"}
    work(ready, gh)
    assert row_of(ready)["status"] == "executed" and "isn't allowed" in row_of(ready)["ci_summary"]


def test_github_outage_is_waited_out(opened, ready, gh):
    gh.down = True
    work(ready, gh)
    assert ready.tables["fix_jobs"][0]["status"] == "queued" and row_of(ready)["ci_status"] == "pending"


def test_a_brief_outage_while_opening_the_pr_costs_nothing_extra(execute, gh):
    claude = FakeClaude([EDIT], [DONE])
    gh.fail["/git/trees"] = [502]
    _, row = execute(claude)
    assert row["status"] == "executed" and len(claude.requests) == 2 and len(gh.pulls) == 1


def test_pr_opened_meanwhile_by_another_worker_is_used(ready, gh, monkeypatch):
    async def meanwhile(**kw):
        gh.branches[BRANCH] = "c1"
        gh.commits["c1"] = {"message": "theirs", "parents": ["c0"], "files": gh.files}
        gh.pulls.append({"head": BRANCH, "number": 1, "html_url": "https://github.com/acme/web/pull/1"})
        kw["ws"].edit("app/login.py", "'/'", "'/me'")
        return code_agent.Fix("s", "v")

    queued(ready)
    monkeypatch.setattr(code_agent, "write_fix", meanwhile)
    work(ready, gh)
    assert row_of(ready)["status"] == "executed" and len(gh.pulls) == 1 and gh.branches == {BRANCH: "c1"}


def test_a_worker_without_its_lease_never_pushes(ready, gh, monkeypatch):
    async def meanwhile(**kw):
        kw["ws"].edit("app/login.py", "'/'", "'/me'")
        ready.tables["fix_jobs"][0]["lease"] = "someone-else"
        return code_agent.Fix("s", "v")

    queued(ready)
    monkeypatch.setattr(code_agent, "write_fix", meanwhile)
    work(ready, gh)
    assert gh.writes() == [] and row_of(ready)["status"] == "executing"


# ─── surviving restarts ───────────────────────────────────────────────────────
def queued(sb) -> dict:
    fix_jobs.enqueue(sb, sb.tables["generated_actions"][0]["id"], "u1")
    return sb.tables["fix_jobs"][0]


def test_stopping_a_worker_puts_its_job_back(ready, gh, monkeypatch):
    async def forever(*_a):
        await asyncio.sleep(60)

    async def scenario():
        running = asyncio.create_task(worker.run(ready, gh.app()))
        while ready.tables["fix_jobs"][0]["status"] != "running":
            await asyncio.sleep(0.01)
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)

    queued(ready)
    monkeypatch.setitem(code_fix.STAGES, "write", forever)
    asyncio.run(scenario())
    assert ready.tables["fix_jobs"][0]["status"] == "queued" and row_of(ready)["status"] == "executing"


def test_worker_that_lost_its_lease_stops_and_writes_nothing(ready, gh, monkeypatch):
    finished = []

    async def slow(*_a):
        ready.tables["fix_jobs"][0]["lease"] = "someone-else"
        await asyncio.sleep(1)
        finished.append(True)

    queued(ready)
    monkeypatch.setitem(code_fix.STAGES, "write", slow)
    monkeypatch.setattr(fix_jobs, "HEARTBEAT_SECONDS", 0.02)
    work(ready, gh)
    assert finished == [] and row_of(ready)["status"] == "executing"


def test_a_database_blip_does_not_kill_a_fix(ready, gh, monkeypatch):
    save, failures = ready.rpcs["save_fix_job"], iter([True, True])

    def flaky(params):
        if next(failures, False):
            raise ConnectionError("blip")
        return save(params)

    async def slow(*_a):
        await asyncio.sleep(0.1)
        return code_fix.Outcome({"status": "done"}, {"status": "executed"})

    queued(ready)
    ready.rpcs["save_fix_job"] = flaky
    monkeypatch.setitem(code_fix.STAGES, "write", slow)
    monkeypatch.setattr(fix_jobs, "HEARTBEAT_SECONDS", 0.02)
    work(ready, gh)
    assert row_of(ready)["status"] == "executed"
