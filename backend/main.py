"""FastAPI app entrypoint.

Run:    cd backend && uvicorn main:app --reload --port 8000
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import worker
from dependencies import get_supabase
from routers import (
    actions,
    connect,
    context,
    github,
    ingest,
    meetings,
    memories,
    plan,
    projects,
    realtime,
    search,
)
from services import runs
from services.github_app import get_github_app
from settings import get_settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# httpx logs full URLs at INFO, and GitHub's download links carry a token.
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("cortexa")

settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    log.info("Cortexa backend starting (env=%s, port=%s)", settings.env, settings.port)
    log.info(
        "Configured: openai=%s hyperspell=%s github_app=%s",
        bool(settings.openai_key),
        bool(settings.hyperspell_key),
        settings.github_configured,
    )
    # Background jobs run in-process, so a crash may have left runs stuck in
    # 'running'. Reap the ones already past STALE_RUN_AFTER; younger orphans
    # are reaped once they pass it, by the check at the start of the next run.
    try:
        await asyncio.wait_for(
            asyncio.to_thread(runs.reap_stale_runs, get_supabase()), timeout=10
        )
    except Exception as e:  # noqa: BLE001 — never block startup on housekeeping
        log.warning("startup reap of stale generation_runs failed: %s", e)
    github_app = get_github_app()
    fixes = None
    if settings.run_worker_in_api and github_app:
        fixes = asyncio.create_task(worker.run(get_supabase(), github_app))
    yield
    if fixes:  # puts its jobs back in the queue
        fixes.cancel()
        await asyncio.gather(fixes, return_exceptions=True)


app = FastAPI(title="Cortexa API", version="0.2.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

for module in (
    actions, connect, context, github, ingest, meetings,
    memories, plan, projects, realtime, search,
):
    app.include_router(module.router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "env": settings.env}
