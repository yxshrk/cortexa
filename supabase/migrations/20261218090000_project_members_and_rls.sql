-- ============================================================================
-- Real logins: project membership + row level security keyed on it.
--
-- Replaces the demo posture (anon could read every table and write notes) with:
--   * Supabase Auth users (auth.users) belong to projects via project_members;
--   * a signed-in user can read, and add meeting notes to, their projects only;
--   * anon can do nothing.
-- The backend keeps using the service role, which bypasses RLS, and does its
-- own membership check per request (backend/services/access.py).
--
-- Existing projects have no members after this runs, so nobody can see them
-- until someone is added (see supabase/README.md, "Claiming existing projects").
-- ============================================================================

do $$ begin
  create type project_role as enum ('owner', 'member');
exception when duplicate_object then null; end $$;

create table if not exists project_members (
  project_id uuid not null references projects(id) on delete cascade,
  user_id    uuid not null references auth.users(id) on delete cascade,
  role       project_role not null default 'member',
  created_at timestamptz not null default now(),
  primary key (project_id, user_id)
);
create index if not exists project_members_user_idx on project_members (user_id);

alter table project_members enable row level security;
revoke all on project_members from anon, authenticated;
grant select on project_members to authenticated;
grant all on project_members to service_role;
drop policy if exists member_read_own on project_members;
create policy member_read_own on project_members
  for select to authenticated using (user_id = (select auth.uid()));

-- SECURITY DEFINER so policies on other tables can consult project_members
-- without depending on that table's own policies. It only ever answers a
-- question about the calling user.
create or replace function is_project_member(p_project_id uuid)
returns boolean
language sql stable security definer
set search_path = ''
as $$
  select exists (
    select 1 from public.project_members m
    where m.project_id = p_project_id and m.user_id = (select auth.uid())
  );
$$;
revoke execute on function is_project_member(uuid) from public, anon;
grant execute on function is_project_member(uuid) to authenticated;

-- Create a project and its first owner in one transaction, so a failure can't
-- leave a project nobody can see. Backend only.
create or replace function create_project(p_name text, p_user_id uuid)
returns setof projects
language plpgsql
set search_path = ''
as $$
declare
  created public.projects;
begin
  insert into public.projects (name) values (p_name) returning * into created;
  insert into public.project_members (project_id, user_id, role)
    values (created.id, p_user_id, 'owner');
  return next created;
end;
$$;
revoke execute on function create_project(text, uuid) from public, anon, authenticated;
grant execute on function create_project(text, uuid) to service_role;

-- ── anon loses everything ───────────────────────────────────────────────────
drop policy if exists anon_read_mn   on meeting_notes;
drop policy if exists anon_read_tc   on meeting_transcript_chunks;
drop policy if exists anon_read_pc   on project_context;
drop policy if exists anon_read_kd   on knowledge_documents;
drop policy if exists anon_read_pi   on plan_items;
drop policy if exists anon_read_ga   on generated_actions;
drop policy if exists anon_read_gr   on generation_runs;
drop policy if exists anon_read_p    on projects;
drop policy if exists anon_read_m    on meetings;
drop policy if exists anon_insert_mn on meeting_notes;
drop policy if exists anon_insert_tc on meeting_transcript_chunks;

revoke all on meeting_notes, meeting_transcript_chunks, project_context,
              knowledge_documents, plan_items, generated_actions,
              generation_runs, projects, meetings from anon;

-- Only the backend searches. Postgres grants EXECUTE to PUBLIC by default, so
-- revoking from the named roles alone would not be enough.
revoke execute on function search_context(uuid, vector, int) from public, anon, authenticated;
grant execute on function search_context(uuid, vector, int) to service_role;

-- ── members read their projects ─────────────────────────────────────────────
drop policy if exists member_read on projects;
create policy member_read on projects
  for select to authenticated using (is_project_member(id));

do $$
declare t text;
begin
  foreach t in array array['meetings', 'meeting_notes', 'project_context',
                           'knowledge_documents', 'plan_items',
                           'generated_actions', 'generation_runs'] loop
    execute format('drop policy if exists member_read on %I', t);
    execute format('create policy member_read on %I for select to authenticated '
                   'using (is_project_member(project_id))', t);
  end loop;
end $$;

-- Transcript chunks reach their project through the meeting.
drop policy if exists member_read on meeting_transcript_chunks;
create policy member_read on meeting_transcript_chunks
  for select to authenticated using (
    exists (select 1 from meetings m
            where m.id = meeting_id and is_project_member(m.project_id))
  );

-- ── the voice client writes notes and transcript from the browser ───────────
-- The meeting must belong to the same project, so a member of one project
-- can't attach notes to another project's meeting.
drop policy if exists member_insert on meeting_notes;
create policy member_insert on meeting_notes
  for insert to authenticated with check (
    is_project_member(project_id)
    and exists (select 1 from meetings m
                where m.id = meeting_id and m.project_id = meeting_notes.project_id)
  );

drop policy if exists member_insert on meeting_transcript_chunks;
create policy member_insert on meeting_transcript_chunks
  for insert to authenticated with check (
    exists (select 1 from meetings m
            where m.id = meeting_id and is_project_member(m.project_id))
  );
