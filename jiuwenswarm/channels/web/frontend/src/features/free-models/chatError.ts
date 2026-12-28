type Translate = (key: string, params?: Record<string, unknown>) => string;

const UPSTREAM_HINT_KEYS: Record<string, string> = {
  login_required: 'auth.huawei.modelError.loginRequired',
  quota_exhausted: 'auth.huawei.quota.exhaustedHint',
  rate_limited: 'auth.huawei.modelError.rateLimited',
  free_model_unavailable: 'auth.huawei.modelError.unavailable',
};

const LIFECYCLE_ERROR_KEYS: Record<string, string> = {
  SESSION_ARCHIVED: 'chat.sessionArchived',
  NOT_FOUND: 'chat.sessionDeleted',
  OPERATION_IN_PROGRESS: 'chat.sessionOperationInProgress',
  SESSION_INPUT_IMAGE_UNAVAILABLE: 'chat.steerImageUnavailable',
  SESSION_INPUT_DELIVERY_FAILED: 'chat.steerDeliveryFailed',
  SWARMFLOW_SESSION_BUDGET_EXHAUSTED: 'swarmflow.budgetExhaustedSession',
  WORKSPACE_QUOTA_EXCEEDED: 'agent.quota.chatBlockBody',
  JEV_CONFIGURATION_REQUIRED: 'chat.modelSelector.jevConfigurationRequired',
};

// "ambiguous legacy model name"（ModelSelectionError 固定文案）：模型目录存在
// 重名条目（多条目同 model_name）且无默认分组兜底时，名字反查无法唯一定位。
// 原始文案只说了 "select a stable model_id"，对用户没有可操作性。聊天会话在
// 模型选择器里重选即可；定时任务必须编辑任务重选模型或重建任务——cron 执行
// 会话是新建的，在会话里换模型不会回写任务配置。
const AMBIGUOUS_MODEL_SELECTION_MARKER = 'ambiguous legacy model name';

// Task failure summaries omit the model error wrapper that older chat records still include.
const MODEL_OUTPUT_LIMIT_PATTERN = new RegExp(
  String.raw`(?:^|\[181001\] (?:model call failed, reason|模型调用失败，原因): )` +
    String.raw`model hit its output limit \(finish_reason=(?:length|max_tokens),`,
  'i',
);

// Only the generic free-model failure can safely fall back to the credits-used-up hint.
// `_annotate_model_error` classifies only login (free) model sessions: `classify_model_error`
// returns None for self-configured providers and marks classified payloads with `upstream: true`.
// Those providers also return insufficient_quota or 402 for their own billing, so no-code and
// unknown-code errors must keep their original text.
// 402 must carry status-code context, mirroring backend `_STATUS_RE`; a bare number would also
// match timeout seconds or token counts such as "request timed out after 402 seconds".
const QUOTA_EXHAUSTED_PATTERN =
  /insufficient[_\s-]*quota|quota[_\s-]*(has been\s*)?(exhausted|used up)|exhausted[_\s-]*quota|exceeded your current quota|out of (free\s*)?credits?|no (free\s*)?credits? (left|remaining)|免费(积分|额度)[^,。;；\n]{0,8}(用完|耗尽|不足)|(积分|额度)[^,。;；\n]{0,8}(已用完|已耗尽)|余额不足|(?:error[_\s-]?code|status(?:[_\s-]?code)?)\s*[:=]?\s*402\b/i;

function withModelNameAmbiguousHint(message: string, t: Translate): string {
  if (!message.includes(AMBIGUOUS_MODEL_SELECTION_MARKER)) return message;
  return `${message}\n${t('chat.modelNameAmbiguousHint')}`;
}

function withQuotaExhaustedHint(message: string, t: Translate): string | null {
  if (!QUOTA_EXHAUSTED_PATTERN.test(message)) return null;
  console.warn('[free-models] quota exhaustion detected from raw error');
  return t('auth.huawei.quota.exhaustedHint');
}

const MODEL_FAILURE = /^(?:\[181001\]|model (?:call|invoke) failed\b|模型调用失败)/i;
const PLACEHOLDER = /^(?:runtime execution failed|execution error|task failed|unknown error|internal error|model call failed|模型调用失败|未知错误|内部错误|任务执行失败)?$/i;

