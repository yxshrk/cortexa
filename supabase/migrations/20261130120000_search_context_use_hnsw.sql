-- ============================================================================
-- search_context: make the HNSW indexes actually serve the query.
--
-- SUPERSEDED by 20261220090000_document_chunks.sql. This version still didn't
-- use the indexes: called as a function, Postgres plans it without knowing the
-- limit. Kept because migrations are history.
--
-- The v2 function scored every row in both tables, UNIONed them, then sorted
-- the union by a computed `score`. pgvector can only use an HNSW index for
--
--     ORDER BY embedding <=> $q LIMIT k
--
-- on a single table, so the old shape always fell back to an exact scan and
-- the `*_embedding_idx` indexes were dead weight.
--
-- New shape: each branch does its own index-friendly ORDER BY ... LIMIT, then
-- the (at most 2 * p_limit) survivors are merged and re-ranked. Result set and
-- return type are unchanged, so callers (POST /context/query) need no change.
--
-- Filtering caveat: HNSW + `WHERE project_id = ...` is a post-filter. The
-- index yields ef_search nearest rows across ALL projects and the filter runs
-- after, so a small project can come back short or empty. pgvector 0.8 fixes
-- this with iterative scans (keep walking the graph until enough rows pass
-- the filter). So:
--   * pgvector >= 0.8: install the index-shaped function with
--     hnsw.iterative_scan = relaxed_order (fine: the outer query re-sorts).
--   * older pgvector: keep the exact-scan function (correct, just slower) and
--     raise a NOTICE. Upgrade the extension and re-run this file.
--
-- Verify with:
--   explain analyze select * from search_context('<project uuid>', '<vector>', 6);
-- and look for "Index Scan using meeting_notes_embedding_idx" /
-- "project_context_embedding_idx". (On a near-empty table the planner may
-- still prefer a seq scan; that is the right call at that size.)
-- ============================================================================

do $migration$
declare
  ver int[];
begin
  select string_to_array(extversion, '.')::int[] into ver
    from pg_extension where extname = 'vector';

  if ver is null or ver < array[0, 8, 0] then
    raise notice 'pgvector % < 0.8: keeping the exact-scan search_context. '
                 'Upgrade the extension and re-run this migration to use HNSW.',
                 coalesce(array_to_string(ver, '.'), '(not installed)');
    return;
  end if;

  create or replace function search_context(
    p_project_id uuid,
    q_emb vector(1536),
    p_limit int default 6
  )
  returns table (
    source text,
    id uuid,
    title text,
    snippet text,
    ref_url text,
    ts timestamptz,
    score float
  )
  language sql stable
  set search_path = public, extensions
  as $fn$
    select u.*
    from (
      (
        select
          'meeting'::text as source,
          mn.id,
          null::text      as title,
          mn.text         as snippet,
          null::text      as ref_url,
          mn.ts,
          1 - (mn.embedding <=> q_emb) as score
        from meeting_notes mn
        where mn.project_id = p_project_id
          and mn.embedding is not null
        order by mn.embedding <=> q_emb
        limit p_limit
      )
      union all
      (
        select
          pc.source::text,
          pc.id,
          pc.title,
          pc.snippet,
          pc.ref_url,
          pc.ts,
          1 - (pc.embedding <=> q_emb) as score
        from project_context pc
        where pc.project_id = p_project_id
          and pc.embedding is not null
        order by pc.embedding <=> q_emb
        limit p_limit
      )
    ) u
    order by u.score desc
    limit p_limit;
  $fn$;

  -- Load pgvector's shared library in this session so `hnsw.*` is a known,
  -- user-settable parameter. Otherwise Postgres treats it as an unknown
  -- placeholder, which only a superuser may attach to a function (Supabase's
  -- `postgres` role is not a superuser).
  perform '[1]'::vector;
  alter function search_context(uuid, vector, int)
    set hnsw.iterative_scan = relaxed_order;
end
$migration$;

grant execute on function search_context(uuid, vector, int) to anon, authenticated;
