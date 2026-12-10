import { CRON_TIMEOUT_MIN_SECONDS, CRON_TIMEOUT_MAX_SECONDS } from './constants';

/**
 * 定时任务"执行超时（秒）"的纯逻辑（对应后端 CronJob.timeout_seconds）。
 *
 * 后端契约（gateway/runtime/cron/models.py normalize_cron_job_timeout_seconds）：
 *   - 整数，60 ≤ x ≤ 259200（72h），越界抛 ValueError；
 *   - 留空 / 不下发 → 后端用默认 3600。
 * 前端职责：把输入框文本归一化成 number | null，并在创建/修改时按下发的 key 语义包装。
 * 这里抽成纯函数是为了让"创建 / 改新增 / 改存量"三条链路 + "默认 / 有效+边界 / 超范围"
 * 三类输入都能在 node --test 里直接断言（见 tests/cronTimeout.test.mjs）。
 */

/** 输入框文本 → number | null。空 / 仅非数字 → null（留空，用后端默认 3600）；否则取整。 */
export function parseTimeoutSecondsInput(text: string | null | undefined): number | null {
  const normalized = (text ?? '').replace(/[^0-9]/g, '');
  return normalized === '' ? null : Number(normalized);
}

/** 后端接受的合法范围（含边界）：60 ≤ x ≤ 259200，且为整数。 */
export function isTimeoutSecondsInValidRange(seconds: number | null | undefined): boolean {
  return (
    typeof seconds === 'number' &&
    Number.isInteger(seconds) &&
    seconds >= CRON_TIMEOUT_MIN_SECONDS &&
    seconds <= CRON_TIMEOUT_MAX_SECONDS
  );
}

/** 创建任务下发值：留空(null) → undefined（不下发该字段，后端按默认 3600 处理）。 */
export function buildCreateTimeoutPayload(timeoutSeconds: number | null): number | undefined {
  return timeoutSeconds ?? undefined;
}

/** 修改任务 patch 下发值：null → 下发 null（清除覆盖，回默认 3600）；number → 下发该值。 */
export function buildUpdateTimeoutPayload(timeoutSeconds: number | null): number | null {
  return timeoutSeconds;
}

/**
 * 表单初始化：从任务取超时秒数。存量任务（功能上线前创建）缺 timeout_seconds 字段
 * （undefined）→ null（表单留空，最终落到后端默认 3600），保证旧任务兼容。
 */
export function initTimeoutFormValue(
  job: { timeout_seconds?: number | null } | null | undefined,
): number | null {
  return job?.timeout_seconds ?? null;
}
