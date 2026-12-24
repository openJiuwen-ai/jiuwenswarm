// 回归测试：历史恢复的 cursor 分页协议。
//
// 这三条用例锁定 PR #12920 的主功能行为——没有它们，任何一次「顺手重构」
// 都可以在测试全绿的情况下把恢复链改回「读空 ack」或「翻一页就停」。
//
// 覆盖（对应检视意见 CR-12920-001）：
//   1. 三批游标推进后 has_more=false 正常终止，条目全量落屏
//   2. error 帧触发 reject，且三条容错文案保留已拉取条目并停止翻页
//   3. done 帧迟迟不到时，超时分支终止翻页且已到条目仍然落屏
import assert from "node:assert/strict";

import { CliPiAppState } from "../dist/app-state.js";
import { handleIncomingFrame } from "../dist/core/event-handlers.js";

/** TUI 的 history.get 是流式：ack 只回 accepted，数据靠 history.message 事件帧。 */
class FakeWsClient {
  requests = [];
  frames = [];

  /** @type {Array<{cursor: string|null, entries: any[], nextCursor: string|null, hasMore: boolean,
   *  snapshotId?: string}>} */
  pages = [];
  /** 每批的行为：normal = 正常回 done 帧；error = 回错误帧；silent = 什么都不回；
   *  partial = 只推条目、不回 done 帧（模拟 done 帧被主线程长任务堵住）；
   *  reject = 请求本身被 ws 层拒绝（服务端不会补 done 帧）。 */
  behaviors = [];
  state = null;

  async request(id, method, params) {
    this.requests.push({ id, method, params });
    if (method === "session.create" && params?.session_id) {
      return {
        type: "res",
        id,
        ok: true,
        payload: { session_id: params.session_id, mode: "code.normal", created: true },
      };
    }
    if (method === "history.get") {
      const started = this.requests.filter((r) => r.method === "history.get").length - 1;
      const page = this.pages[started];
      const behavior = this.behaviors[started] ?? "normal";
      if (behavior === "reject") {
        // ws 层拒绝时服务端不会补 done/error 帧，本批只能靠 reject 传播。
        throw new Error(page.requestErrorMessage);
      }
      if (behavior !== "silent" && page) {
        // 必须在本请求的微任务里回帧：restoreHistory 已是 fetchPage 之后的
        // Promise.race，晚一拍注入就会错过本批的 resolver 登记窗口。
        setImmediate(() => {
          const delegate = this.state.eventDelegate;
          // 服务端同一请求的所有帧带同一个 snapshot_id（router.py 用单一变量），
          // 这里按批给出，用于测「同 cursor 键上层叠的旧批帧必须被拒」。
          const snapshotId = page.snapshotId;
          for (const entry of page.entries) {
            delegate.pushHistoryEntry(
              entry,
              snapshotId ? { cursor: params.cursor ?? null, snapshotId } : undefined,
            );
          }
          if (behavior === "partial") return;
          const cursor = params.cursor ?? "";
          if (behavior === "error") {
            delegate.notifyHistoryPageError(
              cursor,
              new Error(page.errorMessage),
              undefined,
              snapshotId,
            );
          } else {
            delegate.notifyHistoryPageDone(
              cursor,
              {
                nextCursor: page.nextCursor,
                hasMore: page.hasMore,
              },
              undefined,
              snapshotId,
            );
          }
        });
      }
      return { type: "res", id, ok: true, payload: { accepted: true } };
    }
    return { type: "res", id, ok: true, payload: {} };
  }

  send(frame) {
    this.frames.push(frame);
  }

  disconnect() {}

  historyCursors() {
    return this.requests.filter((r) => r.method === "history.get").map((r) => r.params.cursor);
  }
}

async function bootState(sessionId) {
  const client = new FakeWsClient();
  const state = new CliPiAppState(client, sessionId);
  client.state = state;
  state.connectionStatus = "connected";
  const boot = state.bootSessionCreation;
  state.initializeBootSession();
  await boot;
  return { client, state };
}

