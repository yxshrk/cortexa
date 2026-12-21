"""/ingest/hyperspell: the real SDK against a fake Hyperspell server."""
from __future__ import annotations

import asyncio

import httpx
import pytest
from hyperspell import Hyperspell

from routers import ingest
from services import chunks, embeddings, hyperspell


def paragraph(*parts):
    return {"type": "paragraph", "children": [{"type": "text", "text": p} for p in parts]}


def doc(rid, *paragraphs, title="Doc", **fields):
    return {"resource_id": rid, "source": "slack", "type": "document", "title": title, "status": "completed",
            "document": {"type": "document", "children": [paragraph(p) for p in paragraphs]}, **fields}


class Server:
    """Slack has ``docs``; the other sources are empty."""

    def __init__(self, docs):
        self.docs = docs
        self.down: set[str] = set()  # sources, or ids of documents, that fail
        self.page = 100
        self.empty_at: int | None = None  # a cursor whose page is empty, though more follow
        self.embedded: list[str] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        parts, q = request.url.path.strip("/").split("/"), request.url.params
        if parts[:2] == ["memories", "list"]:
            if q["source"] in self.down:
                return httpx.Response(401, json={"error": "expired"})
            found = self.docs if q["source"] == "slack" else []
            start, size = int(q.get("cursor", 0)), min(int(q["size"]), self.page)
            more = start + size < len(found)
            if start == self.empty_at:
                self.empty_at = None
                return httpx.Response(200, json={"items": [], "next_cursor": str(start)})
            return httpx.Response(200, json={"items": found[start : start + size],
                                             "next_cursor": str(start + size) if more else None})
        if parts[:2] == ["memories", "get"]:
            if parts[-1] in self.down:
                return httpx.Response(404, json={"error": "gone"})
            return httpx.Response(200, json=next(d for d in self.docs if d["resource_id"] == parts[-1]))
        raise AssertionError(f"unexpected request: {request.method} {request.url}")


@pytest.fixture
def server(monkeypatch):
    s = Server([doc("a", "The export times out.", "It started on Monday."), doc("b", "Second")])

    def client(user_id):
        return Hyperspell(api_key="k", user_id=user_id, max_retries=0,
                          http_client=httpx.Client(transport=httpx.MockTransport(s.handle)))

    async def embed_many(texts):
        s.embedded += texts
        return [[float(len(t))] for t in texts]

    monkeypatch.setattr(hyperspell, "get_client", client)
    monkeypatch.setattr(embeddings, "embed_many", embed_many)
    return s


def sync(sb, monkeypatch):
    monkeypatch.setattr(ingest, "get_supabase", lambda: sb)
    sb.tables["generation_runs"] = [{"id": "r1", "project_id": "p1", "status": "running", "progress": []}]
    asyncio.run(ingest._run_ingest_pipeline_safe(project_id="p1", run_id="r1", hyperspell_user_id="u"))
    run = sb.tables["generation_runs"][0]
    return run, run["progress"][-1]


def stored(sb):
    return {r["external_id"]: r for r in sb.tables.get("project_context", [])}


def test_documents_are_stored_with_their_text_and_passages(sb, monkeypatch, server):
    server.docs[0] |= {"last_modified_at": "2026-12-01T10:00:00Z", "metadata": {"url": "https://slack.test/a"}}
    run, last = sync(sb, monkeypatch)
    assert run["status"] == "ready" and last["message"] == "Done. 2 new"
    a = stored(sb)["a"]
    assert a["full_text"] == "The export times out.\n\nIt started on Monday."
    assert a["ts"].startswith("2026-12-01") and a["ref_url"] == "https://slack.test/a"
    assert [c["text"] for c in sb.tables["document_chunks"] if c["document_id"] == a["id"]] == [a["full_text"]]
    assert "Doc\n\nSecond" in server.embedded  # the title goes with every passage


def test_only_changed_documents_are_embedded_again(sb, monkeypatch, server):
    sync(sb, monkeypatch)
    server.embedded.clear()
    server.docs[1] = doc("b", "Second, edited")
    _, last = sync(sb, monkeypatch)
    assert last["extra"]["counts"] == {"inserted": 0, "updated": 1, "unchanged": 1, "removed": 0, "errors": 0}
    assert server.embedded == ["Doc\n\nSecond, edited"]


def test_documents_deleted_at_the_source_are_removed(sb, monkeypatch, server):
    sync(sb, monkeypatch)
    sb.tables["project_context"].append({"id": "other", "project_id": "p2", "source": "slack", "external_id": "b"})
    del server.docs[1]
    _, last = sync(sb, monkeypatch)
    assert last["extra"]["counts"]["removed"] == 1
    assert [(r["project_id"], r["external_id"]) for r in sb.tables["project_context"]] == [("p1", "a"), ("p2", "b")]


@pytest.mark.parametrize("why", ["one can't be read", "still indexing", "source is down", "disconnected", "too many"])
def test_nothing_is_removed_unless_it_is_certainly_gone(sb, monkeypatch, server, why):
    sync(sb, monkeypatch)
    if why == "one can't be read":
        server.down.add("b")
    elif why == "still indexing":
        server.docs[1]["status"] = "processing"
    elif why == "source is down":
        server.down.add("slack")
    elif why == "disconnected":
        server.docs.clear()
    else:
        server.docs.insert(0, doc("new", "x"))
        monkeypatch.setattr(ingest, "MAX_DOCUMENTS", 1)
    sync(sb, monkeypatch)
    assert {"a", "b"} <= set(stored(sb))


