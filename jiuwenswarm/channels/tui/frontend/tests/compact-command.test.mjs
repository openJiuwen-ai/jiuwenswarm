import assert from "node:assert/strict";
import test from "node:test";

import { createCompactCommand } from "../dist/core/commands/builtins/compact.js";

for (const [name, stats] of [
  ["no statistics", null],
  ["missing pre-compression count", { total_tokens: 300 }],
  ["missing post-compression count", { raw_total_tokens: 1000 }],
]) {
  test(`reports compaction success with ${name}`, async () => {
    const items = [];
    await createCompactCommand().action({
      sessionId: "test-session",
      mode: "agent",
      request: async () => ({ result: "compressed", stats }),
      addItem: (item) => items.push(item),
    });

    assert.deepEqual(items.map((item) => item.content), ["✓ Context compacted"]);
  });
}
