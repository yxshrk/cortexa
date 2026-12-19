-- ============================================================================
-- Which conversations led to a plan item.
--
-- With generated_actions.plan_item_id and external_url this completes the
-- chain: meeting note or document -> plan item -> action -> pull request.
-- Each row is one edge, from a plan item to either a note or a document.
-- ============================================================================

create table if not exists plan_item_sources (
  id                 uuid primary key default gen_random_uuid(),
  project_id         uuid not null references projects(id) on delete cascade,
  plan_item_id       uuid not null references plan_items(id) on delete cascade,
  meeting_note_id    uuid references meeting_notes(id) on delete cascade,
  project_context_id uuid references project_context(id) on delete cascade,
  check (num_nonnulls(meeting_note_id, project_context_id) = 1),
  unique (plan_item_id, meeting_note_id),
  unique (plan_item_id, project_context_id)
);
create index if not exists plan_item_sources_project_idx on plan_item_sources (project_id);
create index if not exists plan_item_sources_note_idx    on plan_item_sources (meeting_note_id);
create index if not exists plan_item_sources_context_idx on plan_item_sources (project_context_id);

alter table plan_item_sources enable row level security;
revoke all on plan_item_sources from anon, authenticated;
grant select on plan_item_sources to authenticated;
grant all on plan_item_sources to service_role;
drop policy if exists member_read on plan_item_sources;
create policy member_read on plan_item_sources
  for select to authenticated using (is_project_member(project_id));
