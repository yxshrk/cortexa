import type { MeetingNote } from "./types";

const NOTE_STYLE: Record<MeetingNote["type"], { emoji: string; tone: string }> = {
  decision: { emoji: "✅", tone: "border-emerald-200 bg-emerald-50 text-emerald-900" },
  action_item: { emoji: "📌", tone: "border-violet-200 bg-violet-50 text-violet-900" },
  blocker: { emoji: "🚧", tone: "border-rose-200 bg-rose-50 text-rose-900" },
  mention: { emoji: "💬", tone: "border-cyan-200 bg-cyan-50 text-cyan-900" },
  fyi: { emoji: "ℹ️", tone: "border-ink-200 bg-ink-50 text-ink-900" },
};

/** The selected meeting's notes, as they are written. `null`: no meeting selected. */
export function MeetingNotes({ notes }: { notes: MeetingNote[] | null }) {
  return (
    <aside className="col-span-3 rounded-xl border border-ink-200 bg-white p-3 flex flex-col">
      <h2 className="text-xs font-semibold uppercase text-ink-400 tracking-wide mb-2 px-1">
        Notes · {notes?.length ?? 0}
      </h2>
      {!notes ? (
        <div className="text-xs text-ink-400 px-1">Select a meeting to see its notes.</div>
      ) : notes.length === 0 ? (
        <div className="text-xs text-ink-400 px-1">
          No notes yet. They&apos;ll appear here as the agent transcribes and summarizes.
        </div>
      ) : (
        <ul className="space-y-2 overflow-y-auto">
          {notes.map((n) => (
            <li key={n.id} className={`rounded-lg border ${NOTE_STYLE[n.type].tone} p-2 text-xs`}>
              <div className="flex items-center gap-1.5 mb-0.5">
                <span>{NOTE_STYLE[n.type].emoji}</span>
                <code className="text-[10px] uppercase tracking-wider font-semibold">{n.type}</code>
                <span className="ml-auto text-[10px] opacity-70 tabular-nums">
                  {new Date(n.ts).toLocaleTimeString(undefined, { hour12: false })}
                </span>
              </div>
              <div className="leading-snug">{n.text}</div>
            </li>
          ))}
        </ul>
      )}
    </aside>
  );
}
