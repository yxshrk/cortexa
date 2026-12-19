import assert from "node:assert/strict";
import { test } from "node:test";
import { syncState } from "../app/projects/[id]/_tabs/connectors/syncState.ts";

const at = (minute) => `2026-12-19T10:${String(minute).padStart(2, "0")}:00Z`;
const run = (id, status, minute, rest = {}) => ({
  id, status, created_at: at(minute), finished_at: status === "running" ? null : at(minute), progress: [], error: null, ...rest,
});
const failed = (minute) => ({ kind: "failed", at: Date.parse(at(minute)), failure: { headline: "Backend error", message: "x" } });

test("a sync in progress is shown with its latest step, whoever started it", () => {
  const active = run("r2", "running", 5, { progress: [{ message: "Reading slack" }, { message: "Reading drive" }] });
  assert.deepEqual(syncState([active, run("r1", "ready", 1)], null, null), { kind: "running", message: "Reading drive" });
  assert.equal(syncState([active], failed(9), null).kind, "running");
});

test("a requested sync counts as running until its row arrives", () => {
  const old = run("r1", "ready", 1);
  assert.equal(syncState([old], { kind: "sending" }, null).kind, "running");
  const accepted = { kind: "accepted", runId: "r2" };
  assert.equal(syncState([old], accepted, null).kind, "running");
  assert.equal(syncState([run("r2", "ready", 2), old], accepted, null).key, "r2");
});

test("the newest result is shown until it is dismissed", () => {
  const extra = { counts: { inserted: 2 }, by_source: { slack: 2 }, errors: { drive: "expired" }, notes: [] };
  const done = run("r1", "ready", 5, { progress: [{ phase: "load", kind: "end" }, { phase: "finalize", kind: "end", extra }] });
  assert.deepEqual(syncState([done], null, null), { kind: "done", key: "r1", summary: extra });
  assert.equal(syncState([done], null, "r1").kind, "idle");
  assert.equal(syncState([run("r2", "error", 6, { error: "boom" }), done], null, "r1").failure.message, "boom");
  assert.equal(syncState([], null, null).kind, "idle");
});

test("a failed request gives way to a newer sync", () => {
  const request = failed(5);
  const shown = syncState([run("r1", "ready", 1)], request, null);
  assert.equal(shown.failure.headline, "Backend error");
  assert.equal(syncState([run("r1", "ready", 1)], request, shown.key).kind, "idle");
  assert.equal(syncState([run("r2", "ready", 9)], request, null).kind, "done");
});

test("a run that ended without a summary still shows as done", () => {
  assert.deepEqual(syncState([run("r1", "ready", 1, { progress: null })], null, null).summary, {
    counts: {}, by_source: {}, errors: {}, notes: [],
  });
});
