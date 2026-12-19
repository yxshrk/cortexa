"""Applies every migration to a real Postgres.

    DATABASE_URL=postgresql://postgres@localhost:5432/postgres \
        pytest supabase/tests

Needs a superuser on a server with pgvector. Runs in a database it creates and
drops, so nothing in DATABASE_URL's own database is touched. Skipped when
DATABASE_URL is unset.
"""
from __future__ import annotations

import os
from uuid import uuid4

import pytest

psycopg = pytest.importorskip("psycopg")
URL = os.environ.get("DATABASE_URL")

@pytest.fixture(scope="module")
def db():
    if not URL:
        pytest.skip("DATABASE_URL not set")
    from scratch_db import scratch_db

    with scratch_db(URL) as conn:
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
        db.execute("insert into plan_item_sources (project_id, plan_item_id, meeting_note_id) "
                   "select %s, i.id, n.id from plan_items i, meeting_notes n "
                   "where i.project_id = %s and n.project_id = %s", [pid, pid, pid])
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
