import './fixtures/browserEnvironment.mjs';
import assert from 'node:assert/strict';
import test from 'node:test';

import { useSessionStore } from '../node_modules/.cache/agent-selection-cascade/stores/sessionStore.mjs';
import { useAgentCatalogStore, seedAgentCatalog } from '../node_modules/.cache/agent-selection-cascade/stores/agentCatalogStore.mjs';
import { restoreSessionEquipment } from '../node_modules/.cache/agent-selection-cascade/utils/enabledExtensions.mjs';
import { buildDefinitionSelectionPayload } from '../node_modules/.cache/agent-selection-cascade/features/agentManagement/port.mjs';

const STORAGE_KEY = 'jiuwenclaw_agent_selection';
// 持久层里的待解绑哨兵（sessionStore.ts AGENT_SELECTION_CLEAR_SENTINEL）：
// clear 意图落盘成它，刷新后复活成 clear，发送成功消费回 keep 时清掉。
const CLEAR_SENTINEL = '__agent_selection_cleared__';

function withMemoryStorage() {
  const previousStorage = globalThis.localStorage;
  const values = new Map();
  globalThis.localStorage = {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, String(value)),
    removeItem: (key) => values.delete(key),
  };
  return {
    values,
    restore() {
      if (previousStorage === undefined) delete globalThis.localStorage;
      else globalThis.localStorage = previousStorage;
    },
  };
}

test('deleting an expert switches every matching session to a pending detach', () => {
  const storage = withMemoryStorage();
  const previousState = useSessionStore.getState();
  const store = useSessionStore.getState();
  try {
    store.ensureRuntime('session-by-id');
    store.ensureRuntime('session-by-package');
    store.ensureRuntime('session-other-expert');
    // 「使用/快捷输入」入口写入的是 runtimePackageName，所以按双标识匹配。
    store.setAgentSelectionIntent('session-by-id', { kind: 'select', id: 'expert-gone' });
    store.setAgentSelectionIntent('session-by-package', { kind: 'select', id: 'pkg-gone' });
    store.setAgentSelectionIntent('session-other-expert', { kind: 'select', id: 'expert-kept' });

    store.clearAgentSelectionForAgent(['expert-gone', 'pkg-gone']);

    const state = useSessionStore.getState();
    // clear 语义与输入栏芯片的手动移除一致：下一次 chat.send 显式解除后端挂载，
    // 发送成功后自动消费回 keep；置 keep 会让后端 equipment 里残留已删除专家。
    assert.deepEqual(state.getRuntime('session-by-id').agentSelectionIntent, { kind: 'clear' });
    assert.deepEqual(state.getRuntime('session-by-package').agentSelectionIntent, { kind: 'clear' });
    // 其他专家的选择不受影响。
    assert.deepEqual(
      state.getRuntime('session-other-expert').agentSelectionIntent,
      { kind: 'select', id: 'expert-kept' },
    );
    // 持久层里两种标识的记录都落成待解绑哨兵：重启后复活成 clear，下一次发送
    // 显式卸载旧快照里挂着的已删除专家，而不是删除记录后读回 keep 被快照回填。
    assert.deepEqual(JSON.parse(storage.values.get(STORAGE_KEY)), {
      'session-by-id': CLEAR_SENTINEL,
      'session-by-package': CLEAR_SENTINEL,
      'session-other-expert': 'expert-kept',
    });
  } finally {
    useSessionStore.setState(previousState, true);
    storage.restore();
  }
});

