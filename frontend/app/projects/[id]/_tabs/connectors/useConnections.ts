import { useCallback, useEffect, useState } from "react";
import { apiJson } from "@/lib/api";
import type { ConnectorId } from "@/lib/connectors";
import { errorMessage } from "@/lib/http";
import type { ConnectionStatus } from "./types";

const POPUP_POLL_MS = 750;
const POPUP_GIVE_UP_MS = 10 * 60_000;

/** Which apps are connected, and connecting and disconnecting them. */
export function useConnections(
  projectId: string,
  {
    lastSync,
    onConnected,
    onError,
  }: { lastSync: string | null; onConnected: () => void; onError: (message: string) => void },
) {
  // null while unknown: not loaded yet, or the backend can't say.
  const [statuses, setStatuses] = useState<Partial<Record<ConnectorId, ConnectionStatus>> | null>(null);
  const [disconnecting, setDisconnecting] = useState<ConnectorId | null>(null);

  const refresh = useCallback(async () => {
    setStatuses(
      await apiJson<Record<ConnectorId, ConnectionStatus>>(`/connect/status?projectId=${projectId}`).catch(
        () => null,
      ),
    );
  }, [projectId]);

  useEffect(() => void refresh(), [refresh, lastSync]);

  async function connect(source: ConnectorId) {
    // Open the popup before any await: browsers block one that doesn't come
    // straight from a click. No `noopener`, because we need to see it close.
    const popup = window.open("about:blank", "_blank");
    const query = new URLSearchParams({ projectId, source });
    const redirectUrl = `${window.location.origin}/connect/return?${query}`;
    try {
      const { url } = await apiJson<{ url: string }>("/connect/start", {
        method: "POST",
        body: JSON.stringify({ projectId, source, redirectUrl }),
      });
      if (popup && !popup.closed) {
        popup.location.href = url;
        whenClosed(popup, () => {
          void refresh();
          onConnected();
        });
      } else {
        // The popup was blocked, so sign in here. /connect/return starts the sync.
        window.location.href = url;
      }
    } catch (e) {
      popup?.close();
      onError(`Couldn't connect: ${errorMessage(e)}`);
    }
  }

  async function disconnect(source: ConnectorId, label: string) {
    if (!window.confirm(`Disconnect ${label}? You'll need to sign in to it again to sync.`)) return;
    setDisconnecting(source);
    try {
      await apiJson("/connect/revoke", { method: "POST", body: JSON.stringify({ projectId, source }) });
      await refresh();
    } catch (e) {
      onError(`Couldn't disconnect ${label}: ${errorMessage(e)}`);
    } finally {
      setDisconnecting(null);
    }
  }

  return { statuses, disconnecting, connect, disconnect };
}

/** Browsers send no event when a popup closes, so look every so often. */
function whenClosed(popup: Window, then: () => void) {
  const started = Date.now();
  const timer = window.setInterval(() => {
    if (popup.closed) then();
    if (popup.closed || Date.now() - started > POPUP_GIVE_UP_MS) window.clearInterval(timer);
  }, POPUP_POLL_MS);
}
