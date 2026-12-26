import assert from 'node:assert/strict';
import test from 'node:test';

import {
  retainBubblesArrivedDuringHistory,
} from '../node_modules/.cache/session-live/sessionLive.mjs';

const restoredHistory = (id, requestId) => ({
  id,
  role: 'user',
  content: '数到15',
  timestamp: '2026-12-09T06:00:00.000Z',
  outputOrder: requestId ? { requestId, sequence: 0 } : undefined,
});

const liveBubble = (id, inputRequestId) => ({
  id,
  role: 'user',
  content: '数到15',
  timestamp: '2026-12-09T06:00:01.000Z',
  inputRequestId,
});

test('worker 死亡恢复：活气泡与历史重建按 requestId 去重，不再 ×2', () => {
  const restored = [restoredHistory('req_r1:user', 'req_r1')];
  const current = [liveBubble('user-local-1', 'req_r1')];
  const merged = retainBubblesArrivedDuringHistory(
    restored,
    new Set(['older-1']),
    current,
    true,
  );
  assert.equal(merged.length, 1, '同一 requestId 的活气泡不得与历史重建并存');
  assert.equal(merged[0].id, 'req_r1:user');
});

test('历史侧 outputOrder 缺 requestId 时活气泡按原语义保留', () => {
  const restored = [restoredHistory('hist-1', null)];
  const current = [liveBubble('user-local-1', 'req_other')];
  const merged = retainBubblesArrivedDuringHistory(
    restored,
    new Set([]),
    current,
    true,
  );
  assert.equal(merged.length, 2, '无共同键的两个不同消息都要保留');
});

test('原语义保持：历史恢复期间新到达的气泡保留', () => {
  const restored = [restoredHistory('hist-1', 'req_old')];
  const current = [
    liveBubble('user-new', 'req_fresh'),
    restoredHistory('hist-1', 'req_old'),
  ];
  const merged = retainBubblesArrivedDuringHistory(
    restored,
    new Set([]),
    current,
    true,
  );
  assert.equal(merged.length, 2);
  assert.equal(merged[1].id, 'user-new');
});

test('原语义保持：恢复前已存在的 id 不保留；非 live 通道直接返回快照', () => {
  const restored = [restoredHistory('hist-1', 'req_old')];
  const current = [restoredHistory('hist-1', 'req_old')];
  const merged = retainBubblesArrivedDuringHistory(
    restored,
    new Set(['hist-1']),
    current,
    true,
  );
  assert.equal(merged.length, 1);
  const snapshot = retainBubblesArrivedDuringHistory(
    restored,
    new Set([]),
    [liveBubble('user-x', 'req_y')],
    false,
  );
  assert.equal(snapshot, restored, '非 live 直接返回快照本身');
});
