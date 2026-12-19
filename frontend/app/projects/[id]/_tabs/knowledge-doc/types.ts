// Row shapes for the Knowledge Doc tab (`knowledge_documents`, `plan_items`).

import type { PlanCategory } from "@/lib/db";

export type BulletItem = string | Record<string, unknown>;

export type KnowledgeDocument = {
  id: string;
  project_id: string;
  week_start: string;
  week_end: string;
  status: "generating" | "ready" | "error";
  summary: string | null;
  // These are typed as `string[]` in the synthesizer's tool schema, but the
  // demo seed uses richer objects (e.g. {decision, made_at, owner, refs}).
  // Render defensively — see `bulletText` in DocCard.tsx.
  themes: BulletItem[] | null;
  decisions: BulletItem[] | null;
  blockers: BulletItem[] | null;
  open_questions: BulletItem[] | null;
  generated_at: string;
};

export type PlanItem = {
  id: string;
  knowledge_document_id: string;
  project_id: string;
  generation_run_id: string | null;
  category: PlanCategory;
  title: string;
  description: string | null;
  code_refs: { path?: string; lines?: string; symbol?: string }[] | null;
  next_step: string | null;
  confidence: number | null;
  generated_at: string;
};
