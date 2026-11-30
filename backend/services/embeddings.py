"""OpenAI text-embedding-3-small wrapper.

One embedding space for everything (meeting notes, mirrored documents and
queries), so every vector in the database is comparable.
"""
from __future__ import annotations

from openai import AsyncOpenAI

from settings import get_settings

EMBED_MODEL = "text-embedding-3-small"
EMBED_DIM = 1536
MAX_INPUT_CHARS = 8000
# Bulk calls (ingest, backfill) get a generous timeout; the single query embed
# sits on the live /context/query path and should fail fast instead.
REQUEST_TIMEOUT_S = 60.0
QUERY_TIMEOUT_S = 5.0
# One request is capped at 2048 inputs and ~300k tokens. 8,000 chars is roughly
# 2k tokens, so 64 inputs per call stays well inside both limits.
BATCH_SIZE = 64


_client: AsyncOpenAI | None = None


def _get_client() -> AsyncOpenAI:
    global _client
    if _client is None:
        s = get_settings()
        if not s.openai_key:
            raise RuntimeError("OPENAI_KEY not set; cannot embed.")
        _client = AsyncOpenAI(api_key=s.openai_key, timeout=REQUEST_TIMEOUT_S)
    return _client


async def embed_one(text: str) -> list[float]:
    """Embed a single query. Empty text maps to the zero vector."""
    if not text or not text.strip():
        return [0.0] * EMBED_DIM
    client = _get_client().with_options(timeout=QUERY_TIMEOUT_S, max_retries=1)
    r = await client.embeddings.create(model=EMBED_MODEL, input=text[:MAX_INPUT_CHARS])
    return r.data[0].embedding


async def embed_many(texts: list[str]) -> list[list[float]]:
    """Embed many texts, batched to stay under the per-request limits.
    Output order matches input order."""
    out: list[list[float]] = []
    for i in range(0, len(texts), BATCH_SIZE):
        batch = [(t or " ")[:MAX_INPUT_CHARS] for t in texts[i : i + BATCH_SIZE]]
        r = await _get_client().embeddings.create(model=EMBED_MODEL, input=batch)
        out.extend(d.embedding for d in sorted(r.data, key=lambda d: d.index))
    return out
