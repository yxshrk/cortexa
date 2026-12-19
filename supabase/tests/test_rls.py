"""Who can see and do what, on a real Postgres (see conftest.py)."""
from __future__ import annotations

from uuid import uuid4

import pytest

psycopg = pytest.importorskip("psycopg")

READABLE = ["projects", "meetings", "meeting_notes", "meeting_transcript_chunks", "project_context",
            "knowledge_documents", "plan_items", "generated_actions", "generation_runs",
            "plan_item_sources"]
BACKEND_ONLY = ["github_accounts", "github_repo_grants", "project_repositories", "fix_jobs", "document_chunks"]


@pytest.mark.parametrize("table", READABLE)
def test_member_sees_only_their_own_project(world, table):
    total = world.db.execute(f"select count(*) from {table}").fetchone()[0]
    assert total == 2
    assert world.run("authenticated", world.alice, f"select count(*) from {table}") == [(1,)]
    assert world.run("authenticated", uuid4(), f"select count(*) from {table}") == [(0,)]


@pytest.mark.parametrize("table", READABLE + BACKEND_ONLY + ["project_members"])
def test_anon_can_read_nothing(world, table):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        world.run("anon", None, f"select * from {table}")


@pytest.mark.parametrize("table", BACKEND_ONLY)
def test_github_tables_are_backend_only(world, table):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        world.run("authenticated", world.alice, f"select * from {table}")


NOTE = "insert into meeting_notes (project_id, meeting_id, type, text) values (%s,%s,'fyi','n')"


def test_member_can_add_notes_to_their_meeting_only(world):
    with world.db.transaction(force_rollback=True):
        world.run("authenticated", world.alice, NOTE, [world.a, world.a_meeting])
    for params in ([world.b, world.b_meeting], [world.a, world.b_meeting]):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            world.run("authenticated", world.alice, NOTE, params)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        world.run("authenticated", world.alice,
                  "insert into meeting_transcript_chunks (meeting_id, text) values (%s,'n')", [world.b_meeting])


@pytest.mark.parametrize("sql", [
    "update generated_actions set status = 'executed'",
    "insert into project_members (project_id, user_id) select id, auth.uid() from projects",
    "select * from create_project('mine', auth.uid())",
    "select * from search_project(gen_random_uuid(), null, 'x', 1)",
    "select save_document('{}', '[]')",
    "select save_plan(gen_random_uuid(), now()::date, '{}', '[]')",
    "select enqueue_fix(gen_random_uuid(), auth.uid(), 2, 1, 1)",
    "select * from claim_fix_job(60, 2)",
    "select save_fix_job(gen_random_uuid(), gen_random_uuid(), 60)",
    "insert into plan_item_sources (project_id, plan_item_id) select project_id, id from plan_items",
])
def test_browser_cannot_do_backend_only_things(world, sql):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        world.run("authenticated", world.alice, sql)
