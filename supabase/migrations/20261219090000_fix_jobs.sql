-- ============================================================================
-- A queue for code fixes, worked by backend/worker.py.
--
-- One row per fix. A worker leases the row, renews the lease while it works,
-- and either finishes it or puts it back with a time to look again. If the
-- worker dies, the lease runs out and another worker picks the row up.
--
--   stage 'write'  Claude writes the fix and a draft PR is opened
--   stage 'ci'     wait for the PR's checks; on failure Claude tries again
--
-- Every state change goes through the functions below, so the job and the
-- action the user sees always change together.
-- ============================================================================

create table if not exists fix_jobs (
  id          uuid primary key default gen_random_uuid(),
  -- Kept when a draft is deleted: cost_usd still counts towards the daily limit.
  action_id   uuid references generated_actions(id) on delete set null,
  user_id     uuid not null references auth.users(id) on delete cascade,
  status      text not null default 'queued' check (status in ('queued', 'running', 'done', 'failed')),
  stage       text not null default 'write' check (stage in ('write', 'ci')),
  run_at      timestamptz not null default now(),
  lease       uuid,
  lease_until timestamptz,
  crashes     int not null default 0,
  cost_usd    numeric(10, 4) not null default 0,
  -- The pull request, once there is one.
  branch      text,
  pr_number   int,
  base_sha    text,
  head_sha    text,
  pushed_at   timestamptz,
  repairs     int not null default 0,
  created_at  timestamptz not null default now(),
  finished_at timestamptz
);
create unique index if not exists fix_jobs_one_active_per_action
  on fix_jobs (action_id) where status in ('queued', 'running');
create index if not exists fix_jobs_due_idx
  on fix_jobs (run_at) where status in ('queued', 'running');
create index if not exists fix_jobs_user_idx on fix_jobs (user_id, created_at);

alter table fix_jobs enable row level security;
revoke all on fix_jobs from anon, authenticated;
grant all on fix_jobs to service_role;

-- What the PR's checks say, and which files it touches, for the action card.
alter table generated_actions
  add column if not exists ci_status     text,
  add column if not exists ci_summary    text,
  add column if not exists changed_files jsonb;
do $$ begin
  alter table generated_actions add constraint generated_actions_ci_status_check
    check (ci_status in ('pending', 'passing', 'failing', 'none', 'unknown'));
exception when duplicate_object then null; end $$;

create index if not exists generated_actions_executing_fix_idx
  on generated_actions (id) where action_type = 'github_pr' and status = 'executing';

-- Claim the action and queue its fix in one transaction. Returns 'queued', or
-- why not: 'not_claimable', 'too_many', 'over_budget'.
--
-- A fix that hasn't finished counts at its maximum cost, so a user can't go
-- over the daily limit by starting several at once.
create or replace function enqueue_fix(
  p_action_id uuid, p_user_id uuid, p_max_writing int, p_max_fix_usd numeric, p_max_daily_usd numeric
) returns text
language plpgsql
set search_path = ''
as $$
declare
  writing int;
  committed numeric;
begin
  -- Two clicks by the same user are counted one after the other.
  perform pg_advisory_xact_lock(hashtextextended('enqueue_fix:' || p_user_id::text, 0));

  select count(*) filter (where j.status in ('queued', 'running') and j.stage = 'write'
                            and j.action_id is not null),
         coalesce(sum(case when j.status in ('queued', 'running') and j.action_id is not null
                           then greatest(j.cost_usd, p_max_fix_usd) else j.cost_usd end), 0)
    into writing, committed
    from public.fix_jobs j
   where j.user_id = p_user_id and j.created_at > now() - interval '24 hours';

  if writing >= p_max_writing then
    return 'too_many';
  elsif committed + p_max_fix_usd > p_max_daily_usd then
    return 'over_budget';
  end if;

  update public.generated_actions a
     set status = 'executing', claimed_at = now(), executed_by = p_user_id,
         error = null, progress = 'Waiting for a worker',
         ci_status = null, ci_summary = null, changed_files = null
   where a.id = p_action_id and a.action_type = 'github_pr'
     and (a.status in ('draft', 'failed')
          -- Left over from before this queue existed.
          or (a.status = 'executing' and not exists (
                select 1 from public.fix_jobs j
                 where j.action_id = a.id and j.status in ('queued', 'running'))));
  if not found then
    return 'not_claimable';
  end if;

  insert into public.fix_jobs (action_id, user_id) values (p_action_id, p_user_id);
  return 'queued';
end;
$$;

