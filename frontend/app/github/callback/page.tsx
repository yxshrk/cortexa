"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { apiJson } from "@/lib/api";
import { rememberedProject, startGitHubConnect } from "@/lib/github";

/** Where GitHub sends people back, after either
 *  - approving the connection (`code` + `state`), or
 *  - installing the App on more repos (no `state`): connect again to pick them up.
 */
export default function GitHubCallbackPage() {
  const [error, setError] = useState<string | null>(null);
  const [projectId, setProjectId] = useState<string | null>(null);
  const started = useRef(false);

  useEffect(() => {
    // The code works once; React strict mode runs effects twice in dev.
    if (started.current) return;
    started.current = true;

    const params = new URLSearchParams(window.location.search);
    const code = params.get("code");
    const state = params.get("state");
    const project = rememberedProject();
    setProjectId(project);

    (async () => {
      if (params.get("error")) throw new Error("GitHub access wasn't approved.");
      if (code && state) {
        const done = await apiJson<{ projectId: string }>("/github/connect/complete", {
          method: "POST",
          body: JSON.stringify({ code, state }),
        });
        window.location.replace(`/projects/${done.projectId}?tab=actions`);
      } else if (project) {
        await startGitHubConnect(project);
      } else {
        throw new Error("Open a project and choose Connect GitHub to finish.");
      }
    })().catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, []);

  return (
    <main className="flex min-h-screen items-center justify-center bg-ink-50 px-4">
      <div className="max-w-md rounded-xl border border-ink-200 bg-white p-6 text-center text-[13px] text-ink-900">
        {error ? (
          <>
            <p role="alert">{error}</p>
            <Link
              href={projectId ? `/projects/${projectId}?tab=actions` : "/"}
              className="mt-3 inline-block underline"
            >
              {projectId ? "Back to the project" : "Back to projects"}
            </Link>
          </>
        ) : (
          <p role="status">Connecting GitHub…</p>
        )}
      </div>
    </main>
  );
}
