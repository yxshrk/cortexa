import assert from "node:assert/strict";
import { test } from "node:test";
import { extractDetail } from "../lib/http.ts";

test("backend errors become one readable line", () => {
  for (const [body, expected] of [
    ['{"detail":"project not found"}', "project not found"],
    ['{"detail":{"message":"already running","runId":"r1"}}', "already running"],
    ['{"detail":{"code":7}}', '{"code":7}'],
    ['{"detail":[{"msg":"too short","loc":["body"]},{"msg":"not a uuid"}]}', "too short; not a uuid"],
    ['"plain"', "plain"],
    ["null", "null"],
    ["<h1>Bad gateway</h1>", "<h1>Bad gateway</h1>"],
    ["", ""],
  ]) {
    assert.equal(extractDetail(body), expected, body);
  }
  assert.equal(extractDetail("x".repeat(1000)).length, 240);
});
