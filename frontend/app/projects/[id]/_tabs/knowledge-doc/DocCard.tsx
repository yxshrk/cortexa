import { DocStatusPill } from "./StatusPills";
import type { BulletItem, KnowledgeDocument } from "./types";

/** Summary + the four synthesis lists of one knowledge document. */
export function DocCard({ doc }: { doc: KnowledgeDocument }) {
  return (
    <article className="rounded-xl border border-ink-200 bg-white p-5 space-y-4">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-400">
          Synthesis cards
        </h3>
        <DocStatusPill status={doc.status} />
      </div>
      <p className="text-[13px] text-ink-900 leading-relaxed">
        {doc.summary || <span className="text-ink-400 italic">(empty summary)</span>}
      </p>
      <div className="grid grid-cols-2 gap-3">
        <BulletBlock title="Themes" items={doc.themes} />
        <BulletBlock title="Decisions" items={doc.decisions} />
        <BulletBlock title="Blockers" items={doc.blockers} />
        <BulletBlock title="Open questions" items={doc.open_questions} />
      </div>
    </article>
  );
}

function BulletBlock({ title, items }: { title: string; items: BulletItem[] | null }) {
  const list = items ?? [];
  return (
    <div>
      <div className="text-[10px] font-semibold uppercase tracking-[0.1em] text-ink-400 mb-1.5">
        {title} {list.length > 0 && <span className="text-ink-300 font-normal tracking-normal normal-case">· {list.length}</span>}
      </div>
      {list.length === 0 ? (
        <div className="text-[12px] text-ink-400 italic">none</div>
      ) : (
        <ul className="text-[13px] text-ink-900 list-disc pl-4 space-y-0.5">
          {list.map((x, i) => (
            <li key={i}>
              <span>{bulletText(x)}</span>
              <BulletMeta item={x} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// The synthesizer returns string[] for these arrays per its tool schema,
// but the demo seed (and any older runs) uses object shapes like
// {decision, owner, made_at}, {blocker, severity, owner}, {summary}, {label}.
// Pull whichever string field is present, fall back to a JSON-stringified body
// so a malformed payload never crashes the page.
function bulletText(x: BulletItem): string {
  if (typeof x === "string") return x;
  if (!x || typeof x !== "object") return String(x ?? "");
  const o = x as Record<string, unknown>;
  for (const k of ["decision", "blocker", "question", "text", "summary", "label", "title"]) {
    const v = o[k];
    if (typeof v === "string" && v.trim()) return v;
  }
  try {
    return JSON.stringify(x);
  } catch {
    return String(x);
  }
}

// Tiny inline badges for known richer shapes. Doesn't render anything for
// pure string entries.
function BulletMeta({ item }: { item: BulletItem }) {
  if (typeof item !== "object" || item === null) return null;
  const o = item as Record<string, unknown>;
  const sev = typeof o.severity === "string" ? o.severity : null;
  const owner = typeof o.owner === "string" ? o.owner : null;
  if (!sev && !owner) return null;
  const sevTone =
    sev === "high"
      ? "bg-rose-100 text-rose-700"
      : sev === "medium"
        ? "bg-amber-100 text-amber-800"
        : "bg-ink-100 text-ink-600";
  return (
    <span className="ml-1.5 inline-flex items-center gap-1 align-middle">
      {sev && (
        <span className={`text-[10px] uppercase tracking-wider px-1.5 py-0 rounded ${sevTone}`}>
          {sev}
        </span>
      )}
      {owner && <span className="text-[10px] text-ink-400">· {owner}</span>}
    </span>
  );
}
