import assert from 'node:assert/strict';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { build } from 'esbuild';

const root = fileURLToPath(new URL('../../', import.meta.url));
const { outputFiles } = await build({
  absWorkingDir: root,
  stdin: {
    contents: "export * from '@/features/designer/designerMediaSettings'; export * from '@/features/designer/designerRunView';",
    resolveDir: root,
  },
  alias: { '@': root + 'src' },
  platform: 'node',
  format: 'esm',
  bundle: true,
  write: false,
});
const { effectiveVideoDuration, designerErrorMessage } = await import(
  'data:text/javascript;base64,' + Buffer.from(outputFiles[0].contents).toString('base64')
);

test('manual and stored durations use only the configured steps', () => {
  const caps = { video: { min_sec: 4, max_sec: 8, supported_durations: [4, 6, 8] } };
  assert.equal(effectiveVideoDuration('n_clip_1', 5, caps), 4);
  assert.equal(effectiveVideoDuration('n_clip_1', 6, caps), 6);
  assert.equal(effectiveVideoDuration('n_clip_1', null, { ...caps, video_durations: { n_clip_1: 7 } }), 6);
});

test('privacy errors name the packed image and omit provider diagnostics in both languages', () => {
  const error = "InputImageSensitiveContentDetected.PrivacyInformation: 'content[2]' may contain real person. Request-id: private. Reference image 2: Maya, Leon.";
  for (const language of ['zh-CN', 'en']) {
    const message = designerErrorMessage(error, language);
    assert.ok(message.endsWith('2 (Maya, Leon)'));
    assert.ok(!message.includes('private') && !message.includes('content[2]'));
    assert.equal(designerErrorMessage('timeout', language), 'timeout');
  }
  assert.ok(designerErrorMessage(error, 'zh').includes('参考图'));
  assert.ok(designerErrorMessage('DataInspectionFailed', 'en').includes('content review'));
});

test('provider index fallback ignores unsafe labels and invalid reference numbers', () => {
  const warning = 'may contain a REAL person content[14]';
  for (const suffix of ['3e4: wrong.', '2: first\nsecond.', '7: ' + 'a'.repeat(161) + '.']) {
    const result = designerErrorMessage(warning + ' Reference image ' + suffix, 'en');
    assert.ok(result.endsWith('Reference image 14'));
  }
  assert.ok(designerErrorMessage('DATA_INSPECTION_FAILED', 'en').includes('content review'));
});
