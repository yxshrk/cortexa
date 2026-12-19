"use client";

import { useState } from "react";
import { FlowBar } from "@/components/FlowBar";
import { GitHubPanel } from "@/components/GitHubPanel";
import { LoadError } from "@/components/Notice";
import { apiJson } from "@/lib/api";
import { errorMessage } from "@/lib/http";
import { useProjectRows, type RowsQuery } from "@/lib/useProjectRows";
import { ActionQueueHeader } from "./ActionQueueHeader";
import { PlanItemGroup } from "./PlanItemGroup";
import { TargetTiles } from "./TargetTiles";
import type { ActionFilter, GeneratedAction, PlanItemRef } from "./types";

const ACTIONS: RowsQuery = { table: "generated_actions", orderBy: "created_at" };
const PLAN_ITEMS: RowsQuery = { table: "plan_items", columns: "id,title,category" };

/** Review drafted actions and approve GitHub fixes. */
export default function ActionsTab({ projectId }: { projectId: string }) {
  const { rows: actions, error: actionsError } = useProjectRows<GeneratedAction>(ACTIONS, projectId);
  const { rows: planItems, error: itemsError } = useProjectRows<PlanItemRef>(PLAN_ITEMS, projectId);
  const [filter, setFilter] = useState<ActionFilter>("all");
  // Requests to start a fix, by action: true while sending, or what went wrong.
  const [requests, setRequests] = useState<Record<string, true | string>>({});

  const visible = filter === "all" ? actions : actions.filter((a) => a.action_type === filter);
  const groups = Map.groupBy(visible, (a) => a.plan_item_id);

  async function execute({ id }: GeneratedAction) {
    if (requests[id] === true) return;
    setRequests((prev) => ({ ...prev, [id]: true }));
    try {
      // Only queues the fix; its progress arrives on the action's row.
      await apiJson(`/actions/${id}/execute`, { method: "POST" });
      setRequests((prev) => {
        const next = { ...prev };
        delete next[id];
        return next;
      });
    } catch (e) {
      setRequests((prev) => ({ ...prev, [id]: errorMessage(e) }));
    }
  }

  return (
    <div className="space-y-5">
      <FlowBar current="actions" />
      <LoadError errors={[actionsError, itemsError]} />
      <ActionQueueHeader actions={actions} filter={filter} onFilterChange={setFilter} />
      <GitHubPanel projectId={projectId} />
      <TargetTiles actions={actions} filter={filter} onFilterChange={setFilter} />

      {actions.length === 0 ? (
        <div className="rounded-xl border border-dashed border-ink-200 bg-white p-10 text-center text-ink-400">
          <div className="text-sm">
            Actions appear here when a plan is ready. Generate a knowledge document on the{" "}
            <strong>Knowledge Document</strong> tab to populate.
          </div>
        </div>
      ) : visible.length === 0 ? (
        <div className="rounded-xl border border-dashed border-ink-200 bg-white p-8 text-center text-ink-400 text-sm">
          No actions match the current filter.
        </div>
      ) : (
        <div className="space-y-4">
          {[...groups].map(([planItemId, group]) => (
            <PlanItemGroup
              key={planItemId}
              planItem={planItems.find((p) => p.id === planItemId)}
              actions={group}
              requests={requests}
              onExecute={execute}
            />
          ))}
        </div>
      )}
    </div>
  );
}
