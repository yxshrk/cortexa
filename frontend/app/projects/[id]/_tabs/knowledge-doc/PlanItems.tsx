import { CATEGORY_EMOJI, type PlanCategory } from "@/lib/db";
import type { PlanItem } from "./types";

const CATEGORIES: PlanCategory[] = ["bug_fix", "new_feature", "maintenance"];

const CATEGORY_META: Record<PlanCategory, { tone: string; hint: string }> = {
  bug_fix: {
    tone: "border-rose-200 bg-rose-50 text-rose-900",
    hint: "From blockers",
  },
  new_feature: {
    tone: "border-violet-200 bg-violet-50 text-violet-900",
    hint: "From decisions and requests",
  },
  maintenance: {
    tone: "border-amber-200 bg-amber-50 text-amber-900",
    hint: "From open questions and tech debt",
  },
};

/**
 * Plan items for the selected document, grouped by category. With no items it
 * shows a placeholder per category explaining where each kind comes from.
 */
export function PlanItemsPanel({ items }: { items: PlanItem[] }) {
  return (
    <div className="rounded-xl border border-ink-200 bg-white p-5">
      <h3 className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-400 mb-3">
        Actionable insights{" "}
        {items.length > 0 && <span className="text-ink-300 font-normal tracking-normal normal-case">· {items.length}</span>}
      </h3>
      {items.length === 0 ? (
        <ul className="space-y-2 text-sm">
          {CATEGORIES.map((category) => (
            <li
              key={category}
              className="flex items-start gap-3 rounded-lg border border-dashed border-ink-200 p-3"
            >
              <span className="text-base">{CATEGORY_EMOJI[category]}</span>
              <div>
                <code className="text-ink-900 text-xs font-semibold">{category}</code>
                <div className="text-xs text-ink-400 mt-0.5">{CATEGORY_META[category].hint}</div>
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <div className="space-y-3">
          {CATEGORIES.map((category) => (
            <CategorySection
              key={category}
              category={category}
              items={items.filter((it) => it.category === category)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

function CategorySection({ category, items }: { category: PlanCategory; items: PlanItem[] }) {
  if (items.length === 0) return null;
  return (
    <div>
      <div className="text-[10px] font-semibold uppercase tracking-[0.1em] text-ink-400 mb-2 flex items-center gap-1.5">
        <span>{CATEGORY_EMOJI[category]}</span>
        <code>{category}</code>
        <span className="text-ink-300 font-normal normal-case tracking-normal">· {items.length}</span>
      </div>
      <ul className="space-y-2">
        {items.map((it) => (
          <li key={it.id} className={`rounded-lg border ${CATEGORY_META[category].tone} p-3 space-y-1.5`}>
            <div className="flex items-center justify-between gap-2">
              <div className="text-[13px] font-medium text-ink-900">{it.title}</div>
              {it.confidence !== null && (
                <span className="text-[10px] text-ink-400 shrink-0 tabular-nums">
                  {Math.round((it.confidence ?? 0) * 100)}%
                </span>
              )}
            </div>
            {it.description && <p className="text-[12px] text-ink-600 leading-snug">{it.description}</p>}
            {it.next_step && (
              <div className="text-[11px] text-ink-600">
                <span className="font-semibold">Next:</span> {it.next_step}
              </div>
            )}
            {it.code_refs && it.code_refs.length > 0 && (
              <details className="text-[11px] text-ink-400">
                <summary className="cursor-pointer hover:text-ink-600">
                  {it.code_refs.length} code ref{it.code_refs.length === 1 ? "" : "s"}
                </summary>
                <ul className="mt-1 space-y-0.5 pl-3 font-mono">
                  {it.code_refs.map((ref, i) => (
                    <li key={i} className="break-all">
                      {ref.path}
                      {ref.lines && <span className="opacity-70">:{ref.lines}</span>}
                      {ref.symbol && <span className="opacity-70"> {ref.symbol}</span>}
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
