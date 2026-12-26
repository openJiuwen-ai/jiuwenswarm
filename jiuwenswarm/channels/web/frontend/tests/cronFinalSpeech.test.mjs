import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'vite';

const vite = await createServer({
  configFile: false,
  cacheDir: 'node_modules/.cache/cron-final-speech/vite',
  server: { middlewareMode: true, hmr: false, watch: null },
  define: {
    'import.meta.env.DEV': false,
    'import.meta.env.VITE_JIUWENSWARM_EDITION': JSON.stringify('personal'),
  },
});
let shouldSpeakCronFinal;
try {
  ({ shouldSpeakCronFinal } = await vite.ssrLoadModule('/src/features/cron/cronUnreadFallback.ts'));
} finally {
  await vite.close();
}

test('non-cron final is spoken', () => {
  assert.equal(shouldSpeakCronFinal(undefined), true);
  assert.equal(shouldSpeakCronFinal(null), true);
});

test('cron success/missing status final is spoken', () => {
  assert.equal(shouldSpeakCronFinal({ is_placeholder: false, status: 'succeeded' }), true);
  assert.equal(shouldSpeakCronFinal({ is_placeholder: false }), true);
  assert.equal(shouldSpeakCronFinal({ is_placeholder: false, status: '' }), true);
});

test('cron failed final is not spoken', () => {
  assert.equal(shouldSpeakCronFinal({ is_placeholder: false, status: 'failed' }), false);
  assert.equal(shouldSpeakCronFinal({ is_placeholder: false, status: ' FAILED ' }), false);
});

test('cron skipped final is not spoken', () => {
  // skipped 是 CRON_TERMINAL_STATUSES 里的终态，其 final 也可能是占位/说明文本。
  assert.equal(shouldSpeakCronFinal({ is_placeholder: false, status: 'skipped' }), false);
  assert.equal(shouldSpeakCronFinal({ is_placeholder: false, status: ' SKIPPED ' }), false);
});

test('non-terminal cron status final is not spoken', () => {
  assert.equal(shouldSpeakCronFinal({ is_placeholder: false, status: 'running' }), false);
  assert.equal(shouldSpeakCronFinal({ is_placeholder: false, status: 'awaiting_approval' }), false);
});

test('cron placeholder final is not spoken', () => {
  assert.equal(shouldSpeakCronFinal({ is_placeholder: true, status: 'succeeded' }), false);
  assert.equal(shouldSpeakCronFinal({ is_placeholder: true }), false);
});
