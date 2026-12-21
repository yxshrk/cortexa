-- ============================================================================
-- Save a finished plan in one transaction.
--
-- The backend used to write a plan piece by piece while drafting it, after
-- deleting the old one, so a run that timed out half way lost both. Now it
-- drafts everything first and calls this once: either the whole new plan
-- replaces the old one, or nothing changes.
-- ============================================================================

-- p_items: [{category, title, description, next_step, confidence, code_refs,
--            sources: [{meeting_note_id | project_context_id}],
--            actions: [{action_type, payload}]}]
-- Returns the knowledge document's id, or null if the run was stopped meanwhile.
create or replace function save_plan(p_run_id uuid, p_week_end date, p_document jsonb, p_items jsonb)
returns uuid
language plpgsql
set search_path = public
as $$
declare
  run generation_runs;
  d knowledge_documents := jsonb_populate_record(null::knowledge_documents, p_document);
  doc_id uuid;
  item jsonb;
  item_id uuid;
begin
  select * into run from generation_runs where id = p_run_id and status = 'running' for update;
  if not found then
    return null;
  end if;

  insert into knowledge_documents as k (
    project_id, week_start, week_end, status, summary, themes, decisions, blockers, open_questions,
    source_meeting_note_ids, source_project_context_ids
  ) values (
    run.project_id, run.week_start, p_week_end, 'ready', d.summary, d.themes, d.decisions, d.blockers,
    d.open_questions, d.source_meeting_note_ids, d.source_project_context_ids
  )
  on conflict (project_id, week_start) do update
     set week_end = excluded.week_end, status = 'ready', summary = excluded.summary,
         themes = excluded.themes, decisions = excluded.decisions, blockers = excluded.blockers,
         open_questions = excluded.open_questions, generated_at = now(),
         source_meeting_note_ids = excluded.source_meeting_note_ids,
         source_project_context_ids = excluded.source_project_context_ids
  returning k.id into doc_id;

  -- Clear the last plan, except items whose action is running or done: they
  -- have a pull request, or are about to. Someone pressing the button at this
  -- moment either claims the action, which keeps it, or finds it gone.
  delete from generated_actions a using plan_items i
   where i.id = a.plan_item_id and i.knowledge_document_id = doc_id and a.status in ('draft', 'failed');
  delete from plan_items i
   where i.knowledge_document_id = doc_id
     and not exists (select 1 from generated_actions a where a.plan_item_id = i.id);

  -- clock_timestamp(), not now(): now() is the same for the whole transaction,
  -- and the items' times keep them in the order the model wrote them.
  for item in select value from jsonb_array_elements(p_items) loop
    insert into plan_items (knowledge_document_id, project_id, generation_run_id, category, title,
                            description, next_step, confidence, code_refs, generated_at)
      values (doc_id, run.project_id, run.id, (item->>'category')::plan_item_category, item->>'title',
              item->>'description', item->>'next_step', (item->>'confidence')::numeric,
              coalesce(item->'code_refs', '[]'), clock_timestamp())
      returning id into item_id;

    -- The joins drop sources that were deleted while the plan was being written.
    insert into plan_item_sources (project_id, plan_item_id, meeting_note_id, project_context_id)
      select run.project_id, item_id, n.id, c.id
        from jsonb_array_elements(item->'sources') s
        left join meeting_notes n   on n.id = (s->>'meeting_note_id')::uuid
        left join project_context c on c.id = (s->>'project_context_id')::uuid
       where num_nonnulls(n.id, c.id) = 1
      on conflict do nothing;

    insert into generated_actions (plan_item_id, project_id, generation_run_id, action_type, payload, created_at)
      select item_id, run.project_id, run.id, (a->>'action_type')::action_type, a->'payload', clock_timestamp()
        from jsonb_array_elements(item->'actions') a;
  end loop;

  update generation_runs set status = 'ready', finished_at = now() where id = run.id;
  return doc_id;
end;
$$;
revoke execute on function save_plan(uuid, date, jsonb, jsonb) from public, anon, authenticated;
grant execute on function save_plan(uuid, date, jsonb, jsonb) to service_role;
