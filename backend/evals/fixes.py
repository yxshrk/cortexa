"""Does Claude change the right files? Costs money: every case is a real run.

    cd backend && python -m evals.fixes ~/src/some-repo --limit 10 --max-usd 10

Replays past bug fixes: Claude gets the commit message as the task and the
repository as it was just before the fix, and what it edits is compared with
what the developer edited. Nothing is pushed anywhere. The repository's source
is sent to the Claude API.

What it doesn't show: whether the fix is correct (a different file can be a
valid fix too), and commit messages are more precise than most bug reports.
Claude may also have seen a public repository's history in training, so a
private or very recent one gives a fairer number.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from pathlib import Path

from evals.history import Case, cases, workspace_before
from services import code_agent
from services.code_locate import is_test

AT_ONCE = 3


@dataclass(frozen=True)
class Result:
    case: Case
    edited: frozenset[str]  # source files, without tests
    cost: float
    error: str | None = None

    @property
    def found_any(self) -> bool:
        return bool(self.edited & self.case.files)

    @property
    def found_all(self) -> bool:
        return self.edited >= self.case.files

    @property
    def extra(self) -> int:
        return len(self.edited - self.case.files)


async def _quiet(_message: str) -> None:
    pass


async def replay(repo: Path, case: Case, *, max_usd: float) -> Result:
    ws = await asyncio.to_thread(workspace_before, repo, case)
    budget = code_agent.Budget(max_usd)
    # The message may name the files; the list of changed files is never given.
    task = {"title": case.title, "details": case.body}
    error = None
    try:
        await code_agent.write_fix(ws=ws, task=task, on_progress=_quiet, budget=budget)
    except code_agent.CodeAgentError as e:
        error = str(e)
    edited = frozenset(c.path for c in ws.changes() if not is_test(c.path)) if error is None else frozenset()
    return Result(case, edited, budget.spent_usd, error)


async def run(repo: Path, chosen: list[Case], *, max_usd: float, per_fix: float) -> list[Result]:
    results: list[Result] = []
    running = 0
    changed = asyncio.Condition()

    def affordable() -> bool:
        # What is running may still spend its whole allowance.
        return sum(r.cost for r in results) + (running + 1) * per_fix <= max_usd

    async def one(case: Case) -> None:
        nonlocal running
        async with changed:
            await changed.wait_for(lambda: running == 0 or (running < AT_ONCE and affordable()))
            if not affordable():
                return
            running += 1
        try:
            result = await replay(repo, case, max_usd=per_fix)
            results.append(result)
        finally:
            async with changed:
                running -= 1
                changed.notify_all()
        mark = "all" if result.found_all else "some" if result.found_any else "none"
        print(f"{mark:>5}  ${result.cost:.2f}  {case.title[:80]}" + (f"  ({result.error})" if result.error else ""))

    await asyncio.gather(*(one(c) for c in chosen))
    return results


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo", type=Path)
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--max-usd", type=float, required=True, help="stop starting new cases at this total")
    ap.add_argument("--max-usd-per-fix", type=float, default=2.0)
    args = ap.parse_args()

    chosen = cases(args.repo, args.limit)
    results = asyncio.run(run(args.repo, chosen, max_usd=args.max_usd, per_fix=args.max_usd_per_fix))
    if not results:
        raise SystemExit("nothing was run: no past fixes found, or --max-usd is below --max-usd-per-fix")
    n = len(results)
    print(f"\n{n} of {len(chosen)} past fixes in {args.repo.resolve().name}, {code_agent.MODEL}")
    print(f"  edited a file the developer changed: {sum(r.found_any for r in results) / n:.0%}")
    print(f"  edited all of them:                  {sum(r.found_all for r in results) / n:.0%}")
    print(f"  other files edited, per fix:         {sum(r.extra for r in results) / n:.1f}")
    print(f"  stopped without a fix:               {sum(r.error is not None for r in results) / n:.0%}")
    print(f"  cost: ${sum(r.cost for r in results):.2f}")


if __name__ == "__main__":
    main()
