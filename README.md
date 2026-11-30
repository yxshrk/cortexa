# Cortexa

**A "company brain" for an engineering team.** Cortexa listens to meetings, mirrors the team's Slack, Google Drive and Notion into Postgres, and turns the week into categorised engineering tasks with drafted Linear tickets, GitHub PRs and Devin handoffs. A human approves each draft before it goes anywhere.

Built in one day by a team of three at the Nozomio Hackathon (May 2026, "Company Brain" track), then hardened afterwards (see [Post-hackathon changes](#post-hackathon-changes)).

![CI](https://github.com/yxshrk/cortexa/actions/workflows/ci.yml/badge.svg)

## What it does

1. **Ingests organisational context.** Hyperspell's hosted OAuth connects Slack, Drive and Notion. A background job mirrors each source into `project_context`, embeds every document with `text-embedding-3-small`, and streams progress to the UI over Supabase Realtime.
2. **Listens to meetings.** A browser voice agent on the **OpenAI Realtime API** (WebRTC) transcribes the call, turns each turn into typed notes (decision, blocker, action item, …), and **calls a retrieval tool mid-meeting**. The relevant doc or thread appears on a live board on screen while the topic is still being discussed.
3. **Turns the week into work.** On demand, a three-stage **GPT-5** pipeline (gpt-4.1 fallback) runs: synthesise the week's notes and documents into a knowledge document, categorise it into `bug_fix` / `new_feature` / `maintenance` items, and draft a Linear ticket, GitHub PR and Devin handoff per item. Drafts are stored with `status='draft'` and only leave the system through an explicit execute call.

## Architecture

```mermaid
flowchart LR
  subgraph Browser["Next.js (browser)"]
    VA["Voice agent<br/>OpenAI Realtime · WebRTC"]
    UI["Connectors · Knowledge Doc · Actions"]
  end
  subgraph API["FastAPI"]
    CQ["POST /context/query"]
    ING["POST /ingest/hyperspell"]
    PLAN["POST /plan/generate"]
    EXE["POST /actions/{id}/execute"]
  end
  DB[("Supabase Postgres + pgvector<br/>9 tables · RLS · Realtime")]
  HS["Hyperspell<br/>Slack · Drive · Notion"]
  OAI["OpenAI<br/>gpt-5 · embeddings"]

  VA -- "tool call" --> CQ
  VA -- "typed notes" --> DB
  UI --> ING & PLAN & EXE
  CQ -- "search_context (HNSW)" --> DB
  CQ -. "best effort, 0.5 s cap" .-> HS
  ING --> HS
  ING & PLAN --> OAI
  ING & PLAN & EXE --> DB
  DB -- "Realtime: progress, notes, status" --> UI
```

### Design decisions worth reading

| Decision | Where |
|---|---|
| **Slow work is a job, and the job row is the design.** `/plan/generate` and `/ingest/hyperspell` insert a `generation_runs` row and return immediately. The pipeline appends structured progress events that the UI renders live, so the loading state is the real log. | [`routers/plan.py`](backend/routers/plan.py), [`services/progress.py`](backend/services/progress.py) |
| **Idempotency is enforced by Postgres, not Python.** A partial unique index allows one active run per (project, week, kind). A double-click gets a 409, correct across replicas with no check-then-insert race. Runs orphaned by a crash are reaped so they can't lock a week. | [`services/runs.py`](backend/services/runs.py), [`migrations/`](supabase/migrations) |
| **Vector search lives next to the relational data.** One SQL function searches meeting notes and documents, with each branch shaped so pgvector's HNSW index serves it, then merges and re-ranks. | [`20261130120000_search_context_use_hnsw.sql`](supabase/migrations/20261130120000_search_context_use_hnsw.sql) |
| **A latency budget on the live call.** Local pgvector search always answers. Hyperspell's live search runs concurrently with a 0.5 s cap; if it's late, the answer goes out without it. | [`routers/context.py`](backend/routers/context.py) |
| **Hybrid ranking.** Cosine similarity blended with lexical overlap (catches ticket keys and service names that embeddings blur), recency and note type. The public `score` stays raw similarity, so the ranking can change without breaking the voice client's contract. | `_hybrid_rerank` in [`routers/context.py`](backend/routers/context.py) |
| **Structured output: forced function call, then validated.** Each LLM stage pins `tool_choice` to one function, then checks meaning in code (category whitelist mirrors the Postgres enum, confidence clamped). A schema constrains shape, not meaning. | [`services/llm.py`](backend/services/llm.py), [`services/categorizer.py`](backend/services/categorizer.py) |
| **Human in the loop by schema.** `draft → executing → executed/failed` is a Postgres enum. Execution is claimed with one conditional `UPDATE`, so concurrent clicks dispatch a draft once. | [`routers/actions.py`](backend/routers/actions.py) |

## Stack

| Layer | Tech |
|---|---|
| Backend | Python 3.11+, FastAPI, Pydantic, supabase-py, OpenAI SDK, Hyperspell SDK |
| Database | Supabase Postgres, pgvector 0.8+ (HNSW, cosine, iterative scans), Row Level Security, Realtime |
| LLMs | `gpt-5` (reasoning effort low) with `gpt-4.1` fallback; `text-embedding-3-small` (1536-d); `gpt-realtime` over WebRTC with `gpt-4o-mini-transcribe` for voice; `gpt-4.1` for per-turn note extraction |
| Frontend | Next.js 15 (App Router), React 19, Tailwind, React Flow |
| Connectors | Hyperspell (hosted OAuth + list/get/search over Slack, Drive, Notion) |

## Repo layout

```
backend/            FastAPI service: routers/ (HTTP), services/ (pipeline stages, clients), tests/
frontend/           Next.js app, voice client (components/VoiceAgent.tsx, lib/realtime.ts)
supabase/           migration_to_v2.sql (base schema) + migrations/ (applied in order)
data/               demo seed data + seed.py
docs/               Hyperspell notes; docs/hackathon/ holds the original PRD and day-of plans
```

## Running it locally

**1. Database.** Create a Supabase project. In the SQL editor, run [`supabase/migration_to_v2.sql`](supabase/migration_to_v2.sql), then every file in [`supabase/migrations/`](supabase/migrations) in filename order. Optionally seed demo data: `python data/seed.py` (see [`data/README.md`](data/README.md)).

**2. Backend.**

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env        # Supabase service-role key, DEMO_TOKEN, OPENAI_KEY, HYPERSPELL_KEY
uvicorn main:app --reload --port 8000     # OpenAPI docs at http://localhost:8000/docs
```

**3. Frontend.**

```bash
cd frontend
pnpm install
cp .env.local.example .env.local   # Supabase publishable key, FastAPI URL, DEMO_TOKEN, OPENAI_API_KEY
pnpm dev                           # http://localhost:3000
```

**Tests and lint:**

```bash
cd backend && pytest && ruff check .
cd frontend && pnpm exec tsc --noEmit
```

The backend tests run the real routers and pipeline against an in-memory fake of the Supabase client, so they need no database or API keys.

## Scope and known limitations

This started as a one-day hackathon build, and some edges are deliberately simple:

- **Executors are stubs.** The Linear / GitHub / Devin executors log the drafted payload and return a placeholder URL. The approval contract and state machine are real; the outbound API calls are not wired up.
- **Demo-grade auth.** Mutating endpoints are gated by a shared bearer token that the browser also holds, and the anon role can read every table. Production would need Supabase Auth JWTs verified per request and RLS policies keyed on project membership.
- **No scheduler.** "Weekly" means the plan is scoped to the ISO week; generation runs when someone clicks Generate.
- **Jobs run in-process** (FastAPI `BackgroundTasks`). Orphaned runs are reaped, but a restart still loses the in-flight run. The next step is a worker that claims rows with `FOR UPDATE SKIP LOCKED`.
- **Code references** for drafted PRs come from a small fixture unless Hyperspell's GitHub connector is enabled (`HYPERSPELL_GITHUB_AVAILABLE`).
- **No offline evaluation** of the generated plan items yet.

## Post-hackathon changes

After the event (Nov 2026) the backend was hardened:

- `search_context` rewritten so the declared **HNSW indexes are actually used**. The original UNION-then-sort shape forced an exact scan.
- **Atomic action execution**: a conditional-UPDATE claim replaces a check-then-act guard that let two simultaneous clicks both execute. Claims abandoned by a crash are released.
- **Crash recovery for jobs**: pipelines run under a wall-clock cap, and stale `running` rows are reaped, so a crash no longer blocks re-runs for that week.
- A failed LLM stage now ends the run as `error` instead of `ready` with an empty plan, and a failed re-run no longer wipes the previous plan.
- `/context/query` runs local and Hyperspell search **concurrently**. Synchronous DB calls no longer block the event loop. OpenAI calls have explicit timeouts, and bulk embeddings are batched.
- Documents are dated by their own modified time rather than ingest time, so "this week" means this week.
- Removed leftover Anthropic config and unused dependencies (the shipped pipeline is OpenAI). Added a test suite, ruff and CI.

## Team

| | |
|---|---|
| **Yash Raj Khandelwal** (yxshrk) | Backend and database: FastAPI service, Postgres/pgvector schema and retrieval, ingest job, planning pipeline. Built the Connectors, Knowledge Doc and Actions views. |
| **Yudong** (gengyudong) | Voice client: OpenAI Realtime session, meeting audio capture, note extraction, live context board. |
| **Jin** (jinsyl123) | Product spec and demo UI. |
