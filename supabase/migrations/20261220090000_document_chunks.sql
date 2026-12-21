-- ============================================================================
-- Search documents by passage, with vectors and keywords, using the indexes.
--
-- Before this, each document had one embedding, and the HNSW indexes were never
-- used: search_context was a `language sql` function with `limit p_limit`, and
-- Postgres planned it without knowing the limit, so it chose an exact scan.
-- supabase/tests/test_search.py now fails if that happens again.
--
--   document_chunks   a document's passages, one embedding each
--   search_project    the best notes and documents for a query
--   save_document     write a document and its passages in one transaction
-- ============================================================================

do $$ begin
  if (select string_to_array(extversion, '.')::int[] from pg_extension where extname = 'vector')
     < array[0, 8, 0] then
    raise exception 'pgvector 0.8 or newer is needed: run "alter extension vector update" first';
  end if;
end $$;

create table if not exists document_chunks (
  id          uuid primary key default gen_random_uuid(),
  project_id  uuid not null references projects(id) on delete cascade,
  document_id uuid not null references project_context(id) on delete cascade,
  position    int  not null,
  title       text not null default '',  -- the document's, so it is searchable with every passage
  text        text not null,
  embedding   vector(1536),
  unique (document_id, position)
);

-- For the Connectors tab: how many passages a document was split into.
alter table project_context add column if not exists chunk_count int not null default 0;

-- Keep documents that are already here searchable by their one old embedding.
-- Clearing content_hash makes the next sync split them properly.
do $$ begin
  if exists (select 1 from information_schema.columns
              where table_schema = 'public' and table_name = 'project_context'
                and column_name = 'embedding') then
    insert into document_chunks (project_id, document_id, position, title, text, embedding)
      select project_id, id, 0, coalesce(title, ''), coalesce(snippet, title, ''), embedding
        from project_context
       where embedding is not null and project_id is not null
      on conflict do nothing;
    update project_context set chunk_count = 1, content_hash = null where embedding is not null;
    alter table project_context drop column embedding;  -- and its index
  end if;
end $$;

-- Two documents may have the same text; external_id alone says which is which.
drop index if exists project_context_hash_uniq;

create index if not exists document_chunks_project_idx   on document_chunks (project_id);
create index if not exists document_chunks_embedding_idx on document_chunks
  using hnsw (embedding vector_cosine_ops);
create index if not exists document_chunks_words_idx on document_chunks
  using gin (to_tsvector('english', title || ' ' || text));
create index if not exists meeting_notes_words_idx on meeting_notes
  using gin (to_tsvector('english', text));

alter table document_chunks enable row level security;
revoke all on document_chunks from anon, authenticated;
grant all on document_chunks to service_role;

