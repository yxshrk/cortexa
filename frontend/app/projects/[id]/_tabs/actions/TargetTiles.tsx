import type { ActionFilter, ActionType, GeneratedAction } from "./types";

const TARGETS: { type: ActionType; icon: string; label: string; detail: string }[] = [
  { type: "linear_ticket", icon: "📋", label: "Linear", detail: "Ticket text to copy" },
  { type: "github_pr", icon: "🐙", label: "GitHub", detail: "Claude writes a draft PR" },
  { type: "devin_handoff", icon: "🤖", label: "Devin", detail: "Task text to copy" },
];

/** One tile per target; clicking a tile filters the queue to it, or back to all. */
export function TargetTiles({
  actions,
  filter,
  onFilterChange,
}: {
  actions: GeneratedAction[];
  filter: ActionFilter;
  onFilterChange: (v: ActionFilter) => void;
}) {
  return (
    <div className="grid grid-cols-3 gap-3">
      {TARGETS.map(({ type, icon, label, detail }) => {
        const active = filter === type;
        return (
          <button
            key={type}
            onClick={() => onFilterChange(active ? "all" : type)}
            aria-pressed={active}
            className={
              "rounded-xl border p-4 text-left transition-colors duration-150 " +
              (active
                ? "border-ink-900 bg-ink-50"
                : "border-ink-200 bg-white hover:border-ink-300 hover:bg-ink-50/60")
            }
          >
            <div className="flex items-center justify-between gap-2 mb-1.5">
              <div className="flex items-center gap-2">
                <span className="text-[15px]">{icon}</span>
                <span className="text-[13px] font-semibold text-ink-900">{label}</span>
              </div>
              <span className="text-[11px] text-ink-400 tabular-nums">
                {actions.filter((a) => a.action_type === type).length}
              </span>
            </div>
            <div className="text-[11px] text-ink-500">{detail}</div>
          </button>
        );
      })}
    </div>
  );
}
