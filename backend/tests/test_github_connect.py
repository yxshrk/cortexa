"""Connecting a GitHub account and linking a repo."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dependencies import get_supabase
from routers import github
from services import github_app
from services.github_app import get_github_app
from tests.conftest import AUTH, OUTSIDER
from tests.fakes import FakeGitHub


@pytest.fixture
def gh():
    return FakeGitHub({})


@pytest.fixture
def client(sb, gh):
    app = FastAPI()
    app.include_router(github.router)
    app.dependency_overrides[get_supabase] = lambda: sb
    app.dependency_overrides[get_github_app] = gh.app
    return TestClient(app)


def start(client) -> str:
    r = client.post("/github/connect/start", json={"projectId": "p1"}, headers=AUTH)
    url = urlparse(r.json()["url"])
    assert url.hostname == "github.com"
    return parse_qs(url.query)["state"][0]


def complete(client, state, code="good", headers=AUTH):
    return client.post("/github/connect/complete", json={"code": code, "state": state}, headers=headers)


def test_connect_stores_pushable_repos_and_no_token(client, sb, gh):
    gh.user_repos += [gh._repo(43, "acme/readonly", push=False), gh._repo(44, "acme/old", push=True, archived=True)]
    r = complete(client, start(client))
    assert r.json() == {"projectId": "p1", "login": "octocat", "repoCount": 1}
    assert [g["full_name"] for g in sb.tables["github_repo_grants"]] == ["acme/web"]
    assert "user-tok" not in str(sb.tables) and gh.revoked == ["user-tok"]


def test_reconnecting_drops_repos_the_user_lost(client, sb, gh):
    complete(client, start(client))
    gh.user_repos = []
    assert complete(client, start(client)).json()["repoCount"] == 0
    assert sb.tables["github_repo_grants"] == []


def test_state_belongs_to_the_user_who_started(client, sb):
    r = complete(client, start(client), headers=OUTSIDER)
    assert r.status_code == 400 and "different user" in r.json()["detail"]
    assert "github_accounts" not in sb.tables


def test_forged_expired_and_bad_codes_are_rejected(client, monkeypatch):
    assert complete(client, "forged").status_code == 400
    assert complete(client, start(client), code="stolen").status_code == 400
    monkeypatch.setattr(github_app, "STATE_TTL_S", -10)
    assert complete(client, start(client)).status_code == 400


def test_link_only_accepts_repos_github_granted(client, sb):
    body = {"projectId": "p1", "repoId": 42}
    assert client.put("/github/repository", json=body, headers=AUTH).status_code == 404
    complete(client, start(client))
    assert client.put("/github/repository", json=body, headers=AUTH).status_code == 204
    assert sb.tables["projects"][0]["repo_url"] == "https://github.com/acme/web"
    status = client.get("/github/status", params={"projectId": "p1"}, headers=AUTH).json()
    assert status["linkedRepo"] == "acme/web" and status["login"] == "octocat"
    assert status["repos"] == [{"id": 42, "fullName": "acme/web", "private": True}]


def test_unlink_and_disconnect(client, sb):
    complete(client, start(client))
    client.put("/github/repository", json={"projectId": "p1", "repoId": 42}, headers=AUTH)
    assert client.delete("/github/repository", params={"projectId": "p1"}, headers=AUTH).status_code == 204
    assert client.delete("/github/account", headers=AUTH).status_code == 204
    status = client.get("/github/status", params={"projectId": "p1"}, headers=AUTH).json()
    assert status["linkedRepo"] is None and status["login"] is None


def test_unconfigured_server_says_so(client):
    client.app.dependency_overrides[get_github_app] = lambda: None
    assert client.get("/github/status", params={"projectId": "p1"}, headers=AUTH).json()["configured"] is False
    r = client.post("/github/connect/start", json={"projectId": "p1"}, headers=AUTH)
    assert r.status_code == 503
