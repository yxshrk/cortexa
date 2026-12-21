# The Cortexa database

The tables behind Cortexa, why they look the way they do, and who may read or write them. For every column, index and policy as they are now, see [`SCHEMA.md`](SCHEMA.md), which is generated from the migrations. The SQL is the source of truth: `supabase/migration_to_v2.sql`, then the files in `supabase/migrations/` in order.

## ERD

```mermaid
erDiagram
  PROJECTS ||--o{ MEETINGS : has
  PROJECTS ||--o{ MEETING_NOTES : filters
  PROJECTS ||--o{ PROJECT_CONTEXT : ingests
  PROJECTS ||--o{ KNOWLEDGE_DOCUMENTS : synthesizes
  PROJECTS ||--o{ GENERATION_RUNS : tracks
  PROJECTS ||--o{ PLAN_ITEMS : filters
  PROJECTS ||--o{ GENERATED_ACTIONS : filters

  MEETINGS ||--o{ MEETING_NOTES : groups
  MEETINGS ||--o{ MEETING_TRANSCRIPT_CHUNKS : audits

  KNOWLEDGE_DOCUMENTS ||--o{ PLAN_ITEMS : contains
  GENERATION_RUNS ||--o{ PLAN_ITEMS : produced
  GENERATION_RUNS ||--o{ GENERATED_ACTIONS : produced
  PLAN_ITEMS ||--o{ GENERATED_ACTIONS : drafts

  GENERATED_ACTIONS ||--o{ FIX_JOBS : "worked by"
  PROJECT_CONTEXT ||--o{ DOCUMENT_CHUNKS : "split into"
  PLAN_ITEMS ||--o{ PLAN_ITEM_SOURCES : "came from"
  MEETING_NOTES ||--o{ PLAN_ITEM_SOURCES : "cited in"
  PROJECT_CONTEXT ||--o{ PLAN_ITEM_SOURCES : "cited in"

  PROJECTS ||--o{ PROJECT_MEMBERS : has
  PROJECTS ||--o| PROJECT_REPOSITORIES : "fixes go to"
  GITHUB_ACCOUNTS ||--o{ GITHUB_REPO_GRANTS : "can push to"
```

`meetingId` in the frontend is `meetings.id`. It is an internal Supabase UUID, not a Google Meet ID.

## Tables

| Table | Purpose | Writer | Frontend use |
|---|---|---|---|
| `projects` | Project records | Backend | Project list and header |
| `meetings` | Internal meeting sessions | Backend | Provides `meetingId` for `VoiceAgent` |
| `meeting_notes` | Typed notes from meetings, with an `embedding vector(1536)` | Voice client, as the signed-in user | Meeting notes and search |
| `meeting_transcript_chunks` | Raw transcript audit chunks | Voice client, as the signed-in user | Optional/debug trail |
| `project_context` | Documents mirrored from Slack, Drive and Notion | Backend | Connectors tab |
| `document_chunks` | Their passages, each with an `embedding vector(1536)` | Backend | None, via search |
| `knowledge_documents` | Weekly synthesis: summary, themes, decisions, blockers, open questions | Backend | Knowledge Doc tab |
| `generation_runs` | `/plan/generate` status and idempotency | Backend | Header status pill |
| `plan_items` | Categorised work items: `bug_fix`, `new_feature`, `maintenance` | Backend | Knowledge Doc tab |
| `generated_actions` | Linear, GitHub and Devin drafts, with live `progress`, `error` and CI results | Backend and worker | Actions tab |
| `plan_item_sources` | Which notes and documents each plan item came from | Backend | "Where this came from" on the Actions tab |
| `fix_jobs` | The queue of code fixes: stage, lease, crashes, cost | Backend and worker | None |
| `project_members` | Who belongs to which project | Backend | Decides what RLS shows |
| `github_accounts` | Each user's connected GitHub identity (no token) | Backend | None, via `/github/status` |
| `github_repo_grants` | Repositories each user can push to, as GitHub reported them | Backend | None, via `/github/status` |
| `project_repositories` | The one repository a project's fixes go to | Backend | None, via `/github/status` |

