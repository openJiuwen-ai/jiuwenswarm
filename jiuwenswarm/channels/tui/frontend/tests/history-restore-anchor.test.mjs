// 回归测试：历史恢复期间必须跳过 transcript 滚动锚定补偿。
//
// 背景（issue #9110）：`AppScreen.render()` 里有一段「行数变了就把滚动偏移量补回去」的
// 锚定逻辑，原本只在底部追加内容时才对。历史分页恢复插入的是**更老的、按时间戳重排后
// 落到数组中间**的内容——既不改变首条 id、也不改变末条 id，底部那几行一格没动。于是
// 每一页补进来的行数都被当成「底部追加」累加进偏移量，一次滚轮就能把视口顶飞出几屏。
//
// 修复引入 `AppSnapshot.historyRestoring`：恢复期间（含退出恢复态的那一过渡帧）整段跳过
// 补偿，恢复结束后恢复双向补偿。本文件锁定这两个面：
//   1. `historyRestoring` 的置位与四条清除路径（正常完成 / metadata 失败 / 翻页失败 /
//      可忽略错误），任一条漏清都会让锚定补偿被永久关掉。
//   2. 渲染层在恢复期跳过、退出帧跳过、恢复后双向补偿（含行数收缩时负向补）。
import assert from "node:assert/strict";

import { CliPiAppState } from "../dist/app-state.js";
import { AppScreen } from "../dist/ui/app-screen.js";
import { CommandService } from "../dist/core/commands/CommandService.js";

// ---------------------------------------------------------------------------
// 测试替身
// ---------------------------------------------------------------------------

/** 后端 history 记录的最小形态：user role + content 即可被 parseHistoryFrame 接受。 */
function userMessage(id, content, seconds) {
  return {
    role: "user",
    content,
    id,
    session_id: "restore_sess",
    timestamp: `2026-12-01T00:00:${String(seconds).padStart(2, "0")}Z`,
  };
}


/**
 * 最小 ws 客户端。
 *
 * `history.get` 的 ack 直接带 `messages`，走 restoreHistory 里的「老链路兼容分支」：
 * 数据同步解析、不依赖 `history.message` 事件的 done 帧，避免测试和事件时序耦合。
 */
class FakeWsClient {
  requests = [];

  /** 每次 `history.get` 的返回体，按调用序号取；元素为 Error 时该页直接 reject。 */
  pages = [];

  /** `session.get_metadata` 的返回体；为 Error 时直接 reject。 */
  metadata = { mode: "code.normal", project_dir: "" };

  onFrame() {
    return () => {};
  }

  onStatusChange() {
    return () => {};
  }

  connect() {}

  disconnect() {}

  send() {}

  cancelRequest() {}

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
    if (method === "session.get_metadata") {
      if (this.metadata instanceof Error) throw this.metadata;
      return { type: "res", id, ok: true, payload: this.metadata };
    }
    if (method === "history.get") {
      // 按 page_idx 对齐，避免被 boot 阶段的一次恢复消耗掉序号。
      const pageIdx = params?.page_idx ?? 1;
      const page = this.pages[pageIdx - 1];
      if (page instanceof Error) throw page;
      if (page) return { type: "res", id, ok: true, payload: page };
      // 未登记的页返回一条即可收尾的记录。空 messages 会掉进「等 done 帧」分支，
      // 要等 15s 页超时才收场，boot 阶段会一直停在恢复态。
      return {
        type: "res",
        id,
        ok: true,
        payload: { messages: [userMessage("boot", "boot", 0)], total_pages: pageIdx, page_idx: pageIdx },
      };
    }
    return { type: "res", id, ok: true, payload: {} };
  }
}

async function bootState(sessionId) {
  const client = new FakeWsClient();
  const state = new CliPiAppState(client, sessionId);
  state.connectionStatus = "connected";
  const boot = state.bootSessionCreation;
  state.initializeBootSession();
  await boot;
  // boot 自身会触发一次历史恢复；等它收尾（尾部 80ms 定时器）再交给用例。
  await settle();
  assert.equal(
    state.getSnapshot().historyRestoring,
    false,
    "boot 结束后应已退出恢复态，否则后续用例的初始态不可信",
  );
  client.requests.length = 0;
  return { client, state };
}

/** restoreHistory 尾部用 80ms 定时器落屏并退出恢复态，留足余量再断言。 */
function settle(ms = 250) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function pageOf(messages, totalPages, pageIdx) {
  return { messages, total_pages: totalPages, page_idx: pageIdx };
}

