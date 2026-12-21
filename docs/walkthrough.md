# Walkthrough: five flows through the code

Each flow below is the path one user action takes, in the order the code runs it, from the button to the database and back. Every step names a function and links to its file, so you can follow along in an editor. `backend/tests/test_docs.py` checks that every function named here still exists in the file it links to.

Words like *document*, *passage*, *run* and *fix job* have exact meanings here: see the [glossary](../backend/README.md#glossary). For tables and SQL functions, see [`supabase/SCHEMA.md`](../supabase/SCHEMA.md).

**Reading order.** Flow 1 explains the checks every other flow passes. Flows 2 and 4 share a pattern: a request starts a background job that writes its progress to a row the page watches. Flow 5 is the one that needs to survive crashes, so it uses a queue instead.

## 1. Every request: login and project access

1. The browser signs in with Supabase Auth. [`apiJson`](../frontend/lib/api.ts) sends the session's access token on every backend call, through [`sessionHeaders`](../frontend/lib/api.ts).
2. [`get_current_user`](../backend/dependencies.py) checks the token with Supabase and returns the user. Every route except `/health` depends on it.
3. Anything inside a project goes through [`require_project`](../backend/services/access.py), which checks membership in `project_members` ([`_is_member`](../backend/services/access.py)). Someone outside the project gets the same 404 as for a project that doesn't exist, so they can't tell which ids are real.
4. The backend then uses the service-role client from [`get_supabase`](../backend/dependencies.py), which bypasses row-level security. That's why step 3 matters.
5. The browser also reads tables directly. There, row-level security does the same check, with the SQL function [`is_project_member`](../supabase/migrations/20261218090000_project_members_and_rls.sql).
6. Pages stay live with [`useProjectRows`](../frontend/lib/useProjectRows.ts). It loads a project's rows, then applies Supabase Realtime changes as they arrive ([`mergeRow`](../frontend/lib/realtimeRows.ts)).

## 2. Syncing Slack, Drive and Notion

1. **Connectors tab.** [`useSync`](../frontend/app/projects/[id]/_tabs/connectors/useSync.ts) posts to `/ingest/hyperspell`.
2. [`ingest_hyperspell`](../backend/routers/ingest.py) checks access and inserts a run row with [`insert_run`](../backend/services/runs.py). A unique index allows one active sync per project per day, so a second click gets a 409. The route returns the run's id at once and starts the job in the background.
3. [`_run_ingest_pipeline_safe`](../backend/routers/ingest.py) puts a 20-minute limit on the job, and marks the run as failed if it raises.
4. [`_run_ingest_pipeline`](../backend/routers/ingest.py) syncs every source at the same time. For each one, [`_sync_source`](../backend/routers/ingest.py):
   - lists the source's documents ([`list_source`](../backend/services/hyperspell.py)) and fetches the ready ones ([`fetch_documents`](../backend/services/hyperspell.py));
   - skips any document whose content hash hasn't changed ([`document_hashes`](../backend/services/supabase_writer.py));
   - saves the rest with [`_save`](../backend/routers/ingest.py): it splits the text into passages ([`split`](../backend/services/chunks.py)), embeds them ([`embed_many`](../backend/services/embeddings.py)), and stores the document and its passages in one transaction (SQL [`save_document`](../supabase/migrations/20261220090000_document_chunks.sql));
   - removes documents that were deleted at the source ([`delete_documents`](../backend/services/supabase_writer.py)), but only when the whole source could be listed.
5. Each step appends an event to the run's `progress` ([`append_event`](../backend/services/progress.py), SQL [`append_generation_run_event`](../supabase/migrations/20261130120100_append_generation_run_event.sql)). Finally [`finish_run`](../backend/services/runs.py) marks the run ready.
6. **Back on the page.** The tab watches `generation_runs`, and [`syncState`](../frontend/app/projects/[id]/_tabs/connectors/syncState.ts) turns the newest run into the banner: running, done with counts, or what failed.

## 3. A meeting: the voice agent, notes and search

1. **Starting.** [`VoiceAgent`](../frontend/components/VoiceAgent.tsx) gets a short-lived OpenAI secret ([`getRealtimeToken`](../frontend/components/VoiceAgent.tsx)) from [`mint_token`](../backend/routers/realtime.py), so the real key never reaches the browser.
2. [`connectRealtime`](../frontend/lib/voiceSession.ts) opens a WebRTC session with OpenAI's Realtime API. The model hears the meeting, transcribes it, and has one tool: `search_project_context`.
3. **Notes.** Each finished transcript turn goes to the Next.js route [`POST /api/voice/summarize`](../frontend/app/api/voice/summarize/route.ts). It turns the text into typed notes (decision, action item, blocker, mention, fyi) and embeds them. The browser inserts them into `meeting_notes` with the user's own session, so row-level security checks membership.
4. **Search.** When the model calls its tool, [`queryProjectContext`](../frontend/lib/contextQuery.ts) posts to `/context/query`. [`context_query`](../backend/routers/context.py) runs two searches at once:
   - our own, [`_search_local`](../backend/routers/context.py), which calls SQL [`search_project`](../supabase/migrations/20261220090000_document_chunks.sql). That ranks notes and passages by meaning (pgvector) and by shared words (full-text search), and merges the two rankings;
   - Hyperspell's live search, [`_search_hyperspell`](../backend/routers/context.py), with a 0.5 s limit.

   [`_merge`](../backend/routers/context.py) combines them with the same rank formula. If neither search worked, the answer is a 503, so "search is down" never looks like "nothing found".
5. The results go back to the model as the tool's answer, and onto the page in [`MeetingContextBoard`](../frontend/components/MeetingContextBoard.tsx).

## 4. The weekly plan

1. **Knowledge Doc tab.** [`KnowledgeDocTab`](../frontend/app/projects/[id]/_tabs/knowledge-doc/KnowledgeDocTab.tsx) posts to `/plan/generate`.
2. [`generate_plan`](../backend/routers/plan.py) inserts a run for this ISO week ([`insert_run`](../backend/services/runs.py)): one active plan per project per week. A retry with the same `idempotency_key` gets the same run back. Then it starts the job in the background ([`_run_pipeline_safe`](../backend/routers/plan.py)).
3. [`_run_pipeline`](../backend/routers/plan.py):
   - loads the last 7 days of notes and documents ([`_select_recent`](../backend/routers/plan.py));
   - **synthesize**: [`synthesize`](../backend/services/synthesizer.py) asks the model for the week's summary, themes, decisions, blockers and open questions. Every model call goes through [`call_with_tool`](../backend/services/llm.py), which forces a structured answer;
   - labels the notes and documents the summary was written from ([`label_sources`](../backend/services/sources.py)), so items can cite them as N1, D3;
   - **categorize**: [`categorize`](../backend/services/categorizer.py) turns the summary into plan items, and [`clean_items`](../backend/services/categorizer.py) drops malformed items, and any citation of a source the model wasn't shown;
   - **draft actions**: [`_draft_all`](../backend/routers/plan.py) drafts up to one Linear ticket, GitHub PR and Devin task per item ([`draft_actions`](../backend/services/action_drafter.py)). If a repository is linked, it first downloads a copy ([`_load_repository`](../backend/routers/plan.py)) and suggests the files each item is about ([`find`](../backend/services/code_refs.py));
   - **save**: SQL [`save_plan`](../supabase/migrations/20261220090100_save_plan.sql) replaces the week's plan and marks the run ready, in one transaction. A run that timed out half way saves nothing, rather than half a plan.
4. The tab shows the run's progress live, then the plan items as they land.

## 5. Executing a GitHub action: from a draft to a pull request

1. **Actions tab.** [`ActionsTab`](../frontend/app/projects/[id]/_tabs/actions/ActionsTab.tsx) posts to `/actions/{id}/execute`.
2. [`execute_action`](../backend/routers/actions.py) checks access, then [`_queue_fix`](../backend/routers/actions.py) checks that GitHub is set up ([`preflight`](../backend/services/code_fix.py)) and queues the job ([`enqueue`](../backend/services/fix_jobs.py), SQL [`enqueue_fix`](../supabase/migrations/20261219090000_fix_jobs.sql)). In the same transaction it marks the action as executing, which only works on a draft or a failed one, so a double click can't queue two fixes. It also checks the per-user limits: fixes being written at once, and spending over 24 hours. The route answers 202 at once.
3. **The worker.** [`worker.py`](../backend/worker.py) runs a few [`_slot`](../backend/worker.py) loops. Each one claims a due job ([`claim`](../backend/services/fix_jobs.py), SQL [`claim_fix_job`](../supabase/migrations/20261219090000_fix_jobs.sql)) with `FOR UPDATE SKIP LOCKED` and a two-minute lease. [`run_job`](../backend/worker.py) renews the lease while the stage runs, then saves the outcome ([`save`](../backend/services/fix_jobs.py), SQL [`save_fix_job`](../supabase/migrations/20261219090000_fix_jobs.sql)). A save only counts if the worker still holds the lease, so a worker that was only slow can't overwrite the one that took over.
4. **Stage `write`.** [`write`](../backend/services/code_fix.py) downloads the repository into memory ([`Workspace`](../backend/services/workspace.py)) and runs Claude's tool loop ([`write_fix`](../backend/services/code_agent.py)). Claude reads files, finds usages through the code graph ([`CodeGraph`](../backend/services/code_graph.py)), and proposes edits. An edit that removes a name another file still uses is sent back to it before any PR exists. Then [`_publish`](../backend/services/code_fix.py) commits to a new branch ([`branch_name`](../backend/services/code_fix.py)) and opens a draft PR.
5. **Stage `ci`.** [`watch_ci`](../backend/services/code_fix.py) reads the PR's checks. While they run, the job goes back to the queue with a delay rather than waiting in a worker. If a check fails, [`repair`](../backend/services/code_agent.py) gives Claude the log, and the correction is pushed to the same PR.
6. Every step updates the action's row, so the Actions tab shows progress, the PR link and the checks live.

## Where to look for…

| Question | Start at |
|---|---|
| Why a run is stuck or failed | `generation_runs` row: `status`, `error`, `progress`; [`reap_stale_runs`](../backend/services/runs.py) |
| What the model is asked | the `SYSTEM` prompt and tool schema at the top of [`synthesizer.py`](../backend/services/synthesizer.py), [`categorizer.py`](../backend/services/categorizer.py), [`action_drafter.py`](../backend/services/action_drafter.py) and [`code_agent.py`](../backend/services/code_agent.py) |
| What Claude may read or change in a repository | [`check_writable`](../backend/services/workspace.py) |
| What a fix costs, and the limits | [`docs/github-code-fixes.md`](./github-code-fixes.md) |
| How the code graph finds usages | [`docs/code-map.md`](./code-map.md) |
| Every table, index, policy and SQL function | [`supabase/SCHEMA.md`](../supabase/SCHEMA.md) |
