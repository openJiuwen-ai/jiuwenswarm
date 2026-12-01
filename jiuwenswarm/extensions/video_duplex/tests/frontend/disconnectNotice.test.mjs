import assert from 'node:assert/strict';
import test from 'node:test';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const require = createRequire(new URL('../../../../channels/web/frontend/package.json', import.meta.url));
const { build } = require('esbuild');
const runtimePath = fileURLToPath(new URL('../../frontend/taskFullDuplexRuntimeStore.ts', import.meta.url));
const errorMessagePath = fileURLToPath(new URL('../../frontend/duplexErrorMessage.ts', import.meta.url));
const toastPath = fileURLToPath(new URL('../../../../channels/web/frontend/src/components/ui/Toast/toastStore.ts', import.meta.url));
const compiled = await build({
  stdin: { contents: `export * from ${JSON.stringify(runtimePath)}; export * from ${JSON.stringify(errorMessagePath)}; export * from ${JSON.stringify(toastPath)};`,
    resolveDir: fileURLToPath(new URL('../../../../channels/web/frontend/', import.meta.url)) },
  bundle: true, platform: 'node', format: 'esm', write: false,
  alias: { react: require.resolve('react') },
});
const { describeDuplexError, duplexErrorDetail, screenCaptureFailure, setTaskFullDuplexRuntimeError, setTaskFullDuplexRuntimeState, toastStore } =
  await import(`data:text/javascript;base64,${Buffer.from(compiled.outputFiles[0].text).toString('base64')}`);

test('screen capture diagnostics preserve native errors without assuming user cancellation', () => {
  const denied = screenCaptureFailure({ name: 'NotAllowedError', message: 'Permission denied by system' });
  assert.equal(denied.reasonKey, 'permissionOrCancel');
  assert.equal(denied.nativeMessage, 'Permission denied by system');
  assert.equal(denied.errorType, 'NotAllowedError');
  assert.equal(screenCaptureFailure(new DOMException('Capture aborted', 'AbortError')).reasonKey, 'aborted');
  assert.equal(screenCaptureFailure({ name: 'NotReadableError', message: 'Could not start video source' }).reasonKey, 'unreadable');
  assert.equal(screenCaptureFailure({ name: 'InvalidStateError', message: 'No user gesture' }).reasonKey, 'invalidState');
  assert.equal(screenCaptureFailure('capture failed').nativeMessage, 'capture failed');
  assert.equal(screenCaptureFailure(null).errorType, 'UnknownError');
});

test('duplex diagnostics retain protocol identifiers and describe partial failures', () => {
  const detail = duplexErrorDetail({ message: 'Invalid voice', code: 'invalid_parameter', type: 'invalid_request_error' },
    { stage: 'response.done', response_id: 'resp-42' });
  assert.match(detail, /Invalid voice.*code=invalid_parameter/);
  assert.match(detail, /type=invalid_request_error/);
  assert.match(detail, /response_id=resp-42/);
  assert.match(duplexErrorDetail(new TypeError('Invalid audio')), /Invalid audio.*type=TypeError/);
  assert.match(describeDuplexError('TTS 请求失败 (HTTP 400); voice=anna'), /本次语音播报未完成/);
  assert.doesNotMatch(describeDuplexError('TTS timeout'), /连接已中断/);
  assert.match(describeDuplexError('ASR ReadTimeout'), /本次语音识别未完成/);
  assert.match(describeDuplexError('工具调用失败：timeout', 'task'), /部分操作可能已经执行/);
});

test('duplex error uses the native persistent notice, survives idle and deduplicates repeats', () => {
  setTaskFullDuplexRuntimeError('quota exhausted');
  const notices = toastStore.getSnapshot();
  assert.equal(notices.length, 1);
  assert.match(notices[0].content, /原因：quota exhausted。结果：本次语音交互可能未完成。解决方式：请检查服务额度/);
  assert.equal(notices[0].durationMs, 0);
  assert.equal(notices[0].variant, 'error');
  setTaskFullDuplexRuntimeState('idle');
  setTaskFullDuplexRuntimeError('quota exhausted');
  assert.equal(toastStore.getSnapshot().length, 1);
});

