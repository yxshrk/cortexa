"""The github_pr action end to end: repo -> Claude -> branch -> draft PR."""
from __future__ import annotations

import asyncio
import re
from typing import Any

from supabase import Client

from dependencies import User
from services import code_agent
from services.code_agent import ProgressFn
from services.github_app import GitHubApp, GitHubError
from services.workspace import Workspace

TITLE_MAX = 200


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
    return (
        f"{fix.summary}\n\n"
        f"## How to verify\n{fix.how_to_verify}\n\n"
        f"{task}---\nWritten by Claude through Cortexa, at the request of {requested_by}. "
        "Nothing was run before this PR was opened: check CI and review it like any other change."
    )


async def run(
    *, sb: Client, app: GitHubApp, user: User, action: dict[str, Any], on_progress: ProgressFn
) -> str:
    """Write the fix and return the PR's URL.

    Raises GitHubError or CodeAgentError with a message fit for the user.
    """
    link, account, item = await asyncio.gather(
        asyncio.to_thread(_first, sb, "project_repositories", "project_id", action["project_id"]),
        asyncio.to_thread(_first, sb, "github_accounts", "user_id", user.id),
        asyncio.to_thread(_first, sb, "plan_items", "id", action.get("plan_item_id") or action["id"]),
    )
    if not link or not account:
        raise GitHubError("GitHub was disconnected before this could start")

    payload = action.get("payload") or {}
    title = " ".join(str(payload.get("title") or "Untitled fix").split())[:TITLE_MAX]
    branch = branch_name(action["id"], title)

    await on_progress(f"Opening {link['full_name']}")
    async with app.repo(installation_id=link["installation_id"], repo_id=link["repo_id"]) as repo:
        # Checked now, not when they connected: access may have been removed,
        # and project members don't all have access to the linked repo.
        if not await repo.user_can_push(
            login=account["login"], github_user_id=account["github_user_id"]
        ):
            raise GitHubError(f"@{account['login']} can't push to {repo.full_name}")
        if existing := await repo.find_pr(branch):
            return existing
        commit_sha, tree_sha = await repo.head()
        tree = await repo.tree(tree_sha)
        ws = await asyncio.to_thread(Workspace.from_tarball, await repo.tarball(commit_sha), tree)

    task = {
        "title": title,
        "details": payload.get("body"),
        "possible_files": payload.get("files_to_touch"),
        "category": (item or {}).get("category"),
        "background": (item or {}).get("description"),
        "next_step": (item or {}).get("next_step"),
    }
    fix = await code_agent.write_fix(ws=ws, task=task, on_progress=on_progress)

    await on_progress("Opening the draft pull request")
    # A fresh token, so none sits in memory during the minutes Claude spends.
    async with app.repo(installation_id=link["installation_id"], repo_id=link["repo_id"]) as repo:
        return await repo.open_draft_pr(
            commit_sha=commit_sha,
            tree_sha=tree_sha,
            branch=branch,
            changes=ws.changes(),
            title=title,
            body=_pr_body(
                payload, fix, requested_by=f"@{account['login']}", private=repo.private
            ),
        )
