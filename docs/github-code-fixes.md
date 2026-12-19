# GitHub code fixes

Press **Write the fix** on an approved GitHub action and Claude reads the linked repository, writes the change, and the backend opens a **draft pull request**. A person still reviews and merges it.

## How it works

```mermaid
sequenceDiagram
  actor U as Project member
  participant API as FastAPI
  participant GH as GitHub
  participant C as Claude
  U->>API: POST /actions/{id}/execute
  API->>API: check membership, claim the action
  API-->>U: 202 executing (progress follows over Realtime)
  API->>GH: installation token for this one repo
  API->>GH: can this user push, right now?
  API->>GH: download the default branch into memory
  loop until Claude calls finish
    API->>C: conversation + tool results
    C-->>API: list / search / read / edit / create
  end
  API->>GH: commit to cortexa/<action id>-…, open a draft PR
  API->>API: status = executed, external_url = PR
```

| Step | Code |
|---|---|
| Claim, background job, time cap | [`routers/actions.py`](../backend/routers/actions.py) |
| The pipeline | [`services/code_fix.py`](../backend/services/code_fix.py) |
| Claude's loop and tools | [`services/code_agent.py`](../backend/services/code_agent.py) |
| In-memory repository and write rules | [`services/workspace.py`](../backend/services/workspace.py) |
| GitHub App client | [`services/github_app.py`](../backend/services/github_app.py) |
| Connecting and linking | [`routers/github.py`](../backend/routers/github.py) |

## Decisions

**A GitHub App, not personal access tokens.** Each user picks which repositories the App can reach, and the backend mints a token per job that covers one repository, only `contents` and `pull_requests`, for at most an hour. No GitHub token is stored.

**The user's own access is what counts.** On connecting, the backend asks GitHub which repositories *this user* can push to, and only those can be linked. Push access is checked again on every run, by GitHub user id rather than login. The `installation_id` that GitHub puts in the redirect URL is ignored, because anyone can edit a URL.

**The model proposes, the backend acts.** Claude has file tools over an in-memory copy and nothing else: no shell, no network, no token. A prompt injection hidden in a Slack message or source file can at worst produce a bad diff or misleading PR text, which then waits for a person. It can't change CI configuration, and files with common secret names (`.env`, `*.pem`, `credentials.json` and so on) can't be read or written. That is a list of names, not a scanner: a secret committed in an ordinary source file is visible to it.

**Public repositories get less text.** Tasks are drafted from internal discussion, so in a public repository the PR leaves out the original task, and the UI warns when one is linked. Claude's own summary is still published, and it is told not to quote people.

**Retries don't duplicate.** The branch name contains the action id. If the server dies after opening the PR but before recording it, the retry finds that PR and returns it. Regenerating the plan keeps items whose action is running or done.

**The loop is hand-written** on the Messages API rather than a hosted agent, so the repository stays in this process and every tool call goes through `workspace.py`.

## Limits

- **Claude can't run the code.** It has no sandbox, so a fix is untested until the repository's CI runs. The PR body says so. Running tests in an isolated container is the natural next step.
- **Pushing a branch can start the repository's CI with its secrets**, as with any contributor who has push access. Changes to CI configuration are blocked, but a changed script that CI calls would run. If that matters, require approval for CI on `cortexa/**` branches.
- **Fixes cost money.** A user can have 2 running and the server runs 4 at once, but there is no budget per user, and plans and voice sessions have no cap. On a public deployment, turn off **Allow new users to sign up** in Supabase and set spend limits with Anthropic and OpenAI.
- Jobs run in the web process. A restart loses the one in flight; it becomes retryable after 20 minutes.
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
| Repository permissions | Contents: read and write. Pull requests: read and write. |
| Where can it be installed | Any account (or only yours, while testing) |

Generate a client secret and a private key, then fill in the `GITHUB_*` values in `backend/.env`. To put the key on one line:

```bash
awk 'NF {printf "%s\\n", $0}' your-app.private-key.pem
```

### 3. Claude

Set `ANTHROPIC_API_KEY` in `backend/.env`, or run `ant auth login` on a development machine.

### 4. Try it

Sign in, open a project, go to **Actions → Connect GitHub**, choose a repository (use **Add repositories** if the list is empty), generate a plan, and press **Write the fix** on a GitHub action.
