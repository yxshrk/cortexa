"use client";

import { useEffect, useState } from "react";
import { LoadError } from "@/components/Notice";
import { VoiceAgent } from "@/components/VoiceAgent";
import { apiJson } from "@/lib/api";
import { errorMessage } from "@/lib/http";
import { mergeRow } from "@/lib/realtimeRows";
import { useProjectRows, type RowsQuery } from "@/lib/useProjectRows";
import { MeetingList } from "./MeetingList";
import { MeetingNotes } from "./MeetingNotes";
import type { Meeting, MeetingNote } from "./types";

const MEETINGS: RowsQuery = { table: "meetings", orderBy: "started_at", limit: 50 };
const NOTES: RowsQuery = {
  table: "meeting_notes",
  columns: "id,meeting_id,project_id,type,text,ts",
  orderBy: "ts",
  limit: 200,
};

/** Run a meeting with the voice agent and watch its notes come in. */
export default function MeetingNotesPanel({ projectId }: { projectId: string }) {
  const { rows: meetings, setRows: setMeetings, error: meetingsError } =
    useProjectRows<Meeting>(MEETINGS, projectId);
  const { rows: notes, error: notesError } = useProjectRows<MeetingNote>(NOTES, projectId);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Open the live meeting, or the newest, and then stay on it: switching when
  // another meeting starts would cut off a voice agent that is listening.
  useEffect(() => {
    const first = meetings.find((m) => m.status === "live") ?? meetings[0];
    if (first) setSelectedId((prev) => prev ?? first.id);
  }, [meetings]);

  const selected = meetings.find((m) => m.id === selectedId);
  const selectedNotes = selected
    ? notes
        .filter((n) => n.meeting_id === selected.id)
        .sort((a, b) => Date.parse(b.ts) - Date.parse(a.ts))
    : null;

  async function run(action: () => Promise<void>, failed: string) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(`${failed}: ${errorMessage(e)}`);
    } finally {
      setBusy(false);
    }
  }

  const startMeeting = () =>
    run(async () => {
      const meeting = await apiJson<Meeting>("/meetings/start", {
        method: "POST",
        body: JSON.stringify({ projectId }),
      });
      setMeetings((prev) => mergeRow(prev, { eventType: "INSERT", new: meeting }));
      setSelectedId(meeting.id);
    }, "Couldn't start meeting");

  const endMeeting = (id: string) =>
    run(async () => {
      const meeting = await apiJson<Meeting>(`/meetings/${id}/end`, { method: "POST" });
      setMeetings((prev) => mergeRow(prev, { eventType: "UPDATE", new: meeting }));
    }, "Couldn't end meeting");

  return (
    <div className="space-y-3">
      <LoadError errors={[meetingsError, notesError]} />
      <div className="grid grid-cols-12 gap-4 min-h-[calc(100vh-260px)]">
        <MeetingList
          meetings={meetings}
          selectedId={selected?.id}
          busy={busy}
          error={error}
          onSelect={setSelectedId}
          onStart={startMeeting}
        />
        <section className="col-span-6 min-w-0">
          {selected ? (
            <VoiceAgent key={selected.id} projectId={projectId} meetingId={selected.id} />
          ) : (
            <NoMeeting />
          )}
          {selected?.status === "live" && (
            <div className="mt-3 flex justify-end">
              <button
                onClick={() => endMeeting(selected.id)}
                disabled={busy}
                className="text-xs rounded-md border border-ink-200 px-3 py-1.5 text-ink-600 hover:text-rose-700 hover:border-rose-300 disabled:opacity-50"
              >
                End meeting
              </button>
            </div>
          )}
        </section>
        <MeetingNotes notes={selectedNotes} />
      </div>
    </div>
  );
}

function NoMeeting() {
  return (
    <div className="rounded-xl border border-dashed border-ink-200 bg-white p-10 text-center text-ink-400">
      <div className="text-2xl mb-2">🎙️</div>
      <div className="text-sm font-medium text-ink-600 mb-1">No meeting selected</div>
      <div className="text-xs">
        Click <strong>+ New</strong> to start one. The voice agent will
        capture audio, transcribe, and write structured meeting notes.
      </div>
    </div>
  );
}
