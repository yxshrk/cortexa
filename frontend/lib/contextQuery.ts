import { apiJson } from "@/lib/api";

/** One search result, as POST /context/query returns it (ContextItem in
 * backend/routers/context.py). Results come best first. */
export type ContextItem = {
  origin: "local" | "hyperspell";
  source: string; // "meeting", "slack", "drive", "notion" or "gmail"
  id: string;
  title: string | null;
  snippet: string | null;
  ref_url: string | null;
  ts: string | null;
  /** How close the meaning was (0 to 1); null for a match on words alone or
   * from Hyperspell. The order comes from combining rankings, not from this. */
  score: number | null;
};

export function queryProjectContext({ projectId, query, k = 6 }: { projectId: string; query: string; k?: number }) {
  return apiJson<ContextItem[]>("/context/query", {
    method: "POST",
    body: JSON.stringify({ projectId, query, k }),
  });
}
