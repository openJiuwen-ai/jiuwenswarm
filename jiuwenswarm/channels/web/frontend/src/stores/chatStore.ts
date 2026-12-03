import { withArtifactReferences } from '../features/humanMemberDeliveries';
/**
 * 聊天状态管理（多 session 版本）
 *
 * 所有对话运行态按 session 隔离存储在 runtimes 中。
 * 组件通过 activeSessionId 读取当前会话的运行态。
 */

import { foldEnterpriseStreamText } from '../features/enterpriseStreamText';
import { create } from 'zustand';
import { mergeUniqueMessages, toOwnerTeamMessage } from '../components/ChatPanel/teamEventUtils';
import { subscribeWithSelector } from 'zustand/middleware';
import {
  Message,
  OutputOrder,
  ToolCall,
  ToolResult,
  ToolExecution,
  ToolExecutionStatus,
  AutoReviewerMetadata,
  InterruptResultPayload,
  AskUserQuestionPayload,
  EvolutionStatusPayload,
  UsageSummary,
  FileDownloadItem,
  ContextCompressionRuntime,
  ContextCompressionSummary,
  MoaOperation,
  MoaStatusPayload,
  MediaItem,
} from '../types';
import { useTodoStore } from './todoStore';
import {
  findActiveTeamLeaderMessage,
  isTeamLeaderSegment,
  reconcileTeamLeaderHistoryMessage,
  retainLiveTeamLeaderSegments,
} from '../features/teamLeaderMessages';
import {
  mergeReviewerProgress,
  mergeToolResultProgress,
  shouldDropToolResult,
} from './toolResultLifecycle';
import { mergeFileDownloadItems } from '../utils/fileDownloadDedup';
import { canMessageHostFileItems } from '../features/chatFileAttachment';
import { parseTimestampToMs } from '../utils/timestamp';
import { areSteerImagesReady } from '../features/sessionInputMedia';
import {
  consumePendingQuestion as consumeQueuedQuestion,
  clearPermissionQuestions as clearQueuedPermissionQuestions,
  dropAnsweredAskUserQuestions,
  enqueuePendingQuestions,
  isAnsweredAskUserQuestion,
  isQuestionAnswered,
  markQuestionsAnswered as markQueuedQuestionsAnswered,
} from './pendingQuestionQueue';

const TOOL_TIMEOUT_MS = 12_000_000;
const EVOLUTION_STATUS_END_VISIBLE_MS = 3_000;

// A live or already-answered interaction supersedes only its own unanswered echo.
// Keep this at store ingress so restore, pagination, and late snapshots agree.
function omitLiveQuestionHistory(
  sessionId: string,
  messages: Message[],
  pendingQuestions: readonly AskUserQuestionPayload[],
): Message[] {
  const pendingIds = new Set(pendingQuestions.map((question) => question.request_id));
  const filtered = messages.filter((message) => {
    const question = message.unansweredQuestion;
    if (!question) return true;
    return !pendingIds.has(question.requestId) && !isQuestionAnswered(sessionId, question.requestId);
  });
  return filtered.length === messages.length ? messages : filtered;
}

/**
 * 会话视图键。
 *
 * 一个 session 可以同时挂多个 team（后端 TeamRuntimePool 以 team_name 为键、按
 * current_session_id 归属）。左栏对话要「切 team 就换一条思考过程」，那 messages /
 * reasoningSegments / 流的中间态就不能只按 session 存一份——那样所有 team 的流会
 * 汇进同一条对话，切换时看到的是同一段内容。
 *
 * 所以运行态按 conversationKey 存：`sessionId` 是这一轮的主视图（也是老数据的键，
 * 不传 teamId 时行为与改造前完全一致），`sessionId::teamId` 是某个 team 自己的视图。
 * 两边都是完整的 ChatRuntime，各自独立累积流、推理段和工具执行。
 */
const CONVERSATION_KEY_SEPARATOR = '::';

export function conversationKey(sessionId: string, teamId?: string | null): string {
  const team = typeof teamId === 'string' ? teamId.trim() : '';
  if (!team) return sessionId;
  return `${sessionId}${CONVERSATION_KEY_SEPARATOR}${team}`;
}

/** 从会话视图键拆回 (sessionId, teamId)；主视图的 teamId 为 null。 */
export function parseConversationKey(key: string): { sessionId: string; teamId: string | null } {
  const index = key.indexOf(CONVERSATION_KEY_SEPARATOR);
  if (index < 0) return { sessionId: key, teamId: null };
  return {
    sessionId: key.slice(0, index),
    teamId: key.slice(index + CONVERSATION_KEY_SEPARATOR.length) || null,
  };
}

/** 会话视图键是否属于某个 session（含它名下的所有 team 视图）。 */
export function isConversationKeyOfSession(key: string, sessionId: string): boolean {
  return key === sessionId || key.startsWith(`${sessionId}${CONVERSATION_KEY_SEPARATOR}`);
}

let reasoningSegmentSeq = 0;

function createReasoningSegmentId(): string {
  reasoningSegmentSeq += 1;
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `rsn-${crypto.randomUUID()}`;
  }
  return `rsn-${Date.now()}-${reasoningSegmentSeq}-${Math.random().toString(36).slice(2, 10)}`;
}

function computeTimeoutAt(baseIso: string): string {
  return new Date(Date.parse(baseIso) + TOOL_TIMEOUT_MS).toISOString();
}

function resolveExecutionStatus(result: ToolResult): ToolExecutionStatus {
  if (result.pending) {
    return 'pending';
  }
  if (result.timedOut) {
    return 'timeout';
  }
  return result.success ? 'completed' : 'error';
}

type TaskInputStatus = 'queued' | 'sending' | 'failed' | 'unknown';

export interface TaskInputReceipt {
  taskId: string;
  content: string;
  mediaItems?: MediaItem[];
  requestId?: string;
  status: 'sending' | 'accepted' | 'failed' | 'unknown';
  error?: string;
  errorCode?: string;
  timestamp: string;
  supplementalInput: NonNullable<Message['supplementalInput']>;
}

interface TaskItem {
  id: string;
  content: string;
  timestamp: number;
  status: TaskInputStatus;
  requestId?: string;
  error?: string;
  /** Persisted attachments (images/documents, incl. PDF); dispatched with the message when the queued task is sent */
  mediaItems?: MediaItem[];
}

export interface QueuedSessionMessage {
  messageId: string;
  sourceSessionId: string;
  sourceTitle: string;
  content: string;
}

export interface QueuedSessionMessageSnapshot {
  generation: number;
  previous: QueuedSessionMessage[];
}

export interface A4PAuthorizationRequest {
  originalActions?: Record<string, unknown>[];
  preparedActionIndexes?: number[];
  replacesRequestId?: string | null;
  repreparing?: boolean;
  requestId: string;
  kind: string;
  mandate: Record<string, unknown>;
  signingOptions: Record<string, unknown>;
  uiContext?: Record<string, unknown>;
  sessionId?: string;
}

export interface HistoryPagerMeta {
  nextCursor: string | null;
  hasMore: boolean;
  snapshotId: string | null;
  snapshotEnd: number;
  loadedBatchSeq: number;
  publishedBatchSeq: number;
  historyComplete: boolean;
}

/**
 * 单个 session 的对话运行态。
 * 原全局字段全部迁移到这里，按 session 隔离。
 */
export interface ReasoningSegment {
  outputOrder?: OutputOrder;
  id: string;
  text: string;
  startedAt: number;
  closed: boolean;
  /** 当前流式 reasoning 所属的 Web 单 Agent 专家。 */
  agentTemplateName?: string;
  /** 最近一个 delta 到达时刻；即使 final 丢失，耗时终点也能落在最后一个真实帧。 */
  updatedAt?: number;
  /** 收尾时刻；用于延迟折进 streak。历史可省略。 */
  closedAt?: number;
  /** 仅用于大历史渐进发布；实时思考没有该标记。 */
  historyBatchSeq?: number;
}

export interface ChatRuntime {
  messages: Message[];
  /** Aggregate busy state; foreground and organization lifecycles update their own flags. */
  isProcessing: boolean;
  foregroundIsProcessing: boolean;
  turnRevision: number;
  /** Counts non-replayed idle updates, including those arriving after a segment final. */
  processingEndRevision: number;
  organizationIsProcessing: boolean;
  activeExecutionId: string | null;
  executionError: string | null;
  /** The Team session's bound AgentGroup was deleted or uninstalled. */
  agentGroupUnavailable: boolean;
  isThinking: boolean;
  isLoadingHistory: boolean;
  historyPagerMeta: HistoryPagerMeta | null;
  evolutionStatus: EvolutionStatusPayload | null;
  isPaused: boolean;
  pausedTask: string | null;
  interruptResult: InterruptResultPayload | null;
  switchingMode: boolean;
  /**
   * An in-place `mode.set` for this Session is waiting for its outcome. Prompts
   * wait in `taskQueue` and nothing leaves the queue until it settles, so a
   * prompt cannot reach the server before the switch the user made first.
   * Only the commit that set it clears it; runtime resets keep it.
   */
  modeSwitchPending: boolean;
  isNewSession: boolean;
  currentStreamContent: string;
  currentStreamId: string | null;
  /** Latest complete public final, before message-segment deduplication. */
  lastFinalReply: { content: string; userMessageId: string | null; requestId?: string } | null;
  outputPhaseId?: string;
  /** 本轮是否已按工具边界分段（chat.final 去重）。 */
  assistantStreamSplit: boolean;
  reasoningSegments: ReasoningSegment[];
  /** 已接受补充输入；仅在下一条 reasoning 真正到达时分段。 */
  reasoningInputBoundaryPending: boolean;
  /** 「思考中」耗时锚点：仅在可见文字产出时前移。 */
  thinkingAnchorAt: number;
  messageRenderKeySeq: number;
  /** 最近一次 chat.error 的错误信息，用于会话列表展示异常标记 */
  error: string | null;
  streamBuffers: Map<string, string>;
  toolExecutions: Map<string, ToolExecution>;
  toolExecutionOrder: string[];
  orphanResults: Map<string, ToolResult>;
  contextCompressionRuntime?: ContextCompressionRuntime;
  contextCompressionSummary?: ContextCompressionSummary;
  moaOperations: Record<string, MoaOperation>;
  moaStatusClosed: boolean;
  toolMetrics: {
    toolCallDedupDropped: number;
    toolResultDedupDropped: number;
  };
  taskQueue: TaskItem[];
  queuedSessionMessages: QueuedSessionMessage[];
  canContinueQueuedSessionMessages: boolean;
  queuedSessionMessageSnapshotGeneration: number;
  /** A mailbox item cannot return to queued after it starts. */
  settledQueuedSessionMessageIds: Set<string>;
  /** Keep request ownership even after a receipt is dismissed, to isolate late ACK/errors. */
  taskInputRequests: Record<string, { taskId: string; content: string; delivery?: 'chat' }>;
  /** Message-level feedback survives removal from the executable queue. */
  taskInputReceipts: Record<string, TaskInputReceipt>;
  queuePaused: boolean;
  pendingQuestions: AskUserQuestionPayload[];
  pendingA4PAuthorization: A4PAuthorizationRequest | null;
  retiredA4PRequestIds?: string[];
  /**
   * 忙碌时设目标：用户气泡暂存在此（界面不立刻显示）；
   * 空 chat.final / processing 结束再正式入 messages。
   */
  pendingGoalObjectiveBubble: { content: string; timestamp: string } | null;
  inputValue: string;
  inputSkillPositions: { name: string; offset: number }[];
  /** evolutionStatus 自动清除定时器，按 session 隔离 */
  evolutionStatusClearTimer: ReturnType<typeof setTimeout> | null;
  /** interruptResult 自动清除定时器，按 session 隔离 */
  interruptResultClearTimer: ReturnType<typeof setTimeout> | null;
  /**
   * Epoch of the last authoritative settlement (pause/cancel, lifecycle stop,
   * Goal stream terminal, or completed live round) for this turn. While set,
   * a lagging runtime snapshot or synthetic recovery event must not relight foreground
   * processing; the next real processing_status(true), Goal command, or user
   * send clears it.
   */
  interruptSettledEpoch: number | null;
  /** Successful input stops are retained across later sends for draft restoration guards. */
  sendStopRevision: number;
}

