import assert from "node:assert/strict";
import test from "node:test";
import { tryParseStructuredText } from "../dist/ui/components/tools/tool-structured-data.js";

test("parseLiteralFragment falls back to normalized Python literal parsing", () => {
  assert.deepEqual(tryParseStructuredText("success=True data={'a': 1, 'b': None, 'c': True}"), {
    a: 1,
    b: null,
    c: true,
    success: true,
  });
});

test("parseLiteralFragment keeps unparseable literal fragments as raw text", () => {
  assert.deepEqual(tryParseStructuredText("success=True data={broken"), {
    success: true,
    result: "{broken",
  });
});
