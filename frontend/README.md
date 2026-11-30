# frontend/

Next.js 15 (App Router) app: the project views and the in-browser meeting voice agent.

## Layout

```
app/
  page.tsx                         project list
  projects/[id]/page.tsx           project shell (tabs)
  projects/[id]/_tabs/
    CompanyKnowledgeTab.tsx        Connectors + Meeting Notes
    ConnectorsTab.tsx              Hyperspell OAuth + ingest progress (Realtime)
    _panels/MeetingNotesPanel.tsx  meetings, live notes, voice agent
    KnowledgeDocTab.tsx            weekly knowledge doc + plan generation trace (Realtime)
    ActionsTab.tsx                 drafted Linear / GitHub / Devin actions, Execute
  connect/return/page.tsx          OAuth popup return page
  api/voice/summarize/route.ts     server route: transcript turn → typed notes + embeddings (gpt-4.1)
components/
  VoiceAgent.tsx                   OpenAI Realtime session, tool calls to /context/query
  MeetingContextBoard.tsx, LiveContextDiagram.tsx   live React Flow board of retrieved context
  BriefingPanel.tsx                pre-meeting briefing
lib/
  supabase.ts                      browser Supabase client (publishable key) + backend URL/token
  realtime.ts                      WebRTC handshake + session config (gpt-realtime, transcription, VAD)
  meetingAudio.ts                  mixes meeting-tab audio and mic into one stream
  voiceNoteSchema.ts               strict JSON schema for extracted notes
  contextQuery.ts                  /context/query client
```

The browser reads tables directly with the Supabase publishable (anon) key and subscribes to Realtime for live progress, notes and action status. It can insert only into `meeting_notes` and `meeting_transcript_chunks` (enforced by RLS and grants). Everything else goes through the FastAPI backend.

## Setup

```bash
pnpm install
cp .env.local.example .env.local
pnpm dev            # http://localhost:3000
pnpm exec tsc --noEmit
```

| Variable | Used for |
|---|---|
| `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY` | Browser Supabase client (anon role) |
| `NEXT_PUBLIC_FASTAPI_URL` | Backend base URL (default `http://localhost:8000`) |
| `NEXT_PUBLIC_DEMO_TOKEN` | Bearer token for gated backend endpoints (demo-grade; visible in the bundle) |
| `OPENAI_API_KEY` | Server-only, used by `/api/voice/summarize` |

## Ownership

The voice client (`VoiceAgent.tsx`, `lib/realtime.ts`, `lib/meetingAudio.ts`, `lib/voiceNoteSchema.ts`, `/api/voice/summarize`, the context board and `BriefingPanel`) was built by Yudong. The Connectors, Knowledge Doc and Actions views were built by Yash.
