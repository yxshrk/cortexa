"""Works the queue of code fixes.

    cd backend && python worker.py

Run as many as you like, on as many machines: the database hands each job to
one of them. A job whose worker dies is picked up by another when its lease
runs out (services/fix_jobs.py). Stopping a worker with Ctrl-C or SIGTERM puts
its jobs back at once.

In development the API runs this loop itself (``RUN_WORKER_IN_API``).
"""
from __future__ import annotations

import asyncio
import logging
import signal
from datetime import timedelta

from supabase import Client

from dependencies import get_supabase
from services import code_fix, fix_jobs
from services.code_agent import CodeAgentError
from services.code_fix import Outcome
from services.fix_jobs import Job, LeaseLost
from services.github_app import GitHubApp, GitHubError, get_github_app

log = logging.getLogger("cortexa.worker")

# Each job holds a repository in memory, so this is mostly a memory limit.
CONCURRENCY = 3
IDLE_SECONDS = 2.0
MAX_STAGE_DURATION = timedelta(minutes=20)


async def run_job(job: Job, app: GitHubApp) -> None:
    """Run one stage of a job and save the result."""
    name = job.row["stage"]
    stage = asyncio.create_task(_run_stage(job, app))
    beat = asyncio.create_task(_heartbeat(job))
    try:
        # The heartbeat only ends when the lease is gone, and then another
        # worker may have this job.
        await asyncio.wait({stage, beat}, return_when=asyncio.FIRST_COMPLETED)
        if not stage.done():
            log.warning("job %s: lost its lease (%r); stopping", job.id, beat.exception())
            return
        outcome = stage.result()
        await job.save(outcome.job, outcome.action, delay=outcome.delay)
        log.info("job %s: %s stage -> %s", job.id, name, outcome.job["status"])
    except LeaseLost:
        log.warning("job %s: lost its lease; result dropped", job.id)
    except asyncio.CancelledError:
        # Shutting down. Put the job back so another worker starts now.
        stage.cancel()
        await asyncio.gather(stage, return_exceptions=True)
        await asyncio.shield(_release(job))
        raise
    finally:
        for task in (stage, beat):
            task.cancel()
        await asyncio.gather(stage, beat, return_exceptions=True)


async def _run_stage(job: Job, app: GitHubApp) -> Outcome:
    try:
        async with asyncio.timeout(MAX_STAGE_DURATION.total_seconds()):
            return await code_fix.STAGES[job.row["stage"]](job, app)
    except LeaseLost:
        raise
    except (GitHubError, CodeAgentError) as e:
        log.info("job %s: no fix: %s", job.id, e)
        message = str(e)
    except TimeoutError:
        log.error("job %s: exceeded %s", job.id, MAX_STAGE_DURATION)
        message = f"took longer than {MAX_STAGE_DURATION} and was stopped"
    except Exception:
        log.exception("job %s: crashed", job.id)
        message = "something went wrong on the server"
    if job.row["stage"] == "ci":  # the PR is open, so the action itself succeeded
        return Outcome({"status": "failed"},
                       {"ci_status": "unknown", "ci_summary": message[:500], "progress": None})
    return Outcome({"status": "failed"}, {"status": "failed", "error": message[:1000], "progress": None})


async def _heartbeat(job: Job) -> None:
    """Keep the lease. Rides out a short database outage, but ends once the
    lease must have run out."""
    loop = asyncio.get_running_loop()
    renewed = loop.time()
    while True:
        await asyncio.sleep(fix_jobs.HEARTBEAT_SECONDS)
        try:
            await job.renew()
            renewed = loop.time()
        except LeaseLost:
            raise
        except Exception as e:
            log.warning("job %s: heartbeat failed: %r", job.id, e)
            if loop.time() - renewed > fix_jobs.LEASE_SECONDS - fix_jobs.HEARTBEAT_SECONDS:
                raise


async def _release(job: Job) -> None:
    try:
        waiting = "Waiting for a worker" if job.row["stage"] == "write" else None
        await job.save({"status": "queued"}, {"progress": waiting})
    except Exception as e:  # noqa: BLE001 — its lease runs out by itself
        log.warning("job %s: couldn't put it back: %r", job.id, e)


async def _slot(sb: Client, app: GitHubApp) -> None:
    while True:
        try:
            job = await Job.claim(sb)
            if job:
                await run_job(job, app)
                continue
        except Exception:
            log.exception("worker: will try again")
        await asyncio.sleep(IDLE_SECONDS)


async def run(sb: Client, app: GitHubApp) -> None:
    """Work until cancelled."""
    log.info("worker started (%d at once)", CONCURRENCY)
    async with asyncio.TaskGroup() as slots:
        for _ in range(CONCURRENCY):
            slots.create_task(_slot(sb, app))


async def _main() -> None:
    app = get_github_app()
    if app is None:
        raise SystemExit("set the GITHUB_* values in backend/.env first (docs/github-code-fixes.md)")
    work = asyncio.create_task(run(get_supabase(), app))
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, work.cancel)
    try:
        await work
    except asyncio.CancelledError:
        log.info("worker stopped")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # httpx logs full URLs at INFO, and GitHub's download links carry a token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(_main())
