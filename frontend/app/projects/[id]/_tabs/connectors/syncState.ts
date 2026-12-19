import type { Failure } from "@/lib/api";
import type { GenerationRun } from "@/lib/db";

/** What the last event of a sync says (backend/routers/ingest.py). */
type SyncSummary = {
  counts: Partial<Record<"inserted" | "updated" | "unchanged" | "removed" | "errors", number>>;
  by_source: Record<string, number>;
  errors: Record<string, string>;
  notes: string[];
};

/** The last press of a sync button. */
export type SyncRequest =
  | { kind: "sending" }
  | { kind: "accepted"; runId: string }
  | { kind: "failed"; at: number; failure: Failure };

export type SyncState =
  | { kind: "idle" }
  | { kind: "running"; message?: string }
  | { kind: "failed"; key: string; failure: Failure }
  | { kind: "done"; key: string; summary: SyncSummary };

/**
 * What to show about syncing: the run in progress, or else the newest result.
 *
 * `runs` are the project's syncs, newest first, whoever started them. `request`
 * covers the gaps they leave: before a new run arrives, and when the request
 * itself failed. `dismissed` is the key of a result the user has closed.
 */
export function syncState(
  runs: GenerationRun[],
  request: SyncRequest | null,
  dismissed: string | null,
): SyncState {
  const active = runs.find((r) => r.status === "queued" || r.status === "running");
  if (active) return { kind: "running", message: active.progress?.at(-1)?.message };
  if (request?.kind === "sending") return { kind: "running" };
  if (request?.kind === "accepted" && !runs.some((r) => r.id === request.runId)) return { kind: "running" };

  const result = newestResult(runs[0], request);
  return result && result.key !== dismissed ? result : { kind: "idle" };
}

function newestResult(run: GenerationRun | undefined, request: SyncRequest | null) {
  const finishedAt = run ? Date.parse(run.finished_at ?? run.created_at) : 0;
  if (request?.kind === "failed" && request.at > finishedAt) {
    return { kind: "failed", key: `request:${request.at}`, failure: request.failure } as const;
  }
  if (!run) return null;
  if (run.status === "error") {
    const failure = { headline: "Sync failed", message: run.error ?? "Unknown error" };
    return { kind: "failed", key: run.id, failure } as const;
  }
  return { kind: "done", key: run.id, summary: summarise(run) } as const;
}

function summarise(run: GenerationRun): SyncSummary {
  const last = run.progress?.findLast((e) => e.phase === "finalize" && e.kind === "end");
  return { counts: {}, by_source: {}, errors: {}, notes: [], ...last?.extra };
}
