"""Which files in the linked repository a plan item is probably about.

The repository is read once per plan (``load``) and every item is matched
against it (``find``). The result is a hint for people reading the plan and for
Claude, which checks it before editing. Without a linked repository there are
no suggestions, rather than made-up ones.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from supabase import Client

from services import code_locate
from services.github_app import READ_PERMISSIONS, GitHubApp, GitHubError
from services.workspace import Workspace

log = logging.getLogger(__name__)

MAX_REFS = 3


async def load(sb: Client, app: GitHubApp | None, project_id: str, user_id: str) -> Workspace | None:
    """The project's repository, or None if there isn't one linked.
    Raises GitHubError if it can't be read, or not by this user: being in the
    project doesn't give someone access to its repository."""
    if app is None:
        return None
    query = sb.table("project_repositories").select("*").eq("project_id", project_id).limit(1)
    rows = (await asyncio.to_thread(query.execute)).data
    if not rows:
        return None
    link = rows[0]
    query = sb.table("github_accounts").select("*").eq("user_id", user_id).limit(1)
    accounts = (await asyncio.to_thread(query.execute)).data
    if not accounts:
        raise GitHubError("connect your GitHub account to get them")
    login = accounts[0]["login"]
    async with app.repo(
        installation_id=link["installation_id"], repo_id=link["repo_id"], permissions=READ_PERMISSIONS
    ) as repo:
        if not await repo.user_can_push(login=login, github_user_id=accounts[0]["github_user_id"]):
            raise GitHubError(f"@{login} can't push to the linked repository")
        head = await repo.commit()
        tree = await repo.tree(head.tree_sha)
        tarball = await repo.tarball(head.sha)
    ws = await asyncio.to_thread(Workspace.from_tarball, tarball, tree)
    await asyncio.to_thread(ws.graph)
    return ws


async def find(ws: Workspace | None, item: dict[str, Any]) -> list[dict[str, Any]]:
    """Up to ``MAX_REFS`` of ``{path, lines, symbol}``, likeliest first."""
    if ws is None:
        return []
    query = " ".join(str(item.get(k) or "") for k in ("code_query", "title", "description"))
    return await asyncio.to_thread(code_locate.suggest, ws.files, ws.graph(), query, MAX_REFS)


def ground(payload: dict[str, Any], ws: Workspace | None, refs: list[dict[str, Any]]) -> dict[str, Any]:
    """A drafted PR with only files that exist in the repository: the drafting
    model sometimes names ones that don't."""
    named = payload.get("files_to_touch")
    named = [str(p) for p in named] if isinstance(named, list) else []
    real = [p for n in named if ws and (p := code_locate.exists_as(ws.files, n))]
    return {**payload, "files_to_touch": list(dict.fromkeys(real)) or [r["path"] for r in refs]}
