"""The github_pr action end to end, in two stages run by ``worker.py``.

  write  repo -> Claude -> branch -> draft PR
  ci     wait for the PR's checks; if one fails, give Claude the log and push a
         correction to the same PR, at most ``MAX_REPAIRS`` times

Waiting isn't a loop in this process. While checks are running, the ``ci`` stage
hands the job back to the queue with a delay (``_wait``: ``CI_POLL_SECONDS``),
and a worker picks it up again when it is due. So a restart loses nothing, and
no worker sits idle while CI runs. "Repair" in the code and "correction" in the
UI are the same thing.

Each stage can be run again from the start after a crash: a PR that was already
opened or a correction that was already pushed is found on GitHub and kept.
"""
from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

from supabase import Client

from dependencies import User
from services import code_agent
from services.code_agent import CodeAgentError
from services.fix_jobs import Job
from services.github_app import (
    CHECK_PERMISSIONS,
    Checks,
    Commit,
    FailedCheck,
    GitHubApp,
    GitHubError,
    GitHubStatusError,
    PullRequest,
    Repo,
)
from services.workspace import Workspace

TITLE_MAX = 200
MAX_REPAIRS = 2
CI_POLL_SECONDS = 45
# Checks take a moment to appear after a push. Until then, none means "not yet".
CI_SETTLE = timedelta(seconds=40)
CI_NONE_AFTER = timedelta(minutes=3)
CI_GIVE_UP = timedelta(hours=1)
PUSH_RETRIES = (3, 10, 30)
T = TypeVar("T")
MAX_FAILURES_SENT = 4
MAX_LOG_CHARS = 12_000
MAX_DIFF_CHARS = 60_000

_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_LOG_TIME = re.compile(r"(?m)^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ?")


@dataclass(frozen=True)
class Outcome:
    """What a stage changed: columns of the job, and of the user's action."""

    job: dict[str, Any]
    action: dict[str, Any] = field(default_factory=dict)
    delay: int = 0


def _first(sb: Client, table: str, column: str, value: str) -> dict[str, Any] | None:
    rows = sb.table(table).select("*").eq(column, value).limit(1).execute().data
    return rows[0] if rows else None


def preflight(sb: Client, user: User, project_id: str) -> str | None:
    """What the user still has to set up before a fix can run, if anything."""
    if not _first(sb, "project_repositories", "project_id", project_id):
        return "Link a GitHub repository to this project first."
    if not _first(sb, "github_accounts", "user_id", user.id):
        return "Connect your own GitHub account first."
    return None


def branch_name(action_id: str, title: str) -> str:
    """Contains the action id, so a retry after a crash finds earlier work."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].strip("-") or "fix"
    return f"cortexa/{action_id.replace('-', '')[:12]}-{slug}"


def _pr_body(
    payload: dict[str, Any], fix: code_agent.Fix, *, requested_by: str, private: bool
) -> str:
    # The task is drafted from internal discussion, so it stays out of public repos.
    task = (
        f"<details><summary>Original task</summary>\n\n{payload.get('body') or ''}\n\n</details>\n\n"
        if private
        else ""
    )
    doubts = "".join(f"- {w}\n" for w in fix.warnings)
    warnings = (
        f"## Please check\nAn automatic check flagged these, and Claude judged them false alarms:\n{doubts}\n"
        if doubts
        else ""
    )
    return (
        f"{fix.summary}\n\n"
        f"## How to verify\n{fix.how_to_verify}\n\n"
        f"{warnings}{task}---\nWritten by Claude through Cortexa, at the request of {requested_by}. "
        "Nothing was run before this PR was opened. If its checks fail, Claude may push a correction. "
        "Review it like any other change."
    )


# ─── shared by both stages ────────────────────────────────────────────────────
@dataclass(frozen=True)
class _Context:
    action: dict[str, Any]
    item: dict[str, Any]
    link: dict[str, Any]
    account: dict[str, Any]

    @property
    def payload(self) -> dict[str, Any]:
        return self.action.get("payload") or {}

    @property
    def title(self) -> str:
        return " ".join(str(self.payload.get("title") or "Untitled fix").split())[:TITLE_MAX]

    @property
    def repo(self) -> dict[str, int]:
        return {"installation_id": self.link["installation_id"], "repo_id": self.link["repo_id"]}

    @property
    def task(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "details": self.payload.get("body"),
            "possible_files": self.payload.get("files_to_touch"),
            "category": self.item.get("category"),
            "background": self.item.get("description"),
            "next_step": self.item.get("next_step"),
        }


def _load(sb: Client, row: dict[str, Any]) -> _Context:
    action = _first(sb, "generated_actions", "id", row["action_id"])
    link = _first(sb, "project_repositories", "project_id", action["project_id"]) if action else None
    account = _first(sb, "github_accounts", "user_id", row["user_id"])
    if not action or not link or not account:
        raise GitHubError("GitHub was disconnected before this could finish")
    item = _first(sb, "plan_items", "id", action["plan_item_id"]) if action.get("plan_item_id") else None
    return _Context(action, item or {}, link, account)


async def _require_push(repo: Repo, ctx: _Context) -> None:
    """Checked on every run, not when they connected: access may have been
    removed, and project members don't all have access to the linked repo."""
    login = ctx.account["login"]
    if not await repo.user_can_push(login=login, github_user_id=ctx.account["github_user_id"]):
        raise GitHubError(f"@{login} can't push to {repo.full_name}")


