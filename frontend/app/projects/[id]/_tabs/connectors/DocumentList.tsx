import type { Connector } from "@/lib/connectors";
import type { ProjectDocument } from "./types";

export function DocumentList({
  documents,
  connector,
  loading,
  selectedId,
  onSelect,
  onDelete,
  onSync,
}: {
  documents: ProjectDocument[];
  connector: Connector;
  loading: boolean;
  selectedId: string | undefined;
  onSelect: (id: string) => void;
  onDelete: (doc: ProjectDocument) => void;
  onSync: () => void;
}) {
  return (
    <section className="col-span-5 rounded-xl border border-ink-200 bg-white p-3">
      <h2 className="text-[11px] font-semibold uppercase tracking-[0.1em] text-ink-400 mb-3 px-1">
        Documents <span className="text-ink-300 font-normal normal-case tracking-normal">({documents.length})</span>
      </h2>
      {loading && <div className="text-[13px] text-ink-400 px-1">Loading…</div>}
      {!loading && documents.length === 0 && <NoDocuments connector={connector} onSync={onSync} />}
      <ul className="space-y-1.5">
        {documents.map((d) => (
          <li key={d.id}>
            <DocumentRow
              doc={d}
              connector={connector}
              active={selectedId === d.id}
              onSelect={() => onSelect(d.id)}
              onDelete={() => onDelete(d)}
            />
          </li>
        ))}
      </ul>
    </section>
  );
}

function DocumentRow({
  doc,
  connector,
  active,
  onSelect,
  onDelete,
}: {
  doc: ProjectDocument;
  connector: Connector;
  active: boolean;
  onSelect: () => void;
  onDelete: () => void;
}) {
  return (
    <div
      className={
        "group relative rounded-lg border p-3 transition-colors duration-150 " +
        (active ? "border-ink-900 bg-ink-50" : "border-ink-200 hover:border-ink-300 hover:bg-ink-50/60")
      }
    >
      <button onClick={onSelect} className="w-full text-left pr-7">
        <div className="flex items-center gap-2 mb-1">
          <span className="text-[10px] uppercase tracking-[0.08em] px-1.5 py-0.5 rounded-md bg-ink-100 text-ink-500 font-semibold">
            {connector.emoji} {connector.label}
          </span>
          {doc.chunk_count > 0 && (
            <span title="Search can find this document" className="text-[11px] text-emerald-600 font-medium">
              ✓ searchable
            </span>
          )}
        </div>
        <div className="text-[13px] font-medium text-ink-900 truncate">
          {doc.title ?? doc.snippet?.slice(0, 60) ?? "(untitled)"}
        </div>
        <div className="text-[11px] text-ink-400 truncate mt-0.5">
          {doc.author ? `${doc.author} · ` : ""}
          {new Date(doc.source_updated_at ?? doc.ts).toLocaleString()}
        </div>
      </button>
      <button
        onClick={onDelete}
        title="Delete this document"
        className="absolute top-2 right-2 h-6 w-6 inline-flex items-center justify-center rounded-md text-ink-400 opacity-0 group-hover:opacity-100 focus-visible:opacity-100 hover:bg-rose-50 hover:text-rose-700 transition"
        aria-label="Delete document"
      >
        ×
      </button>
    </div>
  );
}

function NoDocuments({ connector, onSync }: { connector: Connector; onSync: () => void }) {
  return (
    <div className="rounded-xl border border-dashed border-ink-200 p-6 text-center text-ink-400">
      <div className="text-[13px]">No {connector.label} documents yet.</div>
      {!connector.unavailable && (
        <button
          onClick={onSync}
          className="mt-3 text-[13px] rounded-lg bg-ink-900 text-white px-3 py-1.5 hover:opacity-90 transition-opacity duration-150"
        >
          Sync now
        </button>
      )}
    </div>
  );
}
