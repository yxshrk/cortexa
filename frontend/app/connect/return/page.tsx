"use client";

import { useEffect, useState } from "react";
import { apiJson, describeFailure, type Failure } from "@/lib/api";
import { ApiError } from "@/lib/http";

type State =
  | { kind: "working"; msg: string }
  | { kind: "error"; failure: Failure };

export default function ConnectReturnPage() {
  const [state, setState] = useState<State>({ kind: "working", msg: "Finishing connection…" });

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const projectId = params.get("projectId");
    const source = params.get("source");
    const isPopup = window.opener && !window.opener.closed;

    // Popup path: opener watches `popup.closed` and fires the ingest itself,
    // so just close. Same-tab fallback: fire the ingest here, then bounce.
    (async () => {
      if (isPopup) {
        setState({ kind: "working", msg: "Connected. Closing…" });
        window.close();
        return;
      }

      if (!projectId) {
        setState({ kind: "working", msg: "Connected." });
        return;
      }

      try {
        await apiJson("/ingest/hyperspell", { method: "POST", body: JSON.stringify({ projectId }) });
      } catch (e) {
        // 409: a sync is already running, so there's nothing to start.
        if (!(e instanceof ApiError && e.status === 409)) {
          setState({ kind: "error", failure: describeFailure(e, "Sync") });
          return;
        }
      }
      window.location.href = `/projects/${projectId}?just_connected=${encodeURIComponent(source ?? "")}`;
    })();
  }, []);

  return (
    <main className="min-h-screen flex items-center justify-center bg-ink-50">
      <div className="rounded-xl border border-ink-200 bg-white p-6 text-center max-w-md">
        {state.kind === "working" && (
          <>
            <div className="text-2xl mb-2">✓</div>
            <div className="text-ink-900 font-medium">{state.msg}</div>
            <div className="text-xs text-ink-400 mt-2">You can close this window.</div>
          </>
        )}
        {state.kind === "error" && (
          <>
            <div className="text-2xl mb-2">⚠️</div>
            <div className="text-rose-700 font-medium">{state.failure.headline}</div>
            <div className="text-xs text-ink-600 mt-2 break-words">{state.failure.message}</div>
            {state.failure.hint && <div className="text-xs text-ink-400 mt-2">{state.failure.hint}</div>}
          </>
        )}
      </div>
    </main>
  );
}
