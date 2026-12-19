"""Guess which files a task is about, without a model.

Scores every source file on how well its text, path and definitions match the
task's words, with rarer words counting for more (BM25). ``evals/locate.py``
measures how often this is right on real bug-fix commits.

Returns paths and symbol names only. The suggestions are stored with the plan
and sent to OpenAI when drafting actions, and a project's members don't all
have access to the linked repository, so no source code is included.
"""
from __future__ import annotations

import math
import posixpath
import re
from collections.abc import Mapping
from typing import Any

from services.code_graph import CodeGraph, is_supported

OTHER_CODE = (".go", ".rs", ".java", ".kt", ".rb", ".php", ".cs", ".swift", ".c", ".cc", ".cpp", ".h",
              ".hpp", ".scala", ".sql", ".vue", ".svelte", ".css", ".scss", ".html", ".sh")
STOPWORDS = frozenset(
    "the and for with that this from when not are was has have had but into can should does doesn't don't "
    "its it's they them than then there their which while where what will would also only some such more "
    "fix fixes fixed bug issue add adds added use uses used using make makes made new refs need needs "
    "instead after before because about over under between being been our your all any one two".split()
)
K1, B = 1.2, 0.75
PATH_WEIGHT, NAME_WEIGHT, TEST_FACTOR = 1.5, 1.0, 0.4
MAX_TERMS = 24

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9]+")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z0-9]+|[A-Z]+")


def _is_code(path: str) -> bool:
    return is_supported(path) or path.lower().endswith(OTHER_CODE)


def is_test(path: str) -> bool:
    parts = path.lower().split("/")
    name = parts[-1]
    return (
        any(p in ("test", "tests", "__tests__", "spec", "e2e") for p in parts[:-1])
        or name.startswith("test_") or re.search(r"[._](test|spec)\.\w+$", name) is not None
    )


def _stem(word: str) -> str:
    for ending in ("ing", "es", "ed", "s"):
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            return word[: -len(ending)]
    return word


def _terms(text: str) -> list[str]:
    seen: dict[str, None] = {}
    for word in _WORD.findall(text):
        parts = _CAMEL.findall(word)
        for piece in ([word] if len(parts) < 2 else [word, *parts]):
            low = piece.lower()
            if len(low) > 2 and low not in STOPWORDS:
                seen[_stem(low)] = None
    return list(seen)[:MAX_TERMS]


def rank(files: Mapping[str, str], graph: CodeGraph, query: str, limit: int) -> list[tuple[str, float]]:
    terms = _terms(query)
    paths = [p for p in files if _is_code(p)]
    if not terms or not paths:
        return []
    lowered = {p: files[p].lower() for p in paths}
    counts = {p: [text.count(t) for t in terms] for p, text in lowered.items()}
    average = sum(map(len, lowered.values())) / len(paths) or 1
    weights = []
    for i in range(len(terms)):
        found = sum(1 for c in counts.values() if c[i])
        weights.append(math.log(1 + (len(paths) - found + 0.5) / (found + 0.5)))
    scores = []
    for path in paths:
        norm = K1 * (1 - B + B * len(lowered[path]) / average)
        facts = graph.facts.get(path)
        names = " ".join(d.name for d in facts.definitions).lower() if facts else ""
        low_path = path.lower()
        score = 0.0
        for term, weight, n in zip(terms, weights, counts[path], strict=True):
            score += weight * n * (K1 + 1) / (n + norm)
            score += weight * PATH_WEIGHT * (term in low_path)
            score += weight * NAME_WEIGHT * (term in names)
        if score:
            scores.append((path, score * (TEST_FACTOR if is_test(path) else 1)))
    return sorted(scores, key=lambda s: (-s[1], s[0]))[:limit]


def suggest(files: Mapping[str, str], graph: CodeGraph, query: str, limit: int = 3) -> list[dict[str, Any]]:
    """``plan_items.code_refs`` entries for the likeliest files."""
    terms = _terms(query)
    out = []
    for path, _ in rank(files, graph, query, limit):
        facts = graph.facts.get(path)
        best, hits = None, 0
        for d in facts.definitions if facts else ():
            n = sum(t in d.name.lower() for t in terms)
            if n > hits:
                best, hits = d, n
        out.append({
            "path": path,
            "lines": f"{best.line}-{best.end_line}" if best else "",
            "symbol": best.name if best else "",
        })
    return out


def exists_as(files: Mapping[str, str], path: str) -> str | None:
    """The repository path someone most likely meant, or None."""
    path = posixpath.normpath(path.strip().lstrip("/"))
    if path in files:
        return path
    matches = [p for p in files if p.endswith(f"/{path}")]
    return matches[0] if len(matches) == 1 else None