/** restoreHistory 的 finally 里用 80ms 定时器落屏，留足余量再断言。 */
function settle(ms = 200) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** 覆写分页超时/重试配置；timeoutMs 为 null 表示回到默认 15s。 */
function setPageLimits({ timeoutMs, retries }) {
  if (timeoutMs === null || timeoutMs === undefined) {
    delete process.env.JIUWENSWARM_TUI_HISTORY_PAGE_TIMEOUT_MS;
  } else {
    process.env.JIUWENSWARM_TUI_HISTORY_PAGE_TIMEOUT_MS = String(timeoutMs);
  }
  if (retries === null || retries === undefined) {
    delete process.env.JIUWENSWARM_TUI_HISTORY_PAGE_MAX_RETRIES;
  } else {
    process.env.JIUWENSWARM_TUI_HISTORY_PAGE_MAX_RETRIES = String(retries);
  }
}

function textEntry(kind, id, content, seconds) {
  return {
    kind,
    id,
    sessionId: "restore_sess",
    content,
    at: `2026-12-01T00:00:${String(seconds).padStart(2, "0")}Z`,
  };
}

// ---------------------------------------------------------------------------
// 用例 1：游标推进 + 正常终止 + 全量落屏
// ---------------------------------------------------------------------------
{
  const { client, state } = await bootState("restore_sess");
  client.pages = [
    {
      entries: [textEntry("user", "u1", "最旧", 3)],
      nextCursor: "c1",
      hasMore: true,
    },
    {
      entries: [textEntry("assistant", "a1", "中间", 2)],
      nextCursor: "c2",
      hasMore: true,
    },
    {
      entries: [textEntry("user", "u2", "最新", 1)],
      nextCursor: null,
      hasMore: false,
    },
  ];

  await state.restoreHistory("restore_sess");
  await settle();

  assert.deepEqual(
    client.historyCursors(),
    [null, "c1", "c2"],
    "首页必须带 cursor:null 键，后续带上一批的 next_cursor，绝不下发 page_idx",
  );
  const requests = client.requests.filter((r) => r.method === "history.get");
  assert.equal(requests.length, 3, "has_more=false 后必须停止翻页，不能多发一批");
  for (const r of requests) {
    assert.ok("cursor" in r.params, "cursor 键必须显式存在（缺键会落到 page_idx 分支）");
    assert.equal("page_idx" in r.params, false, "绝不能下发 page_idx");
    assert.equal(r.params.limit, 50, "首页大小应为 50");
  }

  assert.deepEqual(
    state.getSnapshot().entries.map((e) => e.id),
    ["u2", "a1", "u1"],
    "三批条目必须全部落屏，并按时间升序（最新在下）",
  );

  state.stop();
  console.log("  ✓ 用例 1 游标推进与全量落屏");
}

// ---------------------------------------------------------------------------
// 用例 2：error 帧 —— 三条容错文案中断翻页但保留已拉取条目
// ---------------------------------------------------------------------------
{
  const { client, state } = await bootState("restore_sess");
  client.behaviors = ["normal", "error"];
  client.pages = [
    {
      entries: [textEntry("user", "kept1", "第一批保留", 2)],
      nextCursor: "c1",
      hasMore: true,
    },
    {
      entries: [],
      errorMessage: "invalid page_idx or session history not found",
      nextCursor: null,
      hasMore: false,
    },
    // 永远不该被请求：容错错误必须 break，而不是继续翻。
    { entries: [textEntry("user", "never", "不该出现", 1)], nextCursor: null, hasMore: false },
  ];

  await state.restoreHistory("restore_sess");
  await settle();

  assert.equal(
    client.historyCursors().length,
    2,
    "可容忍的错误必须 break 停止翻页，不能继续请求后续批次",
  );
  assert.deepEqual(
    state.getSnapshot().entries.map((e) => e.id),
    ["kept1"],
    "可容忍错误不得清空已拉取的条目，也不能吞掉本次恢复",
  );

  state.stop();
  console.log("  ✓ 用例 2 容错错误中断但保留已拉取条目");
}

