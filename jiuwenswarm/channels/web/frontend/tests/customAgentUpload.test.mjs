// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

/**
 * 三方 Agent 自定义上传限制与错误映射测试：
 * - 前端 512MB 预检阈值与网关 MAX_CUSTOM_AGENT_UPLOAD_BYTES 对齐（#6824）；
 * - 413 detailKey 经 errorToMessage 渲染为本地化文案。
 * 构建由 package.json 的 test:custom-agent-upload（esbuild）完成。
 */

import test from 'node:test';
import assert from 'node:assert/strict';

import { MAX_CUSTOM_AGENT_UPLOAD_BYTES, exceedsCustomAgentUploadLimit } from '../node_modules/.cache/custom-agent-upload/customAgentUploadLimits.js';
import { errorToMessage } from '../node_modules/.cache/custom-agent-upload/SkillPanel/skillUploadErrors.js';

test('512MB 边界：等于上限放行，超过 1 字节拒绝', () => {
  assert.equal(MAX_CUSTOM_AGENT_UPLOAD_BYTES, 512 * 1024 * 1024);
  assert.equal(exceedsCustomAgentUploadLimit(MAX_CUSTOM_AGENT_UPLOAD_BYTES), false);
  assert.equal(exceedsCustomAgentUploadLimit(MAX_CUSTOM_AGENT_UPLOAD_BYTES + 1), true);
  assert.equal(exceedsCustomAgentUploadLimit(0), false);
});

test('wheel 与 cli 合计计入预检（模拟调用侧口径）', () => {
  const half = 300 * 1024 * 1024;
  assert.equal(exceedsCustomAgentUploadLimit(half), false);
  assert.equal(exceedsCustomAgentUploadLimit(half + half), true);
});

const t = (key, params) => `i18n:${key}:${params ? JSON.stringify(params) : ''}`;

test('413 detailKey 渲染为本地化文案', () => {
  const error = Object.assign(new Error('upload too large'), {
    detailKey: 'config.externalCli.customAgentFileTooLarge',
  });
  assert.equal(errorToMessage(error, t), 'i18n:config.externalCli.customAgentFileTooLarge:{}');
});

test('无 detailKey 的错误保持原样回退（网络错误等）', () => {
  assert.equal(errorToMessage(Object.assign(new Error('Failed to fetch'), { detailKey: undefined }), t), 'Failed to fetch');
  assert.equal(errorToMessage('boom', t), 'boom');
  assert.equal(errorToMessage(null, t), 'null');
});
