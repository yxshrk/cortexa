import type { ReactNode } from "react";
import { CONNECTORS, type ConnectorId } from "@/lib/connectors";
import type { ConnectionStatus } from "./types";

/** The sources a project can have. `children` is the button for the selected one. */
export function ConnectorList({
  statuses,
  selected,
  onSelect,
  onSync,
  children,
}: {
  statuses: Partial<Record<ConnectorId, ConnectionStatus>>;
  selected: ConnectorId;
  onSelect: (id: ConnectorId) => void;
  onSync: () => void;
  children: ReactNode;
}) {
  return (
    <aside className="col-span-3 rounded-xl border border-ink-200 bg-white p-3">
      <div className="flex items-center justify-between mb-3 px-1">
        <h2 className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-400">
          Connectors
        </h2>
        <button
          onClick={onSync}
          className="text-ink-400 hover:text-ink-900 transition-colors duration-150 text-sm"
          title="Sync every connected source"
          aria-label="Sync every connected source"
        >
          🔄
        </button>
      </div>
      <ul className="space-y-0.5">
        {CONNECTORS.map((c) => {
          const active = selected === c.id;
          return (
            <li key={c.id}>
              <button
                onClick={() => onSelect(c.id)}
                aria-pressed={active}
                className={
                  "w-full text-left rounded-lg px-3 py-2 flex items-center justify-between transition-colors duration-150 " +
                  (active ? "bg-ink-900 text-white" : "hover:bg-ink-100 text-ink-900")
                }
              >
                <span className="flex items-center gap-2">
                  <span className="text-[15px]">{c.emoji}</span>
                  <span className="text-[13px] font-medium">{c.label}</span>
                </span>
                <StatusPill status={statuses[c.id] ?? "not_connected"} dark={active} />
              </button>
            </li>
          );
        })}
      </ul>
      {children}
    </aside>
  );
}

const STATUS: Record<ConnectionStatus, { symbol: string; name: string; cls: string }> = {
  connected: { symbol: "✓", name: "Connected", cls: "bg-emerald-100 text-emerald-700 font-semibold" },
  not_connected: { symbol: "—", name: "Not connected", cls: "bg-ink-100 text-ink-400" },
  beta: { symbol: "β", name: "Beta", cls: "bg-amber-100 text-amber-700 font-medium" },
};

function StatusPill({ status, dark }: { status: ConnectionStatus; dark: boolean }) {
  const { symbol, name, cls } = STATUS[status];
  return (
    <span title={name} className={"text-[11px] px-1.5 py-0.5 rounded-md " + (dark ? "bg-white/10 text-white/70" : cls)}>
      {symbol}
    </span>
  );
}
