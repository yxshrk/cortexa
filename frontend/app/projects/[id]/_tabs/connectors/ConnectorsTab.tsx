"use client";

import { useState } from "react";
import { LoadError, Notice } from "@/components/Notice";
import { apiJson } from "@/lib/api";
import { CONNECTORS, type ConnectorId } from "@/lib/connectors";
import { errorMessage } from "@/lib/http";
import { useProjectRows, type RowsQuery } from "@/lib/useProjectRows";
import { ConnectorActions } from "./ConnectorActions";
import { ConnectorList } from "./ConnectorList";
import { DocumentDetail } from "./DocumentDetail";
import { DocumentList } from "./DocumentList";
import { SyncBanner } from "./SyncBanner";
import type { ConnectionStatus, ProjectDocument } from "./types";
import { useConnections } from "./useConnections";
import { useSync } from "./useSync";

const DOCUMENTS: RowsQuery = { table: "project_context", orderBy: "ts" };

/** Connect apps, sync their documents and look through what was copied. */
export default function ConnectorsTab({ projectId }: { projectId: string }) {
  const { rows: documents, setRows: setDocuments, loading, error } =
    useProjectRows<ProjectDocument>(DOCUMENTS, projectId);
  const [source, setSource] = useState<ConnectorId>("slack");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  const sync = useSync(projectId);
  const connections = useConnections(projectId, {
    lastSync: sync.lastFinished,
    onConnected: sync.start,
    onError: setProblem,
  });

  const connector = CONNECTORS.find((c) => c.id === source)!;
  const statuses = connections.statuses ?? guessStatuses(documents);
  const shown = documents.filter((d) => d.source === source);
  const selected = shown.find((d) => d.id === selectedId) ?? shown[0];

  async function deleteDocument(doc: ProjectDocument) {
    const name = doc.title ?? "(untitled)";
    if (!window.confirm(`Delete "${name}"? Syncing again will bring it back from ${connector.label}.`)) return;
    setDocuments((prev) => prev.filter((d) => d.id !== doc.id));
    try {
      await apiJson(`/ingest/document/${doc.id}`, { method: "DELETE" });
    } catch (e) {
      setDocuments((prev) => (prev.some((d) => d.id === doc.id) ? prev : [doc, ...prev]));
      setProblem(`Couldn't delete "${name}": ${errorMessage(e)}`);
    }
  }

  return (
    <div className="space-y-3">
      <SyncBanner state={sync.state} onDismiss={sync.dismiss} />
      {problem && (
        <Notice tone="error" onDismiss={() => setProblem(null)}>
          {problem}
        </Notice>
      )}
      <LoadError errors={[error, sync.error]} />
      <div className="grid grid-cols-12 gap-4 min-h-[calc(100vh-320px)]">
        <ConnectorList statuses={statuses} selected={source} onSelect={setSource} onSync={sync.start}>
          <ConnectorActions
            connector={connector}
            connected={statuses[source] === "connected"}
            syncing={sync.state.kind === "running"}
            disconnecting={connections.disconnecting === source}
            onConnect={() => connections.connect(source)}
            onSync={sync.start}
            onDisconnect={() => connections.disconnect(source, connector.label)}
          />
        </ConnectorList>
        <DocumentList
          documents={shown}
          connector={connector}
          loading={loading}
          selectedId={selected?.id}
          onSelect={setSelectedId}
          onDelete={deleteDocument}
          onSync={sync.start}
        />
        <DocumentDetail doc={selected} />
      </div>
    </div>
  );
}

/** When the backend can't say what's connected: a source with documents is. */
function guessStatuses(documents: ProjectDocument[]): Partial<Record<ConnectorId, ConnectionStatus>> {
  const connected = documents.map((d) => [d.source, "connected"] as const);
  return { ...Object.fromEntries(connected), github: "beta" };
}
