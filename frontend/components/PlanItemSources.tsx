"use client";

import { useState } from "react";
import { supabase } from "@/lib/supabase";

type Source = {
  id: string;
  note: { type: string; text: string; ts: string } | null;
  document: { source: string; title: string | null; ref_url: string | null; ts: string } | null;
};

const SELECT =
  "id, note:meeting_notes(type,text,ts), document:project_context(source,title,ref_url,ts)";

/** The meeting notes and documents a plan item came from, loaded when opened. */
export function PlanItemSources({ planItemId }: { planItemId: string }) {
  const [sources, setSources] = useState<Source[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function load() {
    if (sources) return;
    setError(null);
    const { data, error } = await supabase
      .from("plan_item_sources")
      .select(SELECT)
      .eq("plan_item_id", planItemId)
      .returns<Source[]>();
    if (error) setError(error.message);
    else setSources(data);
  }

  return (
    <details
      className="text-[12px] text-ink-600"
      onToggle={(e) => {
        if (e.currentTarget.open) void load();
      }}
    >
      <summary className="cursor-pointer hover:text-ink-900">Where this came from</summary>
      {error && <p className="mt-1 text-rose-700">Couldn&apos;t load this: {error}</p>}
      {sources?.length === 0 && <p className="mt-1">No specific note or document was recorded.</p>}
      <ul className="mt-1 space-y-1 pl-3">
        {sources?.map((s) => (
          <li key={s.id} className="break-words">
            {s.note && (
              <>
                <Kind>{s.note.type.replace("_", " ")}</Kind> {s.note.text} <When ts={s.note.ts} />
              </>
            )}
            {s.document && (
              <>
                <Kind>{s.document.source}</Kind>{" "}
                {isWebLink(s.document.ref_url) ? (
                  <a href={s.document.ref_url} target="_blank" rel="noreferrer" className="underline">
                    {s.document.title ?? "Open"}
                  </a>
                ) : (
                  (s.document.title ?? "Untitled")
                )}{" "}
                <When ts={s.document.ts} />
              </>
            )}
          </li>
        ))}
      </ul>
    </details>
  );
}

function Kind({ children }: { children: React.ReactNode }) {
  return <span className="rounded bg-ink-100 px-1.5 py-0.5 text-[11px] text-ink-600">{children}</span>;
}

function When({ ts }: { ts: string }) {
  return <time dateTime={ts}>({new Date(ts).toLocaleDateString()})</time>;
}

// The link comes from a connected app, so don't trust its scheme.
function isWebLink(url: string | null): url is string {
  return !!url && /^https?:\/\//i.test(url);
}
