"""The notes and documents behind a plan, with short labels a model can cite.

Labels (N1, D3) instead of ids: they are cheap, easy to copy without mistakes,
and any the model makes up simply isn't in the list.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

MAX_TEXT = 240


@dataclass(frozen=True)
class Source:
    label: str
    column: str  # the plan_item_sources column that points at it
    id: str
    text: str


def label_sources(
    notes: list[dict[str, Any]], documents: list[dict[str, Any]], *, shown: set[str]
) -> list[Source]:
    """Sources for the rows whose ids are in ``shown``: the model can only cite
    what the weekly summary was written from."""
    out = []
    for prefix, column, rows in (("N", "meeting_note_id", notes), ("D", "project_context_id", documents)):
        used = [r for r in rows if str(r.get("id")) in shown]
        for i, row in enumerate(used, 1):
            kind = row.get("type") if prefix == "N" else row.get("source")
            parts = (row.get("text"),) if prefix == "N" else (row.get("title"), row.get("snippet"))
            text = " ".join(": ".join(str(p) for p in parts if p).split())
            out.append(Source(f"{prefix}{i}", column, str(row["id"]), f"[{kind}] {text[:MAX_TEXT]}"))
    return out
