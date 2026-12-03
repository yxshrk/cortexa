"""Public voice-agent endpoints.

  GET  /context/briefing?projectId=X
  POST /context/query    { projectId, query, k? }

Both are PUBLIC (no demo token) because the <VoiceAgent /> runs in the
browser mid-meeting and can't safely hold a server secret. They are read-only
apart from the meeting_note embedding backfill, a service-role repair step that
doesn't change the response contract.

Latency budget for /context/query (it runs while people are talking):
  * local pgvector search (search_context RPC) always answers;
  * Hyperspell live search runs concurrently and gets HYPERSPELL_TIMEOUT_S;
    if it's late or errors we answer with local results only;
  * results are cached for QUERY_CACHE_TTL_S because meetings circle a topic.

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
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from supabase import Client

from dependencies import get_supabase
from services import (
    briefing_builder,
    embeddings,
    hyperspell,
    meeting_note_embeddings,
    supabase_writer,
)

router = APIRouter(prefix="/context", tags=["context"])
log = logging.getLogger(__name__)

HYPERSPELL_TIMEOUT_S = 0.5
QUERY_CACHE_TTL_S = 60.0
BRIEFING_CACHE_TTL_S = 60 * 60 * 6  # 6h — briefing is intentionally cheap
CACHE_MAX_ENTRIES = 512  # per cache, per process
DEFAULT_K = 6
MAX_K = 24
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
    body: QueryBody, sb: Client = Depends(get_supabase)
) -> list[ContextItem]:
    project = await asyncio.to_thread(supabase_writer.get_project, sb, body.projectId)
    if not project:
        raise HTTPException(404, f"project {body.projectId} not found")

    # k is part of the key: a cached k=6 answer must not be served to a k=24 ask.
    cache_key = (body.projectId, body.query.strip().lower(), body.k)
    now = time.time()
    cached = _cache_get(_query_cache, cache_key, QUERY_CACHE_TTL_S, now)
    if cached is not None:
        return [ContextItem(**row) for row in cached]

    local_rows, hs_rows = await asyncio.gather(
        _search_local(sb, body.projectId, body.query, body.k),
        _search_hyperspell(project.get("hyperspell_user_id"), body.query, body.k),
    )

    enriched_local = await asyncio.to_thread(_enrich_meeting_rows, sb, local_rows)
    reranked = _hybrid_rerank(enriched_local + hs_rows, body.query)
    public_rows = [_public_context_row(row) for row in _dedupe_and_sort(reranked, body.k)]
    _cache_put(_query_cache, cache_key, public_rows, QUERY_CACHE_TTL_S, now)
    return [ContextItem(**row) for row in public_rows]


async def _search_local(
    sb: Client, project_id: str, query: str, k: int
) -> list[dict[str, Any]]:
    """pgvector search over meeting_notes + project_context. Never raises."""
    try:
        # Repair notes that arrived without embeddings so they're searchable,
        # while the query itself is being embedded.
        q_vec, _ = await asyncio.gather(
            embeddings.embed_one(query),
            _bounded_backfill(sb, project_id),
        )
        rows = await asyncio.to_thread(_local_search, sb, project_id, q_vec, k)
    except Exception as e:  # noqa: BLE001
        log.warning("/context/query: local search failed: %s", e)
        return []
    return [
        {
            "origin": "local",
            "source": _normalize_source(str(row.get("source") or "")),
            "id": str(row.get("id") or ""),
            "title": row.get("title"),
            "snippet": row.get("snippet"),
            "ref_url": row.get("ref_url"),
            "ts": _iso(row.get("ts")),
            "score": _normalize_score(row.get("score")),
            "_raw_score": _normalize_score(row.get("score")),
        }
        for row in rows
    ]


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
) -> list[dict[str, Any]]:
    """Best-effort live Hyperspell search with a hard timeout. Never raises.

    The SDK is synchronous and runs in a worker thread; wait_for stops waiting
    after the timeout but can't cancel the thread itself.
    """
    if not hyperspell_user_id:
        return []
    try:
        res = await asyncio.wait_for(
            hyperspell.search_with_answer(
                hyperspell_user_id=hyperspell_user_id,
                query=query,
                hs_sources=None,
                answer=False,
                max_results=max(1, k // 2),
            ),
            timeout=HYPERSPELL_TIMEOUT_S,
        )
    except TimeoutError:
        log.info("/context/query: hyperspell timeout (%.2fs)", HYPERSPELL_TIMEOUT_S)
        return []
    except Exception as e:  # noqa: BLE001
        log.warning("/context/query: hyperspell failed: %s", e)
        return []
    rows = []
    for h in res.hits:
        score = _normalize_score(h.score)
        rows.append(
            {
                "origin": "hyperspell",
                "source": _normalize_source(h.source or ""),
                "id": h.resource_id or "",
                "title": h.title,
                "snippet": h.title,
                "ref_url": h.ref_url,
                "ts": None,
                "score": score,
                "_raw_score": score,
            }
        )
    return rows


def _local_search(
    sb: Client, project_id: str, q_vec: list[float], k: int
) -> list[dict[str, Any]]:
    r = sb.rpc(
        "search_context",
        {"p_project_id": project_id, "q_emb": q_vec, "p_limit": k},
    ).execute()
    return r.data or []


def _dedupe_and_sort(rows: list[dict[str, Any]], k: int) -> list[dict[str, Any]]:
    """Dedupe by ref_url (when set) else by id; sort by rank score."""
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    # First sort so the highest-ranked duplicate wins.
    rows = sorted(
        rows,
        key=lambda r: (
            r.get("_rank_score") is None and r.get("score") is None,
            -((r.get("_rank_score") if r.get("_rank_score") is not None else r.get("score")) or 0.0),
        ),
    )
    for row in rows:
        key = row.get("ref_url") or f"{row.get('origin')}:{row.get('id')}"
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
        if len(out) >= k:
            break
    return out


def _normalize_source(source: str) -> str:
    source = (source or "").strip().lower()
    return {
        "google_drive": "drive",
        "google_mail": "gmail",
    }.get(source, source)


def _normalize_score(score: Any) -> float | None:
    if score is None:
        return None
    try:
        v = float(score)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(1.0, v))


def _hybrid_rerank(rows: list[dict[str, Any]], query: str) -> list[dict[str, Any]]:
    """Blend semantic score + lexical overlap + recency + source/type priors."""
    terms = [t for t in query.lower().split() if len(t) >= 2]
    for row in rows:
        haystack = f"{row.get('title') or ''} {row.get('snippet') or ''}".lower()
        semantic = row.get("_raw_score")
        if semantic is None:
            semantic = row.get("score") or 0.0
        lexical_hits = sum(1 for t in terms if t in haystack) if terms else 0
        lexical = (lexical_hits / max(1, len(terms))) if terms else 0.0
        recency = _recency_signal(row.get("ts"))
        source_prior = _source_prior(row.get("source") or "", row.get("origin") or "")
        meeting_type_bonus = _meeting_type_prior(row.get("_meeting_type"))
        final = (
            (0.65 * semantic)
            + (0.22 * lexical)
            + (0.08 * recency)
            + source_prior
            + meeting_type_bonus
        )
        # Preserve public `score` as raw semantic similarity for compatibility;
        # use blended score only for ranking.
        row["_rank_score"] = _normalize_score(final)
    rows.sort(
        key=lambda r: (
            r.get("_rank_score") is None and r.get("score") is None,
            -((r.get("_rank_score") if r.get("_rank_score") is not None else r.get("score")) or 0.0),
        ),
    )
    return rows


def _public_context_row(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if not k.startswith("_")}


def _enrich_meeting_rows(sb: Client, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    meeting_ids = [r.get("id") for r in rows if r.get("source") == "meeting" and r.get("id")]
    if not meeting_ids:
        return rows
    # PostgREST encodes .in_(...) into a URL query param (`id=in.(uuid,uuid,…)`)
    # which has an implicit length cap (~2KB across most Supabase proxies). 36-char
    # UUIDs at ~40B encoded each blow past that around ~50 ids. Chunk to be safe.
    type_by_id: dict[str, Any] = {}
    BATCH = 50
    try:
        for i in range(0, len(meeting_ids), BATCH):
            batch = meeting_ids[i : i + BATCH]
            r = (
                sb.table("meeting_notes")
                .select("id,type")
                .in_("id", batch)
                .execute()
            )
            for x in r.data or []:
                type_by_id[str(x.get("id"))] = x.get("type")
    except Exception as e:  # noqa: BLE001
        log.warning("/context/query: meeting enrichment failed: %s", e)
        return rows

    for row in rows:
        if row.get("source") != "meeting":
            continue
        meeting_type = type_by_id.get(str(row.get("id")))
        if not meeting_type:
            continue
        row["_meeting_type"] = meeting_type
        if meeting_type == "decision":
            row["title"] = row.get("title") or "Decision"
        elif meeting_type == "blocker":
            row["title"] = row.get("title") or "Blocker"
    return rows


def _source_prior(source: str, origin: str) -> float:
    if source == "meeting":
        return 0.04
    if source in {"drive", "notion"}:
        return 0.02
    if source == "slack":
        return 0.015
    if origin == "hyperspell":
        return 0.0
    return 0.01


def _meeting_type_prior(meeting_type: Any) -> float:
    if meeting_type == "decision":
        return 0.06
    if meeting_type == "blocker":
        return 0.05
    if meeting_type == "action_item":
        return 0.03
    return 0.0


def _recency_signal(ts: Any) -> float:
    if not ts:
        return 0.0
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    age_h = max(0.0, (datetime.now(UTC) - dt).total_seconds() / 3600.0)
    if age_h <= 24:
        return 1.0
    if age_h <= 72:
        return 0.7
    if age_h <= 24 * 7:
        return 0.4
    return 0.15


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


# ─── /context/briefing ────────────────────────────────────────────────────────
# Cache per (project_id, YYYY-MM-DD) — briefing should be stable within a day.
_briefing_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}


@router.get("/briefing")
async def context_briefing(
    projectId: str, sb: Client = Depends(get_supabase)
) -> dict[str, Any]:
    project = await asyncio.to_thread(supabase_writer.get_project, sb, projectId)
    if not project:
        raise HTTPException(404, f"project {projectId} not found")

    cache_key = (projectId, datetime.now(UTC).strftime("%Y-%m-%d"))
    now = time.time()
    cached = _cache_get(_briefing_cache, cache_key, BRIEFING_CACHE_TTL_S, now)
    if cached is not None:
        return cached

    briefing = await asyncio.to_thread(briefing_builder.build_briefing, sb, projectId)
    _cache_put(_briefing_cache, cache_key, briefing, BRIEFING_CACHE_TTL_S, now)
    return briefing
