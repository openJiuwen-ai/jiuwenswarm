import assert from 'node:assert/strict';
import test from 'node:test';
import { JSDOM } from 'jsdom';
import { createServer } from 'vite';

// 通知铃铛 store 行为回归：poll 三态（成功/旧网关降级/其他错误静默）、
// markRead/remove 的乐观更新口径（unreadCount 从全量扣减，不按本地列表重算）、
// autoReadActiveSession 前台会话过滤、clearUnreadDotsFor 的蓝点联动。

const vite = await createServer({
  configFile: false,
  cacheDir: 'node_modules/.cache/notification-store/vite',
  server: { middlewareMode: true, hmr: false, watch: null },
  define: { 'import.meta.env.DEV': false },
});
let modules;
try {
  modules = await Promise.all([
    vite.ssrLoadModule('/src/stores/notificationStore.ts'),
    vite.ssrLoadModule('/src/services/webClient.ts'),
    vite.ssrLoadModule('/src/stores/chatStore.ts'),
    vite.ssrLoadModule('/src/features/notifications/unreadDots.ts'),
  ]);
} finally {
  await vite.close();
}
const [{ useNotificationStore }, { webClient }, { useChatStore }, dots] = modules;
const initialState = useNotificationStore.getState();
const initialChat = useChatStore.getState();

const item = (nid, extra = {}) => ({
  nid,
  user_id: 'u1',
  source: 'session_turn',
  result: 'completed',
  title: `t-${nid}`,
  session_id: 'sess-1',
  request_id: nid,
  run_id: null,
  job_id: null,
  job_name: null,
  artifact_count: 0,
  read_at: null,
  created_at: '2026-12-15T10:00:00.000Z',
  ...extra,
});

function withDom(run) {
  return async () => {
    const dom = new JSDOM('<!doctype html><html><body></body></html>', { url: 'http://localhost/' });
    const calls = [];
    const saved = new Map();
    for (const [name, value] of Object.entries({
      window: dom.window,
      document: dom.window.document,
      localStorage: dom.window.localStorage,
      CustomEvent: dom.window.CustomEvent,
      Event: dom.window.Event,
    })) {
      saved.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
      Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
    }
    const originalRequest = webClient.request;
    useNotificationStore.setState(initialState, true);
    useChatStore.setState({ activeSessionId: null }, false);
    try {
      await run({
        calls,
        request: (impl) => {
          webClient.request = async (method, params, options) => {
            calls.push({ method, params, options });
            return impl(method, params);
          };
        },
      });
    } finally {
      webClient.request = originalRequest;
      useNotificationStore.setState(initialState, true);
      useChatStore.setState({ activeSessionId: initialChat.activeSessionId }, false);
      for (const [name, descriptor] of saved) {
        if (descriptor) Object.defineProperty(globalThis, name, descriptor);
        else delete globalThis[name];
      }
      dom.window.close();
    }
  };
}

test('poll 成功：列表/未读数/available 就位，方法走 notification.list', withDom(async ({ calls, request }) => {
  request(async () => ({ items: [item('n1'), item('n2', { read_at: '2026-12-15T09:00:00.000Z' })], unread_count: 5 }));
  await useNotificationStore.getState().poll();
  const s = useNotificationStore.getState();
  assert.equal(s.available, true);
  assert.equal(s.loading, false);
  assert.equal(s.items.length, 2);
  assert.equal(s.unreadCount, 5);
  assert.equal(calls[0].method, 'notification.list');
}));

test('poll 命中旧网关 404：降级隐藏铃铛', withDom(async ({ request }) => {
  useNotificationStore.setState({ available: true });
  request(async () => {
    throw new Error('HTTP 404 Not Found');
  });
  await useNotificationStore.getState().poll();
  assert.equal(useNotificationStore.getState().available, false);
}));

test('poll 其他错误：静默重试不降级', withDom(async ({ request }) => {
  useNotificationStore.setState({ available: true });
  request(async () => {
    throw new Error('connection unavailable boom');
  });
  await useNotificationStore.getState().poll();
  const s = useNotificationStore.getState();
  assert.equal(s.available, true);
  assert.equal(s.loading, false);
}));

test('markRead 乐观更新：read_at 置位、未读从全量扣减、请求带 ids', withDom(async ({ calls, request }) => {
  request(async () => ({}));
  useNotificationStore.setState({
    available: true,
    items: [item('n1'), item('n2')],
    unreadCount: 30,
  });
  await useNotificationStore.getState().markRead(['n1']);
  const s = useNotificationStore.getState();
  assert.ok(s.items.find((x) => x.nid === 'n1').read_at);
  assert.equal(s.items.find((x) => x.nid === 'n2').read_at, null);
  assert.equal(s.unreadCount, 29);
  assert.deepEqual(calls[0], { method: 'notification.read', params: { ids: ['n1'] }, options: undefined });
}));

