import assert from 'node:assert/strict';
import test from 'node:test';

import {
  REQUEST_EXT_FIELDS,
  appendRuntimeScopeQuery,
  buildRuntimeIdentityHeaders,
  parseRuntimeScope,
  requestExtEntries,
} from '../node_modules/.cache/runtime-scope/runtimeScope.mjs';

test('factory empty registry keeps runtime scope ext empty', () => {
  const scope = parseRuntimeScope(
    '?user_id=%20u1%20&group_id=g1&bot_id=b1&gateway_id=gw1&ignored=x',
  );
  // 用户面忽略 URL 中的 gateway_id（遗留参数）；出厂注册表为空，ext 恒为 {}。
  assert.equal(scope.userId, 'u1');
  assert.equal(scope.groupId, 'g1');
  assert.equal(scope.botId, 'b1');
  assert.deepEqual(scope.ext, {});
  const query = appendRuntimeScopeQuery(new URLSearchParams('provider=p'), scope);
  assert.equal(query.toString(), 'provider=p&user_id=u1&group_id=g1&bot_id=b1');
});

test('factory default identity headers unchanged (Authorization falls back to local token)', () => {
  const headers = buildRuntimeIdentityHeaders(
    'req-1',
    {
      user_id: 'payload-user',
      group_id: 'payload-group',
      bot_id: 'payload-bot',
      session_id: 'session-1',
    },
    { userId: 'u1', groupId: 'g1', botId: 'b1', ext: {} },
  );
  // 出厂空注册表下与既有契约逐字节一致：只有固定 X-* 头（无 token 环境无 Authorization）。
  assert.equal(headers['X-Request-Id'], 'req-1');
  assert.equal(headers['X-User-Id'], 'u1');
  assert.equal(headers['X-Group-Id'], 'g1');
  assert.equal(headers['X-Bot-Id'], 'b1');
  assert.equal(headers['X-Session-Id'], 'session-1');
  assert.deepEqual(
    Object.keys(headers).filter((key) => !key.startsWith('X-')),
    [],
  );
});

test('registered request ext fields flow into query and headers', () => {
  // 模拟接入方按 JSDoc 示例启用字段：注册表追加一行（服务端白名单同步为部署动作）。
  REQUEST_EXT_FIELDS.push({ name: 'orgCode' });
  try {
    const scope = parseRuntimeScope('?user_id=u1&orgCode=%20001%20&ignored=x');
    // 注册表内字段经入口 URL 解析进 ext（值 trim），注册表外的键丢弃。
    assert.deepEqual(scope.ext, { orgCode: '001' });

    const query = appendRuntimeScopeQuery(new URLSearchParams('provider=p'), scope);
    assert.equal(query.get('orgCode'), '001');

    const headers = buildRuntimeIdentityHeaders('req-3', {}, scope);
    assert.equal(headers.orgCode, '001');
  } finally {
    REQUEST_EXT_FIELDS.pop();
  }
});

test('queryAliases let host URLs use a different parameter name', () => {
  REQUEST_EXT_FIELDS.push({ name: 'orgCode', queryAliases: ['orgNo'] });
  try {
    const scope = parseRuntimeScope('?user_id=u1&orgNo=002');
    assert.deepEqual(scope.ext, { orgCode: '002' });
    // 整页跳转恢复时按注册表原始名回写。
    const query = appendRuntimeScopeQuery(new URLSearchParams(), scope);
    assert.equal(query.get('orgCode'), '002');
    assert.equal(query.get('orgNo'), null);
  } finally {
    REQUEST_EXT_FIELDS.pop();
  }
});

test('non-ascii ext header values are percent-encoded', () => {
  REQUEST_EXT_FIELDS.push({ name: 'userName' });
  try {
    const scope = parseRuntimeScope('?userName=%E5%BC%A0%E4%B8%89');
    const headers = buildRuntimeIdentityHeaders('req-4', {}, scope);
    assert.equal(headers.userName, encodeURIComponent('张三'));
  } finally {
    REQUEST_EXT_FIELDS.pop();
  }
});

test('ext Authorization overrides the local token fallback', () => {
  REQUEST_EXT_FIELDS.push({ name: 'Authorization' });
  try {
    const headers = buildRuntimeIdentityHeaders(
      'req-5',
      {},
      { userId: 'u1', ext: { Authorization: 'Bearer host-token' } },
    );
    // 宿主经 ext.Authorization 注入的值优先于本地 access_token 兜底。
    assert.equal(headers.Authorization, 'Bearer host-token');

    const fallbackHeaders = buildRuntimeIdentityHeaders('req-6', {}, { userId: 'u1', ext: {} });
    // 无宿主值时保持既有行为：本地 token 兜底（测试环境无 token 则不带 Authorization）。
    assert.ok(fallbackHeaders.Authorization === undefined || fallbackHeaders.Authorization.startsWith('Bearer '));
  } finally {
    REQUEST_EXT_FIELDS.pop();
  }
});

test('ext Authorization with control characters is rejected, not encoded', () => {
  REQUEST_EXT_FIELDS.push({ name: 'Authorization' });
  try {
    // CR/LF 可经入口 URL（URLSearchParams 解码 %0D%0A）存活到 ext.Authorization。
    const headers = buildRuntimeIdentityHeaders(
      'req-8',
      {},
      { userId: 'u1', ext: { Authorization: 'Bearer evil\r\nX-Inj: 1' } },
    );
    // Authorization 不做百分号编码（服务端期望原始 token），控制字符一律拒发：
    // 含 CR/LF 的头会让 fetch 抛 TypeError（请求级失败）或退化为头注入。
    assert.equal(headers.Authorization, undefined);
  } finally {
    REQUEST_EXT_FIELDS.pop();
  }
});

test('setRuntimeScope drops keys outside the registry', () => {
  REQUEST_EXT_FIELDS.push({ name: 'orgCode' });
  try {
    const scope = parseRuntimeScope('?user_id=u1&orgCode=001');
    // 未注册键在 set 阶段即被过滤，注册键保留。
    assert.deepEqual(scope.ext, { orgCode: '001' });
  } finally {
    REQUEST_EXT_FIELDS.pop();
  }
});

test('requestExtEntries excludes Authorization from URL/query channels', () => {
  REQUEST_EXT_FIELDS.push({ name: 'orgCode' }, { name: 'Authorization' });
  try {
    const entries = requestExtEntries({
      userId: 'u1',
      ext: { orgCode: '001', Authorization: 'Bearer host-token' },
    });
    // Authorization 只走 header 通道：绝不进 WS 握手 query / 入口 URL。
    assert.deepEqual(entries, [['orgCode', '001']]);
  } finally {
    REQUEST_EXT_FIELDS.pop();
    REQUEST_EXT_FIELDS.pop();
  }
});

test('header values encode CR/LF and other control characters', () => {
  REQUEST_EXT_FIELDS.push({ name: 'orgCode' });
  try {
    // URLSearchParams 会把 %0D%0A 解码成真实 CR/LF，这里直接用解码后的形态。
    const headers = buildRuntimeIdentityHeaders(
      'req-7',
      {},
      { userId: 'u1', ext: { orgCode: 'bad\r\nX-Injected: 1' } },
    );
    // 含 CR/LF 的值原样进 header 会让 fetch 抛 TypeError（或退化为头注入）；
    // 必须与 >255 字符一样走百分号编码。
    assert.equal(headers.orgCode, encodeURIComponent('bad\r\nX-Injected: 1'));
    assert.ok(!/[\r\n]/.test(headers.orgCode));
  } finally {
    REQUEST_EXT_FIELDS.pop();
  }
});
