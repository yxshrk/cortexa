"""The queue of code fixes on a real Postgres (see conftest.py)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402
from psycopg.types.json import Jsonb  # noqa: E402


class Queue:
    def __init__(self, world):
        self.db, self.user, self.project = world.db, world.alice, world.a

    def action(self, status="draft"):
        sql = "insert into generated_actions (project_id, action_type, status) values (%s, 'github_pr', %s) returning id"
        return self.db.execute(sql, [self.project, status]).fetchone()[0]

    def enqueue(self, action, *, conn=None, user=None, writing=2, fix=3, daily=15):
        sql = "select enqueue_fix(%s, %s, %s, %s, %s)"
        return (conn or self.db).execute(sql, [action, user or self.user, writing, fix, daily]).fetchone()[0]

    def claim(self, conn=None):
        with (conn or self.db).cursor(row_factory=dict_row) as cur:
            return cur.execute("select * from claim_fix_job(60, 2)").fetchone()

    def save(self, job, fields=None, action=None, delay=0):
        sql = "select save_fix_job(%s, %s, 60, %s, %s, %s)"
        params = [job["id"], job["lease"], Jsonb(fields or {}), Jsonb(action or {}), delay]
        return self.db.execute(sql, params).fetchone()[0]

    def row(self, table, id):
        with self.db.cursor(row_factory=dict_row) as cur:
            return cur.execute(f"select * from {table} where id = %s", [id]).fetchone()

    def crash(self, job):
        self.db.execute("update fix_jobs set lease_until = now() - interval '1 second' where id = %s", [job["id"]])


@pytest.fixture
def queue(world):
    world.db.execute("delete from fix_jobs")
    yield Queue(world)
    world.db.execute("delete from fix_jobs")
    world.db.execute("delete from generated_actions where plan_item_id is null and project_id = %s", [world.a])


def test_queued_worked_and_finished(queue):
    action = queue.action()
    assert queue.enqueue(action) == "queued"
    row = queue.row("generated_actions", action)
    assert row["status"] == "executing" and row["executed_by"] == queue.user
    assert queue.enqueue(action) == "not_claimable"  # a second click

    job = queue.claim()
    assert job["action_id"] == action and job["stage"] == "write"
    assert queue.claim() is None  # leased

    opened = {"status": "queued", "stage": "ci", "pr_number": 5, "cost_usd": 0.25, "head_sha": "abc",
              "pushed_at": "2026-12-19T10:00:00+00:00"}
    assert queue.save(job, opened, {"status": "executed", "external_url": "u", "progress": None,
                                    "ci_status": "pending", "changed_files": ["a.py"]}, delay=60)
    assert queue.claim() is None  # not due yet
    row = queue.row("generated_actions", action)
    assert row["status"] == "executed" and row["changed_files"] == ["a.py"] and row["progress"] is None
    assert row["executed_by"] == queue.user  # columns that weren't named are kept

    queue.db.execute("update fix_jobs set run_at = now()")
    job = queue.claim()
    assert (job["stage"], job["pr_number"], float(job["cost_usd"]), job["crashes"]) == ("ci", 5, 0.25, 0)
    assert queue.save(job, {"status": "done"}, {"ci_status": "passing"})
    assert queue.row("fix_jobs", job["id"])["finished_at"] and queue.claim() is None
    assert not queue.save(job, {"status": "queued"})  # finished jobs stay finished


def test_workers_never_get_the_same_job(queue, db):
    for _ in range(12):
        assert queue.enqueue(queue.action(), user=queue.user, writing=99, daily=999) == "queued"

    def drain(_):
        with psycopg.connect(db.info.dsn, autocommit=True) as conn:
            got = []
            while job := queue.claim(conn):
                got.append(job["id"])
            return got

    with ThreadPoolExecutor(4) as pool:
        claimed = [id for part in pool.map(drain, range(4)) for id in part]
    assert len(claimed) == len(set(claimed)) == 12


def test_crashed_worker_is_replaced_and_locked_out(queue):
    action = queue.action()
    queue.enqueue(action)
    first = queue.claim()
    queue.crash(first)
    second = queue.claim()
    assert second["id"] == first["id"] and second["lease"] != first["lease"] and second["crashes"] == 1
    assert not queue.save(first, {"status": "failed"}, {"status": "failed"})
    assert queue.row("generated_actions", action)["status"] == "executing"


@pytest.mark.parametrize(("stage", "expected"), [("write", ("failed", None)), ("ci", ("executed", "unknown"))])
def test_job_that_keeps_crashing_is_given_up(queue, stage, expected):
    action = queue.action()
    queue.enqueue(action)
    if stage == "ci":
        queue.save(queue.claim(), {"status": "queued", "stage": "ci"}, {"status": "executed"})
    for _ in range(3):
        queue.crash(queue.claim())
    assert queue.claim() is None
    row = queue.row("generated_actions", action)
    assert (row["status"], row["ci_status"]) == expected
    if stage == "write":
        assert queue.enqueue(action) == "queued"  # the user can try again


def test_limit_on_fixes_being_written(queue):
    actions = [queue.action() for _ in range(3)]
    assert [queue.enqueue(a) for a in actions] == ["queued", "queued", "too_many"]
    assert queue.row("generated_actions", actions[2])["status"] == "draft"
    queue.save(queue.claim(), {"status": "queued", "stage": "ci"}, {"status": "executed"}, delay=60)
    assert queue.enqueue(actions[2]) == "queued"


def test_daily_limit_counts_unfinished_fixes_in_full(queue):
    a, b = queue.action(), queue.action()
    assert queue.enqueue(a, fix=3, daily=5) == "queued"
    assert queue.enqueue(b, fix=3, daily=5) == "over_budget"
    queue.save(queue.claim(), {"status": "done", "cost_usd": 1}, {"status": "executed"})
    assert queue.enqueue(b, fix=3, daily=5) == "queued"


def test_deleting_a_draft_does_not_refund_what_it_cost(queue):
    action = queue.action()
    queue.enqueue(action, fix=3, daily=5)
    queue.save(queue.claim(), {"status": "failed", "cost_usd": 3}, {"status": "failed"})
    queue.db.execute("delete from generated_actions where id = %s", [action])
    assert queue.enqueue(queue.action(), fix=3, daily=5) == "over_budget"
    queue.db.execute("update fix_jobs set created_at = now() - interval '25 hours'")
    assert queue.enqueue(queue.action(), fix=3, daily=5) == "queued"


def test_two_clicks_at_once_queue_one_fix(queue, db):
    actions = [queue.action() for _ in range(4)]

    def click(i):
        with psycopg.connect(db.info.dsn, autocommit=True) as conn:
            return queue.enqueue(actions[i % 4], conn=conn, writing=2)

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(click, range(16)))
    assert results.count("queued") == 2  # the limit holds under concurrency
    assert queue.db.execute("select count(*), count(distinct action_id) from fix_jobs").fetchone() == (2, 2)


def test_action_left_over_from_before_the_queue_can_be_run(queue):
    action = queue.action("executing")
    assert queue.enqueue(action) == "queued"


def test_only_github_actions_can_be_queued(queue):
    sql = "insert into generated_actions (project_id, action_type) values (%s, 'linear_ticket') returning id"
    action = queue.db.execute(sql, [queue.project]).fetchone()[0]
    assert queue.enqueue(action) == "not_claimable" and queue.enqueue(uuid4()) == "not_claimable"


def test_job_whose_action_was_deleted_is_dropped(queue):
    action = queue.action()
    queue.enqueue(action)
    job = queue.claim()
    queue.db.execute("delete from generated_actions where id = %s", [action])
    assert not queue.save(job) and queue.claim() is None


def test_fix_left_without_a_job_can_be_retried(queue):
    """Its user was deleted, or it was running when the queue was introduced."""
    orphan, waiting = queue.action("executing"), queue.action()
    queue.enqueue(waiting)
    queue.claim()
    row = queue.row("generated_actions", orphan)
    assert row["status"] == "failed" and "try again" in row["error"]
    assert queue.row("generated_actions", waiting)["status"] == "executing"
    assert queue.enqueue(orphan) == "queued"
