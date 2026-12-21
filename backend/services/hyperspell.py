"""Hyperspell client: connect a source, mirror its documents, search it live.

Written against `hyperspell` 0.40, pinned in requirements.txt: documents arrive
as a tree of blocks (`document`), and earlier versions had a different shape.
tests/test_ingest.py builds the SDK's own types, so an upgrade that changes them
fails there instead of quietly importing nothing.
"""
from __future__ import annotations

import asyncio
import logging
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
    """One document from Hyperspell, ready to save.

    The field names are project_context's column names: ``save_document`` (SQL)
    copies them across by name, so renaming one here needs the column renamed.
    """
    source: DBSource
    external_id: str
    title: str | None
    full_text: str
    author: str | None
    ref_url: str | None
    source_created_at: str | None
    source_updated_at: str | None


# ─── client construction ──────────────────────────────────────────────────────
def user_id_for(project_id: str) -> str:
    """The id Hyperspell knows a project by.

    Hyperspell keeps connected accounts per user id, and the id is ours to
    choose. Cortexa uses one per project, so everyone in a project shares its
    Slack, Drive and Notion connections. Any unique string works; this one is a
    fixed prefix and the project id. It is stored on the project
    (``projects.hyperspell_user_id``) the first time someone connects.
    """
    return f"pri-{project_id}"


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


# ─── mirror: list a source, then fetch each document ──────────────────────────
LIST_PAGE_SIZE = 100  # Hyperspell's maximum
GET_CONCURRENCY = 16
MAX_PAGES = 50


@dataclass
class Listing:
    """What a source holds. ``complete`` means every page was read."""
    resources: list[Any]
    complete: bool


async def list_source(*, hyperspell_user_id: str, db_source: str, max_items: int) -> Listing:
    """Up to ``max_items`` resources of a source, in any indexing state. Raises
    if Hyperspell can't be reached: an error must not look like an empty source."""
    client = get_client(hyperspell_user_id)
    resources: list[Any] = []
    cursor: str | None = None
    for _ in range(MAX_PAGES):
        kwargs: dict[str, Any] = {
            "source": DB_TO_HS_SOURCE[db_source],
            "size": min(LIST_PAGE_SIZE, max_items - len(resources)),
        }
        if cursor:
            kwargs["cursor"] = cursor
        page = await asyncio.to_thread(client.memories.list, **kwargs)
        resources.extend(page.items or [])
        cursor = page.next_cursor
        if not cursor:  # an empty page isn't the end: later ones may have more
            return Listing(resources, complete=True)
        if len(resources) >= max_items:
            break
    return Listing(resources, complete=False)


@dataclass
class Fetched:
    items: list[HyperspellItem]
    empty: set[str]  # ids of documents without any text (an empty page, an image)
    failed: int


async def fetch_documents(
    *, hyperspell_user_id: str, resources: list[Any]
) -> Fetched:
    """The full text of each resource."""
    client = get_client(hyperspell_user_id)
    sem = asyncio.Semaphore(GET_CONCURRENCY)

    async def fetch(res: Any) -> HyperspellItem | None:
        async with sem:
            full = await asyncio.to_thread(client.memories.get, res.resource_id, source=res.source)
        return to_item(full)

    results = await asyncio.gather(*(fetch(r) for r in resources), return_exceptions=True)
    failed = [r for r in results if isinstance(r, Exception)]
    if failed:
        log.warning("memories.get failed for %d documents, e.g. %s", len(failed), failed[0])
    return Fetched(
        items=[r for r in results if isinstance(r, HyperspellItem)],
        empty={res.resource_id for res, r in zip(resources, results, strict=True) if r is None},
        failed=len(failed),
    )


# ─── normalization ────────────────────────────────────────────────────────────
def to_item(res: Any) -> HyperspellItem | None:
    """Our row for a document, or None if it has no text."""
    tree = res.document.model_dump(mode="json")
    full_text = document_text(tree)
    if not full_text:
        return None
    sender = tree.get("sender")
    return HyperspellItem(
        source=HS_TO_DB_SOURCE[res.source],  # type: ignore[arg-type]
        external_id=res.resource_id,
        title=res.title or tree.get("title"),
        full_text=full_text,
        author=sender.get("name") if isinstance(sender, dict) else None,
        ref_url=resource_url(res, tree),
        source_created_at=_iso(res.document_date),
        source_updated_at=_iso(res.last_modified_at),
    )


def resource_url(res: Any, tree: dict[str, Any] | None = None) -> str | None:
    """Best effort: only web pages have a typed URL; connectors may put one in
    the document's free-form metadata."""
    for holder in (tree or {}, res.metadata or {}):
        for key in ("url", "source_url", "permalink"):
            if isinstance(url := holder.get(key), str) and url.startswith(("https://", "http://")):
                return url
    return None


# Words and links inside one sentence. Anything else starts a new paragraph.
_INLINE = {"text", "link", "equation", "footnote", "line_break"}


def document_text(node: dict[str, Any]) -> str:
    """The text of a Hyperspell document tree, paragraphs separated by blank
    lines. A node carries its own ``text``, or ``children``, or both (then the
    children are its parts, or replies to it)."""
    children = [c for key in ("children", "replies") for c in node.get(key) or [] if isinstance(c, dict)]
    blocks: list[str] = []
    sentence = ""
    for child in children:
        if child.get("type") in _INLINE:
            sentence += "\n" if child["type"] == "line_break" else document_text(child)
            continue
        blocks += [sentence, document_text(child)]
        sentence = ""
    between = " | " if node.get("type") == "table_row" else "\n\n"
    inner = between.join(b.strip() for b in [*blocks, sentence] if b.strip())
    own = str(node.get("text") or "")
    sender = node.get("sender")
    if isinstance(sender, dict) and sender.get("name") and (own or inner):
        speaker = f"{sender['name']}: "
        own, inner = (speaker + own, inner) if own else (own, speaker + inner)
    if not children:
        return own  # inline pieces keep their spaces
    if not own.strip() or " ".join(own.split()) in " ".join(inner.split()):
        return inner
    if " ".join(inner.split()) in " ".join(own.split()):
        return own.strip()
    return f"{own.strip()}\n\n{inner}"


def _iso(value: Any) -> str | None:
    return value.isoformat() if hasattr(value, "isoformat") else value


# ─── live search ──────────────────────────────────────────────────────────────
@dataclass
class SearchHit:
    source: str  # our name for it, e.g. "drive"
    resource_id: str
    title: str | None
    snippet: str | None
    ref_url: str | None


async def live_search(*, hyperspell_user_id: str, query: str, max_results: int) -> list[SearchHit]:
    """Hyperspell's own ranking, best first."""
    client = get_client(hyperspell_user_id)
    res = await asyncio.to_thread(client.memories.search, query=query, max_results=max_results)
    for error in res.errors or []:
        log.info("hyperspell search: %s", error)
    return [
        SearchHit(
            source=HS_TO_DB_SOURCE.get(d.source, d.source),
            resource_id=d.resource_id,
            title=d.title,
            snippet=d.summary or document_text(d.document.model_dump(mode="json"))[:1200] or d.title,
            ref_url=resource_url(d),
        )
        for d in res.documents or []
    ]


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
