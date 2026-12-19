import assert from "node:assert/strict";
import { test } from "node:test";
import { draftText } from "../lib/draftText.ts";

test("drafts become text to paste", () => {
  assert.equal(
    draftText({ title: "Fix login", description: "It loops.", priority: "high", labels: ["bug"] }),
    "Fix login\n\nIt loops.\n\nLabels:\n- bug",
  );
  assert.equal(
    draftText({ task: "Fix login", files: ["a.ts"], acceptance_criteria: ["Works on Safari", "Has a test"] }),
    "Fix login\n\nAcceptance criteria:\n- Works on Safari\n- Has a test\n\nFiles:\n- a.ts",
  );
  assert.equal(draftText({}), "");
});