test('duplex errors explain the actual cause, impact and next step', () => {
  const quota = describeDuplexError('insufficient_quota');
  assert.match(quota, /原因：insufficient_quota/);
  assert.match(quota, /结果：本次语音交互可能未完成/);
  assert.match(quota, /解决方式：请检查服务额度和限流状态/);

  const joyaiRateLimit = describeDuplexError('JoyAI 服务商限流 (429，每分钟 token 额度已用完): {"cause":"tokens limit for minute"}');
  assert.match(joyaiRateLimit, /结果：模型供应商额度已耗尽，本次请求被拒/);
  assert.match(joyaiRateLimit, /解决方式：JoyAI 服务商限流（429，每分钟 token 额度已用完），请稍后重试或提高供应商额度/);

  const missing = describeDuplexError('请配置 QWEN_OMNI_API_KEY');
  assert.match(missing, /结果：全双工会话无法正常启动或继续/);
  assert.match(missing, /解决方式：请在全双工设置中补全/);

  const task = describeDuplexError('Jiuwen Core Agent returned empty output', 'task');
  assert.match(task, /结果：本次任务未完成，无法使用任务结果/);
  assert.match(task, /解决方式：请重试；若再次失败，查看 Jiuwen Core Agent 的任务日志/);
  assert.equal(describeDuplexError(task, 'task'), task);

  const unsupported = describeDuplexError('Not supported');
  assert.match(unsupported, /结果：当前运行环境不支持该功能/);
  assert.doesNotMatch(unsupported, /服务日志/);
});


test('RPC errors retain request IDs and nested causes without dumping request payloads', () => {
  const error = Object.assign(new Error('请求超时'), {
    code: 'REQUEST_TIMEOUT', requestId: 'req-subscribe-42',
    payload: { error: { message: 'upstream busy', code: 'upstream_busy' }, api_key: 'private-test-value' },
  });
  const detail = duplexErrorDetail(error, { method: 'video.core.subscribe', action: 'start' });
  assert.match(detail, /请求超时；upstream busy/);
  assert.match(detail, /code=REQUEST_TIMEOUT/);
  assert.match(detail, /provider_code=upstream_busy/);
  assert.match(detail, /request_id=req-subscribe-42/);
  assert.doesNotMatch(detail, /private-test-value|\[object Object\]/);
  assert.match(duplexErrorDetail({ error: { message: 'Invalid voice', code: 'invalid_voice' } }),
    /Invalid voice.*code=invalid_voice/);
});

test('operation context explains the affected feature without inventing a disconnect or execution', () => {
  const timeout = duplexErrorDetail(Object.assign(new Error('请求超时'), {
    code: 'REQUEST_TIMEOUT', requestId: 'req-42',
  }));
  const subscription = describeDuplexError(timeout, 'receipt');
  assert.match(subscription, /Core 结果订阅未确认成功/);
  assert.match(subscription, /原聊天和任务卡片.*无需重新提交任务/);
  assert.match(subscription, /request_id=req-42/);
  assert.equal(describeDuplexError(subscription), subscription);
  assert.match(describeDuplexError(timeout, 'startup'), /本次全双工未能启动/);
  assert.match(describeDuplexError('WebSocket timeout'), /尚不能确认请求是否已执行/);
  assert.doesNotMatch(describeDuplexError('WebSocket timeout'), /结果：全双工连接已中断/);
  assert.match(describeDuplexError('连接已关闭 [code=WS_CLOSED]'), /结果：全双工连接已中断/);
  assert.match(describeDuplexError('getaddrinfo failed'), /服务地址解析失败/);
  assert.match(describeDuplexError('HTTP 401 unauthorized'), /认证或访问权限未通过/);
  assert.match(describeDuplexError('InternalError.Algo.ModelServingError'), /服务端处理请求失败/);
  assert.match(describeDuplexError('model does not support tools: not supported'), /模型是否支持该能力/);
  const rejected = describeDuplexError('千问返回了无效的工具调用：工具名或参数不符合约定，未提交此调用');
  assert.match(rejected, /参数校验时被拒绝，未提交执行/);
  assert.doesNotMatch(rejected, /部分操作可能已经执行/);
  assert.match(describeDuplexError('工具调用失败：请求超时', 'task'), /部分操作可能已经执行/);
});
