# Schema

Every table, type and function in the `public` schema after all the migrations in
[`migrations/`](migrations/) have run. Generated from the database by
`DATABASE_URL=… python supabase/tests/schema_doc.py`; don't edit it by hand. Why the tables look like this is in
[`DATABASE.md`](DATABASE.md).

Contents: [types](#types) · [tables](#tables) · [functions](#functions)

## Types

- `action_status`: draft, executing, executed, failed
- `action_type`: linear_ticket, github_pr, devin_handoff
- `context_source`: slack, drive, notion, gmail
- `kdoc_status`: generating, ready, error
- `meeting_note_type`: decision, action_item, blocker, mention, fyi
- `meeting_status`: live, ended
- `plan_item_category`: bug_fix, new_feature, maintenance
- `project_role`: owner, member
- `run_kind`: plan, ingest
- `run_status`: queued, running, ready, error

## Tables

[`document_chunks`](#document_chunks) · [`fix_jobs`](#fix_jobs) · [`generated_actions`](#generated_actions) · [`generation_runs`](#generation_runs) · [`github_accounts`](#github_accounts) · [`github_repo_grants`](#github_repo_grants) · [`knowledge_documents`](#knowledge_documents) · [`meeting_notes`](#meeting_notes) · [`meeting_transcript_chunks`](#meeting_transcript_chunks) · [`meetings`](#meetings) · [`plan_item_sources`](#plan_item_sources) · [`plan_items`](#plan_items) · [`project_context`](#project_context) · [`project_members`](#project_members) · [`project_repositories`](#project_repositories) · [`projects`](#projects)

### document_chunks

RLS on · Realtime no · `anon` may do nothing · `authenticated` may do nothing

| Column | Type | Default |
|---|---|---|
| `id` | `uuid` not null | `gen_random_uuid()` |
| `project_id` | `uuid` not null |  |
| `document_id` | `uuid` not null |  |
| `position` | `integer` not null |  |
| `title` | `text` not null | `''::text` |
| `text` | `text` not null |  |
| `embedding` | `vector(1536)` |  |

Constraints:

- `document_chunks_document_id_fkey`: `FOREIGN KEY (document_id) REFERENCES project_context(id) ON DELETE CASCADE`
- `document_chunks_project_id_fkey`: `FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE`
- `document_chunks_pkey`: `PRIMARY KEY (id)`
- `document_chunks_document_id_position_key`: `UNIQUE (document_id, "position")`

Indexes:

- `document_chunks_embedding_idx`: `hnsw (embedding vector_cosine_ops)`
- `document_chunks_project_idx`: `btree (project_id)`
- `document_chunks_words_idx`: `gin (to_tsvector('english'::regconfig, ((title || ' '::text) || text)))`

### fix_jobs

RLS on · Realtime no · `anon` may do nothing · `authenticated` may do nothing

| Column | Type | Default |
|---|---|---|
| `id` | `uuid` not null | `gen_random_uuid()` |
| `action_id` | `uuid` |  |
| `user_id` | `uuid` not null |  |
| `status` | `text` not null | `'queued'::text` |
| `stage` | `text` not null | `'write'::text` |
| `run_at` | `timestamp with time zone` not null | `now()` |
| `lease` | `uuid` |  |
| `lease_until` | `timestamp with time zone` |  |
| `crashes` | `integer` not null | `0` |
| `cost_usd` | `numeric(10,4)` not null | `0` |
| `branch` | `text` |  |
| `pr_number` | `integer` |  |
| `base_sha` | `text` |  |
| `head_sha` | `text` |  |
| `pushed_at` | `timestamp with time zone` |  |
| `repairs` | `integer` not null | `0` |
| `created_at` | `timestamp with time zone` not null | `now()` |
| `finished_at` | `timestamp with time zone` |  |

Constraints:

- `fix_jobs_stage_check`: `CHECK ((stage = ANY (ARRAY['write'::text, 'ci'::text])))`
- `fix_jobs_status_check`: `CHECK ((status = ANY (ARRAY['queued'::text, 'running'::text, 'done'::text, 'failed'::text])))`
- `fix_jobs_action_id_fkey`: `FOREIGN KEY (action_id) REFERENCES generated_actions(id) ON DELETE SET NULL`
- `fix_jobs_user_id_fkey`: `FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE`
- `fix_jobs_pkey`: `PRIMARY KEY (id)`

Indexes:

- `fix_jobs_due_idx`: `btree (run_at) WHERE (status = ANY (ARRAY['queued'::text, 'running'::text]))`
- `fix_jobs_one_active_per_action`: `btree (action_id) WHERE (status = ANY (ARRAY['queued'::text, 'running'::text]))`
- `fix_jobs_user_idx`: `btree (user_id, created_at)`

### generated_actions

RLS on · Realtime yes · `anon` may do nothing · `authenticated` may select

| Column | Type | Default |
|---|---|---|
| `id` | `uuid` not null | `uuid_generate_v4()` |
| `plan_item_id` | `uuid` |  |
| `project_id` | `uuid` not null |  |
| `generation_run_id` | `uuid` |  |
| `action_type` | `action_type` not null |  |
| `payload` | `jsonb` |  |
| `status` | `action_status` | `'draft'::action_status` |
| `external_url` | `text` |  |
| `created_at` | `timestamp with time zone` | `now()` |
| `claimed_at` | `timestamp with time zone` |  |
| `error` | `text` |  |
| `progress` | `text` |  |
| `executed_by` | `uuid` |  |
| `ci_status` | `text` |  |
| `ci_summary` | `text` |  |
| `changed_files` | `jsonb` |  |

Constraints:

- `generated_actions_ci_status_check`: `CHECK ((ci_status = ANY (ARRAY['pending'::text, 'passing'::text, 'failing'::text, 'none'::text, 'unknown'::text])))`
- `generated_actions_executed_by_fkey`: `FOREIGN KEY (executed_by) REFERENCES auth.users(id) ON DELETE SET NULL`
- `generated_actions_generation_run_id_fkey`: `FOREIGN KEY (generation_run_id) REFERENCES generation_runs(id)`
- `generated_actions_plan_item_id_fkey`: `FOREIGN KEY (plan_item_id) REFERENCES plan_items(id) ON DELETE CASCADE`
- `generated_actions_project_id_fkey`: `FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE`
- `generated_actions_pkey`: `PRIMARY KEY (id)`

Indexes:

- `generated_actions_executing_fix_idx`: `btree (id) WHERE ((action_type = 'github_pr'::action_type) AND (status = 'executing'::action_status))`
- `generated_actions_generation_run_id_idx`: `btree (generation_run_id)`
- `generated_actions_item_idx`: `btree (plan_item_id)`
- `generated_actions_project_idx`: `btree (project_id, created_at DESC)`

Row-level security policies:

- `member_read`: `SELECT to authenticated using is_project_member(project_id)`

### generation_runs

RLS on · Realtime yes · `anon` may do nothing · `authenticated` may select

| Column | Type | Default |
|---|---|---|
| `id` | `uuid` not null | `uuid_generate_v4()` |
| `project_id` | `uuid` |  |
| `week_start` | `date` not null |  |
| `idempotency_key` | `text` |  |
| `status` | `run_status` | `'queued'::run_status` |
| `error` | `text` |  |
| `retry_count` | `integer` | `0` |
| `started_at` | `timestamp with time zone` |  |
| `finished_at` | `timestamp with time zone` |  |
| `created_at` | `timestamp with time zone` | `now()` |
| `progress` | `jsonb` not null | `'[]'::jsonb` |
| `kind` | `run_kind` not null | `'plan'::run_kind` |

Constraints:

- `generation_runs_project_id_fkey`: `FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE`
- `generation_runs_pkey`: `PRIMARY KEY (id)`

Indexes:

- `generation_runs_idem_uniq`: `btree (project_id, week_start, idempotency_key) WHERE (idempotency_key IS NOT NULL)`
- `generation_runs_one_active_uniq`: `btree (project_id, week_start, kind) WHERE (status = ANY (ARRAY['queued'::run_status, 'running'::run_status]))`
- `generation_runs_project_idx`: `btree (project_id, created_at DESC)`

Row-level security policies:

- `member_read`: `SELECT to authenticated using is_project_member(project_id)`

### github_accounts

RLS on · Realtime no · `anon` may do nothing · `authenticated` may do nothing

| Column | Type | Default |
|---|---|---|
| `user_id` | `uuid` not null |  |
| `github_user_id` | `bigint` not null |  |
| `login` | `text` not null |  |
| `connected_at` | `timestamp with time zone` not null | `now()` |

Constraints:

- `github_accounts_user_id_fkey`: `FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE`
- `github_accounts_pkey`: `PRIMARY KEY (user_id)`

### github_repo_grants

RLS on · Realtime no · `anon` may do nothing · `authenticated` may do nothing

| Column | Type | Default |
|---|---|---|
| `user_id` | `uuid` not null |  |
| `repo_id` | `bigint` not null |  |
| `installation_id` | `bigint` not null |  |
| `full_name` | `text` not null |  |
| `private` | `boolean` not null | `true` |

Constraints:

- `github_repo_grants_user_id_fkey`: `FOREIGN KEY (user_id) REFERENCES github_accounts(user_id) ON DELETE CASCADE`
- `github_repo_grants_pkey`: `PRIMARY KEY (user_id, repo_id)`

### knowledge_documents

RLS on · Realtime yes · `anon` may do nothing · `authenticated` may select

| Column | Type | Default |
|---|---|---|
| `id` | `uuid` not null | `uuid_generate_v4()` |
| `project_id` | `uuid` |  |
| `week_start` | `date` not null |  |
| `week_end` | `date` not null |  |
| `status` | `kdoc_status` | `'generating'::kdoc_status` |
| `summary` | `text` |  |
| `themes` | `jsonb` | `'[]'::jsonb` |
| `decisions` | `jsonb` | `'[]'::jsonb` |
| `blockers` | `jsonb` | `'[]'::jsonb` |
| `open_questions` | `jsonb` | `'[]'::jsonb` |
| `source_meeting_note_ids` | `uuid[]` | `'{}'::uuid[]` |
| `source_project_context_ids` | `uuid[]` | `'{}'::uuid[]` |
| `generated_at` | `timestamp with time zone` | `now()` |

Constraints:

- `knowledge_documents_project_id_fkey`: `FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE`
- `knowledge_documents_pkey`: `PRIMARY KEY (id)`

Indexes:

- `knowledge_documents_project_idx`: `btree (project_id, week_start DESC)`
- `knowledge_documents_week_uniq`: `btree (project_id, week_start)`

Row-level security policies:

- `member_read`: `SELECT to authenticated using is_project_member(project_id)`

### meeting_notes

RLS on · Realtime yes · `anon` may do nothing · `authenticated` may select, insert

| Column | Type | Default |
|---|---|---|
| `id` | `uuid` not null | `uuid_generate_v4()` |
| `project_id` | `uuid` |  |
| `meeting_id` | `uuid` |  |
| `type` | `meeting_note_type` not null |  |
| `text` | `text` not null |  |
| `refs_to` | `jsonb` | `'[]'::jsonb` |
| `embedding` | `vector(1536)` |  |
| `ts` | `timestamp with time zone` | `now()` |

Constraints:

- `meeting_notes_meeting_id_fkey`: `FOREIGN KEY (meeting_id) REFERENCES meetings(id) ON DELETE CASCADE`
- `meeting_notes_project_id_fkey`: `FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE`
- `meeting_notes_pkey`: `PRIMARY KEY (id)`

Indexes:

- `meeting_notes_embedding_idx`: `hnsw (embedding vector_cosine_ops)`
- `meeting_notes_meeting_id_idx`: `btree (meeting_id)`
- `meeting_notes_project_ts_idx`: `btree (project_id, ts DESC)`
- `meeting_notes_words_idx`: `gin (to_tsvector('english'::regconfig, text))`

Row-level security policies:

- `member_insert`: `INSERT to authenticated with check (is_project_member(project_id) AND (EXISTS ( SELECT 1 FROM meetings m WHERE ((m.id = meeting_notes.meeting_id) AND (m.project_id = meeting_notes.project_id)))))`
- `member_read`: `SELECT to authenticated using is_project_member(project_id)`

### meeting_transcript_chunks

RLS on · Realtime yes · `anon` may do nothing · `authenticated` may select, insert

| Column | Type | Default |
|---|---|---|
| `id` | `uuid` not null | `uuid_generate_v4()` |
| `meeting_id` | `uuid` |  |
| `speaker` | `text` |  |
| `start_ms` | `integer` |  |
| `end_ms` | `integer` |  |
| `text` | `text` not null |  |
| `ts` | `timestamp with time zone` | `now()` |

Constraints:

- `meeting_transcript_chunks_meeting_id_fkey`: `FOREIGN KEY (meeting_id) REFERENCES meetings(id) ON DELETE CASCADE`
- `meeting_transcript_chunks_pkey`: `PRIMARY KEY (id)`

Indexes:

- `transcript_chunks_meeting_ts_idx`: `btree (meeting_id, ts)`

Row-level security policies:

- `member_insert`: `INSERT to authenticated with check (EXISTS ( SELECT 1 FROM meetings m WHERE ((m.id = meeting_transcript_chunks.meeting_id) AND is_project_member(m.project_id))))`
- `member_read`: `SELECT to authenticated using (EXISTS ( SELECT 1 FROM meetings m WHERE ((m.id = meeting_transcript_chunks.meeting_id) AND is_project_member(m.project_id))))`

### meetings

RLS on · Realtime yes · `anon` may do nothing · `authenticated` may select

| Column | Type | Default |
|---|---|---|
| `id` | `uuid` not null | `uuid_generate_v4()` |
| `project_id` | `uuid` |  |
| `title` | `text` |  |
| `started_at` | `timestamp with time zone` | `now()` |
| `ended_at` | `timestamp with time zone` |  |
| `status` | `meeting_status` | `'live'::meeting_status` |

Constraints:

- `meetings_project_id_fkey`: `FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE`
- `meetings_pkey`: `PRIMARY KEY (id)`

Row-level security policies:

- `member_read`: `SELECT to authenticated using is_project_member(project_id)`

### plan_item_sources

RLS on · Realtime no · `anon` may do nothing · `authenticated` may select

| Column | Type | Default |
|---|---|---|
| `id` | `uuid` not null | `gen_random_uuid()` |
| `project_id` | `uuid` not null |  |
| `plan_item_id` | `uuid` not null |  |
| `meeting_note_id` | `uuid` |  |
| `project_context_id` | `uuid` |  |

Constraints:

- `plan_item_sources_check`: `CHECK ((num_nonnulls(meeting_note_id, project_context_id) = 1))`
- `plan_item_sources_meeting_note_id_fkey`: `FOREIGN KEY (meeting_note_id) REFERENCES meeting_notes(id) ON DELETE CASCADE`
- `plan_item_sources_plan_item_id_fkey`: `FOREIGN KEY (plan_item_id) REFERENCES plan_items(id) ON DELETE CASCADE`
- `plan_item_sources_project_context_id_fkey`: `FOREIGN KEY (project_context_id) REFERENCES project_context(id) ON DELETE CASCADE`
- `plan_item_sources_project_id_fkey`: `FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE`
- `plan_item_sources_pkey`: `PRIMARY KEY (id)`
- `plan_item_sources_plan_item_id_meeting_note_id_key`: `UNIQUE (plan_item_id, meeting_note_id)`
- `plan_item_sources_plan_item_id_project_context_id_key`: `UNIQUE (plan_item_id, project_context_id)`

Indexes:

- `plan_item_sources_context_idx`: `btree (project_context_id)`
- `plan_item_sources_note_idx`: `btree (meeting_note_id)`
- `plan_item_sources_project_idx`: `btree (project_id)`

Row-level security policies:

- `member_read`: `SELECT to authenticated using is_project_member(project_id)`

### plan_items

RLS on · Realtime yes · `anon` may do nothing · `authenticated` may select

| Column | Type | Default |
|---|---|---|
| `id` | `uuid` not null | `uuid_generate_v4()` |
| `knowledge_document_id` | `uuid` |  |
| `project_id` | `uuid` |  |
| `generation_run_id` | `uuid` |  |
| `category` | `plan_item_category` not null |  |
| `title` | `text` not null |  |
| `description` | `text` |  |
| `source_refs` | `jsonb` | `'[]'::jsonb` |
| `code_refs` | `jsonb` | `'[]'::jsonb` |
| `next_step` | `text` |  |
| `confidence` | `numeric` |  |
| `generated_at` | `timestamp with time zone` | `now()` |

Constraints:

- `plan_items_generation_run_id_fkey`: `FOREIGN KEY (generation_run_id) REFERENCES generation_runs(id)`
- `plan_items_knowledge_document_id_fkey`: `FOREIGN KEY (knowledge_document_id) REFERENCES knowledge_documents(id) ON DELETE CASCADE`
- `plan_items_project_id_fkey`: `FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE`
- `plan_items_pkey`: `PRIMARY KEY (id)`

Indexes:

- `plan_items_doc_idx`: `btree (knowledge_document_id)`
- `plan_items_generation_run_id_idx`: `btree (generation_run_id)`
- `plan_items_project_idx`: `btree (project_id, generated_at DESC)`

Row-level security policies:

- `member_read`: `SELECT to authenticated using is_project_member(project_id)`

### project_context

RLS on · Realtime yes · `anon` may do nothing · `authenticated` may select

| Column | Type | Default |
|---|---|---|
| `id` | `uuid` not null | `uuid_generate_v4()` |
| `project_id` | `uuid` |  |
| `source` | `context_source` not null |  |
| `external_id` | `text` |  |
| `title` | `text` |  |
| `snippet` | `text` |  |
| `full_text` | `text` |  |
| `content_hash` | `text` |  |
| `author` | `text` |  |
| `ref_url` | `text` |  |
| `source_created_at` | `timestamp with time zone` |  |
| `source_updated_at` | `timestamp with time zone` |  |
| `ingested_at` | `timestamp with time zone` | `now()` |
| `ts` | `timestamp with time zone` | `now()` |
| `chunk_count` | `integer` not null | `0` |

Constraints:

- `project_context_project_id_fkey`: `FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE`
- `project_context_pkey`: `PRIMARY KEY (id)`

Indexes:

- `project_context_external_uniq`: `btree (project_id, source, external_id) WHERE (external_id IS NOT NULL)`
- `project_context_project_recent_idx`: `btree (project_id, ts DESC)`
- `project_context_project_ts_idx`: `btree (project_id, source, ts DESC)`

Row-level security policies:

- `member_read`: `SELECT to authenticated using is_project_member(project_id)`

### project_members

RLS on · Realtime no · `anon` may do nothing · `authenticated` may select

| Column | Type | Default |
|---|---|---|
| `project_id` | `uuid` not null |  |
| `user_id` | `uuid` not null |  |
| `role` | `project_role` not null | `'member'::project_role` |
| `created_at` | `timestamp with time zone` not null | `now()` |

Constraints:

- `project_members_project_id_fkey`: `FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE`
- `project_members_user_id_fkey`: `FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE`
- `project_members_pkey`: `PRIMARY KEY (project_id, user_id)`

Indexes:

- `project_members_user_idx`: `btree (user_id)`

Row-level security policies:

- `member_read_own`: `SELECT to authenticated using (user_id = ( SELECT auth.uid() AS uid))`

### project_repositories

RLS on · Realtime no · `anon` may do nothing · `authenticated` may do nothing

| Column | Type | Default |
|---|---|---|
| `project_id` | `uuid` not null |  |
| `repo_id` | `bigint` not null |  |
| `installation_id` | `bigint` not null |  |
| `full_name` | `text` not null |  |
| `linked_by` | `uuid` |  |
| `linked_at` | `timestamp with time zone` not null | `now()` |

Constraints:

- `project_repositories_linked_by_fkey`: `FOREIGN KEY (linked_by) REFERENCES auth.users(id) ON DELETE SET NULL`
- `project_repositories_project_id_fkey`: `FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE`
- `project_repositories_pkey`: `PRIMARY KEY (project_id)`

### projects

RLS on · Realtime no · `anon` may do nothing · `authenticated` may select

| Column | Type | Default |
|---|---|---|
| `id` | `uuid` not null | `uuid_generate_v4()` |
| `name` | `text` not null |  |
| `repo_url` | `text` |  |
| `hyperspell_user_id` | `text` |  |
| `created_at` | `timestamp with time zone` | `now()` |

Constraints:

- `projects_pkey`: `PRIMARY KEY (id)`

Row-level security policies:

- `member_read`: `SELECT to authenticated using is_project_member(id)`

## Functions

Only the backend (`service_role`) can call a function unless it says otherwise.

- `append_generation_run_event(p_run_id uuid, p_event jsonb, p_max_events integer)` returns `void`
- `claim_fix_job(p_lease_seconds integer, p_max_crashes integer)` returns `SETOF fix_jobs`
- `create_project(p_name text, p_user_id uuid)` returns `SETOF projects`
- `enqueue_fix(p_action_id uuid, p_user_id uuid, p_max_writing integer, p_max_fix_usd numeric, p_max_daily_usd numeric)` returns `text`
- `is_project_member(p_project_id uuid)` returns `boolean` (security definer; callable by authenticated)
- `save_document(p_document jsonb, p_chunks jsonb)` returns `boolean`
- `save_fix_job(p_job_id uuid, p_lease uuid, p_lease_seconds integer, p_job jsonb, p_action jsonb, p_delay_seconds integer)` returns `boolean`
- `save_plan(p_run_id uuid, p_week_end date, p_document jsonb, p_items jsonb)` returns `uuid`
- `search_project(p_project_id uuid, q_emb vector, q_text text, p_limit integer)` returns `TABLE(source text, id uuid, external_id text, title text, snippet text, ref_url text, ts timestamp with time zone, note_type text, score double precision, rank_score double precision)`
