import { webRequest } from '../../../services/webClient';
import i18n from '../../../i18n';
import type { Message, McpCommandPayload, McpServerItem, McpToolItem } from '../../../types/message';
export type { McpCommandPayload, McpServerItem, McpToolItem } from '../../../types/message';
import { useGoalStore } from '../../../stores/goalStore';
import { useManualCompactStore } from '../../../stores/manualCompactStore';
import { usePlanStore } from '../../../stores/planStore';
import { parseContextCompressionProgress } from '../../../utils/contextCompression';
import { isSessionBusyForPlanToggle } from '../../../features/planMode/planModeGate';
import { evaluateGoalArm } from '../../../features/goalMode/goalModeGate';
import { NEW_CONVERSATION_ID } from '../../../multi-session/state/newConversationLifecycle';
import { isEnterprise } from '../../../edition';
import { buildExtensionSendPayload } from '../../../utils/enabledExtensions';
import { resolvePlanGoalInterlock } from './semantics';
import { runExtensionCommand } from './extension';
import type { ExtensionManagementResult } from './extension';
import { formatMcpDetail, formatMcpError, formatMcpList } from './mcpFormat';
export {
  formatMcpDetail,
  formatMcpError,
  formatMcpList,
} from './mcpFormat';

/**
 * 斜杠命令注册表（/fork、/compact、/mcp、/plan、/goal、/persist）。
 * 后端与 TUI 共用 agent_ws_server；命令结果以 system 消息留痕，
 * 第一行回显命令行，MessageItem 按 isCommandOutput 渲染。
 */

/** 斜杠命令执行上下文：由 InputArea 在提交期构造并注入 */
export type SlashCommandContext = {
  sessionId: string;
  /** 当前会话模式（'agent' / 'team' 等），随请求带给后端做 agent 解析 */
  mode: string;
  /** 用户原始输入行（如 "/persist 跟进发布"），用于在结果消息第一行回显 */
  inputLine: string;
  addMessage: (sessionId: string, message: Message) => void;
  updateMessage?: (sessionId: string, id: string, updates: Partial<Message>) => void;
  submitMessage?: (content: string) => void;
  forkConversation: (sourceSessionId: string) => Promise<void>;
  runGoalAction: (
    sessionId: string,
    action: GoalSlashAction,
    objective?: string,
  ) => Promise<GoalSlashSnapshot>;
  confirmGoalOverwrite: (
    currentObjective: string,
    requestedObjective: string,
  ) => boolean | Promise<boolean>;
};

export interface SlashCommand {
  name: string;
  /** 是否要求真实会话；纯本地命令（/plan）设 false，欢迎页也能用 */
  requiresSession?: boolean;
  execute: (ctx: SlashCommandContext, args: string) => Promise<void>;
}

interface PlanSlashStore {
  ensureRuntime: (sessionId: string) => unknown;
  isActive: (sessionId: string) => boolean;
  setActive: (
    sessionId: string,
    active: boolean,
    options?: { explicitEntry?: boolean; entrySource?: 'slash_command' },
  ) => void;
}

interface GoalSlashStore {
  getRuntime: (sessionId: string) =>
    | { goal: { status: string; objective?: string } | null; armed: boolean }
    | undefined;
  setArmed: (sessionId: string, armed: boolean) => void;
}

interface GoalPlanSlashStore {
  isActive: (sessionId: string) => boolean;
  hasPendingExplicitEntry: (sessionId: string) => boolean;
  setActive: (sessionId: string, active: boolean) => void;
}

export type GoalSlashAction = 'get' | 'set' | 'pause' | 'resume' | 'clear';

export type GoalSlashSnapshot = {
  objective: string;
  status: string;
} | null;

export type GoalSlashIntent =
  | { action: 'get' | 'pause' | 'resume' | 'clear' }
  | { action: 'set'; objective: string };

export type GoalSetPreparationResult =
  | 'ready'
  | 'confirm_overwrite'
  | 'blocked_by_plan'
  | 'blocked_by_busy';

