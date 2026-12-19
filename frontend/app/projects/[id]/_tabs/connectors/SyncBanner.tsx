import type { SyncState } from "./syncState";

export function SyncBanner({ state, onDismiss }: { state: SyncState; onDismiss: (key: string) => void }) {
  switch (state.kind) {
    case "idle":
      return null;
    case "running":
      return (
        <div className="rounded-md border border-ink-200 bg-ink-50 px-3 py-1.5 text-xs text-ink-600">
          Syncing… {state.message}
        </div>
      );
    case "failed":
      return <Failed state={state} onDismiss={() => onDismiss(state.key)} />;
    case "done":
      return <Done state={state} onDismiss={() => onDismiss(state.key)} />;
  }
}

function Failed({
  state: { failure },
  onDismiss,
}: {
  state: Extract<SyncState, { kind: "failed" }>;
  onDismiss: () => void;
}) {
  return (
    <div className="rounded-md border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs text-rose-800 flex items-start justify-between gap-3">
      <div className="min-w-0">
        <span className="font-medium">{failure.headline}.</span>{" "}
        <span className="opacity-80 break-words">{failure.message}</span>
        {failure.hint && <span className="opacity-60"> · {failure.hint}</span>}
      </div>
      <button onClick={onDismiss} className="text-rose-700 hover:opacity-70 shrink-0" aria-label="Dismiss">×</button>
    </div>
  );
}

function Done({
  state: { summary },
  onDismiss,
}: {
  state: Extract<SyncState, { kind: "done" }>;
  onDismiss: () => void;
}) {
  const { inserted = 0, updated = 0, unchanged = 0, removed = 0, errors: failed = 0 } = summary.counts;
  const changes = [
    `${inserted} new`,
    `${updated} updated`,
    `${unchanged} unchanged`,
    removed > 0 && `${removed} removed`,
    failed > 0 && `${failed} failed`,
  ].filter(Boolean);
  const problems = [
    ...Object.entries(summary.errors).map(([source, message]) => `${source} couldn't be synced: ${message}`),
    ...summary.notes,
  ];
  const bySource = Object.entries(summary.by_source).map(([source, n]) => `${source} ${n}`);
  const tone =
    problems.length > 0 || failed > 0
      ? "border-amber-200 bg-amber-50 text-amber-900"
      : "border-emerald-200 bg-emerald-50 text-emerald-900";
  return (
    <div className={`rounded-md border ${tone} px-3 py-1.5 text-xs flex items-start justify-between gap-3`}>
      <div className="min-w-0">
        <span className="font-medium">Synced: {changes.join(", ")}.</span>
        {bySource.length > 0 && <span className="opacity-80"> {bySource.join(", ")}</span>}
        {problems.map((p) => (
          <div key={p} className="break-words">
            {p}
          </div>
        ))}
      </div>
      <button onClick={onDismiss} className="hover:opacity-70 shrink-0" aria-label="Dismiss">×</button>
    </div>
  );
}
