"""A throwaway database with the whole schema, on any Postgres with pgvector."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg

SUPABASE = Path(__file__).resolve().parent.parent
RERUNNABLE_FROM = "20261218"  # older migrations were written to run once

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


@contextmanager
def scratch_db(url: str) -> Iterator[psycopg.Connection]:
    """Creates a database, applies every migration, and drops it afterwards.
    Nothing in ``url``'s own database is touched."""
    name = f"cortexa_test_{uuid4().hex}"
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(f"create database {name}")
        try:
            with psycopg.connect(url, dbname=name, autocommit=True) as conn:
                conn.execute(SUPABASE_STUB)
                conn.execute((SUPABASE / "migration_to_v2.sql").read_text())
                for path in sorted((SUPABASE / "migrations").glob("*.sql")):
                    conn.execute(path.read_text())
                    if path.name >= RERUNNABLE_FROM:  # e.g. after a half-finished first try
                        conn.execute(path.read_text())
                yield conn
        finally:
            admin.execute(f"drop database {name} with (force)")
