"""In-memory versions of the fix_jobs SQL functions, for FakeSupabase.

The real ones are tested on Postgres in supabase/tests/test_fix_jobs.py.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4


def install(sb: Any) -> None:
    jobs = sb.tables.setdefault("fix_jobs", [])

    def action(job: dict) -> dict | None:
        return next((a for a in sb.tables.get("generated_actions", []) if a["id"] == job["action_id"]), None)

    def enqueue_fix(p: dict) -> str:
        mine = [j for j in jobs if j["user_id"] == p["p_user_id"]]
        active = [j for j in mine if j["status"] in ("queued", "running")]
        if sum(j["stage"] == "write" for j in active) >= p["p_max_writing"]:
            return "too_many"
        spent = sum(max(j["cost_usd"], p["p_max_fix_usd"]) if j in active else j["cost_usd"] for j in mine)
        if spent + p["p_max_fix_usd"] > p["p_max_daily_usd"]:
            return "over_budget"
        row = action({"action_id": p["p_action_id"]})
        if row is None or row["status"] not in ("draft", "failed"):
            return "not_claimable"
        row.update(status="executing", executed_by=p["p_user_id"], error=None, progress="Waiting for a worker")
        jobs.append({"id": str(uuid4()), "action_id": row["id"], "user_id": p["p_user_id"], "status": "queued",
                     "stage": "write", "run_at": datetime.now(UTC), "lease": None, "cost_usd": 0, "repairs": 0})
        return "queued"

    def claim_fix_job(_p: dict) -> list[dict]:
        job = next((j for j in jobs if j["status"] == "queued" and j["run_at"] <= datetime.now(UTC)), None)
        if job is None:
            return []
        job.update(status="running", lease=str(uuid4()))
        return [dict(job)]

    def save_fix_job(p: dict) -> bool:
        job = next((j for j in jobs if j["id"] == p["p_job_id"]), None)
        if job is None or job["lease"] != p["p_lease"] or job["status"] != "running" or action(job) is None:
            return False
        job.update(p["p_job"])
        if job["status"] != "running":
            job["lease"] = None
        if job["status"] == "queued":
            job["run_at"] = datetime.now(UTC) + timedelta(seconds=p["p_delay_seconds"])
        action(job).update(p["p_action"])
        return True

    sb.rpcs.update(enqueue_fix=enqueue_fix, claim_fix_job=claim_fix_job, save_fix_job=save_fix_job)
