"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { apiFetch, FASTAPI_URL } from "@/lib/api";
import { CONNECTORS, ConnectorId, supabase } from "@/lib/supabase";

type ProjectContext = {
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

type ConnStatus = "connected" | "not_connected" | "beta";

/** What the last event of a sync says (backend/routers/ingest.py). */
type IngestSummary = {
  counts: Partial<Record<"inserted" | "updated" | "unchanged" | "removed" | "errors", number>>;
  by_source: Record<string, number>;
  errors: Record<string, string>;
  notes: string[];
};

type IngestResult =
  | { kind: "idle" }
  | { kind: "running" }
  | ({ kind: "ok"; sources: Record<string, number>; at: number } & Omit<IngestSummary, "by_source">)
  | { kind: "error"; status?: number; headline?: string; message: string; at: number };

type IngestProgressEvent = {
  ts?: string;
  phase?: "load" | "embed" | "upsert" | "finalize" | string;
  kind?: "start" | "progress" | "end" | "info" | "reasoning" | "error";
  message?: string;
  percent?: number | null;
  extra?: Record<string, unknown>;
};

type IngestRun = {
  id: string;
  project_id: string;
  kind?: "plan" | "ingest" | string;
  status: "queued" | "running" | "ready" | "error";
  error: string | null;
  progress: IngestProgressEvent[] | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
};

export default function ConnectorsTab({ projectId }: { projectId: string }) {
  const [statuses, setStatuses] = useState<Record<string, ConnStatus> | null>(null);
  const [docs, setDocs] = useState<ProjectContext[]>([]);
  const [selectedSource, setSelectedSource] = useState<ConnectorId>("slack");
  const [selectedDocId, setSelectedDocId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [ingestResult, setIngestResult] = useState<IngestResult>({ kind: "idle" });
  const [ingestRuns, setIngestRuns] = useState<IngestRun[]>([]);

  // Initial load + realtime subscription on project_context + ingest runs
  useEffect(() => {
    setLoading(true);
    void Promise.all([
      supabase
        .from("project_context")
        .select("*")
        .eq("project_id", projectId)
        .order("ts", { ascending: false }),
      supabase
        .from("generation_runs")
        .select("*")
        .eq("project_id", projectId)
        .eq("kind", "ingest")
        .order("created_at", { ascending: false })
        .limit(10),
    ]).then(([d, r]) => {
      setDocs((d.data ?? []) as ProjectContext[]);
      setIngestRuns((r.data ?? []) as IngestRun[]);
      setLoading(false);
    });

    const channel = supabase
      .channel(`pc:${projectId}`)
      .on(
        "postgres_changes",
        { event: "*", schema: "public", table: "project_context", filter: `project_id=eq.${projectId}` },
        (p) => {
          setDocs((prev) => {
            if (p.eventType === "INSERT") return [p.new as ProjectContext, ...prev];
            if (p.eventType === "UPDATE")
              return prev.map((d) => (d.id === (p.new as ProjectContext).id ? (p.new as ProjectContext) : d));
            if (p.eventType === "DELETE")
              return prev.filter((d) => d.id !== (p.old as ProjectContext).id);
            return prev;
          });
        },
      )
      .on(
        "postgres_changes",
        { event: "*", schema: "public", table: "generation_runs", filter: `project_id=eq.${projectId}` },
        (p) => {
          // Realtime can't filter on `kind`; do it client-side.
          const row = (p.new ?? p.old) as IngestRun | undefined;
          if (!row || row.kind !== "ingest") return;
          setIngestRuns((prev) => mergeIngestRow(prev, p));
        },
      )
      .subscribe();
    return () => {
      supabase.removeChannel(channel);
    };
  }, [projectId]);

  // Connection status from Yash's /connect/status (with heuristic fallback)
  useEffect(() => {
    apiFetch(`/connect/status?projectId=${projectId}`)
      .then((r) => (r.ok ? r.json() : Promise.reject(r.statusText)))
      .then(setStatuses)
      .catch(() => {
        // Fallback heuristic: presence of any project_context row of a source ⇒ connected.
        const seen = new Set(docs.map((d) => d.source));
        setStatuses({
          slack: seen.has("slack") ? "connected" : "not_connected",
          drive: seen.has("drive") ? "connected" : "not_connected",
          notion: seen.has("notion") ? "connected" : "not_connected",
          gmail: seen.has("gmail") ? "connected" : "not_connected",
          github: "beta",
        });
      });
  }, [projectId, docs.length]);

  const docsForSource = useMemo(
    () => docs.filter((d) => d.source === selectedSource),
    [docs, selectedSource],
  );
  const selectedDoc = docsForSource.find((d) => d.id === selectedDocId) ?? docsForSource[0];
  // The sync that is running (if any), and the last one that ended.
  const activeIngestRun = useMemo(
    () => ingestRuns.find((r) => r.status === "running" || r.status === "queued") ?? null,
    [ingestRuns],
  );
  const lastFinishedRun = useMemo(
    () => ingestRuns.find((r) => r.status === "ready" || r.status === "error") ?? null,
    [ingestRuns],
  );
  // Mirror run lifecycle into the banner state so the user sees the same
  // success/error shape regardless of whether they triggered the run from
  // this tab or from /connect/return.
  useEffect(() => {
    if (activeIngestRun) {
      setIngestResult((prev) => (prev.kind === "running" ? prev : { kind: "running" }));
      return;
    }
    if (!lastFinishedRun) return;
    const at = +new Date(lastFinishedRun.finished_at ?? lastFinishedRun.created_at);
    setIngestResult((prev) => {
      if ((prev.kind === "ok" || prev.kind === "error") && prev.at >= at) return prev;
      if (lastFinishedRun.status === "error") {
        return { kind: "error", headline: "Sync failed", message: lastFinishedRun.error ?? "Unknown error", at };
      }
      const final = (lastFinishedRun.progress ?? []).findLast((e) => e.phase === "finalize" && e.kind === "end");
      const extra = (final?.extra ?? {}) as Partial<IngestSummary>;
      return {
        kind: "ok",
        counts: extra.counts ?? {},
        sources: extra.by_source ?? {},
        errors: extra.errors ?? {},
        notes: extra.notes ?? [],
        at,
      };
    });
  }, [activeIngestRun, lastFinishedRun]);

  // Track in-flight ingest so the popup-watcher and the "just_connected"
  // bootstrap path never double-fire.
  const ingestInFlight = useRef(false);
  const [deletingIds, setDeletingIds] = useState<Record<string, boolean>>({});
  const [revoking, setRevoking] = useState<ConnectorId | null>(null);

  async function refreshIngest() {
    if (ingestInFlight.current) return;
    ingestInFlight.current = true;
    setIngestResult({ kind: "running" });
    try {
      const r = await apiFetch("/ingest/hyperspell", {
        method: "POST",
        body: JSON.stringify({ projectId }),
      });
      if (r.status === 409) {
        // Another ingest is already running — that's fine, realtime will pick it up.
        setIngestResult({ kind: "running" });
        return;
      }
      if (!r.ok) {
        const text = await r.text().catch(() => "");
        setIngestResult({
          kind: "error",
          status: r.status,
          message: extractErrorMessage(text) || r.statusText || "Unknown error",
          at: Date.now(),
        });
        return;
      }
      // Async backend: response is { runId, status, started_at }. Final metrics
      // arrive on generation_runs.progress via realtime; the live progress card
      // reads them from there.
      setIngestResult({ kind: "running" });
    } catch (e) {
      setIngestResult({
        kind: "error",
        message: e instanceof Error ? e.message : String(e),
        at: Date.now(),
      });
    } finally {
      ingestInFlight.current = false;
    }
  }

  async function deleteDocument(doc: ProjectContext) {
    if (deletingIds[doc.id]) return;
    if (!window.confirm(`Delete "${doc.title ?? "(untitled)"}"? Re-syncing will pull it back from ${doc.source}.`)) {
      return;
    }
    setDeletingIds((m) => ({ ...m, [doc.id]: true }));
    // Optimistic remove; realtime DELETE will reconcile.
    setDocs((prev) => prev.filter((d) => d.id !== doc.id));
    if (selectedDocId === doc.id) setSelectedDocId(null);
    try {
      const r = await apiFetch(`/ingest/document/${doc.id}`, {
        method: "DELETE",
      });
      if (!r.ok) {
        const text = await r.text().catch(() => "");
        // Roll back optimistic remove on failure.
        setDocs((prev) => (prev.some((d) => d.id === doc.id) ? prev : [doc, ...prev]));
        alert(`Delete failed: ${extractErrorMessage(text) || r.statusText}`);
      }
    } catch (e) {
      setDocs((prev) => (prev.some((d) => d.id === doc.id) ? prev : [doc, ...prev]));
      alert(`Delete failed: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setDeletingIds((m) => {
        const n = { ...m };
        delete n[doc.id];
        return n;
      });
    }
  }

  async function disconnectSource(source: ConnectorId) {
    if (revoking) return;
    if (!window.confirm(`Disconnect ${source}? You'll need to OAuth again to re-pull.`)) return;
    setRevoking(source);
    try {
      const r = await apiFetch("/connect/revoke", {
        method: "POST",
        body: JSON.stringify({ projectId, source }),
      });
      if (!r.ok) {
        const text = await r.text().catch(() => "");
        alert(`Disconnect failed: ${extractErrorMessage(text) || r.statusText}`);
        return;
      }
      // Re-fetch status (cache-busted on the backend by /connect/revoke).
      const s = await apiFetch(`/connect/status?projectId=${projectId}`);
      if (s.ok) setStatuses(await s.json());
    } catch (e) {
      alert(`Disconnect failed: ${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setRevoking(null);
    }
  }

  // FastAPI errors come back as `{"detail": "..."}` (or `{"detail": [...]}` for
  // pydantic validation). Pull the human string out so the banner doesn't show
  // raw JSON to the user.
  function extractErrorMessage(text: string): string {
    if (!text) return "";
    try {
      const parsed = JSON.parse(text);
      if (typeof parsed === "string") return parsed;
      if (parsed && typeof parsed === "object") {
        const detail = (parsed as { detail?: unknown }).detail;
        if (typeof detail === "string") return detail;
        if (Array.isArray(detail)) {
          return detail
            .map((d) =>
              typeof d === "string"
                ? d
                : (d as { msg?: string })?.msg ?? JSON.stringify(d),
            )
            .join("; ");
        }
        if (detail && typeof detail === "object") {
          return (detail as { message?: string }).message ?? JSON.stringify(detail);
        }
      }
    } catch {
      /* not JSON */
    }
    return text.slice(0, 240);
  }

  async function startConnect(source: ConnectorId) {
    // Pre-open the popup SYNCHRONOUSLY inside the click handler. Browsers
    // (especially Safari) block window.open() called after an `await`, because
    // popups must originate from a direct user gesture. We open about:blank
    // now and navigate it to the OAuth URL once we have it.
    //
    // NOTE: no `noopener` — we keep the handle so we can poll `popup.closed`
    // and auto-fire ingestion when OAuth finishes.
    const popup = window.open("about:blank", "_blank");

    // Where Hyperspell sends the user after OAuth. Hits a tiny page that
    // closes itself; meanwhile this tab's polling loop fires the ingest.
    const redirectUrl = `${window.location.origin}/connect/return?projectId=${encodeURIComponent(projectId)}&source=${encodeURIComponent(source)}`;

    try {
      const r = await apiFetch("/connect/start", {
        method: "POST",
        body: JSON.stringify({ projectId, source, redirectUrl }),
      });
      if (!r.ok) {
        popup?.close();
        alert(`Connect failed: ${r.status} ${await r.text()}`);
        return;
      }
      const { url } = await r.json();
      if (!url) {
        popup?.close();
        return;
      }
      if (popup && !popup.closed) {
        popup.location.href = url;
        watchPopupAndIngest(popup, source);
      } else {
        // Popup blocked → same-tab redirect. The /connect/return page will
        // POST the ingest and bounce the user back to /projects/<id>.
        window.location.href = url;
      }
    } catch (e) {
      popup?.close();
      alert(`Connect error: ${e instanceof Error ? e.message : String(e)}`);
    }
  }

  // Poll for popup close; once it closes, fire one ingest. Times out after
  // 10 minutes so we don't leak the interval if the user wanders off.
  function watchPopupAndIngest(popup: Window, _source: ConnectorId) {
    const start = Date.now();
    const iv = window.setInterval(() => {
      const closed = (() => {
        try {
          return popup.closed;
        } catch {
          // Cross-origin access throws while OAuth is on Hyperspell's domain.
          // Treat as "still open" — `popup.closed` is the one property browsers
          // expose across origins, but some configurations still throw.
          return false;
        }
      })();
      if (closed) {
        window.clearInterval(iv);
        void refreshIngest();
      } else if (Date.now() - start > 10 * 60_000) {
        window.clearInterval(iv);
      }
    }, 750);
  }

  return (
    <div className="space-y-3">
      <IngestBanner result={ingestResult} latest={activeIngestRun?.progress?.at(-1)} onDismiss={() => setIngestResult({ kind: "idle" })} />
    <div className="grid grid-cols-12 gap-4 min-h-[calc(100vh-320px)]">
      {/* Column 1 — Connectors */}
      <aside className="col-span-3 rounded-xl border border-ink-200 bg-white p-3">
        <div className="flex items-center justify-between mb-3 px-1">
          <h2 className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-400">
            Connectors
          </h2>
          <button
            onClick={refreshIngest}
            className="text-ink-400 hover:text-ink-900 transition-colors duration-150 text-sm"
            title="Force /ingest/hyperspell"
          >
            🔄
          </button>
        </div>
        <ul className="space-y-0.5">
          {CONNECTORS.map((c) => {
            const status = statuses?.[c.id] ?? "not_connected";
            const active = selectedSource === c.id;
            return (
              <li key={c.id}>
                <button
                  onClick={() => {
                    setSelectedSource(c.id);
                    setSelectedDocId(null);
                  }}
                  className={
                    "w-full text-left rounded-lg px-3 py-2 flex items-center justify-between transition-colors duration-150 " +
                    (active
                      ? "bg-ink-900 text-white"
                      : "hover:bg-ink-100 text-ink-900")
                  }
                >
                  <span className="flex items-center gap-2">
                    <span className="text-[15px]">{c.emoji}</span>
                    <span className="text-[13px] font-medium">{c.label}</span>
                  </span>
                  <StatusPill status={status} dark={active} />
                </button>
              </li>
            );
          })}
        </ul>
        {(() => {
          const c = CONNECTORS.find((x) => x.id === selectedSource);
          // `unsupported` (e.g. gmail) — Hyperspell doesn't expose it.
          // `beta` (github) connects on the Actions tab, not through Hyperspell.
          const disabled = c && ("unsupported" in c || "beta" in c);
          const tooltip =
            c && "tooltip" in c && typeof c.tooltip === "string" ? c.tooltip : undefined;
          const status = statuses?.[selectedSource] ?? "not_connected";
          const isConnected = status === "connected";

          if (disabled) {
            return (
              <button
                disabled
                title={tooltip}
                className="mt-3 w-full rounded-lg border border-dashed border-ink-200 px-3 py-2 text-sm text-ink-400 cursor-not-allowed opacity-60"
              >
                {c?.label} — {("unsupported" in (c ?? {})) ? "not supported by Hyperspell" : "connect it on the Actions tab"}
              </button>
            );
          }
          if (isConnected) {
            const isRevoking = revoking === selectedSource;
            const isSyncing = ingestResult.kind === "running";
            return (
              <div className="mt-3 space-y-1.5">
                <button
                  onClick={refreshIngest}
                  disabled={isSyncing}
                  className="w-full rounded-lg bg-ink-900 text-white px-3 py-2 text-sm hover:opacity-90 disabled:opacity-50"
                >
                  {isSyncing ? "Syncing…" : `🔄 Sync ${c?.label}`}
                </button>
                <button
                  onClick={() => disconnectSource(selectedSource)}
                  disabled={isRevoking}
                  className="w-full rounded-lg border border-ink-200 px-3 py-2 text-xs text-ink-600 hover:text-rose-700 hover:border-rose-300 disabled:opacity-50"
                >
                  {isRevoking ? "Disconnecting…" : `Disconnect ${c?.label}`}
                </button>
              </div>
            );
          }
          return (
            <button
              onClick={() => startConnect(selectedSource)}
              disabled={disabled}
              title={tooltip}
              className={
                "mt-3 w-full rounded-lg border px-3 py-2 text-[13px] transition-colors duration-150 " +
                (disabled
                  ? "border-ink-200 text-ink-400 cursor-not-allowed opacity-50"
                  : "border-dashed border-ink-300 text-ink-500 hover:text-ink-900 hover:border-ink-500 hover:bg-ink-50")
              }
            >
              {disabled
                ? `${c?.label} — ${("unsupported" in (c ?? {})) ? "not supported" : "beta"}`
                : `+ Connect ${c?.label}`}
            </button>
          );
        })()}
      </aside>

      {/* Column 2 — Documents */}
      <section className="col-span-5 rounded-xl border border-ink-200 bg-white p-3">
        <h2 className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-400 mb-3 px-1">
          Documents <span className="text-ink-300 font-normal normal-case tracking-normal">({docsForSource.length})</span>
        </h2>
        {loading && <div className="text-[13px] text-ink-400 px-1">Loading…</div>}
        {!loading && docsForSource.length === 0 && (
          <EmptyDocs onIngest={refreshIngest} source={selectedSource} />
        )}
        <ul className="space-y-1.5">
          {docsForSource.map((d) => {
            const active = (selectedDoc?.id ?? null) === d.id;
            const isDeleting = !!deletingIds[d.id];
            return (
              <li key={d.id}>
                <div
                  className={
                    "group relative rounded-lg border p-3 transition-colors duration-150 " +
                    (active
                      ? "border-ink-900 bg-ink-50"
                      : "border-ink-200 hover:border-ink-300 hover:bg-ink-50/60")
                  }
                >
                  <button
                    onClick={() => setSelectedDocId(d.id)}
                    className="w-full text-left pr-7"
                  >
                    <div className="flex items-center gap-2 mb-1">
                      <SourceBadge source={d.source} />
                      {d.chunk_count > 0 && (
                        <span title="Search can find this document" className="text-[11px] text-emerald-600 font-medium">
                          ✓ searchable
                        </span>
                      )}
                    </div>
                    <div className="text-[13px] font-medium text-ink-900 truncate">{d.title ?? d.snippet?.slice(0, 60) ?? "(untitled)"}</div>
                    <div className="text-[11px] text-ink-400 truncate mt-0.5">
                      {d.author ? `${d.author} · ` : ""}
                      {new Date(d.source_updated_at ?? d.ts).toLocaleString()}
                    </div>
                  </button>
                  <button
                    onClick={(e) => {
                      e.stopPropagation();
                      void deleteDocument(d);
                    }}
                    disabled={isDeleting}
                    title="Delete this document"
                    className="absolute top-2 right-2 h-6 w-6 inline-flex items-center justify-center rounded-md text-ink-400 opacity-0 group-hover:opacity-100 hover:bg-rose-50 hover:text-rose-700 transition disabled:opacity-50"
                    aria-label="Delete document"
                  >
                    {isDeleting ? "…" : "×"}
                  </button>
                </div>
              </li>
            );
          })}
        </ul>
      </section>

      {/* Column 3 — Chunks / Detail */}
      <aside className="col-span-4 rounded-xl border border-ink-200 bg-white p-3">
        <h2 className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-400 mb-3 px-1">
          Detail
        </h2>
        {!selectedDoc && (
          <div className="text-[13px] text-ink-400 px-1 py-2">Select a document.</div>
        )}
        {selectedDoc && (
          <div className="space-y-3">
            <div>
              <div className="text-[11px] font-medium uppercase tracking-[0.08em] text-ink-400 mb-0.5">Title</div>
              <div className="text-[13px] font-medium text-ink-900">{selectedDoc.title ?? "(untitled)"}</div>
            </div>
            {selectedDoc.ref_url && (
              <div>
                <div className="text-[11px] font-medium uppercase tracking-[0.08em] text-ink-400 mb-0.5">Source URL</div>
                <a href={selectedDoc.ref_url} target="_blank" rel="noreferrer"
                   className="text-[13px] text-blue-600 hover:underline break-all transition-colors duration-150">
                  {selectedDoc.ref_url}
                </a>
              </div>
            )}
            <div>
              <div className="text-[11px] font-medium uppercase tracking-[0.08em] text-ink-400 mb-1">Snippet</div>
              <p className="text-[13px] text-ink-600 leading-relaxed">{selectedDoc.snippet}</p>
            </div>
            <div>
              <div className="text-[11px] font-medium uppercase tracking-[0.08em] text-ink-400 mb-1">Full text</div>
              <pre className="text-[11px] whitespace-pre-wrap bg-ink-50 border border-ink-200 rounded-lg p-2.5 max-h-72 overflow-auto text-ink-600 leading-relaxed">
                {selectedDoc.full_text ?? "(not stored)"}
              </pre>
            </div>
            <div className="grid grid-cols-2 gap-2">
              {[
                { label: "external_id", value: selectedDoc.external_id ?? "—" },
                { label: "passages", value: String(selectedDoc.chunk_count) },
                { label: "source_created_at", value: selectedDoc.source_created_at ?? "—" },
                { label: "source_updated_at", value: selectedDoc.source_updated_at ?? "—" },
              ].map(({ label, value }) => (
                <div key={label}>
                  <div className="text-[10px] font-medium uppercase tracking-[0.08em] text-ink-400 mb-0.5">{label}</div>
                  <code className="text-[11px] text-ink-600">{value}</code>
                </div>
              ))}
            </div>
          </div>
        )}
      </aside>
    </div>
    </div>
  );
}

function IngestBanner({
  result,
  latest,
  onDismiss,
}: {
  result: IngestResult;
  latest: IngestProgressEvent | undefined;
  onDismiss: () => void;
}) {
  if (result.kind === "idle") return null;
  if (result.kind === "running") {
    return (
      <div className="rounded-md border border-ink-200 bg-ink-50 px-3 py-1.5 text-xs text-ink-600">
        Syncing… {latest?.message}
      </div>
    );
  }
  if (result.kind === "error") {
    const headline = (() => {
      if (result.headline) return result.headline;
      if (result.status === 401) return "You're signed out";
      if (result.status === 404) return "Project not found";
      if (result.status && result.status >= 500) return "Backend error";
      if (result.status) return `Ingest failed (${result.status})`;
      return "Couldn't reach backend";
    })();
    const hint = (() => {
      if (result.status === 401)
        return "Reload the page and sign in again.";
      if (result.status === 404) return null;
      if (result.status && result.status >= 500) return null;
      if (!result.status && !result.headline) return `Is the backend up at ${getFastApiOrigin()}?`;
      return null;
    })();
    return (
      <div className="rounded-md border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs text-rose-800 flex items-start justify-between gap-3">
        <div className="min-w-0">
          <span className="font-medium">{headline}.</span>{" "}
          <span className="opacity-80 break-words">{result.message}</span>
          {hint && <span className="opacity-60"> · {hint}</span>}
        </div>
        <button onClick={onDismiss} className="text-rose-700 hover:opacity-70 shrink-0" aria-label="Dismiss">×</button>
      </div>
    );
  }
  // ok
  const { inserted = 0, updated = 0, unchanged = 0, removed = 0, errors: failed = 0 } = result.counts;
  const changes = [
    `${inserted} new`,
    `${updated} updated`,
    `${unchanged} unchanged`,
    removed > 0 && `${removed} removed`,
    failed > 0 && `${failed} failed`,
  ].filter(Boolean);
  const problems = [
    ...Object.entries(result.errors).map(([source, message]) => `${source} couldn't be synced: ${message}`),
    ...result.notes,
  ];
  const tone =
    problems.length > 0 || failed > 0
      ? "border-amber-200 bg-amber-50 text-amber-900"
      : "border-emerald-200 bg-emerald-50 text-emerald-900";
  return (
    <div className={`rounded-md border ${tone} px-3 py-1.5 text-xs flex items-start justify-between gap-3`}>
      <div className="min-w-0">
        <span className="font-medium">Synced: {changes.join(", ")}.</span>
        {Object.keys(result.sources).length > 0 && (
          <span className="opacity-80">
            {" "}
            {Object.entries(result.sources)
              .map(([source, n]) => `${source} ${n}`)
              .join(", ")}
          </span>
        )}
        {problems.map((p) => (
          <div key={p} className="break-words">
            {p}
          </div>
        ))}
      </div>
      <button onClick={onDismiss} className="hover:opacity-70 shrink-0" aria-label="Dismiss">×</button>
    </div>
  );
}

function getFastApiOrigin(): string {
  try {
    return new URL(FASTAPI_URL).origin;
  } catch {
    return FASTAPI_URL;
  }
}

function StatusPill({ status, dark }: { status: ConnStatus; dark: boolean }) {
  const cfg = {
    connected:     { label: "✓",   cls: "bg-emerald-100 text-emerald-700 font-semibold" },
    not_connected: { label: "—",   cls: "bg-ink-100 text-ink-400" },
    beta:          { label: "β",   cls: "bg-amber-100 text-amber-700 font-medium" },
  }[status];
  return (
    <span className={"text-[11px] px-1.5 py-0.5 rounded-md " + (dark ? "bg-white/10 text-white/70" : cfg.cls)}>
      {cfg.label}
    </span>
  );
}

function SourceBadge({ source }: { source: ConnectorId }) {
  const c = CONNECTORS.find((x) => x.id === source);
  return (
    <span className="text-[10px] uppercase tracking-[0.08em] px-1.5 py-0.5 rounded-md bg-ink-100 text-ink-500 font-semibold">
      {c?.emoji} {c?.label}
    </span>
  );
}

function EmptyDocs({ onIngest, source }: { onIngest: () => void; source: ConnectorId }) {
  return (
    <div className="rounded-xl border border-dashed border-ink-200 p-6 text-center text-ink-400">
      <div className="text-[13px] mb-3">No {source} documents indexed yet.</div>
      <button
        onClick={onIngest}
        className="text-[13px] rounded-lg bg-ink-900 text-white px-3 py-1.5 hover:opacity-90 transition-opacity duration-150"
      >
        Pull from Hyperspell
      </button>
      <div className="text-[11px] text-ink-400 mt-2">
        Calls <code>POST /ingest/hyperspell</code> on your FastAPI.
      </div>
    </div>
  );
}

function mergeIngestRow(
  prev: IngestRun[],
  payload: { eventType: string; new?: unknown; old?: unknown },
): IngestRun[] {
  const isObj = (v: unknown): v is IngestRun =>
    !!v && typeof v === "object" && "id" in (v as Record<string, unknown>);
  if (payload.eventType === "INSERT") {
    if (!isObj(payload.new)) return prev;
    const row = payload.new;
    if (prev.some((p) => p.id === row.id)) return prev;
    return [row, ...prev];
  }
  if (payload.eventType === "UPDATE") {
    if (!isObj(payload.new)) return prev;
    const row = payload.new;
    return prev.map((p) => (p.id === row.id ? row : p));
  }
  if (payload.eventType === "DELETE") {
    if (!isObj(payload.old)) return prev;
    const row = payload.old;
    return prev.filter((p) => p.id !== row.id);
  }
  return prev;
}
