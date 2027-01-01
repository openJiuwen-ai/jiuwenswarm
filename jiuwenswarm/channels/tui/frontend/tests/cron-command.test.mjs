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
        if (method === "cron.job.update") {
          return { job: { id: params.id, name: "job-1", enabled: true, expired: false, ...params.patch } };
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

// 一次性任务必须带 delete_after_run：调度器只认这个字段决定「执行后标记过期、
// 不再排下一次」，不带的话点「立即执行」后到点还会再跑一次（#7919）。
{
  const { ctx, requests } = makeContext();
  await command.action(ctx, 'add name=once cron_expr="0 30 17 29 4 ? 2027" description="one shot"');
  const create = requests.find((request) => request.method === "cron.job.create");
  assert.equal(create?.params.delete_after_run, true);
}

// 显式传 false 也按一次性强制为 true。
{
  const { ctx, requests } = makeContext();
  await command.action(
    ctx,
    'add name=once cron_expr="0 30 17 29 4 ? 2027" description="one shot" delete_after_run=false',
  );
  const create = requests.find((request) => request.method === "cron.job.create");
  assert.equal(create?.params.delete_after_run, true);
}

// 周期任务保持原样。
{
  const { ctx, requests } = makeContext();
  await command.action(ctx, 'add name=daily cron_expr="0 0 9 * * ? *" description="daily"');
  const create = requests.find((request) => request.method === "cron.job.create");
  assert.equal(create?.params.delete_after_run, false);
}

// 改排程为一次性时补上 delete_after_run，否则后端会把它重置为 false。
{
  const { ctx, requests } = makeContext();
  await command.action(ctx, 'update job-1 cron_expr="0 30 17 29 4 ? 2027"');
  const update = requests.find((request) => request.method === "cron.job.update");
  assert.equal(update?.params.patch.delete_after_run, true);
}

console.log("cron-command tests passed");
