# Supabase Setup

This directory contains the Cortexa schema.

## Files

- `DATABASE.md`: plain-English schema guide and ERD.
- `migration_to_v2.sql`: base schema (tables, enums, indexes, RLS, grants, `search_context`).
- `migrations/`: incremental migrations, applied after the base schema in filename order:
  - `20260509203000_finalize_v2_schema.sql`: one-active-run index, grants
  - `20260510120000_add_generation_run_progress.sql`: `generation_runs.progress` (live trace)
  - `20260510130000_add_ingest_run_kind.sql`: `run_kind` enum; active-run index includes `kind`
  - `20260510140000_add_meetings_to_realtime.sql`: `meetings` in the Realtime publication
  - `20261130120000_search_context_use_hnsw.sql`: an earlier attempt to use the HNSW indexes, replaced below
  - `20261130120100_append_generation_run_event.sql`: atomic progress-event append
  - `20261130120200_project_context_ts_from_source.sql`: `ts` = document modified time (+ backfill, index)
  - `20261130120300_generated_actions_claimed_at.sql`: claim timestamp so abandoned executions can be released (required by the backend)
  - `20261218090000_project_members_and_rls.sql`: project membership; members read their own projects, anon reads nothing
  - `20261218090100_github_integration.sql`: GitHub accounts, repo grants and links; `error`, `progress` and `executed_by` on actions
  - `20261219090000_fix_jobs.sql`: the queue of code fixes and its functions; check results on actions
  - `20261219090100_plan_item_sources.sql`: which notes and documents a plan item came from
  - `20261220090000_document_chunks.sql`: documents split into passages; `search_project` (vectors and keywords) and `save_document`
  - `20261220090100_save_plan.sql`: `save_plan`, which replaces a plan in one transaction
- `tests/`: applies all of the above to a real Postgres and checks who can see what, that search is right and uses its index, that plans and documents are saved whole, and that the fix queue holds up under concurrency and crashes

Search needs **pgvector 0.8+** (iterative index scans keep the per-project filter from starving results). On an older version the migration stops and says how to upgrade.

After `20261220090000`, existing documents stay searchable by their old embedding. The next sync splits them into passages.

## Deploy

In the Supabase SQL editor, run `migration_to_v2.sql`, then each file in `migrations/` in order. Run each file once. If one fails part way, those from `20261218` on can be run again; tests check this.

## Required Environment

Frontend:

```bash
NEXT_PUBLIC_SUPABASE_URL=
NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY=
```

FastAPI/backend:

```bash
SUPABASE_URL=
SUPABASE_SERVICE_ROLE_KEY=
```

Do not expose `SUPABASE_SERVICE_ROLE_KEY` to browser code.

## Realtime

The v2 schema adds these tables to `supabase_realtime`:

- `meeting_notes`
- `meeting_transcript_chunks`
- `project_context`
- `knowledge_documents`
- `plan_items`
- `generated_actions`
- `generation_runs`

## RLS

- **anon** (signed out) can do nothing.
- **authenticated** can read the projects they are members of, and everything in them. They can insert only into `meeting_notes` and `meeting_transcript_chunks`, for meetings in those projects.
- **service_role** (the backend) bypasses RLS and checks membership itself.
- `document_chunks`, the fix queue and the GitHub tables are backend-only.

`meetingId` in frontend code means the internal Supabase `meetings.id`, not a Google Meet identifier.

### Claiming existing projects

Projects created before logins existed have no members, so nobody can see them. Sign in once so your user exists, then run this in the SQL editor:

```sql
insert into project_members (project_id, user_id, role)
select p.id, u.id, 'owner'
from projects p, auth.users u
where u.email = 'you@example.com'
  and not exists (select 1 from project_members m where m.project_id = p.id);
```

This also applies after `python data/seed.py`, which creates the demo project without a member.

### Adding a teammate

They sign in once, then:

```sql
insert into project_members (project_id, user_id)
select '<project id>', id from auth.users where email = 'teammate@example.com';
```

## Tests

```bash
DATABASE_URL=postgresql://postgres@localhost:5432/postgres pytest supabase/tests
```

Needs a Postgres server with pgvector. The tests create and drop their own database.
