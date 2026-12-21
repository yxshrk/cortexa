"""Stage 2 of /plan/generate: turn a knowledge document into categorized plan_items.

Categories are constrained to ``plan_item_category`` enum:
  - bug_fix     — concrete defect with reproducible behavior
  - new_feature — net-new capability or significant enhancement
  - maintenance — refactor, infra, follow-up, cleanup

Each item also carries a short ``code_query`` string the pipeline hands to
``services.code_refs`` to find the files it is probably about.

The tool schema constrains the *shape* of the model's output; ``clean_items``
then validates the *meaning* (category whitelist that mirrors the Postgres
enum, confidence coerced into [0, 1]) because a schema alone isn't trusted.
LLM failures propagate so the run is marked 'error' instead of silently
producing an empty plan.
"""
from __future__ import annotations

import logging
from typing import Any

from services import llm
from services.progress import EmitFn
from services.sources import Source

log = logging.getLogger(__name__)

SYSTEM = """You are a tech lead converting a synthesized weekly knowledge doc into a small set of concrete, actionable plan items.

Rules:
- Choose exactly one category per item: 'bug_fix', 'new_feature', or 'maintenance'.
- Items must be specific enough that an engineer can pick one up: name the feature, the bug, or the system.
- Cap at 8 items total; favor higher-confidence items over filler.
- 'next_step' should be the single most useful next move (≤ 1 sentence).
- 'code_query' is a search string used to look up relevant code (≤ 8 words). Keep it specific.
- 'sources' lists the labels (like N3 or D1) of the notes and documents this item comes from, most relevant first, at most 4. Only cite ones that are really about this item; an empty list is fine."""

TOOL_NAME = "emit_plan_items"

ITEM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": ["bug_fix", "new_feature", "maintenance"]},
        "title": {"type": "string"},
        "description": {"type": "string"},
        "next_step": {"type": "string"},
        "confidence": {
            "type": "number",
            "minimum": 0,
            "maximum": 1,
            "description": "How sure you are this is a real item (not a hallucination). 0–1.",
        },
        "code_query": {
            "type": "string",
            "description": "Search query to find related code (≤ 8 words).",
        },
        "sources": {
            "type": "array",
            "description": "Labels of the notes and documents this item comes from.",
            "items": {"type": "string"},
        },
    },
    "required": ["category", "title", "description", "next_step", "confidence", "code_query", "sources"],
}

TOOL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "minItems": 0,
            "maxItems": 8,
            "items": ITEM_SCHEMA,
        }
    },
    "required": ["items"],
}


def _format_doc(doc: dict[str, Any], sources: list[Source]) -> str:
    def _bul(label: str, items: list[Any]) -> str:
        if not items:
            return f"{label}: (none)"
        body = "\n".join(f"  - {x}" for x in items[:12])
        return f"{label}:\n{body}"

    summary = (doc.get("summary") or "").strip() or "(no summary)"
    return "\n\n".join(
        [
            "WEEKLY SUMMARY:\n" + summary,
            _bul("THEMES", doc.get("themes") or []),
            _bul("DECISIONS", doc.get("decisions") or []),
            _bul("BLOCKERS", doc.get("blockers") or []),
            _bul("OPEN QUESTIONS", doc.get("open_questions") or []),
            "SOURCES:\n" + ("\n".join(f"  {s.label} {s.text}" for s in sources) or "  (none)"),
        ]
    )


CATEGORIES = ("bug_fix", "new_feature", "maintenance")  # == plan_item_category enum
MAX_ITEMS = 8
MAX_SOURCES = 4


async def categorize(
    doc: dict[str, Any], sources: list[Source], *, emit: EmitFn | None = None
) -> list[dict[str, Any]]:
    """Return validated partial ``plan_items`` rows. Raises on LLM failure.

    The caller adds ``code_refs``. ``save_plan`` (SQL) fills in the ids and
    stores each item's ``sources`` as plan_item_sources rows.
    """
    out = await llm.call_with_tool(
        system=SYSTEM,
        user=_format_doc(doc, sources),
        tool_name=TOOL_NAME,
        tool_description="Emit a list of concrete, categorized plan items.",
        tool_schema=TOOL_SCHEMA,
        emit=emit,
        emit_phase="categorize",
    )
    return clean_items(out.get("items"), sources)


def clean_items(raw_items: Any, sources: list[Source] = ()) -> list[dict[str, Any]]:
    """Drop items the database would reject or that carry no usable content."""
    if not isinstance(raw_items, list):
        return []
    by_label = {s.label: s for s in sources}
    cleaned: list[dict[str, Any]] = []
    for it in raw_items:
        if not isinstance(it, dict) or it.get("category") not in CATEGORIES:
            continue
        cited = it.get("sources") if isinstance(it.get("sources"), list) else []
        cleaned.append(
            {
                "category": it["category"],
                "title": str(it.get("title") or "").strip() or "(untitled)",
                "description": str(it.get("description") or "").strip(),
                "next_step": str(it.get("next_step") or "").strip(),
                "confidence": _coerce_confidence(it.get("confidence")),
                "code_query": str(it.get("code_query") or "").strip(),
                "sources": [by_label[c] for c in dict.fromkeys(map(str, cited)) if c in by_label][:MAX_SOURCES],
            }
        )
    return cleaned[:MAX_ITEMS]


def _coerce_confidence(value: Any) -> float:
    """Clamp to [0, 1]; anything non-numeric (or NaN) becomes a neutral 0.5."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0.5
    if n != n:  # NaN
        return 0.5
    return min(1.0, max(0.0, n))
