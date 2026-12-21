"""Stage 1 of /plan/generate: synthesize a week's meeting notes + project_context
into a knowledge_document.

Output matches the ``knowledge_documents`` columns: summary, themes[],
decisions[], blockers[], open_questions[]. Alongside it we return the ids of
the rows that were actually shown to the model (at most ``MAX_INPUT_ROWS`` of
each), which become the document's ``source_*_ids`` provenance arrays.

LLM failures propagate: an empty synthesis would otherwise produce an empty
plan that looks like a successful run.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

from services import llm
from services.progress import EmitFn

log = logging.getLogger(__name__)

# Cap on rows of each kind put in the prompt.
MAX_INPUT_ROWS = 80
# Characters of document text in the prompt (about 20,000 tokens), shared out so
# that short documents go in whole and long ones split what is left.
DOCUMENT_BUDGET = 80_000
MAX_DOCUMENT_CHARS = 8_000

SYSTEM = """You are a senior PM synthesizing a project's last 7 days of meeting notes and external context (Slack, Drive, Notion) into a structured weekly knowledge document.

Be concrete: name the actual feature, bug, or decision. Avoid generic phrasing like "the team discussed X". Keep arrays short (≤ 8 entries each); only include items clearly grounded in the input. If you have nothing for a field, return an empty list."""

TOOL_NAME = "emit_knowledge_document"

TOOL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {
            "type": "string",
            "description": "2–4 sentence narrative of the week. Concrete and specific.",
        },
        "themes": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Top recurring themes/initiatives. Short noun phrases.",
        },
        "decisions": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Decisions that were made (not just discussed).",
        },
        "blockers": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Things explicitly blocking progress.",
        },
        "open_questions": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Things that still need an answer or owner.",
        },
    },
    "required": ["summary", "themes", "decisions", "blockers", "open_questions"],
}


def _truncate(text: str, n: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def excerpts(texts: list[str]) -> list[str]:
    """The texts, cut so that together they fit the budget. The shortest are
    served first, so whatever they don't need goes to the longer ones."""
    out = [""] * len(texts)
    left = DOCUMENT_BUDGET
    for served, i in enumerate(sorted(range(len(texts)), key=lambda i: len(texts[i]))):
        out[i] = _truncate(texts[i], min(MAX_DOCUMENT_CHARS, left // (len(texts) - served)))
        left -= len(out[i])
    return out


def _format_inputs(notes: list[dict[str, Any]], documents: list[dict[str, Any]]) -> str:
    note_lines = [
        f"- [{n.get('type', 'fyi')}] {_truncate(str(n.get('text', '')), 600)}"
        for n in notes
    ]
    texts = excerpts([str(d.get("full_text") or d.get("snippet") or "") for d in documents])
    document_blocks = [
        f"### [{d.get('source')}] {d.get('title') or '(untitled)'}"
        + (f" ({d.get('author')})" if d.get("author") else "")
        + f"\n{text}"
        for d, text in zip(documents, texts, strict=True)
    ]
    parts = []
    if note_lines:
        parts.append("MEETING NOTES (last 7 days):\n" + "\n".join(note_lines))
    if document_blocks:
        parts.append("DOCUMENTS (changed in the last 7 days):\n\n" + "\n\n".join(document_blocks))
    if not parts:
        parts.append("(no recent inputs)")
    return "\n\n".join(parts)


@dataclass(frozen=True)
class Synthesis:
    document: dict[str, Any]
    note_ids: list[str]  # meeting_notes rows the model actually saw
    document_ids: list[str]  # project_context rows the model actually saw


async def synthesize(
    *,
    notes: list[dict[str, Any]],
    documents: list[dict[str, Any]],
    emit: EmitFn | None = None,
) -> Synthesis:
    """Synthesize the newest ``MAX_INPUT_ROWS`` notes and documents.

    Raises if the LLM call fails or returns unusable output.
    """
    shown_notes = notes[:MAX_INPUT_ROWS]
    shown_documents = documents[:MAX_INPUT_ROWS]
    out = await llm.call_with_tool(
        system=SYSTEM,
        user=_format_inputs(shown_notes, shown_documents),
        tool_name=TOOL_NAME,
        tool_description="Emit a structured weekly knowledge document.",
        tool_schema=TOOL_SCHEMA,
        emit=emit,
        emit_phase="synthesize",
    )
    return Synthesis(
        document={
            "summary": str(out.get("summary") or ""),
            "themes": _as_jsonable_list(out.get("themes")),
            "decisions": _as_jsonable_list(out.get("decisions")),
            "blockers": _as_jsonable_list(out.get("blockers")),
            "open_questions": _as_jsonable_list(out.get("open_questions")),
        },
        note_ids=[str(n["id"]) for n in shown_notes if n.get("id")],
        document_ids=[str(d["id"]) for d in shown_documents if d.get("id")],
    )


def _as_jsonable_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    # Defensive: the model occasionally returns a JSON-encoded string.
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, list):
                return parsed
        except json.JSONDecodeError:
            pass
    return [value]

