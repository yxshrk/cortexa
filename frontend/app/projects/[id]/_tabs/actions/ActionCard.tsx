import { useState } from "react";
import { draftText } from "@/lib/draftText";
import { ActionPayload } from "./ActionPayload";
import type { ActionStatus, ActionType, CiStatus, GeneratedAction } from "./types";

const ACTION_META: Record<ActionType, { label: string; emoji: string; tone: string }> = {
  linear_ticket: { label: "Linear ticket", emoji: "□", tone: "border-ink-200" },
  github_pr: { label: "GitHub PR", emoji: "🐙", tone: "border-slate-200" },
  devin_handoff: { label: "Devin handoff", emoji: "🤖", tone: "border-cyan-200" },
};

/** One drafted action. `request`: the user's request to run it, while it is
 * being sent (true) or after it failed (the reason). */
export function ActionCard({
  action,
  request,
  onExecute,
}: {
  action: GeneratedAction;
  request: true | string | undefined;
  onExecute: () => void;
}) {
  const meta = ACTION_META[action.action_type];
  const payload = action.payload ?? {};
  const headline = String(payload.title ?? payload.task ?? "(no title)");
  const detail = String(payload.description ?? payload.body ?? "").trim();

  const isGitHub = action.action_type === "github_pr";
  const working = action.status === "executing" || request === true;
  const problem = typeof request === "string" ? request : working ? null : action.error;

  return (
    <article className={`rounded-lg border ${meta.tone} bg-ink-50/40 p-3 space-y-2 flex flex-col`}>
      <div className="flex items-center justify-between gap-2">
        <div className="text-[10px] font-semibold uppercase tracking-[0.1em] text-ink-500 flex items-center gap-1.5">
          <span className="text-[13px]">{meta.emoji}</span>
          <span>{meta.label}</span>
        </div>
        {isGitHub && <ActionStatusPill status={action.status} />}
      </div>
      <div className="text-[13px] font-medium text-ink-900 line-clamp-2">{headline}</div>
      {detail && <p className="text-[12px] text-ink-600 line-clamp-3 leading-snug">{detail}</p>}
      {action.changed_files ? (
        <ChangedFiles files={action.changed_files} />
      ) : (
        <ActionPayload type={action.action_type} payload={payload} />
      )}

      <div className="flex-1" />

      {action.ci_status && <CiLine status={action.ci_status} summary={action.ci_summary} />}
      {action.progress && (
        <div role="status" className="text-[11px] text-ink-600 break-words">
          {action.progress}…
        </div>
      )}
      {problem && <div className="text-[11px] text-rose-700 break-words">{problem}</div>}
      {!isGitHub ? (
        <CopyDraft text={draftText(payload)} />
      ) : action.status === "executed" && action.external_url ? (
        <a
          href={action.external_url}
          target="_blank"
          rel="noreferrer"
          className="text-xs rounded-md bg-emerald-600 text-white px-2.5 py-1.5 hover:opacity-90 text-center"
        >
          Open ↗
        </a>
      ) : (
        <ExecuteButton
          working={working}
          failed={action.status === "failed" || typeof request === "string"}
          onClick={onExecute}
        />
      )}
    </article>
  );
}

function ExecuteButton({ working, failed, onClick }: { working: boolean; failed: boolean; onClick: () => void }) {
  return (
    <button
      onClick={onClick}
      disabled={working}
      className={
        "text-[12px] font-medium rounded-md px-2.5 py-1.5 transition-opacity duration-150 " +
        (failed ? "bg-rose-600" : "bg-ink-900") +
        " text-white hover:opacity-90 disabled:opacity-50"
      }
    >
      {working ? "Working…" : failed ? "Retry" : "Write the fix"}
    </button>
  );
}

function CopyDraft({ text }: { text: string }) {
  const [label, setLabel] = useState("Copy draft");
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setLabel("Copied");
    } catch {
      setLabel("Couldn't copy");
    }
    setTimeout(() => setLabel("Copy draft"), 2000);
  }
  return (
    <button
      onClick={copy}
      className="text-[12px] font-medium rounded-md border border-ink-300 bg-white text-ink-900 px-2.5 py-1.5 hover:border-ink-500 transition-colors duration-150"
    >
      <span aria-live="polite">{label}</span>
    </button>
  );
}

const CI: Record<CiStatus, { label: string; cls: string }> = {
  pending: { label: "Checks running", cls: "text-cyan-700" },
  passing: { label: "Checks pass", cls: "text-emerald-700" },
  failing: { label: "Checks fail", cls: "text-rose-700" },
  none: { label: "No checks", cls: "text-ink-600" },
  unknown: { label: "Checks unclear", cls: "text-amber-700" },
};

function CiLine({ status, summary }: { status: CiStatus; summary: string | null }) {
  return (
    <div role="status" className="text-[11px] text-ink-600 break-words">
      <span className={`font-semibold ${CI[status].cls}`}>{CI[status].label}</span>
      {summary && <> · {summary}</>}
    </div>
  );
}

function ChangedFiles({ files }: { files: string[] }) {
  return (
    <details className="text-[11px] text-ink-600">
      <summary className="cursor-pointer hover:text-ink-900">
        {files.length} file{files.length === 1 ? "" : "s"} changed
      </summary>
      <ul className="mt-1 space-y-0.5 pl-3 font-mono">
        {files.map((f) => (
          <li key={f} className="break-all">
            {f}
          </li>
        ))}
      </ul>
    </details>
  );
}

const STATUS_TONE: Record<ActionStatus, string> = {
  draft: "bg-ink-100 text-ink-600",
  executing: "bg-cyan-100 text-cyan-700",
  executed: "bg-emerald-100 text-emerald-700",
  failed: "bg-rose-100 text-rose-700",
};

function ActionStatusPill({ status }: { status: ActionStatus }) {
  return (
    <span className={`text-[10px] uppercase tracking-wider px-2 py-0.5 rounded-full font-semibold ${STATUS_TONE[status]}`}>
      {status}
    </span>
  );
}
