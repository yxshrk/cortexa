"""Search, and the functions that write documents and plans, on a real Postgres."""
from __future__ import annotations

import json
import time
from uuid import uuid4

import pytest

psycopg = pytest.importorskip("psycopg")

DIM = 1536
BIG = 3000  # passages: enough that reading the index beats scanning them all


def axis(i: int, other: int | None = None) -> list[float]:
    """A vector along one axis, or halfway between two."""
    v = [0.0] * DIM
    v[i] = 1.0
    if other is not None:
        v[other] = 1.0
    return v


def project(db):
    return db.execute("insert into projects (name) values ('p') returning id").fetchone()[0]


def save(db, pid, ext, passages, title="Doc", **fields):
    doc = {"project_id": str(pid), "source": "slack", "external_id": ext, "title": title, **fields}
    chunks = [{"text": text, "embedding": vec} for text, vec in passages]
    return db.execute("select save_document(%s, %s)", [json.dumps(doc), json.dumps(chunks)]).fetchone()[0]


def search(db, pid, vec, text, k=5):
    rows = db.execute("select * from search_project(%s, %s::vector, %s, %s)", [pid, vec and str(vec), text, k])
    names = [c.name for c in rows.description]
    return [dict(zip(names, r, strict=True)) for r in rows]


# ─── the vector index ─────────────────────────────────────────────────────────
@pytest.fixture(scope="module")
def big(db):
    """One project with many passages, and one with few in the same table."""
    large, small = project(db), project(db)
    db.execute("select setseed(0.42)")
    # Filling the table first and indexing it afterwards is much faster.
    index = "document_chunks_embedding_idx"
    definition = db.execute("select indexdef from pg_indexes where indexname = %s", [index]).fetchone()[0]
    db.execute(f"drop index {index}")
    for pid, count in ((large, BIG), (small, 8)):
        doc = db.execute("insert into project_context (project_id, source, external_id, title) "
                         "values (%s, 'drive', 'big', 'Big') returning id", [pid]).fetchone()[0]
        db.execute(
            "insert into document_chunks (project_id, document_id, position, text, embedding) "
            "select %s, %s, g, 'passage ' || g, "
            "  (select array_agg(random() - 0.5) from generate_series(1, 1536) where g > 0)::vector "
            "from generate_series(1, %s) g", [pid, doc, count])
    db.execute("set maintenance_work_mem = '256MB'")
    db.execute(definition)
    db.execute("analyze document_chunks")
    return large, small


def index_reads(db) -> int:
    db.execute("select pg_stat_force_next_flush()")
    time.sleep(0.1)
    return db.execute("select idx_scan from pg_stat_user_indexes "
                      "where indexrelname = 'document_chunks_embedding_idx'").fetchone()[0]


def test_a_large_project_is_searched_through_the_vector_index(db, big):
    before = index_reads(db)
    for i in range(10):  # more than five: where Postgres may switch to a generic plan
        assert search(db, big[0], axis(i), "", 6)  # the limit the voice agent uses
    assert index_reads(db) - before == 10


def test_a_small_project_is_not_starved_by_a_large_one(db, big):
    """The index mostly returns the large project's passages, which are filtered out."""
    query = axis(3)
    nearest = db.execute("select text from document_chunks where project_id = %s "
                         "order by (embedding <=> %s::vector) + 0 limit 1", [big[1], str(query)]).fetchone()[0]
    assert search(db, big[1], query, "")[0]["snippet"] == nearest


# ─── ranking ──────────────────────────────────────────────────────────────────
def test_the_matching_passage_is_returned_not_the_opening(db):
    pid = project(db)
    save(db, pid, "a", [("Intro and agenda.", axis(0)), ("Rotate the signing keys.", axis(1))], title="Auth RFC",
         ref_url="https://x.test/a")
    [hit] = search(db, pid, axis(1), "")
    assert (hit["title"], hit["snippet"], hit["ref_url"]) == ("Auth RFC", "Rotate the signing keys.", "https://x.test/a")
    assert hit["score"] == pytest.approx(1)


def test_keywords_find_what_the_embedding_misses(db):
    pid = project(db)
    for i in range(30):
        save(db, pid, f"near-{i}", [("About something else", axis(0))])
    save(db, pid, "ticket", [("ENG-4521: exports time out", axis(9))])
    assert "ticket" not in {h["external_id"] for h in search(db, pid, axis(0), "")}
    assert "ticket" in {h["external_id"] for h in search(db, pid, axis(0), "what happened with ENG-4521?")}


def test_found_both_ways_beats_found_one_way(db):
    pid = project(db)
    save(db, pid, "meaning", [("alpha", axis(0))])
    save(db, pid, "both", [("the rate limiter", axis(0, 1))])
    save(db, pid, "words", [("rate limiter rate limiter", axis(5))])
    assert search(db, pid, axis(0), "rate limiter")[0]["external_id"] == "both"


def test_titles_and_meeting_notes_are_searched(db):
    pid = project(db)
    save(db, pid, "t", [("nothing relevant here", axis(0))], title="Billing migration")
    db.execute("insert into meeting_notes (project_id, type, text) values (%s, 'decision', 'Billing moves to Stripe')", [pid])
    hits = search(db, pid, None, "billing")  # no embedding: keywords only
    assert {(h["source"], h["note_type"]) for h in hits} == {("slack", None), ("meeting", "decision")}
    assert all(h["score"] is None for h in hits)


