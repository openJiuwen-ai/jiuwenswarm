#!/usr/bin/env node

import { ProcessTerminal, TUI } from "@mariozechner/pi-tui";
import { parseArgs } from "node:util";
import { CliPiAppState } from "./app-state.js";
import { CommandService } from "./core/commands/CommandService.js";
import { createBuiltinCommands, isHarmonyOSCommandsEnabled } from "./core/commands/registry.js";
import { WsClient } from "./core/ws-client.js";
import {
  probeSlow,
  RESTORE_PROBE_ENABLED,
  startEventLoopWatch,
} from "./core/restore-probe.js";
import { AppScreen } from "./ui/app-screen.js";
import { HandoffPortImpl } from "./core/supervision/handoff-port.js";
import { ReauthenticationPortImpl } from "./core/supervision/reauth-port.js";
import { TaskLifecyclePortImpl } from "./core/supervision/task-lifecycle-port.js";
import { UiLifecyclePortImpl } from "./core/supervision/ui-lifecycle.js";
import { readSupervisionEnv } from "./core/supervision/supervised-env.js";
import type { UiExitReason } from "./core/supervision/protocol.js";

function parseCliArgs() {
  return parseArgs({
    options: {
      url: { type: "string", default: "ws://127.0.0.1:19001/tui" },
      session: { type: "string" },
      token: { type: "string", default: "" },
      "persist-session": { type: "boolean", default: false },
      "user-id": { type: "string", default: "" },
      help: { type: "boolean", short: "h" },
    },
    strict: true,
  }).values;
}

let values: ReturnType<typeof parseCliArgs>;
try {
  values = parseCliArgs();
} catch (err: unknown) {
  const message = err instanceof Error ? err.message : String(err);
  console.error(`jiuwenswarm-tui: ${message}`);
  console.error("使用 -h 或 --help 查看可用选项。");
  process.exit(2);
}

if (values.help) {
  console.log(`jiuwenswarm-tui - Terminal CLI for JiuwenSwarm

Options:
  --url <url>       Gateway CLI WebSocket URL (default: ws://127.0.0.1:19001/tui)
  --session <id>    Resume or create a specific session by id. id 需匹配
                    [A-Za-z0-9._-]、长度 ≤ 128（作为目录名落盘，受文件系统限制）
  --persist-session 启用会话级永续记忆。仅首次 session.create 生效，
                    默认为关闭。
  --token <token>   Authentication token
  --user-id <id>    User identifier for the session
  -h, --help        Show this help
`);
  process.exit(0);
}

// session_id 直接作为文件系统目录名落地（~/.jiuwenswarm/agent/sessions/<id>/），
// 后端无任何校验，故在此前置校验，避免 OS 层 mkdir 报错导致的静默失败。
// 约束：长度 ≤ 128（NTFS/ext 文件名单项上限 255，留余量 + 路径前缀），
// 字符白名单 [A-Za-z0-9._-]（与 generateSessionId 产出 tui_<hex>_<hex> 同集），
// 禁止中文 / 空格 / 路径分隔符等，防止目录注入与跨平台 mkdir OSError。
const SESSION_ID_MAX_LEN = 128;
const SESSION_ID_PATTERN = /^[A-Za-z0-9._-]+$/;
const rawSession = values.session;
if (rawSession !== undefined && rawSession !== "") {
  const trimmed = rawSession.trim();
  if (!trimmed) {
    console.error("--session <id> 不能为空");
    process.exit(1);
  }
  if (trimmed.length > SESSION_ID_MAX_LEN) {
    console.error(
      `--session <id> 长度 ${trimmed.length} 超出上限 ${SESSION_ID_MAX_LEN}（session_id 作为目录名落地，受文件系统限制）`,
    );
    process.exit(1);
  }
  if (!SESSION_ID_PATTERN.test(trimmed)) {
    console.error(
      "--session <id> 含非法字符：仅允许英文字母、数字、点(.)、下划线(_)、连字符(-)。禁止中文、空格及 / \\ : * ? \" < > | 等。",
    );
    process.exit(1);
  }
  values.session = trimmed;
}

