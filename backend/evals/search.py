"""How often does search find the right note or document?

    cd backend
    DATABASE_URL=postgresql://postgres@localhost:5432/postgres python -m evals.search

Loads the demo projects from ``data/`` into a throwaway database and asks the
questions in search_cases.json through the real ``search_project`` function. A
question counts as answered when any accepted note or document is in the top k.

Matching words is free. Matching meaning, alone and combined, needs OPENAI_KEY:
a run embeds about 60 short texts, well under a cent.

This is a small set over tidy demo data, written by the people who built the
search. It can show that a change made ranking worse, or which half is pulling
its weight, not how well search works on a real team's documents.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from services import chunks, embeddings

ROOT = Path(__file__).resolve().parents[2]
CUTOFFS = (1, 3, 6)  # the voice agent asks for 6


def _read(name: str) -> list[dict[str, Any]]:
    return json.loads((ROOT / "data" / f"{name}.json").read_text())


async def load(db: Any, with_vectors: bool) -> dict[str, str]:
    """Store the demo projects the way ingest and the voice agent would. Returns
    the id in ``data/`` of each stored document."""

    async def embed(texts: list[str]) -> list[list[float] | None]:
        return list(await embeddings.embed_many(texts)) if with_vectors else [None] * len(texts)

    for p in _read("projects"):
        db.execute("insert into projects (id, name) values (%s, %s)", [p["id"], p["name"]])

    notes = _read("meeting_notes")
    for note, vector in zip(notes, await embed([n["text"] for n in notes]), strict=True):
        db.execute(
            "insert into meeting_notes (id, project_id, type, text, embedding) values (%s, %s, %s, %s, %s::vector)",
            [note["id"], note["project_id"], note["type"], note["text"], vector and str(vector)],
        )

    documents = [(d, chunks.split(d["full_text"] or "")) for d in _read("project_context")]
    vectors = iter(await embed([f"{d['title']}\n\n{p}" for d, passages in documents for p in passages]))
    for d, passages in documents:
        rows = [{"text": p, "embedding": next(vectors)} for p in passages]
        db.execute("select save_document(%s, %s)", [json.dumps(d), json.dumps(rows)])

    # save_document gives documents new ids; the questions use the ones in data/.
    by_external_id = {d["external_id"]: d["id"] for d, _ in documents}
    rows = db.execute("select id::text, external_id from project_context").fetchall()
    return {new: by_external_id[external_id] for new, external_id in rows}


def search(db: Any, case: dict[str, Any], vector: list[float] | None, words: str) -> list[str]:
    rows = db.execute(
        "select id::text from search_project(%s, %s::vector, %s, %s)",
        [case["project_id"], vector and str(vector), words, max(CUTOFFS)],
    )
    return [r[0] for r in rows]


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-v", "--verbose", action="store_true", help="list the questions that were missed")
    args = ap.parse_args()
    if not (url := os.environ.get("DATABASE_URL")):
        raise SystemExit("set DATABASE_URL to a Postgres server with pgvector")
    sys.path.insert(0, str(ROOT / "supabase" / "tests"))
    from scratch_db import scratch_db

    cases = json.loads((Path(__file__).parent / "search_cases.json").read_text())
    with_vectors = bool(os.environ.get("OPENAI_KEY"))
    with scratch_db(url) as db:
        seed_id = await load(db, with_vectors)
        results = {"words": [search(db, c, None, c["question"]) for c in cases]}
        if with_vectors:
            vectors = await embeddings.embed_many([c["question"] for c in cases])
            pairs = list(zip(cases, vectors, strict=True))
            results["meaning"] = [search(db, c, v, "") for c, v in pairs]
            results["both"] = [search(db, c, v, c["question"]) for c, v in pairs]

    results = {name: [[seed_id.get(i, i) for i in ids] for ids in lists] for name, lists in results.items()}
    print(f"{len(cases)} questions. An accepted answer is in the top:")
    print(f"{'':10}" + "".join(f"{k:>6}" for k in CUTOFFS))
    for name, lists in results.items():
        hits = [[bool(set(c["answers"]) & set(ids[:k])) for c, ids in zip(cases, lists, strict=True)] for k in CUTOFFS]
        print(f"{name:10}" + "".join(f"{sum(h) / len(cases):>6.0%}" for h in hits))
        if args.verbose:
            for case, hit in zip(cases, hits[-1], strict=True):
                if not hit:
                    print(f"    missed: {case['question']}")
    if not with_vectors:
        print("Set OPENAI_KEY to measure meaning, and both together.")


if __name__ == "__main__":
    asyncio.run(main())
