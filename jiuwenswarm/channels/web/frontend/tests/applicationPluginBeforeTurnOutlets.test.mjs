import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const builtPath = path.resolve(
  __dirname,
  '../node_modules/.cache/application-plugin-before-turn/taskHooks.mjs',
);
const sourcePath = path.resolve(
  __dirname,
  '../src/applicationPlugins/taskHooks.ts',
);
const targetModule = fs.existsSync(builtPath) ? builtPath : sourcePath;

const {
  clearApplicationPluginTaskHooks,
  listRegisteredApplicationPluginTaskHooks,
  registerApplicationPluginTaskHooks,
  runApplicationPluginBeforeChatSend,
  runApplicationPluginBeforeTurn,
} = await import(pathToFileURL(targetModule).href);

test('runs bundled and dynamically registered beforeTurn hooks and propagates errors fail-closed', async () => {
  clearApplicationPluginTaskHooks();
  const seen = [];

  const disposeA = registerApplicationPluginTaskHooks({
    pluginId: 'demo-plugin-a',
    async beforeTurn(ctx) {
      seen.push(`dynamic:${ctx.sessionId}:${Boolean(ctx.newSession)}`);
    },
    async beforeChatSend(sessionId) {
      seen.push(`chatSend:${sessionId}`);
    },
  });

  await runApplicationPluginBeforeTurn(
    { sessionId: 'sess-1', newSession: true },
    [
      async ctx => {
        seen.push(`bundled:${ctx.sessionId}:${Boolean(ctx.newSession)}`);
      },
    ],
  );
  await runApplicationPluginBeforeChatSend('sess-1', [
    async sid => {
      seen.push(`bundledSend:${sid}`);
    },
  ]);

  assert.deepEqual(seen, [
    'bundled:sess-1:true',
    'dynamic:sess-1:true',
    'bundledSend:sess-1',
    'chatSend:sess-1',
  ]);

  // Empty sessionId is a safe no-op.
  seen.length = 0;
  await runApplicationPluginBeforeTurn({ sessionId: '' });
  assert.deepEqual(seen, []);

  // Rejecting hook aborts dispatch fail-closed.
  const disposeB = registerApplicationPluginTaskHooks({
    pluginId: 'demo-plugin-b',
    async beforeTurn() {
      throw new Error('persist failed');
    },
  });
  await assert.rejects(
    () => runApplicationPluginBeforeTurn({ sessionId: 'sess-1' }),
    /persist failed/,
  );

  // Disposers only remove their own registration.
  disposeA();
  disposeB();
  assert.equal(listRegisteredApplicationPluginTaskHooks().length, 0);
});

test('rejects hook registration with empty pluginId and replaces by pluginId', () => {
  clearApplicationPluginTaskHooks();
  assert.throws(
    () => registerApplicationPluginTaskHooks({ pluginId: '   ' }),
    /non-empty pluginId/,
  );

  const disposeOld = registerApplicationPluginTaskHooks({ pluginId: 'demo' });
  const disposeNew = registerApplicationPluginTaskHooks({ pluginId: 'demo' });
  // Stale disposer must not remove the replacement registration.
  disposeOld();
  assert.equal(listRegisteredApplicationPluginTaskHooks().length, 1);
  disposeNew();
  assert.equal(listRegisteredApplicationPluginTaskHooks().length, 0);
});
