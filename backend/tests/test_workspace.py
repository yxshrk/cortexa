"""The in-memory repo copy: what the agent can see, and what it can't touch."""
from __future__ import annotations

import pytest

from services import workspace
from services.github_app import GitHubError, TreeEntry
from services.workspace import Workspace, WorkspaceError
from tests.fakes import blob_sha, make_tarball


def build(files: dict[str, bytes], **modes: str) -> Workspace:
    tree = {p: TreeEntry(blob_sha(c), modes.get(p, "100644")) for p, c in files.items()}
    return Workspace.from_tarball(make_tarball(files), tree)


@pytest.fixture
def ws():
    return build({"app/a.py": b"x = 1\ny = 2\n", "app/b.py": b"x = 1\nx = 1\n",
                  ".env": b"SECRET=1", "logo.png": b"\x89\0\0", "latin.txt": b"\xff\xfe"})


def test_secrets_and_binaries_are_never_shown(ws):
    assert ws.list_files("") == "app/a.py\napp/b.py"
    assert ws.search("secret", "") == "(no matches)"
    with pytest.raises(WorkspaceError, match="can't be opened"):
        ws.read(".env", 1)


def test_files_that_differ_from_the_commit_are_left_out():
    # GitHub rewrites export-subst files inside tarballs.
    ws = Workspace.from_tarball(
        make_tarball({"version.py": b"v = 'abc123'"}),
        {"version.py": TreeEntry(blob_sha(b"v = '$Format:%h$'"), "100644")},
    )
    assert ws.list_files("") == "(no files)"
    with pytest.raises(WorkspaceError, match="already exists"):
        ws.create("version.py", "clobbered")


def test_edit_must_match_exactly_once(ws):
    for path, old in (("app/b.py", "x = 1"), ("app/a.py", "nope"), ("app/a.py", "")):
        with pytest.raises(WorkspaceError):
            ws.edit(path, old, "z")
    assert ws.changes() == []
    ws.edit("app/a.py", "y = 2", "y = 3")
    assert [(c.path, c.content) for c in ws.changes()] == [("app/a.py", "x = 1\ny = 3\n")]


def test_crlf_line_endings_survive():
    ws = build({"a.txt": b"one\r\ntwo\r\n"})
    ws.edit("a.txt", "two", "2")
    assert ws.changes()[0].content == "one\r\n2\r\n"


@pytest.mark.parametrize("path", [
    "../x", "/etc/passwd", "a/../../x", "a//b", "", "a\\b", ".git/config", "sub/.GIT/hooks/x",
    ".github/workflows/ci.yml", ".GitHub/workflows/ci.yml", ".env", "conf/.env.local", "deploy/id_rsa", "k.pem",
    ".circleci/config.yml", ".gitlab-ci.yml", "Jenkinsfile", ".npmrc", "gcp/credentials.json", "prod.tfstate",
    "app/a.py/x", "app",
])
def test_unsafe_paths_cannot_be_written(ws, path):
    with pytest.raises(WorkspaceError):
        ws.create(path, "x")


def test_limits(ws, monkeypatch):
    monkeypatch.setattr(workspace, "MAX_CHANGED_FILES", 2)
    ws.create("one", "1")
    ws.create("two", "2")
    ws.edit("one", "1", "11")  # already counted
    with pytest.raises(WorkspaceError, match="at most 2"):
        ws.create("three", "3")
    monkeypatch.setattr(workspace, "MAX_TOTAL_BYTES", 3)
    with pytest.raises(GitHubError, match="too large"):
        build({"a": b"1234"})


def test_long_files_are_read_in_pages(monkeypatch):
    monkeypatch.setattr(workspace, "MAX_READ_LINES", 2)
    ws = build({"a": b"1\n2\n3"})
    assert ws.read("a", 1) == "1\t1\n2\t2\n... 1 more lines from 3"
    assert ws.read("a", 3) == "3\t3"
    with pytest.raises(WorkspaceError, match="only 3 lines"):
        ws.read("a", 9)


def test_reads_are_capped_in_size(monkeypatch):
    monkeypatch.setattr(workspace, "MAX_READ_CHARS", 10)
    ws = build({"min.js": b"x" * 900, "a": b"12345\n12345\n12345"})
    assert ws.read("min.js", 1) == "1\txxxxxxxx ... line cut here"
    assert ws.read("a", 1) == "1\t12345\n... 2 more lines from 2"


def test_edits_that_change_nothing_are_not_changes(ws):
    ws.edit("app/a.py", "x = 1", "x = 1")
    assert ws.changes() == []
    ws.edit("app/a.py", "x = 1", "x = 9")
    ws.edit("app/a.py", "x = 9", "x = 1")
    assert ws.changes() == []