## What comes from Hyperspell

Only documents. Hyperspell connects to Slack, Drive and Notion, and `project_context` is a copy of what it has. Everything else is created here. The copy exists because:

1. **The Connectors tab updates live**, through Supabase Realtime.
2. **Search has to be fast during a call**, and to keep working when Hyperspell is slow or down.
3. **Notes and documents are ranked together**, by rules we control.

```
Slack, Drive, Notion → Hyperspell
          │  POST /ingest/hyperspell: list, fetch, split, embed, save_document()
          ▼
project_context + document_chunks        meeting_notes
          └──────────── search_project() ─────┘
                              │
                        /context/query
```

`projects.hyperspell_user_id` links a project to its Hyperspell account.

## Functions

| Function | What it does |
|---|---|
| `search_project` | The best notes and documents for a query, ranked by meaning and by words |
| `save_document` | Writes a document and replaces its passages, in one transaction |
| `save_plan` | Replaces a week's plan in one transaction, if its run is still active |
| `create_project` | Creates a project with its owner |
| `enqueue_fix`, `claim_fix_job` and others | The queue of code fixes ([`20261219090000_fix_jobs.sql`](migrations/20261219090000_fix_jobs.sql)) |

Only the backend may call them, apart from the membership check the access policies use.

## Important Design Choices

- `generated_actions.project_id` is intentionally denormalized so Supabase Realtime can filter directly with `project_id=eq.<projectId>`.
- `plan_items.project_id` is also denormalized for simple frontend queries.
- `meeting_notes.project_id` supports project-level Realtime subscriptions, while `meeting_notes.meeting_id` groups notes under a specific internal meeting.
- `knowledge_documents` is unique by `(project_id, week_start)` so the current weekly synthesis has one canonical row.
- `meeting_notes.embedding` and `document_chunks.embedding` are both `vector(1536)` for OpenAI `text-embedding-3-small`.

## Realtime

Subscribe with `project_id=eq.<projectId>` where the table has `project_id`:

| Table | UI target |
|---|---|
| `meetings` | Meeting Notes: the list of meetings |
| `meeting_notes` | Meeting Notes: notes as the agent writes them |
| `project_context` | Connectors: the documents |
| `generation_runs` | Live progress of syncs (Connectors) and plans (Knowledge Document) |
| `knowledge_documents` | Knowledge Document |
| `plan_items` | Knowledge Document, and the group headings on Actions |
| `generated_actions` | Actions: status, progress and CI results |

`meeting_transcript_chunks` is also in the Realtime publication for audit/debug flows, but the main UI does not need to subscribe to it.

## RLS And Privileges

RLS is enabled on all v2 app tables.

- `anon` can do nothing.
- A signed-in user can `SELECT` rows in projects they belong to (`project_members`), and `INSERT` only into `meeting_notes` and `meeting_transcript_chunks` for those projects.
- Browser code should not update rows directly.
- FastAPI uses `SUPABASE_SERVICE_ROLE_KEY`, which bypasses RLS, and checks membership itself on every request.
- `document_chunks`, `fix_jobs`, `github_accounts`, `github_repo_grants` and `project_repositories` are backend-only.

Update flows should go through FastAPI:

- `/ingest/hyperspell` writes `project_context` and `document_chunks`.
- `/plan/generate` writes `generation_runs`, `knowledge_documents`, `plan_items`, `generated_actions` and `plan_item_sources`.
- `/actions/{id}/execute` updates `generated_actions` and adds a `fix_jobs` row for the worker.
- `/github/*` writes the GitHub tables, `/projects` creates a project with its owner.

## Environment

Frontend:

```bash
NEXT_PUBLIC_SUPABASE_URL=https://<project-ref>.supabase.co
NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY=sb_publishable_...
```

Backend:

```bash
SUPABASE_URL=https://<project-ref>.supabase.co
SUPABASE_SERVICE_ROLE_KEY=<from Supabase dashboard>
```

Never commit `.env` or expose `SUPABASE_SERVICE_ROLE_KEY` to frontend code.