// Runtime recreation must also invalidate callbacks captured before a stop.
let sendStopSequence = 0;

function createEmptyRuntime(): ChatRuntime {
  return {
    messages: [],
    isProcessing: false,
    foregroundIsProcessing: false,
    turnRevision: 0,
    processingEndRevision: 0,
    organizationIsProcessing: false,
    activeExecutionId: null,
    executionError: null,
    agentGroupUnavailable: false,
    isThinking: false,
    isLoadingHistory: false,
    historyPagerMeta: null,
    evolutionStatus: null,
    isPaused: false,
    pausedTask: null,
    interruptResult: null,
    interruptSettledEpoch: null,
    sendStopRevision: ++sendStopSequence,
    switchingMode: false,
    modeSwitchPending: false,
    isNewSession: false,
    currentStreamContent: '',
    currentStreamId: null,
    lastFinalReply: null,
    assistantStreamSplit: false,
    reasoningSegments: [],
    reasoningInputBoundaryPending: false,
    thinkingAnchorAt: Date.now(),
    messageRenderKeySeq: 0,
    error: null,
    streamBuffers: new Map(),
    toolExecutions: new Map(),
    toolExecutionOrder: [],
    orphanResults: new Map(),
    contextCompressionRuntime: undefined,
    contextCompressionSummary: undefined,
    moaOperations: {},
    moaStatusClosed: true,
    toolMetrics: {
      toolCallDedupDropped: 0,
      toolResultDedupDropped: 0,
    },
    taskQueue: [],
    queuedSessionMessages: [],
    canContinueQueuedSessionMessages: false,
    queuedSessionMessageSnapshotGeneration: 0,
    settledQueuedSessionMessageIds: new Set(),
    taskInputRequests: {},
    taskInputReceipts: {},
    queuePaused: false,
    pendingQuestions: [],
    pendingA4PAuthorization: null,
    pendingGoalObjectiveBubble: null as ChatRuntime['pendingGoalObjectiveBubble'],
    inputValue: '',
    inputSkillPositions: [],
    evolutionStatusClearTimer: null,
    interruptResultClearTimer: null,
  };
}

function assignMessageRenderKeys(
  runtime: ChatRuntime,
  messages: Message[]
): { messages: Message[]; messageRenderKeySeq: number } {
  let messageRenderKeySeq = runtime.messageRenderKeySeq;
  return {
    messages: messages.map((rawMessage) => {
      const message = withArtifactReferences(rawMessage);
      if (message.renderKey) {
        return message;
      }
      messageRenderKeySeq += 1;
      return {
        ...message,
        renderKey: `message-${messageRenderKeySeq}`,
      };
    }),
    messageRenderKeySeq,
  };
}

function requestOutputContext(messages: readonly Message[], requestId: string) {
  const isIndependent = (message: Message) => Boolean(message.automation || message.crossSession);
  const inputIndex = messages.findIndex((message) => message.role === 'user' && !isIndependent(message) &&
    (message.inputRequestId === requestId || message.outputOrder?.requestId === requestId));
  const nextInput = messages.findIndex((message, index) =>
    index > inputIndex && message.role === 'user' && !message.supplementalInput && !isIndependent(message));
  const end = nextInput < 0 ? messages.length : nextInput;
  const ownsOutput = (message: Message, index: number) => {
    if (isIndependent(message)) return false;
    if (message.role !== 'assistant' && !message.id.startsWith('team-leader-')) return false;
    const owner = message.outputOrder?.requestId || message.teamStream?.requestId;
    return owner ? owner === requestId : inputIndex >= 0 && index > inputIndex && index < end;
  };
  return { inputIndex, end, ownsOutput };
}

interface ChatState {
  runtimes: Record<string, ChatRuntime>;
  activeSessionId: string | null;
  /** Gateway broadcasts this status without a session id, so it is intentionally app-wide. */
  globalTaskRunning: boolean;

  ensureRuntime: (sessionId: string) => ChatRuntime;
  getRuntime: (sessionId: string | null) => ChatRuntime | undefined;
  setActiveSessionId: (sessionId: string | null) => void;
  /**
   * 取某个 team 视图的运行态。teamId 为空时退回主视图，因此调用方不必先判空。
   * 视图不存在时返回 undefined（不隐式创建，避免读操作产生副作用）。
   * 当前选中 team 由 teamSelectorStore.selectedTeamId 决定，不在此 store 再存一份。
   */
  getTeamRuntime: (sessionId: string | null, teamId: string | null | undefined) => ChatRuntime | undefined;
  /** 取得（必要时创建）某个 team 视图的运行态，供事件写入路径使用。 */
  ensureTeamRuntime: (sessionId: string, teamId: string | null | undefined) => ChatRuntime;
  setGlobalTaskRunning: (running: boolean) => void;
  removeRuntime: (sessionId: string) => void;

  addMessage: (sessionId: string, message: Message) => void;
  replaceHistoryMessages: (sessionId: string, messages: Message[], retainLiveTeamSegments?: boolean) => void;
  updateMessage: (sessionId: string, id: string, updates: Partial<Message>) => void;
  setLastFinalReply: (sessionId: string, content: string, requestId?: string) => void;
  appendStreamContent: (sessionId: string, content: string, streamKey?: string) => void;
  appendReasoning: (
    sessionId: string,
    content: string,
    options?: { atMs?: number; agentTemplateName?: string; outputOrder?: OutputOrder },
  ) => void;
  closeReasoning: (sessionId: string, options?: { atMs?: number }) => void;
  restoreReasoningSegments: (
    sessionId: string,
    items: {
      id?: string;
      outputOrder?: OutputOrder;
      at: string;
      text: string;
      agentTemplateName?: string;
      updatedAt?: number;
      historyBatchSeq?: number;
    }[],
  ) => void;
  startStreaming: (sessionId: string, messageId: string, streamKey?: string) => void;
  stopStreaming: (sessionId: string, streamKey?: string) => void;
  finalizeStreamSegment: (sessionId: string, streamKey?: string) => void;
  finalizeTeamLeaderSegment: (sessionId: string, requestId?: string) => void;
  getRequestOutputMessages: (sessionId: string, requestId: string) => Message[];
  appendRequestOutputDelta: (
    sessionId: string,
    requestId: string,
    delta: Pick<Message, 'id' | 'content' | 'timestamp' | 'outputOrder' | 'agentTemplateName'>,
    streamId?: string,
  ) => string | undefined;
  finalizeRequestOutput: (
    sessionId: string,
    requestId: string,
    options?: {
      content?: string;
      finalId?: string;
      timestampIso?: string;
      outputOrder?: OutputOrder;
      kind?: 'agent' | 'team';
      segmentId?: string;
      append?: boolean;
      replaceTurn?: boolean;
      error?: string;
    },
  ) => void;
  clearStreamSplit: (sessionId: string) => void;
  collapseTurnFinal: (
    sessionId: string,
    opts: {
      kind: 'agent' | 'team';
      content: string;
      finalId: string;
      timestampIso: string;
      agentTemplateName?: string;
    }
  ) => void;
  bumpThinkingAnchor: (sessionId: string) => void;
  setExecutionError: (sessionId: string, error: string | null) => void;
  setAgentGroupUnavailable: (sessionId: string, unavailable: boolean) => void;
  setProcessing: (
    sessionId: string,
    status: boolean,
    options?: { newTurn?: boolean; fromLiveStatus?: boolean },
  ) => void;
  setOrganizationProcessing: (sessionId: string, status: boolean) => void;
  setActiveExecutionId: (sessionId: string, executionId: string) => void;
  setThinking: (sessionId: string, status: boolean) => void;
  setLoadingHistory: (sessionId: string, status: boolean) => void;
  setHistoryPagerMeta: (sessionId: string, meta: HistoryPagerMeta | null) => void;
  setEvolutionStatus: (sessionId: string, status: EvolutionStatusPayload | null) => void;
  setPaused: (sessionId: string, paused: boolean, task?: string | null) => void;
  setQueuePaused: (sessionId: string, paused: boolean) => void;
  setCanContinueQueuedSessionMessages: (sessionId: string, canContinue: boolean) => void;
  upsertQueuedSessionMessage: (sessionId: string, message: QueuedSessionMessage) => void;
  removeQueuedSessionMessage: (sessionId: string, messageId: string) => void;
  beginQueuedSessionMessageSnapshot: (sessionId: string) => QueuedSessionMessageSnapshot;
  reconcileQueuedSessionMessageSnapshot: (
    sessionId: string,
    snapshot: QueuedSessionMessageSnapshot,
    messages: QueuedSessionMessage[]
  ) => void;
  setInterruptResult: (sessionId: string, result: InterruptResultPayload | null) => void;
  markInterruptSettled: (sessionId: string) => void;
  advanceSendStopRevision: (sessionId: string) => void;
  clearInterruptSettled: (sessionId: string) => void;
  /**
   * 会话生命周期动作（归档/删除）已停掉本轮：后端不会补发终态线帧，
   * 需要在前端显式收尾，否则恢复会话后会一直显示执行中。
   */
  settleLifecycleStoppedSession: (sessionId: string) => void;
  setSwitchingMode: (sessionId: string, switching: boolean) => void;
  setModeSwitchPending: (sessionId: string, pending: boolean) => void;
  setNewSession: (sessionId: string, isNew: boolean) => void;
  addToolCall: (
    sessionId: string,
    toolCall: ToolCall,
    options?: {
      startedAt?: string;
      requestId?: string;
      agentTemplateName?: string;
      historyBatchSeq?: number;
    },
  ) => void;
  updateToolProgress: (sessionId: string, toolCallId: string, progress: Partial<ToolResult>) => void;
  updateToolReviewer: (sessionId: string, toolCallId: string, reviewer: AutoReviewerMetadata) => void;
  addToolResult: (sessionId: string, toolResult: ToolResult, options?: { updatedAt?: string }) => void;
  markTimedOutExecutions: (sessionId: string) => void;
  /** 历史回放常只有 tool_call、无 tool_result：把仍 pending 的工具按 startedAt 结算，避免超时巡检用 now 污染耗时 */
  settleHistoricalToolExecutions: (sessionId: string) => void;
  clearMessages: (sessionId: string) => void;
  clearCurrentTurnData: (sessionId: string, requestId?: string) => void;
  prependMessages: (sessionId: string, olderFirst: Message[]) => void;
  addToTaskQueue: (sessionId: string, content: string, mediaItems?: MediaItem[]) => void;
  claimQueuedTask: (sessionId: string, taskId?: string) => TaskItem | undefined;
  claimTaskInput: (sessionId: string, taskId: string) => TaskItem | undefined;
  bindTaskInputRequest: (sessionId: string, taskId: string, requestId: string) => void;
  settleTaskInput: (
    sessionId: string,
    taskId: string,
    requestId: string | undefined,
    status: 'accepted' | 'failed' | 'unknown',
    error?: string,
    errorCode?: string,
    delivery?: 'chat' | 'stream',
  ) => void;
  setOutputPhase: (sessionId: string, phaseId: string) => void;
  clearTaskQueue: (sessionId: string) => void;
  removeFromTaskQueue: (sessionId: string, id: string) => void;
  reorderTaskQueue: (sessionId: string, fromIndex: number, toIndex: number) => void;
  enqueuePendingQuestion: (sessionId: string, question: AskUserQuestionPayload) => void;
  consumePendingQuestion: (sessionId: string, question: AskUserQuestionPayload) => void;
  /** 登记已答的 ask_user request_id，并移除队列中对应的过期问题。 */
  markQuestionsAnswered: (sessionId: string, requestIds: Iterable<string>) => void;
  clearPendingQuestions: (sessionId: string) => void;
  setPendingA4PAuthorization: (
    sessionId: string,
    request: A4PAuthorizationRequest | null,
    terminatedRequestId?: string,
  ) => void;
  setPendingGoalObjectiveBubble: (sessionId: string, content: string | null) => void;
  flushPendingGoalObjectiveBubble: (sessionId: string) => void;
  queueOrAddGoalObjectiveMessage: (sessionId: string, content: string) => void;
  clearPermissionQuestions: (sessionId: string) => void;
  setInputValue: (sessionId: string, value: string, skillPositions?: { name: string; offset: number }[]) => void;
  setSessionError: (sessionId: string, error: string | null) => void;
  setUsageSummary: (sessionId: string, messageId: string, usage: UsageSummary) => void;
  addFileItems: (
    sessionId: string,
    files: FileDownloadItem[],
    options?: { timestampIso?: string }
  ) => void;
  setContextCompressionStatus: (
    sessionId: string,
    runtime?: ContextCompressionRuntime,
    summary?: ContextCompressionSummary
  ) => void;
  updateMoaStatus: (sessionId: string, payload: MoaStatusPayload) => void;
  clearMoaStatus: (sessionId: string) => void;
}

