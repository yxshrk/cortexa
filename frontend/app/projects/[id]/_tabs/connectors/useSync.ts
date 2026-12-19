import { useRef, useState } from "react";
import { apiJson, describeFailure } from "@/lib/api";
import type { GenerationRun } from "@/lib/db";
import { ApiError } from "@/lib/http";
import { useProjectRows, type RowsQuery } from "@/lib/useProjectRows";
import { syncState, type SyncRequest } from "./syncState";

const SYNC_RUNS: RowsQuery = {
  table: "generation_runs",
  kind: "ingest",
  orderBy: "created_at",
  limit: 10,
};

/** Starts syncs and follows them. Progress arrives on the run's row, so a sync
 * started in another tab, or by a teammate, shows up the same way. */
export function useSync(projectId: string) {
  const { rows: runs, error } = useProjectRows<GenerationRun>(SYNC_RUNS, projectId);
  const [request, setRequest] = useState<SyncRequest | null>(null);
  const [dismissed, setDismissed] = useState<string | null>(null);
  const sending = useRef(false);

  async function start() {
    if (sending.current) return;
    sending.current = true;
    setRequest({ kind: "sending" });
    try {
      const { runId } = await apiJson<{ runId: string }>("/ingest/hyperspell", {
        method: "POST",
        body: JSON.stringify({ projectId }),
      });
      setRequest({ kind: "accepted", runId });
    } catch (e) {
      const alreadyRunning = e instanceof ApiError && e.status === 409;
      setRequest(
        alreadyRunning ? null : { kind: "failed", at: Date.now(), failure: describeFailure(e, "Sync") },
      );
    } finally {
      sending.current = false;
    }
  }

  return {
    state: syncState(runs, request, dismissed),
    /** Changes whenever a sync ends. */
    lastFinished: runs.find((r) => r.finished_at)?.id ?? null,
    error,
    start,
    dismiss: setDismissed,
  };
}
