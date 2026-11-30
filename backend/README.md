# backend/

FastAPI service for Cortexa: connector ingest, retrieval for the voice agent, the weekly planning pipeline, and action execution. It is the only component that holds the Supabase service-role key and the OpenAI / Hyperspell secrets.

## Layout

```
main.py                     app, CORS, lifespan (reaps orphaned runs on startup), /health
settings.py                 env config (pydantic-settings); refuses to start without DEMO_TOKEN
dependencies.py             require_demo_token (bearer gate), get_supabase (service-role client)
routers/
  context.py                POST /context/query (voice agent RAG), GET /context/briefing
  ingest.py                 POST /ingest/hyperspell (background job), DELETE /ingest/document/{id}
  plan.py                   POST /plan/generate (background job: synthesize → categorize → draft)
  actions.py                POST /actions/{id}/execute (exactly-once dispatch of an approved draft)
  realtime.py               POST /rt/token (mints an ephemeral OpenAI Realtime secret)
  meetings.py               POST /meetings/start, POST /meetings/{id}/end
  connect.py                Hyperspell OAuth: /connect/start, /status, /integrations, /revoke
  search.py, memories.py    admin tools over Hyperspell (search, vault add/upload/crawl)
services/
  llm.py                    call_with_tool: forced function call, gpt-5 → gpt-4.1 fallback, timeouts
  synthesizer.py            stage 1: week → knowledge_document
  categorizer.py            stage 2: knowledge_document → validated plan_items
  action_drafter.py         stage 3: plan_item → Linear / GitHub PR / Devin drafts
  code_refs.py              code references per item (Hyperspell GitHub, fixture fallback)
  executors.py              Linear / GitHub / Devin executors (stubbed)
  runs.py                   generation_runs lifecycle + stale-run reaper
  progress.py               live progress trace on generation_runs.progress
  embeddings.py             text-embedding-3-small, batched
  meeting_note_embeddings.py  repairs notes that arrived without an embedding
  hyperspell.py             SDK wrapper: OAuth URL, mirror (list+get), search, chunker
  briefing_builder.py       pre-meeting briefing JSON
  supabase_writer.py        project_context upsert, project lookups
fixtures/seed_code_refs.json  fallback code refs for the demo signals
scripts/check_schema.py     compares the live schema against what the code expects
tests/                      pytest suite (no database or network needed)
```

## Endpoints

| Endpoint | Auth | Notes |
|---|---|---|
| `POST /context/query` | open | Called by the voice agent mid-meeting. Local pgvector search and Hyperspell (0.5 s cap) run concurrently, then hybrid rerank. Response shape is frozen. |
| `GET /context/briefing` | open | Cheap 7-day summary, cached per project per day. |
| `POST /rt/token` | open | Ephemeral Realtime secret; the real OpenAI key never reaches the browser. |
| `POST /ingest/hyperspell` | token | Returns `runId` immediately; progress streams over Realtime. 409 if one is already running. |
| `POST /plan/generate` | token | Same job pattern. One active run per project per ISO week. |
| `POST /actions/{id}/execute` | token | Atomically claims a `draft`/`failed` action, then dispatches. Concurrent duplicate → 409 or the stored URL. A claim abandoned by a crash is released after 10 minutes. |
| `/connect/*`, `/meetings/*` | token for writes | Hyperspell OAuth and meeting lifecycle. |

Full request/response schemas are at `/docs` (OpenAPI) when the server is running.

## Concurrency model

`supabase-py` is synchronous. Every database call made from an `async def` handler or a background pipeline goes through `asyncio.to_thread`, so a PostgREST round trip never blocks the event loop. Plain `def` handlers (`connect.py`, `meetings.py`) already run in FastAPI's thread pool.

Background jobs use FastAPI `BackgroundTasks`, so they run in the web process. Two guards keep that safe:

- the partial unique index `generation_runs_one_active_uniq` admits one active run per (project, window, kind);
- every pipeline runs under a 20-minute wall-clock cap, and `services/runs.reap_stale_runs` flips runs still active after 30 minutes to `error` (at startup and before each new run). Because the reap threshold exceeds the cap, a reaped run is always dead rather than slow, and a crash can't hold the index slot forever. Terminal status writes only apply to rows that are still active, so a late writer can't resurrect a reaped run.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
uvicorn main:app --reload --port 8000
```

Required env: `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` (service role, never the anon key), `DEMO_TOKEN`, `OPENAI_KEY`. Optional: `HYPERSPELL_KEY`, `CORS_ORIGINS`, `HYPERSPELL_GITHUB_AVAILABLE`. See [`.env.example`](.env.example).

Apply the database migrations first (see the [root README](../README.md#running-it-locally)). `python scripts/check_schema.py` verifies the live schema matches.

## Tests

```bash
pytest          # 45 tests, ~1.5 s
ruff check .
```

`tests/conftest.py` provides `FakeSupabase`, an in-memory implementation of the query-builder subset the app uses (including the partial unique index), so the routers and the full plan pipeline run unmodified with stubbed LLM calls.
