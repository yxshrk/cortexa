# backend/

FastAPI service for Cortexa: connector ingest, retrieval for the voice agent, the weekly planning pipeline, and approved code fixes. It is the only component that holds the Supabase service-role key and the Hyperspell, Claude and GitHub App secrets.

## Layout

```
main.py                     app, CORS, lifespan (reaps orphaned runs on startup), /health
worker.py                   works the queue of code fixes; run it on its own in production
settings.py                 env config (pydantic-settings)
dependencies.py             get_current_user (verifies the Supabase session), get_supabase (service-role client)
routers/
  context.py                POST /context/query (voice agent RAG), GET /context/briefing
  ingest.py                 POST /ingest/hyperspell (background job), DELETE /ingest/document/{id}
  plan.py                   POST /plan/generate (background job: synthesize → categorize → draft)
  actions.py                POST /actions/{id}/execute (queues an approved GitHub fix)
  github.py                 connect a GitHub account, link a repo to a project
  projects.py               POST /projects
  realtime.py               POST /rt/token (mints an ephemeral OpenAI Realtime secret)
  meetings.py               POST /meetings/start, POST /meetings/{id}/end
  connect.py                Hyperspell OAuth: /connect/start, /status, /integrations, /revoke
services/
  llm.py                    call_with_tool: forced function call, gpt-5 → gpt-4.1 fallback, timeouts
  synthesizer.py            stage 1: week → knowledge_document
  categorizer.py            stage 2: knowledge_document → validated plan_items
  action_drafter.py         stage 3: plan_item → Linear / GitHub PR / Devin drafts
  sources.py                labels notes and documents so a plan item can cite them
  code_refs.py              which files in the linked repo an item is about
  code_locate.py            ranks files against a task (BM25 over text, paths, definitions)
  code_graph.py             what each file defines, imports and uses (tree-sitter)
  access.py                 require_project: the membership check every route goes through
  fix_jobs.py               the fix queue: enqueue, lease, save
  code_fix.py               the two stages of a fix: write it, then follow its checks
  code_agent.py             Claude's tool loop
  workspace.py              in-memory repo copy, and what may be read or written
  github_app.py             GitHub App client (OAuth, installation tokens, commits, PRs, checks)
  runs.py                   generation_runs lifecycle + stale-run reaper
  progress.py               live progress trace on generation_runs.progress
  embeddings.py             text-embedding-3-small, batched
  meeting_note_embeddings.py  repairs notes that arrived without an embedding
  hyperspell.py             Hyperspell client: OAuth URL, list and fetch documents, live search
  chunks.py                 splits a document into passages
  briefing_builder.py       pre-meeting briefing JSON
  supabase_writer.py        document writes, project lookups
evals/                      accuracy tests on real repositories (below)
scripts/check_schema.py     compares the live schema against what the code expects
tests/                      pytest suite (no database or network needed)
```

## Glossary

The same few things go by several names in older code and docs. These are the names used now.

| Word | Table or type | Meaning |
|---|---|---|
| project | `projects`, `project_members` | A team's space. Everything below belongs to one, and only its members can see it. |
| document | `project_context` | One Slack thread, Drive file or Notion page, copied in by a sync. Older names say "context" for these. |
| passage | `document_chunks` | A piece of a document with its embedding. Search matches passages, then shows their documents. |
| note | `meeting_notes` | A decision, action item, blocker, mention or fyi that the voice agent took from a meeting. |
| search result | `ContextItem` | What `/context/query` returns: a note or a document, best first. |
| run | `generation_runs` | One sync (`kind` ingest) or one plan (`kind` plan). Its `progress` is the live log the page shows. |
| plan | `knowledge_documents`, `plan_items`, `plan_item_sources` | The week's summary, the items drawn from it, and the notes and documents each item cites. |
| action | `generated_actions` | A draft for a plan item: a Linear ticket, a GitHub PR or a Devin task. Only GitHub ones can be executed. |
| fix job | `fix_jobs` | The queued work of executing a GitHub action, in two stages: `write` and `ci`. |
| correction | | A commit pushed to the PR after a check failed. The code calls it a repair. |
| Hyperspell user | `projects.hyperspell_user_id` | The id Hyperspell knows a project by (`pri-<project id>`). Its Slack, Drive and Notion connections hang off it. |

To follow a request through the code, see the [walkthrough](../docs/walkthrough.md).

## Endpoints

Every endpoint except `/health` needs a signed-in user's Supabase access token as a bearer token, and anything in a project needs membership of it. Non-members get the same 404 as a project that doesn't exist. `tests/test_access.py` checks the login on every route in the OpenAPI schema, and membership on every route that takes a project.

