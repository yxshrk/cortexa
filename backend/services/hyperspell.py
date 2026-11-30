"""Hyperspell wrapper.

Locked against `hyperspell` SDK 0.37.x. The SDK surface we use:

  client = Hyperspell(api_key=..., user_id=...)
  client.integrations.connect(integration_id, redirect_url=...)  -> {url, expires_at}
  client.integrations.list()                                      -> {integrations: [...]}
  client.integrations.web_crawler.index(url=..., limit=, ...)     -> WebCrawlerIndexResponse
  client.connections.list()                                       -> {connections: [{provider, ...}]}
  client.connections.revoke(connection_id)                        -> {...}
  client.memories.search(query=..., sources=[...], max_results=K, answer=bool) -> QueryResult
  client.memories.get(resource_id, source=...)                    -> Memory{type, data, memories, ...}
  client.memories.add(text=..., title=..., metadata=...)          -> MemoryStatus
  client.memories.upload(file=..., metadata=str)                  -> MemoryStatus
  client.memories.status()                                        -> MemoryStatusResponse
  client.sessions.add(history=..., extract=[...])                 -> MemoryStatus

Source-name normalization (Hyperspell ↔ our DB enum):
  - Hyperspell:  slack | google_drive | notion | google_mail | github | vault | web_crawler
  - Our DB enum: slack | drive        | notion | gmail       | (github → code_refs only)
"""
from __future__ import annotations

import asyncio
import json as _json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from settings import get_settings

log = logging.getLogger(__name__)


# ─── source-name mapping ──────────────────────────────────────────────────────
# Live-tested 2026-05-09: Hyperspell exposes 4 providers via integrations.list():
#   slack, notion, google_drive, github
# Gmail is NOT a Hyperspell provider (despite our DB enum having it).
# Keeping `gmail` in the DB enum for forward-compat, but no Hyperspell mapping.
HS_TO_DB_SOURCE: dict[str, str] = {
    "slack": "slack",
    "google_drive": "drive",
    "notion": "notion",
}
DB_TO_HS_SOURCE: dict[str, str] = {
    "slack": "slack",
    "drive": "google_drive",
    "notion": "notion",
    "github": "github",
    # NB: 'gmail' deliberately not mapped — Hyperspell doesn't support it yet.
    # /connect/start raises a 400 with a clear message; frontend surfaces it.
}

DBSource = Literal["slack", "drive", "notion", "gmail"]
HYPERSPELL_SUPPORTED_DB_SOURCES: frozenset[str] = frozenset(DB_TO_HS_SOURCE.keys())


@dataclass
class HyperspellItem:
    """Normalized item we ingest into project_context."""
    source: DBSource
    external_id: str | None
    title: str | None
    snippet: str | None
    full_text: str
    author: str | None
    ref_url: str | None
    source_created_at: str | None
    source_updated_at: str | None


# ─── client construction ──────────────────────────────────────────────────────
def get_client(hyperspell_user_id: str):
    s = get_settings()
    if not s.hyperspell_key:
        raise RuntimeError("HYPERSPELL_KEY not set.")
    from hyperspell import Hyperspell  # imported lazily so unit tests can run without the SDK
    return Hyperspell(api_key=s.hyperspell_key, user_id=hyperspell_user_id)


# ─── integrations directory (provider name → integration UUID) ───────────────
# Hyperspell's integrations.connect() takes the integration UUID, not the
# provider string. Live-tested 2026-05-09:
#   integrations.connect("slack", ...)        → 500 Internal Server Error
#   integrations.connect("019e0e9d-...", ...) → ✅ returns the OAuth URL
# So we resolve provider → UUID once per process and cache.
_provider_uuid_cache: dict[str, str] = {}
_provider_uuid_cache_loaded_for: str | None = None


