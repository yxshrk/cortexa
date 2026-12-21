# docs/

How parts of Cortexa work, and research notes on external systems. The original plans are in [`hackathon/`](./hackathon/).

| File | Topic |
|---|---|
| [`walkthrough.md`](./walkthrough.md) | The five main flows, step by step through the code: sign-in and access, sync, a meeting, the weekly plan, a code fix. Start here. |
| [`github-code-fixes.md`](./github-code-fixes.md) | From an approved action to a draft PR: design, limits and setup. |
| [`code-map.md`](./code-map.md) | How Cortexa works out what uses what in a repository. |
| [`hyperspell.md`](./hyperspell.md) | How Cortexa uses Hyperspell, and what to know about its SDK. |

## Conventions for research notes

- Cite the upstream URL for every claim.
- Tag unverified claims with `[VERIFY]`.
- When you verify or contradict something, **edit the doc** and commit — don't silently override.
- Keep these summarized, not raw transcripts.

## When NOT to use this folder

- For the shipped architecture → the root [`README.md`](../README.md) and [`backend/README.md`](../backend/README.md).
- For the day-of plans (PRD, technical runbook, per-person plans) → [`hackathon/`](./hackathon/).
- For runnable migrations → `supabase/`.