export const useChatStore = create<ChatState>()(subscribeWithSelector((set, get) => ({
  runtimes: {},
  activeSessionId: null,
  globalTaskRunning: false,

  ensureRuntime: (sessionId) => {
    const existing = get().runtimes[sessionId];
    if (existing) return existing;
    const runtime = createEmptyRuntime();
    set((state) => ({
      runtimes: { ...state.runtimes, [sessionId]: runtime },
    }));
    return runtime;
  },

  getRuntime: (sessionId) => {
    if (!sessionId) return undefined;
    // 只认主视图。未迁移的读点（会话列表、历史分页、导出等）拿到的仍是改造前那一份，
    // 所以切 team 不会让它们读到别的视图。要看 team 视图的调用方走 getTeamRuntime。
    return get().runtimes[sessionId];
  },

  setOutputPhase: (sessionId, phaseId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return { runtimes: { ...state.runtimes, [sessionId]: { ...runtime, outputPhaseId: phaseId } } };
    });
  },
  /**
   * 某个 team 视图的运行态；teamId 为空时退回主视图。
   *
   * 这里**不**回退到主视图的另一层含义：team 视图尚未建立（还没收到这个 team 的
   * 任何一帧）时返回 undefined，让调用方用 `?? []` 之类的默认值渲染空对话，而不是
   * 把主视图的内容借过来——后者正是「切了 team 但看到同一段对话」的来源。
   */
  getTeamRuntime: (sessionId, teamId) => {
    if (!sessionId) return undefined;
    const key = conversationKey(sessionId, teamId);
    return get().runtimes[key];
  },

  ensureTeamRuntime: (sessionId, teamId) => {
    const key = conversationKey(sessionId, teamId);
    const existing = get().runtimes[key];
    if (existing) return existing;
    const runtime = createEmptyRuntime();
    set((state) => ({
      runtimes: { ...state.runtimes, [key]: runtime },
    }));
    return runtime;
  },

  setActiveSessionId: (sessionId) => {
    set({ activeSessionId: sessionId });
  },

  setGlobalTaskRunning: (running) => {
    set({ globalTaskRunning: running });
  },

  removeRuntime: (sessionId) => {
    set((state) => {
      // 连同这个 session 名下所有 team 视图一起清掉，否则删会话后 team 视图会
      // 留在 runtimes 里变成孤儿（键前缀匹配，主视图 key 恰好等于 sessionId）。
      const next: Record<string, ChatRuntime> = {};
      for (const [key, runtime] of Object.entries(state.runtimes)) {
        if (!isConversationKeyOfSession(key, sessionId)) {
          next[key] = runtime;
          continue;
        }
        if (runtime.evolutionStatusClearTimer) clearTimeout(runtime.evolutionStatusClearTimer);
        if (runtime.interruptResultClearTimer) clearTimeout(runtime.interruptResultClearTimer);
      }
      return {
        runtimes: next,
        activeSessionId: state.activeSessionId === sessionId ? null : state.activeSessionId,
      };
    });
  },

  addMessage: (sessionId, message) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const { messages, messageRenderKeySeq } = assignMessageRenderKeys(runtime, [message]);
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            messages: [...runtime.messages, ...messages],
            messageRenderKeySeq,
            ...(message.role === 'user'
              ? {
                  assistantStreamSplit: false,
                  // 上一轮被中断（暂停/停止）时思考段可能永远等不到 closeReasoning；
                  // 新一轮开始只把它冻结收尾，不能整段丢弃——否则上一轮思考块连同头像
                  // 会凭空消失（刷新后历史又能恢复）。closedAt 落在最后一个真实 delta 帧。
                  reasoningSegments: runtime.reasoningSegments.map((segment) =>
                    segment.closed
                      ? segment
                      : { ...segment, closed: true, closedAt: segment.updatedAt ?? Date.now() }
                  ),
                }
              : {}),
          },  
        },
      };
    });
  },

  setLastFinalReply: (sessionId, content, requestId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const inputs = runtime.messages.filter((message) => message.role === 'user');
      const lastInput = inputs.at(-1);
      const user = requestId
        ? inputs.find((message) => message.inputRequestId === requestId || message.outputOrder?.requestId === requestId)
        : lastInput?.inputRequestId === undefined ? lastInput : undefined;
      const previousInput = inputs.find((message) => message.id === runtime.lastFinalReply?.userMessageId);
      if (user && previousInput && inputs.indexOf(user) < inputs.indexOf(previousInput)) return state;
      return { runtimes: { ...state.runtimes, [sessionId]: {
        ...runtime, lastFinalReply: content ? { content, userMessageId: user?.id ?? null, requestId } : null,
      } } };
    });
  },

  replaceHistoryMessages: (sessionId, messages, retainLiveTeamSegments = false) => {
    if (!sessionId.includes(CONVERSATION_KEY_SEPARATOR)) {
      const teams = new Map<string, Message[]>();
      for (const message of messages) {
        if (!message.teamId) continue;
        const group = teams.get(message.teamId) ?? [];
        group.push(message);
        teams.set(message.teamId, group);
      }
      for (const [teamId, history] of teams) {
        useChatStore.getState().ensureTeamRuntime(sessionId, teamId);
        useChatStore.getState().replaceHistoryMessages(conversationKey(sessionId, teamId), history, retainLiveTeamSegments);
      }
      messages = messages.flatMap((message) => {
        if (!message.teamId) return [message];
        const ownerMessage = toOwnerTeamMessage(message);
        return ownerMessage ? [ownerMessage] : [];
      });
    }
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      if (runtime.evolutionStatusClearTimer) {
        clearTimeout(runtime.evolutionStatusClearTimer);
      }
      const assigned = assignMessageRenderKeys(
        runtime,
        omitLiveQuestionHistory(
          sessionId,
          retainLiveTeamSegments ? retainLiveTeamLeaderSegments(messages, runtime.messages) : messages,
          runtime.pendingQuestions,
        ),
      );
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            messages: assigned.messages,
            messageRenderKeySeq: assigned.messageRenderKeySeq,
            currentStreamContent: '',
            currentStreamId: null,
            assistantStreamSplit: false,
            reasoningSegments: [],
            streamBuffers: new Map(),
            evolutionStatus: null,
            evolutionStatusClearTimer: null,
            isPaused: false,
            pausedTask: null,
            interruptResult: null,
            switchingMode: false,
            toolExecutions: new Map(),
            toolExecutionOrder: [],
            orphanResults: new Map(),
            contextCompressionRuntime: undefined,
            contextCompressionSummary: undefined,
            ...(!runtime.isProcessing ? { moaOperations: {} } : {}),
            toolMetrics: {
              toolCallDedupDropped: 0,
              toolResultDedupDropped: 0,
            },
            taskQueue: [],
            // pendingQuestions 是后端通过 chat.ask_user_question 实时推送的交互状态，
            // 不属于历史消息范畴。历史恢复只重建消息列表，不应清空 pendingQuestions——
            // 否则切到/切回一个正在等待 ask_user/权限确认的会话时，吸附条会永久消失
            // （后端不会重发 pending question）。仅在新会话首次创建时由 clearMessages 清空。
            pendingGoalObjectiveBubble: null,
          },
        },
      };
    });
  },

  updateMessage: (sessionId, id, updates) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            messages: runtime.messages.map((msg) =>
              msg.id === id ? withArtifactReferences({ ...msg, ...updates }) : msg
            ),
          },
        },
      };
    });
  },

  appendStreamContent: (sessionId, content, streamKey = 'default') => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime || !runtime.currentStreamId) return state;

      const existingBuffer = runtime.streamBuffers.get(streamKey) || '';
      const nextContent = foldEnterpriseStreamText(existingBuffer, content);

      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            currentStreamContent: nextContent,
            streamBuffers: new Map(runtime.streamBuffers).set(streamKey, nextContent),
            messages: runtime.messages.map((msg) =>
              msg.id === runtime.currentStreamId
                ? { ...msg, content: nextContent }
                : msg
            ),
          },
        },
      };
    });
  },

  appendReasoning: (sessionId, content, options) => {
    if (!content) return;
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const segments = runtime.reasoningSegments;
      const last = segments[segments.length - 1];
      const atMs =
        typeof options?.atMs === 'number' && Number.isFinite(options.atMs)
          ? options.atMs
          : Date.now();
      let next: ReasoningSegment[];
      if (last && !last.closed && !runtime.reasoningInputBoundaryPending) {
        // 每个 delta 都推进 updatedAt，使耗时终点不依赖 closeReasoning 收尾事件
        next = segments.slice(0, -1).concat({
          ...last,
          text: last.text + content,
          updatedAt: atMs,
          ...(options?.agentTemplateName && !last.agentTemplateName
            ? { agentTemplateName: options.agentTemplateName }
            : {}),
        });
      } else {
        const settledSegments =
          last && !last.closed && runtime.reasoningInputBoundaryPending
            ? segments.slice(0, -1).concat({
                ...last,
                closed: true,
                closedAt: atMs,
              })
            : segments;
        next = settledSegments.concat({
          outputOrder: options?.outputOrder,
          id: createReasoningSegmentId(),
          text: content,
          startedAt: atMs,
          updatedAt: atMs,
          closed: false,
          ...(options?.agentTemplateName ? { agentTemplateName: options.agentTemplateName } : {}),
        });
      }
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            reasoningSegments: next,
            reasoningInputBoundaryPending: false,
          },
        },
      };
    });
  },

  closeReasoning: (sessionId, options) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const segments = runtime.reasoningSegments;
      const last = segments[segments.length - 1];
      if (!last || last.closed) {
        if (!runtime.reasoningInputBoundaryPending) return state;
        return {
          runtimes: {
            ...state.runtimes,
            [sessionId]: { ...runtime, reasoningInputBoundaryPending: false },
          },
        };
      }
      const atMs =
        typeof options?.atMs === 'number' && Number.isFinite(options.atMs)
          ? options.atMs
          : Date.now();
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            reasoningSegments: segments.slice(0, -1).concat({
              ...last,
              closed: true,
              closedAt: atMs,
              updatedAt: atMs,
            }),
            reasoningInputBoundaryPending: false,
          },
        },
      };
    });
  },

  restoreReasoningSegments: (sessionId, items) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const segments: ReasoningSegment[] = [];
      const seen = new Set<string>();
      items.forEach((item, index) => {
        const text = item.text?.trim();
        const identity = item.outputOrder ? `${item.outputOrder.requestId}:${item.outputOrder.sequence}` : text;
        if (!text || seen.has(identity)) return;
        seen.add(identity);
        const parsed = parseTimestampToMs(item.at);
        // 历史里思考与同一步 final/tool_call 共用落盘时间；减 1ms 仅补齐缺失的独立时间戳，
        // 使时间线能分出「先思考、后动作」，不做跨步骤重排。
        // 解析失败时跳过该段，勿用 index 当 epoch（会让 startMs≈0，耗时爆炸）
        if (!Number.isFinite(parsed)) {
          return;
        }
        const startedAt = parsed - 1;
        // updatedAt 取落盘的 reasoning_updated_at（末帧时刻）；缺失/非法时回退 startedAt，
        // 使异常结束的耗时终点也能落在最后一个真实帧。
        const replayUpdatedAt = parseTimestampToMs(item.updatedAt);
        const updatedAt =
          Number.isFinite(replayUpdatedAt) && replayUpdatedAt > 1_000_000_000_000
            ? replayUpdatedAt
            : startedAt;
        segments.push({
          id: item.id ?? `hist-rsn-${sessionId}-${index}-${createReasoningSegmentId()}`,
          text,
          outputOrder: item.outputOrder,
          startedAt,
          closed: true,
          ...(item.agentTemplateName ? { agentTemplateName: item.agentTemplateName } : {}),
          // 历史已结束：closedAt 用 startedAt，立刻 settled，且比魔法 0 更可解释。
          closedAt: startedAt,
          updatedAt,
          historyBatchSeq: item.historyBatchSeq,
        });
      });
      segments.sort((a, b) => a.startedAt - b.startedAt);
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, reasoningSegments: segments },
        },
      };
    });
  },

  startStreaming: (sessionId, messageId, streamKey = 'default') => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            currentStreamId: messageId,
            currentStreamContent: '',
            streamBuffers: new Map(runtime.streamBuffers).set(streamKey, ''),
          },
        },
      };
    });
  },

  stopStreaming: (sessionId, streamKey = 'default') => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime || !runtime.currentStreamId) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            messages: runtime.messages.map((msg) =>
              msg.id === runtime.currentStreamId ? { ...msg, isStreaming: false } : msg
            ),
            currentStreamId: null,
            currentStreamContent: '',
            streamBuffers: new Map(runtime.streamBuffers).set(streamKey, ''),
          },
        },
      };
    });
  },

  finalizeStreamSegment: (sessionId, streamKey = 'default') => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime || !runtime.currentStreamId) return state;
      const streamingMessage = runtime.messages.find(
        (msg) => msg.id === runtime.currentStreamId
      );
      const hasVisibleText = Boolean(streamingMessage?.content?.trim());
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            messages: runtime.messages.map((msg) =>
              msg.id === runtime.currentStreamId ? { ...msg, isStreaming: false } : msg
            ),
            currentStreamId: null,
            currentStreamContent: '',
            assistantStreamSplit: runtime.assistantStreamSplit || hasVisibleText,
            streamBuffers: new Map(runtime.streamBuffers).set(streamKey, ''),
          },
        },
      };
    });
  },

  finalizeTeamLeaderSegment: (sessionId, requestId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const target = findActiveTeamLeaderMessage(runtime.messages, requestId);
      if (!target) return state;
      const targetId = target.id;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            messages: runtime.messages.map((msg): Message => msg.id === targetId ? {
              ...msg,
              isStreaming: false,
              teamStream: undefined,
              ...(isTeamLeaderSegment(msg) ? { teamOutput: { ...msg.teamOutput, state: 'closed' } } : {}),
            } : msg),
            assistantStreamSplit: true,
          },
        },
      };
    });
  },

  getRequestOutputMessages: (sessionId, requestId) => {
    const messages = get().runtimes[sessionId]?.messages ?? [];
    return messages.filter(requestOutputContext(messages, requestId).ownsOutput);
  },

  appendRequestOutputDelta: (sessionId, requestId, delta, streamId) => {
    if (!delta.content) return;
    let targetId: string | undefined;
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const { inputIndex, end, ownsOutput } = requestOutputContext(runtime.messages, requestId);
      const target = runtime.messages.find((message, index) =>
        message.id === streamId && message.role === 'assistant' && ownsOutput(message, index));
      if (!target && inputIndex < 0) return state;
      if (target) {
        targetId = target.id;
        return {
          runtimes: {
            ...state.runtimes,
            [sessionId]: {
              ...runtime,
              messages: runtime.messages.map((message) => message.id === target.id
                ? { ...message, content: message.content + delta.content }
                : message),
            },
          },
        };
      }
      targetId = delta.id;
      const assigned = assignMessageRenderKeys(runtime, [{ ...delta, role: 'assistant', isStreaming: false }]);
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            messages: [...runtime.messages.slice(0, end), ...assigned.messages, ...runtime.messages.slice(end)],
            messageRenderKeySeq: assigned.messageRenderKeySeq,
          },
        },
      };
    });
    return targetId;
  },

  finalizeRequestOutput: (sessionId, requestId, options = {}) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const { inputIndex, end, ownsOutput } = requestOutputContext(runtime.messages, requestId);
      const owned = runtime.messages.filter(ownsOutput);
      const target = options.append
        ? undefined
        : options.segmentId ? owned.find((message) => message.id === options.segmentId) : owned[owned.length - 1];
      const hasContent = Boolean(options.content?.trim());
      const displayContent = options.kind === 'team'
        ? `team.leader:${JSON.stringify({ content: options.content, timestamp: Date.parse(options.timestampIso || '') || Date.now() })}`
        : options.content;
      let messages = runtime.messages.map((message, index) => {
        if (index === inputIndex && options.error) return { ...message, turnError: options.error };
        if (!ownsOutput(message, index)) return message;
        return {
          ...message,
          isStreaming: false,
          teamStream: undefined,
          ...(options.timestampIso ? { completedAt: options.timestampIso } : {}),
          ...(hasContent && message.id === target?.id ? { content: displayContent! } : {}),
        };
      });
      if (options.replaceTurn && hasContent && target) {
        const removed = new Set(owned.filter((message) => message.id !== target.id).map((message) => message.id));
        messages = messages.filter((message) => !removed.has(message.id)).map((message) => {
          const streamId = message.supplementalInput?.streamMessageId;
          return streamId && removed.has(streamId)
            ? { ...message, supplementalInput: { ...message.supplementalInput!, streamMessageId: target.id } }
            : message;
        });
      }
      let messageRenderKeySeq = runtime.messageRenderKeySeq;
      if (hasContent && !target && (inputIndex >= 0 || owned.length)) {
        const finalId = options.finalId || `request-final-${requestId}`;
        if (!messages.some((message) => message.id === finalId)) {
          const assigned = assignMessageRenderKeys(runtime, [{
            id: finalId, role: options.kind === 'team' ? 'system' : 'assistant', content: displayContent!,
            timestamp: options.timestampIso || new Date().toISOString(), completedAt: options.timestampIso,
            outputOrder: options.outputOrder, isStreaming: false,
          }]);
          const insertAt = inputIndex >= 0
            ? end : messages.findIndex((message) => message.id === owned[owned.length - 1].id) + 1;
          messages.splice(insertAt, 0, ...assigned.messages);
          messageRenderKeySeq = assigned.messageRenderKeySeq;
        }
      }
      const ownsCursor = owned.some((message) => message.id === runtime.currentStreamId);
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime, messages, messageRenderKeySeq,
            ...(ownsCursor ? {
              currentStreamId: null,
              currentStreamContent: '',
              streamBuffers: new Map(runtime.streamBuffers).set('default', ''),
            } : {}),
          },
        },
      };
    });
  },

  clearStreamSplit: (sessionId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime || !runtime.assistantStreamSplit) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, assistantStreamSplit: false },
        },
      };
    });
  },

  collapseTurnFinal: (sessionId, { kind, content, finalId, timestampIso, agentTemplateName }) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const msgs = runtime.messages;
      let turnStart = 0;
      for (let i = msgs.length - 1; i >= 0; i -= 1) {
        if (msgs[i].role === 'user' && !msgs[i].supplementalInput) {
          turnStart = i + 1;
          break;
        }
      }
      const isTarget = (m: Message) =>
        kind === 'team'
          ? m.role === 'system' && typeof m.id === 'string' && m.id.startsWith('team-leader-')
          : m.role === 'assistant';
      const kept: Message[] = [];
      const removedIds = new Set<string>();
      let removed = 0;
      for (let i = 0; i < msgs.length; i += 1) {
        if (i >= turnStart && isTarget(msgs[i])) {
          removed += 1;
          removedIds.add(msgs[i].id);
          continue;
        }
        kept.push(msgs[i]);
      }
      if (removed === 0) return state;
      const displayContent =
        kind === 'team'
          ? `team.leader:${JSON.stringify({ content, timestamp: Date.parse(timestampIso) || Date.now() })}`
          : content;
      const reboundMessages = kept.map((message) => {
        const streamMessageId = message.supplementalInput?.streamMessageId;
        if (!streamMessageId || !removedIds.has(streamMessageId)) return message;
        return {
          ...message,
          supplementalInput: {
            ...message.supplementalInput!,
            streamMessageId: finalId,
          },
        };
      });
      reboundMessages.push({
        id: finalId,
        role: kind === 'team' ? 'system' : 'assistant',
        content: displayContent,
        timestamp: timestampIso,
        completedAt: timestampIso,
        isStreaming: false,
        ...(kind === 'agent' && agentTemplateName ? { agentTemplateName } : {}),
      });
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            messages: reboundMessages,
            assistantStreamSplit: false,
            currentStreamId: null,
            currentStreamContent: '',
          },
        },
      };
    });
  },

  bumpThinkingAnchor: (sessionId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, thinkingAnchorAt: Date.now() },
        },
      };
    });
  },

  setExecutionError: (sessionId, error) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, executionError: error, ...(error ? { moaOperations: {}, moaStatusClosed: true } : {}) },
        },
      };
    });
  },

  setActiveExecutionId: (sessionId, executionId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime || runtime.activeExecutionId === executionId) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            activeExecutionId: executionId,
            moaStatusClosed: !executionId,
            moaOperations: Object.fromEntries(
              Object.entries(runtime.moaOperations).filter(([, operation]) => operation.executionId === executionId),
            ),
          },
        },
      };
    });
  },

  setAgentGroupUnavailable: (sessionId, unavailable) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime || runtime.agentGroupUnavailable === unavailable) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, agentGroupUnavailable: unavailable },
        },
      };
    });
  },

  setProcessing: (sessionId, status, options) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      // 新一轮开始（false→true）：把「思考中」耗时锚点归到轮次起点。
      const turnStart = status && !runtime.foregroundIsProcessing;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            foregroundIsProcessing: status,
            processingEndRevision: runtime.processingEndRevision + (!status && options?.fromLiveStatus ? 1 : 0),
            ...(status && (turnStart || options?.newTurn) ? { turnRevision: runtime.turnRevision + 1 } : {}),
            isProcessing: status || runtime.organizationIsProcessing,
            ...(!status ? {
              activeExecutionId: null,
              reasoningInputBoundaryPending: false,
            } : {}),
            executionError: status ? null : runtime.executionError,
            ...(status ? { error: null } : {}),
            ...(turnStart ? { thinkingAnchorAt: Date.now() } : {}),
            ...(!status || turnStart ? { moaOperations: {}, moaStatusClosed: !status } : {}),
          },
        },
      };
    });
    // 整轮空闲：把忙碌时暂存的目标用户气泡正式入列（空 final 主路径之外的兜底）
    if (!get().runtimes[sessionId]?.isProcessing) {
      get().flushPendingGoalObjectiveBubble(sessionId);
    }
  },

  setOrganizationProcessing: (sessionId, status) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const isProcessing = status || runtime.foregroundIsProcessing;
      if (runtime.organizationIsProcessing === status && runtime.isProcessing === isProcessing) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, organizationIsProcessing: status, isProcessing },
        },
      };
    });
    if (!get().runtimes[sessionId]?.isProcessing) get().flushPendingGoalObjectiveBubble(sessionId);
  },

  setSessionError: (sessionId, error) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, error },
        },
      };
    });
  },

  setThinking: (sessionId, status) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime || runtime.isThinking === status) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, isThinking: status },
        },
      };
    });
  },

  setLoadingHistory: (sessionId, status) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, isLoadingHistory: status },
        },
      };
    });
  },

  setHistoryPagerMeta: (sessionId, meta) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, historyPagerMeta: meta },
        },
      };
    });
  },

  setEvolutionStatus: (sessionId, status) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      if (runtime.evolutionStatusClearTimer) {
        clearTimeout(runtime.evolutionStatusClearTimer);
      }
      const nextRuntime: ChatRuntime = { ...runtime, evolutionStatus: status };
      if (status?.status === 'end') {
        nextRuntime.evolutionStatusClearTimer = setTimeout(() => {
          set((s) => {
            const r = s.runtimes[sessionId];
            if (!r || r.evolutionStatus !== status) return s;
            return {
              runtimes: {
                ...s.runtimes,
                [sessionId]: { ...r, evolutionStatus: null, evolutionStatusClearTimer: null },
              },
            };
          });
        }, EVOLUTION_STATUS_END_VISIBLE_MS);
      } else {
        nextRuntime.evolutionStatusClearTimer = null;
      }
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: nextRuntime,
        },
      };
    });
  },

  setPaused: (sessionId, paused, task = null) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            isPaused: paused,
            pausedTask: task ?? null,
            ...(paused ? { moaOperations: {}, moaStatusClosed: true } : {}),
          },
        },
      };
    });
  },

  setQueuePaused: (sessionId, paused) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, queuePaused: paused },
        },
      };
    });
  },

  setModeSwitchPending: (sessionId, pending) => {
    set((state) => {
      const existing = state.runtimes[sessionId];
      if (existing ? existing.modeSwitchPending === pending : !pending) return state;
      // A pending switch is recorded even before the Session's runtime exists.
      const runtime = existing ?? createEmptyRuntime();
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, modeSwitchPending: pending },
        },
      };
    });
  },

  setCanContinueQueuedSessionMessages: (sessionId, canContinue) => {
    set((state) => {
      const runtime = state.runtimes[sessionId] ?? createEmptyRuntime();
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, canContinueQueuedSessionMessages: canContinue },
        },
      };
    });
  },

  upsertQueuedSessionMessage: (sessionId, message) => {
    set((state) => {
      const runtime = state.runtimes[sessionId] ?? createEmptyRuntime();
      if (runtime.settledQueuedSessionMessageIds.has(message.messageId)) return state;
      const existing = runtime.queuedSessionMessages.findIndex(
        (item) => item.messageId === message.messageId
      );
      const queuedSessionMessages = [...runtime.queuedSessionMessages];
      if (existing >= 0) queuedSessionMessages[existing] = message;
      else queuedSessionMessages.push(message);
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, queuedSessionMessages },
        },
      };
    });
  },

  removeQueuedSessionMessage: (sessionId, messageId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId] ?? createEmptyRuntime();
      if (runtime.settledQueuedSessionMessageIds.has(messageId)) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            queuedSessionMessages: runtime.queuedSessionMessages.filter(
              (item) => item.messageId !== messageId
            ),
            settledQueuedSessionMessageIds: new Set([...runtime.settledQueuedSessionMessageIds, messageId]),
          },
        },
      };
    });
  },

  beginQueuedSessionMessageSnapshot: (sessionId) => {
    const runtime = get().ensureRuntime(sessionId);
    const snapshot = {
      generation: runtime.queuedSessionMessageSnapshotGeneration + 1,
      previous: runtime.queuedSessionMessages,
    };
    set((state) => ({
      runtimes: {
        ...state.runtimes,
        [sessionId]: {
          ...state.runtimes[sessionId],
          queuedSessionMessageSnapshotGeneration: snapshot.generation,
        },
      },
    }));
    return snapshot;
  },

  reconcileQueuedSessionMessageSnapshot: (sessionId, snapshot, messages) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime || runtime.queuedSessionMessageSnapshotGeneration !== snapshot.generation) return state;
      const queuedSessionMessages = messages.filter(
        (message) => !runtime.settledQueuedSessionMessageIds.has(message.messageId)
      );
      for (const message of runtime.queuedSessionMessages) {
        if (snapshot.previous.includes(message)) continue;
        const existing = queuedSessionMessages.findIndex((item) => item.messageId === message.messageId);
        if (existing >= 0) queuedSessionMessages[existing] = message;
        else queuedSessionMessages.push(message);
      }
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, queuedSessionMessages },
        },
      };
    });
  },

  setInterruptResult: (sessionId, result) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      if (runtime.interruptResultClearTimer) {
        clearTimeout(runtime.interruptResultClearTimer);
      }
      const nextRuntime: ChatRuntime = { ...runtime, interruptResult: result };
      if (result) {
        nextRuntime.interruptResultClearTimer = setTimeout(() => {
          set((s) => {
            const r = s.runtimes[sessionId];
            if (!r || r.interruptResult !== result) return s;
            return {
              runtimes: {
                ...s.runtimes,
                [sessionId]: { ...r, interruptResult: null, interruptResultClearTimer: null },
              },
            };
          });
        }, 3000);
      } else {
        nextRuntime.interruptResultClearTimer = null;
      }
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: nextRuntime,
        },
      };
    });
  },

  markInterruptSettled: (sessionId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, interruptSettledEpoch: Math.max(Date.now(), (runtime.interruptSettledEpoch ?? 0) + 1) },
        },
      };
    });
  },

  advanceSendStopRevision: (sessionId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, sendStopRevision: ++sendStopSequence },
        },
      };
    });
  },

  clearInterruptSettled: (sessionId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime || runtime.interruptSettledEpoch === null) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, interruptSettledEpoch: null },
        },
      };
    });
  },

  settleLifecycleStoppedSession: (sessionId) => {
    // Archive/delete cancel the live turn inside the runtime without emitting
    // the usual terminal frames (chat.processing_status(false) / chat.final).
    // Close the local turn here, otherwise reopening a restored Session in the
    // same page keeps its spinner, stop button and open tool cards running
    // forever (GitCode #6533).
    if (!get().runtimes[sessionId]) return;
    // Keep lagging metadata snapshots from relighting the settled turn; the
    // next real processing_status(true) frame or a new user send clears it.
    get().markInterruptSettled(sessionId);
    get().setPaused(sessionId, false);
    get().setOrganizationProcessing(sessionId, false);
    get().setProcessing(sessionId, false);
    get().setThinking(sessionId, false);
    get().closeReasoning(sessionId);
    get().stopStreaming(sessionId);
    // Team-leader bubbles stream outside currentStreamId; stopStreaming does
    // not close them, so close their cursors explicitly.
    const messages = get().runtimes[sessionId]?.messages ?? [];
    for (const message of messages) {
      if (message.id.startsWith('team-leader-') && message.isStreaming) {
        get().updateMessage(sessionId, message.id, { isStreaming: false });
      }
    }
    get().clearPermissionQuestions(sessionId);
    get().clearPendingQuestions(sessionId);
    // The stopped turn will never deliver a tool_result. Settle its orphan
    // tool calls now (isProcessing is already false) so they stop rendering as
    // "执行中"; the next history reload would do the same.
    get().settleHistoricalToolExecutions(sessionId);
  },

  setSwitchingMode: (sessionId, switching) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      if (switching) {
        return {
          runtimes: {
            ...state.runtimes,
            [sessionId]: {
              ...runtime,
              switchingMode: true,
              foregroundIsProcessing: false,
              isProcessing: runtime.organizationIsProcessing,
              isPaused: false,
              pausedTask: null,
              interruptResult: null,
            },
          },
        };
      }
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, switchingMode: false },
        },
      };
    });
  },

  setNewSession: (sessionId, isNew) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, isNewSession: isNew },
        },
      };
    });
  },

  addToolCall: (sessionId, toolCall, options) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      if (!toolCall.id) {
        const nextDropped = runtime.toolMetrics.toolCallDedupDropped + 1;
        if (import.meta.env.DEV && (nextDropped === 1 || nextDropped % 10 === 0)) {
          console.debug('[ws][metrics] toolCallDedupDropped', {
            count: nextDropped,
            reason: 'missing toolCallId',
          });
        }
        return {
          runtimes: {
            ...state.runtimes,
            [sessionId]: {
              ...runtime,
              toolMetrics: {
                ...runtime.toolMetrics,
                toolCallDedupDropped: nextDropped,
              },
            },
          },
        };
      }
      if (runtime.toolExecutions.has(toolCall.id)) {
        const nextDropped = runtime.toolMetrics.toolCallDedupDropped + 1;
        if (import.meta.env.DEV && (nextDropped === 1 || nextDropped % 10 === 0)) {
          console.debug('[ws][metrics] toolCallDedupDropped', {
            count: nextDropped,
            reason: 'toolCallId execution hit',
          });
        }
        return {
          runtimes: {
            ...state.runtimes,
            [sessionId]: {
              ...runtime,
              toolMetrics: {
                ...runtime.toolMetrics,
                toolCallDedupDropped: nextDropped,
              },
            },
          },
        };
      }
      const nowIso = new Date().toISOString();
      const startedAt =
        typeof options?.startedAt === 'string' && options.startedAt.trim()
          ? options.startedAt.trim()
          : nowIso;
      const orphanResult = runtime.orphanResults.get(toolCall.id);
      const nextExecutions = new Map(runtime.toolExecutions);
      const nextOrphanResults = new Map(runtime.orphanResults);
      if (orphanResult) {
        nextOrphanResults.delete(toolCall.id);
      }
      const timeoutAt = computeTimeoutAt(startedAt);
      const resultStatus = orphanResult ? resolveExecutionStatus(orphanResult) : 'pending';
      nextExecutions.set(toolCall.id, {
        outputOrder: toolCall.outputOrder,
        toolCallId: toolCall.id,
        toolCall,
        result: orphanResult,
        status: resultStatus,
        startedAt,
        updatedAt: startedAt,
        timeoutAt,
        requestId: options?.requestId,
        agentTemplateName: options?.agentTemplateName,
        historyBatchSeq: options?.historyBatchSeq,
      });

      const nextOrder = [...runtime.toolExecutionOrder, toolCall.id];
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            toolExecutions: nextExecutions,
            toolExecutionOrder: nextOrder,
            orphanResults: nextOrphanResults,
          },
        },
      };
    });
  },

  addToolResult: (sessionId, toolResult, options) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const incomingToolCallId = toolResult.toolCallId;
      if (!incomingToolCallId) {
        const nextDropped = runtime.toolMetrics.toolResultDedupDropped + 1;
        if (import.meta.env.DEV && (nextDropped === 1 || nextDropped % 10 === 0)) {
          console.debug('[ws][metrics] toolResultDedupDropped', {
            count: nextDropped,
            reason: 'missing toolCallId',
          });
        }
        return {
          runtimes: {
            ...state.runtimes,
            [sessionId]: {
              ...runtime,
              toolMetrics: {
                ...runtime.toolMetrics,
                toolResultDedupDropped: nextDropped,
              },
            },
          },
        };
      }
      const nowIso = new Date().toISOString();
      const updatedAt =
        typeof options?.updatedAt === 'string' && options.updatedAt.trim()
          ? options.updatedAt.trim()
          : nowIso;
      const existingExecution = runtime.toolExecutions.get(incomingToolCallId);

      if (!existingExecution) {
        const nextOrphanResults = new Map(runtime.orphanResults);
        const duplicatedOrphan = nextOrphanResults.get(incomingToolCallId);
        if (
          duplicatedOrphan &&
          shouldDropToolResult(
            resolveExecutionStatus(duplicatedOrphan),
            duplicatedOrphan,
            toolResult
          )
        ) {
          const nextDropped = runtime.toolMetrics.toolResultDedupDropped + 1;
          if (import.meta.env.DEV && (nextDropped === 1 || nextDropped % 10 === 0)) {
            console.debug('[ws][metrics] toolResultDedupDropped', {
              count: nextDropped,
              reason: 'orphan duplicate',
            });
          }
          return {
            runtimes: {
              ...state.runtimes,
              [sessionId]: {
                ...runtime,
                toolMetrics: {
                  ...runtime.toolMetrics,
                  toolResultDedupDropped: nextDropped,
                },
              },
            },
          };
        }
        nextOrphanResults.set(incomingToolCallId, toolResult);
        return {
          runtimes: {
            ...state.runtimes,
            [sessionId]: { ...runtime, orphanResults: nextOrphanResults },
          },
        };
      }

      const mergedToolResult = mergeToolResultProgress(
        existingExecution.result,
        toolResult
      );
      const nextStatus = resolveExecutionStatus(mergedToolResult);

      if (
        shouldDropToolResult(
          existingExecution.status,
          existingExecution.result,
          mergedToolResult
        )
      ) {
        const nextDropped = runtime.toolMetrics.toolResultDedupDropped + 1;
        if (import.meta.env.DEV && (nextDropped === 1 || nextDropped % 10 === 0)) {
          console.debug('[ws][metrics] toolResultDedupDropped', {
            count: nextDropped,
            reason: 'execution duplicate',
          });
        }
        return {
          runtimes: {
            ...state.runtimes,
            [sessionId]: {
              ...runtime,
              toolMetrics: {
                ...runtime.toolMetrics,
                toolResultDedupDropped: nextDropped,
              },
            },
          },
        };
      }

      const nextExecutions = new Map(runtime.toolExecutions);
      nextExecutions.set(incomingToolCallId, {
        ...existingExecution,
        result: mergedToolResult,
        status: nextStatus,
        updatedAt,
        resultArrivedAfterTimeout:
          existingExecution.status === 'timeout' ? true : existingExecution.resultArrivedAfterTimeout,
      });
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, toolExecutions: nextExecutions },
        },
      };
    });
  },

  updateToolProgress: (sessionId, toolCallId, progress) => {
    if (!toolCallId) return;
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const execution = runtime.toolExecutions.get(toolCallId);
      if (!execution) return state;
      const nextExecutions = new Map(runtime.toolExecutions);
      // 进度更新不得把已完成/失败/超时打回 pending，否则 UI 会误显示「执行中」。
      const keepStatus =
        execution.status === 'completed' ||
        execution.status === 'error' ||
        execution.status === 'timeout'
          ? execution.status
          : 'pending';
      nextExecutions.set(toolCallId, {
        ...execution,
        result: {
          toolName: execution.toolCall.name,
          result: '',
          success: true,
          toolCallId,
          ...execution.result,
          ...progress,
        },
        status: keepStatus,
        updatedAt:
          keepStatus === 'pending' ? new Date().toISOString() : execution.updatedAt,
      });
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, toolExecutions: nextExecutions },
        },
      };
    });
  },

  updateToolReviewer: (sessionId, toolCallId, reviewer) => {
    if (!toolCallId) return;
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const execution = runtime.toolExecutions.get(toolCallId);
      if (!execution) return state;
      const nextReviewer = mergeReviewerProgress(execution.toolCall.reviewer, reviewer);
      if (nextReviewer === execution.toolCall.reviewer) return state;
      const nextExecutions = new Map(runtime.toolExecutions);
      nextExecutions.set(toolCallId, {
        ...execution,
        toolCall: { ...execution.toolCall, reviewer: nextReviewer },
      });
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, toolExecutions: nextExecutions },
        },
      };
    });
  },

  markTimedOutExecutions: (sessionId) => {
    const now = Date.now();
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      let changed = false;
      const nextExecutions = new Map(runtime.toolExecutions);
      for (const [toolCallId, execution] of nextExecutions) {
        if (execution.status !== 'pending') {
          continue;
        }
        const timeoutTs = Date.parse(execution.timeoutAt);
        if (Number.isNaN(timeoutTs) || timeoutTs > now) {
          continue;
        }
        changed = true;
        // timedOutAt = 巡检发现时刻；updatedAt 保持事件时间（startedAt/原值），避免把「已完成」耗时撑到 now。
        nextExecutions.set(toolCallId, {
          ...execution,
          status: 'timeout',
          timedOutAt: new Date(now).toISOString(),
        });
      }
      if (!changed) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, toolExecutions: nextExecutions },
        },
      };
    });
  },

  settleHistoricalToolExecutions: (sessionId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime || runtime.isProcessing) return state;
      let changed = false;
      const nextExecutions = new Map(runtime.toolExecutions);
      for (const [toolCallId, execution] of nextExecutions) {
        // 只结算仍 pending 的历史孤儿 tool_call。
        // timeout/error 必须保留，否则刷新后失败/超时会被抹成「已完成」。
        if (execution.status !== 'pending') {
          continue;
        }
        if (execution.result) {
          const nextStatus = resolveExecutionStatus(execution.result);
          if (nextStatus !== execution.status) {
            changed = true;
            nextExecutions.set(toolCallId, {
              ...execution,
              status: nextStatus,
              updatedAt: execution.updatedAt || execution.startedAt,
            });
          }
          continue;
        }
        // 无真实 result：按调用时刻结算为完成，不引入 Date.now()
        changed = true;
        nextExecutions.set(toolCallId, {
          ...execution,
          status: 'completed',
          updatedAt: execution.startedAt,
          result: {
            toolName: execution.toolCall.name,
            result: '',
            success: true,
            toolCallId,
          } as ToolResult,
        });
      }
      if (!changed) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, toolExecutions: nextExecutions },
        },
      };
    });
  },

  clearCurrentTurnData: (sessionId, requestId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      if (requestId) {
        const nextExecutions = new Map(runtime.toolExecutions);
        const nextOrder: string[] = [];
        for (const id of runtime.toolExecutionOrder) {
          const exec = nextExecutions.get(id);
          if (exec && exec.requestId === requestId) {
            nextExecutions.delete(id);
          } else {
            nextOrder.push(id);
          }
        }
        return {
          runtimes: {
            ...state.runtimes,
            [sessionId]: {
              ...runtime,
              toolExecutions: nextExecutions,
              toolExecutionOrder: nextOrder,
              orphanResults: new Map(),
              interruptResult: null,
              pendingQuestions: [],
              pendingA4PAuthorization: null,
              moaOperations: {},
              toolMetrics: {
                toolCallDedupDropped: 0,
                toolResultDedupDropped: 0,
              },
            },
          },
        };
      }
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            toolExecutions: new Map(),
            toolExecutionOrder: [],
            orphanResults: new Map(),
            interruptResult: null,
            pendingQuestions: [],
            pendingA4PAuthorization: null,
            moaOperations: {},
            toolMetrics: {
              toolCallDedupDropped: 0,
              toolResultDedupDropped: 0,
            },
          },
        },
      };
    });
    useTodoStore.getState().clearTodos(sessionId);
  },

  prependMessages: (sessionId, olderFirst) => {
    if (!sessionId.includes(CONVERSATION_KEY_SEPARATOR)) {
      const teams = new Map<string, Message[]>();
      for (const message of olderFirst) {
        if (!message.teamId) continue;
        const group = teams.get(message.teamId) ?? [];
        group.push(message);
        teams.set(message.teamId, group);
      }
      for (const [teamId, history] of teams) {
        useChatStore.getState().ensureTeamRuntime(sessionId, teamId);
        useChatStore.getState().prependMessages(conversationKey(sessionId, teamId), history);
      }
      olderFirst = olderFirst.flatMap((message) => {
        if (!message.teamId) return [message];
        const ownerMessage = toOwnerTeamMessage(message);
        return ownerMessage ? [ownerMessage] : [];
      });
    }
    if (!olderFirst.length) return;
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      // History pages may overlap live Team events whose transport IDs differ.
      const history = omitLiveQuestionHistory(sessionId, olderFirst, runtime.pendingQuestions);
      const segments = new Map(history.filter(isTeamLeaderSegment).map((message) => [message.id, message]));
      const matched = new Set<string>();
      const current = runtime.messages.map((message) => {
        const segment = segments.get(message.id);
        if (!segment) return message;
        matched.add(message.id);
        // A live row remains visible while this page is still unpublished.
        return reconcileTeamLeaderHistoryMessage(message, segment, message.historyBatchSeq ?? 0);
      });
      const existing = new Set(current);
      const incoming = mergeUniqueMessages([...current, ...history.filter((message) => !matched.has(message.id))])
        .filter((message) => !existing.has(message));
      if (!incoming.length && !matched.size) return state;
      const assigned = assignMessageRenderKeys(runtime, incoming);
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            messages: [...assigned.messages, ...current],
            messageRenderKeySeq: assigned.messageRenderKeySeq,
          },
        },
      };
    });
  },

  clearMessages: (sessionId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      if (runtime.evolutionStatusClearTimer) {
        clearTimeout(runtime.evolutionStatusClearTimer);
      }
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            messages: [],
            lastFinalReply: null,
            currentStreamContent: '',
            currentStreamId: null,
            streamBuffers: new Map(),
            evolutionStatus: null,
            evolutionStatusClearTimer: null,
            isPaused: false,
            pausedTask: null,
            interruptResult: null,
            switchingMode: false,
            toolExecutions: new Map(),
            toolExecutionOrder: [],
            orphanResults: new Map(),
            contextCompressionRuntime: undefined,
            contextCompressionSummary: undefined,
            moaOperations: {},
            moaStatusClosed: true,
            toolMetrics: {
              toolCallDedupDropped: 0,
              toolResultDedupDropped: 0,
            },
            taskQueue: [],
            taskInputReceipts: {},
            pendingQuestions: [],
            pendingA4PAuthorization: null,
            pendingGoalObjectiveBubble: null,
          },
        },
      };
    });
  },

  addToTaskQueue: (sessionId, content, mediaItems) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            taskQueue: [
              ...runtime.taskQueue,
              {
                id: Date.now().toString() + Math.random().toString(36).substr(2, 9),
                content,
                timestamp: Date.now(),
                status: 'queued',
                ...(mediaItems && mediaItems.length > 0 ? { mediaItems } : {}),
              },
            ],
          },
        },
      };
    });
  },

  claimQueuedTask: (sessionId, taskId) => {
    let claimed: TaskItem | undefined;
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (
        !runtime ||
        runtime.isProcessing ||
        runtime.isPaused ||
        runtime.modeSwitchPending ||
        runtime.pendingQuestions.length ||
        runtime.taskQueue.some((task) => task.status === 'sending')
      )
        return state;
      const task = runtime.taskQueue.find((item) =>
        taskId ? item.id === taskId && ['queued', 'failed'].includes(item.status) : item.status === 'queued',
      );
      if (!task) return state;
      claimed = task;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            taskQueue: runtime.taskQueue.filter((item) => item.id !== task.id),
          },
        },
      };
    });
    return claimed;
  },

  claimTaskInput: (sessionId, taskId) => {
    let claimed: TaskItem | undefined;
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (
        !runtime ||
        runtime.isPaused ||
        runtime.isLoadingHistory ||
        runtime.switchingMode ||
        runtime.modeSwitchPending ||
        runtime.pendingQuestions.length
      )
        return state;
      const task = runtime.taskQueue.find((item) => item.id === taskId);
      if (
        !task || !['queued', 'failed'].includes(task.status) ||
        (!task.content.trim() && !task.mediaItems?.length) || !areSteerImagesReady(task.mediaItems)
      )
        return state;
      claimed = task;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            taskQueue: runtime.taskQueue.map((item) =>
              item.id === taskId ? { ...item, status: 'sending', requestId: undefined, error: undefined } : item,
            ),
            taskInputReceipts: {
              ...runtime.taskInputReceipts,
              [taskId]: {
                taskId,
                content: task.content,
                ...(task.mediaItems?.length ? { mediaItems: task.mediaItems } : {}),
                status: 'sending',
                timestamp: new Date().toISOString(),
                supplementalInput: {
                  executionId: runtime.activeExecutionId ?? '',
                  streamMessageId: runtime.currentStreamId ?? undefined,
                  streamOffset: runtime.currentStreamContent.length,
                },
              },
            },
          },
        },
      };
    });
    return claimed;
  },

  bindTaskInputRequest: (sessionId, taskId, requestId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      const receipt = runtime?.taskInputReceipts[taskId];
      if (!runtime || !receipt || receipt.status !== 'sending') return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            taskInputRequests: {
              ...runtime.taskInputRequests,
              [requestId]: {
                taskId,
                content: runtime.taskQueue.find((task) => task.id === taskId)?.content ?? '',
              },
            },
            taskQueue: runtime.taskQueue.map((task) =>
              task.id === taskId && task.status === 'sending' ? { ...task, requestId } : task,
            ),
            taskInputReceipts: {
              ...runtime.taskInputReceipts,
              [taskId]: { ...receipt, requestId },
            },
          },
        },
      };
    });
  },

  settleTaskInput: (sessionId, taskId, requestId, status, error, errorCode, delivery) => {
    let chatMessage: Message | undefined;
    set((state) => {
      const runtime = state.runtimes[sessionId];
      const receipt = runtime?.taskInputReceipts[taskId];
      // Late responses can settle unknown delivery, but cannot affect an accepted or retried item.
      if (!runtime || !receipt || receipt.requestId !== requestId || !['sending', 'unknown'].includes(receipt.status))
        return state;
      if (status === 'accepted' && delivery === 'chat') {
        chatMessage = {
          id: `user-steer-${taskId}`, role: 'user', content: receipt.content, timestamp: receipt.timestamp,
          ...(receipt.mediaItems?.length ? { mediaItems: receipt.mediaItems } : {}),
        };
      }
      const acceptedMessages = status === 'accepted' && !chatMessage && delivery !== 'stream'
        ? assignMessageRenderKeys(runtime, [{
            id: `user-steer-${taskId}`,
            role: 'user',
            content: receipt.content,
            ...(receipt.mediaItems?.length ? { mediaItems: receipt.mediaItems } : {}),
            timestamp: receipt.timestamp,
            supplementalInput: receipt.supplementalInput,
          }])
        : undefined;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            ...(chatMessage && requestId ? {
              taskInputRequests: {
                ...runtime.taskInputRequests,
                [requestId]: { ...runtime.taskInputRequests[requestId], delivery: 'chat' as const },
              },
            } : {}),
            ...(acceptedMessages ? {
              messages: [...runtime.messages, ...acceptedMessages.messages],
              messageRenderKeySeq: acceptedMessages.messageRenderKeySeq,
              reasoningInputBoundaryPending: true,
            } : {}),
            taskQueue:
              status === 'accepted'
                ? runtime.taskQueue.filter((item) => item.id !== taskId)
                : runtime.taskQueue.map((item) => (item.id === taskId ? { ...item, status, error } : item)),
            taskInputReceipts: {
              ...runtime.taskInputReceipts,
              [taskId]: { ...receipt, status, error, errorCode },
            },
          },
        },
      };
    });
    if (chatMessage) {
      // Ordinary chat uses the existing user-message boundary and lifecycle, only after Runtime admission.
      get().addMessage(sessionId, chatMessage);
      get().setProcessing(sessionId, true);
      get().setThinking(sessionId, true);
    }
  },

  clearTaskQueue: (sessionId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            taskQueue: runtime.taskQueue.filter((task) => ['sending', 'unknown'].includes(task.status)),
            queuePaused: false,
          },
        },
      };
    });
  },

  removeFromTaskQueue: (sessionId, id) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            taskQueue: runtime.taskQueue.filter((task) => task.id !== id || task.status === 'sending'),
          },
        },
      };
    });
  },

  reorderTaskQueue: (sessionId, fromIndex, toIndex) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const queue = [...runtime.taskQueue];
      if (fromIndex < 0 || fromIndex >= queue.length || toIndex < 0 || toIndex >= queue.length || fromIndex === toIndex) {
        return state;
      }
      const [moved] = queue.splice(fromIndex, 1);
      queue.splice(toIndex, 0, moved);
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, taskQueue: queue },
        },
      };
    });
  },

  enqueuePendingQuestion: (sessionId, question) => {
    if (isAnsweredAskUserQuestion(sessionId, question)) return;
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const pendingQuestions = enqueuePendingQuestions(runtime.pendingQuestions, question);
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            pendingQuestions,
            messages: omitLiveQuestionHistory(sessionId, runtime.messages, pendingQuestions),
          },
        },
      };
    });
  },

  consumePendingQuestion: (sessionId, question) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const pendingQuestions = consumeQueuedQuestion(runtime.pendingQuestions, question);
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            pendingQuestions,
          },
        },
      };
    });
  },

  markQuestionsAnswered: (sessionId, requestIds) => {
    markQueuedQuestionsAnswered(sessionId, requestIds);
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const pendingQuestions = dropAnsweredAskUserQuestions(sessionId, runtime.pendingQuestions);
      const messages = omitLiveQuestionHistory(sessionId, runtime.messages, pendingQuestions);
      if (pendingQuestions.length === runtime.pendingQuestions.length && messages === runtime.messages) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            pendingQuestions,
            messages,
          },
        },
      };
    });
  },

  clearPendingQuestions: (sessionId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, pendingQuestions: [] },
        },
      };
    });
  },

  setPendingA4PAuthorization: (sessionId, request, terminatedRequestId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      // Retain superseded IDs so delayed pushes cannot resurrect an old mandate.
      const retired = new Set(runtime.retiredA4PRequestIds ?? []);
      if (request && retired.has(request.requestId)) return state;
      const previous = runtime.pendingA4PAuthorization;
      if (terminatedRequestId) retired.add(terminatedRequestId);
      const next = terminatedRequestId && previous?.requestId !== terminatedRequestId ? previous : request;
      if (previous && previous.requestId !== next?.requestId) retired.add(previous.requestId);
      if (request?.replacesRequestId) retired.add(request.replacesRequestId);
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime, pendingA4PAuthorization: next,
            retiredA4PRequestIds: [...retired],
          },
        },
      };
    });
  },

  setPendingGoalObjectiveBubble: (sessionId, content) => {
    set((state) => {
      const runtime = state.runtimes[sessionId] ?? createEmptyRuntime();
      const trimmed = content && content.trim() ? content.trim() : null;
      const next = trimmed
        ? {
            content: trimmed,
            timestamp: runtime.pendingGoalObjectiveBubble?.content === trimmed
              ? runtime.pendingGoalObjectiveBubble.timestamp
              : new Date().toISOString(),
          }
        : null;
      if (
        runtime.pendingGoalObjectiveBubble?.content === next?.content &&
        runtime.pendingGoalObjectiveBubble?.timestamp === next?.timestamp &&
        state.runtimes[sessionId]
      ) {
        return state;
      }
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...runtime, pendingGoalObjectiveBubble: next },
        },
      };
    });
  },

  flushPendingGoalObjectiveBubble: (sessionId) => {
    const runtime = get().runtimes[sessionId];
    const pending = runtime?.pendingGoalObjectiveBubble;
    if (!pending?.content) {
      return;
    }
    const already = (runtime.messages ?? []).some(
      (message) =>
        message.role === 'user' &&
        message.isGoalObjectiveMessage &&
        message.content === pending.content
    );
    set((state) => {
      const current = state.runtimes[sessionId];
      if (!current) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: { ...current, pendingGoalObjectiveBubble: null },
        },
      };
    });
    if (!already) {
      get().addMessage(sessionId, {
        id: `user-goal-${Date.now()}`,
        role: 'user',
        content: pending.content,
        // 入列时刻与后端 defer flush 对齐（上一轮收尾之后）
        timestamp: new Date().toISOString(),
        isGoalObjectiveMessage: true,
      });
    }
  },

  queueOrAddGoalObjectiveMessage: (sessionId, content) => {
    const trimmed = content.trim();
    if (!trimmed) {
      return;
    }
    const runtime = get().runtimes[sessionId] ?? createEmptyRuntime();
    // 暂存的目的是"避免插进当前回答中间拆轮"——只有存在可被拆的 assistant 轮次时才有意义。
    // 后端 _should_defer_goal_objective_history 也是精确判断"有无活跃 user round / 并发任务"，
    // idle 时不 defer（test_should_not_defer_when_idle）。这里用"已有 assistant 消息且仍在处理"
    // 对齐该语义：新会话首次设目标时 messages 里没有 assistant 消息，即便
    // registerCreatedConversation 把 isProcessing 乐观置 true 也不暂存，立即落地，避免用户
    // 气泡被推迟到 agent 回复完成之后才 append 到末尾（顺序错乱、时间戳变落地时刻）。
    const hasAssistantTurn = (runtime.messages ?? []).some((message) => message.role === 'assistant');
    const busy = hasAssistantTurn && Boolean(runtime.isProcessing || runtime.currentStreamId);
    if (busy) {
      get().setPendingGoalObjectiveBubble(sessionId, trimmed);
      return;
    }
    get().setPendingGoalObjectiveBubble(sessionId, null);
    const already = (runtime.messages ?? []).some(
      (message) =>
        message.role === 'user' &&
        message.isGoalObjectiveMessage &&
        message.content === trimmed
    );
    if (!already) {
      get().addMessage(sessionId, {
        id: `user-goal-${Date.now()}`,
        role: 'user',
        content: trimmed,
        timestamp: new Date().toISOString(),
        isGoalObjectiveMessage: true,
      });
    }
  },

  clearPermissionQuestions: (sessionId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const pendingQuestions = clearQueuedPermissionQuestions(runtime.pendingQuestions);
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            pendingQuestions,
          },
        },
      };
    });
  },

  setInputValue: (sessionId, value, skillPositions) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            inputValue: value,
            inputSkillPositions: skillPositions ?? (value === runtime.inputValue ? runtime.inputSkillPositions : []),
          },
        },
      };
    });
  },

  setUsageSummary: (sessionId, messageId, usage) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            messages: runtime.messages.map((msg) =>
              msg.id === messageId ? { ...msg, usageSummary: usage } : msg
            ),
          },
        },
      };
    });
  },

  addFileItems: (sessionId, files, options) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime) return state;
      const lastMessage = runtime.messages[runtime.messages.length - 1];
      // 与历史 restore 一致：优先挂当前流；否则只在最后一条消息能承载文件卡片时挂上去。
      // goal 完成卡不渲染 fileItems，挂上去会让文件消失。
      const targetId =
        runtime.currentStreamId ??
        (lastMessage && canMessageHostFileItems(lastMessage) ? lastMessage.id : null);
      const timestampIso =
        typeof options?.timestampIso === 'string' && options.timestampIso.trim()
          ? options.timestampIso.trim()
          : new Date().toISOString();
      if (!targetId) {
        const msgId = `file-${timestampIso}`;
        return {
          runtimes: {
            ...state.runtimes,
            [sessionId]: {
              ...runtime,
              messages: [
                ...runtime.messages,
                {
                  id: msgId,
                  role: 'assistant',
                  content: '',
                  timestamp: timestampIso,
                  fileItems: files,
                },
              ],
            },
          },
        };
      }
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            messages: runtime.messages.map((msg) =>
              msg.id === targetId
                ? { ...msg, fileItems: mergeFileDownloadItems(msg.fileItems, files) }
                : msg
            ),
          },
        },
      };
    });
  },

  updateMoaStatus: (sessionId, payload) => {
    const operationId = typeof payload.operation_id === 'string' ? payload.operation_id.trim() : '';
    const phase = payload.phase;
    const status = payload.status;
    const executionId = typeof payload.execution_id === 'string' ? payload.execution_id : undefined;
    if (!operationId || (phase !== 'reference' && phase !== 'verification')) return;
    if (!['started', 'completed', 'failed', 'cancelled'].includes(status)) return;
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime?.isProcessing || runtime.isPaused || runtime.moaStatusClosed) return state;
      if (runtime.activeExecutionId && executionId !== runtime.activeExecutionId) return state;
      const current = Object.prototype.hasOwnProperty.call(runtime.moaOperations, operationId)
        ? runtime.moaOperations[operationId]
        : undefined;
      // Keep terminal operations until the turn ends so duplicate starts cannot revive a finished hint.
      if (current && (current.status !== 'started' || current.status === status)) return state;
      if (current?.executionId && executionId && current.executionId !== executionId) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...runtime,
            moaOperations: {
              ...runtime.moaOperations,
              [operationId]: { phase, status, executionId },
            },
          },
        },
      };
    });
  },

  clearMoaStatus: (sessionId) => {
    set((state) => {
      const runtime = state.runtimes[sessionId];
      if (!runtime || (runtime.moaStatusClosed && Object.keys(runtime.moaOperations).length === 0)) return state;
      return {
        runtimes: { ...state.runtimes, [sessionId]: { ...runtime, moaOperations: {}, moaStatusClosed: true } },
      };
    });
  },

  setContextCompressionStatus: (sessionId, runtime, summary) => {
    set((state) => {
      const r = state.runtimes[sessionId];
      if (!r) return state;
      return {
        runtimes: {
          ...state.runtimes,
          [sessionId]: {
            ...r,
            contextCompressionRuntime: runtime,
            contextCompressionSummary: summary,
          },
        },
      };
    });
  },
})));
