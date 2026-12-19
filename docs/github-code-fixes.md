# GitHub code fixes

Press **Write the fix** on an approved GitHub action and Claude reads the linked repository, writes the change, and the backend opens a **draft pull request**. A person still reviews and merges it.

## How it works

```mermaid
sequenceDiagram
  actor U as Project member
  participant API as FastAPI
  participant W as Worker
  participant GH as GitHub
  participant C as Claude
  U->>API: POST /actions/{id}/execute
  API->>API: check membership and limits, claim the action, queue the job
  API-->>U: 202 executing (progress follows over Realtime)
  W->>GH: can this user push, right now?
  W->>GH: download the default branch into memory
  loop until Claude calls finish
    W->>C: conversation + tool results
    C-->>W: list / search / read / outline / find_usages / edit / create
  end
  W->>W: do the edits parse? did they break another file?
  W->>GH: commit to cortexa/<action id>-…, open a draft PR
  loop until the checks pass, at most 2 corrections
    W->>GH: how are the checks doing?
    W->>C: failing log + the diff so far
    W->>GH: push a correction to the same PR
  end
```

| Step | Code |
|---|---|
| Queue, leases, limits | [`fix_jobs.sql`](../supabase/migrations/20261219090000_fix_jobs.sql), [`services/fix_jobs.py`](../backend/services/fix_jobs.py), [`worker.py`](../backend/worker.py) |
| The two stages: write, follow the checks | [`services/code_fix.py`](../backend/services/code_fix.py) |
| Claude's loop and tools | [`services/code_agent.py`](../backend/services/code_agent.py) |
| In-memory repository and write rules | [`services/workspace.py`](../backend/services/workspace.py) |
| What uses what ([how it works](code-map.md)) | [`services/code_graph.py`](../backend/services/code_graph.py) |
| GitHub App client | [`services/github_app.py`](../backend/services/github_app.py) |
| Connecting and linking | [`routers/github.py`](../backend/routers/github.py) |

### How a fix finds its place

