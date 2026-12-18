"use client";

import { useCallback, useEffect, useState } from "react";
import { apiJson } from "@/lib/api";
import { rememberProject, startGitHubConnect, type GitHubStatus } from "@/lib/github";

const BUTTON =
  "rounded-md border border-ink-200 px-2.5 py-1.5 text-[12px] font-medium text-ink-900 hover:bg-ink-50 disabled:opacity-50";

/** Connect GitHub and choose the repo this project's code fixes go to. */
export function GitHubPanel({ projectId }: { projectId: string }) {
  const [status, setStatus] = useState<GitHubStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(
    async () => setStatus(await apiJson<GitHubStatus>(`/github/status?projectId=${projectId}`)),
    [projectId],
  );

  const run = useCallback(async (action: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void run(load);
  }, [run, load]);

  // Undefined when a teammate linked a repo this user can't push to.
  const linked = status?.repos.find((r) => r.fullName === status.linkedRepo);

  return (
    <section aria-label="GitHub" className="rounded-xl border border-ink-200 bg-white p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-[13px] font-semibold text-ink-900">GitHub</h2>
          <p className="mt-0.5 text-[12px] text-ink-600">{describe(status)}</p>
        </div>

        {status?.configured && !status.login && (
          <button className={BUTTON} disabled={busy} onClick={() => run(() => startGitHubConnect(projectId))}>
            Connect GitHub
          </button>
        )}

        {status?.login && (
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="Repository for this project"
              value={linked?.id ?? ""}
              disabled={busy || status.repos.length === 0}
              onChange={(e) => {
                const repoId = Number(e.target.value);
                void run(async () => {
                  await apiJson("/github/repository", {
                    method: "PUT",
                    body: JSON.stringify({ projectId, repoId }),
                  });
                  await load();
                });
              }}
              className="max-w-[260px] rounded-md border border-ink-200 bg-white px-2 py-1.5 text-[12px] text-ink-900"
            >
              <option value="" disabled>
                {status.linkedRepo && !linked ? status.linkedRepo : "Choose a repository"}
              </option>
              {status.repos.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.fullName}
                  {r.private ? "" : " (public)"}
                </option>
              ))}
            </select>
            {status.installUrl && (
              <a className={BUTTON} href={status.installUrl} onClick={() => rememberProject(projectId)}>
                Add repositories
              </a>
            )}
            <button className={BUTTON} disabled={busy} onClick={() => run(() => startGitHubConnect(projectId))}>
              Refresh
            </button>
            <button
              className={BUTTON}
              disabled={busy}
              onClick={() =>
                run(async () => {
                  await apiJson("/github/account", { method: "DELETE" });
                  await load();
                })
              }
            >
              Disconnect
            </button>
          </div>
        )}
      </div>
      {linked && !linked.private && (
        <p className="mt-2 text-[12px] text-amber-700">
          {linked.fullName} is public, so anyone can read the pull requests Claude writes from your meetings and
          documents.
        </p>
      )}
      {error && (
        <p role="alert" className="mt-2 text-[12px] text-rose-700">
          {error}
        </p>
      )}
    </section>
  );
}

function describe(status: GitHubStatus | null): string {
  if (!status) return "Checking the connection…";
  if (!status.configured) return "GitHub isn't set up on this server, so code fixes are off.";
  if (!status.login) {
    return status.linkedRepo
      ? `Fixes go to ${status.linkedRepo}. Connect your own GitHub to run them.`
      : "Connect GitHub to turn approved fixes into draft pull requests.";
  }
  if (status.repos.length === 0) {
    return `Signed in as @${status.login}. Use Add repositories to choose what Cortexa can reach.`;
  }
  if (!status.linkedRepo) return `Signed in as @${status.login}. Choose where this project's fixes go.`;
  return `Signed in as @${status.login}. Fixes open as draft pull requests in ${status.linkedRepo}.`;
}
