import { PlanItemSources } from "@/components/PlanItemSources";
import { CATEGORY_EMOJI } from "@/lib/db";
import { ActionCard } from "./ActionCard";
import type { GeneratedAction, PlanItemRef } from "./types";

/** All actions drafted for one plan item, under a header naming the plan item. */
export function PlanItemGroup({
  planItem,
  actions,
  requests,
  onExecute,
}: {
  planItem: PlanItemRef | undefined;
  actions: GeneratedAction[];
  requests: Record<string, true | string>;
  onExecute: (a: GeneratedAction) => void;
}) {
  return (
    <section className="rounded-xl border border-ink-200 bg-white p-4 space-y-3">
      <header className="flex items-center justify-between gap-3 border-b border-ink-100 pb-2.5">
        <div className="min-w-0">
          <div className="text-[10px] font-semibold uppercase tracking-[0.1em] text-ink-400 mb-0.5">
            Plan item
          </div>
          <div className="text-[13px] font-medium text-ink-900 truncate flex items-center gap-1.5">
            {planItem ? (
              <>
                <span>{CATEGORY_EMOJI[planItem.category]}</span>
                <span>{planItem.title}</span>
              </>
            ) : (
              <span className="text-ink-400 italic">(plan item not loaded)</span>
            )}
          </div>
        </div>
        <span className="text-[11px] text-ink-400 shrink-0">
          {actions.length} action{actions.length === 1 ? "" : "s"}
        </span>
      </header>
      {planItem && <PlanItemSources planItemId={planItem.id} />}

      <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
        {actions.map((a) => (
          <ActionCard
            key={a.id}
            action={a}
            request={requests[a.id]}
            onExecute={() => onExecute(a)}
          />
        ))}
      </div>
    </section>
  );
}