// ---------------------------------------------------------------------------
// 用例 2b：不可容忍的错误必须向上抛出，但仍要落屏已拉取条目
// ---------------------------------------------------------------------------
{
  const { client, state } = await bootState("restore_sess");
  client.behaviors = ["normal", "error"];
  client.pages = [
    {
      entries: [textEntry("user", "kept2", "第一批保留", 2)],
      nextCursor: "c1",
      hasMore: true,
    },
    {
      entries: [],
      errorMessage: "boom: unexpected server fault",
      nextCursor: null,
      hasMore: false,
    },
  ];

  await assert.rejects(
    () => state.restoreHistory("restore_sess"),
    /boom: unexpected server fault/,
    "不在白名单内的错误必须向调用方抛出，不能被静默吞掉",
  );
  await settle();

  assert.deepEqual(
    state.getSnapshot().entries.map((e) => e.id),
    ["kept2"],
    "即使抛错，finally 兜底也必须把已拉取的条目落屏",
  );

  state.stop();
  console.log("  ✓ 用例 2b 不可容忍错误抛出且仍落屏");
}

// ---------------------------------------------------------------------------
// 用例 3：done 帧不来且重试被关掉 —— 超时终止、不再请求下一批
//
// 重试次数默认 1，这里显式设 0 才能锁住旧语义（超时即终止）。超时用环境变量缩到
// 1s（读取端有 1000ms 下限），避免每条用例真等 15s。
// ---------------------------------------------------------------------------
{
  setPageLimits({ timeoutMs: 1_000, retries: 0 });
  const { client, state } = await bootState("restore_sess");
  client.behaviors = ["silent"];
  const before = Date.now();

  await state.restoreHistory("restore_sess");
  const elapsed = Date.now() - before;
  await settle();

  assert.ok(elapsed >= 900, `超时分支应按配置的 1s 结束，实测 ${elapsed}ms`);
  assert.ok(elapsed < 5_000, `超时分支不应拖到 ws 层超时，实测 ${elapsed}ms`);
  assert.equal(client.historyCursors().length, 1, "重试关闭时超时应终止翻页，不再请求下一批");
  assert.equal(state.getSnapshot().lastError, null, "超时终止不应被当成一次失败上报给用户");

  state.stop();
  setPageLimits({ timeoutMs: null, retries: null });
  console.log("  ✓ 用例 3 重试关闭时超时终止翻页");
}

// ---------------------------------------------------------------------------
// 用例 3b：默认重试 1 次 —— 静默一页后重发同一 cursor 成功，恢复不截断且无重复
//
// 这是「15s 超时把恢复中途截断伪装成正常结束」的回归点：超时只重试本页，
// 不终止整次恢复；超时那一刻已经推进来的条目与重试重收的条目必须按 id 去重。
// ---------------------------------------------------------------------------
{
  setPageLimits({ timeoutMs: 1_000, retries: 1 });
  const { client, state } = await bootState("restore_sess");
  // 第 1 次请求只推 p1、不回 done 帧（超时）；重试的第 2 次把 p1 再推一遍并回 done；
  // 第 3 次是第二页。去重必须只留一条 p1。
  client.behaviors = ["partial", "normal", "normal"];
  client.pages = [
    { entries: [textEntry("user", "p1", "首页", 2)], nextCursor: "c1", hasMore: true },
    { entries: [textEntry("user", "p1", "首页", 2)], nextCursor: "c1", hasMore: true },
    { entries: [textEntry("assistant", "p2", "更早", 1)], nextCursor: null, hasMore: false },
  ];

  await state.restoreHistory("restore_sess");
  await settle();

  assert.deepEqual(
    client.historyCursors(),
    [null, null, "c1"],
    "超时后必须重发同一 cursor，成功后继续用服务端游标翻下一页",
  );
  assert.deepEqual(
    state.getSnapshot().entries.map((e) => e.id),
    ["p2", "p1"],
    "重试后慢到达的条目不得丢，重收的条目不得重复",
  );
  assert.equal(state.getSnapshot().lastError, null, "重试成功不应上报失败");

  state.stop();
  setPageLimits({ timeoutMs: null, retries: null });
  console.log("  ✓ 用例 3b 超时重试成功且不截断不重复");
}

