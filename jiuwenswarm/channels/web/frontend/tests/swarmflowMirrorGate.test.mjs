import './fixtures/browserEnvironment.mjs';
import assert from 'node:assert/strict';
import test from 'node:test';

import { useSessionStore } from '../node_modules/.cache/swarmflow-mirror-gate/sessionStore.mjs';

// 欢迎页草稿 runtime 的固定 id（TRANSIENT_NEW_CONVERSATION_ID）。
const NEW_ID = 'new';
const MODE_STORAGE_KEY = 'jiuwenclaw_mode';

const storageMap = new Map();
globalThis.localStorage = {
  getItem: (key) => (storageMap.has(key) ? storageMap.get(key) : null),
  setItem: (key, value) => {
    storageMap.set(key, String(value));
  },
  removeItem: (key) => {
    storageMap.delete(key);
  },
  clear: () => {
    storageMap.clear();
  },
};

// 每个用例独立初始化：清空 runtime 与全局信号，按需写入 localStorage 模式。
function resetStore({ defaultEnabled = false, storedMode = null } = {}) {
  storageMap.clear();
  if (storedMode) storageMap.set(MODE_STORAGE_KEY, storedMode);
  useSessionStore.setState({
    runtimes: {},
    swarmflowGate: null,
    swarmflowDefaultEnabled: defaultEnabled,
  });
}

test('welcome runtime mirrors enterprise default_enabled only in team mode', () => {
  // 默认模式是 agent（无 localStorage 记录）：不镜像，单 agent 会话不点亮开关。
  resetStore({ defaultEnabled: true });
  useSessionStore.getState().ensureRuntime(NEW_ID);
  assert.equal(useSessionStore.getState().getRuntime(NEW_ID)?.enableSwarmflow, false);

  // 上次停留在 team 模式：镜像为开，且不置 touched（chat.send 省略字段，
  // 后端 default_enabled 档生效）。
  resetStore({ defaultEnabled: true, storedMode: 'team' });
  useSessionStore.getState().ensureRuntime(NEW_ID);
  const runtime = useSessionStore.getState().getRuntime(NEW_ID);
  assert.equal(runtime?.enableSwarmflow, true);
  assert.ok(runtime?.swarmflowTouched !== true);

  // 企业未下发 default_enabled：team 模式也保持默认关。
  resetStore({ storedMode: 'team' });
  useSessionStore.getState().ensureRuntime(NEW_ID);
  assert.equal(useSessionStore.getState().getRuntime(NEW_ID)?.enableSwarmflow, false);
});

test('setMode mirrors default on entering team and closes on leaving team', () => {
  resetStore({ defaultEnabled: true });
  useSessionStore.getState().ensureRuntime(NEW_ID);
  assert.equal(useSessionStore.getState().getRuntime(NEW_ID)?.enableSwarmflow, false);

  // agent -> team：进入 team 模式补上镜像（不置 touched）。
  useSessionStore.getState().setMode(NEW_ID, 'team');
  let runtime = useSessionStore.getState().getRuntime(NEW_ID);
  assert.equal(runtime?.enableSwarmflow, true);
  assert.ok(runtime?.swarmflowTouched !== true);

  // team -> agent：既有不变量，切离 team 自动关闭。
  useSessionStore.getState().setMode(NEW_ID, 'agent');
  runtime = useSessionStore.getState().getRuntime(NEW_ID);
  assert.equal(runtime?.enableSwarmflow, false);

  // 关闭后再次进入 team：未表态，重新镜像为开。
  useSessionStore.getState().setMode(NEW_ID, 'team');
  runtime = useSessionStore.getState().getRuntime(NEW_ID);
  assert.equal(runtime?.enableSwarmflow, true);
});

test('explicit expression blocks re-mirror on entering team mode', () => {
  resetStore({ defaultEnabled: true });
  useSessionStore.getState().ensureRuntime(NEW_ID);
  // 用户在欢迎页显式拨关（touched=true）：切到 team 也不得被 default_enabled 翻回开。
  useSessionStore.getState().setSwarmflowActive(NEW_ID, false, undefined, true);
  useSessionStore.getState().setMode(NEW_ID, 'team');
  const runtime = useSessionStore.getState().getRuntime(NEW_ID);
  assert.equal(runtime?.enableSwarmflow, false);
  assert.equal(runtime?.swarmflowTouched, true);
});

test('fail-closed gate blocks mirror on entering team mode', () => {
  resetStore({ defaultEnabled: true });
  useSessionStore.getState().ensureRuntime(NEW_ID);
  useSessionStore.getState().setSwarmflowAllowed(NEW_ID, false);
  useSessionStore.getState().setMode(NEW_ID, 'team');
  assert.equal(useSessionStore.getState().getRuntime(NEW_ID)?.enableSwarmflow, false);
});

test('non-new runtimes never mirror the enterprise default on creation', () => {
  // 已有会话的 runtime 不走欢迎页镜像（sessionId 守卫）；恢复链路的镜像
  // 由 App.tsx 的快照分支负责（带 team 模式守卫），store 层不再放行。
  resetStore({ defaultEnabled: true, storedMode: 'team' });
  useSessionStore.getState().ensureRuntime('session-1');
  assert.equal(useSessionStore.getState().getRuntime('session-1')?.enableSwarmflow, false);
});

test('setMode mirror is scoped to the welcome draft runtime', () => {
  // 非欢迎页 runtime 初值恒为 'agent'（createEmptyRuntime 写死 DEFAULT_MODE）：
  // 恢复时序 setMode('team') 会形成虚假的 agent→team 转换，不得凭空点亮已有
  // 会话的开关——尤其用户显式关闭过的 team 会话（快照 enable=false 且镜像
  // 键不成立时，恢复分支不会把它复位，被点亮就再也收不回去）。
  resetStore({ defaultEnabled: true });
  useSessionStore.getState().ensureRuntime('session-1');
  useSessionStore.getState().setSwarmflowActive('session-1', false, undefined, true);
  useSessionStore.getState().setMode('session-1', 'team');
  let runtime = useSessionStore.getState().getRuntime('session-1');
  assert.equal(runtime?.enableSwarmflow, false);
  assert.equal(runtime?.swarmflowTouched, true);

  // 未表态的非欢迎页会话同样不镜像（其启用态由恢复链路快照分支权威恢复）。
  resetStore({ defaultEnabled: true });
  useSessionStore.getState().ensureRuntime('session-2');
  useSessionStore.getState().setMode('session-2', 'team');
  runtime = useSessionStore.getState().getRuntime('session-2');
  assert.equal(runtime?.enableSwarmflow, false);
  assert.ok(runtime?.swarmflowTouched !== true);
});