async def _workspace(repo: Repo, commit: Commit) -> Workspace:
    tree = await repo.tree(commit.tree_sha)
    return await asyncio.to_thread(Workspace.from_tarball, await repo.tarball(commit.sha), tree)


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ─── stage 1: write the fix ───────────────────────────────────────────────────
async def write(job: Job, app: GitHubApp) -> Outcome:
    """Raises GitHubError or CodeAgentError with a message fit for the user."""
    ctx = await asyncio.to_thread(_load, job.sb, job.row)
    branch = branch_name(ctx.action["id"], ctx.title)
    await job.progress(f"Opening {ctx.link['full_name']}")
    async with app.repo(**ctx.repo) as repo:
        await _require_push(repo, ctx)
        base = await repo.commit()
        if existing := await repo.find_pr(branch):
            changed = await repo.diff(base.sha, existing.head_sha)
            return _opened(branch, base.sha, existing, [f["path"] for f in changed])
        ws = await _workspace(repo, base)

    fix = await code_agent.write_fix(ws=ws, task=ctx.task, on_progress=job.progress, budget=job.budget)

    await job.progress("Opening the draft pull request")
    changes = ws.changes()
    sha = ""

    async def publish(repo: Repo) -> PullRequest:
        nonlocal sha
        # Another worker may have got here first if our lease ran out.
        if existing := await repo.find_pr(branch):
            return existing
        sha = sha or await repo.create_commit(parent=base, changes=changes, message=ctx.title)
        await repo.create_branch(branch, sha)
        requested_by = f"@{ctx.account['login']}"
        body = _pr_body(ctx.payload, fix, requested_by=requested_by, private=repo.private)
        return await repo.open_draft_pr(branch=branch, title=ctx.title, body=body)

    pr = await _publish(job, app, ctx, publish)
    return _opened(branch, base.sha, pr, [c.path for c in changes])


async def _publish(
    job: Job, app: GitHubApp, ctx: _Context, push: Callable[[Repo], Awaitable[T]]
) -> T:
    """Push finished work, trying again if GitHub is briefly unavailable rather
    than paying Claude to redo it. ``push`` must be safe to repeat."""
    for pause in (*PUSH_RETRIES, None):
        await job.save()  # raises if another worker has taken over
        try:
            # A fresh token, so none sits in memory during the minutes Claude spends.
            async with app.repo(**ctx.repo) as repo:
                await _require_push(repo, ctx)
                return await push(repo)
        except GitHubError as e:
            if pause is None or not e.temporary:
                raise
            await asyncio.sleep(pause)
    raise AssertionError("unreachable")