-- Lease the next job that is due, if any. SKIP LOCKED lets workers take
-- different rows without waiting for each other.
create or replace function claim_fix_job(p_lease_seconds int, p_max_crashes int)
returns setof fix_jobs
language plpgsql
set search_path = ''
as $$
declare
  job public.fix_jobs;
begin
  -- Give up on jobs that keep taking their worker down with them.
  for job in
    select * from public.fix_jobs j
     where j.status = 'running' and j.lease_until < now() and j.crashes >= p_max_crashes
       for update skip locked
  loop
    update public.fix_jobs j
       set status = 'failed', finished_at = now(), lease = null, lease_until = null
     where j.id = job.id;
    if job.stage = 'write' then
      update public.generated_actions a
         set status = 'failed', progress = null, error = 'the server kept stopping during this fix'
       where a.id = job.action_id and a.status = 'executing';
    else
      update public.generated_actions a
         set ci_status = 'unknown', progress = null,
             ci_summary = 'Stopped watching the checks after a server problem'
       where a.id = job.action_id;
    end if;
  end loop;

  -- A GitHub action that is executing without a job can't finish: its user was
  -- deleted, or it dates from before this queue. Let people retry it.
  update public.generated_actions a
     set status = 'failed', progress = null, error = 'this fix was interrupted; try again'
   where a.action_type = 'github_pr' and a.status = 'executing'
     and not exists (select 1 from public.fix_jobs j
                      where j.action_id = a.id and j.status in ('queued', 'running'));

  select * into job from public.fix_jobs j
   where j.action_id is not null
     and ((j.status = 'queued' and j.run_at <= now())
          or (j.status = 'running' and j.lease_until < now() and j.crashes < p_max_crashes))
   order by j.run_at
   limit 1
     for update skip locked;
  if not found then
    return;
  end if;

  return query
    update public.fix_jobs j
       set status = 'running', lease = gen_random_uuid(),
           lease_until = now() + make_interval(secs => p_lease_seconds),
           crashes = j.crashes + (case when j.status = 'running' then 1 else 0 end)
     where j.id = job.id
    returning j.*;
end;
$$;

-- Save progress and renew the lease, but only for the worker that holds it.
-- Returns false if the lease was lost, and changes nothing.
--
-- p_job and p_action hold the columns to change. With a p_job status of
-- 'queued' the job runs again in p_delay_seconds; 'done' and 'failed' end it.
create or replace function save_fix_job(
  p_job_id uuid, p_lease uuid, p_lease_seconds int,
  p_job jsonb default '{}', p_action jsonb default '{}', p_delay_seconds int default 0
) returns boolean
language plpgsql
set search_path = ''
as $$
declare
  job public.fix_jobs;
  act public.generated_actions;
  held boolean;
begin
  select * into job from public.fix_jobs j
   where j.id = p_job_id and j.lease = p_lease and j.status = 'running'
     for update;
  if not found or job.action_id is null then
    return false;
  end if;

  job := jsonb_populate_record(job, p_job);
  held := job.status = 'running';
  update public.fix_jobs j
     set status = job.status, stage = job.stage, cost_usd = job.cost_usd,
         branch = job.branch, pr_number = job.pr_number, base_sha = job.base_sha,
         head_sha = job.head_sha, pushed_at = job.pushed_at, repairs = job.repairs,
         crashes = case when held then j.crashes else 0 end,
         lease = case when held then j.lease end,
         lease_until = case when held then now() + make_interval(secs => p_lease_seconds) end,
         run_at = case when job.status = 'queued'
                       then now() + make_interval(secs => p_delay_seconds) else j.run_at end,
         finished_at = case when job.status in ('done', 'failed') then now() end
   where j.id = p_job_id;

  if p_action <> '{}'::jsonb then
    select * into act from public.generated_actions a where a.id = job.action_id for update;
    act := jsonb_populate_record(act, p_action);
    update public.generated_actions a
       set status = act.status, external_url = act.external_url, error = act.error,
           progress = act.progress, ci_status = act.ci_status, ci_summary = act.ci_summary,
           changed_files = act.changed_files
     where a.id = job.action_id;
  end if;
  return true;
end;
$$;

revoke execute on function enqueue_fix(uuid, uuid, int, numeric, numeric) from public, anon, authenticated;
revoke execute on function claim_fix_job(int, int) from public, anon, authenticated;
revoke execute on function save_fix_job(uuid, uuid, int, jsonb, jsonb, int) from public, anon, authenticated;
grant execute on function enqueue_fix(uuid, uuid, int, numeric, numeric) to service_role;
grant execute on function claim_fix_job(int, int) to service_role;
grant execute on function save_fix_job(uuid, uuid, int, jsonb, jsonb, int) to service_role;
