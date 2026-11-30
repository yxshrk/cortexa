-- ============================================================================
-- Atomic append for generation_runs.progress.
--
-- The backend used to append progress events with a read-modify-write over
-- PostgREST (SELECT progress, then UPDATE progress = old || event). Two
-- concurrent writers could lose an event. This function does the append in a
-- single UPDATE, which takes the row lock, so appends serialize correctly.
--
-- The array is capped at p_max_events (oldest dropped) so a runaway emitter
-- can't grow the row without bound.
--
-- Called by backend/services/progress.py via sb.rpc(...). The backend falls
-- back to read-modify-write if this function hasn't been applied yet.
-- ============================================================================

create or replace function append_generation_run_event(
  p_run_id uuid,
  p_event jsonb,
  p_max_events int default 200
)
returns void
language plpgsql
set search_path = public
as $$
declare
  n int;
begin
  update generation_runs
     set progress = coalesce(progress, '[]'::jsonb) || jsonb_build_array(p_event)
   where id = p_run_id
  returning jsonb_array_length(progress) into n;

  if n is not null and n > p_max_events then
    update generation_runs
       set progress = (
         select coalesce(jsonb_agg(e order by i), '[]'::jsonb)
           from jsonb_array_elements(progress) with ordinality as t(e, i)
          where i > n - p_max_events
       )
     where id = p_run_id;
  end if;
end;
$$;

-- Writes are backend-only (service role). Supabase grants EXECUTE on new
-- public functions to anon/authenticated by default; take that back.
revoke execute on function append_generation_run_event(uuid, jsonb, int)
  from public, anon, authenticated;
