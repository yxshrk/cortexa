"""Shared fixtures.

The backend talks to Postgres through supabase-py's fluent PostgREST builder
(``sb.table(t).select(...).eq(...).execute()``). ``FakeSupabase`` implements
the subset of that surface the app uses, over in-memory lists, so tests run the
real router and pipeline code without a database or network.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import pytest
from supabase_auth.errors import AuthInvalidJwtError

from tests import fake_queue, fake_store

# Settings are read (and lru_cached) on first use; set required vars up front.
os.environ.setdefault("SUPABASE_URL", "https://example.supabase.co")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-service-role")
os.environ.setdefault("OPENAI_KEY", "sk-test")

# Two signed-in users. u1 is a member of project p1; u2 is a member of nothing.
USERS = {
    "u1-token": {"sub": "u1", "role": "authenticated", "email": "u1@example.com"},
    "u2-token": {"sub": "u2", "role": "authenticated", "email": "u2@example.com"},
    "anon-key": {"role": "anon"},
}
AUTH = {"Authorization": "Bearer u1-token"}
OUTSIDER = {"Authorization": "Bearer u2-token"}


class _Result:
    def __init__(self, data: list[dict[str, Any]]):
        self.data = data


class _Query:
    def __init__(self, db: FakeSupabase, table: str):
        self._db = db
        self._table = table
        self._op = "select"
        self._payload: Any = None
        self._on_conflict: list[str] = []
        self._filters: list[Callable[[dict[str, Any]], bool]] = []
        self._limit: int | None = None
        self._offset = 0
        self._cols = ["*"]
        self._order: tuple[str, bool] | None = None

    # ── operations ──
    def select(self, cols: str = "*") -> _Query:
        self._cols = [c.strip() for c in cols.split(",")]
        return self

    def insert(self, payload: Any) -> _Query:
        self._op, self._payload = "insert", payload
        return self

    def upsert(self, payload: Any, on_conflict: str = "") -> _Query:
        self._op, self._payload = "upsert", payload
        self._on_conflict = [c.strip() for c in on_conflict.split(",") if c.strip()]
        return self

    def update(self, fields: dict[str, Any]) -> _Query:
        self._op, self._payload = "update", fields
        return self

    def delete(self) -> _Query:
        self._op = "delete"
        return self

    # ── filters ──
    def eq(self, col: str, val: Any) -> _Query:
        self._filters.append(lambda r: r.get(col) == val)
        return self

    def in_(self, col: str, vals: list[Any]) -> _Query:
        self._filters.append(lambda r: r.get(col) in vals)
        return self

    def lt(self, col: str, val: Any) -> _Query:
        self._filters.append(lambda r: r.get(col) is not None and r.get(col) < val)
        return self

    def gte(self, col: str, val: Any) -> _Query:
        self._filters.append(lambda r: r.get(col) is not None and r.get(col) >= val)
        return self

    def is_(self, col: str, val: str) -> _Query:
        assert val == "null"
        self._filters.append(lambda r: r.get(col) is None)
        return self

    def order(self, col: str, desc: bool = False) -> _Query:
        self._order = (col, desc)
        return self

    def range(self, start: int, end: int) -> _Query:
        self._offset, self._limit = start, end - start + 1
        return self

    def limit(self, n: int) -> _Query:
        self._limit = n
        return self

    # ── execution ──
    def execute(self) -> _Result:
        db = self._db
        rows = db.tables.setdefault(self._table, [])
        if self._op in ("insert", "upsert"):
            payloads = self._payload if isinstance(self._payload, list) else [self._payload]
            out = []
            for p in payloads:
                if self._op == "upsert" and self._on_conflict:
                    match = next(
                        (r for r in rows if all(r.get(c) == p.get(c) for c in self._on_conflict)),
                        None,
                    )
                    if match is not None:
                        match.update(p)
                        out.append(dict(match))
                        continue
                row = {"id": str(uuid4()), **p}
                for check in db.insert_checks:
                    check(self._table, row, rows)
                rows.append(row)
                out.append(dict(row))
            return _Result(out)

        matched = [r for r in rows if all(f(r) for f in self._filters)]
        if self._op == "update":
            for r in matched:
                r.update(self._payload)
            return _Result([dict(r) for r in matched])
        if self._op == "delete":
            db.tables[self._table] = [r for r in rows if r not in matched]
            return _Result([dict(r) for r in matched])
        if self._order:
            col, desc = self._order
            matched.sort(key=lambda r: (r.get(col) is not None, r.get(col) or ""), reverse=desc)
        matched = matched[self._offset :][: self._limit]
        if self._cols == ["*"]:
            return _Result([dict(r) for r in matched])
        # Like PostgREST: only what was asked for, and null for unset columns.
        return _Result([{c: r.get(c) for c in self._cols} for r in matched])


class _Rpc:
    def __init__(self, fn: Callable[[dict[str, Any]], Any] | None, name: str, params: dict):
        self._fn, self._name, self._params = fn, name, params

    def execute(self) -> _Result:
        if self._fn is None:
            raise RuntimeError(f"PGRST202 Could not find the function public.{self._name}")
        return _Result(self._fn(self._params))


class _Auth:
    def get_claims(self, jwt: str) -> dict[str, Any]:
        if jwt not in USERS:
            raise AuthInvalidJwtError("Invalid JWT signature")
        return {"claims": USERS[jwt]}


class FakeSupabase:
    def __init__(self) -> None:
        self.auth = _Auth()
        self.tables: dict[str, list[dict[str, Any]]] = {}
        self.rpcs: dict[str, Callable[[dict[str, Any]], Any]] = {}
        self.rpcs["append_generation_run_event"] = self._append_event
        # Callables (table, new_row, existing_rows) that may raise to emulate
        # database constraints such as partial unique indexes.
        self.insert_checks: list[Callable[[str, dict, list[dict]], None]] = []

    def table(self, name: str) -> _Query:
        return _Query(self, name)

    def _append_event(self, p: dict[str, Any]) -> list:
        """Like the SQL function: append to a run's progress, keeping the newest."""
        for run in self.tables.get("generation_runs", []):
            if run["id"] == p["p_run_id"]:
                run["progress"] = [*(run.get("progress") or []), p["p_event"]][-p["p_max_events"]:]
        return []

    def rpc(self, name: str, params: dict[str, Any]) -> _Rpc:
        return _Rpc(self.rpcs.get(name), name, params)


def one_active_run_per_window(table: str, row: dict, existing: list[dict]) -> None:
    """Emulates generation_runs_one_active_uniq."""
    if table != "generation_runs" or row.get("status") not in ("queued", "running"):
        return
    key = (row.get("project_id"), row.get("week_start"), row.get("kind", "plan"))
    for r in existing:
        if r.get("status") in ("queued", "running") and (
            r.get("project_id"),
            r.get("week_start"),
            r.get("kind", "plan"),
        ) == key:
            raise RuntimeError(
                "{'code': '23505', 'message': 'duplicate key value violates unique "
                "constraint \"generation_runs_one_active_uniq\"'}"
            )


@pytest.fixture
def sb() -> FakeSupabase:
    fake = FakeSupabase()
    fake.insert_checks.append(one_active_run_per_window)
    fake_queue.install(fake)
    fake_store.install(fake)
    fake.tables["projects"] = [{"id": "p1", "name": "P1"}]
    fake.tables["project_members"] = [{"project_id": "p1", "user_id": "u1"}]
    return fake
