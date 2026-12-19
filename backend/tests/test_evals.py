"""The accuracy tests pick sensible cases and score them correctly."""
from __future__ import annotations

import asyncio
import subprocess

import pytest

from evals import fixes, history
from services import code_agent
from tests.fakes import FakeClaude


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", tmp_path, "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)

    def commit(message, **files):
        for name, text in files.items():
            (tmp_path / f"{name}.py").write_text(text)
        git("add", "-A")
        git("commit", "-m", message)

    git("init", "-b", "main")
    commit("start", app="x = 1\n", test_app="")
    commit("Fix wrong x", app="x = 2\n", test_app="assert True\n")
    commit("Add a feature", app="x = 3\n")
    commit("Fix missing file", new="y = 1\n")  # nothing existing to locate
    commit("Fix test only", test_app="pass\n")
    return tmp_path


def test_cases_are_fixes_to_existing_source_files(repo):
    (case,) = history.cases(repo, 10)
    assert case.title == "Fix wrong x" and case.files == {"app.py"}
    assert history.workspace_before(repo, case).files["app.py"] == "x = 1\n"


def test_cases_wait_for_budget_instead_of_being_dropped(repo, monkeypatch):
    async def cheap(_repo, case, *, max_usd):
        await asyncio.sleep(0)
        return fixes.Result(case, frozenset(case.files), 0.3)

    monkeypatch.setattr(fixes, "replay", cheap)
    chosen = history.cases(repo, 1) * 10
    assert len(asyncio.run(fixes.run(repo, chosen, max_usd=5, per_fix=2))) == 10  # $0.30 each
    assert len(asyncio.run(fixes.run(repo, chosen, max_usd=3, per_fix=2))) == 4  # then under $2 is left
    assert asyncio.run(fixes.run(repo, chosen, max_usd=1, per_fix=2)) == []


def test_replay_scores_the_files_claude_changed(repo, monkeypatch):
    edit = ("edit_file", {"path": "app.py", "old_text": "x = 1", "new_text": "x = 2"})
    done = ("finish", {"outcome": "fixed", "summary": "s", "how_to_verify": "v"})
    claude = FakeClaude([edit], [done])
    monkeypatch.setattr(code_agent, "make_client", claude.client)
    result = asyncio.run(fixes.replay(repo, history.cases(repo, 1)[0], max_usd=1))
    assert result.edited == {"app.py"} and result.found_any and result.found_all and result.cost > 0
    assert "app.py" not in claude.requests[0]["messages"][0]["content"]  # the answer isn't given away
