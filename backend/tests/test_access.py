"""Who can call what: every route needs a login, and projects need membership."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import main
from dependencies import get_supabase
from services.github_app import get_github_app
from tests.conftest import AUTH, OUTSIDER
from tests.fakes import FakeGitHub


@pytest.fixture
def client(sb):
    main.app.dependency_overrides[get_supabase] = lambda: sb
    main.app.dependency_overrides[get_github_app] = FakeGitHub({}).app
    yield TestClient(main.app)  # no `with`: skips the startup reap
    main.app.dependency_overrides.clear()


ROUTES = [
    (method.upper(), path)
    for path, methods in main.app.openapi()["paths"].items()
    for method in methods
    if path != "/health"
]


def test_route_list_is_complete():
    assert len(ROUTES) >= 20
    assert ("POST", "/actions/{action_id}/execute") in ROUTES


@pytest.mark.parametrize(("method", "path"), ROUTES)
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer forged"},
                                     {"Authorization": "Bearer anon-key"}])
def test_every_route_needs_a_signed_in_user(client, method, path, headers):
    assert client.request(method, path, headers=headers).status_code == 401


PROJECT_ROUTES = [
    ("POST", "/context/query", {"json": {"projectId": "p1", "query": "q"}}),
    ("GET", "/context/briefing", {"params": {"projectId": "p1"}}),
    ("POST", "/plan/generate", {"json": {"projectId": "p1"}}),
    ("POST", "/ingest/hyperspell", {"json": {"projectId": "p1"}}),
    ("DELETE", "/ingest/document/d1", {}),
    ("POST", "/meetings/start", {"json": {"projectId": "p1"}}),
    ("POST", "/meetings/m1/end", {}),
    ("POST", "/connect/start", {"json": {"projectId": "p1", "source": "slack"}}),
    ("GET", "/connect/status", {"params": {"projectId": "p1"}}),
    ("GET", "/connect/integrations", {"params": {"projectId": "p1"}}),
    ("POST", "/connect/revoke", {"json": {"projectId": "p1", "source": "slack"}}),
    ("POST", "/github/connect/start", {"json": {"projectId": "p1"}}),
    ("GET", "/github/status", {"params": {"projectId": "p1"}}),
    ("PUT", "/github/repository", {"json": {"projectId": "p1", "repoId": 1}}),
    ("DELETE", "/github/repository", {"params": {"projectId": "p1"}}),
]
# Act on the caller alone, or (execute) covered in test_actions.py.
OTHER_ROUTES = {
    ("POST", "/projects"), ("POST", "/rt/token"), ("POST", "/github/connect/complete"),
    ("DELETE", "/github/account"), ("POST", "/actions/{action_id}/execute"),
}


def test_no_project_route_is_missing_from_the_list_below():
    listed = {(m, p.replace("/d1", "/{document_id}").replace("/m1/", "/{meeting_id}/")) for m, p, _ in PROJECT_ROUTES}
    assert listed | OTHER_ROUTES == set(ROUTES)


@pytest.mark.parametrize(("method", "path", "kw"), PROJECT_ROUTES)
def test_outsiders_cannot_reach_a_project(client, sb, method, path, kw):
    sb.tables["project_context"] = [{"id": "d1", "project_id": "p1"}]
    sb.tables["meetings"] = [{"id": "m1", "project_id": "p1", "status": "live"}]
    before = {name: [dict(r) for r in rows] for name, rows in sb.tables.items() if rows}
    assert client.request(method, path, headers=OUTSIDER, **kw).status_code == 404
    assert {k: v for k, v in sb.tables.items() if v} == before


@pytest.mark.parametrize(("method", "real", "made_up"), [
    ("DELETE", "/ingest/document/d1", "/ingest/document/d2"),
    ("POST", "/meetings/m1/end", "/meetings/m2/end"),
])
def test_outsiders_cannot_tell_a_real_row_from_a_made_up_one(client, sb, method, real, made_up):
    sb.tables["project_context"] = [{"id": "d1", "project_id": "p1"}]
    sb.tables["meetings"] = [{"id": "m1", "project_id": "p1", "status": "live"}]
    answers = [client.request(method, path, headers=OUTSIDER) for path in (real, made_up)]
    assert [a.status_code for a in answers] == [404, 404]
    details = [a.json()["detail"] for a in answers]
    assert details[0] == details[1].replace("2", "1")  # the same words, only the id differs


def test_cached_status_is_not_served_to_outsiders(client):
    params = {"projectId": "p1"}
    assert client.get("/connect/status", params=params, headers=AUTH).status_code == 200
    assert client.get("/connect/status", params=params, headers=OUTSIDER).status_code == 404


def test_creating_a_project_makes_the_caller_its_owner(client, sb):
    seen = []
    sb.rpcs["create_project"] = lambda p: seen.append(p) or [{"id": "new", "name": p["p_name"]}]
    r = client.post("/projects", json={"name": "  Billing "}, headers=AUTH)
    assert r.status_code == 201 and r.json() == {"id": "new", "name": "Billing"}
    assert seen == [{"p_name": "Billing", "p_user_id": "u1"}]
    assert client.post("/projects", json={"name": "  "}, headers=AUTH).status_code == 422
