"""Stage 3 of /plan/generate: draft candidate ``generated_actions`` per plan_item.

For each item we ask the model to propose at most one of each action type:
  - linear_ticket  — payload: { title, description, priority, labels[] }
  - github_pr      — payload: { title, body, files_to_touch[] }; the branch is
                     named when the fix runs (``code_fix.branch_name``)
  - devin_handoff  — payload: { task, files[], acceptance_criteria }

The returned dicts go straight into the ``payload`` jsonb column with
``status='draft'``. The GitHub one can be run with POST /actions/{id}/execute;
the other two are for copying. A failure here is per-item and non-fatal:
the item is kept with no drafts and the run continues.
"""
from __future__ import annotations

import logging
from typing import Any

from services import llm
from services.progress import EmitFn

log = logging.getLogger(__name__)

SYSTEM = """You draft three candidate next-step actions for a single plan item: a Linear ticket, a GitHub PR draft, and a Devin handoff. Pick the right level of detail for each:

- linear_ticket: short, scannable. Title is the headline; description is bullet-style with acceptance criteria.
- github_pr: assume the engineer is the assignee. body is in markdown with a checklist of files to touch.
- devin_handoff: assume an autonomous coding agent. task is precise and prescriptive; acceptance_criteria are testable.

code_refs are the files in the team's repository that this is probably about, found by a search that can be wrong. Use the ones that fit. Never name a file that isn't in code_refs; leave the list empty instead."""

TOOL_NAME = "emit_action_drafts"

PAYLOAD_LINEAR: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "description": {"type": "string"},
        "priority": {
            "type": "string",
            "enum": ["urgent", "high", "medium", "low"],
        },
        "labels": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "description"],
}

PAYLOAD_GITHUB: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "body": {"type": "string"},
        "files_to_touch": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["title", "body"],
}

PAYLOAD_DEVIN: dict[str, Any] = {
    "type": "object",
    "properties": {
        "task": {"type": "string"},
        "files": {"type": "array", "items": {"type": "string"}},
        "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["task"],
}

TOOL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "linear": PAYLOAD_LINEAR,
        "github_pr": PAYLOAD_GITHUB,
        "devin": PAYLOAD_DEVIN,
    },
    "description": "Each field is optional; emit only those that make sense for the item.",
}


def _format_inputs(item: dict[str, Any], code_refs: list[dict[str, Any]]) -> str:
    refs = "\n".join(
        f"- {r.get('path')}" + (f" ({r['symbol']}, lines {r['lines']})" if r.get("symbol") else "")
        for r in code_refs[:6]
    ) or "(none)"
    return (
        f"PLAN ITEM:\n"
        f"  category: {item.get('category')}\n"
        f"  title: {item.get('title')}\n"
        f"  description: {item.get('description')}\n"
        f"  next_step: {item.get('next_step')}\n\n"
        f"CODE REFS:\n{refs}"
    )


async def draft_actions(
    *,
    item: dict[str, Any],
    code_refs: list[dict[str, Any]],
    emit: EmitFn | None = None,
) -> list[dict[str, Any]]:
    """Return up to 3 draft action rows (without project_id/plan_item_id/etc)."""
    user_msg = _format_inputs(item, code_refs)
    try:
        out = await llm.call_with_tool(
            system=SYSTEM,
            user=user_msg,
            tool_name=TOOL_NAME,
            tool_description=(
                "Emit candidate Linear / GitHub / Devin action payloads for this plan item."
            ),
            tool_schema=TOOL_SCHEMA,
            emit=emit,
            emit_phase="draft_actions",
        )
    except Exception as e:  # noqa: BLE001 — per-item, non-fatal by design
        log.warning("action_drafter LLM call failed: %s", e)
        return []

    drafts: list[dict[str, Any]] = []

    if isinstance(out.get("linear"), dict) and out["linear"].get("title"):
        drafts.append({"action_type": "linear_ticket", "payload": out["linear"]})
    if isinstance(out.get("github_pr"), dict) and out["github_pr"].get("title"):
        drafts.append({"action_type": "github_pr", "payload": out["github_pr"]})
    if isinstance(out.get("devin"), dict) and out["devin"].get("task"):
        drafts.append({"action_type": "devin_handoff", "payload": out["devin"]})

    return drafts
