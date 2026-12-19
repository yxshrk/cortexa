-- ============================================================================
-- GitHub App integration.
--
--   github_accounts       which GitHub identity a Cortexa user proved they own
--   github_repo_grants    repos that user could push to when they connected,
--                         and the App installation that reaches each one
--   project_repositories  the repo a project's code fixes go to
--
-- No GitHub token is ever stored. The user's OAuth token is used once, to
-- build the grants, then dropped; installation tokens are minted per job.
-- ============================================================================

create table if not exists github_accounts (
  user_id        uuid primary key references auth.users(id) on delete cascade,
  github_user_id bigint not null,
  login          text not null,
  connected_at   timestamptz not null default now()
);

create table if not exists github_repo_grants (
  user_id         uuid not null references github_accounts(user_id) on delete cascade,
  repo_id         bigint not null,
  installation_id bigint not null,
  full_name       text not null,
  private         boolean not null default true,
  primary key (user_id, repo_id)
);

create table if not exists project_repositories (
  project_id      uuid primary key references projects(id) on delete cascade,
  repo_id         bigint not null,
  installation_id bigint not null,
  full_name       text not null,
  linked_by       uuid references auth.users(id) on delete set null,
  linked_at       timestamptz not null default now()
);

alter table github_accounts      enable row level security;
alter table github_repo_grants   enable row level security;
alter table project_repositories enable row level security;

-- Backend only: the browser reads these through /github/status.
revoke all on github_accounts, github_repo_grants, project_repositories
  from anon, authenticated;
grant all on github_accounts, github_repo_grants, project_repositories to service_role;

-- Writing a fix takes minutes, so it runs as a background job. These columns
-- carry its state to the UI over Realtime.
alter table generated_actions
  add column if not exists error       text,
  add column if not exists progress    text,
  add column if not exists executed_by uuid references auth.users(id) on delete set null;
