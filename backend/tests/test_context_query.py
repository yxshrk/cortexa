"""/context/query: hybrid ranking and the live-call latency budget."""
from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dependencies import get_supabase
from routers import context
from services import embeddings, hyperspell, meeting_note_embeddings
from settings import get_settings
from tests.conftest import AUTH


def _row(**kw):
    return {"source": "drive", "id": "x", "external_id": None, "title": None, "snippet": None, "ref_url": None,
            "ts": None, "note_type": None, "score": 0.5, "rank_score": 1 / 61, **kw}


def _hit(rid, snippet="live"):
    return hyperspell.SearchHit(source="slack", resource_id=rid, title=rid, snippet=snippet, ref_url=None)


# ─── merging our results with Hyperspell's ────────────────────────────────────
def test_a_document_found_by_both_is_listed_once_and_moves_up():
    local = [_row(id="1", external_id="A", rank_score=2 / 61), _row(id="2", external_id="B", rank_score=1 / 62, snippet="ours")]
    out = context._merge(local, [_hit("B"), _hit("C")], k=5)
    assert [(r["id"], r["origin"]) for r in out] == [("1", "local"), ("2", "local"), ("C", "hyperspell")]
    assert out[1]["snippet"] == "ours"
    local[0]["rank_score"] = 1 / 61
    assert context._merge(local, [_hit("B")], k=1)[0]["id"] == "2"


def test_notes_are_titled_by_their_type():
    out = context._merge([_row(source="meeting", note_type="action_item")], [], k=1)
    assert out[0]["title"] == "Action item"


def test_cache_is_bounded(monkeypatch):
    monkeypatch.setattr(context, "CACHE_MAX_ENTRIES", 3)
    cache: dict = {}
    for i in range(10):
        context._cache_put(cache, i, i, ttl_s=60, now=float(i))
    assert list(cache) == [7, 8, 9]
    assert context._cache_get(cache, 9, ttl_s=60, now=9.0) == 9
    assert context._cache_get(cache, 9, ttl_s=60, now=100.0) is None


# ─── endpoint ─────────────────────────────────────────────────────────────────
@pytest.fixture
def client(sb, monkeypatch):
    sb.tables["projects"] = [{"id": "p1", "hyperspell_user_id": "pri-p1"}]
    sb.rpcs["search_project"] = lambda _params: [
        _row(source="meeting", id="n1", snippet="ship v2", note_type="decision",
             ts=datetime.now(UTC).isoformat(), score=0.8),
    ]

    async def fake_embed(_q):
        return [0.0] * embeddings.EMBED_DIM

    async def fake_backfill(*_a, **_k):
        return {"updated": 0}

    async def nothing_found(**_k):  # Hyperspell answers, with nothing
        return []

    monkeypatch.setattr(embeddings, "embed_one", fake_embed)
    monkeypatch.setattr(
        meeting_note_embeddings, "backfill_missing_meeting_note_embeddings", fake_backfill
    )
    monkeypatch.setattr(hyperspell, "live_search", nothing_found)
    monkeypatch.setattr(get_settings(), "hyperspell_key", "test-key")
    context._query_cache.clear()
    app = FastAPI()
    app.include_router(context.router)
    app.dependency_overrides[get_supabase] = lambda: sb
    return TestClient(app, headers=AUTH)


def test_slow_hyperspell_cannot_stall_the_answer(client, monkeypatch):
    async def slow_search(**_k):
        await asyncio.sleep(3)
        raise AssertionError("should have been abandoned")

    monkeypatch.setattr(hyperspell, "live_search", slow_search)
    t0 = time.monotonic()
    r = client.post("/context/query", json={"projectId": "p1", "query": "ship"})
    elapsed = time.monotonic() - t0

    assert r.status_code == 200
    assert [x["id"] for x in r.json()] == ["n1"]
    assert r.json()[0]["title"] == "Decision"  # meeting-note type enrichment
    assert elapsed < context.HYPERSPELL_TIMEOUT_S + 1.0