export type PlanSlashToggleResult =
  | 'activated'
  | 'deactivated'
  | 'blocked_by_goal'
  | 'blocked_by_busy';

/** Apply `/plan` through the same Goal interlock used by the toolbar. */
export function togglePlanFromSlash(
  sessionId: string,
  planStore: PlanSlashStore = usePlanStore.getState(),
  goalStore: GoalSlashStore = useGoalStore.getState(),
  // 会话进行中 / 暂停 / 等待 ask_user 回答时不允许切换——与 InputArea 的
  // executeSlashCommand 守卫、输入框旁 Plan 开关、「计划」chip 关闭按钮共用
  // 同一套 planModeGate 判断（ask_user 待回答时 isProcessing 已回到 false，
  // 只看它的旧闸门会漏放）。默认参数便于单测注入。
  //
  // 这里只判忙态与 Goal 互锁、不判 planModeGate 的集群锁：本函数只对非集群会话
  // 可达（集群在下面 planCommand.execute 的 `ctx.mode === 'team'` 处已整体拦下），
  // 集群锁在此恒为假。真正的用户路径也都先过 InputArea 的守卫，这里是竞态兜底。
  sessionBusy: boolean = isSessionBusyForPlanToggle(sessionId),
): PlanSlashToggleResult {
  planStore.ensureRuntime(sessionId);
  if (sessionBusy) return 'blocked_by_busy';
  if (planStore.isActive(sessionId)) {
    planStore.setActive(sessionId, false);
    return 'deactivated';
  }

  const goalRuntime = goalStore.getRuntime(sessionId);
  const goalInterlock = resolvePlanGoalInterlock(goalRuntime?.goal, goalRuntime?.armed ?? false);
  if (goalInterlock === 'block') return 'blocked_by_goal';
  if (goalInterlock === 'clear_goal_armed') {
    goalStore.setArmed(sessionId, false);
  }
  planStore.setActive(sessionId, true, {
    explicitEntry: true,
    entrySource: 'slash_command',
  });
  return 'activated';
}

/** Parse `/goal` exactly like the TUI command handler. */
export function parseGoalSlashArgs(args: string): GoalSlashIntent {
  const normalizedArgs = args.trim();
  if (!normalizedArgs) return { action: 'get' };

  const lower = normalizedArgs.toLowerCase();
  if (lower === 'pause' || lower === 'resume' || lower === 'clear') {
    return { action: lower };
  }
  if (lower.startsWith('set ')) {
    return { action: 'set', objective: normalizedArgs.slice(4).trim() };
  }
  if (lower === 'set') return { action: 'set', objective: '' };

  // TUI 同样把 get/stop 等非保留字当作目标正文。
  return { action: 'set', objective: normalizedArgs };
}

/**
 * Apply the same Goal/Plan interlock used by the composer toolbar.
 *
 * 会话进行中 / 暂停 / 等待 ask_user 回答时不允许 `/goal set`——与 `evaluateGoalArm`
 * 打开方向、`/plan` 的 `togglePlanFromSlash` 共用同一套 planModeGate 忙态判断
 * （bugfix 2026092401 bug001：任务执行中仍可 `/goal set <目标>` 直接设目标，
 * 与「执行期间禁用目标模式」的要求不一致）。忙态检查放在最前：会话忙时直接拦，
 * 不再先弹"覆盖确认"再问了个寂寞。默认参数便于单测注入。
 */
export function prepareGoalSetFromSlash(
  sessionId: string,
  overwriteConfirmed = false,
  planStore: GoalPlanSlashStore = usePlanStore.getState(),
  goalStore: GoalSlashStore = useGoalStore.getState(),
  sessionBusy: boolean = isSessionBusyForPlanToggle(sessionId),
): GoalSetPreparationResult {
  if (sessionBusy) return 'blocked_by_busy';
  const currentGoal = goalStore.getRuntime(sessionId)?.goal;
  if (currentGoal && currentGoal.status !== 'completed' && !overwriteConfirmed) {
    return 'confirm_overwrite';
  }

  if (planStore.isActive(sessionId)) {
    if (!planStore.hasPendingExplicitEntry(sessionId)) return 'blocked_by_plan';
    // 刚打开但尚未发送消息的 Plan 可以被 Goal 顶掉，与工具栏一致。
    planStore.setActive(sessionId, false);
  }
  goalStore.setArmed(sessionId, false);
  return 'ready';
}

