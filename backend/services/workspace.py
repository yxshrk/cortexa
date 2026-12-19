"""An in-memory copy of a repository that the code agent reads and edits.

Nothing is written to disk and no repository code ever runs. Edits accumulate
as a set of changed files, which the backend (not the model) turns into a
commit.
"""
from __future__ import annotations

import hashlib
import io
import tarfile
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from types import MappingProxyType

from services.code_graph import CodeGraph, FileFacts, syntax_error
from services.github_app import FileChange, GitHubError, TreeEntry

MAX_FILE_BYTES = 1_000_000
MAX_TOTAL_BYTES = 200_000_000
MAX_CHANGED_FILES = 20
MAX_READ_LINES = 400
MAX_LISTED = 300
MAX_HITS = 60
MAX_LINE_CHARS = 400
MAX_READ_CHARS = 60_000

REGULAR_MODES = ("100644", "100755")
# Common names only. A secret in an ordinary source file is still visible.
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".tfstate", ".tfvars")
SECRET_PREFIXES = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")
SECRET_NAMES = frozenset(
    (".npmrc", ".netrc", ".pypirc", ".pgpass", ".git-credentials", ".htpasswd", "credentials",
     "credentials.json", "secrets.json", "secrets.yml", "secrets.yaml", "service-account.json")
)
# CI definitions run with the repository's secrets.
CI_DIRS = frozenset((".github", ".gitlab", ".circleci", ".buildkite"))
CI_FILES = frozenset(
    (".gitlab-ci.yml", ".travis.yml", ".drone.yml", "jenkinsfile", "azure-pipelines.yml",
     "bitbucket-pipelines.yml")
)


class WorkspaceError(Exception):
    """A tool call that can't be done. The message goes back to the model."""


@dataclass(frozen=True)
class Problem:
    """Something wrong with an edit. ``certain`` is False where the check itself
    could be mistaken, such as syntax newer than our TypeScript grammar."""

    text: str
    certain: bool


def _blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def _looks_secret(path: str) -> bool:
    name = PurePosixPath(path).name.lower()
    if name.startswith(".env"):
        return not name.endswith((".example", ".sample", ".template"))
    return (
        name in SECRET_NAMES
        or name.endswith(SECRET_SUFFIXES)
        or name.startswith(SECRET_PREFIXES)
    )


def check_writable(path: str) -> None:
    parts = path.split("/")
    if not path or path.startswith("/") or "\\" in path or any(p in ("", ".", "..") for p in parts):
        raise WorkspaceError(f"{path!r} is not a valid repository path")
    lowered = [p.lower() for p in parts]
    if ".git" in lowered or lowered[0] in CI_DIRS or lowered[-1] in CI_FILES:
        raise WorkspaceError("CI configuration and .git can't be changed here")
    if _looks_secret(path):
        raise WorkspaceError("secret files can't be changed here")