def test_slow_embedding_backfill_cannot_stall_the_answer(client, monkeypatch):
    async def slow_backfill(*_a, **_k):
        await asyncio.sleep(3)

    async def no_hyperspell(**_k):
        raise RuntimeError("off")

    monkeypatch.setattr(context, "BACKFILL_BUDGET_S", 0.1)
    monkeypatch.setattr(
        meeting_note_embeddings, "backfill_missing_meeting_note_embeddings", slow_backfill
    )
    monkeypatch.setattr(hyperspell, "live_search", no_hyperspell)
    t0 = time.monotonic()
    r = client.post("/context/query", json={"projectId": "p1", "query": "ship"})
    assert r.status_code == 200 and len(r.json()) == 1
    assert time.monotonic() - t0 < 1.0


def test_hyperspell_failure_degrades_to_local(client, monkeypatch):
    async def broken(**_k):
        raise RuntimeError("hyperspell 500")

    monkeypatch.setattr(hyperspell, "live_search", broken)
    r = client.post("/context/query", json={"projectId": "p1", "query": "ship"})
    assert r.status_code == 200 and len(r.json()) == 1


def test_cached_answer_is_not_reused_for_a_larger_k(client, sb):
    sb.rpcs["search_project"] = lambda p: [_row(id=f"d{i}", rank_score=1 / (61 + i)) for i in range(p["p_limit"])]
    small = client.post("/context/query", json={"projectId": "p1", "query": "ship", "k": 2})
    large = client.post("/context/query", json={"projectId": "p1", "query": "ship", "k": 5})
    assert len(small.json()) == 2
    assert len(large.json()) == 5


def test_unknown_project_404(client):
    r = client.post("/context/query", json={"projectId": "nope", "query": "x"})
    assert r.status_code == 404


# ─── failures must not look like "nothing found" ──────────────────────────────
def ask(client):
    return client.post("/context/query", json={"projectId": "p1", "query": "ship"})


def test_without_embeddings_the_search_uses_words_and_is_not_cached(client, sb, monkeypatch):
    seen = []
    answer = sb.rpcs["search_project"]
    sb.rpcs["search_project"] = lambda p: seen.append(p) or answer(p)

    async def down(_q):
        raise RuntimeError("openai down")

    with monkeypatch.context() as m:
        m.setattr(embeddings, "embed_one", down)
        assert len(ask(client).json()) == 1
    assert len(ask(client).json()) == 1
    assert [p["q_emb"] is None for p in seen] == [True, False]
    ask(client)
    assert len(seen) == 2  # the complete answer was cached


def test_an_answer_without_hyperspell_is_not_cached(client, sb, monkeypatch):
    calls = []

    async def broken(**_k):
        calls.append(1)
        raise RuntimeError("hyperspell 500")

    monkeypatch.setattr(hyperspell, "live_search", broken)
    ask(client)
    ask(client)
    assert len(calls) == 2  # asked again, not served the partial answer


def test_without_hyperspell_set_up_answers_are_still_cached(client, sb, monkeypatch):
    seen = []
    answer = sb.rpcs["search_project"]
    sb.rpcs["search_project"] = lambda p: seen.append(p) or answer(p)
    monkeypatch.setattr(get_settings(), "hyperspell_key", None)
    ask(client)
    ask(client)
    assert len(seen) == 1


def test_a_search_that_failed_says_so(client, sb, monkeypatch):
    answer = sb.rpcs.pop("search_project")
    assert ask(client).status_code == 503

    async def live(**_k):
        return [_hit("a")]

    with monkeypatch.context() as m:
        m.setattr(hyperspell, "live_search", live)
        assert [r["origin"] for r in ask(client).json()] == ["hyperspell"]
    sb.rpcs["search_project"] = answer
    assert [r["id"] for r in ask(client).json()] == ["n1"]


def test_a_failed_briefing_is_not_cached(client, monkeypatch):
    params = {"projectId": "p1"}
    context._briefing_cache.clear()
    with monkeypatch.context() as m:
        m.setattr(context.briefing_builder, "_select", lambda _q: 1 / 0)
        assert client.get("/context/briefing", params=params).status_code == 503
    assert client.get("/context/briefing", params=params).status_code == 200
