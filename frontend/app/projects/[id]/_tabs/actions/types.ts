import type { PlanCategory } from "@/lib/db";

export type ActionType = "linear_ticket" | "github_pr" | "devin_handoff";
export type ActionStatus = "draft" | "executing" | "executed" | "failed";
export type CiStatus = "pending" | "passing" | "failing" | "none" | "unknown";

/** The queue filter: every action, or only those for one target. */
export type ActionFilter = "all" | ActionType;

/** One row of `generated_actions`. */
export type GeneratedAction = {
  id: string;
  plan_item_id: string;
  project_id: string;
  generation_run_id: string | null;
  action_type: ActionType;
  payload: Record<string, unknown> | null;
  status: ActionStatus;
  external_url: string | null;
  error: string | null;
  /** What the worker is doing right now. */
  progress: string | null;
  ci_status: CiStatus | null;
  ci_summary: string | null;
  changed_files: string[] | null;
  created_at: string;
};

/** The slice of a `plan_items` row needed to label a group of actions. */
export type PlanItemRef = {
  id: string;
  title: string;
  category: PlanCategory;
};
