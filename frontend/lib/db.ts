// Row types shared across views. Mirrors supabase/migration_to_v2.sql plus
// supabase/migrations/*.

/** One entry in `generation_runs.progress`, appended by the backend pipelines. */
export type RunProgressEvent = {
  ts?: string;
  phase?: string;
  kind?: "start" | "progress" | "end" | "info" | "reasoning" | "error";
  message?: string;
  percent?: number | null;
  extra?: Record<string, unknown>;
};

/** A background job: generating a plan, or syncing documents. */
export type GenerationRun = {
  id: string;
  project_id: string;
  kind: "plan" | "ingest";
  week_start: string;
  status: "queued" | "running" | "ready" | "error";
  error: string | null;
  progress: RunProgressEvent[] | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
};

export function isActive(run: GenerationRun): boolean {
  return run.status === "queued" || run.status === "running";
}

export type PlanCategory = "bug_fix" | "new_feature" | "maintenance";

export const CATEGORY_EMOJI: Record<PlanCategory, string> = {
  bug_fix: "🐛",
  new_feature: "✨",
  maintenance: "🔧",
};
