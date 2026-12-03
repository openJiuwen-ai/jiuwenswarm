import assert from "node:assert/strict";

import { createCronCommand } from "../dist/core/commands/builtins/cron.js";

function makeContext() {
  const items = [];
  const requests = [];
  return {
    items,
    requests,
    ctx: {
      sessionId: "cron-test",
      addItem: (item) => items.push(item),
      request: async (method, params) => {
        requests.push({ method, params });
        if (method === "cron.job.meta") {
          return { modes: ["agent.work.normal"], default_mode: "agent.work.normal" };
        }
        if (method === "cron.job.create") {
          return { job: { id: "job-1", enabled: true, expired: false, ...params } };
        }
        throw new Error(`unexpected request: ${method}`);
      },
    },
  };
}

const command = createCronCommand();

// croniter's DOW numbering is 0=Sunday through 6=Saturday.  The TUI must not
// reject Sunday before the backend sees the expression.
{
  const { ctx, items, requests } = makeContext();
  await command.action(ctx, 'add name=sunday cron_expr="0 0 9 ? * 0 *" description="weekly reminder"');
  const create = requests.find((request) => request.method === "cron.job.create");
  assert.equal(create?.params.cron_expr, "0 0 9 ? * 0 *");
  assert.equal(items.at(-1)?.kind, "info");
}

// 7 and 8 are outside the locally validated DOW range and must be rejected in
// both formats.  (croniter itself also accepts 7 as a Sunday alias; aligning
// the range is a separate change so this fix stays scoped to #7680.)
for (const cronExpr of ["0 0 9 ? * 7 *", "0 9 * * 7", "0 0 9 ? * 8 *", "0 9 * * 8"]) {
  const { ctx, items, requests } = makeContext();
  await command.action(ctx, `add name=invalid cron_expr="${cronExpr}" description="weekly reminder"`);
  assert.equal(requests.length, 0);
  assert.equal(items.length, 1);
  assert.equal(items[0].kind, "error");
  assert.match(items[0].content, /dow\(0-6; 0=Sun\) 字段无效/);
}

// croniter accepts weekday/month names and last-day shapes; the TUI must not
// reject them before the backend sees the expression (#7680).
for (const cronExpr of [
  "0 9 * * MON",
  "0 0 9 ? * MON *",
  "0 0 9 ? * MON-FRI *",
  "0 0 9 1 JAN ? *",
  "0 0 9 L * ? *",
  "0 0 9 ? * L5 *",
  "0 0 9 ? * 5#3 *",
]) {
  const { ctx, requests } = makeContext();
  await command.action(ctx, `add name=aliased cron_expr="${cronExpr}" description="weekly reminder"`);
  const create = requests.find((request) => request.method === "cron.job.create");
  assert.equal(create?.params.cron_expr, cronExpr);
}

// Shapes croniter itself rejects must still fail locally instead of being
// forwarded to the backend.
for (const cronExpr of ["0 0 9 ? * MONDAY *", "0 0 9 ? * 5L *", "0 0 9 ? * 1#9 *"]) {
  const { ctx, items, requests } = makeContext();
  await command.action(ctx, `add name=invalid cron_expr="${cronExpr}" description="weekly reminder"`);
  assert.equal(requests.length, 0);
  assert.equal(items[0].kind, "error");
}

{
  const { ctx, items, requests } = makeContext();
  await command.action(ctx, 'add name=xiaoyi cron_expr="0 9 * * *" description="reminder" targets=xiaoyi');
  assert.equal(requests.length, 0);
  assert.equal(items.length, 1);
  assert.equal(items[0].kind, "error");
  assert.match(items[0].content, /Invalid target channel: "xiaoyi"/);
}

console.log("cron-command tests passed");