// 允许通过环境变量跳过 TTY 检查（用于自动化测试）
if (!process.env.JIUWENSWARM_TUI_HEADLESS && (!process.stdin.isTTY || !process.stdout.isTTY)) {
  console.error("jiuwenswarm-tui requires an interactive TTY");
  process.exit(1);
}

const wsUrl = values.url ?? "ws://127.0.0.1:19001/tui";
const wsUserId = values["user-id"] ?? "";

/**
 * Remote 模式：--url 指向非本机（非 127.0.0.1/localhost）的服务器时启用。
 * 本地 PC 无法被远端 agentserver（沙箱）访问，故不发送本地 project_dir/cwd/trusted_dirs，
 * 改用服务器侧 /home/agentos/<user-id> 作为 workspace（沙箱里可写）。
 */
function isRemoteUrl(url: string): boolean {
  try {
    const host = new URL(url).host.toLowerCase();
    return host !== "127.0.0.1" && host !== "localhost" && !host.startsWith("127.0.0.1:");
  } catch {
    return false;
  }
}

const isRemote = isRemoteUrl(wsUrl);
// remote 模式下的服务器侧 workspace/project_dir：/home/agentos/<user-id>。
const remoteProjectDir = isRemote && wsUserId ? `/home/agentos/${wsUserId}` : "";

const wsClient = new WsClient(wsUrl, values.token ?? "", wsUserId);

// 读取 launcher 注入的监督协议快照（非托管启动时 supervised=false）。
const supervisionEnv = readSupervisionEnv();

const terminal = new ProcessTerminal();
const tui = new TUI(terminal);

// 恢复期性能探针（默认关闭，需显式设置 JIUWENSWARM_TUI_RESTORE_PROBE）。
// render() 只是把组件树摊成行，真正可能阻塞主线程的是 doRender 里的差分比较与终端写；
// 直接包住 doRender，才能把「渲染阻塞」与「网络/协议等待」区分开。
if (RESTORE_PROBE_ENABLED) {
  // doRender/previousLines 在 pi-tui 的 d.ts 里是 private，探针只做只读计时与取样，
  // 用结构化断言绕过可见性检查，避免为了诊断去改第三方包。
  const probeTui = tui as unknown as {
    doRender: () => void;
    previousLines?: string[];
  };
  const originalDoRender = probeTui.doRender.bind(tui);
  probeTui.doRender = (): void => {
    const startedAt = performance.now();
    originalDoRender();
    probeSlow("do_render", performance.now() - startedAt, {
      prevLines: probeTui.previousLines?.length ?? null,
    });
  };
  startEventLoopWatch();
}

let closed = false;
let screen: AppScreen | null = null;

/**
 * 统一顶层关闭路径：串行完成退出通知 → screen.dispose → appState.stop →
 * tui.stop → process.exit。由 UiLifecyclePort 封装，handoff/reauth 走该路径。
 * index.ts 启动时即构造，避免依赖 AppState 实例。
 */
function buildUiLifecycle(): UiLifecyclePortImpl {
  return new UiLifecyclePortImpl({
    notifyDisconnect: async (reason: UiExitReason) => {
      await appState.notifyDisconnectBeforeExit(reason);
    },
    disposeScreen: () => {
      screen?.dispose();
    },
    stopAppState: () => {
      appState.stop();
    },
    stopTui: () => {
      try {
        tui.stop();
      } catch {
        // Ignore repeated stop failures.
      }
    },
  });
}

// 先建 UiLifecyclePort 和 TaskLifecyclePort（后两者不依赖 AppState 实例的方法）。
// AppState 构造函数会接收已构造的端口；这里先用占位引用，构造后回填。
let uiLifecycle = buildUiLifecycle();

