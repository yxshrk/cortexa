# frontend/

Next.js 15 (App Router) app: the project views and the in-browser meeting voice agent.

## Layout

```
app/
  page.tsx                         project list
  projects/[id]/page.tsx           project shell (tabs)
  projects/[id]/_tabs/             one folder per tab: the tab, its parts, its types
    company-knowledge/             Connectors + Meeting Notes; meetings, live notes, voice agent
    connectors/                    connect apps, sync, look through the copied documents
      syncState.ts                 what to show about syncing (pure function, tested)
    knowledge-doc/                 the week's knowledge document, plan items, live run progress
    actions/                       drafted Linear / GitHub / Devin actions, run a GitHub fix
  connect/return/page.tsx          OAuth popup return page
  github/callback/page.tsx         GitHub App return page
  api/voice/summarize/route.ts     server route: transcript turn → typed notes + embeddings (gpt-4.1)
components/
  AuthGate.tsx                     sign-in form until there is a session
  GitHubPanel.tsx                  connect GitHub, choose the project's repo
  VoiceAgent.tsx                   OpenAI Realtime session, tool calls to /context/query
  MeetingContextBoard.tsx, LiveContextDiagram.tsx   live React Flow board of retrieved context
  BriefingPanel.tsx                pre-meeting briefing
  Notice.tsx, FlowBar.tsx, SourceChip.tsx, PlanItemSources.tsx   small shared pieces
lib/
  supabase.ts                      browser Supabase client (publishable key, signed-in session)
  api.ts                           backend calls with the user's access token
  http.ts                          turns a failed response into one readable error
  useProjectRows.ts                a project's rows from one table, kept live by Realtime
  realtimeRows.ts                  applies one live change to a list of rows
  db.ts                            row types and helpers that several tabs share
  connectors.ts                    the apps a project can connect
  github.ts                        GitHub connect flow
  voiceSession.ts                  the meeting's OpenAI Realtime session: WebRTC, transcription, VAD, the search tool
  meetingAudio.ts                  mixes meeting-tab audio and mic into one stream
  voiceNoteSchema.ts               strict JSON schema for extracted notes
  contextQuery.ts                  /context/query client and its result type
```

Users sign in with Supabase Auth (GitHub or an email link). The browser then reads tables directly as that user, limited by RLS to their projects, and subscribes to Realtime for live progress, notes and action status. It can insert only into `meeting_notes` and `meeting_transcript_chunks` (enforced by RLS and grants). Everything else goes through the FastAPI backend.

## Setup

```bash
pnpm install
cp .env.local.example .env.local
pnpm dev            # http://localhost:3000
pnpm lint && pnpm typecheck && pnpm test
```

| Variable | Used for |
|---|---|
| `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` | Browser Supabase client; also checks the login in `/api/voice/summarize` |
| `NEXT_PUBLIC_FASTAPI_URL` | Backend base URL (default `http://localhost:8000`) |
| `OPENAI_API_KEY` | Server-only, used by `/api/voice/summarize` |

`/api/voice/summarize` checks the login, not project membership. It reads no project data, and the browser saves the notes it returns under the user's own session, where row-level security checks membership.

## Ownership

The voice client (`VoiceAgent.tsx`, `lib/voiceSession.ts`, `lib/meetingAudio.ts`, `lib/voiceNoteSchema.ts`, `/api/voice/summarize`, the context board and `BriefingPanel`) was built by Yudong. The Connectors, Knowledge Doc and Actions views were built by Yash.
