"""Writes supabase/SCHEMA.md: the schema as it is after every migration.

    DATABASE_URL=postgresql://postgres@localhost:5432/postgres \
        python supabase/tests/schema_doc.py

The migrations say how the schema changed; this says what it is now. It is read
from Postgres's catalog after applying them all, so it can't disagree with the
SQL, and test_schema_doc.py fails when it is out of date.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import psycopg

OUT = Path(__file__).resolve().parent.parent / "SCHEMA.md"
REGENERATE = "DATABASE_URL=… python supabase/tests/schema_doc.py"

# Objects that pgvector and uuid-ossp put in the public schema aren't ours.
NOT_FROM_EXTENSION = "not exists (select 1 from pg_depend d where d.objid = {oid} and d.deptype = 'e')"


def render(db: psycopg.Connection) -> str:
    out = [
        "# Schema",
        "",
        "Every table, type and function in the `public` schema after all the migrations in",
        "[`migrations/`](migrations/) have run. Generated from the database by",
        f"`{REGENERATE}`; don't edit it by hand. Why the tables look like this is in",
        "[`DATABASE.md`](DATABASE.md).",
        "",
        "Contents: [types](#types) · [tables](#tables) · [functions](#functions)",
        "",
        "## Types",
        "",
    ]
    enums = db.execute(f"""
        select t.typname, string_agg(e.enumlabel, ', ' order by e.enumsortorder)
        from pg_type t join pg_enum e on e.enumtypid = t.oid
        where t.typnamespace = 'public'::regnamespace and {NOT_FROM_EXTENSION.format(oid="t.oid")}
        group by t.typname order by t.typname""").fetchall()
    out += [f"- `{name}`: {labels}" for name, labels in enums]

    tables = db.execute("""
        select c.oid, c.relname, c.relrowsecurity
        from pg_class c where c.relnamespace = 'public'::regnamespace and c.relkind = 'r'
        order by c.relname""").fetchall()
    out += ["", "## Tables", "", " · ".join(f"[`{name}`](#{name})" for _, name, _ in tables)]
    for oid, name, rls in tables:
        out += ["", f"### {name}", "", _access(db, oid, name, rls), ""]
        out += _columns(db, oid)
        out += _list("Constraints", db.execute("""
            select conname, pg_get_constraintdef(oid) from pg_constraint
            where conrelid = %s and contype <> 'n' order by contype, conname""", [oid]).fetchall())
        out += _list("Indexes", db.execute("""
            select i.relname, pg_get_indexdef(i.oid) from pg_index x join pg_class i on i.oid = x.indexrelid
            where x.indrelid = %s and not exists (select 1 from pg_constraint c where c.conindid = x.indexrelid)
            order by i.relname""", [oid]).fetchall(), strip=f" ON public.{name} USING")
        out += _list("Row-level security policies", db.execute("""
            select policyname, cmd || ' to ' || array_to_string(roles, ', ')
                   || coalesce(' using ' || qual, '') || coalesce(' with check ' || with_check, '')
            from pg_policies where schemaname = 'public' and tablename = %s
            order by policyname""", [name]).fetchall())
        out += _list("Triggers", db.execute("""
            select tgname, pg_get_triggerdef(oid) from pg_trigger
            where tgrelid = %s and not tgisinternal order by tgname""", [oid]).fetchall())

    out += ["", "## Functions", "",
            "Only the backend (`service_role`) can call a function unless it says otherwise.", ""]
    functions = db.execute(f"""
        select p.oid, p.proname, pg_get_function_identity_arguments(p.oid), pg_get_function_result(p.oid),
               p.prosecdef, p.prokind
        from pg_proc p where p.pronamespace = 'public'::regnamespace
          and {NOT_FROM_EXTENSION.format(oid="p.oid")}
        order by p.proname, 3""").fetchall()
    for oid, name, args, result, definer, kind in functions:
        callers = [r for r in ("anon", "authenticated") if _can(db, "function", r, oid, "execute")]
        notes = [*(["security definer"] if definer else []),
                 *([f"callable by {', '.join(callers)}"] if callers else [])]
        returns = "procedure" if kind == "p" else f"returns `{result}`"
        out.append(f"- `{name}({args})` {returns}" + (f" ({'; '.join(notes)})" if notes else ""))
    return "\n".join(out) + "\n"


def _access(db: psycopg.Connection, oid: int, name: str, rls: bool) -> str:
    realtime = db.execute("select 1 from pg_publication_tables where pubname = 'supabase_realtime' "
                          "and schemaname = 'public' and tablename = %s", [name]).fetchone()
    parts = [f"RLS {'on' if rls else 'OFF'}", f"Realtime {'yes' if realtime else 'no'}"]
    for role in ("anon", "authenticated"):
        rights = [p for p in ("select", "insert", "update", "delete") if _can(db, "table", role, oid, p)]
        parts.append(f"`{role}` may {', '.join(rights) if rights else 'do nothing'}")
    return " · ".join(parts)


def _can(db: psycopg.Connection, kind: str, role: str, oid: int, privilege: str) -> bool:
    return db.execute(f"select has_{kind}_privilege(%s, %s::oid, %s)", [role, oid, privilege]).fetchone()[0]


def _columns(db: psycopg.Connection, oid: int) -> list[str]:
    rows = db.execute("""
        select a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull,
               pg_get_expr(d.adbin, d.adrelid), a.attgenerated
        from pg_attribute a left join pg_attrdef d on d.adrelid = a.attrelid and d.adnum = a.attnum
        where a.attrelid = %s and a.attnum > 0 and not a.attisdropped order by a.attnum""", [oid]).fetchall()
    lines = ["| Column | Type | Default |", "|---|---|---|"]
    for col, typ, not_null, default, generated in rows:
        shown = f"generated: `{default}`" if generated and default else f"`{default}`" if default else ""
        shown = shown.replace("|", "\\|")  # a | inside a table cell ends the cell
        lines.append(f"| `{col}` | `{typ}`{' not null' if not_null else ''} | {shown} |")
    return lines


def _list(title: str, rows: list[tuple[str, str]], strip: str = "") -> list[str]:
    if not rows:
        return []
    items = []
    for name, definition in rows:
        if strip and strip in definition:
            definition = definition.split(strip, 1)[1].strip()
        definition = " ".join(definition.split())  # one line, however Postgres laid it out
        items.append(f"- `{name}`: `{definition}`")
    return ["", f"{title}:", "", *items]


if __name__ == "__main__":
    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.exit(f"Set DATABASE_URL to a Postgres superuser with pgvector, e.g.\n  {REGENERATE}")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from scratch_db import scratch_db

    with scratch_db(url) as conn:
        OUT.write_text(render(conn))
    print(f"wrote {OUT}")
