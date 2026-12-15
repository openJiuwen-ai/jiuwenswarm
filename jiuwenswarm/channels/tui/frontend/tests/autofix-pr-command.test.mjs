import assert from "node:assert/strict";

import { createAutofixPrCommand } from "../dist/core/commands/builtins/autofix-pr.js";

function makeContext(mode) {
  const items = [];
  const sent = [];
  return {
    items,
    sent,
    ctx: {
      sessionId: "autofix-pr-test",
      mode,
      preferredLanguage: "en",
      addItem: (item) => items.push(item),
      askQuestions: async () => [],
      sendMessage: (prompt, _question, sentMode) => {
        sent.push({ prompt, mode: sentMode });
        return "req-1";
      },
    },
  };
}

const command = createAutofixPrCommand();

for (const mode of ["agent.code.normal", "agent.code.plan", "team.code.normal", "team.code.plan"]) {
  const { ctx, items, sent } = makeContext(mode);
  await command.action(ctx, "");
  assert.equal(items.some((item) => item.kind === "error"), false, `unexpected error in ${mode}`);
  assert.equal(sent.length, 1, `command should run in ${mode}`);
  assert.equal(sent[0].mode, mode);
}

for (const mode of ["agent.work.normal", "agent.work.plan", "team.work.normal", "team.work.plan"]) {
  const { ctx, items, sent } = makeContext(mode);
  await command.action(ctx, "");
  assert.equal(sent.length, 0, `command should be rejected in ${mode}`);
  assert.equal(items.at(-1)?.kind, "error");
  assert.match(items.at(-1)?.content, /requires code mode/);
}

console.log("autofix-pr-command tests passed");