test('deleting an expert also clears keep sessions whose equipment still references it', () => {
  const storage = withMemoryStorage();
  const previousState = useSessionStore.getState();
  const store = useSessionStore.getState();
  try {
    // 恢复时被目录守卫跳过回填的会话：intent 是 keep，但 equipment 里还挂着已删专家。
    store.ensureRuntime('session-keep-stale-equipment');
    store.setSessionMetadata('session-keep-stale-equipment', {
      session_equipment: { agent_template_name: 'expert-gone', plugin_names: [], mcp: [] },
    });
    // 对照：keep 会话的 equipment 挂的是别的专家，不应被波及。
    store.ensureRuntime('session-keep-live-equipment');
    store.setSessionMetadata('session-keep-live-equipment', {
      session_equipment: { agent_template_name: 'expert-kept', plugin_names: [], mcp: [] },
    });
    // select 会话的 equipment 同样要抹掉，否则 clear 消费回 keep 后，
    // metadata 会随每条 chat.send 把已删专家重新上传给后端。
    store.ensureRuntime('session-select-with-equipment');
    store.setAgentSelectionIntent('session-select-with-equipment', { kind: 'select', id: 'expert-gone' });
    store.setSessionMetadata('session-select-with-equipment', {
      session_equipment: { agent_template_name: 'expert-gone', plugin_names: [], mcp: [] },
    });

    store.clearAgentSelectionForAgent(['expert-gone']);

    const state = useSessionStore.getState();
    const stale = state.getRuntime('session-keep-stale-equipment');
    assert.deepEqual(stale.agentSelectionIntent, { kind: 'clear' });
    assert.equal(stale.metadata.session_equipment.agent_template_name, '');
    // equipment 里的其他字段保留，别的专家不被波及。
    assert.deepEqual(stale.metadata.session_equipment.plugin_names, []);
    assert.deepEqual(
      state.getRuntime('session-keep-live-equipment').agentSelectionIntent,
      { kind: 'keep' },
    );
    assert.equal(
      state.getRuntime('session-keep-live-equipment').metadata.session_equipment.agent_template_name,
      'expert-kept',
    );
    const selected = state.getRuntime('session-select-with-equipment');
    assert.deepEqual(selected.agentSelectionIntent, { kind: 'clear' });
    assert.equal(selected.metadata.session_equipment.agent_template_name, '');
  } finally {
    useSessionStore.setState(previousState, true);
    storage.restore();
  }
});

test('deleting an expert marks persisted selections of unmounted sessions as pending detach', () => {
  const storage = withMemoryStorage();
  const previousState = useSessionStore.getState();
  const store = useSessionStore.getState();
  try {
    // 一个已挂载会话 + 一个只有持久化记录的会话（重启后 runtime 才会从存储复活选择）。
    store.ensureRuntime('session-mounted');
    store.setAgentSelectionIntent('session-mounted', { kind: 'select', id: 'expert-gone' });
    storage.values.set(STORAGE_KEY, JSON.stringify({
      'session-mounted': 'expert-gone',
      'session-offline-by-package': 'pkg-gone',
      'session-other': 'expert-kept',
    }));

    store.clearAgentSelectionForAgent(['expert-gone', 'pkg-gone']);

    // 匹配记录改写成待解绑哨兵而不是删除：该会话挂的就是被删专家，删除记录会让
    // 重启后的会话读回 keep，发送时后端从旧快照回填已删除专家而报错。
    const persisted = JSON.parse(storage.values.get(STORAGE_KEY));
    assert.equal(persisted['session-offline-by-package'], CLEAR_SENTINEL);
    assert.equal(persisted['session-mounted'], CLEAR_SENTINEL);
    // 其他专家的持久化选择原样保留。
    assert.equal(persisted['session-other'], 'expert-kept');
    // 离线会话随后挂载时复活成 clear，下一次发送显式携带空串解绑。
    store.ensureRuntime('session-offline-by-package');
    assert.deepEqual(
      useSessionStore.getState().getRuntime('session-offline-by-package').agentSelectionIntent,
      { kind: 'clear' },
    );
  } finally {
    useSessionStore.setState(previousState, true);
    storage.restore();
  }
});

test('deleting the last persisted expert selection leaves a pending-detach marker', () => {
  const storage = withMemoryStorage();
  const previousState = useSessionStore.getState();
  try {
    storage.values.set(STORAGE_KEY, JSON.stringify({ 'session-only': 'expert-gone' }));
    useSessionStore.getState().clearAgentSelectionForAgent(['expert-gone']);
    // 待解绑意图必须存活到发送成功：清空整个存储键会让刷新后的会话读回 keep，
    // 后端从旧快照回填已删除专家。
    assert.deepEqual(JSON.parse(storage.values.get(STORAGE_KEY)), { 'session-only': CLEAR_SENTINEL });
  } finally {
    useSessionStore.setState(previousState, true);
    storage.restore();
  }
});