-- Two rankings, by meaning and by shared words, merged with reciprocal rank
-- fusion: an item scores 1/(60 + its place) in each list it appears in. Only
-- places count, so there are no weights to balance two different scales.
--
-- Without an embedding (q_emb null) it is a keyword search.
create or replace function search_project(
  p_project_id uuid, q_emb vector(1536), q_text text, p_limit int
) returns table (
  source text, id uuid, external_id text, title text, snippet text, ref_url text,
  ts timestamptz, note_type text, score float, rank_score float
)
language plpgsql stable
set search_path = public, extensions
-- Plan with the real limit and project. A generic plan doesn't know the limit
-- is small and ignores the vector index. Small projects still get an exact
-- scan, because then the planner can see that it is cheaper.
set plan_cache_mode = force_custom_plan
as $$
declare
  n int := p_limit * 4;  -- several passages may belong to the same document
  -- Any of the words may match. The lexemes are quoted, so this can't fail on
  -- punctuation in the query.
  words tsquery := (
    select string_agg('''' || replace(replace(w.lexeme, '\', '\\'), '''', '''''') || '''', ' | ')::tsquery
      from unnest(to_tsvector('english', coalesce(q_text, ''))) w
  );
begin
  return query
  with by_meaning as (
    (select mn.id as item, mn.id as passage, mn.embedding <=> q_emb as distance
       from meeting_notes mn
      where mn.project_id = p_project_id and mn.embedding is not null and q_emb is not null
      order by mn.embedding <=> q_emb limit n)
    union all
    (select c.document_id, c.id, c.embedding <=> q_emb
       from document_chunks c
      where c.project_id = p_project_id and c.embedding is not null and q_emb is not null
      order by c.embedding <=> q_emb limit n)
  ),
  by_words as (
    (select mn.id as item, mn.id as passage,
            ts_rank(to_tsvector('english', mn.text), words, 1) as strength
       from meeting_notes mn
      where mn.project_id = p_project_id and to_tsvector('english', mn.text) @@ words
      order by 3 desc limit n)
    union all
    (select c.document_id, c.id,
            ts_rank(to_tsvector('english', c.title || ' ' || c.text), words, 1)
       from document_chunks c
      where c.project_id = p_project_id
        and to_tsvector('english', c.title || ' ' || c.text) @@ words
      order by 3 desc limit n)
  ),
  -- The best passage of each note or document, and its place in each list.
  meaning as (
    select b.item, b.passage, row_number() over (order by b.distance, b.item) as place
      from (select distinct on (m.item) m.* from by_meaning m order by m.item, m.distance) b
  ),
  wording as (
    select b.item, b.passage, row_number() over (order by b.strength desc, b.item) as place
      from (select distinct on (w.item) w.* from by_words w order by w.item, w.strength desc) b
  ),
  fused as (
    select coalesce(m.item, w.item) as item,
           case when w.place < coalesce(m.place, w.place + 1) then w.passage else m.passage end as passage,
           (coalesce(1.0 / (60 + m.place), 0) + coalesce(1.0 / (60 + w.place), 0))::float as points
      from meaning m full join wording w on w.item = m.item
     order by 3 desc, 1
     limit p_limit
  )
  select case when mn.id is null then pc.source::text else 'meeting' end,
         f.item, pc.external_id, pc.title, coalesce(mn.text, c.text), pc.ref_url,
         coalesce(mn.ts, pc.ts), mn.type::text,
         1 - (coalesce(mn.embedding, c.embedding) <=> q_emb), f.points
    from fused f
    left join meeting_notes mn   on mn.id = f.item
    left join document_chunks c  on c.id = f.passage
    left join project_context pc on pc.id = c.document_id
   order by f.points desc, f.item;
end;
$$;

-- The filter on project_id runs after the index. Iterative scans keep reading
-- the index until enough rows pass it. Naming a vector first loads pgvector,
-- which a role that isn't a superuser needs before it may set this.
do $$ begin
  perform '[1]'::vector;
  alter function search_project(uuid, vector, text, int) set hnsw.iterative_scan = relaxed_order;
end $$;

-- Insert or update a document (matched on project, source and external_id) and
-- replace its passages. Returns true if the document is new.
create or replace function save_document(p_document jsonb, p_chunks jsonb)
returns boolean
language plpgsql
set search_path = public, extensions
as $$
declare
  d project_context := jsonb_populate_record(null::project_context, p_document);
  doc_id uuid;
  is_new boolean;
begin
  insert into project_context as old (
    project_id, source, external_id, title, snippet, full_text, content_hash, author, ref_url,
    source_created_at, source_updated_at, ts, chunk_count
  ) values (
    d.project_id, d.source, d.external_id, d.title, d.snippet, d.full_text, d.content_hash, d.author,
    d.ref_url, d.source_created_at, d.source_updated_at, coalesce(d.ts, now()), jsonb_array_length(p_chunks)
  )
  on conflict (project_id, source, external_id) where external_id is not null do update
     set title = excluded.title, snippet = excluded.snippet, full_text = excluded.full_text,
         content_hash = excluded.content_hash, author = excluded.author, ref_url = excluded.ref_url,
         source_created_at = excluded.source_created_at, source_updated_at = excluded.source_updated_at,
         ts = coalesce(d.ts, old.ts),  -- an undated document keeps the day we first saw it
         chunk_count = excluded.chunk_count, ingested_at = now()
  -- xmax is 0 only on a row this statement inserted, not on one it updated.
  returning id, xmax = 0 into doc_id, is_new;

  delete from document_chunks where document_id = doc_id;
  insert into document_chunks (project_id, document_id, position, title, text, embedding)
    select d.project_id, doc_id, c.n, coalesce(d.title, ''), c.value->>'text', (c.value->>'embedding')::vector
      from jsonb_array_elements(p_chunks) with ordinality c(value, n);
  return is_new;
end;
$$;

drop function if exists search_context(uuid, vector, int);

revoke execute on function search_project(uuid, vector, text, int) from public, anon, authenticated;
revoke execute on function save_document(jsonb, jsonb)             from public, anon, authenticated;
grant execute on function search_project(uuid, vector, text, int) to service_role;
grant execute on function save_document(jsonb, jsonb)             to service_role;
