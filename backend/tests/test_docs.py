"""docs/walkthrough.md names functions; check they still exist where it says."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

DOCS = Path(__file__).resolve().parents[2] / "docs"
WALKTHROUGH = DOCS / "walkthrough.md"
LINK = re.compile(r"\[`?([^\]`]+)`?\]\(([^)#]+)(?:#[^)]*)?\)")
IDENTIFIER = re.compile(r"[A-Za-z_]\w*")


def links() -> list[tuple[str, Path]]:
    return [(text, (DOCS / path).resolve()) for text, path in LINK.findall(WALKTHROUGH.read_text())
            if not path.startswith("http")]


def defines(source: str, name: str) -> bool:
    """A Python def or class, a TypeScript function or const, or a SQL function."""
    pattern = rf"\b(def|class|function)\s+{name}\b|^\s*(export\s+)?const\s+{name}\b"
    return re.search(pattern, source, re.MULTILINE) is not None


@pytest.mark.parametrize(("name", "path"), links(), ids=lambda v: str(v)[-40:] if isinstance(v, Path) else v)
def test_walkthrough_links_are_current(name, path):
    assert path.exists(), f"{path} doesn't exist"
    if IDENTIFIER.fullmatch(name) and path.suffix != ".md":
        assert defines(path.read_text(), name), f"{path.name} no longer defines {name}"
