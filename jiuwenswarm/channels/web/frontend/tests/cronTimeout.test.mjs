import assert from 'node:assert/strict';
import test from 'node:test';

import {
  parseTimeoutSecondsInput,
  isTimeoutSecondsInValidRange,
  buildCreateTimeoutPayload,
  buildUpdateTimeoutPayload,
  initTimeoutFormValue,
} from '../node_modules/.cache/cron-timeout/cronTimeout.mjs';
import {
  CRON_TIMEOUT_MIN_SECONDS,
  CRON_TIMEOUT_DEFAULT_SECONDS,
  CRON_TIMEOUT_MAX_SECONDS,
} from '../node_modules/.cache/cron-timeout/constants.mjs';

// 后端契约锚点（gateway/runtime/cron/models.py normalize_cron_job_timeout_seconds）：
// 整数，60 ≤ x ≤ 259200（72h），越界拒绝；留空 → 默认 3600。
const MIN = CRON_TIMEOUT_MIN_SECONDS; // 60
const DEF = CRON_TIMEOUT_DEFAULT_SECONDS; // 3600
const MAX = CRON_TIMEOUT_MAX_SECONDS; // 259200

// ============ 基础：输入解析 & 合法范围 ============
test('parseTimeoutSecondsInput: 空/仅非数字→null；数字→整数（剔除非数字）', () => {
  assert.equal(parseTimeoutSecondsInput(''), null);
  assert.equal(parseTimeoutSecondsInput('   '), null);
  assert.equal(parseTimeoutSecondsInput('abc'), null);
  assert.equal(parseTimeoutSecondsInput(null), null);
  assert.equal(parseTimeoutSecondsInput(undefined), null);
  assert.equal(parseTimeoutSecondsInput('3600'), 3600);
  assert.equal(parseTimeoutSecondsInput('a3600b'), 3600);
  assert.equal(parseTimeoutSecondsInput(String(MIN)), MIN);
  assert.equal(parseTimeoutSecondsInput(String(MAX)), MAX);
});

test('isTimeoutSecondsInValidRange: 含边界 60/259200 合法，越界/非数非法', () => {
  assert.equal(MIN, 60);
  assert.equal(DEF, 3600);
  assert.equal(MAX, 259200);
  assert.equal(isTimeoutSecondsInValidRange(MIN), true);
  assert.equal(isTimeoutSecondsInValidRange(MAX), true);
  assert.equal(isTimeoutSecondsInValidRange(DEF), true);
  assert.equal(isTimeoutSecondsInValidRange(MIN - 1), false);
  assert.equal(isTimeoutSecondsInValidRange(MAX + 1), false);
  assert.equal(isTimeoutSecondsInValidRange(0), false);
  assert.equal(isTimeoutSecondsInValidRange(null), false);
  assert.equal(isTimeoutSecondsInValidRange(undefined), false);
});

// ============ 1、新任务创建：timeout_seconds = buildCreate(parse(text)) ============
// 留空 → undefined（不下发该字段，后端按默认 3600）
test('1.创建：留空 → 不下发 timeout_seconds（后端默认 3600）', () => {
  assert.equal(buildCreateTimeoutPayload(parseTimeoutSecondsInput('')), undefined);
  assert.equal(buildCreateTimeoutPayload(parseTimeoutSecondsInput('   ')), undefined);
  assert.equal(buildCreateTimeoutPayload(null), undefined);
});

test('1.创建：有效范围 + 边界值（60 / 3600 / 259200）原样下发', () => {
  for (const s of [MIN, DEF, MAX]) {
    assert.equal(buildCreateTimeoutPayload(parseTimeoutSecondsInput(String(s))), s);
    assert.equal(isTimeoutSecondsInValidRange(s), true);
  }
});

test('1.创建：超范围（59 / 259201）前端不截断、原样下发，由后端校验拒绝', () => {
  for (const s of [MIN - 1, MAX + 1]) {
    assert.equal(buildCreateTimeoutPayload(parseTimeoutSecondsInput(String(s))), s);
    assert.equal(isTimeoutSecondsInValidRange(s), false);
  }
});

// ============ 2、对新增任务修改：patch.timeout_seconds = buildUpdate(parse(text)) ============
// 留空 → null（清除覆盖，回默认 3600）
test('2.改新增：留空 → 下发 null（清除覆盖，回默认 3600）', () => {
  assert.equal(buildUpdateTimeoutPayload(parseTimeoutSecondsInput('')), null);
  assert.equal(buildUpdateTimeoutPayload(null), null);
});

test('2.改新增：有效范围 + 边界值（60 / 3600 / 259200）原样下发', () => {
  for (const s of [MIN, DEF, MAX]) {
    assert.equal(buildUpdateTimeoutPayload(parseTimeoutSecondsInput(String(s))), s);
  }
});

test('2.改新增：超范围（59 / 259201）原样下发，由后端校验拒绝', () => {
  for (const s of [MIN - 1, MAX + 1]) {
    assert.equal(buildUpdateTimeoutPayload(parseTimeoutSecondsInput(String(s))), s);
    assert.equal(isTimeoutSecondsInValidRange(s), false);
  }
});

// ============ 3、兼容性：存量任务（无 timeout_seconds 字段）修改 ============
test('3.兼容：存量任务缺 timeout_seconds → 表单初始化为留空（默认 3600）', () => {
  assert.equal(initTimeoutFormValue({}), null);
  assert.equal(initTimeoutFormValue({ timeout_seconds: undefined }), null);
  assert.equal(initTimeoutFormValue(null), null);
  assert.equal(initTimeoutFormValue(undefined), null);
  // 已有值 → 原样保留
  assert.equal(initTimeoutFormValue({ timeout_seconds: 7200 }), 7200);
  assert.equal(initTimeoutFormValue({ timeout_seconds: MIN }), MIN);
});

test('3.兼容：存量任务留空保存 → 下发 null（保持默认 3600，不清错）', () => {
  const formValue = initTimeoutFormValue({}); // 存量任务 → null
  assert.equal(formValue, null);
  assert.equal(buildUpdateTimeoutPayload(formValue), null);
});

test('3.兼容：存量任务改为有效范围 + 边界值 → 原样下发', () => {
  for (const s of [MIN, DEF, MAX]) {
    assert.equal(buildUpdateTimeoutPayload(parseTimeoutSecondsInput(String(s))), s);
  }
});

test('3.兼容：存量任务改为超范围 → 原样下发，由后端校验拒绝', () => {
  for (const s of [MIN - 1, MAX + 1]) {
    assert.equal(buildUpdateTimeoutPayload(parseTimeoutSecondsInput(String(s))), s);
    assert.equal(isTimeoutSecondsInValidRange(s), false);
  }
});

// ============ 往返：默认值口径一致性（前端留空 ↔ 后端默认 3600）============
test('往返：留空时 create 不下发 / update 下发 null，二者都落到后端默认 3600', () => {
  assert.equal(DEF, 3600);
  assert.equal(buildCreateTimeoutPayload(null), undefined); // 不下发字段
  assert.equal(buildUpdateTimeoutPayload(null), null); // 清除覆盖
});