// ---------------------------------------------------------------------------
// 用例 1：恢复一开始就置位，正常完成后清除
// ---------------------------------------------------------------------------
{
  const { client, state } = await bootState("restore_sess");
  // 把 metadata 卡住，用来观察「恢复进行中」的中间态。
  let releaseMetadata;
  const gate = new Promise((resolve) => {
    releaseMetadata = resolve;
  });
  const pending = {
    mode: "code.normal",
    project_dir: "",
  };
  client.metadata = pending;
  const realRequest = client.request.bind(client);
  client.request = async (id, method, params) => {
    if (method === "session.get_metadata") {
      await gate;
    }
    return realRequest(id, method, params);
  };
  client.pages = [pageOf([userMessage("u1", "最早的一条", 1)], 1, 1)];

  assert.equal(state.getSnapshot().historyRestoring, false, "初始应为非恢复态");

  const restoring = state.restoreHistory("restore_sess");
  // restoreHistory 在第一个 await 之前同步置位。
  assert.equal(
    state.getSnapshot().historyRestoring,
    true,
    "restoreHistory 一发起就必须置位，否则首批插入会被当成底部追加补偿",
  );

  releaseMetadata();
  await restoring;
  await settle();
  assert.equal(state.getSnapshot().historyRestoring, false, "正常完成后必须退出恢复态");

  console.log("✓ 恢复态在发起时置位、正常完成后清除");
}

// ---------------------------------------------------------------------------
// 用例 2：多页翻完后条目全量落屏，且恢复态已清除
// ---------------------------------------------------------------------------
{
  const { client, state } = await bootState("restore_sess");
  client.pages = [
    pageOf([userMessage("u1", "第一页", 10)], 2, 1),
    pageOf([userMessage("u2", "第二页", 20)], 2, 2),
  ];

  await state.restoreHistory("restore_sess");
  await settle();

  const snapshot = state.getSnapshot();
  assert.equal(snapshot.historyRestoring, false);
  const ids = snapshot.entries.filter((e) => e.kind === "user").map((e) => e.id);
  assert.ok(ids.includes("u1"), `第一页条目应落屏，实际 ${JSON.stringify(ids)}`);
  assert.ok(ids.includes("u2"), `第二页条目应落屏，实际 ${JSON.stringify(ids)}`);
  assert.equal(
    client.requests.filter((r) => r.method === "history.get").length,
    2,
    "total_pages=2 时应恰好翻两页",
  );

  console.log("✓ 多页翻完后条目全量落屏且退出恢复态");
}

// ---------------------------------------------------------------------------
// 用例 3：metadata 读取失败 —— 必须清标志再抛
// ---------------------------------------------------------------------------
{
  const { client, state } = await bootState("restore_sess");
  client.metadata = new Error("metadata unavailable");

  await assert.rejects(
    () => state.restoreHistory("restore_sess"),
    /历史未恢复|history was not restored/,
    "metadata 失败应抛出本地化错误",
  );
  assert.equal(
    state.getSnapshot().historyRestoring,
    false,
    "metadata 失败路径漏清标志会让锚定补偿被永久关掉",
  );

  console.log("✓ metadata 失败后恢复态已清除");
}

// ---------------------------------------------------------------------------
// 用例 4：翻页中途失败（非可忽略错误）—— 必须清标志再抛
// ---------------------------------------------------------------------------
{
  const { client, state } = await bootState("restore_sess");
  client.pages = [
    pageOf([userMessage("u1", "第一页", 10)], 2, 1),
    new Error("history backend exploded"),
  ];

  await assert.rejects(
    () => state.restoreHistory("restore_sess"),
    /history backend exploded/,
    "非可忽略的翻页错误应向上抛出",
  );
  assert.equal(
    state.getSnapshot().historyRestoring,
    false,
    "翻页失败路径漏清标志会让锚定补偿被永久关掉",
  );

  console.log("✓ 翻页中途失败后恢复态已清除");
}

// ---------------------------------------------------------------------------
// 用例 5：可忽略的翻页错误 —— 不抛，保留已拉条目，且清标志
// ---------------------------------------------------------------------------
{
  const { client, state } = await bootState("restore_sess");
  client.pages = [
    pageOf([userMessage("u1", "第一页", 10)], 2, 1),
    new Error("invalid page_idx or session history not found"),
  ];

  await state.restoreHistory("restore_sess");
  await settle();

  const snapshot = state.getSnapshot();
  assert.equal(
    snapshot.historyRestoring,
    false,
    "可忽略错误走 break，同样必须退出恢复态",
  );
  const ids = snapshot.entries.filter((e) => e.kind === "user").map((e) => e.id);
  assert.ok(ids.includes("u1"), "可忽略错误应保留已拉到的条目");

  console.log("✓ 可忽略的翻页错误后恢复态已清除且保留条目");
}

