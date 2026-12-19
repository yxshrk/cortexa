"""How often are the right files suggested? Free: no model is called.

    cd backend && python -m evals.locate ~/src/some-repo --limit 100

Each past bug fix becomes a query (its commit title) against the repository as
it was just before the fix. The answer is the files the developer changed.
Commit titles are written after the fix, so they are more precise than most bug
reports: treat the result as an upper bound.
"""
from __future__ import annotations

import argparse
import math
import os
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from evals.history import Case, cases, workspace_before
from services import code_locate

CUTOFFS = (1, 3, 10)
WORKERS = max(1, (os.cpu_count() or 2) // 2)


def _rank(repo: Path, chosen: list[Case]) -> list[tuple[Case, list[str]]]:
    parsed: dict = {}
    out = []
    for case in chosen:
        ws = workspace_before(repo, case, parsed)
        ranked = code_locate.rank(ws.files, ws.graph(), case.title, max(CUTOFFS))
        out.append((case, [p for p, _ in ranked]))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo", type=Path)
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--skip", type=int, default=0, help="leave out the newest N fixes")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    chosen = cases(args.repo, args.limit, args.skip)
    if not chosen:
        raise SystemExit("no past fixes found (a shallow clone has little history)")
    # Neighbouring commits share most files, so each worker gets a run of them.
    size = math.ceil(len(chosen) / WORKERS)
    runs = [chosen[i : i + size] for i in range(0, len(chosen), size)]
    with ProcessPoolExecutor(WORKERS) as pool:
        results = [r for part in pool.map(_rank, [args.repo] * len(runs), runs) for r in part]

    if args.verbose:
        for case, ranked in results:
            if not case.files & set(ranked[:3]):
                print(f"missed  {case.title[:90]}\n        wanted {sorted(case.files)}\n        got    {ranked[:3]}")
    print(f"{len(results)} past fixes in {args.repo.resolve().name}")
    for k in CUTOFFS:
        hits = sum(bool(case.files & set(ranked[:k])) for case, ranked in results)
        print(f"  a changed file is in the top {k:>2}: {hits / len(results):.0%}")


if __name__ == "__main__":
    main()
