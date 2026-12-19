import type { KnowledgeDocument } from "./types";

export function DocStatusPill({ status }: { status: KnowledgeDocument["status"] }) {
  const cfg = {
    generating: { label: "generating", cls: "bg-ink-100 text-ink-600" },
    ready: { label: "ready", cls: "bg-emerald-100 text-emerald-700" },
    error: { label: "error", cls: "bg-rose-100 text-rose-700" },
  }[status];
  return (
    <span
      className={`text-[10px] uppercase tracking-wider px-2 py-0.5 rounded-full font-semibold ${cfg.cls}`}
    >
      {cfg.label}
    </span>
  );
}

export function DocStatusDot({
  status,
  dark,
}: {
  status: KnowledgeDocument["status"];
  dark?: boolean;
}) {
  const cls = {
    generating: dark ? "bg-white/40" : "bg-ink-400",
    ready: "bg-emerald-500",
    error: "bg-rose-500",
  }[status];
  return <span className={`inline-block h-1.5 w-1.5 rounded-full ${cls}`} />;
}