// ---------------------------------------------------------------------------
// 用例 6：渲染层锚定补偿的四种情形
//
// 用 AppScreen 真实例渲染，把 getSnapshot 换成受控数据，逐帧观察
// transcriptScrollOffset。锚定块只在 offset > 0 时才生效，所以每段都先把
// offset 顶到 7 模拟「用户已经上滚若干行」。
// ---------------------------------------------------------------------------
{
  const ws = new FakeWsClient();
  const state = new CliPiAppState(ws, "render_sess");
  state.connectionStatus = "connected";
  const tui = {
    requestRender() {},
    invalidate() {},
    terminal: { columns: 120, rows: 40, written: [], write() {}, setTitle() {} },
  };
  const real = new AppScreen(tui, state, new CommandService(), () => {});

  const base = state.getSnapshot();
  const ctl = Object.create(state);
  let current = { ...base };
  ctl.getSnapshot = () => current;

  const screen = Object.create(real);
  screen.state = ctl;
  // startupPromptList 非 null 会被判成 overlay，滚动路径全被吞掉。
  screen.startupPromptList = null;

  const entriesOf = (n) =>
    Array.from({ length: n }, (_, i) => ({
      kind: "user",
      id: `u${i}`,
      sessionId: "render_sess",
      content: `第 ${i} 条消息`,
      at: `2026-12-01T00:00:${String(i % 60).padStart(2, "0")}Z`,
    }));

  const frame = (entries, historyRestoring) => {
    current = { ...base, entries, historyRestoring };
    screen.render(120);
    return { lines: screen.lastTranscriptLineCount, offset: screen.transcriptScrollOffset };
  };

  // 预热一帧，让 lastTranscriptLineCount / lastTranscriptLineWidth 就位。
  frame(entriesOf(40), false);
  screen.transcriptScrollOffset = 7;
  const warm = frame(entriesOf(40), false);
  assert.equal(warm.offset, 7, "同内容重渲染不应改动偏移量");
  const baseLines = warm.lines;

  // ① 恢复期间插入更老的内容：底部没动，偏移量必须守恒。
  //    这条是 issue #9110 的直接症状——每页 +66 行被当成底部追加累加，一次滚轮就顶飞几屏。
  const duringRestore = frame(entriesOf(50), true);
  assert.ok(
    duringRestore.lines > baseLines,
    `恢复期应产生行数增长，实际 ${baseLines} -> ${duringRestore.lines}`,
  );
  assert.equal(
    duringRestore.offset,
    7,
    `恢复期间插入 ${duringRestore.lines - baseLines} 行不得补偿偏移量（issue #9110 的直接症状）`,
  );

  // ② 退出恢复态的过渡帧。真实时序是：最后一批 apply 落屏后 historyRestoring 置 false，
  //    再由 emitChange 触发这一帧渲染。也就是说「行数增长」和「restoring 已为 false」
  //    落在同一帧上——只判 snapshot.historyRestoring 会在这里再补一次，
  //    必须靠 lastRenderHistoryRestoring（上一帧仍在恢复态）兜住。
  const stillRestoring = frame(entriesOf(50), true);
  assert.equal(stillRestoring.offset, 7, "恢复期持续期间偏移量继续守恒");
  const exitFrame = frame(entriesOf(64), false);
  assert.ok(
    exitFrame.lines > stillRestoring.lines,
    `过渡帧应同时伴随行数增长，实际 ${stillRestoring.lines} -> ${exitFrame.lines}`,
  );
  assert.equal(
    exitFrame.offset,
    7,
    "退出恢复态的过渡帧同样不得补偿（lastRenderHistoryRestoring 双跳过）",
  );

  // ③ 恢复结束后的正常增长：双向补偿生效，偏移量随行数增长而增大。
  const afterRestore = frame(entriesOf(72), false);
  assert.ok(afterRestore.lines > exitFrame.lines, "应产生新的行数增长");
  assert.equal(
    afterRestore.offset,
    7 + (afterRestore.lines - exitFrame.lines),
    "恢复结束后的底部追加必须补偿，否则视口会向下漂移",
  );

  // ④ 行数收缩到偏移量装不下：负向补偿后钳在 0。
  const shrunk = frame(entriesOf(8), false);
  assert.equal(shrunk.offset, 0, "行数收缩到不足以承载偏移量时应钳在 0");

  // ⑤ 行数收缩但偏移量还有余量：按实测差值下调，而不是一律归零。
  const wide = frame(entriesOf(72), false);
  screen.transcriptScrollOffset = 40;
  const partialShrink = frame(entriesOf(60), false);
  const shrinkDelta = partialShrink.lines - wide.lines;
  assert.ok(shrinkDelta < 0, `本段应产生行数收缩，实测 delta=${shrinkDelta}`);
  assert.ok(40 + shrinkDelta > 0, `本段偏移量应仍有余量，实测 ${40 + shrinkDelta}`);
  assert.equal(
    partialShrink.offset,
    40 + shrinkDelta,
    "行数收缩时偏移量应按差值下调（双向补偿的另一半）",
  );

  console.log("✓ 渲染层恢复期跳过补偿、退出帧跳过、恢复后双向补偿");
}

console.log("history-restore-anchor tests passed");
