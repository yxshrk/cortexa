import type { ConnectorId } from "@/lib/connectors";

/** One row of `project_context`: a document copied from a connected app. */
export type ProjectDocument = {
  id: string;
  project_id: string;
  source: ConnectorId;
  external_id: string | null;
  title: string | null;
  snippet: string | null;
  full_text: string | null;
  author: string | null;
  ref_url: string | null;
  chunk_count: number;
  source_created_at: string | null;
  source_updated_at: string | null;
  ts: string;
};

export type ConnectionStatus = "connected" | "not_connected" | "beta";