| Endpoint | Notes |
|---|---|
| `POST /context/query` | Called by the voice agent mid-meeting. Our search (vectors and keywords, in SQL) and Hyperspell's (0.5 s cap) run concurrently and are merged by rank. 503 if neither could search. Response shape is frozen. |
| `GET /context/briefing` | Cheap 7-day summary, cached per project per day. |
| `POST /rt/token` | Ephemeral Realtime secret; the real OpenAI key never reaches the browser. |
| `POST /ingest/hyperspell` | Returns `runId` immediately; progress streams over Realtime. 409 if one is already running. Only new and changed documents are embedded. Documents deleted at the source are removed, but only when the whole source could be listed. |
| `POST /plan/generate` | Same job pattern. One active run per project per ISO week. The new plan is saved in one transaction at the end. |
| `POST /actions/{id}/execute` | Queues an approved `github_pr` action and returns 202. A second click gets a 409, or the pull request's URL once there is one; 429 at the fix or spending limit. Linear and Devin drafts are for copying and return 501. |
| `/github/*` | Connect an account, list and link repositories. See [docs/github-code-fixes.md](../docs/github-code-fixes.md). |
| `POST /projects` | Creates a project owned by the caller. |
| `/connect/*`, `/meetings/*` | Hyperspell OAuth and meeting lifecycle. |

Full request/response schemas are at `/docs` (OpenAPI) when the server is running.

## Concurrency model

`supabase-py` is synchronous. Every database call made from an `async def` handler or a background pipeline goes through `asyncio.to_thread`, so a PostgREST round trip never blocks the event loop. Plain `def` handlers (such as those in `meetings.py`) already run in FastAPI's thread pool.

Plans and ingest use FastAPI `BackgroundTasks`, so they run in the web process. Two guards keep that safe:

- the partial unique index `generation_runs_one_active_uniq` admits one active run per (project, window, kind);
- every pipeline runs under a 20-minute wall-clock cap, and `services/runs.reap_stale_runs` flips runs still active after 30 minutes to `error` (at startup and before each new run). Because the reap threshold exceeds the cap, a reaped run is always dead rather than slow, and a crash can't hold the index slot forever. Terminal status writes only apply to rows that are still active, so a late writer can't resurrect a reaped run.

Code fixes take longer and cost more to lose, so they go through a queue in Postgres (`fix_jobs`) that `worker.py` works. Workers claim jobs with `FOR UPDATE SKIP LOCKED` and hold a two-minute lease that they renew every 30 seconds. A dead worker's lease runs out and another takes over; three crashes end the job. Every write checks the lease, and the job and its action change in one transaction, so a worker that was only slow can't overwrite its replacement. Run as many workers as you like.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
uvicorn main:app --reload --port 8000
```

Required env: `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` (service role, never the anon key), `OPENAI_KEY`. Optional: `HYPERSPELL_KEY`, `ANTHROPIC_API_KEY` and the `GITHUB_*` App settings (code fixes), `CORS_ORIGINS`, and the limits and worker switch for code fixes. See [`.env.example`](.env.example).

Apply the database migrations first (see the [root README](../README.md#running-it-locally)). `python scripts/check_schema.py` verifies the live schema matches.

## Tests

```bash
pytest
ruff check .
```

`tests/conftest.py` provides `FakeSupabase`, an in-memory implementation of the query-builder subset the app uses (including the partial unique index), so the routers and the full plan pipeline run unmodified with stubbed LLM calls. `tests/fakes.py` provides fake GitHub and Claude servers at the HTTP layer, and `tests/test_ingest.py` a fake Hyperspell, so the real client code and SDKs run against them. The SQL functions (search, saving, the queue) are tested on a real Postgres in `supabase/tests`.

## Accuracy tests

**Code fixes.** Both replay past bug fixes from a repository's git history and compare with the files the developer changed.

```bash
python -m evals.locate ~/src/some-repo --limit 60                # free: file suggestions only
python -m evals.fixes  ~/src/some-repo --limit 10 --max-usd 10   # paid: Claude writes each fix
```

`evals.locate` on the 60 most recent bug fixes in Django (3,000 files, December 2026): a file the developer changed is the first suggestion 60% of the time, in the top 3 87% of the time, and in the top 10 92% of the time. Queries were commit titles, which are more precise than most bug reports. `evals.fixes` has not been run yet.

**Search.** 34 questions about the demo data, asked through the real SQL function on a throwaway database.

```bash
DATABASE_URL=postgresql://postgres@localhost:5432/postgres python -m evals.search
```

Keywords alone put an accepted answer first for 79% of the questions and in the top 3 for 94% (December 2026). With `OPENAI_KEY` set, it also measures vectors alone and both together, which has not been run yet. The set is small, the documents are tidy, and the questions were written by the people who built the search, so use it to compare rankings, not as a claim about real teams' documents.
