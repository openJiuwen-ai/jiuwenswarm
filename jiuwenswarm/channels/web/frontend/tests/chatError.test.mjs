import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import i18next from 'i18next';
import { createServer } from 'vite';

const vite = await createServer({
  configFile: false,
  cacheDir: 'node_modules/.cache/chat-error/vite',
  server: { middlewareMode: true, hmr: false, watch: null },
});
let describeChatError;
let describeFreeModelQuotaError;
let isFinishedTurnWorkerLifecycleError;
try {
  ({ describeChatError, describeFreeModelQuotaError, isFinishedTurnWorkerLifecycleError } = await vite.ssrLoadModule(
    '/src/features/free-models/chatError.ts',
  ));
} finally {
  await vite.close();
}

const t = (key) => `<${key}>`;
const RAW = "[181001] model call failed: Error code: 401 - {'error_code': 'APIG.0305'}";

test('upstream free-model failures show actionable guidance without raw diagnostics', () => {
  for (const [code, key] of [
    ['login_required', 'auth.huawei.modelError.loginRequired'],
    ['quota_exhausted', 'auth.huawei.quota.exhaustedHint'],
    ['rate_limited', 'auth.huawei.modelError.rateLimited'],
    ['free_model_unavailable', 'auth.huawei.modelError.unavailable'],
  ]) {
    assert.equal(describeChatError({ code, upstream: true }, RAW, t), `<${key}>`);
  }
});

test('precheck login_required already reads well and is not wrapped', () => {
  const precheck = '该模型需要登录华为账号后使用（未登录或登录已过期），请登录后重试';
  assert.equal(describeChatError({ code: 'login_required' }, precheck, t), precheck);
});

test('model_not_configured is replaced by the setup guidance', () => {
  assert.equal(describeChatError({ code: 'model_not_configured' }, 'x', t), '<chat.modelNotConfigured>');
});

test('supplemental delivery failure explains that the original task and supplement are incomplete', () => {
  assert.equal(
    describeChatError({ code: 'SESSION_INPUT_DELIVERY_FAILED' }, 'private reconciliation diagnostics', t),
    '<chat.steerDeliveryFailed>',
  );
});

test('detail_key is localized even when the raw message is English', () => {
  assert.equal(
    describeChatError(
      {
        detail_key: 'teams.errors.teamMigrationLinkedPathUnsupported',
        error: 'linked Team migration path is not supported: C:/temp/link',
      },
      'linked Team migration path is not supported: C:/temp/link',
      t,
    ),
    '<teams.errors.teamMigrationLinkedPathUnsupported>',
  );
});

test('chat parameter rejection displays the backend reason in both locales', async () => {
  for (const [language, expected] of [
    ['zh', '扩展拒绝了本次聊天请求：EXAMPLE_REPORT_INVALID_COUNT'],
    ['en', 'An extension rejected this chat request: EXAMPLE_REPORT_INVALID_COUNT'],
  ]) {
    const translation = i18next.createInstance();
    const locale = JSON.parse(readFileSync(new URL(`../src/i18n/locales/${language}.json`, import.meta.url), 'utf8'));
    await translation.init({
      lng: language,
      resources: { [language]: { translation: locale } },
    });
    assert.equal(
      describeChatError(
        {
          code: 'CHAT_PARAMS_DENIED',
          detail_key: 'chatParams.denied',
          detail_params: { reason: 'EXAMPLE_REPORT_INVALID_COUNT' },
        },
        'EXAMPLE_REPORT_INVALID_COUNT',
        translation.t.bind(translation),
      ),
      expected,
    );
  }
});

test('invalid detail_params do not become translation options', () => {
  for (const detailParams of [undefined, null, [], 'reason', 1]) {
    const translate = (key, params) => {
      assert.equal(params, undefined);
      return `<${key}>`;
    };
    assert.equal(
      describeChatError({ detail_key: 'chatParams.invalid', detail_params: detailParams }, RAW, translate),
      '<chatParams.invalid>',
    );
  }
});

test('only model output truncation gets the output limit guidance', () => {
  for (const reason of ['length', 'max_tokens']) {
    const summary =
      `model hit its output limit (finish_reason=${reason}, output_tokens=8192) ` +
      'before completing the response';
    for (const prefix of ['', '[181001] model call failed, reason: ', '[181001] 模型调用失败，原因: ']) {
      assert.equal(describeChatError({}, prefix + summary, t), '<chat.modelOutputLimit>');
    }
    assert.equal(describeChatError({ message: summary }, 'Task failed', t), '<chat.modelOutputLimit>');
  }
  for (const raw of [
    'model hit its output limit (finish_reason=error, output_tokens=256)',
    'tool failed: model hit its output limit (finish_reason=length, output_tokens=256)',
    '[181001] model call failed, reason: connection timed out',
    '[181001] model call failed, reason: invalid max_tokens parameter',
    '[181001] model call failed, reason: model hit its output limit (finish_reason=error, output_tokens=256)',
    '[181001] 模型调用失败，原因: connection timed out',
    '[181001] 模型调用失败，原因: model hit its output limit (finish_reason=error, output_tokens=256)',
  ]) {
    assert.equal(describeChatError({}, raw, t), raw);
  }
});

