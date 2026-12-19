/** One step in the flow bar. */
export function SourceChip({
  icon,
  label,
  emphasis,
}: {
  icon: string;
  label: string;
  emphasis?: boolean;
}) {
  return (
    <span
      className={
        "inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-medium " +
        (emphasis ? "bg-ink-900 text-white" : "bg-ink-100 text-ink-600")
      }
    >
      <span>{icon}</span>
      <span>{label}</span>
    </span>
  );
}
