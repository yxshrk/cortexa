"""Voice-agent endpoints.

  GET  /context/briefing?projectId=X
  POST /context/query    { projectId, query, k? }

The browser calls both mid-meeting with the signed-in user's access token, and
only for a project that user belongs to. They are read-only apart from the
meeting_note embedding backfill, a service-role repair step that doesn't change
the response contract.

Latency budget for /context/query (it runs while people are talking):
  * our own search (the search_project SQL function) ranks by meaning and by
    shared words. If OpenAI can't embed the query, it ranks by words alone;
  * Hyperspell's live search runs at the same time and gets HYPERSPELL_TIMEOUT_S;
    if it's late or fails, the answer goes out without it;
  * complete answers are cached for QUERY_CACHE_TTL_S because meetings circle a
    topic. Partial ones aren't, and if nothing could be searched the answer is a
    503, so "search is down" never looks like "nothing found".

Frozen response shapes
----------------------

`/context/query` returns ``ContextItem[]`` directly (no wrapping object) so the
voice agent can splat it into RAG context without a layer of unwrapping:

    [{
        origin: "local" | "hyperspell",
        source: "meeting" | "slack" | "drive" | "notion" | "gmail" | ...,
        id: string,
        title: string | null,
        snippet: string | null,
        ref_url: string | null,
        ts: string | null,
        score: number | null,
    }, ...]
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from supabase import Client

from dependencies import User, get_current_user, get_supabase
from services import (
    access,
    briefing_builder,
    embeddings,
    hyperspell,
    meeting_note_embeddings,
)
from settings import get_settings

router = APIRouter(prefix="/context", tags=["context"])
log = logging.getLogger(__name__)

HYPERSPELL_TIMEOUT_S = 0.5
QUERY_CACHE_TTL_S = 60.0
BRIEFING_CACHE_TTL_S = 60 * 60 * 6  # 6h — briefing is intentionally cheap
CACHE_MAX_ENTRIES = 512  # per cache, per process
DEFAULT_K = 6
MAX_K = 24
RRF_K = 60  # as in search_project
BACKFILL_LIMIT_PER_QUERY = 25
# The embedding repair is opportunistic; never let it hold the live answer.
BACKFILL_BUDGET_S = 2.0


def _cache_get(cache: dict, key: Any, ttl_s: float, now: float) -> Any | None:
    hit = cache.get(key)
    if hit and now - hit[0] < ttl_s:
        return hit[1]
    return None


def _cache_put(cache: dict, key: Any, value: Any, ttl_s: float, now: float) -> None:
    """Insert, then keep the cache bounded: drop expired entries first, then
    the oldest (dicts preserve insertion order)."""
    cache.pop(key, None)
    cache[key] = (now, value)
    if len(cache) <= CACHE_MAX_ENTRIES:
        return
    for k in [k for k, (ts, _) in cache.items() if now - ts >= ttl_s]:
        del cache[k]
    while len(cache) > CACHE_MAX_ENTRIES:
        del cache[next(iter(cache))]


# ─── /context/query ───────────────────────────────────────────────────────────
class QueryBody(BaseModel):
    projectId: str
    query: str = Field(..., min_length=1)
    k: int = Field(default=DEFAULT_K, ge=1, le=MAX_K)


class ContextItem(BaseModel):
    origin: Literal["local", "hyperspell"]
    source: str
    id: str
    title: str | None
    snippet: str | None
    ref_url: str | None
    ts: str | None
    score: float | None


# (project_id, query, k) → (timestamp, list[ContextItem])
_query_cache: dict[tuple[str, str, int], tuple[float, list[dict[str, Any]]]] = {}


@router.post("/query", response_model=list[ContextItem])
async def context_query(
    body: QueryBody,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
) -> list[ContextItem]:
    project = await asyncio.to_thread(access.require_project, sb, user, body.projectId)

    # k is part of the key: a cached k=6 answer must not be served to a k=24 ask.
    cache_key = (body.projectId, body.query.strip().lower(), body.k)
    now = time.time()
    cached = _cache_get(_query_cache, cache_key, QUERY_CACHE_TTL_S, now)
    if cached is not None:
        return [ContextItem(**row) for row in cached]

    local, live = await asyncio.gather(
        _search_local(sb, body.projectId, body.query, body.k),
        _search_hyperspell(project.get("hyperspell_user_id"), body.query, body.k),
    )
    if local.rows is None and not live:
        raise HTTPException(503, "search is unavailable right now")
    rows = _merge(local.rows or [], live or [], body.k)
    if local.complete and live is not None:  # both searches answered in full
        _cache_put(_query_cache, cache_key, rows, QUERY_CACHE_TTL_S, now)
    return [ContextItem(**row) for row in rows]


@dataclass(frozen=True)
class LocalSearch:
    rows: list[dict[str, Any]] | None  # None: the database couldn't be searched
    complete: bool  # False if the query couldn't be embedded, so only words were matched


async def _search_local(sb: Client, project_id: str, query: str, k: int) -> LocalSearch:
    vector, _ = await asyncio.gather(
        _embed(query),
        # Repair notes that arrived without embeddings while the query is embedded.
        _bounded_backfill(sb, project_id),
    )
    params = {"p_project_id": project_id, "q_emb": vector, "q_text": query, "p_limit": k}
    try:
        result = await asyncio.to_thread(sb.rpc("search_project", params).execute)
    except Exception as e:  # noqa: BLE001
        log.warning("/context/query: search failed: %s", e)
        return LocalSearch(None, complete=False)
    return LocalSearch(result.data or [], complete=vector is not None)


async def _embed(query: str) -> list[float] | None:
    try:
        return await embeddings.embed_one(query)
    except Exception as e:  # noqa: BLE001
        log.warning("/context/query: embedding failed, matching words only: %s", e)
        return None


async def _bounded_backfill(sb: Client, project_id: str) -> None:
    try:
        await asyncio.wait_for(
            meeting_note_embeddings.backfill_missing_meeting_note_embeddings(
                sb, project_id, limit=BACKFILL_LIMIT_PER_QUERY
            ),
            timeout=BACKFILL_BUDGET_S,
        )
    except TimeoutError:
        log.info("/context/query: embedding backfill exceeded %.1fs; skipped", BACKFILL_BUDGET_S)


async def _search_hyperspell(
    hyperspell_user_id: str | None, query: str, k: int
) -> list[hyperspell.SearchHit] | None:
    """Best-effort live search with a hard timeout. Never raises. Returns None
    if it was late or failed, and [] if Hyperspell isn't set up (no key, or
    nothing connected for this project).

    The SDK is synchronous and runs in a worker thread; wait_for stops waiting
    after the timeout but can't cancel the thread itself.
    """
    if not hyperspell_user_id or not get_settings().hyperspell_key:
        return []
    try:
        return await asyncio.wait_for(
            # Half as many: what Hyperspell has is mostly synced into our own
            # search already, so its part is what changed since the last sync,
            # and a smaller answer comes back sooner.
            hyperspell.live_search(
                hyperspell_user_id=hyperspell_user_id, query=query, max_results=max(1, k // 2)
            ),
            timeout=HYPERSPELL_TIMEOUT_S,
        )
    except TimeoutError:
        log.info("/context/query: hyperspell timeout (%.2fs)", HYPERSPELL_TIMEOUT_S)
    except Exception as e:  # noqa: BLE001
        log.warning("/context/query: hyperspell failed: %s", e)
    return None


def _merge(local: list[dict[str, Any]], live: list[hyperspell.SearchHit], k: int) -> list[dict[str, Any]]:
    """Add Hyperspell's list to the two that search_project already merged, with
    the same rule: a result scores 1/(60 + its place) in each list it is in."""
    ranked: dict[str, tuple[float, dict[str, Any]]] = {}
    for row in local:
        title = row["title"] or (row["note_type"] or "").replace("_", " ").capitalize() or None
        ranked[row["external_id"] or row["id"]] = (
            row["rank_score"],
            {"origin": "local", **{f: row[f] for f in ("source", "id", "snippet", "ref_url", "ts", "score")},
             "title": title},
        )
    for place, hit in enumerate(live, 1):
        points = 1 / (RRF_K + place)
        if hit.resource_id in ranked:  # the same document: keep our matching passage
            score, row = ranked[hit.resource_id]
            ranked[hit.resource_id] = (score + points, row)
        else:
            ranked[hit.resource_id] = (
                points,
                {"origin": "hyperspell", "source": hit.source, "id": hit.resource_id, "title": hit.title,
                 "snippet": hit.snippet, "ref_url": hit.ref_url, "ts": None, "score": None},
            )
    best = sorted(ranked.values(), key=lambda r: -r[0])[:k]
    return [row for _, row in best]


# ─── /context/briefing ────────────────────────────────────────────────────────
# Cache per (project_id, YYYY-MM-DD) — briefing should be stable within a day.
_briefing_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}


@router.get("/briefing")
async def context_briefing(
    projectId: str,
    user: User = Depends(get_current_user),
    sb: Client = Depends(get_supabase),
) -> dict[str, Any]:
    await asyncio.to_thread(access.require_project, sb, user, projectId)

    cache_key = (projectId, datetime.now(UTC).strftime("%Y-%m-%d"))
    now = time.time()
    cached = _cache_get(_briefing_cache, cache_key, BRIEFING_CACHE_TTL_S, now)
    if cached is not None:
        return cached

    try:
        briefing = await asyncio.to_thread(briefing_builder.build_briefing, sb, projectId)
    except Exception as e:  # don't cache an empty briefing for the rest of the day
        log.exception("briefing failed")
        raise HTTPException(503, "the briefing is unavailable right now") from e
    _cache_put(_briefing_cache, cache_key, briefing, BRIEFING_CACHE_TTL_S, now)
    return briefing
