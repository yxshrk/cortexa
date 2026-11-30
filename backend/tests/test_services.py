"""Progress trace, embedding batching, and the document chunker."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from services import embeddings, hyperspell, progress


# ─── progress trace ───────────────────────────────────────────────────────────
@pytest.fixture(autouse=True)
def _reset_rpc_flag(monkeypatch):
    monkeypatch.setattr(progress, "_rpc_available", True)


def test_append_uses_atomic_rpc_when_installed(sb):
    calls = []
    sb.rpcs[progress.APPEND_RPC] = lambda params: calls.append(params) or []
    progress.append_event(sb, "r1", {"phase": "load", "kind": "start"})
    assert calls and calls[0]["p_run_id"] == "r1" and "ts" in calls[0]["p_event"]


def test_append_falls_back_when_rpc_missing(sb):
    sb.tables["generation_runs"] = [{"id": "r1", "progress": []}]
    progress.append_event(sb, "r1", {"phase": "load", "kind": "start"})
    progress.append_event(sb, "r1", {"phase": "load", "kind": "end"})
    assert [e["kind"] for e in sb.tables["generation_runs"][0]["progress"]] == ["start", "end"]
    assert progress._rpc_available is False


def test_append_never_raises(sb):
    def broken(_params):
        raise RuntimeError("db down")

    sb.rpcs[progress.APPEND_RPC] = broken
    progress.append_event(sb, "r1", {"phase": "x", "kind": "y"})  # no exception


def test_unserializable_values_are_kept_as_repr():
    out = progress.safe_event({"ok": 1, "bad": {1, 2}})
    assert out["ok"] == 1 and isinstance(out["bad"], str)


# ─── embeddings ───────────────────────────────────────────────────────────────
def test_embed_many_batches_and_preserves_order(monkeypatch):
    batches = []

    async def create(*, model, input):
        batches.append(len(input))
        # Return out of order to prove we sort by index.
        data = [SimpleNamespace(index=i, embedding=[float(len(t))]) for i, t in enumerate(input)]
        return SimpleNamespace(data=list(reversed(data)))

    fake_client = SimpleNamespace(embeddings=SimpleNamespace(create=create))
    monkeypatch.setattr(embeddings, "_get_client", lambda: fake_client)
    texts = ["x" * (i + 1) for i in range(embeddings.BATCH_SIZE + 5)]
    out = asyncio.run(embeddings.embed_many(texts))
    assert batches == [embeddings.BATCH_SIZE, 5]
    assert [v[0] for v in out] == [float(len(t)) for t in texts]


def test_embed_many_never_sends_empty_strings(monkeypatch):
    sent = []

    async def create(*, model, input):
        sent.extend(input)
        return SimpleNamespace(data=[SimpleNamespace(index=i, embedding=[0.0]) for i in range(len(input))])

    monkeypatch.setattr(
        embeddings, "_get_client", lambda: SimpleNamespace(embeddings=SimpleNamespace(create=create))
    )
    asyncio.run(embeddings.embed_many(["", "a"]))
    assert all(sent)


# ─── chunker ──────────────────────────────────────────────────────────────────
def test_short_document_is_kept_whole():
    text = "Intro paragraph.\n\nSecond paragraph."
    out = hyperspell.build_embedding_text(text)
    assert "Intro paragraph." in out and "Second paragraph." in out


def test_long_document_samples_head_middle_and_tail_within_budget():
    paras = [f"PARA{i:03d} " + "lorem ipsum " * 90 for i in range(60)]
    out = hyperspell.build_embedding_text("\n\n".join(paras), max_chars=8000)
    assert len(out) <= 8000
    assert "PARA000" in out and "PARA059" in out and "PARA030" in out
