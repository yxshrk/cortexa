-- ============================================================================
-- project_context.ts: use the document's own modified date, not ingest time.
--
-- `ts` defaulted to now() on first insert and ingest never set it, so for
-- documents "last 7 days" (the weekly plan window) and the recency signal in
-- /context/query really meant "first ingested in the last 7 days". A two-year
-- old Drive doc counted as this week's news on a project's first sync.
--
-- The ingest job now writes ts = coalesce(source_updated_at,
-- source_created_at, now()). This backfills rows written before that change.
-- `ingested_at` still records when we first saw the row.
-- ============================================================================

update project_context
   set ts = coalesce(source_updated_at, source_created_at, ts)
 where source_updated_at is not null
    or source_created_at is not null;

-- The weekly load filters on (project_id, ts) across all sources; the existing
-- (project_id, source, ts desc) index can't serve that ordering.
create index if not exists project_context_project_recent_idx
  on project_context (project_id, ts desc);