// ---------------------------------------------------------------------------
// 用例 2c：请求被 ws 层拒绝 —— 必须立即以错误结束，而不是等满 15s 后静默截断
//
// 这是检视意见 Medium 1 的回归点：旧实现 `void this.request(...).catch(() => {})`
// 把 rejection 全吞掉，服务端又不补 done 帧，于是 Promise.race 只能等 15s 超时，
// 再以 {nextCursor:null, hasMore:false} 正常返回 —— 恢复「成功」但历史被悄悄截断。
// ---------------------------------------------------------------------------
{
  const { client, state } = await bootState("restore_sess");
  client.behaviors = ["reject"];
  client.pages = [{ requestErrorMessage: "socket not connected: history.get" }];
  const before = Date.now();

  await assert.rejects(
    () => state.restoreHistory("restore_sess"),
    /socket not connected: history\.get/,
    "ws 层拒绝必须传播给调用方，不能被静默吞成一次超时",
  );
  const elapsed = Date.now() - before;
  assert.ok(elapsed < 5_000, `拒绝应立即失败，不该等满 15s 超时，实测 ${elapsed}ms`);

  state.stop();
  console.log("  ✓ 用例 2c ws 层拒绝立即传播");
}

// ---------------------------------------------------------------------------
// 用例 4：done 帧必须按 session_id 归属 —— 其它会话的帧不得推进本会话的批次
//
// 检视意见 NH-12920-001 的回归点：首页批次的 resolver 键是空串（cursor:null），
// 切会话后新首页的键同样是空串。上一会话在途的 done 帧若按 cursor 直接配批，
// 会把旧会话的 next_cursor 灌给新会话，服务端回 InvalidHistoryCursor 使恢复失败一次。
// ---------------------------------------------------------------------------
{
  const { client, state } = await bootState("restore_sess");
  client.behaviors = ["silent"];
  client.pages = [
    { entries: [textEntry("user", "p1", "首页", 2)], nextCursor: "c1", hasMore: true },
    { entries: [], nextCursor: null, hasMore: false },
  ];

  const restore = state.restoreHistory("restore_sess");
  await settle(50);
  assert.equal(client.historyCursors().length, 1, "首页请求应在途等待 done 帧");
  // silent 模式下 client 不推条目，手动补一条，用于断言外部帧不会污染本会话结果。
  state.eventDelegate.pushHistoryEntry(textEntry("user", "p1", "首页", 2));

  // 别的会话的 done 帧：键同样是空串，但 session_id 不匹配，必须被忽略。
  state.eventDelegate.notifyHistoryPageDone(
    null,
    { nextCursor: "stale_cursor", hasMore: true },
    "other_sess",
  );
  await settle(50);
  assert.equal(
    client.historyCursors().length,
    1,
    "session_id 不匹配的 done 帧不得推进翻页（否则会拿旧会话的 cursor 请求下一批）",
  );

  // 本会话的 done 帧：正常配批并终止翻页。
  const settled = state.eventDelegate.notifyHistoryPageDone(
    null,
    { nextCursor: null, hasMore: false },
    "restore_sess",
  );
  void settled;
  const done = await Promise.race([
    restore.then(() => "restored"),
    settle(1_000).then(() => "timeout"),
  ]);
  await settle();

  assert.equal(done, "restored", "本会话的 done 帧必须配批，不能干等 15s 超时");
  assert.equal(
    client.historyCursors().length,
    1,
    "被忽略的外部帧不得触发额外请求；本会话帧 has_more=false 后也不该再翻页",
  );
  assert.deepEqual(
    state.getSnapshot().entries.map((e) => e.id),
    ["p1"],
    "被忽略的外部帧不得影响本会话已拉取的条目",
  );

  state.stop();
  console.log("  ✓ 用例 4 done 帧按 session_id 归属");
}

// ---------------------------------------------------------------------------
// 用例 5：帧不带 session_id 时仍要配批（向后兼容）
// ---------------------------------------------------------------------------
{
  const { client, state } = await bootState("restore_sess");
  client.behaviors = ["silent"];
  client.pages = [{ entries: [textEntry("user", "q1", "首页", 1)], nextCursor: null, hasMore: false }];

  const restore = state.restoreHistory("restore_sess");
  await settle(50);
  state.eventDelegate.pushHistoryEntry(textEntry("user", "q1", "首页", 1));
  state.eventDelegate.notifyHistoryPageDone(null, { nextCursor: null, hasMore: false });
  await restore;
  await settle();

  assert.deepEqual(
    state.getSnapshot().entries.map((e) => e.id),
    ["q1"],
    "缺 session_id 的帧不能被拒收，否则老服务端会一条历史都恢复不出来",
  );

  state.stop();
  console.log("  ✓ 用例 5 缺 session_id 的帧仍配批");
}