const DIAGNOSTIC_TAIL =
  /[\r\n{<]|\[\s*["\x27{]|https?:\/\/|\b(?:authorization|bearer|cookie|password|secret|sk-[\w-]+|ghp_\w+|eyJ[\w-]+\.)|\b\w*(?:api[_ -]?key|access[_ -]?key|password|secret|token)["']?\s*[:=]/i;

export function modelErrorText(
  payload: { message?: unknown; error?: unknown; detail?: unknown },
  original: string,
): string {
  if (!PLACEHOLDER.test(original.trim())) return original;
  for (const field of [payload.message, payload.error, payload.detail]) {
    const value = field && typeof field === 'object' && 'message' in field ? field.message : field;
    if (typeof value !== 'string') continue;
    const message = value.trim();
    if (!MODEL_FAILURE.test(message) && message.search(MODEL_OUTPUT_LIMIT_PATTERN) !== 0) continue;
    const text = message.split(DIAGNOSTIC_TAIL, 1)[0].trim();
    if (!text || PLACEHOLDER.test(text)) continue;
    const chars = Array.from(text);
    return chars.length > 160 ? chars.slice(0, 159).join('') + '…' : text;
  }
  return original;
}

export function describeChatError(
  payload: {
    code?: unknown;
    upstream?: unknown;
    error?: unknown;
    message?: unknown;
    detail?: unknown;
    detail_key?: unknown;
    detail_params?: unknown;
  },
  rawErrorMsg: string,
  t: Translate,
): string {
  const detailKey = typeof payload.detail_key === 'string' ? payload.detail_key.trim() : '';
  if (detailKey) {
    const params = payload.detail_params;
    return t(
      detailKey,
      params && typeof params === 'object' && !Array.isArray(params)
        ? (params as Record<string, unknown>)
        : undefined,
    );
  }
  rawErrorMsg = modelErrorText(payload, rawErrorMsg);
  if (MODEL_OUTPUT_LIMIT_PATTERN.test(rawErrorMsg)) return t('chat.modelOutputLimit');
  const code = typeof payload.code === 'string' ? payload.code : '';
  if (code === 'model_not_configured') return t('chat.modelNotConfigured');
  if (code === 'SSE_OUTBOUND_OVERFLOW') return t('chat.sseOutboundOverflow');
  const lifecycleKey = LIFECYCLE_ERROR_KEYS[code];
  if (lifecycleKey) return t(lifecycleKey);
  // 部分路径只在 error/detail 字符串里带 WORKSPACE_QUOTA_EXCEEDED。
  const blob = `${rawErrorMsg} ${String(payload.error ?? '')} ${String(payload.detail ?? '')}`;
  if (blob.includes('WORKSPACE_QUOTA_EXCEEDED')) {
    return t('agent.quota.chatBlockBody');
  }
  const hintKey = UPSTREAM_HINT_KEYS[code];
  if (!hintKey) return withModelNameAmbiguousHint(rawErrorMsg, t);
  if (code === 'free_model_unavailable' && payload.upstream === true) {
    const quotaHint = withQuotaExhaustedHint(rawErrorMsg, t);
    if (quotaHint) return quotaHint;
  }
  if (code === 'login_required' && payload.upstream !== true) {
    return withModelNameAmbiguousHint(rawErrorMsg, t);
  }
  console.warn('[free-models] chat error', code, rawErrorMsg);
  return t(hintKey);
}

// 常驻 worker 关闭是 INFO 级生命周期事件。该请求已经交过本轮终结的 chat.final
// 且当前不在处理时，说明任务已正常收尾，之后的关闭只是进程回收。
const WORKER_LIFECYCLE_CODES = new Set(['WORKER_CLOSED', 'WORKER_UNSTABLE']);

export interface WorkerLifecycleTurnState {
  // 会话当前是否仍在处理中。
  isProcessing: boolean;
  // 会话当前正在处理的 request_id（未知时为空）。
  processingRequestId?: string;
}

export function isFinishedTurnWorkerLifecycleError(
  payload: { code?: unknown },
  requestId: string | undefined,
  finalizedRequestIds: ReadonlySet<string>,
  turn: WorkerLifecycleTurnState,
): boolean {
  const code = typeof payload.code === 'string' ? payload.code : '';
  if (!WORKER_LIFECYCLE_CODES.has(code) || !requestId) return false;
  if (!finalizedRequestIds.has(requestId)) return false;
  // 该请求仍是会话正在跑的这一轮时，关闭就是真实故障：中间段 final 之后
  // 仍可能继续执行（Goal 续跑、团队多轮），不能把半截结果当成完整结果。
  return !(turn.isProcessing && turn.processingRequestId === requestId);
}