/** 解析 "/persist some task" → { name: "persist", args: "some task" } */
export function parseSlashLine(raw: string): { name: string; args: string } {
  const trimmed = raw.trim().replace(/^\/+/, '');
  const spaceIdx = trimmed.search(/\s/);
  if (spaceIdx === -1) return { name: trimmed.toLowerCase(), args: '' };
  return {
    name: trimmed.slice(0, spaceIdx).toLowerCase(),
    args: trimmed.slice(spaceIdx + 1).trim(),
  };
}

export function findSlashCommand(name: string): SlashCommand | undefined {
  const lower = name.toLowerCase();
  if (lower === 'plan' && isEnterprise()) return undefined;
  return SLASH_COMMANDS.find((c) => c.name === lower);
}

/** 命令结果消息：保留兼容 content，同时附带结构化字段供专用卡片渲染。 */
export function commandResultMessage(inputLine: string, output: string): Message {
  const normalizedInput = inputLine.trim();
  const normalizedOutput = output.trim();
  return {
    id: `slash-out-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
    role: 'system',
    isCommandOutput: true,
    commandName: parseSlashLine(normalizedInput).name,
    commandInput: normalizedInput,
    commandOutput: normalizedOutput,
    content: normalizedOutput ? `${normalizedInput}\n${normalizedOutput}` : normalizedInput,
    timestamp: new Date().toISOString(),
  };
}

/** /fork —— 复制当前会话，并复用 App 的会话恢复流程切换到副本。 */
const forkCommand: SlashCommand = {
  name: 'fork',
  execute: async (ctx) => {
    try {
      await ctx.forkConversation(ctx.sessionId);
    } catch {
      ctx.addMessage(ctx.sessionId, commandResultMessage(ctx.inputLine, i18n.t('chat.slash.forkFailed')));
    }
  },
};

/** Match the server's one-decimal, ties-to-even formatting. */
function formatCompactDecimal(value: number): string {
  // Among exact binary midpoints at this precision, .25 rounds down to .2.
  if (Math.abs(value % 1) === 0.25) {
    return value.toFixed(2).slice(0, -1);
  }
  return value.toFixed(1);
}

type CompactStats = { total_tokens?: number; raw_total_tokens?: number } | null | undefined;

/** 压缩结果 → 终态文案；同步响应与异步轮询共用（busy/compressed/noop，未知按 incomplete）。 */
function compactResultOutput(result: string | undefined, stats: CompactStats | Record<string, unknown>): string {
  if (result === 'busy') {
    return i18n.t('chat.slash.compactBusy');
  }
  if (result === 'noop') {
    return i18n.t('chat.slash.compactNoop');
  }
  if (result === 'compressed') {
    const before = stats?.raw_total_tokens;
    const after = stats?.total_tokens;
    if (typeof before === 'number' && typeof after === 'number') {
      const rate = before > 0 ? ((before - after) / before) * 100 : 0;
      return i18n.t('chat.slash.compactDone', {
        after: formatCompactDecimal(after / 1000),
        before: formatCompactDecimal(before / 1000),
        rate: formatCompactDecimal(rate),
      });
    }
    return i18n.t('chat.slash.compactDoneWithoutStats');
  }
  return i18n.t('chat.slash.compactIncomplete');
}

/** 企业版 /compact 状态轮询间隔。 */
export const COMPACT_POLL_INTERVAL_MS = 3000;

/** 正在轮询的会话：提交与刷新恢复共用，避免同一会话重复轮询/重复提交。 */
const compactPollingSessions = new Set<string>();

type CompactTaskError = {
  code?: string;
  message?: string;
};

type CompactStatusResponse = {
  operation_id?: string;
  status?: string;
  result?: string;
  stats?: CompactStats;
  reason?: string;
  error?: CompactTaskError;
  started_at?: number;
  progress?: unknown;
};

function compactSubmitErrorOutput(error: unknown): string {
  const code = (error as { code?: string } | null)?.code;
  if (code === 'FORBIDDEN') return i18n.t('chat.slash.compactForbidden');
  return i18n.t('chat.slash.compactFailed');
}

function compactStatusErrorOutput(status: Pick<CompactStatusResponse, 'reason' | 'error'>): string {
  if (status.reason === 'lost') return i18n.t('chat.slash.compactLost');
  const reason = status.error?.message?.trim();
  if (reason) {
    return i18n.t('chat.slash.compactFailedDetail', { reason });
  }
  return i18n.t('chat.slash.compactFailed');
}

const compactPollSleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

/** 轮询任务状态直到终态；accepted/running 持续同步实时阶段进度，查询失败按压缩失败收尾。 */
async function pollCompactOperation(sessionId: string, operationId: string): Promise<string> {
  for (;;) {
    await compactPollSleep(COMPACT_POLL_INTERVAL_MS);
    let status: CompactStatusResponse;
    try {
      status = await webRequest<CompactStatusResponse>('command.compact.status', {
        session_id: sessionId,
        operation_id: operationId,
      });
    } catch {
      return i18n.t('chat.slash.compactFailed');
    }
    if (status.status === 'succeeded') {
      return compactResultOutput(status.result, status.stats);
    }
    if (status.status === 'failed') {
      return compactStatusErrorOutput(status);
    }
    const progress = parseContextCompressionProgress(status.progress);
    if (progress || typeof status.started_at === 'number') {
      useManualCompactStore.getState().updateProgress(sessionId, {
        operationId,
        ...(typeof status.started_at === 'number' ? { startedAt: status.started_at } : {}),
        ...(progress ? { progress } : {}),
      });
    }
  }
}

/** 企业版：提交压缩任务并轮询到终态；个人版保持同步请求。 */
async function executeEnterpriseCompact(ctx: SlashCommandContext): Promise<void> {
  const sessionId = ctx.sessionId;
  if (compactPollingSessions.has(sessionId)) {
    ctx.addMessage(sessionId, commandResultMessage(ctx.inputLine, i18n.t('chat.slash.compactBusy')));
    return;
  }
  let submitted: { operation_id?: string; status?: string };
  try {
    submitted = await webRequest<{ operation_id?: string; status?: string }>(
      'command.compact',
      { session_id: sessionId, mode: ctx.mode },
    );
  } catch (error) {
    ctx.addMessage(sessionId, commandResultMessage(ctx.inputLine, compactSubmitErrorOutput(error)));
    return;
  }
  const operationId = submitted?.operation_id;
  if (!operationId) {
    ctx.addMessage(sessionId, commandResultMessage(ctx.inputLine, i18n.t('chat.slash.compactFailed')));
    return;
  }
  compactPollingSessions.add(sessionId);
  useManualCompactStore.getState().start(sessionId, { operationId });
  let output: string;
  try {
    output = await pollCompactOperation(sessionId, operationId);
  } finally {
    compactPollingSessions.delete(sessionId);
  }
  ctx.addMessage(sessionId, commandResultMessage(ctx.inputLine, output));
}

/** 会话历史里最近一条 /compact 任务状态记录（context.compact_task）。 */
export type CompactTaskReplay = {
  operation_id: string;
  status: string;
  result?: string;
  stats?: Record<string, unknown> | null;
  reason?: string;
  error?: CompactTaskError;
  started_at?: number;
};

/**
 * 刷新/回到会话后恢复压缩任务：进行中继续轮询并恢复进度条，终态直接显示结果。
 * 服务端重启丢任务时轮询会拿到 reason=lost，提示重试。
 */
export async function restoreCompactOperationFromHistory(
  sessionId: string,
  task: CompactTaskReplay,
  addMessage: (sessionId: string, message: Message) => void,
): Promise<void> {
  if (!isEnterprise() || !task?.operation_id) return;
  let output: string;
  if (task.status === 'succeeded') {
    output = compactResultOutput(task.result, task.stats);
  } else if (task.status === 'failed') {
    output = compactStatusErrorOutput(task);
  } else {
    if (compactPollingSessions.has(sessionId)) return;
    compactPollingSessions.add(sessionId);
    useManualCompactStore.getState().start(sessionId, {
      operationId: task.operation_id,
      ...(typeof task.started_at === 'number' ? { startedAt: task.started_at } : {}),
    });
    try {
      output = await pollCompactOperation(sessionId, task.operation_id);
    } finally {
      compactPollingSessions.delete(sessionId);
      useManualCompactStore.getState().finish(sessionId);
    }
  }
  addMessage(sessionId, commandResultMessage('/compact', output));
}
/** /compact —— 压缩对话历史为摘要；token 计数刷新由 context.* 事件监听处理。 */
const compactCommand: SlashCommand = {
  name: 'compact',
  execute: async (ctx) => {
    // 企业版走提交＋轮询；个人版保持现有同步响应。
    if (isEnterprise()) {
      await executeEnterpriseCompact(ctx);
      return;
    }
    let output: string;
    try {
      const res = await webRequest<{
        result: string;
        stats?: { total_tokens?: number; raw_total_tokens?: number } | null;
      }>(
        'command.compact',
        { session_id: ctx.sessionId, mode: ctx.mode },
        { timeoutMs: 600000 },
      );
      output = compactResultOutput(res.result, res.stats);
    } catch {
      output = i18n.t('chat.slash.compactFailed');
    }
    ctx.addMessage(ctx.sessionId, commandResultMessage(ctx.inputLine, output));
  },
};

/** /mcp 响应里的单条 MCP 配置；类型定义在 types/message.ts 供 Message 结构化结果复用。 */
type McpCommandResponse = {
  type?: 'list' | 'detail' | 'tools';
  items?: McpServerItem[];
  item?: McpServerItem;
  server_name?: string;
  tools?: McpToolItem[];
};

export type McpSlashIntent =
  | { action: 'list' }
  | { action: 'show'; name?: string }
  | { action: 'usage' };

/**
 * 解析 /mcp 参数：空参与 list 等价；show 可不带名字；其余子命令（写操作、
 * inspect_inventory、list_tools、未知词、多余参数）一律回用法提示，不发请求。
 * list_tools 仅在 show 响应未携带工具时由前端自动补拉，不是用户输入子命令。
 */
export function parseMcpSlashArgs(args: string): McpSlashIntent {
  const tokens = args.trim().split(/\s+/).filter(Boolean);
  if (tokens.length === 0) return { action: 'list' };
  const head = tokens[0].toLowerCase();
  if (head === 'list' && tokens.length === 1) return { action: 'list' };
  if (head === 'show' && tokens.length <= 2) {
    return tokens.length === 2 ? { action: 'show', name: tokens[1] } : { action: 'show' };
  }
  return { action: 'usage' };
}

/** /mcp 请求参数：附带前端当前已启用 MCP，避免只读结果落后于未落盘的开关切换。 */
export function buildMcpCommandParams(
  sessionId: string,
  mode: string,
  intent: McpSlashIntent | { action: 'list_tools'; name: string },
  extensionPayload: { mcp?: string[] } = {},
): Record<string, unknown> {
  const params: Record<string, unknown> = {
    session_id: sessionId,
    mode,
    action: intent.action,
  };
  if ((intent.action === 'show' || intent.action === 'list_tools') && intent.name) {
    params.name = intent.name;
  }
  if (Array.isArray(extensionPayload.mcp)) params.mcp = extensionPayload.mcp;
  return params;
}

export type McpCommandExecutionResult = {
  output: string;
  payload?: McpCommandPayload;
};

/**
 * 执行一次 /mcp 只读请求并归一结构化 payload。
 * show <name> 优先使用响应自带的 tools；未携带时自动补拉一次 list_tools
 * 让详情卡片直接展示工具列表。
 */
export async function executeMcpRequest(
  sessionId: string,
  mode: string,
  intent: McpSlashIntent,
): Promise<McpCommandExecutionResult> {
  try {
    const extensionPayload = buildExtensionSendPayload(sessionId);
    const params = buildMcpCommandParams(sessionId, mode, intent, extensionPayload);
    const res = await webRequest<McpCommandResponse>('command.mcp', params, { timeoutMs: 60000 });
    if (res?.type === 'detail' && res.item) {
      let tools = Array.isArray(res.tools) ? res.tools : undefined;
      if (!tools && res.item.enabled !== false) {
        try {
          const toolParams = buildMcpCommandParams(
            sessionId,
            mode,
            { action: 'list_tools', name: res.item.name },
            extensionPayload,
          );
          const toolsRes = await webRequest<McpCommandResponse>('command.mcp', toolParams, {
            timeoutMs: 60000,
          });
          if (Array.isArray(toolsRes?.tools)) tools = toolsRes.tools;
        } catch {
          // 工具列表兜底失败不覆盖详情。
        }
      }
      const payload: McpCommandPayload = tools
        ? { type: 'detail', item: res.item, tools }
        : { type: 'detail', item: res.item };
      return {
        output: formatMcpDetail(res.item),
        payload,
      };
    }
    // 不带名字的 show 与 list 一样返回列表。
    const items = res?.items ?? [];
    return {
      output: formatMcpList(items),
      payload: { type: 'list', items },
    };
  } catch (error) {
    return { output: formatMcpError(error) };
  }
}

export type McpMessageSink = {
  addMessage: (sessionId: string, message: Message) => void;
  updateMessage?: (sessionId: string, id: string, updates: Partial<Message>) => void;
};

/** 先落一条 pending 命令消息，等待期间展示加载卡片；无 updateMessage 时退回单条结果消息。 */
export function beginMcpCommandMessage(
  sink: McpMessageSink,
  sessionId: string,
  inputLine: string,
): Message | null {
  if (!sink.updateMessage) return null;
  const pending = commandResultMessage(inputLine, '');
  pending.mcpCommandPending = true;
  sink.addMessage(sessionId, pending);
  return pending;
}

/** 用最终结果原地替换 pending 消息；错误结果不携带结构化 payload，退回纯文本。 */
export function finishMcpCommandMessage(
  sink: McpMessageSink,
  sessionId: string,
  pending: Message | null,
  inputLine: string,
  result: McpCommandExecutionResult,
): void {
  const message = commandResultMessage(inputLine, result.output);
  if (result.payload) message.mcpCommandResult = result.payload;
  if (pending && sink.updateMessage) {
    sink.updateMessage(sessionId, pending.id, {
      content: message.content,
      commandName: message.commandName,
      commandInput: message.commandInput,
      commandOutput: message.commandOutput,
      isCommandOutput: message.isCommandOutput,
      mcpCommandResult: message.mcpCommandResult,
      mcpCommandPending: false,
    });
    return;
  }
  sink.addMessage(sessionId, message);
}

/** 执行 /mcp 交互：先展示加载卡片，再原地替换为最终结果。 */
export async function runMcpCommandWithFeedback(
  sink: McpMessageSink,
  sessionId: string,
  mode: string,
  inputLine: string,
  intent: McpSlashIntent,
): Promise<void> {
  const pending = beginMcpCommandMessage(sink, sessionId, inputLine);
  const result = await executeMcpRequest(sessionId, mode, intent);
  finishMcpCommandMessage(sink, sessionId, pending, inputLine, result);
}

/** /mcp —— 只读查看当前会话可用的 MCP 服务与工具。 */
const mcpCommand: SlashCommand = {
  name: 'mcp',
  execute: async (ctx, args) => {
    const intent = parseMcpSlashArgs(args);
    if (intent.action === 'usage') {
      ctx.addMessage(ctx.sessionId, commandResultMessage(ctx.inputLine, i18n.t('chat.slash.mcpUsage')));
      return;
    }
    await runMcpCommandWithFeedback(ctx, ctx.sessionId, ctx.mode, ctx.inputLine, intent);
  },
};
/**
 * /plan —— 翻转 planStore 的 Plan 开关（纯本地，不调后端）。
 * 面板选中或精确输入 `/plan` 时立即翻转，带参数的文本不进入此路径。
 * 开启时置 explicitEntry，下一条真实消息带 agent.plan + plan_entry_source；
 * 集群（team）不支持，与工具栏开关一致。
 *
 * 「会话进行中 / 等待 ask_user 回答 / 有未完成目标」时不允许切换：`togglePlanFromSlash`
 * 里用 `isSessionBusyForPlanToggle`（planModeGate）+ Goal 互斥判断，与输入框旁的
 * Plan 开关、「计划」chip 关闭按钮、InputArea 的 executeSlashCommand 守卫同一套口径。
 * 命中限制时的用户提示由 executeSlashCommand 守卫负责（轻量提示条），这里再兜一道底。
 */
const planCommand: SlashCommand = {
  name: 'plan',
  requiresSession: false,
  execute: async (ctx) => {
    // 集群不支持：仅回提示；正常开关静默（状态已由工具栏可视化）
    if (ctx.mode === 'team') {
      ctx.addMessage(
        ctx.sessionId,
        commandResultMessage(ctx.inputLine, i18n.t('chat.slash.planTeamUnsupported')),
      );
      return;
    }
    const result = togglePlanFromSlash(ctx.sessionId);
    if (result === 'blocked_by_goal' || result === 'blocked_by_busy') {
      // 选择器/输入框守卫已先拦（会话忙时守卫弹轻量提示条）；手工输入或旧页面
      // 竞态命中时这里静默兜底，不把同一条互斥提示反复写进聊天记录。
      return;
    }
  },
};

function goalStatusOutput(goal: GoalSlashSnapshot): string {
  if (!goal) return i18n.t('chat.slash.goalNone');
  const statusLabel = i18n.t(`chat.slash.goalStatus.${goal.status}`, {
    defaultValue: goal.status,
  });
  return i18n.t('chat.slash.goalCurrent', {
    status: statusLabel,
    objective: goal.objective,
  });
}

/**
 * /goal —— 复用 Web 已有的 Goal 状态机和 GoalBar。
 * 语法与 TUI 一致：无参查询，pause/resume/clear 控制，set <objective>
 * 或任意其他文本设置目标。已有未完成目标时先请用户确认覆盖。
 *
 * `clear` 走 evaluateGoalArm 同一套忙态保护（bugfix 2026092201 bug001 第9轮）：跟"+"菜单
 * 目标开关的关闭方向、目标 tag 的 × 关闭按钮口径一致，目标 active 时不能被命令行随手清掉。
 * `pause`/`resume`/`get` 不受这层限制——暂停本来就该在 active 时可用，对齐 GoalBar 的
 * 暂停按钮（那个按钮从第7轮起就只受"双击防护"限制，不受 active 状态限制）。
 */
const goalCommand: SlashCommand = {
  name: 'goal',
  // 欢迎页可用 `/goal <objective>` 创建会话并设置目标。
  requiresSession: false,
  execute: async (ctx, args) => {
    const intent = parseGoalSlashArgs(args);
    if (intent.action === 'set' && !intent.objective) {
      ctx.addMessage(
        ctx.sessionId,
        commandResultMessage(ctx.inputLine, i18n.t('chat.slash.goalUsage')),
      );
      return;
    }

    if (
      ctx.sessionId === NEW_CONVERSATION_ID &&
      intent.action !== 'get' &&
      intent.action !== 'set'
    ) {
      ctx.addMessage(
        ctx.sessionId,
        commandResultMessage(ctx.inputLine, i18n.t('chat.slash.goalNeedSession')),
      );
      return;
    }

    try {
      if (intent.action === 'set') {
        let preparation = prepareGoalSetFromSlash(ctx.sessionId);
        if (preparation === 'confirm_overwrite') {
          const currentObjective =
            useGoalStore.getState().getRuntime(ctx.sessionId)?.goal?.objective ?? '';
          const confirmed = await ctx.confirmGoalOverwrite(
            currentObjective,
            intent.objective,
          );
          if (!confirmed) return;
          preparation = prepareGoalSetFromSlash(ctx.sessionId, true);
        }
        if (preparation === 'blocked_by_busy') {
          ctx.addMessage(
            ctx.sessionId,
            commandResultMessage(ctx.inputLine, i18n.t('chat.slash.goalBusy')),
          );
          return;
        }
        if (preparation === 'blocked_by_plan') {
          ctx.addMessage(
            ctx.sessionId,
            commandResultMessage(ctx.inputLine, i18n.t('chat.slash.goalPlanActive')),
          );
          return;
        }
        await ctx.runGoalAction(ctx.sessionId, 'set', intent.objective);
        return;
      }

      // bugfix 2026092201 bug001 第9轮：`/goal clear` 在这次改造之前完全没有忙态保护，
      // 直接绕过"+"菜单开关、目标 tag 关闭按钮共用的 evaluateGoalArm，能在目标 active 时
      // 把它当场清掉——跟那两个入口应该"同样不能被随手关闭"的要求不一致，这里补上同一套
      // 判断。`pause`/`resume`/`get` 不受影响：暂停本来就该在 active 时可用（对齐 GoalBar
      // 的暂停按钮），查询任何时候都不该被拦。
      if (intent.action === 'clear') {
        const decision = evaluateGoalArm(ctx.sessionId, false);
        if (!decision.ok) {
          ctx.addMessage(
            ctx.sessionId,
            commandResultMessage(ctx.inputLine, i18n.t('chat.slash.goalClearBusy')),
          );
          return;
        }
      }

      const goal = await ctx.runGoalAction(ctx.sessionId, intent.action);
      if (intent.action === 'get') {
        ctx.addMessage(ctx.sessionId, commandResultMessage(ctx.inputLine, goalStatusOutput(goal)));
      }
    } catch {
      ctx.addMessage(
        ctx.sessionId,
        commandResultMessage(ctx.inputLine, i18n.t('chat.slash.goalFailed')),
      );
    }
  },
};

/** /persist —— 在欢迎页创建 Persist Session，具体创建仍复用 App.tsx 现有入口。 */
const persistCommand: SlashCommand = {
  name: 'persist',
  requiresSession: false,
  execute: async (ctx, args) => {
    if (ctx.sessionId !== NEW_CONVERSATION_ID) {
      ctx.addMessage(
        ctx.sessionId,
        commandResultMessage(
          ctx.inputLine,
          i18n.t('chat.slash.persistExistingSession'),
        ),
      );
      return;
    }
    if (!args.trim()) {
      ctx.addMessage(
        ctx.sessionId,
        commandResultMessage(ctx.inputLine, i18n.t('chat.slash.persistUsage')),
      );
      return;
    }
    ctx.submitMessage?.(ctx.inputLine);
  },
};

const extensionCommand: SlashCommand = {
  name: 'extension',
  // Package management is available before the first chat turn creates a session.
  requiresSession: false,
  execute: async (ctx, args) => {
    // The shared slash parser trims the separator, including a newline after the command name.
    if (/[\r\n]/.test(ctx.inputLine)) {
      ctx.addMessage(ctx.sessionId, commandResultMessage(ctx.inputLine, i18n.t('extensionCommand.singleLineOnly')));
      return;
    }
    const output = await runExtensionCommand(
      args,
      ctx.sessionId === NEW_CONVERSATION_ID ? undefined : ctx.sessionId,
      (method, params, options) => webRequest<ExtensionManagementResult>(method, params, options),
      (key, values) => String(i18n.t(key, values)),
      i18n.language.startsWith('en') ? 'en' : 'zh',
    );
    ctx.addMessage(ctx.sessionId, commandResultMessage(ctx.inputLine, output));
  },
};

export const SLASH_COMMANDS: SlashCommand[] = [
  forkCommand,
  compactCommand,
  mcpCommand,
  planCommand,
  goalCommand,
  persistCommand,
  extensionCommand,
];
