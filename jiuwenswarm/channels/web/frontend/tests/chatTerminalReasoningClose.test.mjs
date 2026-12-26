import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

// useWebSocket 挂载依赖面太大（webClient/路由/App 上下文），无法在单测里实例化。
// 沿用 contextUsage.test.mjs 的源码锚定模式：把「终态处理器必须收口思考段」
// 钉成源码不变量，防止后续改动静默弄丢 closeReasoning 调用。
// 背景（B_20261119_1013_chat-terminal-reasoning-close）：chat.error 只关
// thinking 不封思考段，GATEWAY_FORWARD_FAILED 等错误后「思考中…」永久转圈。

const source = readFileSync(new URL('../src/hooks/useWebSocket.ts', import.meta.url), 'utf8');

function handlerBlock(eventName) {
  const marker = `webClient.on('${eventName}'`;
  const start = source.indexOf(marker);
  assert.ok(start >= 0, `handler for ${eventName} must exist`);
  const next = source.indexOf("webClient.on(", start + marker.length);
  return source.slice(start, next === -1 ? source.length : next);
}

test('chat.error 终态处理器收口思考段（防「思考中…」永久转圈）', () => {
  const block = handlerBlock('chat.error');
  assert.ok(
    block.includes('closeReasoning(sessionId, {'),
    'chat.error must close the reasoning segment: it is a turn-terminal event and ' +
    'GATEWAY_FORWARD_FAILED may never be followed by processing_status(false)',
  );
  assert.ok(
    block.includes('eventTimestampMs(payload)'),
    'closure timestamp must come from the event payload',
  );
  // 收口要在 setThinking(false) 之后、错误消息组装之前（覆盖 heartbeat 等提前 return 的分支）
  const setThinking = block.indexOf('setThinking(sessionId, false)');
  const close = block.indexOf('closeReasoning(sessionId, {');
  assert.ok(setThinking >= 0 && close > setThinking, 'closeReasoning must follow setThinking(false)');
});

test('chat.final 结束展示段并收口思考段，不改变执行状态', () => {
  const block = handlerBlock('chat.final');
  assert.ok(
    block.includes('closeReasoning(sessionId, {'),
    'chat.final must close the reasoning segment when it was left open',
  );
});

test('harness.session_finished 终态处理器收口思考段', () => {
  const block = handlerBlock('harness.session_finished');
  assert.ok(
    block.includes('closeReasoning(sessionId, {'),
    'harness.session_finished must close the reasoning segment',
  );
});

test('chat.error 只记录错误并收口展示，不修改会话忙碌位', () => {
  const block = handlerBlock('chat.error');
  // 拆除阶段的新契约（D-20261207-1057 边界二 / F_20261207_1601）：chat.error 是
  // 错误展示与思考段收口事件，不是执行终态。忙碌位只能由带 revision 的权威
  // 状态帧与快照推进；旧代偿「错误路径本地灭灯」已删除，丢帧场景由恢复查询
  // 返回的持久投影承接（webClientRuntimeAck 的版本化恢复用例覆盖）。
  assert.ok(
    !block.includes('setProcessing(sessionId, false)'),
    'chat.error must not reset the busy bit: only committed state frames and snapshots own it',
  );
  assert.ok(
    block.includes('closeReasoning(sessionId, {'),
    'chat.error must still close the reasoning segment on the ordinary error display path',
  );
});
