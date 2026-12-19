/** One `postgres_changes` event as delivered by Supabase Realtime. */
export type RowChange = { eventType: string; new?: unknown; old?: unknown };

function hasId<T extends { id: string }>(row: unknown): row is T {
  return !!row && typeof row === "object" && "id" in row;
}

/**
 * Apply one live change to a list of rows, newest first. A new row goes on top,
 * unless it's already there: the first load and the subscription can both
 * deliver it. Malformed changes leave the list as it was.
 */
export function mergeRow<T extends { id: string }>(rows: T[], change: RowChange): T[] {
  if (change.eventType === "DELETE") {
    const gone = change.old;
    return hasId<T>(gone) ? rows.filter((r) => r.id !== gone.id) : rows;
  }
  const row = change.new;
  if (!hasId<T>(row)) return rows;
  const known = rows.some((r) => r.id === row.id);
  if (change.eventType === "INSERT") return known ? rows : [row, ...rows];
  return rows.map((r) => (r.id === row.id ? row : r));
}