test('sse outbound overflow uses the reload guidance', () => {
  assert.equal(
    describeChatError({ code: 'SSE_OUTBOUND_OVERFLOW' }, 'SSE outbound queue overflow', t),
    '<chat.sseOutboundOverflow>',
  );
});

test('errors without a known code are shown as-is', () => {
  assert.equal(describeChatError({}, RAW, t), RAW);
  assert.equal(describeChatError({ code: 'something_else', upstream: true }, RAW, t), RAW);
});

test('quota exhaustion only overrides the generic free-model failure', () => {
  for (const raw of [
    "Error code: 402 - {'error_code': 'APIG.0305', 'message': 'insufficient_quota'}",
    'Error code: 402 - amount due',
    'HTTP 402, HTML error page',
    'status code 402',
    '免费积分已用完，请改用已配置的模型',
    '当前额度已耗尽',
    'You exceeded your current quota, please check your plan and billing details.',
  ]) {
    assert.equal(
      describeChatError({ code: 'free_model_unavailable', upstream: true }, raw, t),
      '<auth.huawei.quota.exhaustedHint>',
    );
  }
  // No code / unknown code must keep the original text: self-configured providers also return
  // insufficient_quota for their own billing, where the free-credit hint is wrong.
  const quotaError = 'insufficient_quota';
  assert.equal(describeChatError({}, quotaError, t), quotaError);
  assert.equal(describeChatError({ code: 'AGENT_SERVER_ERROR' }, quotaError, t), quotaError);
  // Self-configured OpenAI/DeepSeek keys report their own billing failures without a code.
  const selfConfigured = "Error code: 429 - {'error': {'type': 'insufficient_quota'}}";
  assert.equal(describeChatError({}, selfConfigured, t), selfConfigured);
});

test('confirmed exhaustion includes the upcoming reset or the known refresh cadence', () => {
  const translate = (key, params) => [key, ...Object.values(params ?? {})].join(' ');
  const expired = new Date(Date.now() - 60_000).toISOString();
  const future = new Date(Date.now() + 60_000).toISOString();
  assert.equal(describeFreeModelQuotaError(translate), 'auth.huawei.quota.exhaustedHint');
  assert.equal(
    describeFreeModelQuotaError(translate, { exhausted: true, reset_at: expired }),
    'auth.huawei.quota.exhaustedHint',
  );
  assert.match(
    describeFreeModelQuotaError(translate, { exhausted: true, reset_at: future }),
    /^auth\.huawei\.quota\.exhaustedUntil .+$/,
  );
  assert.equal(
    describeFreeModelQuotaError(translate, { exhausted: true, reset_period: '7d' }),
    'auth.huawei.quota.exhaustedHint auth.huawei.quota.resetWeeklyPlain',
  );
});

test('daily exhaustion uses natural Chinese and English when only the period is known', async () => {
  for (const [locale, cadence] of [['zh', '每天刷新一次积分'], ['en', 'Credits refresh daily.']]) {
    const translation = i18next.createInstance();
    const messages = JSON.parse(readFileSync(new URL(`../src/i18n/locales/${locale}.json`, import.meta.url), 'utf8'));
    await translation.init({ lng: locale, resources: { [locale]: { translation: messages } } });
    const hint = translation.t('auth.huawei.quota.exhaustedHint');
    const expired = new Date(Date.now() - 60_000).toISOString();
    for (const reset_at of [undefined, expired]) {
      const quota = { exhausted: true, reset_period: '1d', reset_at };
      assert.equal(describeFreeModelQuotaError(translation.t.bind(translation), quota, locale), `${hint} ${cadence}`);
    }
  }
});

test('model endpoint errors point to the right configuration or support path', () => {
  const raw = '[181001] model call failed, reason: HTTP 405, HTML error page "Example Domain"';
  assert.equal(
    describeChatError({ code: 'free_model_endpoint_error' }, raw, t),
    '<auth.huawei.modelError.endpointError>',
  );
  assert.equal(describeChatError({}, raw, t), '<chat.modelEndpointMethodNotAllowed>');
  assert.equal(describeChatError({}, 'HTTP 405, HTML error page in a tool download', t),
    'HTTP 405, HTML error page in a tool download');
});

test('free-credit hint requires the upstream marker of a login/free-model session', () => {
  // `upstream` is only set by `_annotate_model_error` after classifying a login (free) model
  // session; payloads without it must keep the generic service-unavailable guidance.
  assert.equal(
    describeChatError({ code: 'free_model_unavailable' }, 'insufficient_quota', t),
    '<auth.huawei.modelError.unavailable>',
  );
  assert.equal(
    describeChatError({ code: 'free_model_unavailable', upstream: true }, 'insufficient_quota', t),
    '<auth.huawei.quota.exhaustedHint>',
  );
});

