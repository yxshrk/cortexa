import type { ReactNode } from "react";

const TONE = {
  error: "border-rose-200 bg-rose-50",
  warning: "border-amber-200 bg-amber-50",
};
const TEXT = { error: "text-rose-800", warning: "text-amber-900" };

/** A message about something that went wrong. */
export function Notice({
  tone,
  children,
  onDismiss,
}: {
  tone: keyof typeof TONE;
  children: ReactNode;
  onDismiss?: () => void;
}) {
  return (
    <div
      role={tone === "error" ? "alert" : undefined}
      className={`rounded-md border ${TONE[tone]} px-3 py-2 text-xs ${TEXT[tone]} flex items-start justify-between gap-3`}
    >
      <div className="min-w-0 break-words">{children}</div>
      {onDismiss && (
        <button onClick={onDismiss} className="hover:opacity-70 shrink-0" aria-label="Dismiss">
          ×
        </button>
      )}
    </div>
  );
}

/** Shown when a tab's rows couldn't be loaded, so a failure doesn't look like "nothing here yet". */
export function LoadError({ errors }: { errors: (string | null)[] }) {
  const problems = [...new Set(errors.filter(Boolean))];
  if (problems.length === 0) return null;
  return <Notice tone="error">Couldn&apos;t load everything on this tab: {problems.join("; ")}</Notice>;
}
