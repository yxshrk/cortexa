import type { GenerationRun, RunProgressEvent } from "@/lib/db";

const PHASE_LABEL: Record<string, string> = {
  load: "📥 Loading inputs",
  synthesize: "🧠 Synthesizing",
  categorize: "🗂️ Categorizing",
  draft_actions: "⚡ Drafting actions",
  finalize: "✅ Finalizing",
};

/** Live view of a running plan-generation `generation_runs` row. */
export function ProgressCard({ run }: { run: GenerationRun }) {
  const events = run.progress ?? [];
  const lastWithPercent = [...events].reverse().find((e) => typeof e.percent === "number");
  const percent = Math.max(0, Math.min(100, Math.round(lastWithPercent?.percent ?? 5)));
  const lastEvent = events[events.length - 1];
  const phase = lastEvent?.phase ?? "load";
  const tail = events.slice(-6);

  return (
    <div className="rounded-xl border border-ink-200 bg-white p-5 space-y-3">
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0">
          <div className="text-[11px] uppercase tracking-wider text-ink-400 font-semibold flex items-center gap-2">
            <span className="inline-block h-1.5 w-1.5 rounded-full bg-emerald-500 animate-pulse" />
            Live · run {run.id.slice(0, 8)}
          </div>
          <div className="text-base font-semibold text-ink-900 mt-0.5 truncate">
            {PHASE_LABEL[phase] ?? phase}
            {lastEvent?.message && (
              <span className="text-ink-400 font-normal text-sm">  · {lastEvent.message}</span>
            )}
          </div>
        </div>
        <div className="text-2xl font-bold tabular-nums text-ink-900">{percent}%</div>
      </div>

      <div className="h-2 rounded-full bg-ink-100 overflow-hidden">
        <div
          className="h-full bg-ink-900 transition-all duration-500 ease-out"
          style={{ width: `${percent}%` }}
        />
      </div>

      {tail.length > 0 && (
        <ol className="space-y-1.5 pt-1">
          {tail.map((e, i) => (
            <TraceEvent key={i} event={e} />
          ))}
        </ol>
      )}
    </div>
  );
}

function TraceEvent({ event }: { event: RunProgressEvent }) {
  const isReasoning = event.kind === "reasoning";
  const isError = event.kind === "error";
  const isEnd = event.kind === "end";

  const dot = isError
    ? "bg-rose-500"
    : isReasoning
      ? "bg-ink-900"
      : isEnd
        ? "bg-emerald-500"
        : "bg-ink-400";

  return (
    <li className="flex items-start gap-2 text-xs">
      <span className={`mt-1.5 inline-block h-1.5 w-1.5 rounded-full shrink-0 ${dot}`} />
      <div className="min-w-0 flex-1">
        <span
          className={
            isReasoning
              ? "text-ink-600 italic"
              : isError
                ? "text-rose-700"
                : "text-ink-600"
          }
        >
          {event.message}
        </span>
        {event.ts && (
          <span className="text-ink-400 ml-1.5 tabular-nums">
            {new Date(event.ts).toLocaleTimeString(undefined, { hour12: false })}
          </span>
        )}
      </div>
    </li>
  );
}