def _resolve_integration_uuid(client, provider: str) -> str:
    """Look up the Hyperspell integration UUID for a provider name (e.g. 'slack')."""
    global _provider_uuid_cache_loaded_for
    if provider in _provider_uuid_cache:
        return _provider_uuid_cache[provider]

    # Cache for THIS client's user_id; if user_id changes, re-load (integration
    # IDs are global but our get_client() builds per-user clients).
    if _provider_uuid_cache_loaded_for != client.user_id:
        _provider_uuid_cache.clear()
        for integ in (client.integrations.list().integrations or []):
            _provider_uuid_cache[integ.provider] = integ.id
        _provider_uuid_cache_loaded_for = client.user_id

    if provider not in _provider_uuid_cache:
        raise RuntimeError(
            f"Hyperspell has no integration for provider {provider!r}. "
            f"Available: {sorted(_provider_uuid_cache.keys())}"
        )
    return _provider_uuid_cache[provider]


# ─── connect URL ──────────────────────────────────────────────────────────────
def connect_url(
    hyperspell_user_id: str,
    db_source: str,
    *,
    redirect_url: str | None = None,
) -> str:
    """Mint a Hyperspell-hosted OAuth URL for `(user, source)`.

    Translates our DB source enum → Hyperspell provider → integration UUID,
    then calls `client.integrations.connect(uuid, redirect_url=...)` which
    returns `{url, expires_at}`. We hand the URL back; the frontend opens it.
    """
    if db_source not in DB_TO_HS_SOURCE:
        raise ValueError(
            f"{db_source!r} is not a Hyperspell-supported source. "
            f"Supported: {sorted(DB_TO_HS_SOURCE.keys())}"
        )
    provider = DB_TO_HS_SOURCE[db_source]
    client = get_client(hyperspell_user_id)
    integration_uuid = _resolve_integration_uuid(client, provider)

    kwargs: dict[str, Any] = {}
    if redirect_url:
        kwargs["redirect_url"] = redirect_url
    resp = client.integrations.connect(integration_uuid, **kwargs)
    return resp.url


# ─── connection status ────────────────────────────────────────────────────────
def list_connections(hyperspell_user_id: str) -> dict[str, str]:
    """Per-source connection status: {db_source: 'connected'|'not_connected'}.

    Presence in Hyperspell's `connections.list()` ⇒ connected; revoked ones drop
    out of the list. We don't fail the request if Hyperspell errors — caller
    layers a heuristic on top.
    """
    try:
        client = get_client(hyperspell_user_id)
        resp = client.connections.list()
    except Exception as e:  # noqa: BLE001
        log.warning("hyperspell.connections.list failed: %s", e)
        return {}

    connected_db: set[str] = set()
    for conn in (resp.connections or []):
        db_src = HS_TO_DB_SOURCE.get(conn.provider)
        if db_src:
            connected_db.add(db_src)

    out: dict[str, str] = {}
    for db_src in HS_TO_DB_SOURCE.values():
        out[db_src] = "connected" if db_src in connected_db else "not_connected"
    return out


