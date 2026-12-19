import assert from "node:assert/strict";
import { test } from "node:test";
import { mergeRow } from "../lib/realtimeRows.ts";

const rows = [{ id: "b", n: 2 }, { id: "a", n: 1 }];

test("live changes are applied to the list", () => {
  assert.deepEqual(mergeRow(rows, { eventType: "INSERT", new: { id: "c" } }).map((r) => r.id), ["c", "b", "a"]);
  assert.deepEqual(mergeRow(rows, { eventType: "UPDATE", new: { id: "a", n: 9 } }), [rows[0], { id: "a", n: 9 }]);
  // A delete only carries the id, and an empty `new`.
  assert.deepEqual(mergeRow(rows, { eventType: "DELETE", new: {}, old: { id: "b" } }), [rows[1]]);
});

test("a row that is already there, or a malformed change, alters nothing", () => {
  for (const change of [
    { eventType: "INSERT", new: { id: "a", n: 5 } },
    { eventType: "UPDATE", new: { id: "unknown" } },
    { eventType: "UPDATE", new: {} },
    { eventType: "DELETE", old: {} },
    { eventType: "DELETE" },
  ]) {
    assert.deepEqual(mergeRow(rows, change), rows);
  }
});