test('non-exhaustion wording keeps the generic free-model failure', () => {
  for (const raw of [
    'quota exceeded per minute, please retry later',
    'request id 4020 failed',
    'error 402 from proxy',
    'concurrent request limit exceeded',
    // 402 without status-code context is a timeout/token count, not an HTTP status.
    'request timed out after 402 seconds',
    'truncated 402 tokens in response',
    'retried 402 times before giving up',
    'context length 402 tokens exceeds limit',
  ]) {
    assert.equal(
      describeChatError({ code: 'free_model_unavailable', upstream: true }, raw, t),
      '<auth.huawei.modelError.unavailable>',
    );
  }
});

test('quota wording in explicitly classified errors keeps the original classification', () => {
  assert.equal(
    describeChatError({ code: 'rate_limited', upstream: true }, 'quota exhausted', t),
    '<auth.huawei.modelError.rateLimited>',
  );
});

test('ambiguous model-selection errors gain actionable guidance', () => {
  // 回归：重名模型触发 "ambiguous legacy model name" 时，报错要告诉用户
  // 怎么修（会话重选模型 / 编辑任务重选或重建），而不是只给技术文案。
  const cronFailure = '[cron] 任务执行失败: ambiguous legacy model name; select a stable model_id';
  assert.equal(
    describeChatError({}, cronFailure, t),
    `${cronFailure}\n<chat.modelNameAmbiguousHint>`,
  );
  const streamFailure = { code: 'AGENT_SERVER_ERROR' };
  assert.equal(
    describeChatError(streamFailure, 'ambiguous legacy model name; select a stable model_id', t),
    'ambiguous legacy model name; select a stable model_id\n<chat.modelNameAmbiguousHint>',
  );
});

test('worker lifecycle close after a delivered final is not a task error', () => {
  // #6373：任务正常收尾后常驻 worker 关闭只是 INFO 级生命周期事件，
  // 已交过整轮 final 且该轮不再处理的请求不能再追加"错误: runtime worker closed"。
  const finalized = new Set(['req-1']);
  const idle = { isProcessing: false };
  for (const code of ['WORKER_CLOSED', 'WORKER_UNSTABLE']) {
    assert.equal(isFinishedTurnWorkerLifecycleError({ code }, 'req-1', finalized, idle), true);
  }
  // 同一轮中途崩溃没有 final，仍必须报错。
  assert.equal(isFinishedTurnWorkerLifecycleError({ code: 'WORKER_CLOSED' }, 'req-2', finalized, idle), false);
  assert.equal(isFinishedTurnWorkerLifecycleError({ code: 'WORKER_CLOSED' }, undefined, finalized, idle), false);
  // 其它错误码即使已有 final 也不能被吞掉。
  assert.equal(isFinishedTurnWorkerLifecycleError({ code: 'INTERNAL_ERROR' }, 'req-1', finalized, idle), false);
});

test('worker lifecycle close while the same request is still running stays a task error', () => {
  // 复核意见：中间段 final（Goal 续跑、团队多轮）之后 worker 真正崩溃时，
  // 该请求仍是会话正在处理的一轮，必须让用户看到半截回答伴随的失败。
  const finalized = new Set(['req-1']);
  assert.equal(
    isFinishedTurnWorkerLifecycleError(
      { code: 'WORKER_CLOSED' }, 'req-1', finalized,
      { isProcessing: true, processingRequestId: 'req-1' },
    ),
    false,
  );
  // 新一轮已在处理别的请求：上一轮收尾后的回收仍按生命周期事件忽略。
  assert.equal(
    isFinishedTurnWorkerLifecycleError(
      { code: 'WORKER_CLOSED' }, 'req-1', finalized,
      { isProcessing: true, processingRequestId: 'req-2' },
    ),
    true,
  );
  // 恢复出的处理态没有 request_id 时，不把它当成该请求仍在运行。
  assert.equal(
    isFinishedTurnWorkerLifecycleError(
      { code: 'WORKER_CLOSED' }, 'req-1', finalized,
      { isProcessing: true },
    ),
    true,
  );
});

test('JEV configuration errors point selected groups to the connection settings', () => {
  assert.equal(describeChatError({ code: 'JEV_CONFIGURATION_REQUIRED' }, 'configure JEV', t),
    '<chat.modelSelector.jevConfigurationRequired>');
});

test('a model failure can replace a placeholder without exposing provider credentials', () => {
  const reason = '[181001] model call failed, reason: upstream busy';
  const message = reason + ' Authorization: Bearer private';
  assert.equal(describeChatError({ message }, 'Runtime execution failed', t), reason);
  assert.equal(describeChatError({ detail: { message } }, '未知错误', t), reason);
  assert.equal(describeChatError({ message }, 'Session expired', t), 'Session expired');
});

test('non-model diagnostics and missing reasons keep the original error', () => {
  assert.equal(describeChatError({ detail: 'tool failed' }, 'Task failed', t), 'Task failed');
  assert.equal(describeChatError({}, 'Model call failed', t), 'Model call failed');
});

test('model fallback text is capped at 160 characters', () => {
  const detail = '[181001] ' + 'x'.repeat(200);
  assert.equal(describeChatError({ detail }, 'Task failed', t), detail.slice(0, 159) + '…');
});