test('clearing unknown or blank identities leaves selections untouched', () => {
  const storage = withMemoryStorage();
  const previousState = useSessionStore.getState();
  const store = useSessionStore.getState();
  try {
    store.ensureRuntime('session-keep');
    store.setAgentSelectionIntent('session-keep', { kind: 'select', id: 'expert-kept' });
    const before = useSessionStore.getState();

    store.clearAgentSelectionForAgent(['expert-unknown']);
    store.clearAgentSelectionForAgent(['   ']);
    store.clearAgentSelectionForAgent([]);

    assert.equal(useSessionStore.getState(), before);
    assert.deepEqual(
      useSessionStore.getState().getRuntime('session-keep').agentSelectionIntent,
      { kind: 'select', id: 'expert-kept' },
    );
    assert.equal(storage.values.get(STORAGE_KEY), JSON.stringify({ 'session-keep': 'expert-kept' }));
  } finally {
    useSessionStore.setState(previousState, true);
    storage.restore();
  }
});

test('equipment restore re-selects the snapshot expert when it still exists', () => {
  const storage = withMemoryStorage();
  const previousState = useSessionStore.getState();
  const previousCatalog = useAgentCatalogStore.getState();
  try {
    useSessionStore.getState().ensureRuntime('session-restore');
    // 目录尚未加载（catalog 为 null）：维持原行为，按快照恢复选择。
    seedAgentCatalog([{ id: 'expert-live', runtimePackageName: 'expert-live', displayName: 'Live', installed: true, connectionState: 'connected' }]);
    useAgentCatalogStore.setState({ catalog: null });
    restoreSessionEquipment('session-restore', { agent_template_name: 'expert-live', plugin_names: [], mcp: [] });
    assert.deepEqual(
      useSessionStore.getState().getRuntime('session-restore').agentSelectionIntent,
      { kind: 'select', id: 'expert-live' },
    );
  } finally {
    useSessionStore.setState(previousState, true);
    useAgentCatalogStore.setState(previousCatalog, true);
    storage.restore();
  }
});

test('equipment restore writes a pending detach for experts deleted from the loaded catalog', () => {
  const storage = withMemoryStorage();
  const previousState = useSessionStore.getState();
  const previousCatalog = useAgentCatalogStore.getState();
  try {
    // 目录已加载且快照专家不在其中（已被删除）：写入待解绑意图而不是停留在
    // keep——发送契约会省略 agent_template_name，服务端遇到缺失字段会从会话
    // 快照回填已删除的专家，首条消息直接报错（GitCode #7326 的历史会话场景，
    // 本地从未有过选择记录时删除级联覆盖不到，只能靠恢复路径兜底）。
    seedAgentCatalog([{ id: 'expert-live', runtimePackageName: 'expert-live', displayName: 'Live', installed: true, connectionState: 'connected' }]);
    useSessionStore.getState().ensureRuntime('session-deleted');
    restoreSessionEquipment('session-deleted', { agent_template_name: 'expert-gone', plugin_names: [], mcp: [] });
    assert.deepEqual(
      useSessionStore.getState().getRuntime('session-deleted').agentSelectionIntent,
      { kind: 'clear' },
    );
    // 待解绑意图落盘为哨兵，刷新后复活成 clear，发送成功消费回 keep 前不丢。
    assert.deepEqual(JSON.parse(storage.values.get(STORAGE_KEY)), { 'session-deleted': CLEAR_SENTINEL });
    // 卸载但定义还在目录里的专家（installed:false）仍按快照恢复选择。
    seedAgentCatalog([
      { id: 'expert-live', runtimePackageName: 'expert-live', displayName: 'Live', installed: true, connectionState: 'connected' },
      { id: 'expert-uninstalled', runtimePackageName: 'expert-uninstalled', displayName: 'Uninstalled', installed: false, connectionState: 'disconnected' },
    ]);
    useSessionStore.getState().ensureRuntime('session-uninstalled');
    restoreSessionEquipment('session-uninstalled', { agent_template_name: 'expert-uninstalled', plugin_names: [], mcp: [] });
    assert.deepEqual(
      useSessionStore.getState().getRuntime('session-uninstalled').agentSelectionIntent,
      { kind: 'select', id: 'expert-uninstalled' },
    );
  } finally {
    useSessionStore.setState(previousState, true);
    useAgentCatalogStore.setState(previousCatalog, true);
    storage.restore();
  }
});

