import type { Connector } from "@/lib/connectors";

/** Connect, sync or disconnect the selected source. */
export function ConnectorActions({
  connector,
  connected,
  syncing,
  disconnecting,
  onConnect,
  onSync,
  onDisconnect,
}: {
  connector: Connector;
  connected: boolean;
  syncing: boolean;
  disconnecting: boolean;
  onConnect: () => void;
  onSync: () => void;
  onDisconnect: () => void;
}) {
  if (connector.unavailable) {
    return (
      <button
        disabled
        title={connector.unavailable.tooltip}
        className="mt-3 w-full rounded-lg border border-dashed border-ink-200 px-3 py-2 text-sm text-ink-400 cursor-not-allowed opacity-60"
      >
        {connector.label} — {connector.unavailable.reason}
      </button>
    );
  }
  if (!connected) {
    return (
      <button
        onClick={onConnect}
        className="mt-3 w-full rounded-lg border px-3 py-2 text-[13px] transition-colors duration-150 border-dashed border-ink-300 text-ink-500 hover:text-ink-900 hover:border-ink-500 hover:bg-ink-50"
      >
        + Connect {connector.label}
      </button>
    );
  }
  return (
    <div className="mt-3 space-y-1.5">
      <button
        onClick={onSync}
        disabled={syncing}
        className="w-full rounded-lg bg-ink-900 text-white px-3 py-2 text-sm hover:opacity-90 disabled:opacity-50"
      >
        {syncing ? "Syncing…" : `🔄 Sync ${connector.label}`}
      </button>
      <button
        onClick={onDisconnect}
        disabled={disconnecting}
        className="w-full rounded-lg border border-ink-200 px-3 py-2 text-xs text-ink-600 hover:text-rose-700 hover:border-rose-300 disabled:opacity-50"
      >
        {disconnecting ? "Disconnecting…" : `Disconnect ${connector.label}`}
      </button>
    </div>
  );
}