@pytest.mark.parametrize("text", ["", None, "the", "'); drop table x; --", "a & b | !c:* <-> \\ ' \"", "http://x.test/?a=1&b='2'"])
def test_odd_queries_do_not_fail(db, text):
    pid = project(db)
    save(db, pid, "a", [("text", axis(0))])
    assert len(search(db, pid, axis(0), text)) == 1


def test_search_stays_inside_the_project(db):
    mine, theirs = project(db), project(db)
    save(db, theirs, "a", [("secret roadmap", axis(0))])
    assert search(db, mine, axis(0), "secret roadmap") == []


# ─── saving documents ─────────────────────────────────────────────────────────
def test_saving_again_replaces_the_passages_and_keeps_the_first_seen_date(db):
    pid = project(db)
    assert save(db, pid, "a", [("one", axis(0)), ("two", axis(1))]) is True
    row = "select id, title, chunk_count, ts from project_context where project_id = %s"
    first = db.execute(row, [pid]).fetchone()
    assert save(db, pid, "a", [("three", axis(2))], title="New") is False
    again = db.execute(row, [pid]).fetchone()
    assert again == (first[0], "New", 1, first[3])
    assert db.execute("select text, position from document_chunks where project_id = %s", [pid]).fetchall() == [("three", 1)]


def test_two_documents_with_the_same_text_are_both_kept(db):
    pid = project(db)
    for ext in ("a", "b"):
        assert save(db, pid, ext, [("same", axis(0))], content_hash="h") is True


# ─── saving plans ─────────────────────────────────────────────────────────────
DOC = {"summary": "week", "themes": ["auth"], "decisions": [], "blockers": [], "open_questions": [],
       "source_meeting_note_ids": [], "source_project_context_ids": []}


def item(title, **extra):
    return {"category": "bug_fix", "title": title, "description": "d", "next_step": "n", "confidence": 0.9,
            "code_refs": [], "sources": [],
            "actions": [{"action_type": "github_pr", "payload": {"title": title}}], **extra}


def start_run(db, pid, status="running"):
    return db.execute("insert into generation_runs (project_id, week_start, status) "
                      "values (%s, '2026-12-14', %s) returning id", [pid, status]).fetchone()[0]


def save_plan(db, run, items, doc=DOC):
    return db.execute("select save_plan(%s, '2026-12-20', %s, %s)", [run, json.dumps(doc), json.dumps(items)]).fetchone()[0]


def titles(db, pid):
    return [t for (t,) in db.execute("select title from plan_items where project_id = %s order by generated_at", [pid])]


def test_a_plan_is_saved_with_its_sources_and_drafts(db):
    pid = project(db)
    note = db.execute("insert into meeting_notes (project_id, type, text) values (%s,'fyi','x') returning id", [pid]).fetchone()[0]
    run = start_run(db, pid)
    sources = [{"meeting_note_id": str(note)}, {"project_context_id": str(uuid4())}]  # the second is gone
    assert save_plan(db, run, [item("first", sources=sources), item("second")])
    assert titles(db, pid) == ["first", "second"]
    assert db.execute("select meeting_note_id from plan_item_sources where project_id = %s", [pid]).fetchall() == [(note,)]
    assert db.execute("select distinct status::text from generated_actions where project_id = %s", [pid]).fetchall() == [("draft",)]
    assert db.execute("select status::text from generation_runs where id = %s", [run]).fetchone() == ("ready",)


def test_a_new_plan_keeps_items_whose_action_is_running_or_done(db):
    pid = project(db)
    save_plan(db, start_run(db, pid), [item(t) for t in ("running", "done", "failed", "untouched")])
    for title, status in (("running", "executing"), ("done", "executed"), ("failed", "failed")):
        db.execute("update generated_actions set status = %s::action_status where project_id = %s "
                   "and payload->>'title' = %s", [status, pid, title])
    save_plan(db, start_run(db, pid), [item("new")])
    assert titles(db, pid) == ["running", "done", "new"]
    assert db.execute("select count(*) from knowledge_documents where project_id = %s", [pid]).fetchone() == (1,)


def test_a_plan_that_cannot_be_saved_leaves_the_old_one(db):
    pid = project(db)
    save_plan(db, start_run(db, pid), [item("old")])
    run = start_run(db, pid)
    with pytest.raises(psycopg.errors.InvalidTextRepresentation):
        save_plan(db, run, [item("fine"), item("bad", category="nonsense")], {**DOC, "summary": "new"})
    assert titles(db, pid) == ["old"]
    assert db.execute("select summary from knowledge_documents where project_id = %s", [pid]).fetchone() == ("week",)


def test_a_run_that_was_stopped_cannot_save_its_plan(db):
    pid = project(db)
    save_plan(db, start_run(db, pid), [item("old")])
    assert save_plan(db, start_run(db, pid, "error"), [item("late")]) is None
    assert titles(db, pid) == ["old"]