test('deleting an expert keeps a freshly selected other expert pending send', () => {
  const storage = withMemoryStorage();
  const previousState = useSessionStore.getState();
  const store = useSessionStore.getState();
  try {
    // 会话上一次使用 A（后端快照挂着 A），用户已改选 B 但尚未发送，此时删除 A：
    // 只能把快照里的旧引用同步成 B，不能把用户刚选的 B 覆盖成 clear。
    store.ensureRuntime('session-switched');
    store.setAgentSelectionIntent('session-switched', { kind: 'select', id: 'expert-gone' });
    store.setSessionMetadata('session-switched', {
      session_equipment: { agent_template_name: 'expert-gone', plugin_names: [], mcp: [] },
    });
    store.setAgentSelectionIntent('session-switched', { kind: 'select', id: 'expert-new' });

    store.clearAgentSelectionForAgent(['expert-gone']);

    const state = useSessionStore.getState();
    const runtime = state.getRuntime('session-switched');
    // 下一条消息仍使用 B。
    assert.deepEqual(runtime.agentSelectionIntent, { kind: 'select', id: 'expert-new' });
    // 快照引用同步成 B，与待发送载荷一致；发送前窗口不会复活 A。
    assert.equal(runtime.metadata.session_equipment.agent_template_name, 'expert-new');
    // 持久层里 B 的选择原样保留。
    assert.deepEqual(
      JSON.parse(storage.values.get(STORAGE_KEY)),
      { 'session-switched': 'expert-new' },
    );
  } finally {
    useSessionStore.setState(previousState, true);
    storage.restore();
  }
});

test('pending detach survives a page reload and is consumed after a successful send', () => {
  const storage = withMemoryStorage();
  const previousState = useSessionStore.getState();
  const store = useSessionStore.getState();
  try {
    // 会话挂 A（后端快照有 A），用户删除专家 A。
    store.ensureRuntime('session-reload');
    store.setSessionMetadata('session-reload', {
      session_equipment: { agent_template_name: 'expert-gone', plugin_names: [], mcp: [] },
    });
    store.clearAgentSelectionForAgent(['expert-gone']);
    assert.deepEqual(
      useSessionStore.getState().getRuntime('session-reload').agentSelectionIntent,
      { kind: 'clear' },
    );

    // 模拟页面刷新：清空内存 runtime 后重新挂载，待解绑意图必须从持久层复活，
    // 否则下一条消息省略 agent_template_name 会被后端从旧快照回填已删除专家。
    useSessionStore.setState({ runtimes: {} }, false);
    useSessionStore.getState().ensureRuntime('session-reload');
    const runtime = useSessionStore.getState().getRuntime('session-reload');
    assert.deepEqual(runtime.agentSelectionIntent, { kind: 'clear' });
    // clear 的发送契约：第一条 chat.send 显式携带空串卸载，而不是省略字段。
    assert.deepEqual(buildDefinitionSelectionPayload(runtime.agentSelectionIntent), {
      agent_template_name: '',
    });
    // 刷新后 equipment 回灌也不再复活已删除专家（恢复守卫只认 keep）。
    restoreSessionEquipment('session-reload', { agent_template_name: 'expert-gone', plugin_names: [], mcp: [] });
    assert.deepEqual(
      useSessionStore.getState().getRuntime('session-reload').agentSelectionIntent,
      { kind: 'clear' },
    );

    // 发送成功消费回 keep：哨兵同步清掉，之后不会每条消息都带空串解绑。
    useSessionStore.getState().clearAgentSelectionIntent('session-reload', { kind: 'clear' });
    assert.deepEqual(
      useSessionStore.getState().getRuntime('session-reload').agentSelectionIntent,
      { kind: 'keep' },
    );
    assert.equal(storage.values.get(STORAGE_KEY), undefined);
  } finally {
    useSessionStore.setState(previousState, true);
    storage.restore();
  }
});