1. **The repository and branch are fixed by the backend**, never by the model.
2. **The plan suggests up to 3 files**, by matching the item's words against every file's text, path and definitions ([measured](../backend/README.md#accuracy-tests)). Claude is told they may be wrong.
3. **Claude explores.** `search_code` finds text. `find_usages` answers "who depends on this?", following imports, aliases and re-exports, so a changed function's callers get updated too.
4. **The backend checks the result.** Python or JSON that doesn't parse is always sent back. A use of a name that no longer exists, or TypeScript the parser rejects, is sent back once; if Claude insists, it is listed in the PR for the reviewer.
5. **The repository's CI has the last word**, and a failure goes back to Claude.

## Decisions

**A GitHub App, not personal access tokens.** Each user picks which repositories the App can reach, and the backend mints a token per job that covers one repository, only the permissions that step needs (reading checks uses a token that can't write), for at most an hour. No GitHub token is stored.

**The user's own access is what counts.** On connecting, the backend asks GitHub which repositories *this user* can push to, and only those can be linked. Push access is checked again on every run, by GitHub user id rather than login. The `installation_id` that GitHub puts in the redirect URL is ignored, because anyone can edit a URL.

**The model proposes, the backend acts.** Claude has file tools over an in-memory copy and nothing else: no shell, no network, no token. A prompt injection hidden in a Slack message or source file can at worst produce a bad diff or misleading PR text, which then waits for a person. CI logs sent back to it are treated the same way. It can't change CI configuration, and files with common secret names (`.env`, `*.pem`, `credentials.json` and so on) can't be read or written. That is a list of names, not a scanner: a secret committed in an ordinary source file is visible to it.

**Public repositories get less text.** Tasks are drafted from internal discussion, so in a public repository the PR leaves out the original task, and the UI warns when one is linked. Claude's own summary is still published, and it is told not to quote people.

**File suggestions contain no source code.** They are stored with the plan and sent to OpenAI when drafting, and a project's members don't all have access to its repository. Only paths and symbol names are kept, and only when the person generating the plan can push to the repository themselves. Everyone in the project can then see those names.

**The code graph is rebuilt for every fix, not stored.** It comes from parsing the exact commit being edited, so it can't be out of date. It takes 5 to 10 seconds for a repository of Django's size, against minutes for a fix. A graph database would add a system to run and a copy to keep in sync ([more](code-map.md)).

**A person always wins.** If anyone else pushes to the branch, or closes the PR, Claude stops. Corrections are never force-pushed.

**Retries don't duplicate.** The branch name contains the action id, and corrections carry a marker. If a worker dies after opening the PR or pushing a correction but before recording it, the next one finds it on GitHub and carries on. Regenerating the plan keeps items whose action is running or done.

**The loop is hand-written** on the Messages API rather than a hosted agent, so the repository stays in this process and every tool call goes through `workspace.py`.

## Limits

- **Claude can't run the code itself.** It relies on the repository's CI. Without any, or if they are all skipped because the PR is a draft, the action card says nothing has tested the change.
- **A correction could weaken a test to make it pass.** Claude is told not to, but nothing enforces it, so look at changed tests when reviewing.
- **Pushing a branch can start the repository's CI with its secrets**, as with any contributor who has push access. Changes to CI configuration are blocked, but a changed script that CI calls would run. If that matters, require approval for CI on `cortexa/**` branches.
- **Fixes cost money.** By default one fix stops at $3 including its corrections, and a user at $15 in 24 hours, counting unfinished fixes in full. The amounts are estimates from token counts and a fix can pass its limit by one reply, so also set a limit in the Claude Console. Plans and voice sessions have no limit: on a public deployment, turn off **Allow new users to sign up** in Supabase.
- If a worker dies while Claude is writing, the next one starts that step again, and what was spent still counts.
- The checks are polled every 45 seconds, for up to an hour after each push. GitHub webhooks would be quicker but need a public address.
- The code graph covers Python, TypeScript and JavaScript, and its breakage check doesn't cover methods ([all limits](code-map.md#limits)).
- One repository per project. Files over 1 MB, binaries, symlinks and submodules are invisible to Claude; very large repositories are refused.
- If GitHub has no draft PRs for the repository (private, free plan), a normal PR titled `[Draft] …` is opened.
- If Claude's safety system declines a step, the API may finish it with a different Claude model (`fallbacks` in `code_agent.py`). Tool calls from the interrupted part are not run.

## Setup

### 1. Logins (Supabase Auth)

1. In Supabase, **Authentication → URL Configuration**: set the Site URL to `http://localhost:3000` and add `http://localhost:3000/**` to the redirect URLs.
2. Email links work without more setup, but Supabase's built-in mailer is heavily rate limited and may only deliver to your own team. Add an SMTP provider for real use.
3. For **Continue with GitHub**, create a GitHub *OAuth App* (GitHub → Settings → Developer settings) with callback `https://<project-ref>.supabase.co/auth/v1/callback`, and enter its client id and secret under **Authentication → Providers → GitHub**. This only signs people in. It is separate from the App below.
4. Run the migrations. If you already have projects, see [Claiming existing projects](../supabase/README.md#claiming-existing-projects).

### 2. The GitHub App

GitHub → Settings → Developer settings → **GitHub Apps → New GitHub App**:

| Setting | Value |
|---|---|
| Callback URL | `http://localhost:3000/github/callback` |
| Request user authorization during installation | off |
| Setup URL | `http://localhost:3000/github/callback`, with **Redirect on update** on |
| Webhook | not active |
| Repository permissions | Contents: read and write. Pull requests: read and write. Checks, Commit statuses, Actions: read-only. |
| Where can it be installed | Any account (or only yours, while testing) |

Generate a client secret and a private key, then fill in the `GITHUB_*` values in `backend/.env`. To put the key on one line:

```bash
awk 'NF {printf "%s\\n", $0}' your-app.private-key.pem
```

### 3. Claude

Set `ANTHROPIC_API_KEY` in `backend/.env`, or run `ant auth login` on a development machine.

### 4. The worker

With `RUN_WORKER_IN_API=true`, the default, the API works the queue itself and there is nothing to start. In production, set it to `false` and run one or more workers next to the API, with the same environment:

```bash
cd backend && python worker.py
```

### 5. Try it

Sign in, open a project, go to **Actions → Connect GitHub**, choose a repository (use **Add repositories** if the list is empty), generate a plan, and press **Write the fix** on a GitHub action.
