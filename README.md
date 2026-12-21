# Cortexa

**A "company brain" for an engineering team.** Cortexa listens to meetings, mirrors the team's Slack, Google Drive and Notion into Postgres, and turns the week into categorised engineering tasks with drafted Linear tickets, GitHub PRs and Devin handoffs. Approve a GitHub draft and Claude writes the fix and opens a draft pull request. The other two are text to copy.

Built in one day by a team of three at the Nozomio Hackathon (May 2026, "Company Brain" track), then hardened afterwards (see [Post-hackathon changes](#post-hackathon-changes)).

![CI](https://github.com/yxshrk/cortexa/actions/workflows/ci.yml/badge.svg)

## What it does

1. **Ingests organisational context.** Hyperspell's hosted OAuth connects Slack, Drive and Notion. A background job mirrors each source into Postgres, splits documents into passages, and embeds them with `text-embedding-3-small`, streaming progress to the UI over Supabase Realtime. Later syncs only process what changed, and remove what was deleted.
2. **Listens to meetings.** A browser voice agent on the **OpenAI Realtime API** (WebRTC) transcribes the call, turns each turn into typed notes (decision, blocker, action item, …), and **calls a retrieval tool mid-meeting**. The relevant doc or thread appears on a live board on screen while the topic is still being discussed.
3. **Turns the week into work.** On demand, a three-stage **GPT-5** pipeline (gpt-4.1 fallback) runs: synthesise the week's notes and documents into a knowledge document, categorise it into `bug_fix` / `new_feature` / `maintenance` items, and draft a Linear ticket, GitHub PR and Devin handoff per item. The model reads what the documents say, not just their titles. Nothing leaves the system until a person acts on a draft.
4. **Writes the fix.** Each user signs in and connects their own GitHub. Executing a GitHub action has **Claude** read the linked repository and write the change, and the backend opens a **draft PR**. It then follows the PR's checks, and if one fails Claude reads the log and pushes a correction ([how it works and how to set it up](docs/github-code-fixes.md)).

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
  WK["Worker<br/>writes fixes · follows CI"]
  DB[("Supabase Postgres + pgvector<br/>RLS · Realtime · Auth")]
  HS["Hyperspell<br/>Slack · Drive · Notion"]
  OAI["OpenAI<br/>gpt-5 · embeddings"]
  CL["Claude<br/>writes code fixes"]
  GH["GitHub App<br/>draft PRs"]

  VA -- "tool call" --> CQ
  VA -- "typed notes" --> DB
  UI --> ING & PLAN & EXE
  CQ -- "search_project<br/>vectors + keywords" --> DB
  CQ -. "best effort, 0.5 s cap" .-> HS
  ING --> HS
  ING & PLAN --> OAI
  ING & PLAN --> DB
  EXE -- "queue a fix" --> DB
  DB -- "lease (SKIP LOCKED)" --> WK
  WK --> CL
  WK -- "draft PR" --> GH
  GH -- "check results, logs" --> WK
  DB -- "Realtime: progress, notes, status" --> UI
```

To follow each flow through the code, function by function, see the [walkthrough](docs/walkthrough.md).

### Design decisions worth reading

| Decision | Where |
|---|---|
| **Slow work is a job, and the job row is the design.** `/plan/generate` and `/ingest/hyperspell` insert a `generation_runs` row and return immediately. The pipeline appends structured progress events that the UI renders live, so the loading state is the real log. | [`routers/plan.py`](backend/routers/plan.py), [`services/progress.py`](backend/services/progress.py) |
| **Idempotency is enforced by Postgres, not Python.** A partial unique index allows one active run per (project, week, kind). A double-click gets a 409, correct across replicas with no check-then-insert race. Runs orphaned by a crash are reaped so they can't lock a week. | [`services/runs.py`](backend/services/runs.py), [`migrations/`](supabase/migrations) |
| **Search by meaning and by words, in one SQL function.** pgvector finds passages that mean the same; Postgres full-text search finds ticket keys and names that embeddings blur. The two rankings are merged by position (reciprocal rank fusion), so there are no weights to tune. Documents are searched by passage, and the passage that matched is what the meeting sees. | [`document_chunks.sql`](supabase/migrations/20261220090000_document_chunks.sql) |
| **A test proves the vector index is used.** An earlier version declared HNSW indexes that Postgres never chose: it planned the function without knowing the limit, and scanned every row. The function now plans with the real values, and a test counts index reads. Small projects still get an exact scan, which is faster for them. | [`tests/test_search.py`](supabase/tests/test_search.py) |
| **A latency budget on the live call.** Our own search doesn't wait for Hyperspell's live search, which runs alongside it with a 0.5 s cap. If OpenAI can't embed the query, keywords still answer. If nothing could be searched, the voice agent is told so, not given an empty list. | [`routers/context.py`](backend/routers/context.py) |
| **A plan is saved all at once or not at all.** Everything is drafted in memory first, then one transaction replaces the week's plan. A run that fails or times out at any point leaves the last plan as it was. | [`save_plan.sql`](supabase/migrations/20261220090100_save_plan.sql) |
| **Structured output: forced function call, then validated.** Each LLM stage pins `tool_choice` to one function, then checks meaning in code (category whitelist mirrors the Postgres enum, confidence clamped). A schema constrains shape, not meaning. | [`services/llm.py`](backend/services/llm.py), [`services/categorizer.py`](backend/services/categorizer.py) |
| **Human in the loop by schema.** `draft → executing → executed/failed` is a Postgres enum. Approving a fix claims it with one conditional `UPDATE` in the transaction that queues the job, so two clicks start one fix. | [`routers/actions.py`](backend/routers/actions.py), [`fix_jobs.sql`](supabase/migrations/20261219090000_fix_jobs.sql) |
| **The model proposes, the backend acts.** Claude edits an in-memory copy of the repo through a fixed set of file tools. It never holds a GitHub token, can't run code, and can't change CI config or open common secret files. The backend turns its edits into a commit. | [`services/code_agent.py`](backend/services/code_agent.py), [`services/workspace.py`](backend/services/workspace.py) |
| **Fixes are tested by the repo's own CI, and failures go back to Claude.** It gets the log and its own diff, and corrects the same PR at most twice. Checks that already failed without the change are ignored, and it stops as soon as a person pushes to the branch. | [`services/code_fix.py`](backend/services/code_fix.py) |
| **A code graph, rebuilt for every fix.** Parsing finds what uses a function through imports, aliases and re-exports, so Claude can update callers, and an edit that removes a name another file still uses is sent back before a PR exists. Building it takes 5 to 10 s for Django's 3,000 files, so there is no stored copy to go stale. | [How the code map works](docs/code-map.md), [`services/code_graph.py`](backend/services/code_graph.py) |
| **The fix queue is a Postgres table.** Workers lease jobs with `FOR UPDATE SKIP LOCKED`. A dead worker's job is picked up by another, and one that was only slow can't overwrite it. Spending limits are checked in the same transaction that queues the job. | [`fix_jobs.sql`](supabase/migrations/20261219090000_fix_jobs.sql), [`worker.py`](backend/worker.py) |
| **Every PR traces back to a conversation.** Plan items cite the notes and documents they came from by label, invented labels are dropped, and the links are stored as rows. | [`plan_item_sources.sql`](supabase/migrations/20261219090100_plan_item_sources.sql) |
| **Access is checked twice, differently.** The browser reads Postgres directly, so RLS keys every table on project membership. The backend bypasses RLS, so every route checks membership itself, and a test walks the whole API to prove none is open. | [`project_members_and_rls.sql`](supabase/migrations/20261218090000_project_members_and_rls.sql), [`services/access.py`](backend/services/access.py), [`tests/test_access.py`](backend/tests/test_access.py) |

## Stack

| Layer | Tech |
|---|---|
| Backend | Python 3.11+, FastAPI, Pydantic, supabase-py, OpenAI SDK, Hyperspell SDK |
| Database | Supabase Postgres, pgvector 0.8+ (HNSW, iterative scans), full-text search, Row Level Security, Realtime, Auth |
| LLMs | `gpt-5` (reasoning effort low) with `gpt-4.1` fallback; `text-embedding-3-small` (1536-d); `gpt-realtime` over WebRTC with `gpt-4o-mini-transcribe` for voice; `gpt-4.1` for per-turn note extraction; `claude-opus-5-5` for code fixes |
| Frontend | Next.js 15 (App Router), React 19, Tailwind, React Flow |
| Connectors | Hyperspell (hosted OAuth + list/get/search over Slack, Drive, Notion) |

## Repo layout

```
backend/            FastAPI service: routers/ (HTTP), services/ (pipeline stages, clients), tests/
frontend/           Next.js app, voice client (components/VoiceAgent.tsx, lib/realtime.ts)
supabase/           migration_to_v2.sql (base schema) + migrations/ (applied in order)
data/               demo seed data + seed.py
docs/               a walkthrough of the five main flows through the code, GitHub code fixes (design + setup), Hyperspell notes; docs/hackathon/ holds the original PRD and day-of plans
```

## Running it locally

**1. Database.** Create a Supabase project. In the SQL editor, run [`supabase/migration_to_v2.sql`](supabase/migration_to_v2.sql), then every file in [`supabase/migrations/`](supabase/migrations) in filename order. Optionally seed demo data: `python data/seed.py` (see [`data/README.md`](data/README.md)).

**2. Backend.**

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env        # Supabase service-role key, OPENAI_KEY, HYPERSPELL_KEY
uvicorn main:app --reload --port 8000     # OpenAPI docs at http://localhost:8000/docs
```

**3. Frontend.**

```bash
cd frontend
pnpm install
cp .env.local.example .env.local   # Supabase publishable key, FastAPI URL, OPENAI_API_KEY
pnpm dev                           # http://localhost:3000
```

**4. Logins and GitHub.** Sign-in needs two settings in Supabase, and code fixes need a GitHub App and Claude credentials: [setup steps](docs/github-code-fixes.md#setup). Without the GitHub App everything else still works, and the Actions tab says code fixes are off.

**Tests and lint:**

```bash
cd backend && pytest && ruff check .
cd frontend && pnpm lint && pnpm typecheck && pnpm test
```

The backend tests run the real routers and pipeline against an in-memory fake of the Supabase client, so they need no database or API keys. The GitHub and Claude clients run for real against fake HTTP servers. So does the Hyperspell client. The access policies, search, plan saving and the fix queue are tested separately on a real Postgres with pgvector: `DATABASE_URL=… pytest supabase/tests`.

## Scope and known limitations

This started as a one-day hackathon build, and some edges are deliberately simple:

- **It hasn't run end to end against the real services since December's changes.** Every part is tested, with fakes standing in for GitHub, Claude, OpenAI and Hyperspell.
- **Linear and Devin drafts are for copying.** Nothing is sent to either.
- **Code fixes are only as tested as the repository's CI.** Claude has no sandbox of its own to run tests in ([all limits](docs/github-code-fixes.md#limits)).
- **Only code fixes have a spending limit.** Plans and voice sessions don't, so turn off open sign-ups on a public deployment ([how](docs/github-code-fixes.md#limits)).
- **No teammate invites.** Projects support several members, but adding one is a SQL insert for now ([how](supabase/README.md#adding-a-teammate)). Every member has the same rights.
- **No scheduler.** A plan covers the last seven days and is filed under the current week. It is made when someone clicks Generate.
- **Plans and ingest run in the API process** (FastAPI `BackgroundTasks`). Orphaned runs are reaped, but a restart still loses the one in flight. Code fixes have a durable queue.
- **A sync reads at most 500 documents per source**, and says when there are more.
- **The code graph covers Python, TypeScript and JavaScript**, and doesn't see HTTP calls between a frontend and a backend.
- **Evaluation is partial.** File suggestions are [measured on Django](backend/README.md#accuracy-tests), and keyword search on a small demo set. The vector half of search and the replay of whole fixes have evaluations that haven't been run yet. Plan quality has none.

## Post-hackathon changes

After the event (Nov–Dec 2026) it was hardened and extended:

- **Search rebuilt**: passages instead of one vector per document, keywords alongside vectors, and an HNSW index that is really used. A first attempt at that last one, in November, didn't work; now a test checks it.
- **Atomic approval**: a conditional-UPDATE claim replaces a check-then-act guard that let two simultaneous clicks both execute.
- **Crash recovery for jobs**: pipelines run under a wall-clock cap, and stale `running` rows are reaped, so a crash no longer blocks re-runs for that week.
- A failed LLM stage now ends the run as `error` instead of `ready` with an empty plan, and a re-run replaces the previous plan in one transaction, or leaves it alone.
- `/context/query` runs local and Hyperspell search **concurrently**. OpenAI calls have explicit timeouts, and bulk embeddings are batched.
- **Sync reports the truth**: a source that can't be reached is an error, not an empty result. Deleted documents disappear, and unchanged ones aren't embedded again.
- Documents are dated by their own modified time rather than ingest time, so "this week" means this week.
- **Real logins and real GitHub PRs** (Dec 2026): Supabase Auth with per-project membership replaced the shared demo token and public reads, and GitHub actions went from a stub to Claude-written draft PRs. The Linear and Devin stubs, which returned made-up links, are gone.
- **Code fixes that hold up** (Dec 2026): a durable queue and worker, a code graph, corrections when CI fails, spending limits, links from each plan item to the conversations behind it, and accuracy tests on real repositories.
- Removed leftover Anthropic config and unused dependencies (the planning pipeline is OpenAI). Added a test suite, ruff and CI.

## Team

| | |
|---|---|
| **Yash Raj Khandelwal** (yxshrk) | Backend and database: FastAPI service, Postgres/pgvector schema and retrieval, ingest job, planning pipeline. Built the Connectors, Knowledge Doc and Actions views. |
| **Yudong** (gengyudong) | Voice client: OpenAI Realtime session, meeting audio capture, note extraction, live context board. |
| **Jin** (jinsyl123) | Product spec and demo UI. |
