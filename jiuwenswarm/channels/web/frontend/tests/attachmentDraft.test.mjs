import assert from 'node:assert/strict';
import test from 'node:test';

import {
  buildAttachmentDedupKey,
  findAttachmentByDedupKey,
  splitDuplicateAttachments,
} from '../node_modules/.cache/attachment-draft/utils/attachmentDedup.js';
import {
  createAttachmentDraftStore,
} from '../node_modules/.cache/attachment-draft/components/ChatPanel/attachmentDraftStore.js';

function makeDraft(overrides = {}) {
  return {
    id: overrides.id ?? 'd1',
    kind: 'document',
    filename: 'report.pdf',
    mimeType: 'application/pdf',
    size: 1024,
    status: 'ready',
    ...overrides,
  };
}

test('dedup key normalizes filename and prefers lastModified', () => {
  const key = buildAttachmentDedupKey({
    filename: '  Report.PDF ',
    size: 1024,
    lastModified: 1700000000000,
    localPath: 'C:\\tmp\\report.pdf',
  });
  assert.equal(key, 'name:report.pdf|size:1024|mtime:1700000000000');
});

test('dedup key falls back to normalized local path without lastModified', () => {
  const key = buildAttachmentDedupKey({
    filename: 'report.pdf',
    size: 1024,
    localPath: 'C:\\Users\\\\A\\Docs\\Report.pdf',
  });
  assert.equal(key, 'name:report.pdf|size:1024|path:c:/users/a/docs/report.pdf');
});

test('dedup key keeps name and size when neither mtime nor path is available', () => {
  assert.equal(
    buildAttachmentDedupKey({ filename: 'report.pdf', size: 2048 }),
    'name:report.pdf|size:2048',
  );
});

test('findAttachmentByDedupKey matches same file with different casing', () => {
  const existing = [makeDraft({ filename: 'Report.PDF', size: 1024, lastModified: 7 })];
  const matched = findAttachmentByDedupKey(existing, {
    filename: 'report.pdf',
    size: 1024,
    lastModified: 7,
  });
  assert.equal(matched, existing[0]);
  assert.equal(
    findAttachmentByDedupKey(existing, { filename: 'report.pdf', size: 1024, lastModified: 8 }),
    undefined,
  );
});

test('splitDuplicateAttachments rejects existing and in-batch duplicates', () => {
  const existing = [makeDraft({ filename: 'a.pdf', size: 10, lastModified: 1 })];
  const incoming = [
    { filename: 'a.pdf', size: 10, lastModified: 1 },
    { filename: 'b.pdf', size: 10, lastModified: 2 },
    { filename: 'b.pdf', size: 10, lastModified: 2 },
    { filename: 'b.pdf', size: 11, lastModified: 2 },
  ];
  const { accepted, duplicates } = splitDuplicateAttachments(existing, incoming);
  assert.deepEqual(
    accepted.map((item) => `${item.filename}:${item.size}`),
    ['b.pdf:10', 'b.pdf:11'],
  );
  assert.equal(duplicates.length, 2);
});

test('splitDuplicateAttachments treats path-picked files by local path', () => {
  const existing = [makeDraft({ filename: 'a.pdf', size: 10, localPath: 'C:\\tmp\\a.pdf' })];
  const incoming = [
    { filename: 'a.pdf', size: 10, localPath: 'c:/tmp/a.pdf' },
    { filename: 'a.pdf', size: 10, localPath: 'c:/tmp/other/a.pdf' },
  ];
  const { accepted, duplicates } = splitDuplicateAttachments(existing, incoming);
  assert.equal(accepted.length, 1);
  assert.equal(accepted[0].localPath, 'c:/tmp/other/a.pdf');
  assert.equal(duplicates.length, 1);
});

test('draft store isolates drafts per session and keeps a stable empty list', () => {
  const store = createAttachmentDraftStore();
  const empty = store.getAttachments('s1');
  assert.equal(store.getAttachments('s2'), empty);

  const draft = makeDraft({ id: 'a1' });
  store.setAttachments('s1', (prev) => [...prev, draft]);

  assert.deepEqual(store.getAttachments('s1'), [draft]);
  assert.equal(store.getAttachments('s2'), empty);

  store.setAttachments('s1', []);
  assert.equal(store.getAttachments('s1'), empty);
});

test('draft store notifies subscribers and survives InputArea remount', () => {
  const store = createAttachmentDraftStore();
  let notifications = 0;
  const unsubscribe = store.subscribe(() => {
    notifications += 1;
  });

  const draft = makeDraft({ id: 'a1', status: 'uploading' });
  store.setAttachments('s1', [draft]);
  assert.equal(notifications, 1);

  // 上传完成回调只依赖 sessionId 写回 store；组件重挂后仍能读到同一草稿。
  store.setAttachments('s1', (prev) =>
    prev.map((item) => (item.id === 'a1' ? { ...item, status: 'ready' } : item)),
  );
  assert.equal(notifications, 2);
  assert.equal(store.getAttachments('s1')[0].status, 'ready');

  // 返回同一数组时不更新、不通知。
  store.setAttachments('s1', (prev) => prev);
  assert.equal(notifications, 2);

  unsubscribe();
  store.setAttachments('s1', []);
  assert.equal(notifications, 2);
});