def _opened(branch: str, base_sha: str, pr: PullRequest, changed: list[str]) -> Outcome:
    return Outcome(
        job={"status": "queued", "stage": "ci", "branch": branch, "pr_number": pr.number,
             "base_sha": base_sha, "head_sha": pr.head_sha, "pushed_at": _now()},
        action={"status": "executed", "external_url": pr.url, "progress": None, "error": None,
                "ci_status": "pending", "ci_summary": "Waiting for the checks to start",
                "changed_files": changed},
        delay=CI_POLL_SECONDS,
    )


# ─── stage 2: follow the checks ───────────────────────────────────────────────
def _finish(status: str | None, summary: str | None) -> Outcome:
    return Outcome({"status": "done"}, {"ci_status": status, "ci_summary": summary, "progress": None})


def _wait(summary: str) -> Outcome:
    return Outcome(
        {"status": "queued"},
        {"ci_status": "pending", "ci_summary": summary, "progress": None},
        delay=CI_POLL_SECONDS,
    )


def _names(names: list[str]) -> str:
    unique = list(dict.fromkeys(names))
    return ", ".join(unique[:3]) + (f" and {len(unique) - 3} more" if len(unique) > 3 else "")


async def watch_ci(job: Job, app: GitHubApp) -> Outcome:
    """Never fails the action: its pull request is open either way."""
    try:
        return await _watch(job, app)
    except CodeAgentError as e:
        return _finish("failing", str(e)[:500])
    except GitHubError as e:
        if e.temporary and _age(job) < CI_GIVE_UP:
            return Outcome({"status": "queued"}, {"progress": None}, delay=CI_POLL_SECONDS)
        if isinstance(e, GitHubStatusError) and e.status in (403, 422):
            return _finish("unknown", "Cortexa's GitHub App isn't allowed to read this repository's checks")
        return _finish("unknown", f"Stopped watching the checks: {e}"[:500])


def _age(job: Job) -> timedelta:
    return datetime.now(UTC) - datetime.fromisoformat(job.row["pushed_at"])


def _trailer(job: Job, attempt: int) -> str:
    """Marks our corrections, so one pushed just before a crash is recognised."""
    return f"Cortexa-Fix: {job.id}/{attempt}"


async def _watch(job: Job, app: GitHubApp) -> Outcome:
    row = job.row
    ctx = await asyncio.to_thread(_load, job.sb, row)
    async with app.repo(**ctx.repo, permissions=CHECK_PERMISSIONS) as repo:
        pr = await repo.pr(row["pr_number"])
        if not pr.open:
            return _finish(None, None)
        if pr.head_sha != row["head_sha"]:
            head = await repo.commit(pr.head_sha)
            attempt = row["repairs"] + 1
            if head.parents == (row["head_sha"],) and _trailer(job, attempt) in head.message:
                changed = await repo.diff(row["base_sha"], pr.head_sha)
                return _corrected(pr.head_sha, attempt, [f["path"] for f in changed])
            return _finish("unknown", "Someone else pushed to this branch, so Claude has stopped here")
        checks = await repo.checks(row["head_sha"])
        if verdict := _verdict(checks, _age(job)):
            return verdict

        # Something failed. Ignore whatever was already failing before the fix.
        before = {c.name for c in (await repo.checks(row["base_sha"])).failed}
        ours = [c for c in checks.failed if c.name not in before]
        if not ours:
            return _finish("failing", f"{_names([c.name for c in checks.failed])} also fails without this change")
        names = _names([c.name for c in ours])
        if row["repairs"] >= MAX_REPAIRS:
            return _finish("failing", f"{names} still fails after {MAX_REPAIRS} corrections")
        await job.progress(f"Reading why {names} failed"[:200])
        reports = [r for c in ours[:MAX_FAILURES_SENT] if (r := await _report(repo, c))]
        if not reports:
            return _finish("failing", f"{names} failed without saying why; open it on GitHub")
        head = await repo.commit(row["head_sha"])
        ws = await _workspace(repo, head)
        previous = _within(await repo.diff(row["base_sha"], row["head_sha"]), MAX_DIFF_CHARS)

    attempt = row["repairs"] + 1
    await job.save(action={"ci_status": "failing", "ci_summary": f"{names} failed",
                           "progress": f"Correcting the fix, try {attempt} of {MAX_REPAIRS}"})
    fix = await code_agent.repair(
        ws=ws, task=ctx.task, previous_change=previous, failing_checks=reports,
        on_progress=job.progress, budget=job.budget,
    )

    changes = ws.changes()
    message = f"Correct: {ctx.title}\n\n{fix.summary}\n\n{_trailer(job, attempt)}"
    sha = ""

    async def publish(repo: Repo) -> bool:
        nonlocal sha
        # The same commit every time, so repeating a push that worked is harmless.
        sha = sha or await repo.create_commit(parent=head, changes=changes, message=message)
        return await repo.advance_branch(row["branch"], sha)

    try:
        pushed = await _publish(job, app, ctx, publish)
    except GitHubError as e:
        return _finish("failing", f"{names} failed, and the correction couldn't be pushed: {e}"[:500])
    if not pushed:
        return _finish("unknown", "Someone else pushed to this branch, so Claude has stopped here")
    return _corrected(sha, attempt, sorted({f["path"] for f in previous} | {c.path for c in changes}))


