"""POST /actions/{id}/execute. Running a fix is covered in test_code_fix.py."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dependencies import get_supabase
from routers import actions
from services.github_app import get_github_app
from tests.conftest import AUTH, OUTSIDER


@pytest.fixture
def client(sb):
    app = FastAPI()
    app.include_router(actions.router)
    app.dependency_overrides[get_supabase] = lambda: sb
    app.dependency_overrides[get_github_app] = lambda: None
    return TestClient(app)


def add(sb, **fields):
    sb.tables["generated_actions"] = [
        {"id": "a1", "project_id": "p1", "action_type": "github_pr", "payload": {}, "status": "draft", **fields}
    ]


def test_only_project_members_can_execute(client, sb):
    add(sb)
    assert client.post("/actions/a1/execute").status_code == 401
    answer = client.post("/actions/a1/execute", headers=OUTSIDER)
    assert answer.status_code == 404
    # The same words as for an action that doesn't exist: nothing about the project.
    assert answer.json()["detail"] == "action a1 not found"


@pytest.mark.parametrize("kind", ["linear_ticket", "devin_handoff"])
def test_drafts_that_cannot_be_sent_are_never_marked_as_sent(client, sb, kind):
    add(sb, action_type=kind)
    r = client.post("/actions/a1/execute", headers=AUTH)
    assert r.status_code == 501 and "copy" in r.json()["detail"]
    assert sb.tables["generated_actions"][0]["status"] == "draft"


def test_a_finished_action_returns_its_link(client, sb):
    add(sb, status="executed", external_url="https://github.test/pull/1")
    r = client.post("/actions/a1/execute", headers=AUTH)
    assert r.status_code == 200 and r.json()["externalUrl"] == "https://github.test/pull/1"


def test_github_not_set_up_503_and_unknown_action_404(client, sb):
    add(sb)
    assert client.post("/actions/a1/execute", headers=AUTH).status_code == 503
    assert client.post("/actions/missing/execute", headers=AUTH).status_code == 404
