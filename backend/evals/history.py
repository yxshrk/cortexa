"""Past bug fixes from a repository's git history, as test cases."""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from services.code_graph import FileFacts, is_supported
from services.code_locate import is_test
from services.github_app import TreeEntry
from services.workspace import Workspace

FIX = re.compile(r"\bfix(e[sd])?\b|\bbug\b|\bregression\b", re.IGNORECASE)
MAX_FILES = 5  # a fix touching more is usually a refactor


@dataclass(frozen=True)
class Case:
    sha: str
    title: str
    body: str
    files: frozenset[str]  # the source files the developer changed, without tests


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True).stdout


def cases(repo: Path, limit: int, skip: int = 0) -> list[Case]:
    """Newest first. Only fixes to files that already existed count, since a
    new file can't be located."""
    log = _git(repo, "log", "--no-merges", "--format=%H%x1f%s%x1f%b%x1e").decode(errors="replace")
    out: list[Case] = []
    for record in log.split("\x1e"):
        sha, _, rest = record.strip().partition("\x1f")
        title, _, body = rest.partition("\x1f")
        if not FIX.search(title):
            continue
        try:
            status = _git(repo, "diff-tree", "-r", "--no-renames", "--name-status", f"{sha}^", sha).decode()
        except subprocess.CalledProcessError:
            continue  # the first commit, or the edge of a shallow clone
        changed = [line.split("\t", 1) for line in status.splitlines()]
        source = [(s, p) for s, p in changed if is_supported(p) and not is_test(p)]
        if not source or len(source) > MAX_FILES or any(s != "M" for s, _ in source):
            continue
        out.append(Case(sha, title, body.strip(), frozenset(p for _, p in source)))
        if len(out) == skip + limit:
            break
    return out[skip:]


def workspace_before(
    repo: Path, case: Case, parsed: dict[str, tuple[str, FileFacts]] | None = None
) -> Workspace:
    """The repository just before the fix, loaded the way production loads it.
    Pass the same ``parsed`` for several cases to skip files they share."""
    parent = f"{case.sha}^"
    tree = {}
    for line in _git(repo, "ls-tree", "-r", "-z", parent).decode(errors="replace").split("\0"):
        meta, _, path = line.partition("\t")
        if path and meta.split()[1] == "blob":
            tree[path] = TreeEntry(sha=meta.split()[2], mode=meta.split()[0])
    return Workspace.from_tarball(_git(repo, "archive", "--format=tar.gz", "--prefix=r/", parent), tree, parsed)
