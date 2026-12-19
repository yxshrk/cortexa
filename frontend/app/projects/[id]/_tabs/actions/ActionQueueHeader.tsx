import { FilterPicker } from "./FilterPicker";
import type { ActionFilter, ActionStatus, GeneratedAction } from "./types";

/** Title card for the queue: totals by status plus the target filter. */
export function ActionQueueHeader({
  actions,
  filter,
  onFilterChange,
}: {
  actions: GeneratedAction[];
  filter: ActionFilter;
  onFilterChange: (v: ActionFilter) => void;
}) {
  const count = (status: ActionStatus) => actions.filter((a) => a.status === status).length;
  const [executed, failed] = [count("executed"), count("failed")];
  return (
    <div className="rounded-xl border border-ink-200 bg-white p-5 flex items-center justify-between gap-4">
      <div>
        <div className="text-[10px] font-semibold uppercase tracking-[0.1em] text-ink-400">
          Generated from Knowledge Doc
        </div>
        <h2 className="text-[17px] font-semibold tracking-[-0.2px] text-ink-900 mt-0.5">
          Action queue{" "}
          <span className="text-ink-400 font-normal text-[13px]">
            · {actions.length} action{actions.length === 1 ? "" : "s"}
            {executed > 0 && ` · ${executed} executed`}
            {failed > 0 && ` · ${failed} failed`}
          </span>
        </h2>
        <p className="text-[12px] text-ink-500 mt-1 leading-relaxed">
          Nothing runs until you press a button. For GitHub, Claude writes the change and opens a
          draft pull request. Linear and Devin drafts are yours to copy and paste.
        </p>
      </div>
      <FilterPicker value={filter} onChange={onFilterChange} actions={actions} />
    </div>
  );
}
