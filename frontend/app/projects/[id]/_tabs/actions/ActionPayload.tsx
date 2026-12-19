import type { ActionType } from "./types";

type Payload = Record<string, unknown>;

/**
 * A short preview of what was drafted. backend/services/action_drafter.py and
 * the demo data in data/ name some fields differently, so both are accepted.
 */
export function ActionPayload({ type, payload }: { type: ActionType; payload: Payload }) {
  switch (type) {
    case "github_pr":
      return <GitHubPreview payload={payload} />;
    case "linear_ticket":
      return <LinearPreview payload={payload} />;
    case "devin_handoff":
      return <DevinPreview payload={payload} />;
  }
}

function GitHubPreview({ payload }: { payload: Payload }) {
  const branch = text(payload.branch) || text(payload.head_branch);
  const files = list(payload.files_to_touch ?? payload.files)
    .map((f) => text(f) || text((f as { path?: unknown } | null)?.path))
    .filter(Boolean);
  return (
    <div className="text-[11px] text-ink-400 space-y-0.5 font-mono">
      {branch && <div>branch: {branch}</div>}
      {files.length > 0 && (
        <div className="break-all">
          files: {files.slice(0, 2).join(", ")}
          {files.length > 2 && ` +${files.length - 2}`}
        </div>
      )}
    </div>
  );
}

function LinearPreview({ payload }: { payload: Payload }) {
  const priority = text(payload.priority);
  const labels = list(payload.labels).slice(0, 3).map(String);
  return (
    <div className="text-[11px] text-ink-400 flex flex-wrap gap-1">
      {[...(priority ? [`priority: ${priority}`] : []), ...labels].map((tag, i) => (
        <span key={i} className="rounded bg-ink-100 px-1.5 py-0.5">
          {tag}
        </span>
      ))}
    </div>
  );
}

function DevinPreview({ payload }: { payload: Payload }) {
  const criteria = list(payload.acceptance_criteria).map(String);
  if (criteria.length > 0) {
    return (
      <details className="text-[11px] text-ink-400">
        <summary className="cursor-pointer hover:text-ink-600">
          {criteria.length} acceptance criteri{criteria.length === 1 ? "on" : "a"}
        </summary>
        <ul className="mt-1 space-y-0.5 pl-3 list-disc">
          {criteria.map((c, i) => (
            <li key={i} className="break-words">
              {c}
            </li>
          ))}
        </ul>
      </details>
    );
  }
  const [repo, branch] = [text(payload.repo), text(payload.starting_branch)];
  if (!repo && !branch) return null;
  return (
    <div className="text-[11px] text-ink-400 space-y-0.5 font-mono">
      {repo && <div>repo: {repo}</div>}
      {branch && <div>from: {branch}</div>}
    </div>
  );
}

function text(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function list(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}
