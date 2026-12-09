import assert from 'node:assert/strict';
import test from 'node:test';

import { resolveMediaPromptForToolbar } from '../node_modules/.cache/designer-music-prompt/mediaNodeConfig.mjs';

const manualMusic =
  'User-added music agent. Use tools call_model, read_upstream, call_music_model. Respect film-wide style_lock, spatial_lock, and costume/identity locks.';
const aiMusic = 'Compose ONE BGM bed for the full concatenated film.';
const imageTask =
  'User-added image agent. Use tools call_model, read_upstream, call_image_model.';
const videoTask =
  'User-added video agent. Use tools call_model, read_upstream, call_video_model.';
const composeTask = '使用 ffmpeg_compose 工具，按镜头顺序把各片段拼接成一个真实、非空的 .mp4 文件。';

test('music pipeline does not show director_task in the toolbar prompt', () => {
  assert.equal(
    resolveMediaPromptForToolbar({ pipeline: 'music', role: 'audio', director_task: manualMusic }),
    '',
  );
  assert.equal(
    resolveMediaPromptForToolbar({ pipeline: 'music', role: 'audio', director_task: aiMusic }),
    '',
  );
});

test('music pipeline still shows a real prompt ahead of director_task', () => {
  assert.equal(
    resolveMediaPromptForToolbar({
      pipeline: 'music',
      prompt: '轻快的钢琴',
      director_task: manualMusic,
    }),
    '轻快的钢琴',
  );
});

test('image, video and compose still fall back to director_task', () => {
  assert.equal(resolveMediaPromptForToolbar({ role: 'image', director_task: imageTask }), imageTask);
  assert.equal(resolveMediaPromptForToolbar({ role: 'video', director_task: videoTask }), videoTask);
  assert.equal(
    resolveMediaPromptForToolbar({ pipeline: 'compose', role: 'video', director_task: composeTask }),
    composeTask,
  );
});
