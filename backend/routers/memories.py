"""Hyperspell memory operations exposed to the frontend.

Five endpoints, all scoped to a project (resolved → hyperspell_user_id):

  POST   /memories/add        — push arbitrary text to the user's vault
  POST   /memories/upload     — multipart file upload to the vault
  GET    /memories/status     — per-provider indexing progress
  POST   /memories/web-crawl  — index a website (source = web_crawler)
  POST   /memories/session    — store a transcript / agent trace

These are thin wrappers over the SDK. They do **not** mirror into Supabase —
that's `/ingest/hyperspell`'s job. Run that to pull-and-embed after you've
added new memories you want in `project_context`.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from supabase import Client

from dependencies import User, get_current_user, get_supabase
from services import access, hyperspell, supabase_writer

router = APIRouter(prefix="/memories", tags=["memories"])
log = logging.getLogger(__name__)


def _resolve_user_id(
    sb: Client, user: User, project_id: str, *, provision: bool = True
) -> str:
    """Resolve project → hyperspell_user_id.

    `provision=True` (default) lazily provisions on first call — used by
    mutating endpoints that are auth-gated and may legitimately be the first
    call for a project. `provision=False` is for read-only endpoints that
    must not write to the project row.
    """
    project = access.require_project(sb, user, project_id)
    user_id = project.get("hyperspell_user_id")
    if not user_id:
        if not provision:
            raise HTTPException(
                409,
                f"project {project_id} has no hyperspell_user_id yet — "
                "call POST /connect/start first",
            )
        user_id = f"pri-{project_id}"
        supabase_writer.set_hyperspell_user_id(sb, project_id, user_id)
    return user_id


# ─── POST /memories/add ───────────────────────────────────────────────────────
class AddBody(BaseModel):
    projectId: str
    text: str = Field(..., min_length=1)
    title: str | None = None
    collection: str | None = None
    metadata: dict[str, Any] | None = None


@router.post(
    "/add",
    summary="Push arbitrary text into the project's Hyperspell vault",
)
async def add_memory(
    body: AddBody,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
) -> dict[str, Any]:
    user_id = _resolve_user_id(sb, user, body.projectId)
    try:
        return await hyperspell.memory_add(
            hyperspell_user_id=user_id,
            text=body.text,
            title=body.title,
            collection=body.collection,
            metadata=body.metadata,
        )
    except Exception as e:
        log.exception("memories.add failed")
        raise HTTPException(502, f"hyperspell add failed: {e}") from e


# ─── POST /memories/upload ────────────────────────────────────────────────────
@router.post(
    "/upload",
    summary="Upload a file to the project's Hyperspell vault",
)
async def upload_memory(
    projectId: str = Form(...),
    file: UploadFile = File(...),
    collection: str | None = Form(default=None),
    metadata: str | None = Form(
        default=None,
        description="Optional JSON-encoded metadata string (Hyperspell expects a string here).",
    ),
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
) -> dict[str, Any]:
    user_id = _resolve_user_id(sb, user, projectId)
    content = await file.read()
    if not content:
        raise HTTPException(400, "uploaded file is empty")
    if metadata is not None:
        # Validate it's parseable so we fail fast rather than letting Hyperspell reject.
        try:
            json.loads(metadata)
        except json.JSONDecodeError as e:
            raise HTTPException(400, f"metadata must be a JSON string: {e}") from e
    try:
        return await hyperspell.memory_upload(
            hyperspell_user_id=user_id,
            filename=file.filename or "upload.bin",
            content=content,
            content_type=file.content_type,
            collection=collection,
            metadata=metadata,
        )
    except Exception as e:
        log.exception("memories.upload failed")
        raise HTTPException(502, f"hyperspell upload failed: {e}") from e


# ─── GET /memories/status ─────────────────────────────────────────────────────
@router.get(
    "/status",
    summary="Per-provider indexing progress for the project",
)
async def status(
    projectId: str,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
) -> dict[str, Any]:
    # Read-only endpoint MUST NOT write to projects.hyperspell_user_id.
    user_id = _resolve_user_id(sb, user, projectId, provision=False)
    try:
        return await hyperspell.memory_status(user_id)
    except Exception as e:
        log.warning("memories.status failed: %s", e)
        raise HTTPException(502, f"hyperspell status failed: {e}") from e


# ─── POST /memories/web-crawl ─────────────────────────────────────────────────
class WebCrawlBody(BaseModel):
    projectId: str
    url: str
    limit: int | None = Field(default=None, ge=1, le=500)
    max_depth: int | None = Field(default=None, ge=1, le=5)


@router.post(
    "/web-crawl",
    summary="Recursively crawl a URL into Hyperspell (source = web_crawler)",
)
async def web_crawl(
    body: WebCrawlBody,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
) -> dict[str, Any]:
    user_id = _resolve_user_id(sb, user, body.projectId)
    try:
        return await hyperspell.web_crawl(
            hyperspell_user_id=user_id,
            url=body.url,
            limit=body.limit,
            max_depth=body.max_depth,
        )
    except Exception as e:
        log.exception("web_crawler.index failed")
        raise HTTPException(502, f"hyperspell crawl failed: {e}") from e


# ─── POST /memories/session ───────────────────────────────────────────────────
ExtractMode = Literal["procedure", "memory", "mood"]
SessionFormat = Literal["vercel", "hyperdoc", "openclaw"]


class SessionBody(BaseModel):
    projectId: str
    # Either a list of {role, content} dicts (we'll JSON-encode for you) or an
    # already-JSON-encoded string. Plain text is NOT accepted — Hyperspell rejects.
    history: str | list[dict[str, Any]] = Field(...)
    format: SessionFormat = Field(
        default="vercel",
        description="Transcript shape. Default 'vercel' = [{role, content}, ...].",
    )
    title: str | None = None
    extract: list[ExtractMode] | None = Field(
        default=None,
        description="Hyperspell-side extraction. Subset of {procedure, memory, mood}.",
    )
    session_id: str | None = None
    metadata: dict[str, Any] | None = None


@router.post(
    "/session",
    summary="Store a meeting transcript / agent trace in Hyperspell",
)
async def add_session(
    body: SessionBody,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
) -> dict[str, Any]:
    user_id = _resolve_user_id(sb, user, body.projectId)
    try:
        return await hyperspell.session_add(
            hyperspell_user_id=user_id,
            history=body.history,
            format=body.format,
            title=body.title,
            extract=body.extract,
            session_id=body.session_id,
            metadata=body.metadata,
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:
        log.exception("sessions.add failed")
        raise HTTPException(502, f"hyperspell session failed: {e}") from e