class Workspace:
    def __init__(
        self,
        files: dict[str, str],
        tree: dict[str, TreeEntry],
        parsed: dict[str, tuple[str, FileFacts]] | None = None,
    ):
        self._files = files
        self._tree = tree
        self._original: dict[str, str | None] = {}  # edited path -> content before (None: new)
        # Parsed files, reused between graphs (and, in evals, between commits).
        self._facts = {} if parsed is None else parsed
        self._graph: CodeGraph | None = None

    @classmethod
    def from_tarball(
        cls,
        data: bytes,
        tree: dict[str, TreeEntry],
        parsed: dict[str, tuple[str, FileFacts]] | None = None,
    ) -> Workspace:
        """Keep the readable text files whose bytes match the commit exactly.

        Checking each file's git hash matters because GitHub's tarballs apply
        ``export-subst``/``export-ignore``: committing an edited copy of a
        substituted file would silently corrupt it.
        """
        files: dict[str, str] = {}
        total = 0
        try:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
                for member in tar:
                    total += member.size
                    if total > MAX_TOTAL_BYTES:
                        raise GitHubError("this repository is too large for an automatic fix")
                    path = member.name.partition("/")[2]  # drop "owner-repo-sha/"
                    entry = tree.get(path)
                    if (
                        not member.isfile()
                        or entry is None
                        or entry.mode not in REGULAR_MODES
                        or member.size > MAX_FILE_BYTES
                        or _looks_secret(path)
                    ):
                        continue
                    handle = tar.extractfile(member)
                    raw = handle.read() if handle else b""
                    if b"\0" in raw or _blob_sha(raw) != entry.sha:
                        continue
                    try:
                        files[path] = raw.decode("utf-8")
                    except UnicodeDecodeError:
                        continue
        except (tarfile.TarError, EOFError, OSError, zlib.error) as e:
            raise GitHubError("GitHub sent an unreadable repository archive") from e
        return cls(files, tree, parsed)

    # ── reading ──
    def list_files(self, prefix: str) -> str:
        paths = sorted(p for p in self._files if p.startswith(prefix.removeprefix("./")))
        if not paths:
            return "(no files)"
        more = len(paths) - MAX_LISTED
        return "\n".join(paths[:MAX_LISTED]) + (f"\n... {more} more; narrow the prefix" if more > 0 else "")

    def search(self, text: str, prefix: str) -> str:
        """Case-insensitive substring search. Not regex: a hostile or careless
        pattern could otherwise hang the server."""
        needle = text.lower()
        if not needle.strip():
            raise WorkspaceError("search text is empty")
        hits: list[str] = []
        for path in sorted(p for p in self._files if p.startswith(prefix)):
            for number, line in enumerate(self._files[path].split("\n"), 1):
                if needle in line.lower():
                    hits.append(f"{path}:{number}: {line.strip()[:MAX_LINE_CHARS]}")
                    if len(hits) == MAX_HITS:
                        return "\n".join(hits) + "\n... more matches; narrow the search"
        return "\n".join(hits) or "(no matches)"

    def read(self, path: str, start_line: int) -> str:
        lines = self._get(path).split("\n")
        start = max(1, start_line)
        chunk = lines[start - 1 : start - 1 + MAX_READ_LINES]
        if not chunk:
            raise WorkspaceError(f"{path} has only {len(lines)} lines")
        shown: list[str] = []
        size = 0
        for n, line in enumerate(chunk, start):
            text = f"{n}\t{line}"
            if size + len(text) > MAX_READ_CHARS:
                if not shown:  # one enormous line, e.g. a minified bundle
                    shown.append(text[:MAX_READ_CHARS] + " ... line cut here")
                break
            shown.append(text)
            size += len(text)
        body = "\n".join(shown)
        end = start + len(shown) - 1
        return body + (f"\n... {len(lines) - end} more lines from {end + 1}" if end < len(lines) else "")

    # ── the code map ──
    @property
    def files(self) -> Mapping[str, str]:
        return MappingProxyType(self._files)

    def graph(self) -> CodeGraph:
        """The map of the code as edited so far."""
        if self._graph is None:
            self._graph = CodeGraph(self._files, self._facts)
        return self._graph

    def outline(self, path: str) -> str:
        self._get(path)
        graph = self.graph()
        facts = graph.facts.get(path)
        if facts is None:
            raise WorkspaceError(f"no map for {path}; only Python, TypeScript and JavaScript are mapped")
        defs = [f"  {d.line}-{d.end_line} {d.kind} {d.name}" for d in facts.definitions if d.kind != "variable"]
        parts = [
            "Defines:\n" + ("\n".join(defs[:MAX_LISTED]) or "  (nothing)"),
            "Imports from this repository:\n" + _bullets(graph.imported(path)),
            "Imported by:\n" + _bullets(graph.importers(path)),
        ]
        return "\n".join(parts)

    def usages(self, path: str, name: str) -> str:
        self._get(path)
        graph = self.graph()
        facts = graph.facts.get(path)
        if facts is None:
            raise WorkspaceError(f"no map for {path}; only Python, TypeScript and JavaScript are mapped")
        if not any(d.name == name for d in facts.definitions):
            near = [d.name for d in facts.definitions if d.name.endswith(f".{name}")]
            hint = f"; did you mean {', '.join(near[:5])}?" if near else "; see outline"
            raise WorkspaceError(f"{path} doesn't define {name!r}{hint}")
        certain, possible = graph.usages(path, name)

        def show(uses: list[tuple[str, int]]) -> str:
            rows = []
            for file, line in uses[:MAX_HITS]:
                inside = graph.enclosing(file, line)
                text = self._files[file].split("\n")[line - 1].strip()[:MAX_LINE_CHARS]
                rows.append(f"  {file}:{line}{f' in {inside}' if inside else ''}: {text}")
            if len(uses) > MAX_HITS:
                rows.append(f"  ... {len(uses) - MAX_HITS} more")
            return "\n".join(rows) or "  (none)"

        note = f"\n{graph.skipped} large files were not mapped." if graph.skipped else ""
        return (
            f"Uses of {name} from {path}:\n{show(certain)}\n"
            f"Same name on an object of unknown type, may be unrelated:\n{show(possible)}\n"
            "Not traced: names built from strings, and HTTP calls between services. "
            f"Use search_code for those.{note}"
        )

    def problems(self) -> list[Problem]:
        """What the edits broke: files that no longer parse, and uses of
        names that are gone. Problems that were already there don't count."""
        found = []
        changed = {c.path for c in self.changes()}
        for path in sorted(changed):
            before = self._original[path]
            problem = syntax_error(path, self._files[path])
            if problem and (before is None or not syntax_error(path, before)):
                found.append(Problem(f"{path}: {problem}", certain=path.endswith((".py", ".json"))))
        if changed:
            originals = {p: c for p, c in {**self._files, **self._original}.items() if c is not None}
            before_graph = CodeGraph(originals, dict(self._facts))
            # By name, not line: an edit moves the imports below it.
            known = {(b.importer, b.name, b.target) for b in before_graph.broken_references()}
            for b in sorted(self.graph().broken_references(), key=lambda b: (b.importer, b.line)):
                if (b.importer, b.name, b.target) not in known:
                    found.append(Problem(
                        f"{b.importer}:{b.line} uses {b.name!r} from {b.target}, which doesn't have it",
                        certain=False,
                    ))
        return found

    # ── editing ──
    def edit(self, path: str, old_text: str, new_text: str) -> str:
        check_writable(path)
        current = self._get(path)
        if not old_text:
            raise WorkspaceError("old_text is empty")
        count = current.count(old_text)
        if count != 1:
            raise WorkspaceError(
                f"old_text appears {count} times in {path}; it must match exactly once"
            )
        self._put(path, current.replace(old_text, new_text, 1))
        return f"edited {path}"

    def create(self, path: str, content: str) -> str:
        check_writable(path)
        if path in self._tree or path in self._files:
            raise WorkspaceError(f"{path} already exists; use edit_file")
        known = self._tree.keys() | self._files.keys()
        parents = {str(p) for p in PurePosixPath(path).parents}
        if parents & known or any(p.startswith(f"{path}/") for p in known):
            raise WorkspaceError(f"{path} clashes with an existing file or folder")
        self._put(path, content)
        return f"created {path}"

    def changes(self) -> list[FileChange]:
        return [
            FileChange(p, self._files[p], self._tree[p].mode if p in self._tree else "100644")
            for p, before in sorted(self._original.items())
            if self._files[p] != before  # an edit that was undone isn't a change
        ]

    def _get(self, path: str) -> str:
        if path in self._files:
            return self._files[path]
        if path in self._tree:
            raise WorkspaceError(f"{path} exists but can't be opened (binary, secret or too large)")
        raise WorkspaceError(f"{path} does not exist")

    def _put(self, path: str, content: str) -> None:
        if len(content.encode()) > MAX_FILE_BYTES:
            raise WorkspaceError("file is too large")
        if path not in self._original and len(self._original) >= MAX_CHANGED_FILES:
            raise WorkspaceError(f"a fix can touch at most {MAX_CHANGED_FILES} files")
        self._original.setdefault(path, self._files.get(path))
        self._files[path] = content
        self._graph = None


def _bullets(paths: list[str]) -> str:
    more = f"\n  ... {len(paths) - MAX_HITS} more" if len(paths) > MAX_HITS else ""
    return ("\n".join(f"  {p}" for p in paths[:MAX_HITS]) or "  (none)") + more
