# Supabase Setup

This directory contains the Project Brain Supabase schema.

## Files

- `DATABASE.md`: plain-English schema guide and ERD.
- `migration_to_v2.sql`: base schema (tables, enums, indexes, RLS, grants, `search_context`).
- `migrations/`: incremental migrations, applied after the base schema in filename order:
  - `20260509203000_finalize_v2_schema.sql`: one-active-run index, grants
  - `20260510120000_add_generation_run_progress.sql`: `generation_runs.progress` (live trace)
  - `20260510130000_add_ingest_run_kind.sql`: `run_kind` enum; active-run index includes `kind`
  - `20260510140000_add_meetings_to_realtime.sql`: `meetings` in the Realtime publication
  - `20261130120000_search_context_use_hnsw.sql`: `search_context` rewritten so HNSW indexes are used
  - `20261130120100_append_generation_run_event.sql`: atomic progress-event append
  - `20261130120200_project_context_ts_from_source.sql`: `ts` = document modified time (+ backfill, index)
  - `20261130120300_generated_actions_claimed_at.sql`: claim timestamp so abandoned executions can be released (required by the backend)

The HNSW rewrite needs **pgvector 0.8+** (iterative index scans keep the per-project filter from starving results). On older pgvector it leaves the exact-scan function in place and raises a notice; upgrade the extension and re-run it.

## Deploy

In the Supabase SQL editor, run `migration_to_v2.sql`, then each file in `migrations/` in order. All migrations are idempotent (`create or replace`, `if not exists`).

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

The v2 schema enables RLS. It allows anonymous reads for the demo UI and anonymous inserts only into `meeting_notes` and `meeting_transcript_chunks`.

`meetingId` in frontend code means the internal Supabase `meetings.id`, not a Google Meet identifier.