// ---------------------------------------------------------------------------
// 用例 6：切会话后旧批次必须收敛，且不得清掉新会话正在等待的 resolver
//
// 这是检视意见 NH-12920-R3-001 的回归点：给 resolver 加 owner 守卫后，旧批次的
// timeout 回调若「owner 不匹配就直接 return」，fetchPage 既不 resolve 也不 reject，
// 旧 restoreHistory 的 await 永久悬挂。同时旧批次的 finally 若无条件
// historyPageDoneResolvers.clear()，会把新会话刚登记的 resolver 一并清掉，
// 新恢复随后只能干等 15s 超时。
// ---------------------------------------------------------------------------
{
  // 重试关闭，超时缩到 1.2s：旧批 1.2s 到点，新批要到 1.65s 才到点，中间留出
  // 「靠 done 帧结算」的判定窗口，否则两个计时器几乎同时到点就测不出缺陷。
  setPageLimits({ timeoutMs: 1_200, retries: 0 });
  const { client, state } = await bootState("restore_sess");
  client.behaviors = ["silent", "silent"];
  client.pages = [
    { entries: [], nextCursor: null, hasMore: false },
    { entries: [], nextCursor: null, hasMore: false },
  ];

  // 旧会话：首页在途后不再有任何帧（模拟 done 帧随切会话丢失）。
  const stale = state.restoreHistory("restore_sess");
  await settle(50);
  assert.equal(client.historyCursors().length, 1, "旧会话首页请求应在途");

  // 两个批次的启动时刻必须拉开，理由见上：旧批到点后 450ms 新批才到点。
  await settle(400);

  // 切会话：新 restore 会 clear() 掉旧批次的 null 键 resolver 并登记自己的。
  const fresh = state.restoreHistory("sess_b");
  await settle(50);
  assert.equal(client.historyCursors().length, 2, "新会话首页请求应在途");
  state.eventDelegate.pushHistoryEntry(textEntry("user", "b1", "新会话", 1));

  // 旧批次只能靠自己的超时收敛（done 帧已随切会话丢失）。
  const staleOutcome = await Promise.race([
    stale.then(() => "settled"),
    settle(1_600).then(() => "hung"),
  ]);
  assert.equal(
    staleOutcome,
    "settled",
    "切会话后旧批次必须在超时后收敛，不能永久悬挂在 await 上",
  );

  // 旧批次收敛时走过 finally，但新一代 token 已在跑 —— 不得清掉新会话的 resolver。
  state.eventDelegate.notifyHistoryPageDone(null, { nextCursor: null, hasMore: false }, "sess_b");
  // 给 300ms 窗口：新批自身超时还剩约 400ms，若 resolver 已被清掉，这窗口内不可能结算。
  const freshOutcome = await Promise.race([
    fresh.then(() => "settled"),
    settle(300).then(() => "hung"),
  ]);
  await settle();

  assert.equal(
    freshOutcome,
    "settled",
    "旧批次的 finally 不得清掉新会话的 resolver，否则新恢复要再干等 15s",
  );
  assert.deepEqual(
    state.getSnapshot().entries.map((e) => e.id),
    ["b1"],
    "旧批次的收尾不得污染新会话已拉取的条目",
  );

  state.stop();
  setPageLimits({ timeoutMs: null, retries: null });
  console.log("  ✓ 用例 6 切会话后旧批次收敛且不影响新会话");
}

