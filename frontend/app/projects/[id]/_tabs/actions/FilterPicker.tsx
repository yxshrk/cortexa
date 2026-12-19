import type { ActionFilter, GeneratedAction } from "./types";

const OPTIONS: { value: ActionFilter; label: string; name: string }[] = [
  { value: "all", label: "All", name: "All actions" },
  { value: "linear_ticket", label: "📋", name: "Linear tickets" },
  { value: "github_pr", label: "🐙", name: "GitHub pull requests" },
  { value: "devin_handoff", label: "🤖", name: "Devin handoffs" },
];

/** Segmented control that filters the queue by target, with a count per option. */
export function FilterPicker({
  value,
  onChange,
  actions,
}: {
  value: ActionFilter;
  onChange: (v: ActionFilter) => void;
  actions: GeneratedAction[];
}) {
  return (
    <div className="flex items-center gap-0.5 rounded-lg border border-ink-200 bg-ink-50 p-0.5 text-[12px]">
      {OPTIONS.map((o) => (
        <button
          key={o.value}
          onClick={() => onChange(o.value)}
          title={o.name}
          aria-pressed={value === o.value}
          className={
            "px-2.5 py-1 rounded-md transition-colors duration-150 " +
            (value === o.value ? "bg-ink-900 text-white" : "text-ink-600 hover:bg-ink-100 hover:text-ink-900")
          }
        >
          <span>{o.label}</span>{" "}
          <span className="opacity-60 tabular-nums">
            {o.value === "all" ? actions.length : actions.filter((a) => a.action_type === o.value).length}
          </span>
        </button>
      ))}
    </div>
  );
}
