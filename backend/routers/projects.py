"""POST /projects: create a project owned by the signed-in user.

Listing needs no endpoint: the browser reads ``projects`` directly and RLS
returns the ones the user belongs to.
"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, StringConstraints
from supabase import Client

from dependencies import User, get_current_user, get_supabase

router = APIRouter(prefix="/projects", tags=["projects"])


class CreateProjectBody(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class ProjectResponse(BaseModel):
    id: str
    name: str


@router.post("", response_model=ProjectResponse, status_code=201)
def create_project(
    body: CreateProjectBody,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
) -> ProjectResponse:
    rows = sb.rpc("create_project", {"p_name": body.name, "p_user_id": user.id}).execute().data
    if not rows:
        raise HTTPException(500, "project was not created")
    return ProjectResponse(id=str(rows[0]["id"]), name=rows[0]["name"])
