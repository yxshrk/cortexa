"""/context/query: hybrid ranking and the live-call latency budget."""
from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dependencies import get_supabase
from routers import context
from services import embeddings, hyperspell, meeting_note_embeddings
from tests.conftest import AUTH


def _row(**kw):
    base = {"origin": "local", "source": "drive", "id": "x", "title": None, "snippet": None,
            "ref_url": None, "ts": None, "score": 0.5, "_raw_score": 0.5}
    return {**base, **kw}


# ─── ranking (pure functions) ─────────────────────────────────────────────────
def test_lexical_overlap_beats_slightly_higher_cosine():
    exact = _row(id="exact", title="ENG-1234 rate limiter", _raw_score=0.50)
    vague = _row(id="vague", title="traffic shaping notes", _raw_score=0.55)
    ranked = context._hybrid_rerank([vague, exact], "ENG-1234 rate limiter")
    assert [r["id"] for r in ranked] == ["exact", "vague"]


def test_public_score_stays_raw_similarity():
    rows = context._hybrid_rerank([_row(id="a", _raw_score=0.4, score=0.4, title="a b")], "a b")
    public = context._public_context_row(rows[0])
    assert public["score"] == 0.4
    assert not any(k.startswith("_") for k in public)


@pytest.mark.parametrize(
    ("age", "expected"),
    [(timedelta(hours=1), 1.0), (timedelta(hours=48), 0.7), (timedelta(days=5), 0.4),
     (timedelta(days=30), 0.15)],
)
def test_recency_buckets(age, expected):
    ts = (datetime.now(UTC) - age).isoformat()
    assert context._recency_signal(ts) == expected


def test_recency_handles_missing_and_bad_ts():
    assert context._recency_signal(None) == 0.0
    assert context._recency_signal("not a date") == 0.0


def test_dedupe_keeps_best_ranked_copy_and_caps_k():
    rows = [
        _row(id="1", ref_url="u", _rank_score=0.3),
        _row(id="2", ref_url="u", _rank_score=0.9),
        _row(id="3", _rank_score=0.5),
        _row(id="4", _rank_score=0.1),
    ]
    out = context._dedupe_and_sort(rows, k=2)
    assert [r["id"] for r in out] == ["2", "3"]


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
    sb.tables["meeting_notes"] = [{"id": "n1", "type": "decision", "text": "ship v2"}]
    sb.rpcs["search_context"] = lambda _params: [
        {"source": "meeting", "id": "n1", "title": None, "snippet": "ship v2", "ref_url": None,
         "ts": datetime.now(UTC).isoformat(), "score": 0.8},
    ]

    async def fake_embed(_q):
        return [0.0] * embeddings.EMBED_DIM

    async def fake_backfill(*_a, **_k):
        return {"updated": 0}

    monkeypatch.setattr(embeddings, "embed_one", fake_embed)
    monkeypatch.setattr(
        meeting_note_embeddings, "backfill_missing_meeting_note_embeddings", fake_backfill
    )
    context._query_cache.clear()
    app = FastAPI()
    app.include_router(context.router)
    app.dependency_overrides[get_supabase] = lambda: sb
    return TestClient(app, headers=AUTH)


def test_slow_hyperspell_cannot_stall_the_answer(client, monkeypatch):
    async def slow_search(**_k):
        await asyncio.sleep(3)
        raise AssertionError("should have been abandoned")

    monkeypatch.setattr(hyperspell, "search_with_answer", slow_search)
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
    monkeypatch.setattr(hyperspell, "search_with_answer", no_hyperspell)
    t0 = time.monotonic()
    r = client.post("/context/query", json={"projectId": "p1", "query": "ship"})
    assert r.status_code == 200 and len(r.json()) == 1
    assert time.monotonic() - t0 < 1.0


def test_hyperspell_failure_degrades_to_local(client, monkeypatch):
    async def broken(**_k):
        raise RuntimeError("hyperspell 500")

    monkeypatch.setattr(hyperspell, "search_with_answer", broken)
    r = client.post("/context/query", json={"projectId": "p1", "query": "ship"})
    assert r.status_code == 200 and len(r.json()) == 1


def test_cached_answer_is_not_reused_for_a_larger_k(client, sb, monkeypatch):
    async def no_hyperspell(**_k):
        raise RuntimeError("off")

    monkeypatch.setattr(hyperspell, "search_with_answer", no_hyperspell)
    sb.rpcs["search_context"] = lambda params: [
        {"source": "drive", "id": f"d{i}", "title": None, "snippet": "ship", "ref_url": None,
         "ts": None, "score": 0.9 - i / 100}
        for i in range(params["p_limit"])
    ]
    small = client.post("/context/query", json={"projectId": "p1", "query": "ship", "k": 2})
    large = client.post("/context/query", json={"projectId": "p1", "query": "ship", "k": 5})
    assert len(small.json()) == 2
    assert len(large.json()) == 5


def test_unknown_project_404(client):
    r = client.post("/context/query", json={"projectId": "nope", "query": "x"})
    assert r.status_code == 404