def test_a_source_that_fails_is_reported_and_the_rest_is_synced(sb, monkeypatch, server):
    server.down.add("notion")
    run, last = sync(sb, monkeypatch)
    assert run["status"] == "ready" and set(last["extra"]["errors"]) == {"notion"}
    assert any("notion: failed" in e["message"] for e in run["progress"])


def test_every_warning_about_a_source_is_kept(sb, monkeypatch, server):
    server.docs.append(doc("c", "Third"))
    monkeypatch.setattr(ingest, "MAX_DOCUMENTS", 2)
    save = sb.rpcs["save_document"]

    def save_all_but_b(p):
        if p["p_document"]["external_id"] == "b":
            raise RuntimeError("disk full")
        return save(p)

    sb.rpcs["save_document"] = save_all_but_b
    run, last = sync(sb, monkeypatch)
    assert run["status"] == "ready"
    assert last["extra"]["notes"] == ["slack: only the first 2 were synced", "slack: last error: disk full"]


def test_a_sync_where_everything_fails_is_an_error(sb, monkeypatch, server):
    server.down |= {"slack", "google_drive", "notion"}
    run, _ = sync(sb, monkeypatch)
    assert run["status"] == "error" and "slack: failed" in run["error"]


def test_embedding_failure_is_an_error_not_an_empty_sync(sb, monkeypatch, server):
    async def broken(_texts):
        raise RuntimeError("no credit")

    monkeypatch.setattr(embeddings, "embed_many", broken)
    _, last = sync(sb, monkeypatch)
    assert "no credit" in last["extra"]["errors"]["slack"] and not stored(sb)


@pytest.mark.parametrize("empty_page", [None, 3])
def test_every_page_of_a_source_is_read(sb, monkeypatch, server, empty_page):
    server.docs = [doc(f"d{i}", f"text {i}") for i in range(7)]
    server.page, server.empty_at = 3, empty_page
    _, last = sync(sb, monkeypatch)
    _, last = sync(sb, monkeypatch)
    assert len(stored(sb)) == 7 and last["extra"]["counts"]["removed"] == 0


def test_a_document_that_was_emptied_is_removed(sb, monkeypatch, server):
    sync(sb, monkeypatch)
    server.docs[1] = doc("b")
    sync(sb, monkeypatch)
    assert set(stored(sb)) == {"a"}


def test_if_every_document_reads_as_empty_something_is_wrong(sb, monkeypatch, server):
    sync(sb, monkeypatch)
    server.docs = [doc("a"), doc("b")]
    _, last = sync(sb, monkeypatch)
    assert set(stored(sb)) == {"a", "b"} and "empty" in last["extra"]["errors"]["slack"]


def test_the_result_is_there_when_the_run_is_marked_finished(sb, monkeypatch, server):
    seen = []
    finish = ingest.runs.finish_run
    monkeypatch.setattr(ingest.runs, "finish_run", lambda sb_, *a, **k: (
        seen.append(sb.tables["generation_runs"][0]["progress"][-1]["kind"]), finish(sb_, *a, **k)))
    sync(sb, monkeypatch)
    assert seen == ["end"]


# ─── reading a document tree ──────────────────────────────────────────────────
def test_threads_tables_and_split_sentences_are_readable():
    person = {"type": "person", "name": "Sara"}
    tree = {"type": "conversation", "children": [
        {"type": "message", "sender": person, "text": "Login is broken", "replies": [
            {"type": "message", "sender": {"type": "person", "name": "Ben"}, "children": [paragraph("On ", "Safari?")]}]},
        {"type": "table", "children": [{"type": "table_row", "children": [
            {"type": "table_cell", "text": "ENG-1"}, {"type": "table_cell", "text": "open"}]}]},
    ]}
    assert hyperspell.document_text(tree) == "Sara: Login is broken\n\nBen: On Safari?\n\nENG-1 | open"


def test_text_given_twice_is_kept_once():
    assert hyperspell.document_text({"text": "One two", "children": [paragraph("One ", "two")]}) == "One two"


def test_live_search_hits_have_text(monkeypatch):
    hit = doc("a", "The export times out.", score=0.9)
    def handle(_r): return httpx.Response(200, json={"documents": [hit], "errors": []})  # noqa: E704
    monkeypatch.setattr(hyperspell, "get_client", lambda _u: Hyperspell(
        api_key="k", http_client=httpx.Client(transport=httpx.MockTransport(handle))))
    [h] = asyncio.run(hyperspell.live_search(hyperspell_user_id="u", query="q", max_results=1))
    assert (h.source, h.resource_id, h.snippet) == ("slack", "a", "The export times out.")


# ─── passages ─────────────────────────────────────────────────────────────────
def test_every_word_lands_in_a_passage_of_bounded_size():
    paragraphs = [f"P{i}. " + f"word{i} " * (i * 7 % 400) for i in range(60)]
    out = chunks.split("\n\n".join(paragraphs) + "\n\n" + "x" * 5000)
    assert max(map(len, out)) <= chunks.TARGET_CHARS
    assert "".join("".join(out).split()) == "".join(("".join(paragraphs) + "x" * 5000).split())


def test_short_paragraphs_share_a_passage_and_empty_text_has_none():
    assert chunks.split("one\n\ntwo\n\n\nthree") == ["one\n\ntwo\n\nthree"]
    assert chunks.split(" \n\n ") == []