# ─── search + fetch full text ─────────────────────────────────────────────────
async def search(
    *,
    hyperspell_user_id: str,
    query: str,
    db_sources: Iterable[str] | None = None,
    k: int = 20,
) -> list[HyperspellItem]:
    """Search across the requested sources, then fetch full text per hit.

    `memories.search` returns metadata only (title + ID). We fan out
    `memories.get` calls in parallel to populate `full_text`.
    """
    hs_sources: list[str] = []
    for db_src in (db_sources or []):
        hs = DB_TO_HS_SOURCE.get(db_src)
        if hs and hs in HS_TO_DB_SOURCE:  # exclude 'github' (handled by code_refs)
            hs_sources.append(hs)

    client = get_client(hyperspell_user_id)

    def _do_search() -> Any:
        kwargs: dict[str, Any] = {"query": query, "max_results": k}
        if hs_sources:
            kwargs["sources"] = hs_sources
        return client.memories.search(**kwargs)

    raw = await asyncio.to_thread(_do_search)
    # `raw` is the QueryResult; surface non-fatal per-source errors so demo
    # operators can see "NoResultsForSource" issues in logs.
    _log_search_errors(raw, where="search")
    docs = list(raw.documents or [])
    if not docs:
        return []

    # Fan out body fetches in parallel — `memories.get` is sync, so use a
    # thread pool. 20 concurrent fetches is fine for a demo.
    async def _fetch(doc: Any) -> HyperspellItem | None:
        try:
            mem = await asyncio.to_thread(
                client.memories.get,
                doc.resource_id,
                source=doc.source,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("memories.get failed for %s: %s", doc.resource_id, e)
            return None
        return _normalize(doc, mem)

    items = await asyncio.gather(*[_fetch(d) for d in docs])
    return [it for it in items if it is not None and it.full_text]


# ─── durable mirror (list + get per source) ───────────────────────────────────
# Default page size for memories.list. Hyperspell caps at 100 per page.
LIST_PAGE_SIZE = 100
# Cap concurrent memories.get fan-out so we don't slam the API on large pages.
GET_CONCURRENCY = 16


async def list_and_fetch(
    *,
    hyperspell_user_id: str,
    db_source: str,
    max_items: int = LIST_PAGE_SIZE,
    only_completed: bool = True,
) -> list[HyperspellItem]:
    """Mirror path: page memories.list(source=...), then memories.get per item.

    Unlike ``search()`` (which is ranked and biased by query), this enumerates
    all completed resources for a source up to ``max_items``. Use it as the
    durable mirror into ``project_context``; pair with ``search()`` if you also
    want a query-ranked supplement.

    Returns up to ``max_items`` HyperspellItem records (skipping ones where the
    body fetch fails or returns no text).
    """
    hs_source = DB_TO_HS_SOURCE.get(db_source)
    if not hs_source or hs_source not in HS_TO_DB_SOURCE:
        # 'github' is intentionally excluded (code_refs path), gmail not supported.
        return []

    client = get_client(hyperspell_user_id)

    # 1) Page the resource list. We stop once we hit max_items or run out of pages.
    resources: list[Any] = []
    cursor: str | None = None
    while len(resources) < max_items:
        remaining = max_items - len(resources)
        page_size = min(LIST_PAGE_SIZE, remaining)

        def _do_list(_cursor: str | None = cursor, _page_size: int = page_size) -> Any:
            kwargs: dict[str, Any] = {"source": hs_source, "size": _page_size}
            if only_completed:
                kwargs["status"] = "completed"
            if _cursor:
                kwargs["cursor"] = _cursor
            return client.memories.list(**kwargs)

        try:
            page = await asyncio.to_thread(_do_list)
        except Exception as e:  # noqa: BLE001
            log.warning("memories.list(%s) failed: %s", hs_source, e)
            break

        items = list(getattr(page, "items", []) or [])
        if not items:
            break
        resources.extend(items)
        cursor = getattr(page, "next_cursor", None)
        if not cursor:
            break

    if not resources:
        return []

    # 2) Fan out body fetches with a concurrency cap.
    sem = asyncio.Semaphore(GET_CONCURRENCY)

    async def _fetch(res: Any) -> HyperspellItem | None:
        async with sem:
            try:
                mem = await asyncio.to_thread(
                    client.memories.get,
                    res.resource_id,
                    source=res.source,
                )
            except Exception as e:  # noqa: BLE001
                log.warning("memories.get failed for %s/%s: %s", res.source, res.resource_id, e)
                return None
        return _normalize(res, mem)

    fetched = await asyncio.gather(*[_fetch(r) for r in resources])
    return [it for it in fetched if it is not None and it.full_text]


# ─── normalization ────────────────────────────────────────────────────────────
def _normalize(doc: Any, mem: Any) -> HyperspellItem | None:
    """Combine a search Resource (`doc`) with a fetched Memory (`mem`)."""
    db_source = HS_TO_DB_SOURCE.get(getattr(doc, "source", "") or "")
    if not db_source:
        return None

    full_text = _extract_text(mem)
    if not full_text:
        return None

    title = getattr(mem, "title", None) or getattr(doc, "title", None)
    md = getattr(mem, "metadata", None) or getattr(doc, "metadata", None)
    ref_url = getattr(md, "url", None) if md else None
    created = getattr(md, "created_at", None) if md else None
    updated = getattr(md, "last_modified", None) if md else None

    snippet = full_text[:500]
    return HyperspellItem(
        source=db_source,  # type: ignore[arg-type]
        external_id=getattr(doc, "resource_id", None),
        title=title,
        snippet=snippet,
        full_text=full_text,
        author=None,  # Hyperspell doesn't surface a uniform author field on Memory
        ref_url=ref_url,
        source_created_at=created.isoformat() if hasattr(created, "isoformat") else created,
        source_updated_at=updated.isoformat() if hasattr(updated, "isoformat") else updated,
    )


def _extract_text(mem: Any) -> str:
    """Pull a textual representation out of a Memory.

    `Memory.memories: List[str]` is the chunked text view; `Memory.data` is the
    structured payload (varies by source — message lists, file content, etc.).
    Concatenate `memories` first; fall back to `data` stringified.
    """
    parts: list[str] = []
    memories = getattr(mem, "memories", None) or []
    for m in memories:
        if isinstance(m, str) and m.strip():
            parts.append(m.strip())
    if parts:
        return "\n\n".join(parts)

    data = getattr(mem, "data", None) or []
    for d in data:
        if isinstance(d, str) and d.strip():
            parts.append(d.strip())
        elif isinstance(d, dict):
            # Best-effort: pull common text fields out of dict-shaped data.
            for key in ("text", "content", "body", "message", "value"):
                v = d.get(key)
                if isinstance(v, str) and v.strip():
                    parts.append(v.strip())
                    break
    return "\n\n".join(parts)


def build_snippet(text: str, *, max_chars: int = 500) -> str:
    """Build a cleaner UI snippet from noisy multi-line text."""
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if not cleaned:
        return ""
    if len(cleaned) <= max_chars:
        return cleaned
    cutoff = cleaned.rfind(" ", 0, max_chars)
    if cutoff < max_chars // 2:
        cutoff = max_chars
    return cleaned[:cutoff].rstrip() + "..."


def build_embedding_text(text: str, *, max_chars: int = 8000) -> str:
    """Create a chunk-aware embedding input for long documents.

    Strategy:
      1) Split into paragraph-like chunks.
      2) Split very large chunks into smaller windows.
      3) Select chunks in a diversity pattern (head/middle/tail round-robin)
         until `max_chars` is reached.
    """
    chunks = _chunk_document(text)
    if not chunks:
        return ""

    total_chars = sum(len(c) for c in chunks)
    if total_chars <= max_chars:
        return "\n\n---\n\n".join(chunks)

    selected: list[str] = []
    selected_chars = 0

    left = 0
    right = len(chunks) - 1
    mid = len(chunks) // 2
    used: set[int] = set()
    order = ("left", "mid", "right")
    turn = 0

    while selected_chars < max_chars and len(used) < len(chunks):
        pick: int | None = None
        mode = order[turn % len(order)]
        turn += 1

        if mode == "left":
            while left <= right and left in used:
                left += 1
            if left <= right:
                pick = left
        elif mode == "right":
            while right >= left and right in used:
                right -= 1
            if right >= left:
                pick = right
        else:
            radius = 0
            while radius <= len(chunks):
                cands = [mid - radius, mid + radius]
                found = next(
                    (
                        i for i in cands
                        if 0 <= i < len(chunks) and i not in used
                    ),
                    None,
                )
                if found is not None:
                    pick = found
                    break
                radius += 1

        if pick is None or pick in used:
            continue

        candidate = chunks[pick]
        join_overhead = 8 if selected else 0
        if selected_chars + len(candidate) + join_overhead > max_chars:
            remaining = max_chars - selected_chars - join_overhead
            if remaining >= 120:
                selected.append(candidate[:remaining].rstrip())
                selected_chars = max_chars
            used.add(pick)
            break

        selected.append(candidate)
        selected_chars += len(candidate) + join_overhead
        used.add(pick)

    return "\n\n---\n\n".join(s for s in selected if s)


def chunking_stats(text: str, embedding_text: str) -> dict[str, int | bool]:
    chunks = _chunk_document(text)
    selected = [c for c in embedding_text.split("\n\n---\n\n") if c.strip()] if embedding_text else []
    return {
        "chunk_count_total": len(chunks),
        "chunk_count_selected": len(selected),
        "full_chars": len((text or "").strip()),
        "embedding_chars": len((embedding_text or "").strip()),
        "truncated_for_embedding": len((text or "").strip()) > len((embedding_text or "").strip()),
    }


def _chunk_document(text: str, *, target_chunk_chars: int = 1200) -> list[str]:
    cleaned = (text or "").strip()
    if not cleaned:
        return []

    blocks = [b.strip() for b in re.split(r"\n\s*\n+", cleaned) if b.strip()]
    if not blocks:
        blocks = [cleaned]

    out: list[str] = []
    for block in blocks:
        if len(block) <= target_chunk_chars:
            out.append(block)
            continue
        i = 0
        while i < len(block):
            window = block[i:i + target_chunk_chars]
            if i + target_chunk_chars < len(block):
                cut = window.rfind(" ")
                if cut > target_chunk_chars * 0.6:
                    window = window[:cut]
            out.append(window.strip())
            i += max(1, len(window))
    return [x for x in out if x]


# ─── search-with-answer (richer return for /search) ───────────────────────────
@dataclass
class SearchHit:
    source: str            # raw Hyperspell source name (e.g. "google_drive", "vault")
    resource_id: str
    title: str | None
    score: float | None
    ref_url: str | None


@dataclass
class SearchResult:
    answer: str | None
    query_id: str | None
    hits: list[SearchHit]


async def search_with_answer(
    *,
    hyperspell_user_id: str,
    query: str,
    hs_sources: list[str] | None = None,
    answer: bool = False,
    max_results: int = 10,
) -> SearchResult:
    """Thin wrapper over `memories.search` that preserves answer + score + URL.

    Unlike `search()` above, this does NOT fan out `memories.get` per hit. It's
    for the live `/search` endpoint where we want ranking + (optionally) an
    LLM-synthesized answer, not full chunk text.
    """
    client = get_client(hyperspell_user_id)

    def _do() -> Any:
        kwargs: dict[str, Any] = {"query": query, "max_results": max_results}
        if hs_sources:
            kwargs["sources"] = hs_sources
        if answer:
            kwargs["answer"] = True
        return client.memories.search(**kwargs)

    res = await asyncio.to_thread(_do)
    _log_search_errors(res, where="search_with_answer")
    hits: list[SearchHit] = []
    for d in (res.documents or []):
        md = getattr(d, "metadata", None)
        hits.append(
            SearchHit(
                source=getattr(d, "source", "") or "",
                resource_id=getattr(d, "resource_id", "") or "",
                title=getattr(d, "title", None),
                score=getattr(d, "score", None),
                ref_url=getattr(md, "url", None) if md else None,
            )
        )
    return SearchResult(
        answer=getattr(res, "answer", None),
        query_id=getattr(res, "query_id", None),
        hits=hits,
    )


# ─── memories.add / upload / status ───────────────────────────────────────────
async def memory_add(
    *,
    hyperspell_user_id: str,
    text: str,
    title: str | None = None,
    collection: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Push arbitrary text into Hyperspell vault. Returns {resource_id, source, status}."""
    client = get_client(hyperspell_user_id)

    def _do() -> Any:
        kwargs: dict[str, Any] = {"text": text}
        if title:
            kwargs["title"] = title
        if collection:
            kwargs["collection"] = collection
        if metadata:
            kwargs["metadata"] = metadata
        return client.memories.add(**kwargs)

    status = await asyncio.to_thread(_do)
    return _serialize_status(status)


async def memory_upload(
    *,
    hyperspell_user_id: str,
    filename: str,
    content: bytes,
    content_type: str | None = None,
    collection: str | None = None,
    metadata: str | None = None,
) -> dict[str, Any]:
    """Upload a file to Hyperspell. `metadata` must be a JSON-encoded string per SDK."""
    client = get_client(hyperspell_user_id)
    file_tuple = (filename, content, content_type or "application/octet-stream")

    def _do() -> Any:
        kwargs: dict[str, Any] = {"file": file_tuple}
        if collection:
            kwargs["collection"] = collection
        if metadata:
            kwargs["metadata"] = metadata
        return client.memories.upload(**kwargs)

    status = await asyncio.to_thread(_do)
    return _serialize_status(status)


async def memory_status(hyperspell_user_id: str) -> dict[str, Any]:
    """Per-provider indexing progress."""
    client = get_client(hyperspell_user_id)
    res = await asyncio.to_thread(client.memories.status)
    return res.model_dump() if hasattr(res, "model_dump") else dict(res)


# ─── web crawler ──────────────────────────────────────────────────────────────
async def web_crawl(
    *,
    hyperspell_user_id: str,
    url: str,
    limit: int | None = None,
    max_depth: int | None = None,
) -> dict[str, Any]:
    """Kick off a recursive crawl of `url`. Pages become searchable under source=web_crawler."""
    client = get_client(hyperspell_user_id)

    def _do() -> Any:
        kwargs: dict[str, Any] = {"url": url}
        if limit is not None:
            kwargs["limit"] = limit
        if max_depth is not None:
            kwargs["max_depth"] = max_depth
        return client.integrations.web_crawler.index(**kwargs)

    res = await asyncio.to_thread(_do)
    return res.model_dump() if hasattr(res, "model_dump") else dict(res)


# ─── sessions (agent traces / meeting transcripts) ────────────────────────────


async def session_add(
    *,
    hyperspell_user_id: str,
    history: str | list[dict[str, Any]],
    format: str = "vercel",
    title: str | None = None,
    extract: list[str] | None = None,
    session_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Push a conversation transcript to Hyperspell.

    `history` is a JSON-encoded transcript. We accept either:
      - a list of message dicts (we JSON-encode for you), or
      - a JSON-encoded string you've already prepared.

    `format` is one of {'vercel', 'hyperdoc', 'openclaw'}. Live-tested 2026-05-09:
    'vercel' accepts `[{"role": "user|assistant", "content": "..."}, ...]` shape;
    'openclaw' returned 500; 'hyperdoc' has its own discriminated-union shape.
    Default is 'vercel' since it's the simplest and only one we've verified.

    `extract` ∈ subset of {'procedure', 'memory', 'mood'}.
    """
    client = get_client(hyperspell_user_id)

    if isinstance(history, list):
        history_str = _json.dumps(history)
    else:
        # Validate it's parseable JSON so the SDK doesn't 422 with an opaque error.
        try:
            _json.loads(history)
        except _json.JSONDecodeError as e:
            raise ValueError(f"session history must be JSON; got: {e}") from e
        history_str = history

    def _do() -> Any:
        kwargs: dict[str, Any] = {"history": history_str, "format": format}
        if title:
            kwargs["title"] = title
        if extract:
            kwargs["extract"] = extract
        if session_id:
            kwargs["session_id"] = session_id
        if metadata:
            kwargs["metadata"] = metadata
        return client.sessions.add(**kwargs)

    status = await asyncio.to_thread(_do)
    return _serialize_status(status)


# ─── integrations + connections (admin) ───────────────────────────────────────
async def list_integrations(hyperspell_user_id: str) -> dict[str, Any]:
    """All integrations Hyperspell exposes for this user (connected and not)."""
    client = get_client(hyperspell_user_id)
    res = await asyncio.to_thread(client.integrations.list)
    return res.model_dump() if hasattr(res, "model_dump") else dict(res)


async def revoke_connection(*, hyperspell_user_id: str, connection_id: str) -> dict[str, Any]:
    """Revoke a connection by its Hyperspell ID. Deletes credentials + indexed data."""
    client = get_client(hyperspell_user_id)
    res = await asyncio.to_thread(client.connections.revoke, connection_id)
    return res.model_dump() if hasattr(res, "model_dump") else dict(res)


async def find_connection_id_for_provider(
    *, hyperspell_user_id: str, hs_provider: str
) -> str | None:
    """Look up the connection_id for a provider so callers can revoke by source name."""
    client = get_client(hyperspell_user_id)
    res = await asyncio.to_thread(client.connections.list)
    for conn in (res.connections or []):
        if conn.provider == hs_provider:
            return conn.id
    return None


# ─── helpers ──────────────────────────────────────────────────────────────────
def _serialize_status(status: Any) -> dict[str, Any]:
    """MemoryStatus → JSON-safe dict."""
    if hasattr(status, "model_dump"):
        return status.model_dump(mode="json")
    return dict(status)


def _log_search_errors(result: Any, *, where: str) -> None:
    """`QueryResult.errors` carries per-source issues like `NoResultsForSource`
    or missing-credentials messages. Surface them so they're greppable during demo setup."""
    errors = getattr(result, "errors", None)
    if not errors:
        return
    for err in errors:
        if isinstance(err, dict):
            log.warning("hyperspell.%s: %s — %s", where, err.get("error"), err.get("message"))
        else:
            log.warning("hyperspell.%s error: %s", where, err)
