"""POST /actions/{id}/execute: human-approved, exactly-once dispatch."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dependencies import get_supabase
from routers import actions
from services import executors
from tests.conftest import AUTH, OUTSIDER


@pytest.fixture
def calls(monkeypatch):
    """Replace the linear executor with a recorder."""
    seen: list[dict] = []

    async def fake_linear(payload):
        seen.append(payload)
        return "https://linear.app/x/ENG-1"

    monkeypatch.setitem(executors.DISPATCH, "linear_ticket", fake_linear)
    return seen


@pytest.fixture
def client(sb):
    app = FastAPI()
    app.include_router(actions.router)
    app.dependency_overrides[get_supabase] = lambda: sb
    return TestClient(app)


def _action(sb, status: str, **extra) -> str:
    row = {
        "id": "a1",
        "project_id": "p1",
        "action_type": "linear_ticket",
        "payload": {"title": "Fix login"},
        "status": status,
        **extra,
    }
    sb.tables["generated_actions"] = [row]
    return row["id"]


def test_only_project_members_can_execute(client, sb, calls):
    _action(sb, "draft")
    assert client.post("/actions/a1/execute").status_code == 401
    assert client.post("/actions/a1/execute", headers=OUTSIDER).status_code == 404
    assert calls == []


def test_draft_executes_once_and_records_url(client, sb, calls):
    _action(sb, "draft")
    r = client.post("/actions/a1/execute", headers=AUTH)
    assert r.status_code == 200
    assert r.json() == {"externalUrl": "https://linear.app/x/ENG-1", "status": "executed"}
    assert calls == [{"title": "Fix login"}]
    row = sb.tables["generated_actions"][0]
    assert row["status"] == "executed" and row["external_url"] == r.json()["externalUrl"]


def test_already_executed_returns_stored_url_without_dispatch(client, sb, calls):
    _action(sb, "executed", external_url="https://linear.app/x/ENG-9")
    r = client.post("/actions/a1/execute", headers=AUTH)
    assert r.status_code == 200
    assert r.json()["externalUrl"] == "https://linear.app/x/ENG-9"
    assert calls == []


def test_concurrent_click_loses_the_claim(client, sb, calls):
    # Another request has already claimed the row ('executing'): this one must
    # not dispatch a second ticket.
    _action(sb, "executing")
    r = client.post("/actions/a1/execute", headers=AUTH)
    assert r.status_code == 409
    assert calls == []


def test_claim_abandoned_by_a_crash_is_released_and_retried(client, sb, calls):
    stale = (datetime.now(UTC) - actions.STALE_CLAIM_AFTER - timedelta(minutes=1)).isoformat()
    _action(sb, "executing", claimed_at=stale)
    r = client.post("/actions/a1/execute", headers=AUTH)
    assert r.status_code == 200 and len(calls) == 1


def test_recent_claim_is_not_stolen(client, sb, calls):
    _action(sb, "executing", claimed_at=datetime.now(UTC).isoformat())
    assert client.post("/actions/a1/execute", headers=AUTH).status_code == 409
    assert calls == []


def test_failed_action_can_be_retried(client, sb, calls):
    _action(sb, "failed")
    assert client.post("/actions/a1/execute", headers=AUTH).status_code == 200
    assert len(calls) == 1


def test_executor_error_marks_failed(client, sb, monkeypatch):
    async def boom(_payload):
        raise RuntimeError("linear down")

    monkeypatch.setitem(executors.DISPATCH, "linear_ticket", boom)
    _action(sb, "draft")
    r = client.post("/actions/a1/execute", headers=AUTH)
    assert r.status_code == 502
    row = sb.tables["generated_actions"][0]
    assert row["status"] == "failed" and row["error"] == "linear down"


def test_unknown_action_404(client, sb):
    sb.tables["generated_actions"] = []
    assert client.post("/actions/missing/execute", headers=AUTH).status_code == 404
