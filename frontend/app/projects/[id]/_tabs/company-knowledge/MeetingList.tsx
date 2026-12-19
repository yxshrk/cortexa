import type { Meeting } from "./types";

export function MeetingList({
  meetings,
  selectedId,
  busy,
  error,
  onSelect,
  onStart,
}: {
  meetings: Meeting[];
  selectedId: string | undefined;
  busy: boolean;
  error: string | null;
  onSelect: (id: string) => void;
  onStart: () => void;
}) {
  return (
    <aside className="col-span-3 rounded-xl border border-ink-200 bg-white p-3 flex flex-col">
      <div className="flex items-center justify-between mb-3 px-1">
        <h2 className="text-xs font-semibold uppercase text-ink-400 tracking-wide">
          Meetings · {meetings.length}
        </h2>
        <button
          onClick={onStart}
          disabled={busy}
          className="text-xs rounded-md bg-ink-900 text-white px-2 py-1 hover:opacity-90 disabled:opacity-50"
          title="Start a new meeting and launch the voice agent"
        >
          {busy ? "…" : "+ New"}
        </button>
      </div>

      {error && (
        <div
          role="alert"
          className="mb-2 rounded-md border border-rose-200 bg-rose-50 px-2 py-1.5 text-[11px] text-rose-800"
        >
          {error}
        </div>
      )}

      {meetings.length === 0 ? (
        <div className="rounded-lg border border-dashed border-ink-200 p-4 text-center text-ink-400 text-xs">
          No meetings yet. Click <strong>+ New</strong> to start one and launch the voice agent.
        </div>
      ) : (
        <ul className="space-y-1 overflow-y-auto">
          {meetings.map((m) => {
            const active = selectedId === m.id;
            return (
              <li key={m.id}>
                <button
                  onClick={() => onSelect(m.id)}
                  className={
                    "w-full text-left rounded-lg px-3 py-2 transition flex items-start gap-2 " +
                    (active ? "bg-ink-900 text-white" : "hover:bg-ink-100 text-ink-900")
                  }
                >
                  <span className="mt-0.5 inline-flex items-center gap-1">
                    <StatusDot status={m.status} dark={active} />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block text-sm font-medium truncate">{m.title ?? "(untitled)"}</span>
                    <span className={"block text-[11px] truncate " + (active ? "text-white/60" : "text-ink-400")}>
                      {m.started_at ? new Date(m.started_at).toLocaleString() : "—"}
                    </span>
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </aside>
  );
}

function StatusDot({ status, dark }: { status: Meeting["status"]; dark: boolean }) {
  if (status === "live") {
    return (
      <span className="relative inline-block h-2 w-2">
        <span className="absolute inset-0 rounded-full bg-emerald-500 animate-pulse" />
      </span>
    );
  }
  return <span className={"inline-block h-2 w-2 rounded-full " + (dark ? "bg-white/40" : "bg-ink-300")} />;
}