def _corrected(sha: str, attempt: int, changed: list[str]) -> Outcome:
    return Outcome(
        {"status": "queued", "head_sha": sha, "repairs": attempt, "pushed_at": _now()},
        {"ci_status": "pending", "ci_summary": f"Pushed correction {attempt}; waiting for the checks",
         "progress": None, "changed_files": changed},
        delay=CI_POLL_SECONDS,
    )


def _verdict(checks: Checks, age: timedelta) -> Outcome | None:
    """What to do about these checks, or None if some failed."""
    if checks.pending:
        if age > CI_GIVE_UP:
            return _finish("unknown", f"{_names(checks.pending)} was still running after an hour")
        return _wait(f"Running {_names(checks.pending)}")
    if not (checks.passed or checks.skipped or checks.failed or checks.unclear):
        if age < CI_NONE_AFTER:
            return _wait("Waiting for the checks to start")
        return _finish("none", "This repository has no checks, so nothing has tested this change")
    if age < CI_SETTLE:
        return _wait("Waiting for the checks to start")
    if checks.failed:
        return None
    if checks.unclear:
        return _finish("unknown", f"{_names(checks.unclear)} was cancelled or needs approval on GitHub")
    if not checks.passed:
        return _finish("none", "Every check was skipped, so nothing has tested this change. "
                               "Some repositories only run them once a PR is marked ready for review")
    n = len(checks.passed)
    return _finish("passing", f"{n} check{'' if n == 1 else 's'} passed")


async def _report(repo: Repo, check: FailedCheck) -> dict[str, str] | None:
    """What Claude is told about a failure, or None if nothing can be read."""
    log = ""
    if check.job_id:
        try:
            log = failure_excerpt(await repo.job_log(check.job_id))
        except GitHubError:  # expired or huge; the check's own text may do
            pass
    output = check.output[:MAX_LOG_CHARS]
    return {"check": check.name, "output": output, "log": log} if output or log else None


def failure_excerpt(log: str) -> str:
    """The part of a CI log that ends at its last error."""
    text = _LOG_TIME.sub("", _ANSI.sub("", log)).replace("\r", "")
    end = text.rfind("##[error]")
    if end != -1:
        line_end = text.find("\n", end)
        text = text[: line_end if line_end != -1 else len(text)]
    return text if len(text) <= MAX_LOG_CHARS else "...\n" + text[-MAX_LOG_CHARS:]


def _within(files: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    kept, size = [], 0
    for f in files:
        size += len(f["patch"])
        kept.append(f if size <= limit else {"path": f["path"], "patch": "(too long to show; read the file)"})
    return kept


STAGES = {"write": write, "ci": watch_ci}
