import { apiFetch } from "@/lib/api";
import type { ProjectContextItem } from "@/lib/realtime";

export async function queryProjectContext({
  projectId,
  query,
  k = 6,
}: {
  projectId: string;
  query: string;
  k?: number;
}) {
  const response = await apiFetch("/context/query", {
    method: "POST",
    body: JSON.stringify({ projectId, query, k }),
  });

  if (!response.ok) {
    throw new Error(`Context query failed: ${response.status}`);
  }

  return (await response.json()) as ProjectContextItem[];
}