test('remove 未读扣减口径与 markRead 一致：本地列表外未读不丢', withDom(async ({ calls, request }) => {
  request(async () => ({ deleted: 1 }));
  useNotificationStore.setState({
    available: true,
    // 服务端未读 30，本地列表仅 2 条（模拟 20 条窗口外的未读）
    items: [item('n1'), item('n2')],
    unreadCount: 30,
  });
  await useNotificationStore.getState().remove(['n1']);
  const s = useNotificationStore.getState();
  assert.equal(s.items.length, 1);
  assert.equal(s.unreadCount, 29);
  assert.equal(calls[0].method, 'notification.delete');
}));

test('autoReadActiveSession：前台会话未读即刻标已读并联动请求', withDom(async ({ calls, request }) => {
  request(async () => ({}));
  useChatStore.setState({ activeSessionId: 'sess-1' }, false);
  useNotificationStore.setState({
    available: true,
    items: [item('n1', { session_id: 'sess-1' }), item('n2', { session_id: 'sess-2' })],
    unreadCount: 2,
  });
  await useNotificationStore.getState().autoReadActiveSession();
  const s = useNotificationStore.getState();
  assert.ok(s.items.find((x) => x.nid === 'n1').read_at);
  assert.equal(s.items.find((x) => x.nid === 'n2').read_at, null);
  assert.equal(s.unreadCount, 1);
  assert.equal(calls[0].method, 'notification.read');
}));

test('通知已读/删除联动清侧栏蓝点：localStorage 与事件', withDom(async ({ request }) => {
  request(async () => ({}));
  localStorage.setItem(dots.SESSION_UNREAD_KEY, JSON.stringify(['sess-1', 'sess-2']));
  const events = [];
  window.addEventListener(dots.SESSION_UNREAD_CHANGED_EVENT, (e) => events.push(e));
  useNotificationStore.setState({
    available: true,
    items: [item('n1', { session_id: 'sess-1' })],
    unreadCount: 1,
  });
  await useNotificationStore.getState().remove(['n1']);
  assert.equal(localStorage.getItem(dots.SESSION_UNREAD_KEY), JSON.stringify(['sess-2']));
  assert.equal(events.length, 1);
}));


test('loadMore：末条 id 游标透传，追加去重', withDom(async ({ calls, request }) => {
  request(async (_method, params) => {
    if (params && params.before_id) {
      assert.equal(params.before_id, 6);
      return { items: [item('n6', { id: 5 }), item('n5', { id: 4 })] };
    }
    return { items: [], unread_count: 0 };
  });
  useNotificationStore.setState({
    available: true,
    items: [item('n1', { id: 10 }), item('n2', { id: 9 }), item('n3', { id: 6 })],
    unreadCount: 0,
    hasMore: true,
  });
  await useNotificationStore.getState().loadMore();
  const s = useNotificationStore.getState();
  assert.equal(s.items.length, 5);
  assert.deepEqual(s.items.map((x) => x.nid), ['n1', 'n2', 'n3', 'n6', 'n5']);
  assert.equal(calls[0].method, 'notification.list');
  assert.equal(calls[0].params.limit, 20);
  assert.equal(s.hasMore, false);
}));

test('loadMore：不足一页置 hasMore=false；整页保持 true', withDom(async ({ request }) => {
  request(async () => ({ items: Array.from({ length: 20 }, (_, i) => item(`p-${i}`, { id: 100 - i })) }));
  useNotificationStore.setState({
    available: true,
    items: [item('n1', { id: 200 })],
    unreadCount: 0,
    hasMore: true,
  });
  await useNotificationStore.getState().loadMore();
  assert.equal(useNotificationStore.getState().hasMore, true);
}));

test('loadMore：无更多/加载中不请求', withDom(async ({ calls, request }) => {
  request(async () => ({ items: [] }));
  useNotificationStore.setState({ available: true, items: [item('n1', { id: 1 })], hasMore: false });
  await useNotificationStore.getState().loadMore();
  useNotificationStore.setState({ hasMore: true, loading: true });
  await useNotificationStore.getState().loadMore();
  assert.equal(calls.length, 0);
}));

test('poll 合并去重：已展开页不被整体替换冲掉', withDom(async ({ request }) => {
  request(async () => ({
    // 首页最新 2 条（其中 n1 与已展开重叠——nid 相同刷新内容）
    items: [item('n1', { id: 30, title: 't-n1-new' }), item('n2', { id: 29 })],
    unread_count: 3,
  }));
  useNotificationStore.setState({
    available: true,
    items: [
      item('n1', { id: 30 }),
      item('n2', { id: 29 }),
      item('n3', { id: 28 }),
      item('n4', { id: 27 }),
    ],
    unreadCount: 3,
    hasMore: false,
  });
  await useNotificationStore.getState().poll();
  const s = useNotificationStore.getState();
  // 首页 2 条 + 旧尾部 2 条（nid 去重），标题取新帧。
  assert.deepEqual(s.items.map((x) => x.nid), ['n1', 'n2', 'n3', 'n4']);
  assert.equal(s.items[0].title, 't-n1-new');
  assert.equal(s.items.length, 4);
  // 服务首页仅 2 条（页未满）→ 无更多页。
  assert.equal(s.hasMore, false);
}));
