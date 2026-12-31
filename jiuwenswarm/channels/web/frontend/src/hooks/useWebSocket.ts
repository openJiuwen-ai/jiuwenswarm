/**
 * WebSocket Hook
 *
 * 管理 WebSocket 连接和消息处理
 */

import { useEffect, useRef, useCallback, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { isWorkspaceQuotaError } from '../multi-session/state/createConversationSession';
import { createConversationTitle } from '../multi-session/state/newConversationLifecycle';
import {
  ConnectionAckPayload,
  WebConnectOptions,
  WebError,
  WebRequestOptions,
  WebConnectionState,
  InterruptResultPayload,
  InterruptIntent,
  SubtaskUpdatePayload,
  EvolutionStatusPayload,
  UserAnswer,
  UserAnswerStatus,
  MediaItem,
  AgentMode,
  Session,
  ToolResult,
  ToolCall,
  UsageSummary,
  FileDownloadItem,
  ContextCompressionRuntime,
  ContextCompressionSummary,
  WsEvent,
  TodoItem,
  TODO_STATUSES,
  GoalRecord,
  GoalAction,
  Message,
} from '../types';
import { normalizeAskUserQuestionPayload } from '../features/askUserQuestion';
import {
  ensureSessionRuntimes,
  useChatStore,
  useTodoStore,
  useGoalStore,
  usePlanStore,
  useSessionStore,
  useHarnessStore,
  useWorkspaceStore,
  useCronStore,
  useSubagentStore,
} from '../stores';
import { scheduleNotificationRefresh } from '../stores/notificationStore';
import {
  isNativeSubagentRosterPayload,
  normalizeSubagentActivityEvent,
  normalizeSubagentStatusEvent,
} from '../features/subagent/subagentNormalizer';
import { isPlanWireMode, resolvePlanWireMode, stripPlanSuffix } from '../features/planMode/wireMode';
import { normalizeTaskEvent } from '../stores/teamTaskNormalize';
import { webClient, requestGoalAction, sendGoalStreamCommand } from '../services/webClient';
import {
  getRuntimeScope,
  RUNTIME_SCOPE_CHANGED_EVENT,
} from '../services/runtimeScope';
import { getWebTransport } from '../utils/env';
import { stripTransitionalErrorPrefix } from '../utils/stripTransitionalErrorPrefix';
import { isEnterprise } from '../edition';
import {
  SWARM_SKILL_FORBIDDEN_WHEN_TEAM_BOUND,
  SWARM_SKILL_MULTIPLE_NOT_ALLOWED,
} from '../features/teamCatalog/teamCatalogApi';

/** Prefer business Swarm codes even when E2A wraps them under details/payload. */
function resolveSwarmSkillErrorCode(error: WebError | { code?: string; payload?: unknown } | null | undefined): string {
  const direct = String(error?.code || '').trim();
  if (
    direct === SWARM_SKILL_FORBIDDEN_WHEN_TEAM_BOUND
    || direct === SWARM_SKILL_MULTIPLE_NOT_ALLOWED
  ) {
    return direct;
  }
  const payload = error && 'payload' in error ? error.payload : undefined;
  if (payload && typeof payload === 'object') {
    const body = payload as Record<string, unknown>;
    const nested = body.code ?? (body.details && typeof body.details === 'object'
      ? (body.details as Record<string, unknown>).code
      : undefined);
    const code = String(nested || '').trim();
    if (
      code === SWARM_SKILL_FORBIDDEN_WHEN_TEAM_BOUND
      || code === SWARM_SKILL_MULTIPLE_NOT_ALLOWED
    ) {
      return code;
    }
  }
  return direct;
}

function localizeSwarmSkillErrorMessage(
  code: string,
  fallback: string,
  translate: (key: string) => string,
): string {
  if (code === SWARM_SKILL_FORBIDDEN_WHEN_TEAM_BOUND) {
    return translate('chat.teamSession.swarmForbidden');
  }
  if (code === SWARM_SKILL_MULTIPLE_NOT_ALLOWED) {
    return translate('chat.teamSession.swarmMultiple');
  }
  return fallback;
}
import {
  clearStaleCronPermissionPrompt,
  dismissCronAskUser,
  isCronSessionLiveWatchActive,
  markCronLiveAwaitingFinal,
  noteCronLiveContentFinal,
  shouldAcceptCronAskUserQuestion,
  shouldRetainCronPermissionOnProcessingFalse,
} from '../features/cron/cronLiveWatch';
import { createStreamDeltaBatcher } from '../services/streamDeltaBatcher';
import { createStreamDeltaStripper } from '../utils/toolProtocol';
import { applyChatCancelled } from '../utils/chatCancelled';
import {
  isMatchingSubagentApprovalExpiry,
  shouldHandleRequestEvent,
} from './requestEventFilter';
import {
  fetchTtsAudio,
  playAudioBase64,
  sanitizeTtsText,
  stopAllTts,
  collapseWs,
  findAssistantSegmentIdForFinal,
  normalizeFinalContent,
  resolveStreamFinalContent,
  unescapeLiteralNewlines,
  interpretChatFinalAction,
  shouldCollapseTurnFinal,
  parseTimestampToMs,
  timestampMsToIso,
  extractAutomation,
  heartbeatUserMessageId,
  heartbeatAssistantMessageId,
  heartbeatErrorMessageId,
} from '../utils';
import {
  findOverlappingFileExecutionEvent,
  mergeFileDownloadItems,
} from '../utils/fileDownloadDedup';
import {
  normalizeToolCallPayload,
  normalizeToolResultPayload,
  normalizeToolUpdatePayload,
} from '../features/tool-events/toolEventNormalizer';
import {
  findActiveTeamLeaderMessage as findActiveTeamLeaderMessageInTurn,
} from '../features/teamLeaderMessages';
import { buildGoalCompletedContent } from '../components/GoalBar/goalCompletedMessage';
import {
  stripUploadDocumentBlocks,
  toUploadDocumentHints,
  withUploadDocumentBlock,
} from '../utils/documentMessage';
import {
  ingestStageDueEvent,
  restoreRemindersFromInbox,
} from '../features/longHorizon/reminderState';
import type { LongHorizonInboxItem } from '../types/longHorizon';
import { getMcpAppContexts } from '../features/mcpApps/mcpAppContext';

const WS_RECONNECT_EVENT = 'jiuwenclaw:ws-reconnect-request';

function streamDeltaBatchKey(sessionId: string, streamId: string): string {
  return `${sessionId}\u0000${streamId}`;
}

function isCompletedResumeResult(interruptResult: unknown): boolean {
  if (!interruptResult || typeof interruptResult !== 'object') {
    return false;
  }
  const result = interruptResult as {
    intent?: unknown;
    success?: unknown;
    has_active_task?: unknown;
  };
  return result.intent === 'resume' && result.success === true && result.has_active_task === false;
}

function makeClientRequestId(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).substring(2, 11)}`;
}

function isActiveStreamRequestId(requestId: string): boolean {
  return requestId.startsWith('req_') || requestId.startsWith('chat-');
}

const GOAL_COMPLETED_AUTO_HIDE_MS = 4000;
const GOAL_COMPLETED_SETTLE_FALLBACK_MS = 8000;
/** get 失败后的重试间隔（毫秒）：首次失败后再试 2 次，都失败才判定为 unknown（真实环境联调方案）。 */
const GOAL_GET_RETRY_DELAYS_MS = [3000, 5000];
/** 目标处于 active/paused/blocked 期间，超过这个时长没收到新的 goal.snapshot/goal.updated 就主动 get 兜底。 */
const GOAL_STALE_REFRESH_MS = 60000;
const GOAL_STALE_REFRESH_CHECK_INTERVAL_MS = 15000;
/**
 * 已经判定为 unknown（performGoalGet 自己的 3 次重试都失败过）之后，巡检 effect 不再按
 * GOAL_STALE_REFRESH_MS 的节奏重试——那样等于每 15s 就重新打一轮 3 连击，事实上会无限循环
 * 高频重试一个已知连不上的后端。改成退避到这个更长的间隔再试一次，只要某次 get 成功
 * （queryStatus 收敛回 'ok'），下一次巡检就会自动切回正常的 GOAL_STALE_REFRESH_MS 节奏。
 */
const GOAL_UNKNOWN_RETRY_INTERVAL_MS = 5 * 60 * 1000;
/**
 * set 发出后，等这么久还没等到 goal.snapshot/execution.error 把 pendingAction 清掉，才补一次
 * 兜底 get——正常路径下 snapshot 应该早就到了，不必让这个兜底跟它赛跑（赛跑赢了反而会用 set
 * 落地前的旧数据提前清掉 pendingAction，重新打开"按钮提前解禁、能打出冲突指令"的窗口）。这个值
 * 只是给首次设置目标时快照丢包这种小概率情况兜底，不需要很短。
 */
const GOAL_SET_CONVERGENCE_DELAY_MS = 4000;

/**
 * 目标完成事件（goal.updated）和它所在这一轮回复的正文（chat.delta/chat.final），走的是两条
 * 独立的推送通道，后端不保证到达顺序——真机复现过 goal.updated 先到、回复气泡还没 flush 进
 * 消息列表的情况，这时候直接插入"目标完成"提示会出现在它引用的那条回复上方，很怪。用
 * isProcessing 变 false（chat.processing_status 事件驱动，标志这一轮真正结束）当"可以展示了"
 * 的信号：当时已经不在 processing 就立即展示；还在 processing 就等它落地。加一个兜底超时，
 * 防止极端情况下 isProcessing 迟迟不落地导致完成提示永远卡住不出现。
 */
function scheduleAfterTurnSettles(sessionId: string, run: () => void): void {
  const isProcessing = useChatStore.getState().getRuntime(sessionId)?.isProcessing ?? false;
  if (!isProcessing) {
    run();
    return;
  }
  let settled = false;
  let fallbackTimer: number;
  const finish = () => {
    if (settled) return;
    settled = true;
    unsubscribe();
    window.clearTimeout(fallbackTimer);
    run();
  };
  const unsubscribe = useChatStore.subscribe(
    (state) => state.runtimes[sessionId]?.isProcessing ?? false,
    (isProcessing) => {
      if (!isProcessing) finish();
    }
  );
  fallbackTimer = window.setTimeout(finish, GOAL_COMPLETED_SETTLE_FALLBACK_MS);
}

/**
 * goal.snapshot/goal.updated 事件、command.goal 的 RPC 响应，统一落进 goalStore 的入口
 * （被 goalAction 和事件订阅共用，定义成模块级函数而不是 hook 内的 useCallback，避免要把它塞进
 * 那个几乎跑满全文件的大 useEffect 的依赖数组）。处理三件事：
 *
 * 1) created_at 兜底（后端永久不下发，backend-requests.md #2）；
 * 2) completed 展示策略——只有"本地在这次页面存活期间亲眼见过这个 goal_id 处于非 completed
 *    状态"才当成实时目睹的跳变：冻结计时、插一条完成消息、展示几秒后本地隐藏（不调用后端
 *    clearGoal，后端记录原样保留）。单纯靠 get/事件第一次拿到就已经是 completed（切会话/
 *    刷新页面最常见）一律直接不展示、不插消息——用户没看见"跳变过程"，硬展示一条早就完成的
 *    目标条没有意义，还可能重复插消息。
 * 3) 其余状态（active/paused/blocked）照常落状态，不做特殊处理，blocked 也不会自动隐藏。
 * 4) time_used_seconds/active_started_at 兜底——pause 等一元 RPC 的 res.payload.goal 目前不一定
 *    带这两个字段（真机验证只有 goal.updated 事件稳定带全，见 cjh/goal 对接文档 §8.2 demo 本身
 *    也没有这两个字段），如果直接落库会让 GoalBar 从"有后端计时"退回旧的 fallback 计时口径，
 *    暂停后又开始跳字。这里同一个 goal_id 下如果新数据缺这两个字段、旧数据有，就沿用旧值。
 */
function applyIncomingGoal(
  sessionId: string,
  goal: GoalRecord | null,
  hideTimerMap: Map<string, number>,
  lastGoalEventAtMap?: Map<string, number>
): void {
  const goalStore = useGoalStore.getState();
  // 任何一次成功落地（不管是 get 的响应，还是 goal.snapshot/goal.updated 事件）都说明查询链路
  // 是通的，把"多次 get 失败"攒出来的 unknown 态收敛回 ok——见 goalStore.ts queryStatus 注释。
  goalStore.setQueryStatus(sessionId, 'ok');

  if (!goal) {
    const prevGoalId = goalStore.runtimes[sessionId]?.goal?.goal_id;
    if (prevGoalId) {
      goalStore.clearLocalCreatedAt(prevGoalId);
      goalStore.clearGoalCompletionPhase(prevGoalId);
      goalStore.clearBannerHidden(prevGoalId);
      goalStore.clearCompletedGoalMessage(prevGoalId);
      const timer = hideTimerMap.get(prevGoalId);
      if (timer !== undefined) {
        window.clearTimeout(timer);
        hideTimerMap.delete(prevGoalId);
      }
    }
    lastGoalEventAtMap?.delete(sessionId);
    goalStore.setGoal(sessionId, null);
    goalStore.setPendingAction(sessionId, null);
    return;
  }

  // 见函数注释 4)：同一个 goal_id，新数据缺 time_used_seconds 但旧数据有时，沿用旧值，
  // 避免一元 RPC 的不完整快照把 GoalBar 计时打回旧口径。active_started_at 跟着 status 走——
  // 非 active 直接钉死 null（不管新数据有没有带），active 且新数据没带时才沿用旧值。
  const prevGoalForTiming = goalStore.runtimes[sessionId]?.goal;
  if (
    goal.time_used_seconds === undefined &&
    prevGoalForTiming?.goal_id === goal.goal_id &&
    prevGoalForTiming.time_used_seconds !== undefined
  ) {
    goal = {
      ...goal,
      time_used_seconds: prevGoalForTiming.time_used_seconds,
      active_started_at:
        goal.status === 'active' ? (goal.active_started_at ?? prevGoalForTiming.active_started_at ?? null) : null,
    };
  }

  // 未完成目标才需要参与"1 分钟无更新兜底 get"的巡检（见 useWebSocket 里的巡检 effect），
  // completed 记一次时间戳没有意义，巡检本身也会按 status 过滤掉，这里顺手不记，语义更清楚。
  if (goal.status !== 'completed') {
    lastGoalEventAtMap?.set(sessionId, Date.now());
  } else {
    lastGoalEventAtMap?.delete(sessionId);
  }

  goalStore.setLocalCreatedAt(goal.goal_id, new Date().toISOString());

  if (goal.status !== 'completed') {
    goalStore.markGoalSeenActive(goal.goal_id);
    // 目标曾经 completed 过（编辑复活/其它途径重新进入非 completed 状态）——清掉旧的隐藏标记，
    // 不然它下次再完成时 GoalBar 会因为这个陈旧的 true 直接判定"该隐藏"，一秒都不展示就消失。
    goalStore.clearBannerHidden(goal.goal_id);
    goalStore.setGoal(sessionId, goal);
    goalStore.setPendingAction(sessionId, null);
    return;
  }

  const phase = goalStore.getGoalCompletionPhase(goal.goal_id);
  goalStore.setPendingAction(sessionId, null);
  // goal 数据本身（含 objective）永远落进 store，不管是不是要展示 GoalBar——MessageItem 的
  // "设为目标"徽章靠字符串匹配 goal.objective，之前完成态曾经把 goal 整个置 null 来隐藏
  // GoalBar，副作用是刷新页面后连徽章也一起丢了。GoalBar 是否展示改用下面的 hideGoalBanner
  // 单独控制，不再靠 goal 是否存在来判断。
  goalStore.setGoal(sessionId, goal);
  if (phase === 'completed-announced') {
    // 已经宣布/判定过一次了（无论是走过完整跳变流程，还是当初就判定为"发现即完成"），不重复处理
    return;
  }

  const isLiveTransition = phase === 'seen-active';
  goalStore.markGoalCompletedAnnounced(goal.goal_id);

  if (!isLiveTransition) {
    // get/事件第一次拿到就已经是 completed——GoalBar 不展示（用户没看见跳变过程），但 goal
    // 数据保留，徽章匹配等消费方不受影响
    goalStore.hideGoalBanner(goal.goal_id);
    return;
  }

  // 实时目睹的跳变：等这一轮回复正文落地后，再一起展示冻结态 + 完成消息，避免完成提示抢跑到
  // 它引用的那条回复上方。内容用 goal.completed: 前缀 + JSON 编码，MessageItem 检测到后渲染
  // GoalCompletedCard（卡片+头部标签样式），跟普通回复气泡明显区分开。
  scheduleAfterTurnSettles(sessionId, () => {
    const messageId = `goal-completed-${goal.goal_id}`;
    // "现在"必然晚于它引用的那条回复——回复的时间戳是收到第一个 chat.delta 时盖的章，不会再被
    // chat.final 收尾时改动（见 chat.final 处理里去掉时间戳覆盖的注释），早于整轮跑完+判定目标
    // 完成的这一刻，不需要额外兜底。
    const timestamp = new Date().toISOString();
    const content = buildGoalCompletedContent({ evidence: goal.last_assessment?.evidence?.trim() });
    useChatStore.getState().addMessage(sessionId, {
      id: messageId,
      role: 'assistant',
      content,
      timestamp,
    });
    // 这条消息纯前端合成，从未写进后端 session 历史——刷新页面后 history.get 拉回来的历史里
    // 没有它，会随 replaceHistoryMessages 整体覆盖消失。存一份到 localStorage，历史加载完成后
    // （App.tsx）按时间戳把它插回去，见 mergePersistedGoalCompletionMessages。
    goalStore.recordCompletedGoalMessage({ sessionId, id: messageId, content, timestamp });

    const existingTimer = hideTimerMap.get(goal.goal_id);
    if (existingTimer !== undefined) {
      window.clearTimeout(existingTimer);
    }
    const timer = window.setTimeout(() => {
      hideTimerMap.delete(goal.goal_id);
      const current = useGoalStore.getState().runtimes[sessionId]?.goal;
      // 展示期间用户没有手动清除/编辑目标才自动隐藏，避免和用户的显式操作打架
      if (current?.goal_id === goal.goal_id) {
        useGoalStore.getState().hideGoalBanner(goal.goal_id);
      }
    }, GOAL_COMPLETED_AUTO_HIDE_MS);
    hideTimerMap.set(goal.goal_id, timer);
  });
}

/**
 * 目标查询（command.goal get）的统一入口，带重试 + unknown 兜底（真实环境联调方案 C.e）：
 * 失败先按 GOAL_GET_RETRY_DELAYS_MS 重试，全部重试完还失败就把 queryStatus 置 'unknown'
 * （GoalBar 据此展示"状态未知"、全部操作按钮置灰），不再抛错、不插聊天错误消息——这是背景
 * 巡检性质的调用（会话切换、断线重连、1 分钟无更新兜底都会触发），不是用户主动点击的操作，
 * 不需要用系统消息打扰聊天记录。
 *
 * 也被 goalAction 的 pause/resume/clear 失败兜底复用：一元 RPC 失败时 webClient 目前不会把
 * payload.goal 透传进 WebError（见 webClient.ts resolvePending 只读顶层 error/code），拿不到
 * 失败当时的目标快照，索性直接用这个函数重新问一次权威状态。
 *
 * lastAttemptAtMap 记录的是"每次调用本函数的时刻"（不管这轮 3 连击最终成没成功），只给巡检
 * effect 在 unknown 态下判断退避窗口用；跟 lastGoalEventAtMap（只在成功时更新，判断数据新鲜度）
 * 是两回事，不要混用。
 */
async function performGoalGet(
  sessionId: string,
  mode: string,
  hideTimerMap: Map<string, number>,
  lastGoalEventAtMap?: Map<string, number>,
  lastAttemptAtMap?: Map<string, number>
): Promise<void> {
  lastAttemptAtMap?.set(sessionId, Date.now());
  for (let attempt = 0; ; attempt += 1) {
    try {
      const goal = await requestGoalAction({ sessionId, action: 'get', mode });
      applyIncomingGoal(sessionId, goal, hideTimerMap, lastGoalEventAtMap);
      return;
    } catch {
      if (attempt >= GOAL_GET_RETRY_DELAYS_MS.length) {
        useGoalStore.getState().setQueryStatus(sessionId, 'unknown');
        useGoalStore.getState().setPendingAction(sessionId, null);
        return;
      }
      await new Promise((resolve) => window.setTimeout(resolve, GOAL_GET_RETRY_DELAYS_MS[attempt]));
    }
  }
}

/**
 * 会话历史加载完成后调用：把 localStorage 里持久化的"目标完成"消息（见 applyIncomingGoal 的
 * 实时跳变分支）按时间戳合并回刚加载的历史消息数组里——这些消息从未写进后端 session 历史，
 * 单靠 history.get 的结果永远不会包含它们。已经在 messages 里的（极端情况下未来后端也开始
 * 持久化同 id 的消息）不重复插入。
 */
export function mergePersistedGoalCompletionMessages(sessionId: string, messages: Message[]): Message[] {
  const persisted = useGoalStore.getState().getCompletedGoalMessagesForSession(sessionId);
  if (persisted.length === 0) return messages;
  const existingIds = new Set(messages.map((m) => m.id));
  const missing = persisted.filter((record) => !existingIds.has(record.id));
  if (missing.length === 0) return messages;
  const merged: Message[] = [
    ...messages,
    ...missing.map((record) => ({
      id: record.id,
      role: 'assistant' as const,
      content: record.content,
      timestamp: record.timestamp,
    })),
  ];
  merged.sort((a, b) => new Date(a.timestamp).getTime() - new Date(b.timestamp).getTime());
  return merged;
}

/**
 * 会话历史加载完成后调用：给命中 goalStore 持久化 objective 文本列表的 user 消息回填
 * `isGoalObjectiveMessage`（见 goalStore.ts objectiveMessageTexts 的注释）。优先尊重后端
 * history 已下发的 `is_goal_objective_message`（historyRestore 已映射到该字段）；没有后端
 * 标记时再按 content 与本地 objective 文本列表核对——兼容旧会话 / 清过缓存前的数据。
 */
export function stampGoalObjectiveMessages(sessionId: string, messages: Message[]): Message[] {
  const objectiveTexts = useGoalStore.getState().getGoalObjectiveTextsForSession(sessionId);
  if (objectiveTexts.length === 0) return messages;
  const objectiveTextSet = new Set(objectiveTexts);
  let changed = false;
  const stamped = messages.map((message) => {
    if (message.role !== 'user' || message.isGoalObjectiveMessage) return message;
    if (!objectiveTextSet.has(message.content)) return message;
    changed = true;
    return { ...message, isGoalObjectiveMessage: true };
  });
  return changed ? stamped : messages;
}

function getConnectSignature(options: WebConnectOptions): string {
  // runtimeScope 必须进入签名：bot_id 等握手 query 变化时要重连，
  // 否则 Agent 一直拿不到 metadata.routing.bot_id。
  const scope = getRuntimeScope();
  return JSON.stringify({
    provider: options.provider || '',
    apiKey: options.apiKey || '',
    apiBase: options.apiBase || '',
    model: options.model || '',
    projectDir: options.projectDir || '',
    userId: scope.userId || '',
    groupId: scope.groupId || '',
    botId: scope.botId || '',
  });
}

function pickString(...values: unknown[]) {
  for (const value of values) {
    if (typeof value === 'string' && value.trim()) {
      return value;
    }
  }
  return undefined;
}

function resolveInterruptResumeMode(sessionId: string): AgentMode {
  const sessionStore = useSessionStore.getState();
  const session =
    sessionStore.currentSession?.session_id === sessionId
      ? sessionStore.currentSession
      : sessionStore.sessions.find((item) => item.session_id === sessionId);
  if (session?.team_name?.trim()) return 'team';
  return normalizeAgentMode(sessionStore.runtimes[sessionId]?.mode);
}

/**
 * 取该会话的 work_mode（`work` / `code`）。
 *
 * 与 `getSessionWorkContext` 同一套取值顺序：session → selectedProject →
 * workspaceStore。这里单独抽出，是因为 team + plan 时 `resolvePlanWireMode`
 * 要据此区分 `team.plan.normal` / `team.plan.code`，而那个函数不读 store。
 */
function getSessionWorkMode(sessionId: string): string | undefined {
  const sessionStore = useSessionStore.getState();
  const workspaceStore = useWorkspaceStore.getState();
  const session =
    sessionStore.currentSession?.session_id === sessionId
      ? sessionStore.currentSession
      : sessionStore.sessions.find((item) => item.session_id === sessionId);
  const selectedProject = workspaceStore.selectedProject;
  return session?.work_mode || selectedProject?.work_mode || workspaceStore.workMode;
}

/**
 * 组合出本次请求要发送的 mode。
 *
 * UI 的 `AgentMode` 只有 agent / team / auto_harness；Plan 是独立开关。所有出站
 * 请求（普通消息、队列重发、interrupt resume）都必须走这里，否则 Plan 状态会被
 * `normalizeAgentMode` 抹平，后端就收不到 `agent.plan`。team + plan 时还要带上
 * work_mode，以便 `resolvePlanWireMode` 路由到 `team.plan.normal` / `team.plan.code`。
 */
function resolveOutgoingMode(sessionId: string, baseMode: AgentMode | string | undefined): string {
  return resolvePlanWireMode(
    baseMode,
    usePlanStore.getState().isActive(sessionId),
    getSessionWorkMode(sessionId)
  );
}

/**
 * 用户手动打开 Plan 开关后的第一条 Plan 消息要额外带 `plan_entry_source`。
 *
 * 后端用它区分"用户明确要求进入 Plan"和"开关没复位导致的残留请求"：没有这个
 * 标记时，一个刚执行完计划的会话会被防重入闸门拦下并通知前端复位开关。
 */
function resolvePlanEntryPayload(
  sessionId: string,
  outgoingMode: string
): Record<string, string> {
  if (!isPlanWireMode(outgoingMode)) return {};
  if (!usePlanStore.getState().hasPendingExplicitEntry(sessionId)) return {};
  return { plan_entry_source: 'plan_toggle' };
}

/** 请求成功发出后才消费标记，失败时保留以便重试。 */
function consumePlanEntryMark(sessionId: string, outgoingMode: string): void {
  if (!isPlanWireMode(outgoingMode)) return;
  usePlanStore.getState().consumeExplicitEntry(sessionId);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function getPayloadSessionId(payload: Record<string, unknown>): string | undefined {
  const direct = pickString(payload.session_id, payload.parent_session_id);
  if (direct) {
    return direct;
  }
  const nestedPayload = payload.payload;
  if (isRecord(nestedPayload)) {
    const nested = pickString(nestedPayload.session_id);
    if (nested) {
      return nested;
    }
    const nestedEvent = nestedPayload.event;
    if (isRecord(nestedEvent)) {
      return pickString(nestedEvent.session_id);
    }
  }
  const event = payload.event;
  if (isRecord(event)) {
    return pickString(event.session_id);
  }
  return undefined;
}

function getPayloadRequestId(payload: Record<string, unknown>): string | undefined {
  const direct = pickString(payload.request_id, payload.rid);
  if (direct) {
    return direct;
  }
  const nestedPayload = payload.payload;
  if (isRecord(nestedPayload)) {
    const nested = pickString(nestedPayload.request_id, nestedPayload.rid);
    if (nested) {
      return nested;
    }
  }
  return undefined;
}

function parseShutdownMemberName(value: unknown): string | undefined {
  if (typeof value !== 'string') {
    return undefined;
  }
  const match = value.match(/Member shutdown:\s*member_name=([^\s,]+)/);
  return match?.[1]?.trim() || undefined;
}

function getShutdownMemberFromToolCall(toolCall: ToolCall): string | undefined {
  if (toolCall.name !== 'shutdown_member') {
    return undefined;
  }
  return pickString(
    toolCall.arguments.member_name,
    toolCall.arguments.member_id,
    toolCall.arguments.name
  );
}

function getShutdownMemberFromToolResult(toolResult: ToolResult): string | undefined {
  if (toolResult.toolName !== 'shutdown_member') {
    return parseShutdownMemberName(toolResult.result);
  }
  return parseShutdownMemberName(toolResult.result) || parseShutdownMemberName(toolResult.summary);
}

/** 交接文档 §2.4：这些 Heartbeat 管理 Tool 成功执行后要刷新已打开面板的任务列表；
 * heartbeat_list_jobs/heartbeat_get_job/heartbeat_preview_job 是只读 Tool，不在其列。 */
const HEARTBEAT_MUTATION_TOOL_NAMES = new Set([
  'heartbeat_create_job',
  'heartbeat_update_job',
  'heartbeat_delete_job',
  'heartbeat_toggle_job',
  'heartbeat_run_now',
  'heartbeat_cancel_run',
]);

/** 评审 N-5：心跳终态收口的 run_id 去重缓存上限。Set 只增不清会随心跳轮数缓慢增长；
 * 超限裁掉一半最旧的——被裁掉的只可能是极老 run 的迟到重复终态事件，普通轮终态兜底
 * 同款收口动作（setProcessing(false)/排空队列）在 idle 下幂等，重新执行不会引入新状态。 */
const HEARTBEAT_CLOSE_RUN_ID_CACHE_LIMIT = 128;

// The task card's title/content are now sourced solely from the backend
// `team.task` events (which carry the DB task_id + body) and the `team.snapshot`
// fallback — never from tool_call arguments. Building an optimistic card from
// the tool_call `id` produced a duplicate card because the LLM's `id` differs
// from the DB task_id AgentCore falls back to (see OpenSpec change
// `fix-team-task-card-duplicate`, D5). So `create_task` / `update_task` no
// longer pre-create cards; `claim_task` was already a no-op. This handler is
// kept as an explicit early return so the call site stays intentional.
function applyTeamTaskToolCall(_sessionId: string, _toolCall: ToolCall) {
  return;
}

interface UseWebSocketOptions {
  activeSessionId?: string;
  provider?: string;
  apiKey?: string;
  apiBase?: string;
  model?: string;
  projectDir?: string;
  onConnect?: (payload: ConnectionAckPayload) => void;
  onDisconnect?: () => void;
  onError?: (error: string) => void;
  onConfigChanged?: (updatedKeys?: string[]) => void;
}

interface UseWebSocketReturn {
  isConnected: boolean;
  connectionState: WebConnectionState;
  request: <T = unknown>(
    method: string,
    params?: Record<string, unknown>,
    options?: WebRequestOptions
  ) => Promise<T>;
  persistMedia: (content: string, sessionId: string, mediaItems: MediaItem[]) => Promise<PersistMediaResponse>;
  persistDocuments: (content: string, sessionId: string, mediaItems: MediaItem[]) => Promise<PersistMediaResponse>;
  sendMessage: (content: string, sessionId: string, mediaItems?: MediaItem[], rsiHarnessId?: string) => Promise<boolean>;
  sendLongHorizonKick: (
    sessionId: string,
    query: string,
    extra?: { taskId?: string; stageId?: string }
  ) => Promise<boolean>;
  sendStructuredChatContent: (content: unknown, sessionId: string) => Promise<void>;
  interrupt: (
    sessionId: string,
    intent: InterruptIntent,
    options?: { newInput?: string }
  ) => Promise<void>;
  pause: (sessionId: string) => Promise<void>;
  cancel: (sessionId: string) => Promise<void>;
  supplement: (sessionId: string, newInput: string) => Promise<void>;
  resume: (sessionId: string) => Promise<void>;
  switchMode: (sessionId: string, mode: AgentMode) => Promise<void>;
  disconnect: () => void;
  sendUserAnswer: (
    sessionId: string,
    requestId: string,
    answers: UserAnswer[],
    source?: string,
    status?: UserAnswerStatus
  ) => Promise<boolean>;
  respondActivate: (
    sessionId: string,
    interactionId: string,
    action: 'accept' | 'reject',
    feedback?: string
  ) => Promise<void>;
  setGoalObjective: (sessionId: string, objective: string) => Promise<void>;
  pauseGoal: (sessionId: string) => Promise<void>;
  resumeGoal: (sessionId: string) => Promise<void>;
  clearGoal: (sessionId: string) => Promise<void>;
  refreshGoal: (sessionId: string) => Promise<void>;
  drainTaskQueueIfIdle: (sessionId: string) => void;
  getInflightCount: () => number;
}

interface PersistMediaResponse {
  content?: string;
  query?: string;
  media_items?: Record<string, unknown>[];
  files?: Record<string, unknown>;
}

function isPersistedMediaItem(item: MediaItem): boolean {
  return typeof item.path === 'string' && item.path.trim().length > 0;
}

function isObsMediaItem(item: MediaItem): boolean {
  return typeof item.url === 'string' && item.url.trim().startsWith('http');
}

function getMediaMimeType(item: MediaItem): string {
  return item.mime_type || item.mimeType;
}

function toPersistedMediaRecord(item: MediaItem): Record<string, unknown> {
  return {
    type: item.type,
    filename: item.filename,
    mime_type: getMediaMimeType(item),
    path: item.path,
    size_bytes: item.size_bytes ?? item.sizeBytes,
  };
}

function toObsMediaRecord(item: MediaItem): Record<string, unknown> {
  return {
    type: item.type,
    filename: item.filename,
    mime_type: getMediaMimeType(item),
    url: item.url,
    size_bytes: item.size_bytes ?? item.sizeBytes,
  };
}

function buildObsChatFiles(mediaItems: MediaItem[]): Array<Record<string, unknown>> {
  return mediaItems.filter(isObsMediaItem).map((item) => ({
    url: item.url,
    name: item.filename,
    filename: item.filename,
    size: item.size_bytes ?? item.sizeBytes ?? 0,
    mime_type: getMediaMimeType(item),
  }));
}

function slimPersistedMediaRecords(items: Record<string, unknown>[]): Record<string, unknown>[] {
  return items.map((item) => ({
    type: item.type,
    filename: item.filename,
    mime_type: item.mime_type ?? item.mimeType,
    path: item.path,
    url: item.url,
    size_bytes: item.size_bytes ?? item.sizeBytes,
  }));
}

function buildPersistedMediaFiles(mediaItems: MediaItem[]): Record<string, unknown> {
  const files: Record<string, unknown> = {};
  const images = mediaItems.filter((item) => item.type === 'image');
  const documents = mediaItems.filter((item) => item.type === 'document');
  if (images.length) {
    files.uploaded_images = images.map((item) => ({
      filename: item.filename,
      path: item.path,
      mime_type: getMediaMimeType(item),
      size_bytes: item.size_bytes ?? item.sizeBytes,
    }));
  }
  if (documents.length) {
    files.uploaded_documents = documents.map((item) => ({
      filename: item.filename,
      path: item.path,
      mime_type: getMediaMimeType(item),
      size_bytes: item.size_bytes ?? item.sizeBytes,
    }));
  }
  return files;
}

function getSessionWorkContext(sessionId: string): Record<string, unknown> {
  const sessionStore = useSessionStore.getState();
  const workspaceStore = useWorkspaceStore.getState();
  const session =
    sessionStore.currentSession?.session_id === sessionId
      ? sessionStore.currentSession
      : sessionStore.sessions.find((item) => item.session_id === sessionId);
  const selectedProject = workspaceStore.selectedProject;
  const projectId = session?.project_id || selectedProject?.project_id || '';
  const projectDir = session?.project_dir || selectedProject?.project_dir || '';
  const workMode = session?.work_mode || selectedProject?.work_mode || workspaceStore.workMode;
  return {
    ...(projectId ? { project_id: projectId } : {}),
    ...(projectDir ? { project_dir: projectDir } : {}),
    ...(workMode ? { work_mode: workMode } : {}),
  };
}

interface ContextCompressionStatePayload extends Record<string, unknown> {
  status?: string;
  summary?: string;
  operation_id?: string;
  phase?: string;
  processor?: string;
}

interface PendingContextCompressionStart {
  timer: number;
  runtimeState: Omit<ContextCompressionRuntime, 'status'>;
  shown: boolean;
}

function normalizeAgentMode(rawMode: unknown): AgentMode {
  if (typeof rawMode !== 'string') return 'agent';
  // 后端 session.mode 可能带 `.plan` 后缀（`agent.plan` / `team.plan.normal` /
  // `team.plan.code`），先剥掉后缀再归一化，否则 `team.plan.*` 会落进下面的
  // 兜底分支被误判成单 agent。
  const normalized = stripPlanSuffix(rawMode.trim().toLowerCase());
  if (normalized === 'team' || normalized === 'team.code' || normalized === 'code.team') {
    return 'team';
  }
  if (normalized === 'auto_harness') return 'auto_harness';
  return 'agent';
}

function unsupportedEvolutionModeMessage(content: string, mode: AgentMode): string | null {
  const trimmed = content.trim();
  const isEvolutionCommand =
    trimmed === '/evolve' ||
    trimmed.startsWith('/evolve ') ||
    trimmed === '/evolve_simplify' ||
    trimmed.startsWith('/evolve_simplify ');
  if (!isEvolutionCommand || mode === 'agent' || mode === 'team') {
    return null;
  }
  return `${mode} 模式下演进功能不可用。`;
}

const EVENT_DEDUP_WINDOW_MS = 1500;
const CONTEXT_COMPRESSION_START_DELAY_MS = 300;

function normalizeEventTimestampIso(value: unknown): string {
  const ms = parseTimestampToMs(value);
  if (Number.isFinite(ms)) {
    const iso = timestampMsToIso(ms);
    if (iso) {
      return iso;
    }
  }
  return new Date().toISOString();
}

// Flash sends complete snapshots. Ignore malformed frames rather than clearing a valid plan.
function flashTaskTodos(payload: Record<string, unknown>): TodoItem[] | null {
  if (payload.source !== 'todo' || !Array.isArray(payload.tasks)) return null;
  const todos: TodoItem[] = [];
  const timestamp = normalizeEventTimestampIso(payload.timestamp);
  for (const task of payload.tasks) {
    if (!isRecord(task) || typeof task.task_id !== 'string' || typeof task.task_content !== 'string') return null;
    const id = task.task_id.startsWith('todo:') ? task.task_id.slice('todo:'.length) : '';
    const status = TODO_STATUSES.find(value => value === task.status);
    if (!id || !status) return null;
    todos.push({
      id,
      content: task.task_content,
      activeForm: typeof task.activeForm === 'string' ? task.activeForm : task.task_content,
      status,
      createdAt: timestamp,
      updatedAt: timestamp,
    });
  }
  return todos;
}

function isTeamTeammateMessagePayload(payload: Record<string, unknown>): boolean {
  return typeof payload.role === 'string' && payload.role.trim().toLowerCase() === 'teammate';
}

/** 仅当 final 覆盖本轮已展示全文时才允许折叠，避免步进 final 抹掉前文（如 A/B/C）。 */
function isHiddenTeamTeammateMessagePayload(mode: AgentMode, payload: Record<string, unknown>): boolean {
  return mode === 'team' && isTeamTeammateMessagePayload(payload);
}

function getTeamPayloadMemberName(payload: Record<string, unknown>): string | undefined {
  return pickString(payload.member_name, payload.member_id, payload.source_member);
}

function eventTimestampMs(payload: Record<string, unknown>): number {
  const parsed = parseTimestampToMs(payload.timestamp);
  return Number.isFinite(parsed) ? parsed : Date.now();
}

function stableEventId(...parts: unknown[]): string {
  return parts
    .map((part) => String(part ?? '').trim())
    .filter(Boolean)
    .join(':')
    .replace(/[^a-zA-Z0-9:_-]+/g, '-')
    .slice(0, 180);
}

function getAgentRefId(payload: Record<string, unknown>): string | undefined {
  const direct = payload.agent_ref;
  if (isRecord(direct)) {
    const id = pickString(direct.id);
    if (id) {
      return id;
    }
  }
  const nestedPayload = payload.payload;
  if (isRecord(nestedPayload)) {
    const nested = nestedPayload.agent_ref;
    if (isRecord(nested)) {
      return pickString(nested.id);
    }
  }
  return undefined;
}

function upsertHumanShareCommandFromEvent(
  payload: Record<string, unknown>,
  event: { member_id?: string; name?: string; mode?: string; timestamp?: number }
): void {
  if (event.mode !== 'human' || !event.member_id) {
    return;
  }
  const sessionId = getPayloadSessionId(payload);
  if (!sessionId) {
    return;
  }
  const teamName = getAgentRefId(payload) || 'unknown';
  const sessionRef = `team_${teamName}_session_${sessionId}`;
  useSessionStore.getState().upsertTeamHumanShareCommand(
    sessionId,
    {
      memberName: event.member_id,
      displayName: event.name,
      sessionId,
      teamName,
      sessionRef,
      joinCommand: `/join ${sessionRef} as ${event.member_id}`,
      exitCommand: `/exit ${sessionRef}`,
      status: 'pending',
      updatedAt: event.timestamp || Date.now(),
    },
  );
}

function stringifyCompact(value: unknown): string {
  if (typeof value === 'string') {
    return value;
  }
  try {
    return JSON.stringify(value);
  } catch {
    return String(value ?? '');
  }
}

function stringifyPayloadForDedup(payload: Record<string, unknown>): string {
  try {
    const serialized = JSON.stringify(payload);
    if (!serialized) {
      return '';
    }
    return serialized.length > 800 ? serialized.slice(0, 800) : serialized;
  } catch {
    return '';
  }
}

function makeEventDedupKey(
  eventName: string,
  payload: Record<string, unknown>,
  requestId?: string
): string {
  if (eventName === 'chat.final') {
    // 同一请求可有多条终稿。保留完整 payload（含 response_id），兼容没有请求标识的旧帧。
    return JSON.stringify([eventName, requestId || getPayloadRequestId(payload), payload]);
  }
  const payloadSessionId =
    typeof payload.session_id === 'string' ? payload.session_id : '';
  const payloadEventType =
    typeof payload.event_type === 'string' ? payload.event_type : '';
  const payloadSnapshot = stringifyPayloadForDedup(payload);
  return `${eventName}::${payloadSessionId}::${payloadEventType}::${payloadSnapshot}`;
}

export function useWebSocket(options: UseWebSocketOptions): UseWebSocketReturn {
  const { t } = useTranslation();
  const {
    provider,
    apiKey,
    apiBase,
    model,
    projectDir,
    onConnect,
    onDisconnect,
    onError,
    onConfigChanged,
  } = options;

  // 同步更新 ref，避免竞态条件
  // 必须在渲染阶段同步更新，否则 effect 执行之前收到的事件会被错误过滤
  const userInputVersionRef = useRef(0);
  const activeRequestIdRef = useRef<string | undefined>(undefined);
  /** 本会话实例发出的 interrupt 请求的 ws req id（用于识别属于本 tab 的 interrupt_result） */
  const pendingInterruptRequestIdsRef = useRef<Set<string>>(new Set());
  /** 已 cancel 的 chat.send request_id，用于丢弃取消后仍滞留在网关队列中的流式事件 */
  const suppressedChatRequestIdsRef = useRef<Set<string>>(new Set());
  /** 用户点击暂停后立即生效，暂停期间收到的流式事件写入暂存区 */
  const pauseHoldActiveRef = useRef(false);
  /** 被暂停的那条 chat.send 的 request_id，仅暂存与之匹配的事件 */
  const pausedStreamRequestIdRef = useRef<string | null>(null);
  const pausedEventsRef = useRef<WsEvent[]>([]);
  /** supplement 后待认领的新流 request_id（后端形如 req_{hex}_{interruptId}） */
  const pendingSupplementInterruptIdRef = useRef<string | null>(null);
  /** supplement 乐观退出暂停态的回滚信息：失败时据此重建暂停态 */
  const supplementRollbackRef = useRef<{ irid: string; pausedRid: string } | null>(null);
  /** 每会话一个有状态流式协议剥离器（跨 chunk 扣住未完整标记） */
  const deltaStripperRef = useRef<Map<string, (chunk: string) => string> | null>(null);
  if (deltaStripperRef.current === null) {
    deltaStripperRef.current = new Map();
  }
  // 立即同步更新，不等待 effect

  const [isConnected, setIsConnected] = useState(false);
  const [connectionState, setConnectionState] =
    useState<WebConnectionState>('idle');
  const lastConnectSignatureRef = useRef<string>('');
  const onConnectRef = useRef(onConnect);
  const onDisconnectRef = useRef(onDisconnect);
  const onErrorRef = useRef(onError);
  const onConfigChangedRef = useRef(onConfigChanged);
  const sendMessageRef = useRef<typeof sendMessage>();
  // 标记本地 sendMessage 刚发起但后端尚未确认 processing_status=true 的 session。
  // 用于区分"旧任务被打断的 false"和"任务正常结束的 false"——前者应跳过自动排空，
  // 因为新任务即将由后端启动（会紧跟一条 processing_status=true）。
  const localSendPendingRef = useRef<Set<string>>(new Set());
  // 已经为哪些计划审批落过正文气泡。同一个 request_id 可能被重复推送
  // （重连补发 / 历史恢复），去重后才不会出现两条一样的计划。
  const planBubbleRequestIdsRef = useRef<Set<string>>(new Set());
  // 点了「执行」、等待补发执行消息的会话。批准那一轮只负责退出计划模式，必须等它
  // 真正跑完（processing_status=false）才能发下一条，否则两条消息会同时打到后端。
  const pendingPlanExecuteRef = useRef<Set<string>>(new Set());
  const recentEventRef = useRef<Map<string, number>>(new Map());
  const teamToolCallMemberRef = useRef<Map<string, string>>(new Map());
  const shutdownMemberToolCallRef = useRef<Map<string, string>>(new Map());
  const clearedTeamPanelSessionRef = useRef<Set<string>>(new Set());
  const teamMemberOutputEventRef = useRef<Map<string, string>>(new Map());
  const eventDedupDroppedRef = useRef<Record<string, number>>({});
  const symphonyStatusTargetRef = useRef<Map<string, { messageId: string; baseContent: string }>>(
    new Map()
  );
  // goal_id -> 本地"完成后自动隐藏"定时器句柄，见 applyIncomingGoal
  const goalCompletedHideTimerRef = useRef<Map<string, number>>(new Map());
  /** session_id -> 最近一次成功落地 goal.snapshot/goal.updated 的时间戳，供 1 分钟无更新兜底巡检用 */
  const lastGoalEventAtRef = useRef<Map<string, number>>(new Map());
  /** session_id -> 最近一次调用 performGoalGet 的时间戳（不管成败），供 unknown 态退避巡检用 */
  const lastGoalGetAttemptAtRef = useRef<Map<string, number>>(new Map());
  const wasConnectedRef = useRef(false);
  const contextCompressionSummaryRef = useRef<Map<string, ContextCompressionSummary>>(new Map());
  const pendingContextCompressionStartRef =
    useRef<Map<string, PendingContextCompressionStart>>(new Map());
  const pendingTeamMemberContextCompressionStartRef =
    useRef<Map<string, PendingContextCompressionStart>>(new Map());
  const heldContextUsageSessionsRef = useRef<Set<string>>(new Set());
  const pendingContextUsageRef = useRef<Map<string, {
    rate: number;
    beforeCompressed: number | null;
    afterCompressed: number | null;
  }>>(new Map());
  const streamDeltaBatcherRef = useRef<ReturnType<typeof createStreamDeltaBatcher> | null>(null);
  if (streamDeltaBatcherRef.current === null) {
    streamDeltaBatcherRef.current = createStreamDeltaBatcher();
  }

  // Stores: 仅保留全局 action（A 类，不需要 sessionId）
  const {
    setConnected,
    setAvailableTools,
    setConnectionStats,
    updateSession,
    setContextCompressionStats,
    setTeamMemberContextCompressionStatus,
    clearTeamMemberContextCompressionStatus,
    clearAllTeamMemberContextCompressionStatus,
  } = useSessionStore();

  const resolveEventSessionId = useCallback(
    (payload: Record<string, unknown>): string | null => {
      const payloadSessionId = getPayloadSessionId(payload);
      if (!payloadSessionId) return null;
      ensureSessionRuntimes(payloadSessionId);
      return payloadSessionId;
    },
    []
  );

  const flushPendingStreamDelta = useCallback((sessionId: string) => {
    const streamId = useChatStore.getState().getRuntime(sessionId)?.currentStreamId;
    if (!streamId) return;
    streamDeltaBatcherRef.current?.flush(streamDeltaBatchKey(sessionId, streamId));
  }, []);

  // ── pause buffer 生命周期（回合自 enterprise_kub）──────────────────────────
  const clearPauseBuffer = useCallback(() => {
    pauseHoldActiveRef.current = false;
    pausedStreamRequestIdRef.current = null;
    pausedEventsRef.current = [];
  }, []);

  /** 加入取消抑制集合；设上限防长期会话内存缓慢增长 */
  const suppressChatRequestRid = useCallback((rid: string) => {
    const set = suppressedChatRequestIdsRef.current;
    set.add(rid);
    while (set.size > 64) {
      const oldest = set.values().next().value;
      if (oldest === undefined) break;
      set.delete(oldest);
    }
  }, []);

  const tryAdoptSupplementStreamRequestId = useCallback((eventRequestId: string): boolean => {
    const pendingInterruptId = pendingSupplementInterruptIdRef.current;
    if (!pendingInterruptId || !eventRequestId) return false;
    if (!eventRequestId.includes(pendingInterruptId)) return false;
    // 仅认领 supplement 流式 chat.send（req_ 前缀）；忽略 interrupt_result 附带的 interrupt id
    if (!eventRequestId.startsWith('req_')) return false;
    activeRequestIdRef.current = eventRequestId;
    pendingSupplementInterruptIdRef.current = null;
    if (pauseHoldActiveRef.current) {
      pausedStreamRequestIdRef.current = eventRequestId;
    }
    return true;
  }, []);

  const bindStreamRequestIdFromEvent = useCallback((eventRequestId: string) => {
    if (!isActiveStreamRequestId(eventRequestId)) return;
    const current = activeRequestIdRef.current?.trim() ?? '';
    if (!current || current.startsWith('interrupt-')) {
      activeRequestIdRef.current = eventRequestId;
    }
  }, []);

  const shouldHandleCurrentRequestEvent = useCallback((event: WsEvent): boolean => {
    return shouldHandleRequestEvent(event, {
      activeRequestId: activeRequestIdRef.current,
      pendingInterruptRequestIds: pendingInterruptRequestIdsRef.current,
    });
  }, []);

  const enterPauseHold = useCallback((sessionId: string) => {
    pauseHoldActiveRef.current = true;
    const activeRid = activeRequestIdRef.current?.trim() ?? '';
    pausedStreamRequestIdRef.current =
      activeRid && isActiveStreamRequestId(activeRid) ? activeRid : null;
    useChatStore.getState().setPaused(sessionId, true);
    useChatStore.getState().setProcessing(sessionId, false);
    useChatStore.getState().setThinking(sessionId, false);
    stopAllTts();
    const currentStreamId = useChatStore.getState().getRuntime(sessionId)?.currentStreamId;
    if (currentStreamId) {
      useChatStore.getState().updateMessage(sessionId, currentStreamId, { isStreaming: false });
    }
  }, []);

  const exitPauseHoldForNewTurn = useCallback(
    (sessionId: string, options?: { interruptRequestId?: string; suppressPausedStream?: boolean }): string | null => {
      const pausedRid = pausedStreamRequestIdRef.current ?? activeRequestIdRef.current;
      if (options?.suppressPausedStream !== false && pausedRid) {
        suppressChatRequestRid(pausedRid);
      }
      clearPauseBuffer();
      useChatStore.getState().setPaused(sessionId, false);
      useChatStore.getState().stopStreaming(sessionId);
      activeRequestIdRef.current = undefined;
      if (options?.interruptRequestId) {
        pendingSupplementInterruptIdRef.current = options.interruptRequestId;
      }
      return pausedRid ?? null;
    },
    [clearPauseBuffer, suppressChatRequestRid]
  );

  const flushPausedEvents = useCallback(() => {
    pauseHoldActiveRef.current = false;
    const events = pausedEventsRef.current.splice(0);
    for (const event of events) {
      webClient.replayBufferedEvent(event);
    }
  }, []);
  // ──────────────────────────────────────────────────────────────────────────

  const handleTtsPlayback = useCallback(
    (sessionId: string, messageId: string, content: string) => {
      const sanitized = sanitizeTtsText(content);
      if (!sanitized || sanitized.startsWith('[任务已中断]')) {
        return;
      }

      const existing = useChatStore.getState().getRuntime(sessionId)?.messages.find((msg) => msg.id === messageId);
      if (existing?.audioBase64) {
        return;
      }

      void (async () => {
        const versionAtStart = userInputVersionRef.current;
        const ttsSessionId = sessionId;
        const response = await fetchTtsAudio(
          sanitized,
          ttsSessionId && ttsSessionId !== 'new' ? ttsSessionId : undefined
        );
        if (!response?.success || !response.audio_base64) {
          return;
        }

        useChatStore.getState().updateMessage(sessionId, messageId, {
          audioBase64: response.audio_base64,
          audioMime: response.audio_mime,
        });

        if (versionAtStart !== userInputVersionRef.current) {
          return;
        }

        await playAudioBase64(
          response.audio_base64,
          response.audio_mime || 'audio/mpeg'
        );
      })();
    },
    []
  );

  const handleConnectionAck = useCallback(
    (payload: Record<string, unknown>) => {
      const ackPayload = payload as unknown as ConnectionAckPayload;
      setConnected(true);
      if (Array.isArray(ackPayload.tools)) {
        setAvailableTools(ackPayload.tools);
      }
      useChatStore.getState().setGlobalTaskRunning(Boolean(ackPayload.task_running));
      onConnectRef.current?.(ackPayload);
      void (async () => {
        try {
          const inboxPayload = await webClient.request<{
            inbox?: LongHorizonInboxItem[];
          }>('long_horizon_inbox');
          restoreRemindersFromInbox(
            Array.isArray(inboxPayload?.inbox) ? inboxPayload.inbox : []
          );
        } catch {
          // Inbox restore is best-effort on connect/reconnect.
        }
      })();
    },
    [setAvailableTools, setConnected]
  );

  // 断开连接
  const disconnect = useCallback(() => {
    webClient.disconnect();
  }, []);

  const request = useCallback(
    async <T = unknown>(
      method: string,
      params?: Record<string, unknown>,
      requestOptions?: WebRequestOptions
    ): Promise<T> => {
      if (method === 'chat.send') {
        // MCP Apps：chat.send 的全部构造点在此汇合——按目标会话注入 App
        // 交互上下文快照（metadata.mcp_app_contexts，后端消费缺座为已知
        // 限制；已携带时不覆盖）。send 路径与 App 确认流路径统一在此生效。
        const wireSession = String(params?.session_id ?? '');
        const contexts = getMcpAppContexts(wireSession);
        if (contexts.length > 0) {
          const existing = params?.metadata;
          const base = existing && typeof existing === 'object' && !Array.isArray(existing)
            ? existing as Record<string, unknown>
            : {};
          if (!('mcp_app_contexts' in base)) {
            params = { ...(params ?? {}), metadata: { ...base, mcp_app_contexts: contexts } };
          }
        }
      }
      return webClient.request<T>(method, params, requestOptions);
    },
    []
  );

  const findActiveTeamLeaderMessage = useCallback((sessionId: string) => {
    const messages = useChatStore.getState().getRuntime(sessionId)?.messages ?? [];
    return findActiveTeamLeaderMessageInTurn(messages);
  }, []);

  const closeActiveTeamLeaderMessages = useCallback((sessionId: string) => {
    const messages = useChatStore.getState().getRuntime(sessionId)?.messages ?? [];
    for (const msg of messages) {
      if (msg.id.startsWith('team-leader-') && msg.isStreaming) {
        useChatStore.getState().updateMessage(sessionId, msg.id, { isStreaming: false });
      }
    }
  }, []);

  const clearPendingContextCompressionStart = useCallback((sessionId: string) => {
    const pending = pendingContextCompressionStartRef.current.get(sessionId);
    if (pending) {
      window.clearTimeout(pending.timer);
      pendingContextCompressionStartRef.current.delete(sessionId);
    }
  }, []);

  const getTeamMemberContextCompressionKey = useCallback(
    (sessionId: string, memberId: string) => `${sessionId}\u0000${memberId}`,
    []
  );

  const clearPendingTeamMemberContextCompressionStart = useCallback((sessionId: string, memberId: string) => {
    const key = getTeamMemberContextCompressionKey(sessionId, memberId);
    const pending = pendingTeamMemberContextCompressionStartRef.current.get(key);
    if (!pending) return;
    window.clearTimeout(pending.timer);
    pendingTeamMemberContextCompressionStartRef.current.delete(key);
  }, [getTeamMemberContextCompressionKey]);

  const clearAllPendingTeamMemberContextCompressionStarts = useCallback(() => {
    for (const pending of pendingTeamMemberContextCompressionStartRef.current.values()) {
      window.clearTimeout(pending.timer);
    }
    pendingTeamMemberContextCompressionStartRef.current.clear();
  }, []);

  const resetContextCompressionTurn = useCallback((sessionId: string) => {
    clearPendingContextCompressionStart(sessionId);
    contextCompressionSummaryRef.current.delete(sessionId);
    useChatStore.getState().setContextCompressionStatus(sessionId, undefined);
  }, [clearPendingContextCompressionStart]);

  const finishContextCompressionTurn = useCallback((sessionId: string) => {
    clearPendingContextCompressionStart(sessionId);
    const summary = contextCompressionSummaryRef.current.get(sessionId);
    useChatStore.getState().setContextCompressionStatus(sessionId, undefined, summary && summary.count > 0 ? summary : undefined);
  }, [clearPendingContextCompressionStart]);

  const buildContextCompressionRuntimeState = useCallback(
    (payload: ContextCompressionStatePayload): Omit<ContextCompressionRuntime, 'status'> | null => {
      const summary = payload.summary?.trim() || '';
      if (!summary) return null;
      return {
        summary,
        operationId: payload.operation_id?.trim() || '',
        phase: payload.phase?.trim() || undefined,
        processor: payload.processor?.trim() || undefined,
      };
    },
    []
  );

  const handleContextCompressionState = useCallback(
    (sessionId: string, payload: ContextCompressionStatePayload) => {
      const status = payload.status?.trim().toLowerCase() || '';
      const runtimeState = buildContextCompressionRuntimeState(payload);
      if (!status || !runtimeState) return;

      if (status === 'completed') {
        clearPendingContextCompressionStart(sessionId);
        const current = contextCompressionSummaryRef.current.get(sessionId) ?? { count: 0, summaries: [] };
        const nextSummary = {
          count: current.count + 1,
          summaries: [...current.summaries, runtimeState.summary],
        };
        contextCompressionSummaryRef.current.set(sessionId, nextSummary);
        useChatStore.getState().setContextCompressionStatus(sessionId, {
          ...runtimeState,
          status: 'completed',
        });
        return;
      }

      if (status === 'started' || status === 'running') {
        clearPendingContextCompressionStart(sessionId);
        const pending: PendingContextCompressionStart = {
          runtimeState,
          shown: false,
          timer: window.setTimeout(() => {
            const current = pendingContextCompressionStartRef.current.get(sessionId);
            if (current !== pending) return;
            pending.shown = true;
            useChatStore.getState().setContextCompressionStatus(sessionId, {
              ...pending.runtimeState,
              status: 'running',
            });
          }, CONTEXT_COMPRESSION_START_DELAY_MS),
        };
        pendingContextCompressionStartRef.current.set(sessionId, pending);
        return;
      }

      if (status === 'noop' || status === 'skipped') {
        const pending = pendingContextCompressionStartRef.current.get(sessionId);
        if (pending && !pending.shown) {
          clearPendingContextCompressionStart(sessionId);
          return;
        }
        if (pending) {
          clearPendingContextCompressionStart(sessionId);
        }
        useChatStore.getState().setContextCompressionStatus(sessionId, {
          ...runtimeState,
          status: 'unchanged',
        });
        return;
      }

      if (status === 'failed' || status === 'error') {
        clearPendingContextCompressionStart(sessionId);
        useChatStore.getState().setContextCompressionStatus(sessionId, {
          ...runtimeState,
          status: 'failed',
        });
      }
    },
    [buildContextCompressionRuntimeState, clearPendingContextCompressionStart]
  );

  const findExistingTeamMemberId = useCallback((sessionId: string, memberName: unknown): string | null => {
    if (typeof memberName !== 'string' || !memberName.trim()) {
      return null;
    }
    const candidate = memberName.trim();
    const existingMember = useSessionStore
      .getState()
      .getRuntime(sessionId)
      ?.teamMembers.find((member) => member.member_id === candidate);
    return existingMember?.member_id || null;
  }, []);

  const handleTeamMemberContextCompressionState = useCallback(
    (sessionId: string, payload: ContextCompressionStatePayload, memberId: string) => {
      const status = payload.status?.trim().toLowerCase() || '';
      const runtimeState = buildContextCompressionRuntimeState(payload);
      if (!status || !runtimeState) return;

      if (status === 'completed') {
        clearPendingTeamMemberContextCompressionStart(sessionId, memberId);
        const current =
          useSessionStore.getState().getRuntime(sessionId)?.teamMemberContextCompression[memberId]?.summary;
        const nextSummary = {
          count: (current?.count || 0) + 1,
          summaries: [...(current?.summaries || []), runtimeState.summary],
        };
        setTeamMemberContextCompressionStatus(sessionId, memberId, {
          ...runtimeState,
          status: 'completed',
        }, nextSummary);
        return;
      }

      if (status === 'started' || status === 'running') {
        clearPendingTeamMemberContextCompressionStart(sessionId, memberId);
        const key = getTeamMemberContextCompressionKey(sessionId, memberId);
        const pending: PendingContextCompressionStart = {
          runtimeState,
          shown: false,
          timer: window.setTimeout(() => {
            if (pendingTeamMemberContextCompressionStartRef.current.get(key) !== pending) return;
            pending.shown = true;
            setTeamMemberContextCompressionStatus(sessionId, memberId, {
              ...pending.runtimeState,
              status: 'running',
            });
          }, CONTEXT_COMPRESSION_START_DELAY_MS),
        };
        pendingTeamMemberContextCompressionStartRef.current.set(key, pending);
        return;
      }

      if (status === 'noop' || status === 'skipped') {
        const key = getTeamMemberContextCompressionKey(sessionId, memberId);
        const pending = pendingTeamMemberContextCompressionStartRef.current.get(key);
        if (pending && !pending.shown) {
          clearPendingTeamMemberContextCompressionStart(sessionId, memberId);
          return;
        }
        if (pending) {
          clearPendingTeamMemberContextCompressionStart(sessionId, memberId);
        }
        setTeamMemberContextCompressionStatus(sessionId, memberId, {
          ...runtimeState,
          status: 'unchanged',
        });
        return;
      }

      if (status === 'failed' || status === 'error') {
        clearPendingTeamMemberContextCompressionStart(sessionId, memberId);
        setTeamMemberContextCompressionStatus(sessionId, memberId, {
          ...runtimeState,
          status: 'failed',
        });
      }
    },
    [
      buildContextCompressionRuntimeState,
      clearPendingTeamMemberContextCompressionStart,
      getTeamMemberContextCompressionKey,
      setTeamMemberContextCompressionStatus,
    ]
  );

  useEffect(() => {
    return () => {
      pendingContextCompressionStartRef.current.forEach((pending) => {
        window.clearTimeout(pending.timer);
      });
      pendingContextCompressionStartRef.current.clear();
      clearAllPendingTeamMemberContextCompressionStarts();
    };
  }, [clearAllPendingTeamMemberContextCompressionStarts]);

  const persistMedia = useCallback(
    async (content: string, sessionId: string, mediaItems: MediaItem[]) => {
      return request<PersistMediaResponse>('media.persist', {
        session_id: sessionId,
        content,
        media_items: mediaItems as unknown as Record<string, unknown>[],
      });
    },
    [request],
  );

  const persistDocuments = useCallback(
    async (content: string, sessionId: string, mediaItems: MediaItem[]) => {
      return request<PersistMediaResponse>(
        'document.persist',
        {
          session_id: sessionId,
          content,
          documents: mediaItems.map((item) => ({
            filename: item.filename,
            mime_type: getMediaMimeType(item),
            path: item.path,
            original_path: item.path,
            size_bytes: item.size_bytes ?? item.sizeBytes,
          })),
        },
        // Path validation only — no base64 transfer / parse
        { timeoutMs: 30_000 },
      );
    },
    [request],
  );

  // Goal（持续目标）控制：get/set/pause/resume/clear 共用一套 loading + 错误处理。
  // get/pause/clear 走非流式一次性响应，真的会有 res，用 requestGoalAction() 正常等待；
  // set/resume 走流式、正常路径上永远不会有 res（见 backend-requests.md #4），改用
  // sendGoalStreamCommand() 发出去就不等，真实状态全靠 goal.snapshot/goal.updated 事件驱动。
  const goalAction = useCallback(
    async (sessionId: string, action: GoalAction | 'get', objective?: string) => {
      ensureSessionRuntimes(sessionId);
      useGoalStore.getState().setPendingAction(sessionId, action === 'get' ? null : action);
      const mode = useSessionStore.getState().getRuntime(sessionId)?.mode ?? 'agent';

      const reportFailure = (error: unknown) => {
        const webError = error as WebError;
        const errorMsg = webError.message || t('network.sendMessageFailed');
        useChatStore.getState().addMessage(sessionId, {
          id: `error-${Date.now()}`,
          role: 'system',
          content: t('network.errorPrefix', { message: errorMsg }),
          timestamp: new Date().toISOString(),
        });
      };

      if (action === 'get') {
        // 查询本身的失败/重试/unknown 兜底统一交给 performGoalGet，这里不需要额外 try/catch。
        await performGoalGet(sessionId, mode, goalCompletedHideTimerRef.current, lastGoalEventAtRef.current, lastGoalGetAttemptAtRef.current);
        return;
      }

      if (action === 'set' || action === 'resume') {
        if (action === 'set' && objective) {
          // "设为目标"徽章要靠这份历史记录复原（见 goalStore.ts objectiveMessageTexts 的
          // 注释），发送这一刻就是唯一能拿到 objective 原文的地方，不能等回包再记。
          useGoalStore.getState().recordGoalObjectiveText(sessionId, objective);
        }
        try {
          await sendGoalStreamCommand({ sessionId, action, objective, mode });
        } catch (error) {
          // WS 层直接发送失败（未连接等）：这是能明确识别的失败，弹提示；set 不做进一步兜底
          // （"没有创建"本来就成立，不需要额外收敛），resume 按 b/c 步骤的约定补一次 get 兜底。
          useGoalStore.getState().setPendingAction(sessionId, null);
          reportFailure(error);
          if (action === 'resume') {
            await performGoalGet(sessionId, mode, goalCompletedHideTimerRef.current, lastGoalEventAtRef.current, lastGoalGetAttemptAtRef.current);
          }
          return;
        }
        // 没有数据可落——pendingAction 会在 goal.snapshot/goal.updated/execution.error 事件到达时
        // 清掉（applyGoalSnapshot -> applyIncomingGoal）。协议文档确认这条流式失败事件的 payload
        // 也一定带 goal 字段（哪怕是 null），所以 resume 的业务层失败不需要额外兜底 get。
        if (action === 'set') {
          // set 是 fire-and-forget，正常路径下应该很快会收到 goal.snapshot/execution.error
          // 把 pendingAction 清掉。这里延迟 GOAL_SET_CONVERGENCE_DELAY_MS 后补一次兜底 get，
          // 只覆盖"事件真的丢了"这类小概率情况（尤其是这个 session 第一次设置目标时，1 分钟
          // 无更新兜底轮询要求 store 里已有非空 goal 才会巡检，覆盖不到这个场景）——不在发送后
          // 立刻发，是因为立刻发会跟真正的 snapshot 赛跑，赢了反而用 set 落地前的旧数据提前
          // 清掉 pendingAction，重新打开"按钮提前解禁、能打出冲突指令"的窗口，等于没解决问题。
          window.setTimeout(() => {
            // 到点一看 pendingAction 已经不是 'set' 了，说明真正的事件已经收敛过一次，不需要
            // 再补——不管是被这次 set 自己的事件清的，还是用户切走后又发起了别的操作。
            if (useGoalStore.getState().runtimes[sessionId]?.pendingAction !== 'set') return;
            void requestGoalAction({ sessionId, action: 'get', mode })
              .then((goal) => applyIncomingGoal(sessionId, goal, goalCompletedHideTimerRef.current, lastGoalEventAtRef.current))
              .catch(() => {
                // 静默失败：这只是收敛用的兜底 get，真正的状态最终仍由 goal.updated 事件驱动。
              });
          }, GOAL_SET_CONVERGENCE_DELAY_MS);
        }
        return;
      }

      if (action === 'clear') {
        try {
          const goal = await requestGoalAction({ sessionId, action, mode });
          applyIncomingGoal(sessionId, goal, goalCompletedHideTimerRef.current, lastGoalEventAtRef.current);
          // active 目标被删除时的会话结束由 App.tsx handleClearGoal 显式补发 cancel/pause 负责
          // （真机联调确认只重置前端本地态不够，得发真信号），这里不用再管会话态。
        } catch (error) {
          // 一元 clear 失败时 webClient 目前不会把 payload.goal 透传进 WebError（见 webClient.ts
          // resolvePending），拿不到失败当时的目标快照，主动补一次 get 收敛。
          reportFailure(error);
          await performGoalGet(sessionId, mode, goalCompletedHideTimerRef.current, lastGoalEventAtRef.current, lastGoalGetAttemptAtRef.current);
        }
        return;
      }

      // action === 'pause'：同样是一元 RPC，失败兜底同 clear。
      try {
        const goal = await requestGoalAction({ sessionId, action, mode });
        applyIncomingGoal(sessionId, goal, goalCompletedHideTimerRef.current, lastGoalEventAtRef.current);
      } catch (error) {
        const webError = error as WebError;
        // code: invalid_state 说明目标这会儿已经不是 active 了（常见于跟 handleCancel 触发的
        // 后端"中断顺带暂停"竞态：两边几乎同时发，谁先到不确定，晚到的这次 pause 打过去时
        // 目标已经被另一条路径转过去了）——这只是提示"已经不需要再暂停"，不是真错误，不弹
        // 系统消息；其余失败（如 no_goal、网络异常）照常提示。
        if (webError.code !== 'invalid_state') {
          reportFailure(error);
        }
        await performGoalGet(sessionId, mode, goalCompletedHideTimerRef.current, lastGoalEventAtRef.current, lastGoalGetAttemptAtRef.current);
      }
    },
    [t]
  );

  const setGoalObjective = useCallback(
    (sessionId: string, objective: string) => goalAction(sessionId, 'set', objective),
    [goalAction]
  );
  const pauseGoal = useCallback((sessionId: string) => goalAction(sessionId, 'pause'), [goalAction]);
  const resumeGoal = useCallback((sessionId: string) => goalAction(sessionId, 'resume'), [goalAction]);
  const clearGoal = useCallback((sessionId: string) => goalAction(sessionId, 'clear'), [goalAction]);
  /**
   * 会话加载/切换时主动查一次当前 Goal 状态（协议文档 v2 §11 推荐流程第 3 步）——不这样做的话，
   * 刷新页面后 GoalBar 要等下一次 goal.updated 推送才会"自愈"重新出现，目标空闲/paused 时甚至
   * 会一直缺失（2026-07-21 真机联调发现，见 backend-requests.md #1 末尾）。
   */
  const refreshGoal = useCallback((sessionId: string) => goalAction(sessionId, 'get'), [goalAction]);

  // 发送聊天消息
  const sendMessage = useCallback(
    async (content: string, sessionId: string, mediaItems: MediaItem[] = [], rsiHarnessId?: string): Promise<boolean> => {
      const hasMedia = mediaItems.length > 0;
      // User-visible text is required; attachment-only / 【上传文档】-only payloads
      // must not send (matches InputArea canSubmit / handleSubmit).
      if (!stripUploadDocumentBlocks(content).trim()) return false;

      const currentMode = useSessionStore.getState().getRuntime(sessionId)?.mode;
      const unsupportedEvolutionMode = unsupportedEvolutionModeMessage(content, currentMode ?? 'agent');
      if (unsupportedEvolutionMode) {
        useChatStore.getState().addMessage(sessionId, {
          id: `error-${Date.now()}`,
          role: 'system',
          content: unsupportedEvolutionMode,
          timestamp: new Date().toISOString(),
        });
        return false;
      }

      const isInitialUserMessage = !useChatStore
        .getState()
        .getRuntime(sessionId)
        ?.messages.some((message) => message.role === 'user');
      if (isInitialUserMessage) {
        heldContextUsageSessionsRef.current.add(sessionId);
        pendingContextUsageRef.current.delete(sessionId);
        setContextCompressionStats(sessionId, {
          rate: 0,
          beforeCompressed: 0,
          afterCompressed: 0,
        });
        // Expert-team / dynamic open must create with empty title so the first
        // user turn can name the session (backend auto-titles when title empty).
        // Treat untitled placeholders as empty — older builds wrote「未命名对话」/「专家团」.
        const existingTitle = (
          useSessionStore.getState().sessions.find((s) => s.session_id === sessionId)?.title || ''
        ).trim();
        const isPlaceholderTitle = !existingTitle
          || existingTitle === t('multiSession.untitled')
          || existingTitle === t('chat.teamSession.label');
        const sessionExists = sessionId !== 'new'
          && useSessionStore.getState().sessions.some((item) => item.session_id === sessionId);
        if (isPlaceholderTitle && sessionExists) {
          const nextTitle = createConversationTitle(content).slice(0, 100);
          if (nextTitle) {
            // Persist first; only mirror locally after rename succeeds.
            void useWorkspaceStore.getState().renameSession(sessionId, nextTitle)
              .then(() => {
                updateSession(sessionId, { title: nextTitle });
                useWorkspaceStore.getState().patchSession(sessionId, { title: nextTitle });
              })
              .catch(() => {});
          }
        }
      }

      resetContextCompressionTurn(sessionId);
      userInputVersionRef.current += 1;
      stopAllTts();

      // A new query supersedes an unanswered inline question for this same session.
      if (useChatStore.getState().getRuntime(sessionId)?.pendingQuestion) {
        useChatStore.getState().setPendingQuestion(sessionId, null);
      }

      // 添加用户消息（附带输入栏选中的技能）
      // 气泡只展示用户原文；路径提示仅随 chat.send 发给 Agent。
      const selectedSkills = useSessionStore.getState().getRuntime(sessionId)?.selectedSkills ?? [];
      useChatStore.getState().addMessage(sessionId, {
        id: `user-${Date.now()}`,
        role: 'user',
        content: stripUploadDocumentBlocks(content) || content.replace(/\n*【上传文档[\s\S]*$/, '').trim() || content,
        mediaItems,
        timestamp: new Date().toISOString(),
        ...(selectedSkills.length > 0 ? { skills: selectedSkills } : {}),
      });
      // 发送后清空输入栏已选技能
      if (selectedSkills.length > 0) {
        useSessionStore.getState().clearSelectedSkills(sessionId);
      }

      // 不再预先创建助手消息，而是在收到第一个 content_chunk 时创建
      // 这样工具调用会先显示，然后才是助手的回复
      // HTTP 叠发时两条 SSE 无序，须先刷出已到前端的 delta 再封口，避免新 delta 写入旧泡。
      // WS 是单连接有序，提前封口会让路上的旧 delta 再开一个助手泡，故仅 HTTP 执行。
      if (getWebTransport() === 'http') {
        flushPendingStreamDelta(sessionId);
        useChatStore.getState().stopStreaming(sessionId);
      }

      useChatStore.getState().setProcessing(sessionId, true);
      useChatStore.getState().setThinking(sessionId, true);
      // 标记本地发起的发送，用于 processing_status 处理器区分"旧任务被打断"
      // 和"任务正常结束"——前者跳过自动排空
      localSendPendingRef.current.add(sessionId);

      // 正常调用接口
      const selectedModel = useSessionStore.getState().getEffectiveModelName(sessionId);
      const workContext = getSessionWorkContext(sessionId);
      if (currentMode === 'auto_harness') {
        useHarnessStore.getState().reset(sessionId);
      }
      if (currentMode === 'team') {
        if (clearedTeamPanelSessionRef.current.has(sessionId)) {
          clearedTeamPanelSessionRef.current.delete(sessionId);
        }
        useChatStore.getState().setPaused(sessionId, false);
        // 执行中追问：先收尾上一轮仍在 streaming 的 leader，避免新一轮气泡/头像挂错簇
        closeActiveTeamLeaderMessages(sessionId);
        useChatStore.getState().closeReasoning(sessionId, { dropEmpty: true });
      }
      try {
        let outgoingContent = content.replace(/\{\{skill:([^}]+)\}\}/g, '$1');
        let outgoingMediaItems: Record<string, unknown>[] | undefined;
        let outgoingFiles: Record<string, unknown> | Array<Record<string, unknown>> | undefined;
        if (hasMedia) {
          if (mediaItems.every(isObsMediaItem)) {
            outgoingMediaItems = mediaItems.map(toObsMediaRecord);
            outgoingFiles = buildObsChatFiles(mediaItems);
          } else if (mediaItems.every(isPersistedMediaItem)) {
            outgoingMediaItems = mediaItems.map(toPersistedMediaRecord);
            outgoingFiles = buildPersistedMediaFiles(mediaItems);
          } else {
            const imageItems = mediaItems.filter((item) => item.type !== 'document');
            const documentItems = mediaItems.filter((item) => item.type === 'document');
            const mergedItems: Record<string, unknown>[] = [];
            const mergedFiles: Record<string, unknown> = {};
            if (imageItems.length) {
              const persisted = await persistMedia(content, sessionId, imageItems);
              outgoingContent = persisted.content ?? persisted.query ?? content;
              if (Array.isArray(persisted.media_items)) {
                mergedItems.push(...persisted.media_items);
              }
              if (persisted.files && typeof persisted.files === 'object') {
                Object.assign(mergedFiles, persisted.files);
              }
            }
            if (documentItems.length) {
              const persistedDocs = await persistDocuments(content, sessionId, documentItems);
              if (Array.isArray(persistedDocs.media_items)) {
                mergedItems.push(...persistedDocs.media_items);
              }
              if (persistedDocs.files && typeof persistedDocs.files === 'object') {
                Object.assign(mergedFiles, persistedDocs.files);
              }
              // The composer could not persist these documents before send (a
              // brand-new session has no id yet), so its hint block carries
              // filenames without paths. Rewrite it now that paths exist —
              // team mode reads paths from the message text only.
              const documentHints = toUploadDocumentHints(persistedDocs.media_items);
              if (documentHints.length) {
                outgoingContent = withUploadDocumentBlock(outgoingContent, documentHints);
              }
            }
            outgoingMediaItems = mergedItems.length ? slimPersistedMediaRecords(mergedItems) : undefined;
            outgoingFiles = Object.keys(mergedFiles).length ? mergedFiles : undefined;
          }
        }
        // Goal 处于 active 时，普通输入按文档 §5.1 作为补充约束插入当前 Goal，而不是覆盖它
        const activeGoal = useGoalStore.getState().getRuntime(sessionId)?.goal;
        const inputMode = activeGoal?.status === 'active' ? 'steer' : undefined;
        const chatRequestId = makeClientRequestId('chat');
        activeRequestIdRef.current = chatRequestId;
        const outgoingMode = resolveOutgoingMode(sessionId, currentMode);

        // v2: no openDynamicTeam. Unbound + Swarm rides chat.send → host auto-bind.
        const sessionState = useSessionStore.getState();
        const priorTeamName = String(
          sessionState.sessions.find((item) => item.session_id === sessionId)?.team_name
            || (sessionState.currentSession?.session_id === sessionId
              ? sessionState.currentSession?.team_name
              : '')
            || '',
        ).trim();
        await request('chat.send', {
          session_id: sessionId,
          content: outgoingContent,
          ...(outgoingMediaItems ? { media_items: outgoingMediaItems } : {}),
          ...(outgoingFiles ? { files: outgoingFiles } : {}),
          mode: outgoingMode,
          ...(selectedModel ? { model_name: selectedModel } : {}),
          ...(outgoingMode.split('.')[0] === 'agent' && !inputMode && rsiHarnessId !== undefined
            ? { rsi_harness_installation_id: rsiHarnessId }
            : {}),
          ...workContext,
          skills: selectedSkills,
          ...(inputMode ? { input_mode: inputMode } : {}),
          ...resolvePlanEntryPayload(sessionId, outgoingMode),
        }, { requestId: chatRequestId });
        consumePlanEntryMark(sessionId, outgoingMode);
        // Sync host auto-bind team_name so SkillSelector XOR / picker stay honest.
        if (outgoingMode === 'team' && selectedSkills.length > 0 && !priorTeamName) {
          try {
            const meta = await request<{ team_name?: string }>('session.get_metadata', {
              session_id: sessionId,
            });
            const bound = String(meta?.team_name || '').trim();
            if (bound) {
              updateSession(sessionId, { team_name: bound, mode: 'team' });
            }
          } catch {
            // Non-fatal: host still enforces policy; UI may look unbound until refresh.
          }
        }
        return true;
      } catch (error) {
        const webError = error as WebError;
        localSendPendingRef.current.delete(sessionId);
        setConnectionStats({ lastError: webError.message });
        useChatStore.getState().setProcessing(sessionId, false);
        useChatStore.getState().setThinking(sessionId, false);
        const swarmCode = resolveSwarmSkillErrorCode(webError);
        const errorMsg = localizeSwarmSkillErrorMessage(
          swarmCode,
          webError.message || t('network.sendMessageFailed'),
          t,
        );
        onErrorRef.current?.(errorMsg);
        useChatStore.getState().addMessage(sessionId, {
          id: `error-${Date.now()}`,
          role: 'system',
          content: t('network.errorPrefix', { message: errorMsg }),
          timestamp: new Date().toISOString(),
        });
        return false;
      }
    },
    [
      closeActiveTeamLeaderMessages,
      flushPendingStreamDelta,
      persistDocuments,
      persistMedia,
      request,
      resetContextCompressionTurn,
      setContextCompressionStats,
      setConnectionStats,
      t,
      updateSession,
    ]
  );

  const sendLongHorizonKick = useCallback(
    async (
      sessionId: string,
      query: string,
      extra?: { taskId?: string; stageId?: string }
    ): Promise<boolean> => {
      if (!query.trim() || !sessionId.trim()) return false;

      resetContextCompressionTurn(sessionId);
      userInputVersionRef.current += 1;
      stopAllTts();

      // Same as normal sendMessage: show the kick text as a user bubble so the
      // timeline is not "agent-only".
      useChatStore.getState().addMessage(sessionId, {
        id: `user-lh-${Date.now()}`,
        role: 'user',
        content: query,
        timestamp: new Date().toISOString(),
      });

      if (getWebTransport() === 'http') {
        flushPendingStreamDelta(sessionId);
        useChatStore.getState().stopStreaming(sessionId);
      }

      useChatStore.getState().setProcessing(sessionId, true);
      useChatStore.getState().setThinking(sessionId, true);
      localSendPendingRef.current.add(sessionId);

      const currentMode = useSessionStore.getState().getRuntime(sessionId)?.mode;
      const selectedModel = useSessionStore.getState().getEffectiveModelName(sessionId);
      const workContext = getSessionWorkContext(sessionId);
      if (currentMode === 'auto_harness') {
        useHarnessStore.getState().reset(sessionId);
      }
      try {
        // Normal agent chat — do NOT tag as proactive_recommendation
        // (that path renders the unwanted 技能推荐 card).
        await request('chat.send', {
          session_id: sessionId,
          content: query,
          query,
          mode: currentMode || 'agent',
          ...(selectedModel ? { model_name: selectedModel } : {}),
          ...workContext,
          source: 'long_horizon',
          stage_event: 'start',
          ...(extra?.taskId ? { task_id: extra.taskId } : {}),
          ...(extra?.stageId ? { stage_id: extra.stageId } : {}),
        });
        return true;
      } catch (error) {
        const webError = error as WebError;
        localSendPendingRef.current.delete(sessionId);
        setConnectionStats({ lastError: webError.message });
        useChatStore.getState().setProcessing(sessionId, false);
        useChatStore.getState().setThinking(sessionId, false);
        const errorMsg = webError.message || t('network.sendMessageFailed');
        onErrorRef.current?.(errorMsg);
        return false;
      }
    },
    [flushPendingStreamDelta, request, resetContextCompressionTurn, setConnectionStats, t]
  );

  const sendStructuredChatContent = useCallback(
    async (content: unknown, sessionId: string) => {
      resetContextCompressionTurn(sessionId);
      userInputVersionRef.current += 1;
      stopAllTts();

      if (getWebTransport() === 'http') {
        flushPendingStreamDelta(sessionId);
        useChatStore.getState().stopStreaming(sessionId);
      }
      useChatStore.getState().setProcessing(sessionId, true);
      useChatStore.getState().setThinking(sessionId, true);

      const currentSessionState = useSessionStore.getState();
      const workContext = getSessionWorkContext(sessionId);
      const currentMode = currentSessionState.getRuntime(sessionId)?.mode;
      const selectedModel = currentSessionState.getEffectiveModelName(sessionId);
      if (currentMode === 'auto_harness') {
        useHarnessStore.getState().reset(sessionId);
      }
      if (currentMode === 'team') {
        useChatStore.getState().setPaused(sessionId, false);
      }
      try {
        const chatRequestId = makeClientRequestId('chat');
        activeRequestIdRef.current = chatRequestId;
        const outgoingMode = resolveOutgoingMode(sessionId, currentMode);
        await request('chat.send', {
          session_id: sessionId,
          content,
          mode: outgoingMode,
          ...(selectedModel ? { model_name: selectedModel } : {}),
          ...workContext,
          ...resolvePlanEntryPayload(sessionId, outgoingMode),
        }, { requestId: chatRequestId });
        consumePlanEntryMark(sessionId, outgoingMode);
      } catch (error) {
        const webError = error as WebError;
        setConnectionStats({ lastError: webError.message });
        useChatStore.getState().setProcessing(sessionId, false);
        useChatStore.getState().setThinking(sessionId, false);
        const errorMsg = webError.message || t('network.sendMessageFailed');
        onErrorRef.current?.(errorMsg);
        useChatStore.getState().addMessage(sessionId, {
          id: `error-${Date.now()}`,
          role: 'system',
          content: t('network.errorPrefix', { message: errorMsg }),
          timestamp: new Date().toISOString(),
        });
      }
    },
    [flushPendingStreamDelta, request, resetContextCompressionTurn, setConnectionStats, t]
  );

  // 存储sendMessage函数到ref
  useEffect(() => {
    sendMessageRef.current = sendMessage;
  }, [sendMessage]);

  /**
   * 队列非空时主动尝试排空一次，供"入队那一刻本来就没有任务在处理"的场景兜底
   * （典型是目标 active 但当前无聊天在跑时用户发消息——这条消息按设计要走排队，见
   * InputArea.tsx 里 isGoalActive 相关注释，但常规的两处自动排空触发点——
   * chat.processing_status 从 true→false、interrupt_result 完成——都要求"之前在
   * processing"，这种场景两个都不会触发，消息会永久卡在队列里，只能靠用户手动点
   * "恢复队列"）。isProcessing 为真时直接跳过，交给已有的 processing_status 处理器
   * 在真正空闲下来时接管，不会重复发送。
   */
  const drainTaskQueueIfIdle = useCallback((sessionId: string) => {
    const currentMode = useSessionStore.getState().getRuntime(sessionId)?.mode;
    if (currentMode !== 'agent') return;
    const runtime = useChatStore.getState().getRuntime(sessionId);
    if (runtime?.isProcessing || runtime?.queuePaused) return;
    const nextTask = runtime?.taskQueue[0];
    if (nextTask && sendMessageRef.current) {
      useChatStore.getState().removeFromTaskQueue(sessionId, nextTask.id);
      sendMessageRef.current(nextTask.content, sessionId);
    }
  }, []);

  /**
   * Heartbeat 自动轮的会话级收口：chat.final/execution.error/chat.error 三个终态事件里
   * 都可能触发一次，但同一个 run_id 只能真正收口一次——否则一次意外的"第二次终态事件"
   * 会把刚被 drainTaskQueueIfIdle 重新拉起的 isProcessing 又关掉，导致第二条排队消息在
   * 第一条还没收尾时就被并发发出去。收口动作本身沿用普通轮 chat.final 兜底同款的三个
   * 前置条件（历史加载中/Team 模式/Goal 续跑中都不动这个状态），不能只搬动作不搬护栏。
   */
  const heartbeatSessionCloseHandledRunIdsRef = useRef<Set<string>>(new Set());
  const closeHeartbeatSessionState = useCallback((sessionId: string, runId: string) => {
    if (heartbeatSessionCloseHandledRunIdsRef.current.has(runId)) return;
    // 评审 N-5：超上限时保留一半最新 run_id（Set 按插入序迭代），防止长期驻留的标签页
    // 随心跳轮数缓慢泄漏。裁剪窗口远大于同一 run 三个终态事件的到达间隔，正常去重不受影响。
    if (heartbeatSessionCloseHandledRunIdsRef.current.size >= HEARTBEAT_CLOSE_RUN_ID_CACHE_LIMIT) {
      heartbeatSessionCloseHandledRunIdsRef.current = new Set(
        Array.from(heartbeatSessionCloseHandledRunIdsRef.current)
          .slice(-Math.floor(HEARTBEAT_CLOSE_RUN_ID_CACHE_LIMIT / 2)),
      );
    }
    heartbeatSessionCloseHandledRunIdsRef.current.add(runId);
    if (useChatStore.getState().getRuntime(sessionId)?.isLoadingHistory) return;
    const currentMode = useSessionStore.getState().getRuntime(sessionId)?.mode;
    if (currentMode === 'team') return;
    const goalStillActive = useGoalStore.getState().runtimes[sessionId]?.goal?.status === 'active';
    if (goalStillActive) return;
    useChatStore.getState().setProcessing(sessionId, false);
    useChatStore.getState().setThinking(sessionId, false);
    drainTaskQueueIfIdle(sessionId);
  }, [drainTaskQueueIfIdle]);

  // 统一中断接口 - pause/cancel/supplement/resume
  const interrupt = useCallback(
    async (
      sessionId: string,
      intent: InterruptIntent,
      options?: { newInput?: string }
    ) => {
      const newInput = options?.newInput;
      if (intent === 'supplement' && newInput) {
        resetContextCompressionTurn(sessionId);
        userInputVersionRef.current += 1;
        stopAllTts();
        if (useSessionStore.getState().getRuntime(sessionId)?.mode === 'team') {
          closeActiveTeamLeaderMessages(sessionId);
        }
        useChatStore.getState().addMessage(sessionId, {
          id: `user-${Date.now()}`,
          role: 'user',
          content: newInput,
          timestamp: new Date().toISOString(),
        });
      }

      // 乐观本地状态变更（回合自 enterprise_kub）——先改 UI，不等后端确认
      const interruptRequestId = makeClientRequestId('interrupt');
      pendingInterruptRequestIdsRef.current.add(interruptRequestId);
      let cancelledRid: string | undefined;
      if (intent === 'pause') {
        enterPauseHold(sessionId);
      } else if (intent === 'cancel') {
        const activeRid = activeRequestIdRef.current;
        if (activeRid) {
          suppressChatRequestRid(activeRid);
          cancelledRid = activeRid;
        }
        clearPauseBuffer();
        pendingSupplementInterruptIdRef.current = null;
        useChatStore.getState().setProcessing(sessionId, false);
        useChatStore.getState().setThinking(sessionId, false);
        useChatStore.getState().stopStreaming(sessionId);
        activeRequestIdRef.current = undefined;
        useChatStore.getState().setPaused(sessionId, false);
      } else if (intent === 'supplement') {
        const pausedRid = exitPauseHoldForNewTurn(sessionId, { interruptRequestId });
        supplementRollbackRef.current = pausedRid
          ? { irid: interruptRequestId, pausedRid }
          : null;
        useChatStore.getState().setProcessing(sessionId, true);
        useChatStore.getState().setThinking(sessionId, true);
      }

      try {
        const params: Record<string, unknown> = {
          session_id: sessionId,
          intent,
          ...getSessionWorkContext(sessionId),
        };
        const currentMode = useSessionStore.getState().getRuntime(sessionId)?.mode;
        if (['pause', 'resume', 'cancel', 'supplement'].includes(intent)) {
          params.mode = currentMode;
          if (currentMode === 'team') {
            params.team = true;
          }
        }
        if (intent === 'supplement') {
          params.new_input = newInput ?? '';
          const selectedModel = useSessionStore.getState().getEffectiveModelName(sessionId);
          if (selectedModel) params.model_name = selectedModel;
        }
        await request('chat.interrupt', params, { requestId: interruptRequestId });
      } catch (error) {
        const webError = error as WebError;
        // 回滚乐观变更
        pendingInterruptRequestIdsRef.current.delete(interruptRequestId);
        if (intent === 'pause') {
          clearPauseBuffer();
          useChatStore.getState().setPaused(sessionId, false);
          // enterPauseHold 设了 processing/thinking=false 并停止 streaming，
          // pause 失败说明后端仍在处理，恢复执行态让 UI 与后端一致
          useChatStore.getState().setProcessing(sessionId, true);
          useChatStore.getState().setThinking(sessionId, true);
          const currentStreamId = useChatStore.getState().getRuntime(sessionId)?.currentStreamId;
          if (currentStreamId) {
            useChatStore.getState().updateMessage(sessionId, currentStreamId, { isStreaming: true });
          }
        } else if (intent === 'supplement') {
          // 请求未送达后端：任务仍处暂停态。重建暂停态（暂停期间缓冲的事件已被
          // 乐观路径丢弃、无法回放，但后续事件重新进入缓冲，UI 恢复"恢复"入口）。
          const roll = supplementRollbackRef.current;
          supplementRollbackRef.current = null;
          if (roll) {
            suppressedChatRequestIdsRef.current.delete(roll.pausedRid);
            pauseHoldActiveRef.current = true;
            pausedStreamRequestIdRef.current = roll.pausedRid;
            useChatStore.getState().setPaused(sessionId, true);
          }
          pendingSupplementInterruptIdRef.current = null;
          useChatStore.getState().setProcessing(sessionId, false);
          useChatStore.getState().setThinking(sessionId, false);
        } else if (intent === 'cancel') {
          // 回滚乐观抑制：取消请求没送达，后端任务仍在跑并会继续推流——
          // 不解除抑制的话，本回合真实回复会被过滤器永久吞掉。
          if (cancelledRid) {
            suppressedChatRequestIdsRef.current.delete(cancelledRid);
            if (!activeRequestIdRef.current) {
              activeRequestIdRef.current = cancelledRid;
            }
          }
          useChatStore.getState().setProcessing(sessionId, true);
          useChatStore.getState().setThinking(sessionId, true);
          const currentStreamId = useChatStore.getState().getRuntime(sessionId)?.currentStreamId;
          if (currentStreamId) {
            useChatStore.getState().updateMessage(sessionId, currentStreamId, { isStreaming: true });
          }
        }
        setConnectionStats({ lastError: webError.message });
        onErrorRef.current?.(webError.message || t('network.interruptFailed'));
      }
    },
    [
      clearPauseBuffer,
      closeActiveTeamLeaderMessages,
      enterPauseHold,
      exitPauseHoldForNewTurn,
      request,
      resetContextCompressionTurn,
      setConnectionStats,
      suppressChatRequestRid,
      t,
    ]
  );

  // 暂停 - 显式暂停当前任务
  const pause = useCallback(
    async (sessionId: string) => {
      try {
        await interrupt(sessionId, 'pause');
      } catch (error) {
        const webError = error as WebError;
        setConnectionStats({ lastError: webError.message });
        onErrorRef.current?.(webError.message || t('network.pauseFailed'));
      }
    },
    [interrupt, setConnectionStats, t]
  );

  const cancel = useCallback(
    async (sessionId: string) => {
      try {
        await interrupt(sessionId, 'cancel');
        useSubagentStore.getState().markRunningSubagentsCancelled(sessionId);
      } catch (error) {
        const webError = error as WebError;
        setConnectionStats({ lastError: webError.message });
        onErrorRef.current?.(webError.message || t('network.cancelFailed'));
      }
    },
    [interrupt, setConnectionStats, t]
  );

  const supplement = useCallback(
    async (sessionId: string, newInput: string) => {
      try {
        await interrupt(sessionId, 'supplement', { newInput });
      } catch (error) {
        const webError = error as WebError;
        setConnectionStats({ lastError: webError.message });
        onErrorRef.current?.(webError.message || t('network.supplementFailed'));
      }
    },
    [interrupt, setConnectionStats, t]
  );

  // 恢复 - 恢复暂停的任务
  const resume = useCallback(
    async (sessionId: string) => {
      try {
        await interrupt(sessionId, 'resume');
        useChatStore.getState().setPaused(sessionId, false);
      } catch (error) {
        const webError = error as WebError;
        setConnectionStats({ lastError: webError.message });
        onErrorRef.current?.(webError.message || t('network.resumeFailed'));
      }
    },
    [interrupt, setConnectionStats, t]
  );

  // 切换模式
  const switchMode = useCallback(
    async (sessionId: string, mode: AgentMode) => {
      // 标记正在切换模式
      useChatStore.getState().setSwitchingMode(sessionId, true);

      const currentMode = useSessionStore.getState().getRuntime(sessionId)?.mode;
      // Reset harnessStore when leaving auto_harness mode
      if (currentMode === 'auto_harness' && mode !== 'auto_harness') {
        useHarnessStore.getState().reset(sessionId);
      }

      // 只有在有任务执行时才调用 interrupt
      if (sessionId && sessionId !== 'new') {
        const runtime = useChatStore.getState().getRuntime(sessionId);
        if (runtime?.isProcessing || runtime?.isPaused) {
          try {
            await interrupt(sessionId, 'cancel');
          } catch {
            // 忽略中断错误
          }
        }
      }

      useSessionStore.getState().setMode(sessionId, mode);
      if (sessionId && sessionId !== 'new') {
        updateSession(sessionId, { mode });
      }
      // 延迟重置标志
      setTimeout(() => {
        useChatStore.getState().setSwitchingMode(sessionId, false);
      }, 300);
    },
    [updateSession, interrupt]
  );

  // 发送用户回答
  const sendUserAnswer = useCallback(
    async (
      sessionId: string,
      requestId: string,
      answers: UserAnswer[],
      source?: string,
      status?: UserAnswerStatus,
    ) => {
      // 「执行」分支会在请求发出前先乐观地关掉 Plan 开关并登记补发标记，失败时要撤回。
      let planExecuteOptimistic = false;
      try {
        const pendingQuestion = useChatStore.getState().getRuntime(sessionId)?.pendingQuestion;
        const pendingMatches = pendingQuestion?.request_id === requestId;
        const effectiveSource = source ?? (pendingMatches ? pendingQuestion?.source : undefined);
        // 子 Agent 委托审批的严格关联标识，随应答回传后端路由
        const agentScopeId = pendingMatches ? pendingQuestion?.agent_scope_id : undefined;
        const agentScopePayload = agentScopeId ? { agent_scope_id: agentScopeId } : {};
        const approvalSchema =
          pendingMatches
            ? pendingQuestion?.approvalSchema
            : undefined;
        const evolutionMeta =
          pendingMatches
            ? pendingQuestion.evolutionMeta
            : undefined;
        const evolutionMetaPayload =
          evolutionMeta && typeof evolutionMeta === 'object'
            ? { evolution_meta: evolutionMeta }
            : {};
        const approvalSchemaPayload = approvalSchema ? { approval_schema: approvalSchema } : {};
        const sourcePayload = effectiveSource ? { source: effectiveSource } : {};
        const statusPayload = status ? { status } : {};
        const isPlanApproval =
          pendingMatches && pendingQuestion?.planApprovalKind === 'plan_approval';
        const structuredPlanPayload = isPlanApproval
          ? {
              plan_approval_kind: pendingQuestion.planApprovalKind,
              plan_content: pendingQuestion.planContent ?? '',
              plan_language: pendingQuestion.planLanguage ?? 'cn',
            }
          : {};
        // 「执行」分两步：这次 resume 只让后端跑完 exit_plan_mode 退出计划模式，
        // 本轮到此为止；真正的执行由紧接着补发的普通消息开启新一轮。
        const isPlanExecute =
          isPlanApproval && answers.some((a) => a.selected_options?.includes('plan_execute'));
        const approvalTransport =
          evolutionMeta && typeof evolutionMeta.approval_transport === 'string'
            ? evolutionMeta.approval_transport
            : undefined;
        // 如果是需要走 interrupt/interact 的确认，发送 chat.send
        if (
          effectiveSource === 'permission_interrupt' ||
          effectiveSource === 'confirm_interrupt' ||
          effectiveSource === 'ask_user_interrupt' ||
          effectiveSource === 'evolution_interrupt' ||
          (effectiveSource === 'skill_evolution_approval' && approvalTransport === 'interrupt')
        ) {
          // Plan 审批的 resume 必须带回 Plan wire mode，否则后端会把这次回答
          // 当成普通模式请求，进而把会话踢出 Plan。
          const resolvedResumeMode = resolveOutgoingMode(
            sessionId,
            resolveInterruptResumeMode(sessionId)
          );
          // 必须在请求发出**之前**登记：本次请求的 mode 已经定格在
          // resolvedResumeMode 里，不再看 Plan 开关；而后端很可能在 await 挂起期间
          // 就推完 processing_status=false，那一刻若 pendingPlanExecuteRef 里还没有
          // 这个 session，补发执行消息的逻辑会被跳过——用户点了「执行」，计划批准了
          // 却永远不会真正开始跑。
          if (isPlanExecute) {
            planExecuteOptimistic = true;
            usePlanStore.getState().setActive(sessionId, false);
            pendingPlanExecuteRef.current.add(sessionId);
          }
          // 与普通 sendMessage 一样挂上 client request id，便于流式事件对齐；
          // cron 审批续跑可能数十秒，必须保持 isProcessing，避免时间线先收成「已完成」。
          const resumeClientRid = makeClientRequestId('chat');
          activeRequestIdRef.current = resumeClientRid;
          useChatStore.getState().setProcessing(sessionId, true);
          useChatStore.getState().setThinking(sessionId, false);
          await request('chat.send', {
            session_id: sessionId,
            query: '',
            mode: resolvedResumeMode,
            ...getSessionWorkContext(sessionId),
            request_id: requestId,
            answers: answers,
            ...statusPayload,
            ...sourcePayload,
            ...structuredPlanPayload,
            ...approvalSchemaPayload,
            ...evolutionMetaPayload,
            ...agentScopePayload,
          }, { requestId: resumeClientRid });
          // chat.send 的 await 在 SSE 建连后就返回；cron 续跑结束后若正文没进
          // 内存，延迟用历史补齐（processing_status=false 路径也会再试一次）。
          if (sessionId.startsWith('cron_') && effectiveSource === 'permission_interrupt') {
            const refreshIfMissingAssistant = () => {
              const rt = useChatStore.getState().getRuntime(sessionId);
              if (!rt || rt.isProcessing || rt.pendingQuestion) return;
              const hasAssistant = (rt.messages ?? []).some(
                (m) => m.role === 'assistant' && String(m.content || '').trim(),
              );
              if (!hasAssistant) {
                useCronStore.getState().requestActiveHistoryRefresh(sessionId);
              }
            };
            window.setTimeout(refreshIfMissingAssistant, 4000);
            window.setTimeout(refreshIfMissingAssistant, 20000);
          }
        } else if (effectiveSource === 'activate_confirm') {
          const action = answers[0]?.selected_options[0] === '拒绝' ? 'reject' : 'accept';
          const interactionId = requestId || useHarnessStore.getState().getRuntime(sessionId)?.activateInteraction?.interactionId || '';
          if (!interactionId) {
            throw new Error('missing activate interaction id');
          }
          await request('chat.send', {
            session_id: sessionId,
            content: '',
            mode: 'auto_harness',
            ...getSessionWorkContext(sessionId),
            activate_response: {
              interaction_id: interactionId,
              action,
              feedback: '',
            },
          });
          useHarnessStore.getState().setActivateInteraction(sessionId, null);
        } else {
          // 否则发送 chat.user_answer（自进化确认 / 子 Agent 委托审批）
          await request('chat.user_answer', {
            session_id: sessionId,
            ...getSessionWorkContext(sessionId),
            request_id: requestId,
            answers,
            ...statusPayload,
            ...sourcePayload,
            ...approvalSchemaPayload,
            ...evolutionMetaPayload,
            ...agentScopePayload,
          });
        }
        if (sessionId.startsWith('cron_') && requestId) {
          dismissCronAskUser(sessionId, requestId);
        }
        useChatStore.getState().setPendingQuestion(sessionId, null);
        return true;
      } catch (error) {
        if (planExecuteOptimistic) {
          // 请求没送出去，后端仍停在计划模式：撤回乐观更新，否则会留下一个标记，
          // 在这个会话下一次结束处理时凭空补发一条执行消息。
          pendingPlanExecuteRef.current.delete(sessionId);
          usePlanStore.getState().setActive(sessionId, true);
        }
        const webError = error as WebError;
        setConnectionStats({ lastError: webError.message });
        onErrorRef.current?.(webError.message || t('network.submitAnswerFailed'));
        return false;
      }
    },
    [request, setConnectionStats, t]
  );

  const respondActivate = useCallback(
    async (sessionId: string, interactionId: string, action: 'accept' | 'reject', feedback?: string) => {
      try {
        await request('chat.send', {
          session_id: sessionId,
          content: '',
          mode: 'auto_harness',
          ...getSessionWorkContext(sessionId),
          activate_response: {
            interaction_id: interactionId,
            action,
            feedback: feedback || '',
          },
        });
        useHarnessStore.getState().setActivateInteraction(sessionId, null);
      } catch (error) {
        const webError = error as WebError;
        setConnectionStats({ lastError: webError.message });
      }
    },
    [request, setConnectionStats]
  );

  const revealPendingContextUsage = useCallback((sessionId: string) => {
    heldContextUsageSessionsRef.current.delete(sessionId);
    const pending = pendingContextUsageRef.current.get(sessionId);
    pendingContextUsageRef.current.delete(sessionId);
    if (pending) {
      setContextCompressionStats(sessionId, pending);
    }
  }, [setContextCompressionStats]);

  // 会话切换时不再重置上下文压缩信息，保持本地存储的状态
  // useEffect(() => {
  //   setContextCompressionStats(null);
  // }, [activeSessionId, setContextCompressionStats]);

  useEffect(() => {
    onConnectRef.current = onConnect;
    onDisconnectRef.current = onDisconnect;
    onErrorRef.current = onError;
    onConfigChangedRef.current = onConfigChanged;
  }, [onConfigChanged, onConnect, onDisconnect, onError]);

  // pause buffer + stream event filter 接入传输层（回合自 enterprise_kub）
  useEffect(() => {
    webClient.setStreamEventFilter((event) => {
      const rid = typeof event.request_id === 'string' ? event.request_id.trim() : '';
      if (!rid) return true;
      const name = event.event;
      if (!name.startsWith('chat.') && !name.startsWith('context.')) return true;
      return !suppressedChatRequestIdsRef.current.has(rid);
    });
    webClient.setPauseBufferHook({
      isActive: () => pauseHoldActiveRef.current,
      onBuffer: (event) => {
        pausedEventsRef.current.push(event);
      },
    });
    return () => {
      webClient.setStreamEventFilter(null);
      webClient.setPauseBufferHook(null);
    };
  }, []);

  const shouldDropDuplicatedEvent = useCallback(
    (eventName: string, payload: Record<string, unknown>, requestId?: string): boolean => {
      const now = Date.now();
      const dedupKey = makeEventDedupKey(eventName, payload, requestId);
      const recent = recentEventRef.current;
      const lastSeen = recent.get(dedupKey);
      recent.set(dedupKey, now);

      // 完整终稿可能较大，在下一次终稿到达时清除窗口外的记录。
      if (eventName === 'chat.final' || recent.size > 400) {
        for (const [key, ts] of recent) {
          if (now - ts > EVENT_DEDUP_WINDOW_MS) {
            recent.delete(key);
          }
        }
      }

      const dropped = lastSeen != null && now - lastSeen <= EVENT_DEDUP_WINDOW_MS;
      if (dropped && import.meta.env.DEV) {
        const nextCount = (eventDedupDroppedRef.current[eventName] || 0) + 1;
        eventDedupDroppedRef.current[eventName] = nextCount;
        if (nextCount === 1 || nextCount % 10 === 0) {
          console.debug('[ws][metrics] eventDedupDropped', {
            eventName,
            count: nextCount,
          });
        }
      }
      return dropped;
    },
    []
  );

  const clearThinkingForVisibleOutput = useCallback((sessionId: string) => {
    const currentMode = useSessionStore.getState().getRuntime(sessionId)?.mode;
    const isProcessingNow = useChatStore.getState().getRuntime(sessionId)?.isProcessing;
    if (currentMode === 'auto_harness' && isProcessingNow) {
      return;
    }
    useChatStore.getState().setThinking(sessionId, false);
  }, []);

  const shouldRecoverProcessingFromReasoning = useCallback((sessionId: string, payload: Record<string, unknown>): boolean => {
    const runtime = useChatStore.getState().getRuntime(sessionId);
    if (!runtime || runtime.isProcessing || runtime.isLoadingHistory) {
      return false;
    }
    // cron 首轮不走本地 chat.send：没有 activeRequestId / inflight。监听流里的
    // reasoning 必须能把 isProcessing 拉起来，否则时间线会按「已完成」折叠。
    if (sessionId.startsWith('cron_')) {
      return true;
    }
    if (runtime.currentStreamId) {
      return true;
    }
    if (webClient.getInflightCount() > 0) {
      return true;
    }
    const payloadRequestId = getPayloadRequestId(payload);
    return Boolean(
      payloadRequestId &&
      activeRequestIdRef.current &&
      payloadRequestId === activeRequestIdRef.current
    );
  }, []);

  const getTeamMemberOutputKey = useCallback(
    (payload: Record<string, unknown>, memberId: string): string => stableEventId(
      'member-output-key',
      getPayloadSessionId(payload),
      memberId,
      payload.rid,
      payload.request_id
    ),
    []
  );

  const getOrCreateTeamMemberOutputEventId = useCallback(
    (payload: Record<string, unknown>, memberId: string): string => {
      const key = getTeamMemberOutputKey(payload, memberId);
      const existing = teamMemberOutputEventRef.current.get(key);
      if (existing) {
        return existing;
      }
      const id = stableEventId(
        'member-output',
        getPayloadSessionId(payload),
        memberId,
        payload.rid,
        payload.request_id,
        Date.now()
      );
      teamMemberOutputEventRef.current.set(key, id);
      return id;
    },
    [getTeamMemberOutputKey]
  );

  const takeTeamMemberOutputEventId = useCallback(
    (payload: Record<string, unknown>, memberId: string): string | undefined => {
      const key = getTeamMemberOutputKey(payload, memberId);
      const id = teamMemberOutputEventRef.current.get(key);
      if (id) {
        teamMemberOutputEventRef.current.delete(key);
      }
      return id;
    },
    [getTeamMemberOutputKey]
  );

  const appendTeamMemberOutputDelta = useCallback(
    (sessionId: string, payload: Record<string, unknown>, memberId: string, content: string) => {
      if (!content) {
        return;
      }
      const id = getOrCreateTeamMemberOutputEventId(payload, memberId);
      const existingContent =
        useSessionStore.getState().getRuntime(sessionId)?.teamMemberExecutionEvents.find((event) => event.id === id)?.content || '';
      useSessionStore.getState().addTeamMemberExecutionEvent(sessionId, {
        id,
        member_id: memberId,
        kind: 'final',
        timestamp: eventTimestampMs(payload),
        title: t('team.process.execution.final'),
        content: `${existingContent}${content}`,
      });
    },
    [getOrCreateTeamMemberOutputEventId, t]
  );

  useEffect(() => {
    const applyTeamMemberShutdown = (memberId: string, sessionId?: string) => {
      const normalizedMemberId = memberId.trim();
      if (!normalizedMemberId) {
        return;
      }
      if (!sessionId) {
        return;
      }
      const sessionStore = useSessionStore.getState();
      const runtime = sessionStore.getRuntime(sessionId);
      const currentMembers = runtime?.teamMembers ?? [];
      const nextMembers = currentMembers.filter(
        (member) => member.member_id !== normalizedMemberId
      );
      if (nextMembers.length === currentMembers.length) {
        return;
      }
      clearPendingTeamMemberContextCompressionStart(sessionId, normalizedMemberId);
      clearTeamMemberContextCompressionStatus(sessionId, normalizedMemberId);
      sessionStore.setTeamMembers(sessionId, nextMembers);
      if (nextMembers.length === 0) {
        clearedTeamPanelSessionRef.current.add(sessionId);
        useTodoStore.getState().clearTodos(sessionId);
        const currentSessionStore = useSessionStore.getState();
        currentSessionStore.setTeamMembers(sessionId, []);
        currentSessionStore.setTeamTaskEvents(sessionId, []);
        currentSessionStore.setTeamHumanShareCommands(sessionId, []);
        currentSessionStore.setTeamTasks(sessionId, []);
        currentSessionStore.setTeamMemberExecutionEvents(sessionId, []);
        clearAllTeamMemberContextCompressionStatus(sessionId);
        currentSessionStore.setTeamHistoryMessages(sessionId, []);
      }
    };

    const isTeamPanelClearedForPayload = (payload: Record<string, unknown>) => {
      const sessionId = getPayloadSessionId(payload) || undefined;
      return Boolean(sessionId && clearedTeamPanelSessionRef.current.has(sessionId));
    };

    /**
     * goal.snapshot / goal.updated / execution.error(带 goal 字段) 的统一落状态入口。
     * goal 为 null 且 payload 没有顶层 session_id 时（文档 §4.4 第三种返回路径），
     * 只能退化用当前 activeSessionId 兜底——这是文档示例本身没给出 session_id 时的已知限制。
     */
    const applyGoalSnapshot = (payload: Record<string, unknown>) => {
      const goal = (payload.goal ?? null) as GoalRecord | null;
      const sessionId =
        getPayloadSessionId(payload) ||
        goal?.session_id ||
        useChatStore.getState().activeSessionId ||
        undefined;
      if (!sessionId) return;
      ensureSessionRuntimes(sessionId);
      applyIncomingGoal(sessionId, goal, goalCompletedHideTimerRef.current, lastGoalEventAtRef.current);
    };

    const unsubs = [
      webClient.on('connection.ack', ({ payload }) => {
        handleConnectionAck(payload);
      }),
      webClient.on('hello', ({ payload }) => {
        handleConnectionAck(payload);
      }),
      webClient.on('chat.delta', (event) => {
        if (pauseHoldActiveRef.current) return;
        const payload = event.payload;
          const sessionId = resolveEventSessionId(payload);
          if (!sessionId) return;

        // supplement 流认领：后端 supplement 后新 chat.send 的 request_id 含 interrupt id
        const eventRid = typeof event.request_id === 'string' ? event.request_id.trim() : '';
        if (eventRid) {
          tryAdoptSupplementStreamRequestId(eventRid);
          bindStreamRequestIdFromEvent(eventRid);
        }

        // 页面刷新后，如果收到活跃事件但 isProcessing=false，自动恢复执行状态
        if (!useChatStore.getState().getRuntime(sessionId)?.isProcessing && !useChatStore.getState().getRuntime(sessionId)?.isLoadingHistory) {
          useChatStore.getState().setProcessing(sessionId, true);
        }

        const currentMode = useSessionStore.getState().getRuntime(sessionId)?.mode;
        const rawContent = unescapeLiteralNewlines(
          typeof payload.content === 'string' ? payload.content : ''
        );
        // 流式内联工具协议剥离（有状态，跨 chunk 扣住未完整标记）；
        // chat.final 的 normalizeFinalContent 仍会整体兜底清洗。
        let stripper = deltaStripperRef.current?.get(sessionId);
        if (!stripper) {
          stripper = createStreamDeltaStripper();
          deltaStripperRef.current?.set(sessionId, stripper);
        }
        const content = stripper(rawContent);

        if (isHiddenTeamTeammateMessagePayload(currentMode ?? 'agent', payload)) {
          const memberId = getTeamPayloadMemberName(payload);
          if (memberId) {
            appendTeamMemberOutputDelta(sessionId, payload, memberId, content);
          }
          return;
        }
        if (content) {
          revealPendingContextUsage(sessionId);
        }
        if (currentMode === 'team' && content) {
          clearThinkingForVisibleOutput(sessionId);
          if (content.trim()) {
            useChatStore.getState().bumpThinkingAnchor(sessionId);
            useChatStore.getState().closeReasoning(sessionId, {
              atMs: eventTimestampMs(payload),
            });
          }
          const existingMsg = findActiveTeamLeaderMessage(sessionId);

          if (existingMsg) {
            const existingContent = existingMsg.content || '';
            const newContent = existingContent + content;
            const updatePayload: { content: string; isStreaming?: boolean } = { content: newContent };
            if (content.includes('MEDIA:')) {
              updatePayload.isStreaming = false;
            }
            useChatStore.getState().updateMessage(sessionId, existingMsg.id, updatePayload);
          } else {
            // 点击"停止"（team 模式走 pause）之后，本轮 LLM 生成往往不会被后端立即掐断，
            // 还会有若干个迟到的 chat.delta 补投过来。此时 currentStreamId/team-leader
            // 收尾逻辑已经跑过一轮（见 chat.interrupt_result 的 pause 分支），这些迟到内容
            // 找不到 existingMsg，会重新起一条新气泡；如果还标 isStreaming:true，光标会
            // 因为再也等不到后续 chat.final 收尾而永久闪烁（bug001）。paused 状态下新起的
            // 气泡直接落地为非 streaming，內容仍然展示，只是不再挂一个不会消失的光标。
            const isPaused = Boolean(useChatStore.getState().getRuntime(sessionId)?.isPaused);
            const msgId = `team-leader-${Date.now()}`;
            useChatStore.getState().addMessage(sessionId, {
              id: msgId,
              role: 'system',
              content: content,
              timestamp: new Date().toISOString(),
              isStreaming: !isPaused,
            });
          }
          return;
        }

        // §8 步骤2：Heartbeat 自动轮的 delta 只追加到相同 run_id 的 assistant 消息
        // （id=heartbeat-assistant-<run_id>），不走全局 currentStreamId，不复用上一条
        // 普通回答——否则会覆盖用户刚发的普通提问的回答。
        const hbAutomation = extractAutomation(payload);
        if (hbAutomation && content) {
          const assistantMsgId = heartbeatAssistantMessageId(hbAutomation.run_id);
          const chatStore = useChatStore.getState();
          const existing = chatStore.getRuntime(sessionId)?.messages.find((m) => m.id === assistantMsgId);
          if (existing) {
            chatStore.updateMessage(sessionId, assistantMsgId, { content: (existing.content || '') + content });
          } else {
            chatStore.addMessage(sessionId, {
              id: assistantMsgId,
              role: 'assistant',
              content,
              timestamp: new Date().toISOString(),
              isStreaming: true,
              automation: hbAutomation,
            });
          }
          return;
        }

        let currentStreamId = useChatStore.getState().getRuntime(sessionId)?.currentStreamId;
        clearThinkingForVisibleOutput(sessionId);
        if (content.trim()) {
          useChatStore.getState().bumpThinkingAnchor(sessionId);
          useChatStore.getState().closeReasoning(sessionId, {
            atMs: eventTimestampMs(payload),
          });
        }
        if (!currentStreamId && content) {
          const assistantMsgId = `assistant-${Date.now()}`;
          useChatStore.getState().addMessage(sessionId, {
            id: assistantMsgId,
            role: 'assistant',
            content: '',
            timestamp: new Date().toISOString(),
            isStreaming: true,
          });
          useChatStore.getState().startStreaming(sessionId, assistantMsgId);
          currentStreamId = assistantMsgId;
        }
        if (!currentStreamId || !content) return;
        const streamId = currentStreamId;
        streamDeltaBatcherRef.current?.enqueue(streamDeltaBatchKey(sessionId, streamId), content, batchedContent => {
          const chatStore = useChatStore.getState();
          if (chatStore.getRuntime(sessionId)?.currentStreamId !== streamId) {
            return;
          }
          chatStore.appendStreamContent(sessionId, batchedContent);
        });
      }),
      webClient.on('chat.reasoning', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;

        // §8 步骤2（评审回归补齐）：心跳轮的 reasoning 不进会话级 reasoningSegments、
        // 也不做 processing 恢复。思考块没有按 run_id 的独立 sink，追加进会话段会把心跳
        // 思考并进普通轮未闭合的思考块（与 delta 覆盖普通回答同一类错归属）；且终态收口
        // 按 run_id 去重后没有第二次收口机会，迟到 reasoning 把 processing 翻回 true 会
        // 把输入区转圈挂死。心跳轮的思考刷新后由历史回放（reasoningReplay）恢复。
        if (extractAutomation(payload)) return;

        // 只在明确属于当前活跃请求时恢复 processing，避免 evolution 后置 reasoning
        // 把已完成会话重新拉回处理中。
        if (shouldRecoverProcessingFromReasoning(sessionId, payload)) {
          useChatStore.getState().setProcessing(sessionId, true);
        }

        const reasoningContent =
          typeof payload.content === 'string' ? payload.content : '';
        useChatStore.getState().appendReasoning(sessionId, reasoningContent, {
          atMs: eventTimestampMs(payload),
        });
      }),
      webClient.on('chat.final', ({ payload, request_id }) => {
        if (shouldDropDuplicatedEvent('chat.final', payload, request_id)) return;

        // 流结束：丢弃该会话的有状态 delta 剥离器（扣住的未完整标记残尾
        // 由 final 的 normalizeFinalContent 整体兜底清洗）。
        const finalSessionId = resolveEventSessionId(payload);
        if (finalSessionId) {
          deltaStripperRef.current?.delete(finalSessionId);
        }

        const cronMeta = payload.cron as Record<string, unknown> | undefined;

        // 达上限通知不绑定具体会话（后端 _send_notification_cb 不带 session_id），
        // 必须在下方 session 守卫（if (!sessionId) return）之前拦截，否则会被该守卫
        // 挡掉、用户看不到任何提示。走顶部 toast，不进会话历史。
        if (typeof payload.source === 'string' && payload.source === 'proactive_notification') {
          const notifContent = normalizeFinalContent(payload);
          if (notifContent) {
            useHarnessStore.getState().setProactiveNotification(notifContent);
          }
          return;
        }

        // cron 广播处理：结果到达时刷新触发会话列表（在 sessionId 路由之前，确保无论如何都刷新）
        if (cronMeta && typeof cronMeta === 'object') {
          const cronJobId = typeof cronMeta.job_id === 'string' ? cronMeta.job_id.trim() : '';
          const cronStatus = typeof cronMeta.status === 'string' ? cronMeta.status.trim() : '';
          const isPlaceholder = typeof cronMeta.is_placeholder === 'boolean' ? cronMeta.is_placeholder : false;
          if (cronJobId && cronStatus !== 'running') {
            const cronJob = useCronStore.getState().jobs.find((j) => j.id === cronJobId);
            const cronProjectId = cronJob?.project_id || 'default';
            void useCronStore.getState().loadCronSessions(cronProjectId, cronJobId);
          }
          // 非占位（最终结果）广播到达时标记定时任务未读
          if (cronJobId && !isPlaceholder) {
            useCronStore.getState().markCronJobUnread(cronJobId);
            // 通知此刻已在服务端落库（与终态广播同一收尾流），去抖拉一次
            // 让铃铛角标与未读蓝点同步出现。
            scheduleNotificationRefresh();
          }
        }

        let sessionId = resolveEventSessionId(payload);
        // cron 广播 session_id 为空（后端对 web 通道置空），
        // 优先使用 cronMeta.exec_session_id 路由到定时任务专属会话。
        // 若后端未提供 exec_session_id，用 job_id 查 lastRunSessionId（"立即执行"时存入）。
        if (!sessionId && cronMeta) {
          const execSessionId =
            typeof cronMeta.exec_session_id === 'string'
              ? (cronMeta.exec_session_id as string).trim()
              : '';
          if (execSessionId) {
            sessionId = execSessionId;
            ensureSessionRuntimes(sessionId);
          } else {
            const cronJobIdFallback = typeof cronMeta.job_id === 'string' ? cronMeta.job_id.trim() : '';
            if (cronJobIdFallback) {
              const lastSid = useCronStore.getState().lastRunSessionId[cronJobIdFallback] ?? '';
              if (lastSid) {
                sessionId = lastSid;
                ensureSessionRuntimes(sessionId);
              }
            }
          }
        }
        if (!sessionId) return;
        flushPendingStreamDelta(sessionId);
        useChatStore.getState().closeReasoning(sessionId, {
          atMs: eventTimestampMs(payload),
          dropEmpty: true,
        });

        // cron B'：本帧 final 写完气泡后（含 chat.send 续跑路径），结束 live 保活窗口。
        // 有权限卡时 noteCronLiveContentFinal 内部会直接 return。
        if (sessionId.startsWith('cron_')) {
          queueMicrotask(() => {
            noteCronLiveContentFinal(sessionId);
          });
        }

        const memberAction = pickString(payload.member_action);
        const actionMemberName = pickString(payload.member_name);
        if (
          actionMemberName &&
          (memberAction === 'joined' || memberAction === 'left')
        ) {
          // 使用 upsert（若 spawned 事件尚未到达则创建占位，后续 spawned 事件会补全 teamName/sessionRef 等字段）
          useSessionStore.getState().upsertTeamHumanShareCommand(
            sessionId,
            {
              memberName: actionMemberName,
              displayName: pickString(payload.display_name),
              sessionId,
              teamName: '',
              sessionRef: '',
              joinCommand: '',
              exitCommand: '',
              status: memberAction === 'joined' ? 'joined' : 'left',
              sourceChannel: pickString(payload.source_channel),
              userId: pickString(payload.user_id),
              updatedAt: Date.now(),
            },
          );
          const content = normalizeFinalContent(payload);
          if (content) {
            useChatStore.getState().addMessage(sessionId, {
              id: `team-human-${memberAction}-${Date.now()}`,
              role: 'system',
              content,
              timestamp: normalizeEventTimestampIso(payload.timestamp),
            });
          }
          return;
        }

        const currentMode = useSessionStore.getState().getRuntime(sessionId)?.mode;
        const content = normalizeFinalContent(payload);
        finishContextCompressionTurn(sessionId);

        // team 模式下，过滤成员输出，只保留外层 leader 回复。
        if (isHiddenTeamTeammateMessagePayload(currentMode ?? 'agent', payload)) {
          const memberId = getTeamPayloadMemberName(payload);
          if (memberId) {
            const timestamp = eventTimestampMs(payload);
            const outputEventId = takeTeamMemberOutputEventId(payload, memberId);
            if (!content.trim()) {
              return;
            }
            useSessionStore.getState().addTeamMemberExecutionEvent(sessionId, {
              id: outputEventId || stableEventId('final', payload.session_id, memberId, payload.rid, timestamp, content.slice(0, 48)),
              member_id: memberId,
              kind: 'final',
              timestamp,
              title: t('team.process.execution.final'),
              content,
            });
          }
          return;
        }

        // §8 步骤3：Heartbeat 自动轮的 final 只完成相同 run_id 的 assistant 消息，
        // 不进全局 currentStreamId 收尾、不触发 Goal 续跑判断——Heartbeat 不复用普通轮的
        // 整段收尾逻辑。execution.error 已在独立处理器里按 run_id 生成可见错误并立即结束
        // processing（§10），不在此等待。session 级 processing/thinking 收口 + 排空队列
        // 现在统一走 closeHeartbeatSessionState（按 run_id 去重，避免多个终态事件重复收口
        // 造成并发发送），见该函数定义处注释。
        const hbFinalAutomation = extractAutomation(payload);
        if (hbFinalAutomation) {
          const assistantMsgId = heartbeatAssistantMessageId(hbFinalAutomation.run_id);
          const chatStore = useChatStore.getState();
          const existing = chatStore.getRuntime(sessionId)?.messages.find((m) => m.id === assistantMsgId);
          if (existing) {
            // 已有 delta 起的消息：用 final 的归一化内容覆盖（后端 final 是这一轮的完整正文），
            // 关闭 streaming。content 为空时保留已有 delta 内容，只关 streaming。
            const patch: Partial<Message> = { isStreaming: false };
            if (content.trim()) patch.content = content;
            chatStore.updateMessage(sessionId, assistantMsgId, patch);
          } else if (content.trim()) {
            // delta 全丢帧，仅有 final：补建一条已完成的消息
            chatStore.addMessage(sessionId, {
              id: assistantMsgId,
              role: 'assistant',
              content,
              timestamp: new Date().toISOString(),
              isStreaming: false,
              automation: hbFinalAutomation,
            });
          }
          // §2.2 兜底：chat.final 是这一轮的收尾标志之一，正常应该由紧随其后的
          // chat.processing_status(false) 关闭 session 级 isProcessing/isThinking；
          // 这里是它丢帧时的兜底，避免输入区转圈/停止按钮卡死。只关这个 session 的
          // 状态，不碰任何消息内容，不会影响另一条普通聊天或另一条 Heartbeat run。
          closeHeartbeatSessionState(sessionId, hbFinalAutomation.run_id);
          return;
        }

        const teamLeaderMessageToFinalize =
          currentMode === 'team' && content
            ? findActiveTeamLeaderMessage(sessionId)
            : undefined;
        // Defensive: chat.final is the definitive end-of-response marker.
        // The primary state change is driven by chat.processing_status
        // (is_processing=false), but if that frame is lost the UI would be stuck
        // showing the stop button.
        // In team mode the backend suppresses chat.final while the team is
        // still running and only sends chat.processing_status(is_complete=true)
        // on team.completed, so we must NOT reset isProcessing here.
        // 企业版错误后的 final 只是回复段收尾：保留错误文案，但仍要能清 processing，
        // 否则空响应等终态错误会一直卡在「处理中」（见 chat.error 收口）。
        // cron_*：历史回放与 live 重叠时也要能靠 final 收口，否则无护栏快速跑完会一直转圈。
        const loadingHistoryNow = Boolean(
          useChatStore.getState().getRuntime(sessionId)?.isLoadingHistory,
        );
        const allowFinalProcessingClear =
          !loadingHistoryNow || sessionId.startsWith('cron_');
        const keepEnterpriseHttpError = Boolean(
          isEnterprise() &&
            getWebTransport() === 'http' &&
            useChatStore.getState().getRuntime(sessionId)?.executionError,
        );
        if (allowFinalProcessingClear) {
          if (!keepEnterpriseHttpError) {
            useChatStore.getState().setExecutionError(sessionId, null);
          }
          if (currentMode !== 'team') {
            // 有 active Goal 时，普通问答轮和 Goal 后续执行走同一条流；这次 chat.final 可能只是
            // 普通问答轮的收尾，Goal 紧接着还要继续跑。此时不能把它当"整段彻底结束"处理——
            // 不能关 isProcessing、不能排空任务队列、不能清 thinking/subtasks，否则会误发下一条
            // 排队消息、或短暂闪一下"空闲"。气泡本身的收尾（下面 stopStreaming）不受影响，
            // 该收尾还是收尾。见 Goal持续目标Web前端对接4.md「普通问答与 Goal 续跑：前端气泡收尾」。
            const goalStillActive =
              useGoalStore.getState().runtimes[sessionId]?.goal?.status === 'active';
            if (!goalStillActive) {
              // cron live 仍开着时：final 常早于 chat.usage_summary。
              // 若直接 setProcessing(false) 会让 lifecycle 拆掉 live，token/费用行丢失。
              // 先进入 awaiting-final 保活，等 usage + processing=false 再拆。
              if (
                sessionId.startsWith('cron_') &&
                isCronSessionLiveWatchActive(sessionId) &&
                !useChatStore.getState().getRuntime(sessionId)?.pendingQuestion
              ) {
                markCronLiveAwaitingFinal(sessionId);
              }
              useChatStore.getState().setProcessing(sessionId, false);
              // 正常情况下排空由 chat.processing_status(false) 负责；这里是它丢帧时的兜底
              // 重置，同样可能是"目标这一轮真正结束"的那个信号，一并兜底排空一次排队消息
              // （见问题3：目标完成后队列消息没有紧接着发出去）。已经排空过则是空操作，不会重复发送。
              drainTaskQueueIfIdle(sessionId);
              useChatStore.getState().setThinking(sessionId, false);
              useChatStore.getState().clearSubtasks(sessionId);
              // cron 等审批不会推 final 收口；有正文的 final 说明本轮已结束，清掉残留权限条。
              if (sessionId.startsWith('cron_') && content) {
                clearStaleCronPermissionPrompt(sessionId);
              }
            }
          } else {
            useChatStore.getState().setThinking(sessionId, false);
            useChatStore.getState().clearSubtasks(sessionId);
          }
        }
        if (content) {
          revealPendingContextUsage(sessionId);
        }
        const finalAction = interpretChatFinalAction(payload);
        if (currentMode === 'team' && content) {
          clearThinkingForVisibleOutput(sessionId);
          const timestamp = payload.timestamp || Date.now();
          const iso = normalizeEventTimestampIso(payload.timestamp);
          const teamRuntime = useChatStore.getState().getRuntime(sessionId);
          const teamSplit = Boolean(teamRuntime?.assistantStreamSplit);
          const teamMessages = teamRuntime?.messages ?? [];

          if (teamSplit) {
            useChatStore.getState().clearStreamSplit(sessionId);
            if (shouldCollapseTurnFinal(teamMessages, content, 'team', finalAction)) {
              useChatStore.getState().collapseTurnFinal(sessionId, {
                kind: 'team',
                content,
                finalId: `team-leader-${Date.now()}`,
                timestampIso: iso,
              });
              return;
            }
            if (finalAction.type === 'append') {
              useChatStore.getState().addMessage(sessionId, {
                id: `team-leader-${Date.now()}`,
                role: 'system',
                content: `team.leader:${JSON.stringify({ content, timestamp: Date.parse(iso) || Date.now() })}`,
                timestamp: iso,
              });
              return;
            }
            if (teamLeaderMessageToFinalize) {
              useChatStore.getState().updateMessage(sessionId, teamLeaderMessageToFinalize.id, {
                content: `team.leader:${JSON.stringify({ content, timestamp: Date.parse(iso) || Date.now() })}`,
                isStreaming: false,
                timestamp: iso,
              });
              return;
            }
            useChatStore.getState().addMessage(sessionId, {
              id: `team-leader-${Date.now()}`,
              role: 'system',
              content: `team.leader:${JSON.stringify({ content, timestamp: Date.parse(iso) || Date.now() })}`,
              timestamp: iso,
            });
            return;
          }

          if (teamLeaderMessageToFinalize) {
            useChatStore.getState().updateMessage(sessionId, teamLeaderMessageToFinalize.id, {
              content: `team.leader:${JSON.stringify({ content, timestamp })}`,
              isStreaming: false,
              timestamp: iso,
            });
            return;
          }

          useChatStore.getState().addMessage(sessionId, {
            id: `team-leader-${Date.now()}`,
            role: 'system',
            content: `team.leader:${JSON.stringify({ content, timestamp })}`,
            timestamp: new Date().toISOString(),
          });
          return;
        }

        const runtime = useChatStore.getState().getRuntime(sessionId);
        const currentStreamId = runtime?.currentStreamId;
        const messages = runtime?.messages ?? [];
        const assistantStreamSplit = Boolean(runtime?.assistantStreamSplit);
        useChatStore.getState().clearStreamSplit(sessionId);

        const source = typeof payload.source === 'string' ? payload.source : '';
        const isProactiveRecommendation = source === 'proactive_recommendation';
        const proactiveType = typeof payload.proactive_type === 'string' ? payload.proactive_type : '';

        const streamId = currentStreamId;
        const preferredSegmentId =
          finalAction.type === 'patch_segment' ? finalAction.segmentId : undefined;
        // 收尾时刻单独记：勿覆盖 message.timestamp（排序/goal 卡），但任务用时必须吃到 final。
        const completedAtIso = normalizeEventTimestampIso(payload.timestamp);

        if (assistantStreamSplit && content) {
          const cronMetaEarly = payload.cron as Record<string, unknown> | undefined;
          const cronRunIdEarly =
            typeof cronMetaEarly?.run_id === 'string' ? cronMetaEarly.run_id.trim() : '';
          if (!cronRunIdEarly && !cronMetaEarly && !isProactiveRecommendation) {
            if (streamId) {
              useChatStore.getState().stopStreaming(sessionId);
            }
            if (shouldCollapseTurnFinal(messages, content, 'agent', finalAction)) {
              const finalId = `msg-final-${Date.now()}`;
              useChatStore.getState().collapseTurnFinal(sessionId, {
                kind: 'agent',
                content,
                finalId,
                timestampIso: completedAtIso,
              });
              if (!content.includes('MEDIA:')) {
                handleTtsPlayback(sessionId, finalId, content);
              }
              return;
            }
            if (finalAction.type !== 'append') {
              const rewriteId = findAssistantSegmentIdForFinal(
                messages,
                content,
                preferredSegmentId || streamId
              );
              if (rewriteId) {
                useChatStore.getState().updateMessage(sessionId, rewriteId, {
                  content,
                  isStreaming: false,
                  completedAt: completedAtIso,
                });
                if (!content.includes('MEDIA:')) {
                  handleTtsPlayback(sessionId, rewriteId, content);
                }
                return;
              }
            }
          }
        }

        // 未分段：合并进当前流。勿用 payload.timestamp 覆盖消息时间（会与 goal 完成卡抢序）；
        // 另写 completedAt，供「任务用时」与历史 final 落盘时间对齐。
        if (streamId && !assistantStreamSplit) {
          useChatStore.getState().updateMessage(sessionId, streamId, {
            ...(content ? { content } : {}),
            isStreaming: false,
            completedAt: completedAtIso,
            ...(isProactiveRecommendation ? { isProactiveRecommendation, ...(proactiveType ? { proactiveType: proactiveType as 'skill_recommend' | 'task_reminder' | 'need_exploration' } : {}) } : {}),
          });
          useChatStore.getState().stopStreaming(sessionId);
          if (content && !content.includes('MEDIA:')) {
            handleTtsPlayback(sessionId, streamId, content);
          }
          return;
        }
        if (streamId && assistantStreamSplit && content) {
          const streamedMsg = messages.find((m) => m.id === streamId);
          const streamedContent = typeof streamedMsg?.content === 'string' ? streamedMsg.content : '';
          const nextContent = resolveStreamFinalContent(streamedContent, content, true);
          if (nextContent !== undefined) {
            useChatStore.getState().updateMessage(sessionId, streamId, {
              content: nextContent,
              isStreaming: false,
              completedAt: completedAtIso,
              ...(isProactiveRecommendation ? { isProactiveRecommendation, ...(proactiveType ? { proactiveType: proactiveType as 'skill_recommend' | 'task_reminder' | 'need_exploration' } : {}) } : {}),
            });
            useChatStore.getState().stopStreaming(sessionId);
            if (!nextContent.includes('MEDIA:')) {
              handleTtsPlayback(sessionId, streamId, nextContent);
            }
            return;
          }
          useChatStore.getState().updateMessage(sessionId, streamId, {
            isStreaming: false,
            completedAt: completedAtIso,
          });
          useChatStore.getState().stopStreaming(sessionId);
        }
        if (content) {
          const cronMeta = payload.cron as Record<string, unknown> | undefined;
          const cronRunId =
            typeof cronMeta?.run_id === 'string' ? cronMeta.run_id.trim() : '';
          const isCronPlaceholderContent =
            cronMeta?.is_placeholder === true ||
            /正在执行中，结果稍后补发/.test(content) ||
            /^\[cron\].*正在执行中/.test(content);

          if (!isCronPlaceholderContent) {
            let placeholderId: string | null = null;
            if (cronRunId) {
              const byRun = messages.find((m) => m.id === `cron-placeholder-${cronRunId}`);
              if (byRun) placeholderId = byRun.id;
            }
            if (!placeholderId) {
              for (let i = messages.length - 1; i >= 0; i -= 1) {
                const msg = messages[i];
                if (msg.role !== 'assistant' || typeof msg.content !== 'string') continue;
                if (
                  /正在执行中，结果稍后补发/.test(msg.content) ||
                  /^\[cron\].*正在执行中/.test(msg.content)
                ) {
                  placeholderId = msg.id;
                  break;
                }
              }
            }
            if (placeholderId) {
              useChatStore.getState().updateMessage(sessionId, placeholderId, {
                content,
                isStreaming: false,
                completedAt: completedAtIso,
              });
              if (!content.includes('MEDIA:')) {
                handleTtsPlayback(sessionId, placeholderId, content);
              }
              return;
            }
            // cron 终稿：仅在本轮仍在执行时覆盖最后一条助手气泡。
            // 空闲刷新若重放旧 live final，会把最新 follow-up 盖成第一轮正文。
            const cronRuntime = useChatStore.getState().getRuntime(sessionId);
            const cronTurnActive = Boolean(
              streamId || cronRuntime?.isProcessing || cronRuntime?.pendingQuestion,
            );
            if (cronRunId && sessionId.startsWith('cron_') && cronTurnActive) {
              let turnStart = 0;
              for (let i = messages.length - 1; i >= 0; i -= 1) {
                if (messages[i].role === 'user') {
                  turnStart = i + 1;
                  break;
                }
              }
              let rewriteId: string | null = streamId ?? null;
              if (!rewriteId) {
                for (let i = messages.length - 1; i >= turnStart; i -= 1) {
                  const msg = messages[i];
                  if (msg.role === 'assistant' && typeof msg.content === 'string') {
                    rewriteId = msg.id;
                    break;
                  }
                }
              }
              if (rewriteId) {
                useChatStore.getState().updateMessage(sessionId, rewriteId, {
                  content,
                  isStreaming: false,
                  completedAt: completedAtIso,
                });
                useChatStore.getState().stopStreaming(sessionId);
                if (!content.includes('MEDIA:')) {
                  handleTtsPlayback(sessionId, rewriteId, content);
                }
                return;
              }
            }
          }

          const messageId =
            isCronPlaceholderContent && cronRunId
              ? `cron-placeholder-${cronRunId}`
              : cronRunId && !isCronPlaceholderContent
                ? `cron-final-${cronRunId}`
                : `msg-${Date.now()}`;

          const existing = messages.find((m) => m.id === messageId);
          if (existing) {
            if (existing.content === content) {
              useChatStore.getState().updateMessage(sessionId, messageId, {
                isStreaming: false,
                completedAt: completedAtIso,
              });
              return;
            }
            useChatStore.getState().updateMessage(sessionId, messageId, {
              content,
              isStreaming: false,
              completedAt: completedAtIso,
            });
            if (!content.includes('MEDIA:')) {
              handleTtsPlayback(sessionId, messageId, content);
            }
            return;
          }

          if (assistantStreamSplit && !cronRunId && !cronMeta) {
            if (streamId) {
              useChatStore.getState().stopStreaming(sessionId);
            }
            let turnStart = 0;
            for (let i = messages.length - 1; i >= 0; i -= 1) {
              if (messages[i].role === 'user') {
                turnStart = i + 1;
                break;
              }
            }
            const shownConcat = messages
              .slice(turnStart)
              .filter((m) => m.role === 'assistant' && typeof m.content === 'string')
              .map((m) => m.content as string)
              .join('');

            let remainder: string;
            if (shownConcat && content.startsWith(shownConcat)) {
              remainder = content.slice(shownConcat.length);
            } else if (shownConcat && collapseWs(content) === collapseWs(shownConcat)) {
              remainder = '';
            } else if (shownConcat && collapseWs(shownConcat).includes(collapseWs(content))) {
              remainder = '';
            } else {
              remainder = content;
            }

            if (!remainder.trim()) {
              const rewriteId = findAssistantSegmentIdForFinal(
                messages,
                content,
                preferredSegmentId || streamId
              );
              if (rewriteId) {
                useChatStore.getState().updateMessage(sessionId, rewriteId, {
                  content,
                  isStreaming: false,
                  completedAt: completedAtIso,
                });
                if (!content.includes('MEDIA:')) {
                  handleTtsPlayback(sessionId, rewriteId, content);
                }
              }
              return;
            }
            const finalMsgId = `msg-final-${Date.now()}`;
            useChatStore.getState().addMessage(sessionId, {
              id: finalMsgId,
              role: 'assistant',
              content: remainder,
              timestamp: completedAtIso,
              completedAt: completedAtIso,
              isProactiveRecommendation,
              ...(proactiveType ? { proactiveType: proactiveType as 'skill_recommend' | 'task_reminder' | 'need_exploration' } : {}),
            });
            if (!remainder.includes('MEDIA:')) {
              handleTtsPlayback(sessionId, finalMsgId, remainder);
            }
            return;
          }

          const rewriteId = findAssistantSegmentIdForFinal(
            messages,
            content,
            preferredSegmentId || streamId
          );
          if (rewriteId) {
            useChatStore.getState().updateMessage(sessionId, rewriteId, {
              content,
              isStreaming: false,
              completedAt: completedAtIso,
            });
            if (!content.includes('MEDIA:')) {
              handleTtsPlayback(sessionId, rewriteId, content);
            }
            return;
          }
          const last = messages[messages.length - 1];
          if (last?.role === 'assistant' && last.content === content) {
            useChatStore.getState().updateMessage(sessionId, last.id, {
              isStreaming: false,
              completedAt: completedAtIso,
            });
            return;
          }
          useChatStore.getState().addMessage(sessionId, {
            id: messageId,
            role: 'assistant',
            content,
            timestamp: completedAtIso,
            completedAt: completedAtIso,
            isProactiveRecommendation,
            ...(proactiveType ? { proactiveType: proactiveType as 'skill_recommend' | 'task_reminder' | 'need_exploration' } : {}),
          });
          if (!content.includes('MEDIA:')) {
            handleTtsPlayback(sessionId, messageId, content);
          }
        }
      }),
      webClient.on('chat.media', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        const mediaPayload = payload as {
          content?: string;
          media_items?: MediaItem[];
        };
        const runtime = useChatStore.getState().getRuntime(sessionId);
        const currentStreamId = runtime?.currentStreamId;
        const messages = runtime?.messages ?? [];
        const targetId =
          currentStreamId ??
          [...messages].reverse().find((msg) => msg.role === 'assistant')?.id;
        if (!targetId) {
          return;
        }
        const applyMediaUpdate = () => {
          const updates: { content?: string; mediaItems?: MediaItem[] } = {};
          if (mediaPayload.content !== undefined) {
            updates.content = mediaPayload.content;
          }
          if (mediaPayload.media_items?.length) {
            updates.mediaItems = mediaPayload.media_items;
          }
          if (Object.keys(updates).length > 0) {
            useChatStore.getState().updateMessage(sessionId, targetId, updates);
          }
          if (mediaPayload.content) {
            handleTtsPlayback(sessionId, targetId, mediaPayload.content);
          }
        };
        if (currentStreamId && streamDeltaBatcherRef.current) {
          streamDeltaBatcherRef.current.flushBefore(
            streamDeltaBatchKey(sessionId, currentStreamId),
            applyMediaUpdate
          );
        } else {
          applyMediaUpdate();
        }
      }),
      webClient.on('chat.file', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        const files = (payload.files ?? []) as FileDownloadItem[];
        if (!files.length) return;
        const currentMode = useSessionStore.getState().getRuntime(sessionId)?.mode;
        if (isHiddenTeamTeammateMessagePayload(currentMode ?? 'agent', payload)) {
          const memberId = getTeamPayloadMemberName(payload);
          if (memberId) {
            const timestamp = eventTimestampMs(payload);
            const mappedFiles = files.map((file) => ({
              name: file.name,
              size: file.size,
              mime_type: file.mime_type,
              download_url: file.download_url,
              path: file.path,
            }));
            const runtime = useSessionStore.getState().getRuntime(sessionId);
            // 仅当存在相同文件身份时合并（刷新 download token）；不同文件仍新建 execution
            const existingFileEvent = findOverlappingFileExecutionEvent(
              runtime?.teamMemberExecutionEvents,
              mappedFiles,
              (event) => event.member_id === memberId && event.kind === 'file'
            );
            if (existingFileEvent) {
              const mergedFiles = mergeFileDownloadItems(existingFileEvent.files, mappedFiles);
              useSessionStore.getState().addTeamMemberExecutionEvent(sessionId, {
                ...existingFileEvent,
                timestamp,
                content: mergedFiles.map((file) => file.name).join('\n'),
                files: mergedFiles,
              });
              return;
            }
            useSessionStore.getState().addTeamMemberExecutionEvent(sessionId, {
              id: stableEventId('file', payload.session_id, memberId, timestamp, files.map((file) => file.name).join(',')),
              member_id: memberId,
              kind: 'file',
              timestamp,
              title: t('team.process.execution.sentFile'),
              content: files.map((file) => file.name).join('\n'),
              files: mappedFiles,
            });
          }
          return;
        }
        if (currentMode === 'team') {
          const target = findActiveTeamLeaderMessage(sessionId);
          if (target) {
            useChatStore.getState().updateMessage(sessionId, target.id, {
              fileItems: mergeFileDownloadItems(target.fileItems, files),
            });
          } else {
            useChatStore.getState().addMessage(sessionId, {
              id: `team-leader-${Date.now()}`,
              role: 'system',
              content: '',
              timestamp: new Date().toISOString(),
              isStreaming: true,
              fileItems: files,
            });
          }
          return;
        }
        useChatStore.getState().addFileItems(sessionId, files, {
          timestampIso: normalizeEventTimestampIso(payload.timestamp),
        });
      }),
      webClient.on('chat.tool_call', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        if (pauseHoldActiveRef.current) return;
        if (shouldDropDuplicatedEvent('chat.tool_call', payload)) return;
        // §8 步骤2（评审回归补齐）：心跳轮的 tool_call 不进会话级 toolExecutions 时间线、
        // 不做 processing 恢复、不收尾 currentStreamId/team-leader 气泡——否则会掐断用户
        // 正在流式的气泡；且终态收口按 run_id 去重后没有第二次收口机会，迟到工具事件把
        // processing 翻回 true 会把输入区转圈挂死。心跳轮的工具活动刷新后由历史回放
        // （toolReplay）按时间戳重建，live 阶段对主会话视图零侵入。
        if (extractAutomation(payload)) return;
        // 页面刷新后，如果收到活跃事件但 isProcessing=false，自动恢复执行状态
        if (!useChatStore.getState().getRuntime(sessionId)?.isProcessing && !useChatStore.getState().getRuntime(sessionId)?.isLoadingHistory) {
          useChatStore.getState().setProcessing(sessionId, true);
        }
        const currentMode = useSessionStore.getState().getRuntime(sessionId)?.mode;
        clearThinkingForVisibleOutput(sessionId);
        useChatStore.getState().closeReasoning(sessionId, {
          atMs: eventTimestampMs(payload),
        });
        const toolCall = normalizeToolCallPayload(payload);
        const shutdownMemberId = getShutdownMemberFromToolCall(toolCall);
        if (shutdownMemberId) {
          shutdownMemberToolCallRef.current.set(toolCall.id, shutdownMemberId);
        }
        if (isHiddenTeamTeammateMessagePayload(currentMode ?? 'agent', payload)) {
          if (currentMode === 'team' && !isTeamPanelClearedForPayload(payload)) {
            applyTeamTaskToolCall(sessionId, toolCall);
          }
          const memberId = getTeamPayloadMemberName(payload) || toolCall.memberName;
          if (memberId) {
            teamToolCallMemberRef.current.set(toolCall.id, memberId);
            const timestamp = eventTimestampMs(payload);
            useSessionStore.getState().addTeamMemberExecutionEvent(sessionId, {
              id: stableEventId('tool-call', payload.session_id, memberId, toolCall.id, timestamp),
              member_id: memberId,
              kind: 'tool_call',
              timestamp,
              title: t('team.process.execution.toolCallTitle', { tool: toolCall.name }),
              content: toolCall.description || toolCall.formatted_args || stringifyCompact(toolCall.arguments),
              tool_name: toolCall.name,
              tool_call_id: toolCall.id,
            });
          }
          return;
        }
        const runtime = useChatStore.getState().getRuntime(sessionId);
        const currentStreamId = runtime?.currentStreamId;
        const toolRequestId = getPayloadRequestId(payload) || activeRequestIdRef.current;
        // 工具时间戳一律用事件自身时间，与 history 回放（item.at）对齐；勿绑气泡 timestamp。
        const toolStartedAt = normalizeEventTimestampIso(payload.timestamp);
        useChatStore.getState().addToolCall(sessionId, toolCall, {
          startedAt: toolStartedAt,
          requestId: toolRequestId,
        });
        // 工具调用会打断当前这段助手文字：收尾当前流式气泡，令后续文字另起新气泡，
        // 从而实现 codex 风格的「文字 → 工具 → 文字 → 工具」分段交错。
        // agent 模式走 currentStreamId；团队模式的 team-leader 气泡有独立生命周期，
        // 需单独收尾，否则本轮 leader 文字会全部堆进同一条气泡，与刷新后的历史（按段拆分）不一致。
        if (currentMode === 'team') {
          useChatStore.getState().finalizeTeamLeaderSegment(sessionId);
        } else if (currentStreamId) {
          useChatStore.getState().finalizeStreamSegment(sessionId);
        }
        if (currentMode === 'team' && !isTeamPanelClearedForPayload(payload)) {
          applyTeamTaskToolCall(sessionId, toolCall);
        }
      }),
      webClient.on('chat.tool_update', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        const update = normalizeToolUpdatePayload(payload);
        if (!update.toolCallId || !update.beamSearch) return;
        useChatStore.getState().updateToolProgress(sessionId, update.toolCallId, {
          toolName: update.toolName,
          beamSearch: update.beamSearch,
        });
      }),
      webClient.on('chat.tool_result', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        if (pauseHoldActiveRef.current) return;
        if (shouldDropDuplicatedEvent('chat.tool_result', payload)) return;
        const currentMode = useSessionStore.getState().getRuntime(sessionId)?.mode;
        const toolResult = normalizeToolResultPayload(payload);
        const activeSessionId = getPayloadSessionId(payload) || undefined;
        // Only trust the result text — "Member shutdown: member_name=X"
        // means success.  Error messages (e.g. "still holds active task")
        // do NOT match the regex, so a failed shutdown will NOT remove the
        // member from the frontend panel.
        const shutdownMemberId = getShutdownMemberFromToolResult(toolResult);
        // §2.4：聊天中用 Heartbeat 管理 Tool 改动任务后，若面板已打开需要立即刷新，不能要求
        // 用户手动刷新页面。只对写操作、且 Tool 执行成功时触发；只读 Tool（list/get/preview）
        // 和失败结果不触发。必须放在下面 Team 隐藏成员分支的 return 之前，保证单 Agent 和
        // Team 场景都能命中（Team 模式下隐藏队友的 Tool result 会在下面提前 return）。
        if (toolResult.success && HEARTBEAT_MUTATION_TOOL_NAMES.has(toolResult.toolName)) {
          window.dispatchEvent(new CustomEvent('heartbeat-list-refresh', { detail: { sessionId } }));
        }
        // §8 步骤2（评审回归补齐）：心跳轮的 tool_result 不进会话级 toolExecutions 时间线
        // （理由同 tool_call 分支）。但上面的面板刷新必须保留——心跳轮用管理类 Tool 改动的
        // 正是 Heartbeat 任务本身，改完后面板同样要立即刷新。
        if (extractAutomation(payload)) return;
        if (isHiddenTeamTeammateMessagePayload(currentMode ?? 'agent', payload)) {
          const memberId =
            getTeamPayloadMemberName(payload) ||
            (toolResult.toolCallId ? teamToolCallMemberRef.current.get(toolResult.toolCallId) : undefined);
          if (memberId) {
            const timestamp = eventTimestampMs(payload);
            useSessionStore.getState().addTeamMemberExecutionEvent(sessionId, {
              id: stableEventId('tool-result', payload.session_id, memberId, toolResult.toolCallId, timestamp),
              member_id: memberId,
              kind: 'tool_result',
              timestamp,
              title: t('team.process.execution.toolResultTitle', { tool: toolResult.toolName }),
              content: toolResult.summary || stringifyCompact(toolResult.result),
              tool_name: toolResult.toolName,
              tool_call_id: toolResult.toolCallId,
            });
          }
          if (shutdownMemberId) {
            if (toolResult.toolCallId) {
              shutdownMemberToolCallRef.current.delete(toolResult.toolCallId);
            }
            applyTeamMemberShutdown(
              shutdownMemberId,
              activeSessionId
            );
          }
          return;
        }
        if (shutdownMemberId) {
          if (toolResult.toolCallId) {
            shutdownMemberToolCallRef.current.delete(toolResult.toolCallId);
          }
          applyTeamMemberShutdown(
            shutdownMemberId,
            activeSessionId
          );
        }
        useChatStore.getState().addToolResult(
          sessionId,
          {
            toolName: toolResult.toolName,
            result: toolResult.result,
            success: toolResult.success,
            toolCallId: toolResult.toolCallId,
            summary: toolResult.summary,
            skillTree: toolResult.skillTree,
            beamSearch: toolResult.beamSearch,
            ...(toolResult.mcpApp ? { mcpApp: toolResult.mcpApp } : {}),
            ...(toolResult.timedOut ? { timedOut: true } : {}),
          },
          {
            updatedAt: normalizeEventTimestampIso(payload.timestamp),
          }
        );
      }),
      webClient.on('task.update', ({ payload }) => {
        const todos = flashTaskTodos(payload);
        if (!todos) return;
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId || isTeamPanelClearedForPayload(payload)) return;
        // A full snapshot can legitimately recur after a clear, even inside the event dedup window.
        useTodoStore.getState().setTodos(sessionId, todos);
      }),
      webClient.on('todo.updated', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        if (shouldDropDuplicatedEvent('todo.updated', payload)) return;
        if (isTeamPanelClearedForPayload(payload)) {
          return;
        }
        const todos = Array.isArray(payload.todos) ? payload.todos : [];
        useTodoStore.getState().setTodos(sessionId, todos as Parameters<ReturnType<typeof useTodoStore.getState>['setTodos']>[1]);
      }),
      webClient.on('goal.snapshot', ({ payload }) => {
        if (shouldDropDuplicatedEvent('goal.snapshot', payload)) return;
        applyGoalSnapshot(payload);
      }),
      webClient.on('goal.updated', ({ payload }) => {
        if (shouldDropDuplicatedEvent('goal.updated', payload)) return;
        applyGoalSnapshot(payload);
      }),
      webClient.on('runtime.accepted', () => {
        // Goal 的 loading 结束统一以 goal.snapshot 为准（文档 §4 中 set/resume 均先于
        // runtime.accepted 下发 goal.snapshot）；这里仅作为通用 ACK 占位，不做任何状态变更，
        // 不当作错误、不重试、不新增消息（文档 §6.1）。
      }),
      webClient.on('execution.error', ({ payload }) => {
        const goal = payload.goal;
        if (goal !== undefined) {
          applyGoalSnapshot(payload);
        }
        // §10：Heartbeat 运行遇到 execution.error 时，后端把本轮结算为 last_run_status=failed，
        // 前端应立即结束该 run 的 processing 展示并生成可见错误消息，不要等可能为空的 chat.final。
        // §8 步骤4：错误消息按 run_id 去重（id=heartbeat-error-<run_id>），同一 run 不重复生成。
        const hbErrorAutomation = extractAutomation(payload);
        if (hbErrorAutomation) {
          const sessionId = resolveEventSessionId(payload);
          if (!sessionId) return;
          const chatStore = useChatStore.getState();
          const errorMsg =
            typeof payload.error === 'string' && payload.error.trim()
              ? payload.error
              : t('network.unknownError');
          const errorId = heartbeatErrorMessageId(hbErrorAutomation.run_id);
          // 同一 run 已有错误消息则不重复添加（去重）
          const existingError = chatStore.getRuntime(sessionId)?.messages.find((m) => m.id === errorId);
          if (!existingError) {
            chatStore.addMessage(sessionId, {
              id: errorId,
              role: 'system',
              content: t('network.errorPrefix', { message: errorMsg }),
              timestamp: new Date().toISOString(),
              automation: hbErrorAutomation,
            });
          }
          // 关掉该 run 的 assistant 消息 streaming（若有），避免光标永久闪烁
          const assistantMsgId = heartbeatAssistantMessageId(hbErrorAutomation.run_id);
          chatStore.updateMessage(sessionId, assistantMsgId, { isStreaming: false });
          // §2.2/§10 兜底：execution.error 已经确定这一 run 失败，不等可能不会再来的
          // chat.final/chat.processing_status(false)，立即关闭 session 级 processing 展示
          // （统一走 closeHeartbeatSessionState，按 run_id 去重）。
          closeHeartbeatSessionState(sessionId, hbErrorAutomation.run_id);
        }
      }),
      webClient.on('context.usage', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        const currentMode = useSessionStore.getState().getRuntime(sessionId)?.mode;
        if (isHiddenTeamTeammateMessagePayload(currentMode ?? 'agent', payload)) return;
        const rate =
          typeof payload.rate === 'number' ? payload.rate : 0;
        const contextMax =
          typeof payload.context_max === 'number' && Number.isFinite(payload.context_max)
            ? payload.context_max
            : null;
        const tokensUsed =
          typeof payload.tokens_used === 'number' && Number.isFinite(payload.tokens_used)
            ? payload.tokens_used
            : null;
        const stats = { rate, beforeCompressed: contextMax, afterCompressed: tokensUsed };
        if (heldContextUsageSessionsRef.current.has(sessionId)) {
          pendingContextUsageRef.current.set(sessionId, stats);
          setContextCompressionStats(sessionId, {
            rate: 0,
            beforeCompressed: 0,
            afterCompressed: 0,
          });
        } else {
          setContextCompressionStats(sessionId, stats);
        }
        console.debug('[ws] context.usage', {
          session_id: payload.session_id,
          rate,
          context_max: contextMax,
          tokens_used: tokensUsed,
        });
      }),
      webClient.on<ContextCompressionStatePayload>(
        'context.compression_state',
        ({ payload }) => {
          const sessionId = resolveEventSessionId(payload);
          if (!sessionId) return;
          const memberId = findExistingTeamMemberId(sessionId, payload.member_name);
          if (memberId) {
            handleTeamMemberContextCompressionState(sessionId, payload, memberId);
            return;
          }
          handleContextCompressionState(sessionId, payload);
        }
      ),
      webClient.on('session.updated', ({ payload }) => {
        const sessionId =
          typeof payload.session_id === 'string' ? payload.session_id : '';
        if (!sessionId) return;
        updateSession(sessionId, payload as Partial<Session>);
        useWorkspaceStore.getState().patchSession(sessionId, payload as Partial<Session>);
        if (typeof payload.mode === 'string') {
          useSessionStore.getState().setMode(sessionId, normalizeAgentMode(payload.mode));
        }
      }),
      // 用户点"执行"后，后端在 exit_plan_mode 内部已恢复普通模式。这里同步关掉
      // 本地 Plan 开关，否则下一条消息仍会带 .plan 而重新进入 Plan。
      webClient.on('plan.mode_exited', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        usePlanStore.getState().setActive(sessionId, false);
      }),
      webClient.on('chat.processing_status', (event) => {
        const payload = event.payload;
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        // HTTP 错误流 EOF 的本地兜底只收尾所属请求，不能终止后续新任务。
        const errorEof = isEnterprise() && payload.source === 'http_error_eof';
        if (
          errorEof &&
          (!shouldHandleCurrentRequestEvent(event) || !useChatStore.getState().getRuntime(sessionId)?.isProcessing)
        ) {
          return;
        }
        // supplement 流认领：后端 supplement 后新 chat.send 的 request_id 含 interrupt id
        const eventRid = typeof event.request_id === 'string' ? event.request_id.trim() : '';
        if (eventRid) {
          tryAdoptSupplementStreamRequestId(eventRid);
        }
        if (shouldDropDuplicatedEvent('chat.processing_status', payload)) return;
        // 切换模式时忽略处理状态更新
        if (useChatStore.getState().getRuntime(sessionId)?.switchingMode) return;
        const isProcessingNow = Boolean(payload.is_processing);
        // 拉历史时忽略 processing=true，避免旧帧把时间线拉回转圈。
        // 但必须放行 false：cron 立即执行（尤其无护栏、工具自动通过）常在几秒内结束，
        // false 很容易撞上 isLoadingHistory；丢掉后窗口会永远「处理中」。
        if (
          isProcessingNow &&
          useChatStore.getState().getRuntime(sessionId)?.isLoadingHistory
        ) {
          return;
        }

        // §8 步骤1：Heartbeat 自动触发开始时（processing_status=true 带 metadata.automation），
        // 用 payload.content upsert 本轮 user 消息（id=heartbeat-user-<run_id>）。
        // 不走全局 currentStreamId，避免覆盖上一条普通回答。
        const hbAutomation = extractAutomation(payload);
        if (hbAutomation && isProcessingNow) {
          const userMsgId = heartbeatUserMessageId(hbAutomation.run_id);
          const prompt = typeof payload.content === 'string' ? payload.content : '';
          const existing = useChatStore.getState().getRuntime(sessionId)?.messages.find((m) => m.id === userMsgId);
          if (existing) {
            // 同一 run 重复帧：只在内容非空且发生变化时更新，避免空 content 的重复/延迟帧
            // 覆盖掉已经正确显示的提示词（§2.1：空 content 不能覆盖此前已经显示的非空提示词）。
            if (prompt && existing.content !== prompt) {
              useChatStore.getState().updateMessage(sessionId, userMsgId, { content: prompt });
            }
          } else {
            useChatStore.getState().addMessage(sessionId, {
              id: userMsgId,
              role: 'user',
              content: prompt,
              timestamp: new Date().toISOString(),
              automation: hbAutomation,
            });
          }
        }

        // 后端确认 processing=true 时清除本地发送标记——新任务已由后端接管
        if (isProcessingNow) {
          localSendPendingRef.current.delete(sessionId);
        }
        // 如果 interrupt_result 指示任务已完成，忽略 processing_status=true
        const interruptResult = useChatStore.getState().getRuntime(sessionId)?.interruptResult;
        const resumeAlreadyCompleted = isCompletedResumeResult(interruptResult);
        if (isProcessingNow && resumeAlreadyCompleted) {
          return;
        }
        if (isProcessingNow && useChatStore.getState().getRuntime(sessionId)?.isPaused) {
          return;
        }
        if (!isProcessingNow) {
          flushPendingStreamDelta(sessionId);
        }
        // cron B'：非 live 注入的 processing=false（如审批续跑 chat.send）也要先打保活，
        // 否则 zustand 订阅会在 chat.final 到达前拆掉 live。
        // HITL 暂停收尾若误补 false：cron 上仍挂权限卡时保持进行中，勿清卡。
        if (
          !isProcessingNow &&
          !errorEof &&
          shouldRetainCronPermissionOnProcessingFalse(
            sessionId,
            useChatStore.getState().getRuntime(sessionId)?.pendingQuestion,
          )
        ) {
          useChatStore.getState().setProcessing(sessionId, true);
          useChatStore.getState().setThinking(sessionId, false);
          const retainPatch: Partial<Session> = {
            is_processing: true,
            updated_at: new Date().toISOString(),
          };
          updateSession(sessionId, retainPatch);
          useWorkspaceStore.getState().patchSession(sessionId, retainPatch);
          return;
        }
        // cron B'：确认会收口后再打 awaiting-final（retain 路径已 return）。
        // final 常先于 false；保活后若气泡已落地则 microtask 立刻拆 live。
        if (
          !isProcessingNow &&
          !errorEof &&
          sessionId.startsWith('cron_') &&
          !useChatStore.getState().getRuntime(sessionId)?.pendingQuestion
        ) {
          markCronLiveAwaitingFinal(sessionId);
          queueMicrotask(() => {
            const rt = useChatStore.getState().getRuntime(sessionId);
            if (!rt?.pendingQuestion && !rt?.isProcessing && !rt?.currentStreamId) {
              noteCronLiveContentFinal(sessionId);
            }
          });
        }
        useChatStore.getState().setProcessing(sessionId, isProcessingNow);
        const sessionPatch: Partial<Session> = {
          is_processing: isProcessingNow,
          updated_at: new Date().toISOString(),
        };
        updateSession(sessionId, sessionPatch);
        useWorkspaceStore.getState().patchSession(sessionId, sessionPatch);
        if (!isProcessingNow) {
          useChatStore.getState().setThinking(sessionId, false);
          useChatStore.getState().clearSubtasks(sessionId);
          useChatStore.getState().stopStreaming(sessionId);
          // 仅企业版 HTTP/SSE 迁移链路使用该实时兜底；个人版保持原有
          // WebSocket/工具状态结算语义，避免改变个人版行为。
          if (isEnterprise()) {
            useChatStore.getState().settlePendingToolExecutions(sessionId);
          }
          useChatStore.getState().settleHistoricalToolExecutions(sessionId);

          // cron 等审批时不会推 processing=false；false 到达后仍挂权限条 = 过期残留。
          if (sessionId.startsWith('cron_') && !errorEof) {
            clearStaleCronPermissionPrompt(sessionId);
          }

          // cron 审批续跑后，调度器不再推 chat.final；SSE 若丢了正文，
          // 用历史补齐（此时 isProcessing=false，走完整 replace+reasoning 回放）。
          if (sessionId.startsWith('cron_') && !errorEof) {
            const hasAssistant = (useChatStore.getState().getRuntime(sessionId)?.messages ?? [])
              .some((m) => m.role === 'assistant' && String(m.content || '').trim());
            if (!hasAssistant) {
              useCronStore.getState().requestActiveHistoryRefresh(sessionId);
            }
          }

          // EOF 不是后端任务完成确认，只复用展示收尾，不触发队列发送。
          if (errorEof) return;

          // §8 步骤5：Heartbeat 自动轮结束时，把对应 assistant 消息的 streaming 关掉
          // （chat.delta 可能因丢帧未收到 final；这里兜底收尾），并静默刷新 Heartbeat
          // list/get 以同步 run_state。不依赖全局 currentStreamId——Heartbeat 轮不走它。
          if (hbAutomation) {
            const assistantMsgId = heartbeatAssistantMessageId(hbAutomation.run_id);
            useChatStore.getState().updateMessage(sessionId, assistantMsgId, { isStreaming: false });
            // 静默刷新心跳列表，拉取本轮 run_state（last_run_status/skipped_count 等）
            window.dispatchEvent(new CustomEvent('heartbeat-list-refresh', { detail: { sessionId } }));
          }

          // 检查是否有等待的任务队列
          const currentMode = useSessionStore.getState().getRuntime(sessionId)?.mode;
          const runtime = useChatStore.getState().getRuntime(sessionId);
          const taskQueue = runtime?.taskQueue ?? [];
          const queuePaused = runtime?.queuePaused ?? false;
          // 如果是本地 sendMessage 触发的打断（如队列"发送"按钮立即发送），
          // 跳过自动排空——后端即将发送 processing_status=true 启动新任务，
          // 不应在此刻再发队列首条导致两条消息同时到达后端
          const skipAutoDrain = localSendPendingRef.current.has(sessionId);
          if (skipAutoDrain) {
            localSendPendingRef.current.delete(sessionId);
          }
          // 批准计划那一轮刚结束（计划模式已退出）。现在补发执行消息：它以普通
          // 模式发送，因此会像用户手打的提问一样进对话，并开启全新一轮来执行计划。
          if (pendingPlanExecuteRef.current.has(sessionId)) {
            pendingPlanExecuteRef.current.delete(sessionId);
            sendMessageRef.current?.(t('plan.executePrompt'), sessionId);
            return;
          }
          if (
            !skipAutoDrain &&
            currentMode === 'agent' &&
            !resumeAlreadyCompleted &&
            !queuePaused &&
            taskQueue.length > 0
          ) {
            // 智能执行/单Agent模式下，自动处理队列中的下一个任务
            const nextTask = taskQueue[0];
            if (nextTask && sendMessageRef.current) {
              // 从队列中移除该任务
              useChatStore.getState().removeFromTaskQueue(sessionId, nextTask.id);
              // 发送下一个任务
              sendMessageRef.current(nextTask.content, sessionId);
            }
          }
        }
      }),
      webClient.on('chat.symphony_status', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        const content = typeof payload.content === 'string' ? payload.content.trim() : '';
        if (!content) return;
        const operationId =
          typeof payload.operation_id === 'string' && payload.operation_id.trim()
            ? payload.operation_id.trim()
            : typeof payload.request_id === 'string' && payload.request_id.trim()
              ? payload.request_id.trim()
              : `${Date.now()}`;
        const messageId = `symphony-status-${operationId}`;
        const status = typeof payload.status === 'string' ? payload.status : '';
        const detail = typeof payload.detail === 'string' ? payload.detail.trim() : '';
        const displayContent =
          status === 'failed' && detail && !content.includes(detail)
            ? `${content}\n${detail}`
            : content;
        const chatState = useChatStore.getState();
        const messages = chatState.getRuntime(sessionId)?.messages ?? [];
        const cachedTarget = symphonyStatusTargetRef.current.get(operationId);
        const targetMessage = cachedTarget
          ? messages.find((message) => message.id === cachedTarget.messageId)
          : [...messages].reverse().find(
            (message) =>
              message.role === 'assistant' ||
              (message.role === 'system' && message.id?.startsWith('team-leader-'))
          );
        if (targetMessage) {
          const target = cachedTarget || {
            messageId: targetMessage.id,
            baseContent: targetMessage.content || '',
          };
          symphonyStatusTargetRef.current.set(operationId, target);
          const baseContent = target.baseContent.trimEnd();
          chatState.updateMessage(sessionId, target.messageId, {
            content: baseContent ? `${baseContent}\n\n${displayContent}` : displayContent,
            timestamp: new Date().toISOString(),
          });
          return;
        }
        const existing = messages.find((message) => message.id === messageId);
        if (existing) {
          chatState.updateMessage(sessionId, messageId, {
            content: displayContent,
            timestamp: new Date().toISOString(),
          });
          return;
        }
        chatState.addMessage(sessionId, {
          id: messageId,
          role: 'system',
          content: displayContent,
          timestamp: new Date().toISOString(),
        });
      }),
      webClient.on('chat.evolution_status', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        if (shouldDropDuplicatedEvent('chat.evolution_status', payload)) return;
        useChatStore.getState().setEvolutionStatus(sessionId, payload as unknown as EvolutionStatusPayload);
      }),
      webClient.on('chat.evolution_generated', () => undefined),
      webClient.on('chat.evolution_published', () => undefined),
      webClient.on('chat.notice', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        if (shouldDropDuplicatedEvent('chat.notice', payload)) return;
        const content = pickString(payload.content, payload.message, payload.text);
        if (!content) return;
        const noticeType = pickString(payload.notice_type, payload.type) || 'notice';
        const requestId = getPayloadRequestId(payload) || `${Date.now()}`;
        const messageId = `notice-${noticeType}-${requestId}`;
        const chatState = useChatStore.getState();
        const existing = chatState.getRuntime(sessionId)?.messages.find((message) => message.id === messageId);
        if (existing) {
          chatState.updateMessage(sessionId, messageId, {
            content,
            timestamp: new Date().toISOString(),
          });
          return;
        }
        chatState.addMessage(sessionId, {
          id: messageId,
          role: 'system',
          content,
          timestamp: new Date().toISOString(),
        });
      }),
      // agent_ras 恢复通知（semantic_deadlock 等）：与 chat.notice 同构的
      // 侧道系统消息，渲染为 role:system 气泡；relay-claw 部署形态下由
      // relay 侧消费映射（system_info warning 提示条），本 handler 覆盖
      // web 直连渠道。
      webClient.on('chat.system_notice', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        if (shouldDropDuplicatedEvent('chat.system_notice', payload)) return;
        const content = pickString(payload.content, payload.message, payload.text);
        if (!content) return;
        const requestId = getPayloadRequestId(payload) || `${Date.now()}`;
        const messageId = `notice-agent_ras_recovery-${requestId}`;
        const chatState = useChatStore.getState();
        const existing = chatState.getRuntime(sessionId)?.messages.find((message) => message.id === messageId);
        if (existing) {
          chatState.updateMessage(sessionId, messageId, {
            content,
            timestamp: new Date().toISOString(),
          });
          return;
        }
        chatState.addMessage(sessionId, {
          id: messageId,
          role: 'system',
          content,
          timestamp: new Date().toISOString(),
        });
      }),
      webClient.on('config.changed', ({ payload }) => {
        const updatedKeys = Array.isArray(payload?.updated_keys)
          ? payload.updated_keys.filter((key): key is string => typeof key === 'string')
          : undefined;
        onConfigChangedRef.current?.(updatedKeys);
      }),
      webClient.on('task.global_running', ({ payload }) => {
        useChatStore.getState().setGlobalTaskRunning(Boolean(payload?.running));
      }),
      webClient.on('chat.error', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        if (shouldDropDuplicatedEvent('chat.error', payload)) return;
        useChatStore.getState().setThinking(sessionId, false);
        // chat.error 可能携带 max_iterations_reached 前缀（给下游按文本归类的过渡标记）。
        // 展示时剥离，避免英文技术标记暴露给终端用户；原始 error/code 仍随事件保留，不影响下游分类。
        const rawError =
          typeof payload.error === 'string'
            ? stripTransitionalErrorPrefix(payload.error)
            : t('network.unknownError');
        const swarmCode = resolveSwarmSkillErrorCode({
          code: typeof payload.code === 'string' ? payload.code : undefined,
          payload,
        });
        const errorMsg = isWorkspaceQuotaError(payload)
          ? t('multiSession.errors.quotaExceeded')
          : localizeSwarmSkillErrorMessage(swarmCode, rawError, t);
        // 忽略 "invalid page_idx or session history not found" 错误，因为这是新会话的正常情况
        if (errorMsg.includes('invalid page_idx or session history not found')) {
          useChatStore.getState().setLoadingHistory(sessionId, false);
          return;
        }
        // §8 步骤4：Heartbeat 轮的 chat.error 按 run_id 去重（id=heartbeat-error-<run_id>），
        // 并关掉该 run 的 assistant streaming，避免光标永久闪烁。
        const hbChatErrorAutomation = extractAutomation(payload);
        if (hbChatErrorAutomation) {
          const chatStore = useChatStore.getState();
          const errorId = heartbeatErrorMessageId(hbChatErrorAutomation.run_id);
          const existing = chatStore.getRuntime(sessionId)?.messages.find((m) => m.id === errorId);
          if (!existing) {
            chatStore.addMessage(sessionId, {
              id: errorId,
              role: 'system',
              content: t('network.errorPrefix', { message: errorMsg }),
              timestamp: new Date().toISOString(),
              automation: hbChatErrorAutomation,
            });
          }
          chatStore.updateMessage(sessionId, heartbeatAssistantMessageId(hbChatErrorAutomation.run_id), { isStreaming: false });
          // §2.2 兜底：setThinking 已经在上面统一关过，这里补 setProcessing + 排空队列
          // （统一走 closeHeartbeatSessionState，按 run_id 去重）。
          closeHeartbeatSessionState(sessionId, hbChatErrorAutomation.run_id);
          return;
        }
        useChatStore.getState().setExecutionError(sessionId, errorMsg);
        onErrorRef.current?.(errorMsg);
        useChatStore.getState().setSessionError(sessionId, errorMsg);
        useChatStore.getState().addMessage(sessionId, {
          id: `error-${Date.now()}`,
          role: 'system',
          content: t('network.errorPrefix', { message: errorMsg }),
          timestamp: new Date().toISOString(),
        });
        // 终态错误必须收口：否则企业版 HTTP 在 processing_status=false 丢帧时
        // 会一直「处理中」，且 chat.final 因 executionError 不敢清 processing。
        // cron_* 无护栏跑完后续聊「好的」触发空响应时即此现象。
        flushPendingStreamDelta(sessionId);
        useChatStore.getState().setProcessing(sessionId, false);
        useChatStore.getState().clearSubtasks(sessionId);
        useChatStore.getState().stopStreaming(sessionId);
        if (isEnterprise()) {
          useChatStore.getState().settlePendingToolExecutions(sessionId);
        }
        useChatStore.getState().settleHistoricalToolExecutions(sessionId);
        activeRequestIdRef.current = undefined;
        drainTaskQueueIfIdle(sessionId);
      }),
      webClient.on('security.alert', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;

        const alertMsg =
          typeof payload.message === 'string'
            ? payload.message
            : '安全警告';

        window.dispatchEvent(new CustomEvent('security-alert', {
          detail: {
            message: alertMsg,
            message_id: payload.message_id || '',
            tool_call_id: payload.tool_call_id || '',
            alert_type: payload.alert_type || 'security',
            tool_name: payload.tool_name || '',
          }
        }));
      }),
      webClient.on('chat.retract', (event: WsEvent) => {
        const sessionId = resolveEventSessionId(event.payload);
        if (!sessionId) return;

        const retractMsg =
          typeof event.payload.message === 'string'
            ? event.payload.message
            : '内容已因安全原因撤回';

        const runtime = useChatStore.getState().getRuntime(sessionId);
        const currentStreamId = runtime?.currentStreamId;
        const messages = runtime?.messages ?? [];

        // Replace current streaming message first
        if (currentStreamId) {
          useChatStore.getState().updateMessage(sessionId, currentStreamId, {
            content: retractMsg,
            isStreaming: false,
          });
          useChatStore.getState().stopStreaming(sessionId);
        }

        // Replace ALL assistant messages after the last user message
        let lastUserIdx = -1;
        for (let i = messages.length - 1; i >= 0; i -= 1) {
          if (messages[i].role === 'user') {
            lastUserIdx = i;
            break;
          }
        }
        if (lastUserIdx >= 0) {
          for (let i = lastUserIdx + 1; i < messages.length; i++) {
            if (messages[i].role === 'assistant') {
              useChatStore.getState().updateMessage(sessionId, messages[i].id, { content: retractMsg });
            }
          }
        } else {
          for (const msg of messages) {
            if (msg.role === 'assistant') {
              useChatStore.getState().updateMessage(sessionId, msg.id, { content: retractMsg });
            }
          }
        }

        useChatStore.getState().setProcessing(sessionId, false);
        useChatStore.getState().setThinking(sessionId, false);
        activeRequestIdRef.current = undefined;

        const retractRequestId = typeof event.payload.request_id === 'string' ? event.payload.request_id : undefined;
        useChatStore.getState().clearCurrentTurnData(sessionId, retractRequestId);
      }),
      // 显式停止/停机取消后后端补发的终态帧。正常停止仍由 chat.interrupt_result
      // 收尾；这里做兜底：中断结果被请求过滤丢弃或未路由到本 tab 时仍能收口。
      webClient.on('chat.cancelled', (event) => {
        const payload = event.payload;
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        if (!shouldHandleCurrentRequestEvent(event)) return;
        if (shouldDropDuplicatedEvent('chat.cancelled', payload)) return;
        applyChatCancelled(
          {
            flushPendingStreamDelta,
            clearPauseBuffer,
            store: useChatStore.getState(),
            closeActiveTeamLeaderMessages,
            clearActiveRequestId: () => {
              activeRequestIdRef.current = undefined;
            },
          },
          sessionId,
        );
      }),
      webClient.on('chat.interrupt_result', (event) => {
        const payload = event.payload;
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        // 死卡应答被后端状态机守卫拒绝（stale_interrupt_response）：该卡片
        // 对应的中断早已被取消/取代，本地清掉 pendingQuestion，防止用户提交
        // 死卡应答触发 stale resume 循环。
        // 放在 per-tab 请求过滤器之前——广播性质，任何 tab 都要生效。
        const rawResult = payload as Record<string, unknown>;
        if (rawResult.code === 'stale_interrupt_response') {
          useChatStore.getState().setPendingQuestion(sessionId, null);
        }
        if (!shouldHandleCurrentRequestEvent(event)) return;
        if (shouldDropDuplicatedEvent('chat.interrupt_result', payload)) return;
        // 切换模式时忽略中断结果
        if (useChatStore.getState().getRuntime(sessionId)?.switchingMode) return;
        flushPendingStreamDelta(sessionId);
        const resultPayload = payload as unknown as InterruptResultPayload;
        useChatStore.getState().setInterruptResult(sessionId, resultPayload);
        // has_active_task 为 false 表示没有活跃任务（任务已完成）
        const hasActiveTask = resultPayload.has_active_task !== false;

        if (resultPayload.intent === 'pause') {
          if (resultPayload.success) {
            pauseHoldActiveRef.current = true;
            const activeRid = activeRequestIdRef.current?.trim() ?? '';
            if (!pausedStreamRequestIdRef.current) {
              pausedStreamRequestIdRef.current =
                activeRid && isActiveStreamRequestId(activeRid) ? activeRid : null;
            }
            useChatStore.getState().setPaused(sessionId, true, resultPayload.paused_task);
            useChatStore.getState().markInterruptedExecutions(sessionId);
            useChatStore.getState().setProcessing(sessionId, false);
            useChatStore.getState().setThinking(sessionId, false);
            // 集群模式下输入框的"停止"按钮走的是 pause（不是 cancel，见 App.tsx
            // handleCancel：mode==='team' 时调用 pause）。team-leader 消息的
            // isStreaming 不经过 currentStreamId 收尾，这里同 cancel 分支一样显式
            // 关闭还在 streaming 的 team-leader 消息，避免光标永久闪烁（bug001）。
            closeActiveTeamLeaderMessages(sessionId);
          } else {
            clearPauseBuffer();
            useChatStore.getState().setPaused(sessionId, false);
            // pause 失败说明后端仍在处理，恢复执行态让 UI 与后端一致
            // （与 handleInterrupt catch 块的网络错误回滚逻辑一致）
            useChatStore.getState().setProcessing(sessionId, true);
            useChatStore.getState().setThinking(sessionId, true);
            const currentStreamId = useChatStore.getState().getRuntime(sessionId)?.currentStreamId;
            if (currentStreamId) {
              useChatStore.getState().updateMessage(sessionId, currentStreamId, { isStreaming: true });
            }
          }
          // 保留 activeRequestIdRef，恢复后 stream 事件仍能对齐原 chat.send
        } else if (resultPayload.intent === 'resume') {
          if (resultPayload.success) {
            if (hasActiveTask) {
              useChatStore.getState().setPaused(sessionId, false);
              useChatStore.getState().setProcessing(sessionId, true);
              useChatStore.getState().setThinking(sessionId, true);
              flushPausedEvents();
              const currentStreamId = useChatStore.getState().getRuntime(sessionId)?.currentStreamId;
              if (currentStreamId) {
                useChatStore.getState().updateMessage(sessionId, currentStreamId, { isStreaming: true });
              }
            } else {
              useChatStore.getState().setPaused(sessionId, false);
              useChatStore.getState().setProcessing(sessionId, false);
              useChatStore.getState().setThinking(sessionId, false);
              // 任务在暂停期间已完成：回放缓冲的尾部事件（含可能已缓冲的
              // chat.final）并复位 pauseHoldActiveRef——不复位的话本 tab 后续
              // 所有流式事件会被永久吞掉（processing_status 直接丢弃）。
              flushPausedEvents();
              pausedStreamRequestIdRef.current = null;
              // 任务已完成时，检查并触发队列中的下一个任务
              const currentMode = useSessionStore.getState().getRuntime(sessionId)?.mode;
              const runtime = useChatStore.getState().getRuntime(sessionId);
              const taskQueue = runtime?.taskQueue ?? [];
              const queuePaused = runtime?.queuePaused ?? false;
              if (currentMode === 'agent' && !queuePaused && taskQueue.length > 0) {
                const nextTask = taskQueue[0];
                if (nextTask && sendMessageRef.current) {
                  useChatStore.getState().removeFromTaskQueue(sessionId, nextTask.id);
                  sendMessageRef.current(nextTask.content, sessionId);
                }
              }
            }
          }
        } else if (resultPayload.intent === 'cancel') {
          // 定向取消：目标已结束（TARGET_NOT_RUNNING）或只取消了目标、同 session
          // 仍有其它执行（has_active_task=true）时，后端并未停止会话，不能停流/置空闲，
          // 否则 UI 会把仍在输出的执行当成已中断。
          const sessionStillRunning =
            rawResult.code === 'TARGET_NOT_RUNNING' ||
            resultPayload.has_active_task === true;
          if (!sessionStillRunning) {
            clearPauseBuffer();
            useChatStore.getState().setPaused(sessionId, false);
            useChatStore.getState().setProcessing(sessionId, false);
            useChatStore.getState().setThinking(sessionId, false);
            useChatStore.getState().markInterruptedExecutions(sessionId);
            // chat.interrupt_result 是一元响应，跟流式分片的 goal_intermediate 判断走的是完全
            // 独立的通道——不依赖后端把"目标已清除/暂停后这一轮该不该被当成中间态"判断对，
            // 用户主动点了停止/删除就该让当前气泡收尾，不再等一个可能被误判、永远不会来的
            // 真正 chat.final。
            useChatStore.getState().stopStreaming(sessionId);
            // 集群模式下 team-leader 消息的 isStreaming 不经过 currentStreamId 收尾，
            // stopStreaming 对它无效；取消后本该到来的 chat.final 也不会再来兜底，
            // 这里显式收尾，避免 team-leader 气泡的光标永久闪烁（bug001）。
            closeActiveTeamLeaderMessages(sessionId);
            activeRequestIdRef.current = undefined;
          }
        } else if (resultPayload.intent === 'supplement') {
          const roll = supplementRollbackRef.current;
          supplementRollbackRef.current = null;
          if (resultPayload.success) {
            clearPauseBuffer();
            useChatStore.getState().setPaused(sessionId, false);
            useChatStore.getState().setProcessing(sessionId, true);
            useChatStore.getState().setThinking(sessionId, true);
          } else {
            pendingSupplementInterruptIdRef.current = null;
            // supplement 失败：后端未接受补充输入，任务仍处暂停态——重建暂停态
            // 并解除对旧流的抑制（与 handleInterrupt catch 块回滚一致）。
            if (roll) {
              suppressedChatRequestIdsRef.current.delete(roll.pausedRid);
              pauseHoldActiveRef.current = true;
              pausedStreamRequestIdRef.current = roll.pausedRid;
              useChatStore.getState().setPaused(sessionId, true);
            }
            useChatStore.getState().setProcessing(sessionId, false);
            useChatStore.getState().setThinking(sessionId, false);
          }
        }
        // 清理本 tab 发出的 interrupt 请求 id
        const irid = typeof event.request_id === 'string' ? event.request_id.trim() : '';
        if (irid) {
          window.setTimeout(() => {
            pendingInterruptRequestIdsRef.current.delete(irid);
          }, 0);
        }
      }),
      webClient.on('chat.invocation_paused', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        useChatStore.getState().setProcessing(sessionId, true);
        useChatStore.getState().setThinking(sessionId, false);
      }),
      webClient.on('chat.subtask_update', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        if (isNativeSubagentRosterPayload(payload)) {
          const event = normalizeSubagentStatusEvent({
            ...payload,
            event_type: 'chat.subtask_update',
            session_id: sessionId,
          });
          if (event) {
            useSubagentStore.getState().applyEvent(sessionId, event);
          }
          return;
        }
        useChatStore.getState().updateSubtask(sessionId, payload as unknown as SubtaskUpdatePayload);
      }),
      webClient.on('chat.subagent_activity', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        const event = normalizeSubagentActivityEvent({
          ...payload,
          event_type: 'chat.subagent_activity',
          session_id: sessionId,
        });
        if (event) {
          useSubagentStore.getState().applyEvent(sessionId, event);
        }
      }),
      webClient.on('chat.ask_user_question', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        const cronMeta = payload.cron as Record<string, unknown> | undefined;
        if (cronMeta && typeof cronMeta === 'object') {
          const cronJobId = typeof cronMeta.job_id === 'string' ? cronMeta.job_id.trim() : '';
          if (cronJobId) {
            useCronStore.getState().markCronJobUnread(cronJobId);
            // 等待确认通知与该事件同刻落库，去抖拉一次让角标即时跟上。
            scheduleNotificationRefresh();
          }
        }
        const normalizedPayload = normalizeAskUserQuestionPayload(payload);
        if (!normalizedPayload) return;
        // chat.send SSE 不经 live shouldInject；已结束 cron 上的 stale permission 直接丢。
        if (
          !shouldAcceptCronAskUserQuestion(sessionId, {
            request_id: normalizedPayload.request_id,
            source: normalizedPayload.source,
          })
        ) {
          return;
        }
        // 计划正文走对话气泡，不再塞进审批卡片：审批栏只保留「执行」和
        // 「改进意见 + 下一步/跳过」。修订后再次提交会是新的 request_id，
        // 所以每一版计划都会留下自己的气泡。
        if (
          normalizedPayload.planApprovalKind === 'plan_approval'
          && normalizedPayload.planContent
          && normalizedPayload.request_id
          && !planBubbleRequestIdsRef.current.has(normalizedPayload.request_id)
        ) {
          planBubbleRequestIdsRef.current.add(normalizedPayload.request_id);
          useChatStore.getState().addMessage(sessionId, {
            id: `plan-${normalizedPayload.request_id}`,
            role: 'assistant',
            content: normalizedPayload.planContent,
            timestamp: new Date().toISOString(),
          });
        }
        useChatStore.getState().setPendingQuestion(sessionId, normalizedPayload);
        // 等审批仍算进行中。cron 首轮没有本地 sendMessage，不设 true 会显示「已完成」。
        if (sessionId.startsWith('cron_') || (cronMeta && typeof cronMeta === 'object')) {
          useChatStore.getState().setProcessing(sessionId, true);
          useChatStore.getState().setThinking(sessionId, false);
        }
      }),
      webClient.on('chat.ask_user_question_expired', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        const pendingQuestion = useChatStore.getState().getRuntime(sessionId)?.pendingQuestion;
        // 子 Agent 委托审批超时/取消：仅当 expired 与当前挂起问题严格匹配时收起卡片
        if (!isMatchingSubagentApprovalExpiry(pendingQuestion, payload)) return;
        const expiredRid =
          (typeof payload.request_id === 'string' && payload.request_id.trim()) ||
          pendingQuestion?.request_id ||
          '';
        if (sessionId.startsWith('cron_') && expiredRid) {
          dismissCronAskUser(sessionId, expiredRid);
        }
        useChatStore.getState().setPendingQuestion(sessionId, null);
        if (payload.reason === 'timeout') {
          // timeout 后子 Agent 仍会继续加载或获得一次模型恢复机会
          useChatStore.getState().setProcessing(sessionId, true);
          useChatStore.getState().setThinking(sessionId, true);
        }
      }),
      // 同时监听 session_result 事件，以处理后端可能发送的不同格式
      webClient.on('session_result', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        clearThinkingForVisibleOutput(sessionId);
        const description =
          typeof payload.description === 'string' ? payload.description : '';
        const result = typeof payload.result === 'string' ? payload.result : '';
        // 创建工具调用对象
        const toolCallId = `session-${Date.now()}-${Math.random().toString(36).substr(2, 9)}`;
        const sessionToolCall: ToolCall = {
          id: toolCallId,
          name: 'session',
          arguments: {
            session_id: sessionId,
            description: description,
          },
          description: description || '会话完成',
          formatted_args: `会话任务：【${description || '未知任务'}】`,
        };
        useChatStore.getState().addToolCall(sessionId, sessionToolCall);
        // 组合 description 和 result 作为完整结果
        const fullResult = description
          ? `描述: ${description}\n\n结果: ${result}`
          : result;
        const sessionResult: ToolResult = {
          toolName: 'session',
          result: fullResult,
          success: true,
          toolCallId: toolCallId,
          summary: '完成',
        };
        useChatStore.getState().addToolResult(sessionId, sessionResult);
      }),
      webClient.on('chat.session_result', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        if (shouldDropDuplicatedEvent('chat.session_result', payload)) {
          return;
        }
        clearThinkingForVisibleOutput(sessionId);
        const description =
          typeof payload.description === 'string' ? payload.description : '';
        const result = typeof payload.result === 'string' ? payload.result : '';
        // 创建工具调用对象
        const toolCallId = `session-${Date.now()}-${Math.random().toString(36).substr(2, 9)}`;
        const sessionToolCall: ToolCall = {
          id: toolCallId,
          name: 'session',
          arguments: {
            session_id: sessionId,
            description: description,
          },
          description: description || '会话完成',
          formatted_args: `会话任务：【${description || '未知任务'}】`,
        };
        useChatStore.getState().addToolCall(sessionId, sessionToolCall);
        // 组合 description 和 result 作为完整结果
        const fullResult = description
          ? `描述: ${description}\n\n结果: ${result}`
          : result;
        const sessionResult: ToolResult = {
          toolName: 'session',
          result: fullResult,
          success: true,
          toolCallId: toolCallId,
          summary: '完成',
        };
        useChatStore.getState().addToolResult(sessionId, sessionResult);
      }),
      webClient.on('proactive_recommendation', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        const content = typeof payload.content === 'string' ? payload.content : '';
        if (!content) return;

        const proactiveType = typeof payload.proactive_type === 'string' ? payload.proactive_type : '';
        const proactiveTarget = typeof payload.proactive_target === 'string' ? payload.proactive_target : '';
        const proactiveReason = typeof payload.proactive_reason === 'string' ? payload.proactive_reason : '';

        const messageId = `proactive-${Date.now()}`;
        useChatStore.getState().addMessage(sessionId, {
          id: messageId,
          role: 'assistant',
          content,
          timestamp: new Date().toISOString(),
          isProactiveRecommendation: true,
          proactiveType: (proactiveType as 'skill_recommend' | 'task_reminder' | 'need_exploration') || undefined,
        });

        console.debug('[ws] proactive_recommendation', {
          type: proactiveType,
          target: proactiveTarget,
          reason: proactiveReason,
        });
      }),
      webClient.on('long_horizon.stage_due', ({ payload }) => {
        if (!payload || typeof payload !== 'object') return;
        ingestStageDueEvent(payload as Record<string, unknown>);
      }),
      webClient.on('team.event', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        if (shouldDropDuplicatedEvent('team.event', payload)) {
          return;
        }
        clearThinkingForVisibleOutput(sessionId);
        useChatStore.getState().addMessage(sessionId, {
          id: `team-event-${Date.now()}`,
          role: 'system',
          content: `team.event:${JSON.stringify(payload)}`,
          timestamp: new Date().toISOString(),
        });
      }),
      webClient.on('team.message', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        if (shouldDropDuplicatedEvent('team.message', payload)) {
          return;
        }
        clearThinkingForVisibleOutput(sessionId);
        useChatStore.getState().addMessage(sessionId, {
          id: `team-message-${Date.now()}`,
          role: 'system',
          content: `team.event:${JSON.stringify(payload)}`,
          timestamp: new Date().toISOString(),
        });
      }),
      // SwarmFlow: workflow.updated → 增量合并到 workflowRuns（树/图视图）
      webClient.on('workflow.updated', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        const p = payload as { workflow?: unknown; event?: { workflow?: unknown } };
        const workflow = (p.workflow ?? p.event?.workflow) as
          | import('../components/teamArea/workflowTypes').WorkflowRun
          | undefined;
        if (workflow && typeof workflow === 'object' && workflow.id) {
          useSessionStore.getState().applyWorkflowUpdate(sessionId, workflow);
        }
      }),

      webClient.on('team.task', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        if (shouldDropDuplicatedEvent('team.task', payload)) {
          return;
        }
        if (isTeamPanelClearedForPayload(payload)) {
          return;
        }
        clearThinkingForVisibleOutput(sessionId);
        const p = payload as { payload?: { event?: unknown }; event?: unknown };
        const event = p.payload?.event || p.event;
        if (event) {
          const e = event as {
            type?: string;
            team_id?: string;
            task_id?: string;
            status?: string;
            timestamp?: number;
            member_id?: string;
            assignee?: string;
            team_name?: string;
            title?: string;
            name?: string;
            description?: string;
            content?: string;
            updated_at?: number | string | null;
          };
          if (e.type === 'team.task.created' && e.task_id) {
            useSessionStore.getState().registerConfirmedTeamTaskCreation(sessionId, e.task_id);
          }
          useSessionStore.getState().addTeamTaskEvent(sessionId, {
            id: `task-${Date.now()}`,
            type: e.type || '',
            team_id: e.team_id || '',
            task_id: e.task_id || '',
            status: e.status || '',
            timestamp: e.timestamp || Date.now(),
            member_id: e.member_id,
            assignee: e.assignee,
            team_name: e.team_name,
            title: e.title || e.name || e.description,
            content: e.content,
            updated_at: e.updated_at,
          });
          const normalizedTask = normalizeTaskEvent(event);
          if (normalizedTask) {
            useSessionStore.getState().upsertTeamTask(sessionId, normalizedTask);
          }
        }
      }),
      webClient.on('team.member', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        if (shouldDropDuplicatedEvent('team.member', payload)) {
          return;
        }
        const p = payload as { payload?: { event?: unknown }; event?: unknown };
        const event = p.payload?.event || p.event;
        if (event) {
          const e = event as {
            type?: string;
            member_id?: string;
            status?: string;
            new_status?: string;
            timestamp?: number;
            name?: string;
            displayName?: string;
            display_name?: string;
            execution_status?: string | null;
            mode?: string;
          };
          // M1 wire: prefer displayName, then name, then member_id.
          const memberDisplayName =
            (typeof e.displayName === 'string' && e.displayName.trim()) ||
            (typeof e.display_name === 'string' && e.display_name.trim()) ||
            (typeof e.name === 'string' && e.name.trim()) ||
            e.member_id ||
            '';
          const activeSessionId = getPayloadSessionId(payload) || undefined;
          upsertHumanShareCommandFromEvent(payload, e);
          if (e.type === 'team.member.shutdown' && e.member_id) {
            applyTeamMemberShutdown(e.member_id, activeSessionId);
          } else if (activeSessionId && clearedTeamPanelSessionRef.current.has(activeSessionId)) {
            return;
          } else if (e.type === 'team.member.status_changed' && e.member_id && e.new_status) {
            useSessionStore.getState().updateTeamMemberStatus(
              sessionId,
              e.member_id,
              e.new_status,
              e.timestamp
            );
          } else if (e.type === 'team.member.execution_changed' && e.member_id) {
            const existingMember = useSessionStore.getState().getRuntime(sessionId)?.teamMembers.some(
              (member) => member.member_id === e.member_id
            );
            if (existingMember) {
              useSessionStore.getState().addTeamMember(sessionId, {
                id: `member-${Date.now()}`,
                member_id: e.member_id,
                status: e.status || '',
                timestamp: e.timestamp || Date.now(),
                name: memberDisplayName,
                execution_status: e.execution_status || e.new_status,
                mode: e.mode,
              });
            }
          } else if (!e.type || e.type === 'team.member.spawned' || e.type === 'team.member.restarted') {
            useSessionStore.getState().addTeamMember(sessionId, {
              id: `member-${Date.now()}`,
              member_id: e.member_id || '',
              status: e.status || '',
              timestamp: e.timestamp || Date.now(),
              name: memberDisplayName,
              execution_status: e.execution_status,
              mode: e.mode,
            });
          }
        }
      }),
      webClient.on('chat.usage_summary', ({ payload }) => {
        console.log('[usage_summary] received:', payload);
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) {
          console.log('[usage_summary] filtered by session check');
          return;
        }
        const usage = payload.usage as UsageSummary | undefined;
        if (!usage) {
          console.log('[usage_summary] no usage field in payload');
          return;
        }
        const runtime = useChatStore.getState().getRuntime(sessionId);
        const currentStreamId = runtime?.currentStreamId;
        const messages = runtime?.messages ?? [];
        let targetId = currentStreamId;
        if (!targetId) {
          for (let i = messages.length - 1; i >= 0; i--) {
            if (messages[i].role === 'assistant') {
              targetId = messages[i].id;
              break;
            }
          }
        }
        console.log('[usage_summary] targetId:', targetId, 'usage:', usage);
        if (targetId) {
          useChatStore.getState().setUsageSummary(sessionId, targetId, usage);
        }
      }),
      webClient.on('harness.message', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        const content = typeof payload.content === 'string' ? payload.content : '';
        const stage = typeof payload.stage === 'string' ? payload.stage : undefined;

        useHarnessStore.getState().addHarnessMessage(sessionId, content, stage);

        // Pipeline start message contains stages array: { content, pipeline, stages: [{slot, display_name}] }
        const rawStages = payload.stages;
        if (Array.isArray(rawStages) && rawStages.length > 0) {
          const stages: { slot: string; display_name: string }[] = [];
          for (const s of rawStages) {
            if (typeof s === 'object' && s !== null) {
              const obj = s as Record<string, unknown>;
              const slot = typeof obj.slot === 'string' ? obj.slot : '';
              const displayName = typeof obj.display_name === 'string' ? obj.display_name : '';
              if (slot) stages.push({ slot, display_name: displayName || slot });
            }
          }
          if (stages.length > 0) useHarnessStore.getState().setStageDefinitions(sessionId, stages);
        }

        // Mark stage as running (skip pipeline start message which has stages array)
        if (stage && !rawStages) {
          const existingStage = useHarnessStore.getState().getRuntime(sessionId)?.stageResults.find(s => s.stage === stage);
          if (existingStage?.status !== 'running') {
            useHarnessStore.getState().updateStageResult(sessionId, { stage, status: 'running', messages: [], metrics: {} });
          }
        }

        useChatStore.getState().addMessage(sessionId, {
          id: `harness-msg-${Date.now()}`,
          role: 'system',
          content,
          timestamp: new Date().toISOString(),
          isHarnessMessage: true,
        });
      }),
      webClient.on('harness.stage_result', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        const stage = typeof payload.stage === 'string' ? payload.stage : '';
        const status = typeof payload.status === 'string' ? payload.status : 'success';
        const error = typeof payload.error === 'string' ? payload.error : undefined;
        const messages = Array.isArray(payload.messages) ? payload.messages.filter((m) => typeof m === 'string') : [];
        const metrics = typeof payload.metrics === 'object' && payload.metrics !== null && !Array.isArray(payload.metrics)
          ? payload.metrics as Record<string, unknown>
          : {};
        const scope = typeof payload.scope === 'string' ? payload.scope : '';
        const extensionName = typeof payload.extension_name === 'string' ? payload.extension_name : '';
        const extensionStage = typeof payload.extension_stage === 'string' ? payload.extension_stage : '';
        const parentStage = typeof payload.parent_stage === 'string' ? payload.parent_stage : '';
        const taskId = typeof payload.task_id === 'string' ? payload.task_id : undefined;
        if (scope === 'extension' && extensionName) {
          useHarnessStore.getState().updateExtensionProgress(sessionId, {
            extensionName,
            taskId,
            parentStage: parentStage || stage,
            extensionStage,
            status: status as 'running' | 'success' | 'failed' | 'timeout' | 'pending' | 'waiting' | 'skipped' | 'rejected',
            error,
            messages,
          });
        }
        if (stage) {
          useHarnessStore.getState().updateStageResult(sessionId, {
            stage,
            status: status as 'running' | 'success' | 'failed' | 'timeout' | 'pending',
            error,
            messages,
            metrics,
          });
          if (status === 'failed' && error) {
            useChatStore.getState().addMessage(sessionId, {
              id: `harness-error-${Date.now()}`,
              role: 'system',
              content: `Stage ${stage} failed: ${error}`,
              timestamp: new Date().toISOString(),
            });
          }
        } else {
          console.warn('[harness.stage_result] No stage field in payload, skipping update');
        }
      }),
      webClient.on('harness.extension_ready', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        const extensionName = typeof payload.extension_name === 'string' ? payload.extension_name : '';
        const runtimePath = typeof payload.runtime_path === 'string' ? payload.runtime_path : '';
        const sessionRuntimePath = typeof payload.session_runtime_path === 'string' ? payload.session_runtime_path : runtimePath;
        const extensionRuntimePath = typeof payload.extension_runtime_path === 'string' ? payload.extension_runtime_path : '';
        const configPath = typeof payload.config_path === 'string' ? payload.config_path : '';
        const runtimeExtensions = Array.isArray(payload.runtime_extensions)
          ? payload.runtime_extensions
              .filter((item) => typeof item === 'object' && item !== null)
              .map((item) => {
                const obj = item as Record<string, unknown>;
                return {
                  extensionName: typeof obj.extension_name === 'string' ? obj.extension_name : '',
                  runtimePath: typeof obj.runtime_path === 'string' ? obj.runtime_path : '',
                  configPath: typeof obj.config_path === 'string' ? obj.config_path : '',
                };
              })
              .filter((item) => item.extensionName && item.runtimePath)
          : [];
        const verifyReport = typeof payload.verify_report === 'object' && payload.verify_report !== null && !Array.isArray(payload.verify_report)
          ? payload.verify_report as Record<string, unknown>
          : {};
        const componentsSummary = typeof payload.components_summary === 'object' && payload.components_summary !== null && !Array.isArray(payload.components_summary)
          ? payload.components_summary as Record<string, unknown>
          : {};

        useHarnessStore.getState().setExtensionReady(sessionId, {
          extensionName,
          runtimePath,
          sessionRuntimePath,
          extensionRuntimePath,
          configPath,
          runtimeExtensions,
          verifyReport,
          componentsSummary,
        });
      }),
      webClient.on('harness.activate_interaction', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        const interactionId = typeof payload.interaction_id === 'string' ? payload.interaction_id : '';
        const extensionName = typeof payload.extension_name === 'string' ? payload.extension_name : '';
        const runtimePath = typeof payload.runtime_path === 'string' ? payload.runtime_path : '';
        const options: string[] = Array.isArray(payload.options) ? payload.options : ['accept', 'reject'];

        useHarnessStore.getState().setActivateInteraction(sessionId, {
          interactionId,
          extensionName,
          runtimePath,
          options,
          pending: true,
        });
        useChatStore.getState().setPendingQuestion(sessionId, {
          request_id: interactionId,
          source: 'activate_confirm',
          questions: [{
            header: '扩展激活确认',
            question: `是否激活扩展 **${extensionName}**？`,
            options: options.map((opt: string) => ({
              label: opt === 'accept' ? '激活' : opt === 'reject' ? '拒绝' : opt,
              description: '',
            })),
          }],
        });
      }),
      webClient.on('harness.session_finished', ({ payload }) => {
        const sessionId = resolveEventSessionId(payload);
        if (!sessionId) return;
        flushPendingStreamDelta(sessionId);
        useChatStore.getState().setExecutionError(sessionId, null);
        useChatStore.getState().setProcessing(sessionId, false);
        useChatStore.getState().setThinking(sessionId, false);
        useHarnessStore.getState().setHarnessRunning(sessionId, false);
      }),
    ];

    return () => {
      streamDeltaBatcherRef.current?.flushAll();
      unsubs.forEach((fn) => fn());
    };
  }, [
    appendTeamMemberOutputDelta,
    clearAllTeamMemberContextCompressionStatus,
    clearPendingTeamMemberContextCompressionStart,
    clearTeamMemberContextCompressionStatus,
    findExistingTeamMemberId,
    finishContextCompressionTurn,
    flushPendingStreamDelta,
    handleConnectionAck,
    handleContextCompressionState,
    handleTeamMemberContextCompressionState,
    handleTtsPlayback,
    revealPendingContextUsage,
    setContextCompressionStats,
    clearThinkingForVisibleOutput,
    findActiveTeamLeaderMessage,
    closeActiveTeamLeaderMessages,
    updateSession,
    resolveEventSessionId,
    shouldDropDuplicatedEvent,
    shouldHandleCurrentRequestEvent,
    shouldRecoverProcessingFromReasoning,
    t,
    takeTeamMemberOutputEventId,
  ]);

  useEffect(() => {
    const connectOptions: WebConnectOptions = {
      provider,
      apiKey,
      apiBase,
      model,
      projectDir,
    };
    const nextSignature = getConnectSignature(connectOptions);
    const previousSignature = lastConnectSignatureRef.current;
    const state = webClient.getState();

    if (nextSignature === previousSignature && state !== 'closed') {
      return;
    }

    lastConnectSignatureRef.current = nextSignature;

    const runConnect = async () => {
      try {
        if (previousSignature && previousSignature !== nextSignature && state !== 'closed') {
          await webClient.disconnect('connect options changed');
        }
        await webClient.connect(connectOptions);
      } catch (error) {
        const webError = error as WebError;
        setConnectionStats({ lastError: webError.message });
        onErrorRef.current?.(webError.message || 'WebSocket connection error');
      }
    };

    void runConnect();
  }, [
    apiBase,
    apiKey,
    model,
    projectDir,
    provider,
    setConnectionStats,
  ]);

  useEffect(() => {
    return () => {
      streamDeltaBatcherRef.current?.flushAll();
      lastConnectSignatureRef.current = '';
      webClient.disconnect();
      setConnected(false);
      // 不再重置上下文压缩信息，保持本地存储的状态
      // setContextCompressionStats(null);
      setConnectionStats({ state: 'closed', inflight: 0 });
    };
  }, [
    setContextCompressionStats,
    setConnectionStats,
    setConnected,
  ]);

  useEffect(() => {
    const connectOptions: WebConnectOptions = {
      provider,
      apiKey,
      apiBase,
      model,
      projectDir,
    };
    const reconnectByDebugToggle = () => {
      void webClient.disconnect('debug mode toggled').then(() => {
        void webClient.connect(connectOptions).catch((error) => {
          const webError = error as WebError;
          setConnectionStats({ lastError: webError.message });
          onErrorRef.current?.(webError.message || 'WebSocket reconnect error');
        });
      });
    };
    const reconnectByRuntimeScope = () => {
      void webClient.disconnect('runtime scope changed').then(() => {
        void webClient.connect(connectOptions).catch((error) => {
          const webError = error as WebError;
          setConnectionStats({ lastError: webError.message });
          onErrorRef.current?.(webError.message || 'WebSocket reconnect error');
        });
      });
    };
    window.addEventListener(WS_RECONNECT_EVENT, reconnectByDebugToggle);
    window.addEventListener(RUNTIME_SCOPE_CHANGED_EVENT, reconnectByRuntimeScope);
    return () => {
      window.removeEventListener(WS_RECONNECT_EVENT, reconnectByDebugToggle);
      window.removeEventListener(RUNTIME_SCOPE_CHANGED_EVENT, reconnectByRuntimeScope);
    };
  }, [apiBase, apiKey, model, projectDir, provider, setConnectionStats]);

  useEffect(() => {
    const unsub = webClient.onStateChange((state) => {
      setConnectionState(state);
      const connected = state === 'ready';
      setIsConnected(connected);
      setConnected(connected);
      setConnectionStats({
        state,
        inflight: webClient.getInflightCount(),
        lastError: null,
      });
      if (!connected && (state === 'reconnecting' || state === 'closed')) {
        // 补发标记随连接作废：点「执行」登记后若后端崩溃/断连，批准轮的
        // processing_status=false 不会再送达，残留标记会让重连后下一条
        // 普通消息完成时凭空补发一条执行消息。断线即失配，统一清掉；
        // plan.mode_exited 里不能清——它先于 processing_status=false 到达，
        // 提前删会杀掉正常补发。
        pendingPlanExecuteRef.current.clear();
        streamDeltaBatcherRef.current?.flushAll();
        onDisconnectRef.current?.();
      }
      // 断线恢复（false -> true 跳变）：真实环境联调方案 B.8——对"曾经查到过目标"的会话主动
      // get 一次，把 GoalBar 从 disconnected 收敛回真实状态。只挑非 completed 的目标查，
      // completed 不需要（也不参与下面的 1 分钟无更新巡检）。
      if (connected && !wasConnectedRef.current) {
        const runtimes = useGoalStore.getState().runtimes;
        for (const [sid, runtime] of Object.entries(runtimes)) {
          if (!runtime.goal || runtime.goal.status === 'completed') continue;
          const goalMode = useSessionStore.getState().getRuntime(sid)?.mode ?? 'agent';
          void performGoalGet(sid, goalMode, goalCompletedHideTimerRef.current, lastGoalEventAtRef.current, lastGoalGetAttemptAtRef.current);
        }
      }
      wasConnectedRef.current = connected;
    });
    return () => {
      unsub();
    };
  }, [setConnected, setConnectionStats]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setConnectionStats({
        inflight: webClient.getInflightCount(),
      });
    }, 1000);
    return () => {
      window.clearInterval(timer);
    };
  }, [setConnectionStats]);

  useEffect(() => {
    // 真实环境联调方案 9c：未完成目标超过 1 分钟没收到新的 goal.snapshot/goal.updated 事件，
    // 主动 get 一次兜底，避免长时间静默期间前端展示的状态跟后端实际状态脱节。用一个共享轮询
    // 巡检所有 session，而不是给每个 session 单独起 setTimeout——避免目标频繁切换 session 时
    // 需要额外维护一堆定时器的生命周期。
    //
    // unknown 态用不同的判断依据：lastGoalEventAtRef 只在成功时更新，一直失败的话这个时间戳
    // 永远不动，会导致每 15s 巡检都判定"超过 60s 未更新"、无限重触发 performGoalGet 自己的
    // 3 连击重试——变成每 15s 打一轮 3 连击轰炸一个已知连不上的后端。已经 unknown 的 session
    // 改用 lastGoalGetAttemptAtRef（记录"最近一次尝试"，不管成败）+ 更长的退避间隔，直到某次
    // get 成功、queryStatus 收敛回 'ok'，才会自动切回上面 60s 节奏的正常巡检。
    const timer = window.setInterval(() => {
      if (webClient.getState() !== 'ready') return;
      const runtimes = useGoalStore.getState().runtimes;
      const now = Date.now();
      for (const [sid, runtime] of Object.entries(runtimes)) {
        if (!runtime.goal || runtime.goal.status === 'completed') continue;
        if (runtime.queryStatus === 'unknown') {
          const lastAttempt = lastGoalGetAttemptAtRef.current.get(sid) ?? 0;
          if (now - lastAttempt < GOAL_UNKNOWN_RETRY_INTERVAL_MS) continue;
        } else {
          const lastAt = lastGoalEventAtRef.current.get(sid) ?? 0;
          if (now - lastAt < GOAL_STALE_REFRESH_MS) continue;
        }
        const goalMode = useSessionStore.getState().getRuntime(sid)?.mode ?? 'agent';
        void performGoalGet(sid, goalMode, goalCompletedHideTimerRef.current, lastGoalEventAtRef.current, lastGoalGetAttemptAtRef.current);
      }
    }, GOAL_STALE_REFRESH_CHECK_INTERVAL_MS);
    return () => {
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    const markAllRuntimes = () => {
      const runtimes = useChatStore.getState().runtimes;
      for (const sid of Object.keys(runtimes)) {
        // 历史回放期间不要把旧 tool_call 误标 timeout，等 settleHistorical 先按结果落终态
        if (runtimes[sid]?.isLoadingHistory) {
          continue;
        }
        useChatStore.getState().markTimedOutExecutions(sid);
      }
    };
    markAllRuntimes();
    const timer = window.setInterval(markAllRuntimes, 1000);
    return () => {
      window.clearInterval(timer);
    };
  }, []);

  return {
    isConnected,
    connectionState,
    request,
    persistMedia,
    persistDocuments,
    sendMessage,
    sendLongHorizonKick,
    sendStructuredChatContent,
    interrupt,
    pause,
    cancel,
    supplement,
    resume,
    switchMode,
    disconnect,
    sendUserAnswer,
    respondActivate,
    setGoalObjective,
    pauseGoal,
    resumeGoal,
    clearGoal,
    refreshGoal,
    drainTaskQueueIfIdle,
    getInflightCount: () => webClient.getInflightCount(),
  };
}
