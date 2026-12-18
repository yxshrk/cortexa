"""Connect a GitHub account, and choose the repo a project's fixes go to.

    POST   /github/connect/start     -> GitHub consent URL
    POST   /github/connect/complete  <- code + state from GitHub's redirect
    GET    /github/status            connection, available repos, linked repo
    PUT    /github/repository        link one of the caller's repos to a project
    DELETE /github/repository        unlink it
    DELETE /github/account           forget the caller's GitHub account

GitHub redirects to a frontend page, which posts the code here with the user's
session. That is what proves the GitHub account and the Cortexa account belong
to the same person.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from supabase import Client

from dependencies import User, get_current_user, get_supabase
from services import access, runs
from services.github_app import Connection, GitHubApp, GitHubError, get_github_app

router = APIRouter(prefix="/github", tags=["github"])
log = logging.getLogger(__name__)


def require_github(app: GitHubApp | None = Depends(get_github_app)) -> GitHubApp:
    if app is None:
        raise HTTPException(503, "GitHub isn't set up on this server")
    return app


class StartBody(BaseModel):
    projectId: str


class StartResponse(BaseModel):
    url: str


class CompleteBody(BaseModel):
    code: str
    state: str


class CompleteResponse(BaseModel):
    projectId: str
    login: str
    repoCount: int


class LinkBody(BaseModel):
    projectId: str
    repoId: int


class RepoOut(BaseModel):
    id: int
    fullName: str
    private: bool


class StatusResponse(BaseModel):
    configured: bool
    login: str | None = None
    repos: list[RepoOut] = []
    linkedRepo: str | None = None
    installUrl: str | None = None


@router.post("/connect/start", response_model=StartResponse)
def connect_start(
    body: StartBody,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
    app: GitHubApp = Depends(require_github),
) -> StartResponse:
    access.require_project(sb, user, body.projectId)
    return StartResponse(url=app.authorize_url(user_id=user.id, project_id=body.projectId))


@router.post("/connect/complete", response_model=CompleteResponse)
async def connect_complete(
    body: CompleteBody,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
    app: GitHubApp = Depends(require_github),
) -> CompleteResponse:
    try:
        project_id = app.read_state(body.state, user_id=user.id)
        connection = await app.connect(body.code)
    except GitHubError as e:
        raise HTTPException(400, str(e)) from e
    await asyncio.to_thread(_save_connection, sb, user, connection)
    return CompleteResponse(
        projectId=project_id, login=connection.login, repoCount=len(connection.repos)
    )


@router.get("/status", response_model=StatusResponse)
def github_status(
    projectId: str,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
    app: GitHubApp | None = Depends(get_github_app),
) -> StatusResponse:
    access.require_project(sb, user, projectId)
    if app is None:
        return StatusResponse(configured=False)
    account = _rows(sb, "github_accounts", user_id=user.id)
    grants = _rows(sb, "github_repo_grants", user_id=user.id)
    link = _rows(sb, "project_repositories", project_id=projectId)
    return StatusResponse(
        configured=True,
        login=account[0]["login"] if account else None,
        repos=sorted(
            (
                RepoOut(id=g["repo_id"], fullName=g["full_name"], private=g["private"])
                for g in grants
            ),
            key=lambda r: r.fullName.lower(),
        ),
        linkedRepo=link[0]["full_name"] if link else None,
        installUrl=app.install_url,
    )


@router.put("/repository", status_code=204)
def link_repository(
    body: LinkBody,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
) -> Response:
    access.require_project(sb, user, body.projectId)
    # Only a repo GitHub told us this user can push to, never a bare id.
    grants = _rows(sb, "github_repo_grants", user_id=user.id, repo_id=body.repoId)
    if not grants:
        raise HTTPException(404, "that repository isn't available to your GitHub account")
    grant = grants[0]
    sb.table("project_repositories").upsert(
        {
            "project_id": body.projectId,
            "repo_id": grant["repo_id"],
            "installation_id": grant["installation_id"],
            "full_name": grant["full_name"],
            "linked_by": user.id,
            "linked_at": runs.now_iso(),
        },
        on_conflict="project_id",
    ).execute()
    _set_repo_url(sb, body.projectId, f"https://github.com/{grant['full_name']}")
    return Response(status_code=204)


@router.delete("/repository", status_code=204)
def unlink_repository(
    projectId: str,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
) -> Response:
    access.require_project(sb, user, projectId)
    sb.table("project_repositories").delete().eq("project_id", projectId).execute()
    _set_repo_url(sb, projectId, None)
    return Response(status_code=204)


@router.delete("/account", status_code=204)
def disconnect_account(
    user: User = Depends(get_current_user), sb: Client = Depends(get_supabase)
) -> Response:
    """Repo grants go with it (ON DELETE CASCADE). Projects stay linked, but
    this user can't run fixes on them until they connect again."""
    sb.table("github_accounts").delete().eq("user_id", user.id).execute()
    return Response(status_code=204)


# ─── DB helpers (sync) ────────────────────────────────────────────────────────
def _rows(sb: Client, table: str, **where: Any) -> list[dict[str, Any]]:
    q = sb.table(table).select("*")
    for column, value in where.items():
        q = q.eq(column, value)
    return q.execute().data or []


def _set_repo_url(sb: Client, project_id: str, url: str | None) -> None:
    sb.table("projects").update({"repo_url": url}).eq("id", project_id).execute()


def _save_connection(sb: Client, user: User, connection: Connection) -> None:
    sb.table("github_accounts").upsert(
        {
            "user_id": user.id,
            "github_user_id": connection.github_user_id,
            "login": connection.login,
            "connected_at": runs.now_iso(),
        },
        on_conflict="user_id",
    ).execute()
    # Replace, so repos they lost access to disappear.
    sb.table("github_repo_grants").delete().eq("user_id", user.id).execute()
    if connection.repos:
        sb.table("github_repo_grants").insert(
            [
                {
                    "user_id": user.id,
                    "repo_id": r.repo_id,
                    "installation_id": r.installation_id,
                    "full_name": r.full_name,
                    "private": r.private,
                }
                for r in connection.repos
            ]
        ).execute()