// ---------------------------------------------------------------------------
// 用例 7：走真实解析路径的原始帧仍要能配批（NH-12920-R3-002）
//
// 用例 4/5 直调 delegate.notifyHistoryPageDone 绕过了 handleIncomingFrame 的
// frameSessionId 提取层。这里投递原始 event 帧，锁住「经真实解析路径的 done 帧
// 依旧能推进翻页」——提取层若把 session_id 归一错（例如把空串当有效 id），
// 本用例会失败。
// ---------------------------------------------------------------------------
{
  const { client, state } = await bootState("restore_sess");
  client.behaviors = ["silent", "silent"];
  client.pages = [
    { entries: [], nextCursor: "c1", hasMore: true },
    { entries: [], nextCursor: null, hasMore: false },
  ];

  const restore = state.restoreHistory("restore_sess");
  await settle(50);
  assert.equal(client.historyCursors().length, 1, "首页请求应在途等待 done 帧");

  // 原始帧：模拟服务端 _dispatch_history_stream 的 done 帧形态。
  handleIncomingFrame(state.eventDelegate, {
    type: "event",
    event: "history.message",
    payload: {
      event_type: "history.message",
      status: "done",
      session_id: "restore_sess",
      cursor: null,
      next_cursor: "c1",
      has_more: true,
    },
  });
  await settle(50);
  assert.deepEqual(
    client.historyCursors(),
    [null, "c1"],
    "经真实解析路径的 done 帧必须配批并推进游标",
  );

  // 第二帧同样走原始路径，且 session_id 用空串（老服务端可能只给空值）。
  handleIncomingFrame(state.eventDelegate, {
    type: "event",
    event: "history.message",
    payload: {
      event_type: "history.message",
      status: "done",
      session_id: "",
      cursor: "c1",
      next_cursor: null,
      has_more: false,
    },
  });
  const outcome = await Promise.race([
    restore.then(() => "settled"),
    settle(1_000).then(() => "hung"),
  ]);
  assert.equal(outcome, "settled", "空串 session_id 的帧不得被拒收，否则老服务端恢复不了");

  state.stop();
  console.log("  ✓ 用例 7 原始帧经真实解析路径仍能配批");
}

// ---------------------------------------------------------------------------
// 用例 8：同 cursor 键上另一快照的 done 帧必须被拒收
//
// 检视意见 mulderlover 2026-12-22 的回归点：settleHistoryPageResolvers 原本只比
// cursor 键 + owner token + session_id。同一会话里首页的 bonded 键永远是空串，
// 若该键上层叠了另一个服务端请求的 done 帧（历史文件增长后快照已变），旧实现会
// 拿那一帧的 next_cursor 当本批结果，把恢复接到错误的快照位置上。
// 服务端同一请求的所有帧共用一个 snapshot_id（router.py 用单一变量），
// 因此「快照不同 ⇒ 一定不是本批」是可靠判据。
// ---------------------------------------------------------------------------
{
  setPageLimits({ timeoutMs: 1_200, retries: 0 });
  const { client, state } = await bootState("restore_sess");
  client.behaviors = ["silent"];
  client.pages = [{ entries: [], nextCursor: null, hasMore: false }];

  const restore = state.restoreHistory("restore_sess");
  await settle(50);
  assert.equal(client.historyCursors().length, 1, "首页请求应在途");

  // 本批的条目帧先到，把 resolver 的快照标记钉成 snap_old。
  state.eventDelegate.pushHistoryEntry(textEntry("user", "s1", "本批", 1), {
    cursor: null,
    snapshotId: "snap_old",
  });

  // 另一个快照的 done 帧落到同一个空串键上：必须被丢弃，且 resolver 要留着。
  state.eventDelegate.notifyHistoryPageDone(
    null,
    { nextCursor: "stale_cursor", hasMore: true },
    "restore_sess",
    "snap_new",
  );
  await settle(50);
  assert.equal(
    client.historyCursors().length,
    1,
    "快照不同的 done 帧不得推进翻页（否则会拿另一快照的 cursor 请求下一批）",
  );
  const stillPending = await Promise.race([
    restore.then(() => "settled"),
    settle(100).then(() => "pending"),
  ]);
  assert.equal(stillPending, "pending", "被拒的帧不得结算本批，本批应继续等自己的 done 帧");

  // 本批真正的 done 帧：正常结算。
  state.eventDelegate.notifyHistoryPageDone(
    null,
    { nextCursor: null, hasMore: false },
    "restore_sess",
    "snap_old",
  );
  const outcome = await Promise.race([
    restore.then(() => "settled"),
    settle(1_000).then(() => "hung"),
  ]);
  await settle();

  assert.equal(outcome, "settled", "本批自己的 done 帧必须能结算，不能因校验而悬挂");
  assert.deepEqual(
    state.getSnapshot().entries.map((e) => e.id),
    ["s1"],
    "被拒帧不得污染本批已拉取的条目",
  );

  state.stop();
  setPageLimits({ timeoutMs: null, retries: null });
  console.log("  ✓ 用例 8 另一快照的 done 帧被拒收");
}

