import { SourceChip } from "./SourceChip";

/** How the tabs feed each other, with the current one highlighted. */
export function FlowBar({ current }: { current: "doc" | "actions" }) {
  return (
    <div className="rounded-xl border border-ink-200 bg-white p-4 flex items-center gap-3 text-sm">
      <SourceChip icon="🔌" label="Connectors" />
      <span className="text-ink-400">+</span>
      <SourceChip icon="🎙️" label="Meeting Notes" />
      <span className="text-ink-400">+</span>
      <SourceChip icon="🐙" label="Codebase refs" />
      <span className="text-ink-400 mx-1">→</span>
      <SourceChip icon="🧠" label="Knowledge Doc" emphasis={current === "doc"} />
      <span className="text-ink-400 mx-1">→</span>
      <SourceChip icon="⚡" label="Actions" emphasis={current === "actions"} />
    </div>
  );
}
