import type { ReactNode } from "react";
import { isWebLink } from "@/lib/links";
import type { ProjectDocument } from "./types";

export function DocumentDetail({ doc }: { doc: ProjectDocument | undefined }) {
  return (
    <aside className="col-span-4 rounded-xl border border-ink-200 bg-white p-3">
      <h2 className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-400 mb-3 px-1">
        Detail
      </h2>
      {!doc ? (
        <div className="text-[13px] text-ink-400 px-1 py-2">Select a document.</div>
      ) : (
        <div className="space-y-3">
          <Field label="Title">
            <div className="text-[13px] font-medium text-ink-900">{doc.title ?? "(untitled)"}</div>
          </Field>
          {isWebLink(doc.ref_url) && (
            <Field label="Source URL">
              <a
                href={doc.ref_url}
                target="_blank"
                rel="noreferrer"
                className="text-[13px] text-blue-600 hover:underline break-all transition-colors duration-150"
              >
                {doc.ref_url}
              </a>
            </Field>
          )}
          <Field label="Snippet">
            <p className="text-[13px] text-ink-600 leading-relaxed">{doc.snippet}</p>
          </Field>
          <Field label="Full text">
            <pre className="text-[11px] whitespace-pre-wrap bg-ink-50 border border-ink-200 rounded-lg p-2.5 max-h-72 overflow-auto text-ink-600 leading-relaxed">
              {doc.full_text ?? "(not stored)"}
            </pre>
          </Field>
          <div className="grid grid-cols-2 gap-2">
            <Fact label="external_id" value={doc.external_id} />
            <Fact label="passages" value={String(doc.chunk_count)} />
            <Fact label="source_created_at" value={doc.source_created_at} />
            <Fact label="source_updated_at" value={doc.source_updated_at} />
          </div>
        </div>
      )}
    </aside>
  );
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <div className="text-[11px] font-medium uppercase tracking-[0.08em] text-ink-400 mb-0.5">{label}</div>
      {children}
    </div>
  );
}

function Fact({ label, value }: { label: string; value: string | null }) {
  return (
    <div>
      <div className="text-[10px] font-medium uppercase tracking-[0.08em] text-ink-400 mb-0.5">{label}</div>
      <code className="text-[11px] text-ink-600">{value ?? "—"}</code>
    </div>
  );
}
