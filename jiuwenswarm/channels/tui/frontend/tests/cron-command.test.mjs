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
          return { job: { id: "job-1", enabled: true, expired: false, ...params.patch } };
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

// 7 is not a croniter DOW value and must be rejected locally in both formats.
for (const cronExpr of ["0 0 9 ? * 7 *", "0 9 * * 7"]) {
  const { ctx, items, requests } = makeContext();
  await command.action(ctx, `add name=invalid cron_expr="${cronExpr}" description="weekly reminder"`);
  assert.equal(requests.length, 0);
  assert.equal(items.length, 1);
  assert.equal(items[0].kind, "error");
  assert.match(items[0].content, /dow\(0-6; 0=Sun\) 字段无效/);
}

{
  const { ctx, items, requests } = makeContext();
  await command.action(ctx, 'add name=xiaoyi cron_expr="0 9 * * *" description="reminder" targets=xiaoyi');
  assert.equal(requests.length, 0);
  assert.equal(items.length, 1);
  assert.equal(items[0].kind, "error");
  assert.match(items[0].content, /Invalid target channel: "xiaoyi"/);
}

// key=value text inside a quoted description is part of the value, not an
// extra argument. issue #7280: description="Check status=done in the report".
for (const [rawDescription, expected] of [
  ["Check status=done in the report", "Check status=done in the report"],
  ["report note=hello", "report note=hello"],
  ["Check 'status=done' in the report", "Check 'status=done' in the report"],
  ["C:\\logs\\", "C:\\logs\\"],
]) {
  const { ctx, items, requests } = makeContext();
  await command.action(
    ctx,
    `add name=alarm cron_expr="0 9 * * *" description="${rawDescription}"`,
  );
  const create = requests.find((request) => request.method === "cron.job.create");
  assert.ok(create, `expected cron.job.create for description ${rawDescription}`);
  assert.equal(create.params.description, expected);
  assert.equal(create.params.name, "alarm");
  assert.equal(items.at(-1)?.kind, "info");
}

// A quoted value that looks like an allowed field must not shadow the real
// argument that follows it.
{
  const { ctx, items, requests } = makeContext();
  await command.action(
    ctx,
    'add name=alarm cron_expr="0 9 * * *" description="send targets=feishu now" targets=web',
  );
  const create = requests.find((request) => request.method === "cron.job.create");
  assert.ok(create);
  assert.equal(create.params.description, "send targets=feishu now");
  assert.equal(create.params.targets, "web");
  assert.equal(items.at(-1)?.kind, "info");
}

// Empty quoted values are still empty, not replaced by text inside quotes.
{
  const { ctx, items, requests } = makeContext();
  await command.action(ctx, 'add name=alarm cron_expr="0 9 * * *" description=""');
  assert.equal(requests.length, 0);
  assert.equal(items.length, 1);
  assert.equal(items[0].kind, "error");
  assert.match(items[0].content, /缺少必填字段: description/);
}

// An unterminated quoted value falls back to the rest of the token without
// writing the opening quote into the field.
{
  const { ctx, items, requests } = makeContext();
  await command.action(ctx, 'add name=alarm cron_expr="0 9 * * *" description="unterminated');
  const create = requests.find((request) => request.method === "cron.job.create");
  assert.ok(create);
  assert.equal(create.params.description, "unterminated");
  assert.equal(items.at(-1)?.kind, "info");
}

// Standalone quoted tokens that are not assignments are ignored, including
// key=value text inside them.
{
  const { ctx, items, requests } = makeContext();
  await command.action(
    ctx,
    'add name=alarm cron_expr="0 9 * * *" description="ok" "status=done"',
  );
  const create = requests.find((request) => request.method === "cron.job.create");
  assert.ok(create);
  assert.equal(create.params.description, "ok");
  assert.equal(items.at(-1)?.kind, "info");
}

// The update path shares the same parser.
{
  const { ctx, items, requests } = makeContext();
  await command.action(ctx, 'update job-1 description="Check status=done in the report"');
  const update = requests.find((request) => request.method === "cron.job.update");
  assert.ok(update);
  assert.equal(update.params.patch.description, "Check status=done in the report");
  assert.equal(Object.keys(update.params.patch).length, 1);
  assert.equal(items.at(-1)?.kind, "info");
}

console.log("cron-command tests passed");
