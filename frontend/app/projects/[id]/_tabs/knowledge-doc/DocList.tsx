import { formatYmdLocal } from "./format";
import { DocStatusDot } from "./StatusPills";
import type { KnowledgeDocument, PlanItem } from "./types";

/** Every week that has a knowledge document, newest first. */
export function DocList({
  docs,
  items,
  selectedId,
  onSelect,
}: {
  docs: KnowledgeDocument[];
  items: PlanItem[];
  selectedId: string | undefined;
  onSelect: (id: string) => void;
}) {
  return (
    <aside className="col-span-4 lg:col-span-3 rounded-xl border border-ink-200 bg-white p-3">
      <h3 className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-400 mb-3 px-1">
        Knowledge documents <span className="text-ink-300 font-normal tracking-normal normal-case">· {docs.length}</span>
      </h3>
      {docs.length === 0 ? (
        <div className="text-[12px] text-ink-400 italic px-1 py-3">
          None yet. Click Generate to create the first one.
        </div>
      ) : (
        <ul className="space-y-0.5">
          {docs.map((d) => {
            const active = d.id === selectedId;
            const count = items.filter((it) => it.knowledge_document_id === d.id).length;
            const themes = d.themes?.length ?? 0;
            return (
              <li key={d.id}>
                <button
                  onClick={() => onSelect(d.id)}
                  className={
                    "w-full text-left rounded-lg px-3 py-2 transition-colors duration-150 flex flex-col gap-0.5 " +
                    (active ? "bg-ink-900 text-white" : "hover:bg-ink-100 text-ink-900")
                  }
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[13px] font-medium truncate">{formatYmdLocal(d.week_start)}</span>
                    <DocStatusDot status={d.status} dark={active} />
                  </div>
                  <div className={"text-[11px] " + (active ? "text-white/60" : "text-ink-400")}>
                    {count} item{count === 1 ? "" : "s"}
                    {themes > 0 && ` · ${themes} theme${themes === 1 ? "" : "s"}`}
                  </div>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </aside>
  );
}
