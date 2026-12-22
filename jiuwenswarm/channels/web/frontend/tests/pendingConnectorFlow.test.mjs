import assert from 'node:assert/strict';
import test, { before } from 'node:test';
import { mkdir, readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';
import { act, createElement, useEffect } from 'react';
import { createRoot } from 'react-dom/client';
import { JSDOM, VirtualConsole } from 'jsdom';

const root = new URL('..', import.meta.url);
let hookMod;

// usePendingConnectorFlow.tsx 只有连接状态机是纯逻辑，PendingConnectorModals（连带 ConnectTokenModal/
// CliAuthModal，后者又 import 了 Vite 专属的 '/logo.svg' 绝对资源路径）在本测试里根本不会渲染。用
// esbuild 插件把这三个 stub 掉，只留下 hook 逻辑 + connectorStore（真的 zustand store，供测试替换
// connect 实现）。
before(async () => {
  // 输出到 frontend 的 node_modules/.cache 下（不是系统临时目录），这样 --packages=external
  // 留下的 `import 'react'` 等裸导入能从 frontend 的 node_modules 解析到（其他 test:* 同款做法）。
  const cacheDir = fileURLToPath(new URL('node_modules/.cache/pending-connector-flow/', root));
  await mkdir(cacheDir, { recursive: true });
  const stubModals = {
    name: 'stub-connector-modals',
    setup(pluginBuild) {
      pluginBuild.onResolve({ filter: /(ConnectTokenModal|CliAuthModal)$/ }, () => ({
        path: 'stub-connector-modals',
        namespace: 'stub',
      }));
      pluginBuild.onLoad({ filter: /.*/, namespace: 'stub' }, () => ({
        contents: 'export const ConnectTokenModal = () => null;\nexport const CliAuthModal = () => null;',
        loader: 'js',
      }));
    },
  };
  await build({
    entryPoints: [
      { in: fileURLToPath(new URL('src/components/ConnectorMarket/usePendingConnectorFlow.tsx', root)), out: 'hook' },
      { in: fileURLToPath(new URL('src/stores/connectorStore.ts', root)), out: 'connectorStore' },
    ],
    absWorkingDir: fileURLToPath(root),
    bundle: true,
    splitting: true,
    format: 'esm',
    platform: 'node',
    packages: 'external',
    define: { 'import.meta.env.DEV': 'false' },
    outdir: cacheDir,
    plugins: [stubModals],
  });
  const hook = await import(pathToFileURL(join(cacheDir, 'hook.js')).href);
  const store = await import(pathToFileURL(join(cacheDir, 'connectorStore.js')).href);
  hookMod = { usePendingConnectorFlow: hook.usePendingConnectorFlow, useConnectorStore: store.useConnectorStore };
});

function installDom() {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { virtualConsole: new VirtualConsole() });
  const globals = {
    window: dom.window,
    document: dom.window.document,
    navigator: dom.window.navigator,
    Element: dom.window.Element,
    HTMLElement: dom.window.HTMLElement,
    Node: dom.window.Node,
    requestAnimationFrame: (cb) => setTimeout(cb, 0),
    cancelAnimationFrame: (id) => clearTimeout(id),
    IS_REACT_ACT_ENVIRONMENT: true,
  };
  const previous = new Map();
  for (const [name, value] of Object.entries(globals)) {
    previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  }
  return () => {
    for (const [name, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
    dom.window.close();
  };
}

/** 两个挂载助手共用的 store 播种：注入 connect/installPackage/loadList 桩与连接器名册。 */
function seedConnectorStore({ connectMock, installMock, loadListMock, builtinConnectors = [] }) {
  const { useConnectorStore } = hookMod;
  useConnectorStore.setState({
    connect: connectMock,
    installPackage: installMock ?? (async () => null),
    loadList: loadListMock ?? (async () => {}),
    connectors: [],
    builtinConnectors,
    myConnectors: [],
  });
}

/** 挂一个只在挂载时 start() 一组名单的探针组件，把 flow 的回调计数暴露出来。 */
function mountFlow({ names, connectMock, installMock, loadListMock, builtinConnectors = [] }) {
  const { usePendingConnectorFlow } = hookMod;
  seedConnectorStore({ connectMock, installMock, loadListMock, builtinConnectors });
  const calls = { allConnected: 0, aborted: [] };
  const container = document.getElementById('root');
  const rootNode = createRoot(container);

  function Probe() {
    const flow = usePendingConnectorFlow(
      () => { calls.allConnected += 1; },
      (reason) => { calls.aborted.push(reason); },
    );
    useEffect(() => {
      flow.start(names);
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);
    return createElement('span', null, flow.active ? 'active' : 'idle');
  }

  return {
    calls,
    container,
    unmount: () => act(async () => rootNode.unmount()),
    render: async () => {
      await act(async () => rootNode.render(createElement(Probe)));
      await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    },
  };
}

test('硬失败（connect 返回 null）中止续跑：触发 onAborted(failed)，不触发 onAllConnected', async () => {
  const restore = installDom();
  const seen = [];
  const flow = mountFlow({
    names: ['bad-mcp'],
    connectMock: async (name) => { seen.push(name); return null; },
  });
  try {
    await flow.render();
    assert.deepEqual(seen, ['bad-mcp']);
    assert.equal(flow.calls.allConnected, 0, 'onAllConnected 不能被调用');
    assert.deepEqual(flow.calls.aborted, ['failed'], 'onAborted 必须以 failed 触发一次');
    assert.equal(flow.container.textContent, 'idle', 'flow 应回到非 active');
  } finally {
    await flow.unmount();
    restore();
  }
});

test('第二个 connector 硬失败：整体走 onAborted 而非 onAllConnected', async () => {
  const restore = installDom();
  const flow = mountFlow({
    names: ['ok-mcp', 'bad-mcp'],
    connectMock: async (name) => (name === 'bad-mcp' ? null : { type: 'connected', name }),
  });
  try {
    await flow.render();
    assert.equal(flow.calls.allConnected, 0);
    assert.deepEqual(flow.calls.aborted, ['failed']);
  } finally {
    await flow.unmount();
    restore();
  }
});

test('全部连接成功：只触发 onAllConnected，不触发 onAborted', async () => {
  const restore = installDom();
  const flow = mountFlow({
    names: ['a', 'b'],
    connectMock: async (name) => ({ type: 'connected', name }),
  });
  try {
    await flow.render();
    assert.equal(flow.calls.allConnected, 1);
    assert.deepEqual(flow.calls.aborted, []);
  } finally {
    await flow.unmount();
    restore();
  }
});

test('Hub connector 未安装：先 mcp.install，不再误走 mcp.connect', async () => {
  const restore = installDom();
  const connected = [];
  const installed = [];
  const flow = mountFlow({
    names: ['crm'],
    builtinConnectors: [{
      id: 'hub-crm',
      name: 'crm',
      runtimePackageName: 'crm',
      hubAssetId: 'hub-crm',
      displayName: 'crm',
      description: '',
      category: '',
      integrationType: 'stdio-mcp',
      connectionState: 'disconnected',
      hasBundledSkills: false,
      source: 'hub',
      installed: false,
    }],
    connectMock: async (name) => {
      connected.push(name);
      return { type: 'connected', name };
    },
    installMock: async (assetId) => {
      installed.push(assetId);
      return {
        type: 'installed',
        item: { id: assetId, name: 'crm', installed: true },
        connect: { type: 'connected', name: 'crm' },
      };
    },
  });
  try {
    await flow.render();
    assert.deepEqual(installed, ['hub-crm']);
    assert.deepEqual(connected, []);
    assert.equal(flow.calls.allConnected, 1);
  } finally {
    await flow.unmount();
    restore();
  }
});

/** 挂一个把 flow 句柄透传出来的探针，供用例手动 start/cancel（B-M8 并发守卫用）。 */
function mountProbe({ connectMock, installMock, loadListMock, builtinConnectors = [] }) {
  const { usePendingConnectorFlow } = hookMod;
  seedConnectorStore({ connectMock, installMock, loadListMock, builtinConnectors });
  const calls = { allConnected: 0, aborted: [] };
  const container = document.getElementById('root');
  const rootNode = createRoot(container);
  const handle = { flow: null };

  function Probe() {
    const flow = usePendingConnectorFlow(
      () => { calls.allConnected += 1; },
      (reason) => { calls.aborted.push(reason); },
    );
    handle.flow = flow;
    return null;
  }

  return {
    get flow() { return handle.flow; },
    calls,
    unmount: () => act(async () => rootNode.unmount()),
    render: async () => {
      await act(async () => rootNode.render(createElement(Probe)));
      await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    },
  };
}

test('B-M8 连接进行中再次 start 被拒绝：并发链不得启动，收尾只触发一次 onAllConnected', async () => {
  const restore = installDom();
  let resolveA;
  const seen = [];
  const probe = mountProbe({
    connectMock: (name) => {
      seen.push(name);
      if (name === 'A') return new Promise((resolve) => { resolveA = resolve; });
      return Promise.resolve({ type: 'connected', name });
    },
  });
  try {
    await probe.render();
    let first;
    await act(async () => { first = probe.flow.start(['A']); });
    assert.equal(first, true);
    assert.deepEqual(seen, ['A']);

    let second;
    await act(async () => { second = probe.flow.start(['B']); });
    assert.equal(second, false, '在途流程必须拒绝新的 start');
    assert.deepEqual(seen, ['A'], 'B 不得在 A 链在途时被连接');

    await act(async () => { resolveA({ type: 'connected', name: 'A' }); });
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    assert.equal(probe.calls.allConnected, 1, '收尾恰好触发一次 onAllConnected');
    assert.deepEqual(probe.calls.aborted, []);

    // 成功终结点也必须复位守卫（检视 208418900）：若只在 abort/cancel 分支复位，成功收尾后
    // start 永远返回 false，抽屉里其余卡片的连接按钮永久禁用，只能重挂载恢复。
    let third;
    await act(async () => { third = probe.flow.start(['B']); });
    assert.equal(third, true, '成功收尾后守卫必须释放，否则其余卡片永久无法发起连接');
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    assert.deepEqual(seen, ['A', 'B']);
    assert.equal(probe.calls.allConnected, 2, '新链收尾再次触发 onAllConnected');
  } finally {
    await probe.unmount();
    restore();
  }
});

test('B-M8 停在凭据弹窗时 start 被拒绝，cancel 后可重新发起', async () => {
  const restore = installDom();
  const seen = [];
  const probe = mountProbe({
    connectMock: (name) => {
      seen.push(name);
      return name === 'A'
        ? Promise.resolve({ type: 'connected', name: 'A', credentialsRequired: true })
        : Promise.resolve({ type: 'connected', name });
    },
  });
  try {
    await probe.render();
    let first;
    await act(async () => { first = probe.flow.start(['A']); });
    assert.equal(first, true);
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    assert.ok(probe.flow.tokenTarget, 'A 停在凭据弹窗');
    assert.equal(probe.flow.active, true, '弹窗窗口内 active 保持 true（queue 是空 rest 数组，[] !== null）');

    let second;
    await act(async () => { second = probe.flow.start(['B']); });
    assert.equal(second, false, '弹窗窗口内必须拒绝新的 start');
    assert.deepEqual(seen, ['A']);

    await act(async () => { probe.flow.cancel(); });
    assert.deepEqual(probe.calls.aborted, ['cancelled']);
    assert.equal(probe.flow.tokenTarget, null);

    let third;
    await act(async () => { third = probe.flow.start(['B']); });
    assert.equal(third, true, '取消后守卫释放，可以重新发起');
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    assert.deepEqual(seen, ['A', 'B']);
    assert.equal(probe.calls.allConnected, 1);
    assert.deepEqual(probe.calls.aborted, ['cancelled']);
  } finally {
    await probe.unmount();
    restore();
  }
});

test('B-M8 串行名单按序连接，完成/硬失败后守卫释放可再次发起', async () => {
  const restore = installDom();
  const seen = [];
  let failing = true;
  const probe = mountProbe({
    connectMock: (name) => {
      seen.push(name);
      if (failing) return Promise.resolve(null);
      return Promise.resolve({ type: 'connected', name });
    },
  });
  try {
    await probe.render();
    // 硬失败中止 → 守卫释放 → 重试成功链
    let first;
    await act(async () => { first = probe.flow.start(['A']); });
    assert.equal(first, true);
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    assert.deepEqual(probe.calls.aborted, ['failed']);
    assert.equal(probe.calls.allConnected, 0);

    failing = false;
    let second;
    await act(async () => { second = probe.flow.start(['B', 'A']); });
    assert.equal(second, true, '硬失败后守卫必须释放，调用方才能重试');
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    assert.deepEqual(seen, ['A', 'B', 'A']);
    assert.equal(probe.calls.allConnected, 1);
    assert.deepEqual(probe.calls.aborted, ['failed']);
  } finally {
    await probe.unmount();
    restore();
  }
});

test('B-M8 空名单 start([]) 同步收尾：onAllConnected 在 start 返回前触发，守卫随即释放', async () => {
  const restore = installDom();
  const probe = mountProbe({ connectMock: async (name) => ({ type: 'connected', name }) });
  try {
    await probe.render();
    let first;
    await act(async () => { first = probe.flow.start([]); });
    assert.equal(first, true);
    // 这是 CR-001 的语义根源：空名单不走任何 await，收尾闭包在 start 返回之前就执行完——
    // 「start 接受后才写请求指针」的调用方（ExtensionPickerPanel.handleReconnectPlugin）
    // 必须在 start 前自检空名单，否则指针写入落在链终结之后，收尾闭包读不到本次请求。
    assert.equal(probe.calls.allConnected, 1, '空名单在 start 返回之前同步触发 onAllConnected');
    assert.deepEqual(probe.calls.aborted, []);
    let second;
    await act(async () => { second = probe.flow.start(['A']); });
    assert.equal(second, true, '同步收尾已复位守卫，新链可正常发起');
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    assert.equal(probe.calls.allConnected, 2);
  } finally {
    await probe.unmount();
    restore();
  }
});

test('B-M8 McpPickerDrawer 只在 start 被接受时点亮连接中态，流程在途禁用其余连接按钮', async () => {
  const source = await readFile(
    fileURLToPath(new URL('src/components/ConnectorMarket/McpPickerDrawer.tsx', root)),
    'utf8',
  );
  assert.match(
    source,
    /if \(connectFlow\.start\(\[mcp\.runtimePackageName \|\| mcp\.id\]\)\) setConnectingId\(mcp\.id\)/,
    'connectingId must only be set when the single-flight guard accepted the flow',
  );
  assert.match(
    source,
    /const connectBlocked = connecting \|\| \(connectFlowInFlight && connectingId !== mcp\.id\)/,
    'other connect buttons must be blocked while a connect chain is in flight',
  );
  assert.match(
    source,
    /text: connectBlocked \? t\('connectorMarket\.card\.connecting'\) : t\('connectorMarket\.card\.connect'\)/,
    'blocked connect buttons must read 连接中 instead of a bare dead 连接',
  );
  assert.match(
    source,
    /disabled: connectBlocked/,
    'blocked connect buttons must be disabled while a connect chain is in flight',
  );
});
