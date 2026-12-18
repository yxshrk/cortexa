"""Applies every migration to a real Postgres and checks who can see what.

    DATABASE_URL=postgresql://postgres:postgres@localhost:5432/postgres \
        pytest supabase/tests

Needs a superuser on a server with pgvector. Runs in a database it creates and
drops, so nothing in DATABASE_URL's own database is touched. Skipped when
DATABASE_URL is unset.
"""
from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import pytest

psycopg = pytest.importorskip("psycopg")
URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="DATABASE_URL not set")
SUPABASE = Path(__file__).resolve().parent.parent

# The parts of a Supabase project the migrations rely on.
SUPABASE_STUB = """
do $$ begin create role anon;          exception when duplicate_object then null; end $$;
do $$ begin create role authenticated; exception when duplicate_object then null; end $$;
do $$ begin create role service_role bypassrls; exception when duplicate_object then null; end $$;
create schema if not exists auth;
create schema if not exists extensions;
grant usage on schema auth, public to anon, authenticated, service_role;
create table if not exists auth.users (id uuid primary key);
create or replace function auth.uid() returns uuid language sql stable
  as $f$ select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $f$;
drop publication if exists supabase_realtime;
create publication supabase_realtime;
"""

READABLE = ["projects", "meetings", "meeting_notes", "meeting_transcript_chunks", "project_context",
            "knowledge_documents", "plan_items", "generated_actions", "generation_runs"]
BACKEND_ONLY = ["github_accounts", "github_repo_grants", "project_repositories"]


@pytest.fixture(scope="module")
def db():
    name = f"cortexa_test_{uuid4().hex}"
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute(f"create database {name}")
        try:
            yield from _migrated(name)
        finally:
            admin.execute(f"drop database {name} with (force)")


def _migrated(name):
    with psycopg.connect(URL, dbname=name, autocommit=True) as conn:
        conn.execute(SUPABASE_STUB)
        conn.execute((SUPABASE / "migration_to_v2.sql").read_text())
        migrations = sorted((SUPABASE / "migrations").glob("*.sql"))
        for path in migrations:
            conn.execute(path.read_text())
        for path in migrations[-2:]:  # the new ones must be safe to re-run
            conn.execute(path.read_text())
        yield conn


class World:
    """Two users with one fully populated project each."""

    def __init__(self, db):
        self.db = db
        self.alice, self.bob = uuid4(), uuid4()
        for user in (self.alice, self.bob):
            db.execute("insert into auth.users values (%s)", [user])
        self.a, self.a_meeting = self._project(self.alice)
        self.b, self.b_meeting = self._project(self.bob)

    def _project(self, owner):
        db = self.db
        pid = db.execute("select id from create_project('p', %s)", [owner]).fetchone()[0]
        mid = db.execute("insert into meetings (project_id) values (%s) returning id", [pid]).fetchone()[0]
        db.execute("insert into meeting_notes (project_id, meeting_id, type, text) values (%s,%s,'fyi','x')", [pid, mid])
        db.execute("insert into meeting_transcript_chunks (meeting_id, text) values (%s,'x')", [mid])
        db.execute("insert into project_context (project_id, source) values (%s,'slack')", [pid])
        db.execute("insert into knowledge_documents (project_id, week_start, week_end) values (%s,now(),now())", [pid])
        db.execute("insert into plan_items (project_id, category, title) values (%s,'bug_fix','x')", [pid])
        db.execute("insert into generated_actions (project_id, action_type) values (%s,'github_pr')", [pid])
        db.execute("insert into generation_runs (project_id, week_start) values (%s,now())", [pid])
        return pid, mid

    def run(self, role, user, sql, params=()):
        with self.db.transaction():
            self.db.execute("select set_config('request.jwt.claim.sub', %s, true)", [str(user or "")])
            self.db.execute(f"set local role {role}")
            cur = self.db.execute(sql, params)
            return cur.fetchall() if cur.description else None


@pytest.fixture(scope="module")
def world(db):
    return World(db)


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
    "select * from search_context(gen_random_uuid(), null, 1)",
])
def test_browser_cannot_do_backend_only_things(world, sql):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        world.run("authenticated", world.alice, sql)
