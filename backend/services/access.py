"""Project membership checks.

The backend's Supabase client bypasses RLS, so this is the only thing between
one user and another user's project. Non-members get the same 404 as a project
that doesn't exist, so ids can't be probed. A route that finds the project
through another row (an action, a document, a meeting) passes that row's own
"not found" message, so a real row looks the same as a made-up id.
"""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from supabase import Client

from dependencies import User
from services import supabase_writer


def require_project(
    sb: Client, user: User, project_id: str | None, *, not_found: str | None = None
) -> dict[str, Any]:
    """Return the project row if ``user`` is a member of it, else raise 404."""
    if project_id and _is_member(sb, user, project_id):
        project = supabase_writer.get_project(sb, project_id)
        if project:
            return project
    raise HTTPException(404, not_found or f"project {project_id} not found")


def _is_member(sb: Client, user: User, project_id: str) -> bool:
    rows = (
        sb.table("project_members")
        .select("project_id")
        .eq("project_id", project_id)
        .eq("user_id", user.id)
        .limit(1)
        .execute()
        .data
    )
    return bool(rows)