const appState = new CliPiAppState(
  wsClient,
  values.session,
  values["persist-session"],
  {
    // 在构造 AppState 之前无法直接构造 TaskLifecyclePort/HandoffPort/ReauthPort
    // （它们依赖 AppState 的方法）；这里先传 null，构造后回填。
    handoffPort: null,
    taskLifecycle: null,
    reauthPort: null,
    uiLifecycle,
    isRemote,
    remoteProjectDir,
  },
);

// AppState 已构造完成，现在构造依赖 AppState 的端口并回填。
const taskLifecycle = new TaskLifecyclePortImpl({
  getSnapshot: () => {
    const snapshot = appState.getSnapshot();
    return {
      cancellableWork: snapshot.cancellableWork,
      sessionId: snapshot.sessionId,
    };
  },
  cancel: (opts) => appState.cancel(opts),
  sendEventOnly: (method, params) => appState.sendEventOnly(method, params),
  onInterruptResult: (h) => appState.onInterruptResult(h),
  onConnectionLost: (h) => appState.onConnectionLost(h),
  onStop: (h) => appState.onStop(h),
  isConnectionAlive: () => appState.getSnapshot().connectionStatus === "connected",
});
const handoffPort = new HandoffPortImpl(supervisionEnv, uiLifecycle);
const reauthPort = new ReauthenticationPortImpl(supervisionEnv, handoffPort, uiLifecycle);
appState.setSupervisionPorts({ handoffPort, taskLifecycle, reauthPort, uiLifecycle });

// 配置 ws-client 在权威认证过期（close code 1008）时触发重新认证。
// 仅托管模式注入了 reauth exit code 时，reauthPort 才会以 89 退出；
// 非托管模式下 reauthPort.requestReauthentication 会抛错，UI 保持 auth_failed 状态。
wsClient.onAuthExpired = () => {
  void reauthPort.requestReauthentication("access-token-expired").catch(() => {
    // 非托管模式或 handoff 已在进行：保持原有 auth_failed UI，不强制退出。
  });
};

const commandService = new CommandService();
commandService.register(
  createBuiltinCommands({
    harmonyosEnabled: isHarmonyOSCommandsEnabled(),
    switchEnabled: supervisionEnv.supervised,
  }),
);

/** 正常退出 CLI 前显式通知服务端；异常崩溃不走该路径。 */
async function notifyDisconnectBeforeExit(): Promise<void> {
  await appState.notifyDisconnectBeforeExit("user_exit");
}

async function closeUi(exitCode = 0): Promise<void> {
  if (closed) return;
  closed = true;
  try {
    await notifyDisconnectBeforeExit();
  } catch {
    // Best effort only.
  }
  screen?.dispose();
  appState.stop();
  try {
    tui.stop();
  } catch {
    // Ignore repeated stop failures.
  }
  process.exit(exitCode);
}

async function crash(error: unknown): Promise<void> {
  const message = error instanceof Error ? (error.stack ?? error.message) : String(error);
  if (!closed) {
    screen?.dispose();
    appState.stop();
    try {
      tui.stop();
    } catch {
      // Ignore repeated stop failures.
    }
    closed = true;
  }
  console.error(message);
  process.exit(1);
}

screen = new AppScreen(tui, appState, commandService, () => {
  void closeUi(0);
});
tui.addChild(screen);
tui.setFocus(screen);

process.on("SIGTERM", () => {
  void closeUi(0);
});
// 双击 Ctrl+C 退出：第一次中断当前任务，3 秒内再按一次退出进程。
// 当 Ctrl+C 消费在取消命令（如 /recap）上时，重置计时器，
// 需要再连按两次才能退出，而非只需一次。
let lastInterruptTime = 0;
process.on("SIGINT", () => {
  const now = Date.now();
  if (now - lastInterruptTime < 3000) {
    void closeUi(0);
    return;
  }
  lastInterruptTime = now;
  screen?.interruptTask();
});
process.on("uncaughtException", (error) => {
  void crash(error);
});
process.on("unhandledRejection", (error) => {
  void crash(error);
});

appState.start();
tui.start();
