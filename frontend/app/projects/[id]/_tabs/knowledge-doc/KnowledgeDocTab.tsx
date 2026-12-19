"use client";

import { useState } from "react";
import { FlowBar } from "@/components/FlowBar";
import { LoadError, Notice } from "@/components/Notice";
import { apiJson } from "@/lib/api";
import { isActive, type GenerationRun } from "@/lib/db";
import { ApiError, errorMessage } from "@/lib/http";
import { useProjectRows, type RowsQuery } from "@/lib/useProjectRows";
import { DocCard } from "./DocCard";
import { DocList } from "./DocList";
import { formatYmdLocal } from "./format";
import { PlanItemsPanel } from "./PlanItems";
import { ProgressCard } from "./ProgressCard";
import type { KnowledgeDocument, PlanItem } from "./types";

const DOCS: RowsQuery = { table: "knowledge_documents", orderBy: "week_start" };
const ITEMS: RowsQuery = { table: "plan_items", orderBy: "generated_at" };
const RUNS: RowsQuery = { table: "generation_runs", kind: "plan", orderBy: "created_at", limit: 20 };

/** Generate the week's plan, watch it being made and read it. */
export default function KnowledgeDocTab({ projectId }: { projectId: string }) {
  const { rows: docs, error: docsError } = useProjectRows<KnowledgeDocument>(DOCS, projectId);
  const { rows: items, error: itemsError } = useProjectRows<PlanItem>(ITEMS, projectId);
  const { rows: runs, error: runsError } = useProjectRows<GenerationRun>(RUNS, projectId);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [generateError, setGenerateError] = useState<string | null>(null);

  const doc = docs.find((d) => d.id === selectedId) ?? docs[0];
  const activeRun = runs.find(isActive);
  // Only the latest run counts: an old failure is over once a later run worked.
  const failedRun = runs[0]?.status === "error" ? runs[0] : undefined;

  async function generate() {
    setBusy(true);
    setGenerateError(null);
    try {
      // Returns at once; progress arrives on the run's row.
      await apiJson("/plan/generate", { method: "POST", body: JSON.stringify({ projectId }) });
    } catch (e) {
      const alreadyRunning = e instanceof ApiError && e.status === 409;
      setGenerateError(
        alreadyRunning
          ? "A plan for this week is already being generated."
          : `Generate failed: ${errorMessage(e)}`,
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-5">
      <FlowBar current="doc" />

      <div className="rounded-xl border border-ink-200 bg-white p-5 flex items-center justify-between gap-4">
        <div className="min-w-0">
          <div className="text-[10px] font-semibold uppercase tracking-[0.1em] text-ink-400">
            Synthesis run
          </div>
          <h2 className="text-[17px] font-semibold tracking-[-0.2px] text-ink-900 mt-0.5">
            Week of {doc ? formatYmdLocal(doc.week_start) : new Date().toLocaleDateString()}
          </h2>
          <p className="text-[12px] text-ink-500 mt-1 leading-relaxed">
            Reads the meeting notes and documents of the last seven days, sums them up, and drafts the
            work that follows. Generating again replaces this week&apos;s plan.
          </p>
        </div>
        <button
          onClick={generate}
          disabled={busy || !!activeRun}
          className="rounded-lg bg-ink-900 text-white px-4 py-2 text-[13px] font-medium hover:opacity-90 transition-opacity duration-150 disabled:opacity-50 shrink-0"
        >
          {busy || activeRun ? "Generating…" : doc ? "✨ Regenerate" : "✨ Generate"}
        </button>
      </div>

      <LoadError errors={[docsError, itemsError, runsError]} />
      {generateError ? (
        <Notice tone="error">{generateError}</Notice>
      ) : (
        failedRun && <Notice tone="warning">Last run failed: {failedRun.error || "unknown error"}</Notice>
      )}
      {activeRun && <ProgressCard run={activeRun} />}

      <div className="grid grid-cols-12 gap-4">
        <DocList docs={docs} items={items} selectedId={doc?.id} onSelect={setSelectedId} />
        <section className="col-span-8 lg:col-span-9 space-y-4">
          {doc ? (
            <>
              <DocCard doc={doc} />
              <PlanItemsPanel items={items.filter((it) => it.knowledge_document_id === doc.id)} />
            </>
          ) : (
            <div className="rounded-xl border border-dashed border-ink-200 p-10 text-center text-ink-400">
              <div className="text-lg mb-1">🧠 Nothing here yet</div>
              <div className="text-sm">
                Click <strong>Generate</strong> to synthesize this week&apos;s meeting notes and project
                context into a knowledge document with categorized plan items.
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
