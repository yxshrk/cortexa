"""SCHEMA.md must describe the schema the migrations actually build."""
from __future__ import annotations

import difflib

from schema_doc import OUT, REGENERATE, render


def test_schema_doc_is_up_to_date(db):
    actual, committed = render(db), OUT.read_text()
    diff = difflib.unified_diff(committed.splitlines(), actual.splitlines(), "SCHEMA.md", "migrations", lineterm="")
    assert actual == committed, f"supabase/SCHEMA.md is out of date. Run: {REGENERATE}\n" + "\n".join(diff)