// ---------------------------------------------------------------------------
// 用例 8b：同一 cursor 键先后出现两个快照时必须退让，改用老口径配批
//
// 真实场景：本页超时后重发同一 cursor，期间历史文件已增长，服务端换了新快照。
// 此时键上既有旧快照的迟到条目，也有新快照的条目，无法判定哪个属于「本批」。
// 校验若在这时仍然坚持比对，会把本批真正生效的 done 帧拒掉 —— 本页白等一次超时，
// 重试用尽后恢复被伪装成正常结束，正是这条链路一直在修的截断。故退让：
// 一旦同键出现第二个快照，本批永久关闭快照校验。
// ---------------------------------------------------------------------------
{
  setPageLimits({ timeoutMs: 1_200, retries: 0 });
  const { client, state } = await bootState("restore_sess");
  client.behaviors = ["silent"];
  client.pages = [{ entries: [], nextCursor: null, hasMore: false }];

  const restore = state.restoreHistory("restore_sess");
  await settle(50);

  state.eventDelegate.pushHistoryEntry(textEntry("user", "r1", "旧快照", 2), {
    cursor: null,
    snapshotId: "snap_old",
  });
  state.eventDelegate.pushHistoryEntry(textEntry("user", "r2", "新快照", 1), {
    cursor: null,
    snapshotId: "snap_new",
  });
  state.eventDelegate.notifyHistoryPageDone(
    null,
    { nextCursor: null, hasMore: false },
    "restore_sess",
    "snap_new",
  );

  const outcome = await Promise.race([
    restore.then(() => "settled"),
    settle(1_000).then(() => "hung"),
  ]);
  await settle();

  assert.equal(
    outcome,
    "settled",
    "同键出现两个快照后必须退让放行，否则本批真 done 帧被拒、本页白等超时",
  );
  assert.deepEqual(state.getSnapshot().entries.map((e) => e.id), ["r2", "r1"]);

  state.stop();
  setPageLimits({ timeoutMs: null, retries: null });
  console.log("  ✓ 用例 8b 同键换快照后退让配批");
}

// ---------------------------------------------------------------------------
// 用例 8c：帧与条目都不带 snapshot_id 时不得拦截（向后兼容老服务端）
//
// 老服务端（或任何未下发 snapshot_id 的帧）走这条路：resolver 从未被回填快照，
// 校验必须整体跳过，否则一条历史都恢复不出来。
// ---------------------------------------------------------------------------
{
  setPageLimits({ timeoutMs: 1_200, retries: 0 });
  const { client, state } = await bootState("restore_sess");
  client.behaviors = ["silent"];
  client.pages = [{ entries: [], nextCursor: null, hasMore: false }];

  const restore = state.restoreHistory("restore_sess");
  await settle(50);
  state.eventDelegate.pushHistoryEntry(textEntry("user", "n1", "无快照", 1));
  state.eventDelegate.notifyHistoryPageDone(
    null,
    { nextCursor: null, hasMore: false },
    "restore_sess",
    "snap_any",
  );

  const outcome = await Promise.race([
    restore.then(() => "settled"),
    settle(1_000).then(() => "hung"),
  ]);
  await settle();

  assert.equal(outcome, "settled", "本批未回填快照时必须放行，否则老服务端恢复不了");
  assert.deepEqual(state.getSnapshot().entries.map((e) => e.id), ["n1"]);

  state.stop();
  setPageLimits({ timeoutMs: null, retries: null });
  console.log("  ✓ 用例 8c 缺 snapshot_id 时仍配批");
}

console.log("history restore pagination tests passed");