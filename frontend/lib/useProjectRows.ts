"use client";

import { useEffect, useState } from "react";
import { mergeRow, type RowChange } from "@/lib/realtimeRows";
import { supabase } from "@/lib/supabase";

export type RowsQuery = {
  table: string;
  columns?: string;
  /** Newest first by this column. */
  orderBy?: string;
  limit?: number;
  /** Only rows of this kind. Realtime filters on one column, and project_id
   * takes it, so live changes of another kind are dropped here. */
  kind?: string;
};

let subscriptions = 0;

/**
 * A project's rows from one table, kept up to date by Supabase Realtime.
 *
 * Declare `query` outside the component: a new object means a new subscription.
 * Rows are loaded again whenever the subscription (re)connects, because changes
 * made while it was down are never delivered.
 */
export function useProjectRows<T extends { id: string }>(query: RowsQuery, projectId: string) {
  const [rows, setRows] = useState<T[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const { table, columns = "*", orderBy, limit, kind } = query;
    let alive = true;
    let latest = 0;
    // Changes that arrive during a load may be missing from its result.
    let during: RowChange[] | null = null;

    async function load() {
      const id = ++latest;
      during = [];
      let request = supabase.from(table).select(columns).eq("project_id", projectId);
      if (kind) request = request.eq("kind", kind);
      if (orderBy) request = request.order(orderBy, { ascending: false });
      if (limit) request = request.limit(limit);
      const { data, error } = await request;
      if (!alive || id !== latest) return; // a newer load has started
      const changes = during ?? [];
      during = null;
      setError(error?.message ?? null);
      if (data) setRows(changes.reduce(mergeRow<T>, data as unknown as T[]));
      setLoading(false);
    }

    function onChange(change: RowChange) {
      const row = change.new as { kind?: string } | undefined;
      if (kind && change.eventType !== "DELETE" && row?.kind !== kind) return;
      during?.push(change);
      setRows((prev) => mergeRow(prev, change));
    }

    void load();
    const channel = supabase
      .channel(`${table}:${projectId}:${++subscriptions}`)
      .on(
        "postgres_changes",
        { event: "*", schema: "public", table, filter: `project_id=eq.${projectId}` },
        onChange,
      )
      .subscribe((status) => {
        if (status === "SUBSCRIBED") void load();
      });

    return () => {
      alive = false;
      void supabase.removeChannel(channel);
    };
  }, [query, projectId]);

  return { rows, setRows, loading, error };
}
