import { DuplexFailureState, ApplicationFailureError, type DuplexFailure } from './duplexFailure';
import { useCallback, useEffect, useRef } from "react";

import type { ApplicationPluginTaskRuntimeProps } from "../../../channels/web/frontend/src/applicationPlugins/types";
import { useTaskFullDuplexEnabled } from "../../../channels/web/frontend/src/features/taskFullDuplex/featureFlag";
import {
  webClient,
  webRequest,
} from "../../../channels/web/frontend/src/services/webClient";
import {
  ApplicationTaskControlError,
  registerApplicationTaskController,
  useApplicationTaskStore,
} from "../../../channels/web/frontend/src/applicationPlugins/taskProgressStore";
import { useSessionStore } from "../../../channels/web/frontend/src/stores/sessionStore";
import { useChatStore } from "../../../channels/web/frontend/src/stores/chatStore";
import { APPROVAL_SOURCES } from "./VideoLivePanel/taskPrompts";
import { VideoLivePanel, type VideoLivePanelHandle } from "./VideoLivePanel";
import type {
  SearchJobPayload,
  SearchProgressEntry,
} from "./VideoLivePanel/types";
import { TaskFullDuplexControls } from "./TaskFullDuplexAction";
import {
  normalizeToolCallPayload,
  normalizeToolResultPayload,
} from "../../../channels/web/frontend/src/features/tool-events/toolEventNormalizer";
import { getFileIdentityKey } from "../../../channels/web/frontend/src/utils/fileDownloadDedup";
import { TaskDuplexJobs } from "./taskDuplexJobs";
import { applyDuplexSubagentEvent } from "./duplexSubagentEvents";
import {
  getTaskFullDuplexRuntimeSnapshot,
  getTaskFullDuplexRun,
  registerTaskFullDuplexController,
  ensureTaskFullDuplexConversation,
  setTaskFullDuplexRuntimeFailure,
  setTaskFullDuplexRuntimeState,
  setTaskDuplexScreenSharing,
  stopTaskFullDuplex,
} from "./taskFullDuplexRuntimeStore";

const WAIT_REASON_LABELS: Record<string, string> = {
  dependency_failed_or_cancelled: "前置任务已失败或取消，本任务暂不能执行",
  dependency_pending: "等待前置任务完成",
  capacity_order_or_resource: "等待执行名额、队列顺序或资源释放",
};

function traceTaskUi(event: string, fields: Record<string, unknown>): void {
  void webRequest("video.realtime.telemetry", {
    event: `task_trace_${event}`, client_time: new Date().toISOString(),
    client_build: "task-trace-v1", ...fields,
  }, { timeoutMs: 5_000 }).catch(() => undefined);
}

const BLOCKER_STATUS_LABELS: Record<string, string> = {
  running: "执行中",
  cancelling: "停止中",
  waiting_user: "等待回答",
  unknown: "状态未确认",
};

/** Names the exact task (and its conversation) a queued job is waiting behind. */
function describeWaitingOn(
  payload: SearchJobPayload,
  ownSessionId: string,
): string {
  const blockers = payload.waiting_on || [];
  if (!blockers.length) return "";
  const sessions = useSessionStore.getState().sessions;
  const names = blockers.map((blocker) => {
    const sessionId = blocker.search_session_id.replace(/^task-duplex:/, "");
    const session = sessions.find((item) => item.session_id === sessionId);
    const where =
      sessionId === ownSessionId
        ? "本会话"
        : `会话「${session?.display_title || session?.title || sessionId}」`;
    const status = BLOCKER_STATUS_LABELS[blocker.status] || blocker.status;
    return `${where}的任务「${blocker.title}」（${status}）`;
  });
  return `等待${names.join("、")}结束后执行`;
}

// Exiting full duplex ends this conversation's unfinished Core tasks. Queued
// ones are cancelled first so a freed slot is not handed to them.
const cancelSessionTasks = async (targetSessionId: string) => {
  const run = getTaskFullDuplexRun();
  const tasks = (
    useApplicationTaskStore.getState().sessions[targetSessionId] || []
  ).filter(
    (task) =>
      task.pluginId === "video-duplex" &&
      (task.status === "queued" || task.status === "running"),
  );
  const cancel = (task: (typeof tasks)[number]) =>
    webRequest(
      "video.search.control",
      {
        job_id: task.id,
        search_session_id: task.searchSessionId,
        action: "cancel",
      },
      // Core owns the control operation lifetime.
      { timeoutMs: 0 },
    );
  const ordered = [...tasks.filter(task=>task.status==='queued'),...tasks.filter(task=>task.status==='running')];
  const results = await Promise.allSettled(ordered.map(cancel));
  if (run !== getTaskFullDuplexRun()) return;
  let firstFailure: DuplexFailure | undefined;
  for (let i=0;i<results.length;i++) {
    const result=results[i]; if (result.status !== 'rejected') continue;
    const task=ordered[i], key=`${targetSessionId}:${task.id}`;
    const state = new DuplexFailureState({run,sessionId:targetSessionId},updated=>{
      if (taskControlFailureStates.get(key) !== state) return;
      setTaskFullDuplexRuntimeFailure(updated); taskControlFailureStates.delete(key);
    });
    state.transition('task',task.failureContext?.state || task.status);
    const failure=state.failure('task','cancel',result.reason,undefined,undefined,task.id);
    if (!firstFailure) {firstFailure=failure;setTaskFullDuplexRuntimeFailure(failure);}
    if (failure.resolution==='waiting') {
      taskControlFailureStates.set(key,state);
      void webRequest<SearchJobPayload>('video.search.status',{job_id:task.id,search_session_id:task.searchSessionId},
        {timeoutMs:5_000}).then(receipt=>{
          if (receipt.job_id===task.id && receipt.status) state.transition('task',receipt.status,task.id);
        }).catch(()=>undefined);
    }
  }
  if (firstFailure) throw new ApplicationFailureError(firstFailure);
};

type PersistedTimelineEvent = Record<string, unknown> & {
  kind:
    "user" | "assistant" | "reasoning" | "tool_call" | "tool_result" | "file";
  timestamp: number;
};

type HistoryQueue = {
  events: Record<string, unknown>[];
  writing?: Promise<void>;
  accepted: Set<unknown>;
};
const historyQueues = new Map<string, HistoryQueue>();

const historyFailureStates = new Map<string, DuplexFailureState>();
const taskControlFailureStates = new Map<string, DuplexFailureState>();

function removeHistoryEvent(sessionId: string, queue: HistoryQueue, event: Record<string, unknown>): void {
  const failureKey = `${sessionId}:${String(event.event_id)}`;
  historyFailureStates.get(failureKey)?.transition('history','ready',String(event.event_id));
  historyFailureStates.delete(failureKey);
  queue.events = queue.events.filter((item) => item !== event);
  queue.accepted.delete(event.event_id);
  if (!queue.events.length && historyQueues.get(sessionId) === queue) historyQueues.delete(sessionId);
}

function historySyncFailed(error: unknown, state = 'accepting', sessionId?: string, eventId?: string): void {
  const key = `${sessionId}:${eventId}`;
  const historyFailureState = historyFailureStates.get(key) || new DuplexFailureState({ sessionId },setTaskFullDuplexRuntimeFailure);
  historyFailureStates.set(key,historyFailureState);
  if (historyFailureStates.size > 128) historyFailureStates.delete(historyFailureStates.keys().next().value!);
  historyFailureState.transition('history', state);
  console.warn("Failed to persist Full-duplex timeline event:", error);
  const failure = historyFailureState.failure('history', 'persist_history', error,undefined,undefined,eventId);
  setTaskFullDuplexRuntimeFailure(failure);
}

function writeHistory(sessionId: string, queue: HistoryQueue): Promise<void> {
  if (queue.writing) return queue.writing;
  let attemptedEventId: string | undefined;
  const writing = Promise.resolve().then(async () => {
    // Wait only for acceptance before sending the next event. Disk confirmation
    // runs independently and never gates starting media or sending typed input.
    const attempted = new Set<unknown>();
    while (true) {
      const event = queue.events.find((item) => !queue.accepted.has(item.event_id) && !attempted.has(item.event_id));
      if (!event) break;
      attempted.add(event.event_id);
      attemptedEventId = String(event.event_id);
      const response = await webRequest<{ accepted?: boolean; persisted?: boolean }>(
        "video.conversation.append", event, { timeoutMs: 0 },
      );
      if (response.persisted) {
        removeHistoryEvent(sessionId, queue, event);
        continue;
      }
      if (!response.accepted) throw new Error("历史服务未确认接收事件");
      queue.accepted.add(event.event_id);
      void webRequest<{ persisted?: boolean }>("video.conversation.append", {
        ...event, wait_for_persistence: true,
      }, { timeoutMs: 0 }).then((receipt) => {
        if (!receipt.persisted) throw new Error("历史服务未确认保存事件");
        removeHistoryEvent(sessionId, queue, event);
      }).catch((error) => {
        queue.accepted.delete(event.event_id);
        historySyncFailed(error, 'persisting', sessionId,String(event.event_id));
      });
    }
  });
  queue.writing = writing;
  void writing.then(() => { queue.writing = undefined; }, (error) => {
    queue.writing = undefined;
    historySyncFailed(error, 'accepting', sessionId,attemptedEventId);
  });
  return writing;
}

export async function retryConversationHistory(sessionId: string): Promise<void> {
  const queue = historyQueues.get(sessionId);
  if (queue) void writeHistory(sessionId, queue);
}

function timelineEventId(): string {
  return (
    globalThis.crypto?.randomUUID?.() ??
    `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`
  );
}

function timestampSeconds(value?: string | number): number {
  if (typeof value === "number" && Number.isFinite(value)) return value / 1_000;
  if (typeof value === "string") {
    const parsed = Date.parse(value);
    if (Number.isFinite(parsed)) return parsed / 1_000;
  }
  return Date.now() / 1_000;
}

function persistTimelineEvent(
  sessionId: string,
  event: PersistedTimelineEvent,
): void {
  if (!sessionId || sessionId === "new") return;
  const queue = historyQueues.get(sessionId) ?? { events: [], accepted: new Set() };
  queue.events.push({ ...event, session_id: sessionId, event_id: timelineEventId() });
  historyQueues.set(sessionId, queue);
  void writeHistory(sessionId, queue);
}

export function TaskFullDuplexRuntime({
  sessionId,
  onConversationItem,
  onAssistantStream,
  onReasoning,
  onReasoningClose,
  onToolCall,
  onToolResult,
  onFileItems,
}: ApplicationPluginTaskRuntimeProps) {
  const enabled = useTaskFullDuplexEnabled();
  const panelRef = useRef<VideoLivePanelHandle | null>(null);
  const runtimeSessionIdRef = useRef<string | null>(null);
  const processedCoreProgressRef = useRef<Map<string, Set<number>>>(new Map());
  const conversationJobsRef = useRef(new TaskDuplexJobs());
  const coreToolIdsRef = useRef<Map<string, Map<string, string>>>(new Map());
  const deliveredFilesRef = useRef(new Map<string, Map<string, string>>());
  const persistedAssistantStreamsRef = useRef<Set<string>>(new Set());
  const pendingReasoningRef = useRef(
    new Map<
      string,
      {
        content: string;
        startedAt: number;
        updatedAt: number;
      }
    >(),
  );

  const emitReasoning = useCallback(
    (targetSessionId: string, content: string, atMs = Date.now()) => {
      onReasoning(targetSessionId, content, atMs);
      const pending = pendingReasoningRef.current.get(targetSessionId);
      if (pending) {
        pending.content += content;
        pending.updatedAt = atMs;
      } else {
        pendingReasoningRef.current.set(targetSessionId, {
          content,
          startedAt: atMs,
          updatedAt: atMs,
        });
      }
    },
    [onReasoning],
  );

  const closeReasoning = useCallback(
    (targetSessionId: string, atMs = Date.now()) => {
      onReasoningClose(targetSessionId, atMs);
      const pending = pendingReasoningRef.current.get(targetSessionId);
      if (!pending) return;
      pendingReasoningRef.current.delete(targetSessionId);
      if (!pending.content.trim()) return;
      persistTimelineEvent(targetSessionId, {
        kind: "reasoning",
        content: pending.content,
        timestamp: pending.startedAt / 1_000,
        started_at: pending.startedAt,
        updated_at: Math.max(pending.updatedAt, atMs),
      });
    },
    [onReasoningClose],
  );

  const emitToolCall = useCallback(
    (
      targetSessionId: string,
      toolCall: Parameters<typeof onToolCall>[1],
      startedAt?: string,
    ) => {
      onToolCall(targetSessionId, toolCall, startedAt);
      persistTimelineEvent(targetSessionId, {
        kind: "tool_call",
        timestamp: timestampSeconds(startedAt),
        tool_call: toolCall,
      });
    },
    [onToolCall],
  );

  const emitToolResult = useCallback(
    (
      targetSessionId: string,
      toolResult: Parameters<typeof onToolResult>[1],
      updatedAt?: string,
      nativeResult?: Record<string, unknown>,
    ) => {
      onToolResult(targetSessionId, toolResult, updatedAt);
      persistTimelineEvent(targetSessionId, {
        kind: "tool_result",
        timestamp: timestampSeconds(updatedAt),
        tool_result: {
          ...nativeResult,
          ...toolResult,
          ...(nativeResult?.id ? { id: toolResult.toolCallId } : {}),
          tool_name: toolResult.toolName,
          tool_call_id: toolResult.toolCallId,
        },
      });
    },
    [onToolResult],
  );

  const progressAtMs = useCallback((entry: SearchProgressEntry): number => {
    return typeof entry.timestamp === "number" &&
      Number.isFinite(entry.timestamp)
      ? entry.timestamp * 1_000
      : Date.now();
  }, []);

  const progressAtIso = useCallback(
    (entry: SearchProgressEntry): string => {
      return new Date(progressAtMs(entry)).toISOString();
    },
    [progressAtMs],
  );

  const toolResultText = useCallback(
    (value: unknown, fallback = ""): string => {
      if (typeof value === "string") return value;
      if (value == null) return fallback;
      try {
        return JSON.stringify(value);
      } catch {
        return String(value);
      }
    },
    [],
  );

  const handleCoreAgentProgress = useCallback(
    (
      event: "started" | "progress" | "completed" | "failed" | "cancelled",
      incoming: SearchJobPayload,
    ) => {
      let rejectionReason = "";
      const job = conversationJobsRef.current.accept({
        ...incoming,
        status:
          incoming.status ||
          (event === "completed" || event === "failed" ? event : "running"),
      }, (reason) => { rejectionReason = reason; });
      if (!job) {
        traceTaskUi("progress_ignored", {
          job_id: incoming.job_id, search_session_id: incoming.search_session_id,
          status: incoming.status, sequence: incoming.sequence,
          queue_version: incoming.queue_version, reason: rejectionReason,
        });
        return;
      }
      const { sessionId: targetSessionId, payload } = job;
      const jobId = payload.job_id!;
      const entries = payload.progress_history?.length
        ? payload.progress_history
        : payload.progress
          ? [payload.progress]
          : [];
      const latest = entries.reduce<SearchProgressEntry | undefined>(
        (last, entry) =>
          !last || entry.sequence > last.sequence ? entry : last,
        undefined,
      );
      const plan = [...entries].reverse().find((entry) => entry.todos)?.todos;
      const status =
        payload.status ||
        (event === "completed" || event === "failed" ? event : "running");
      const previousTask = useApplicationTaskStore
        .getState()
        .sessions[targetSessionId]?.find((task) => task.id === jobId);
      const taskFailureState = new DuplexFailureState({ sessionId: targetSessionId });
      taskFailureState.transition('task', previousTask?.failureContext?.state || previousTask?.status || 'unknown');
      const taskFailure = payload.error || status === 'failed'
        ? taskFailureState.failure('task', 'execute_task', payload.error || 'Task failed without diagnostics', status) : null;
      useApplicationTaskStore.getState().upsert(targetSessionId, {
        id: jobId,
        pluginId: "video-duplex",
        title:
          payload.title?.trim() ||
          payload.question?.trim() ||
          payload.query?.trim() ||
          previousTask?.title ||
          "Jiuwen Core Agent",
        status: status === "waiting_user" ? "running" : status,
        sequence: payload.sequence ?? latest?.sequence ?? 0,
        failure: taskFailure || undefined,
        failureContext: { namespace: 'videoLive.failure', state: status },
        detail:
          taskFailure ? '' :
          (status === "waiting_user" ? "等待回答：" + (payload.interaction?.questions.map(q => q.question).join("；") || "") : "") ||
          describeWaitingOn(payload, targetSessionId) ||
          WAIT_REASON_LABELS[payload.wait_reason || ""] ||
          payload.display_result || payload.result ||
          [latest?.title, latest?.detail].filter(Boolean).join("\n"),
        createdAt: (entries[0]?.timestamp || Date.now() / 1000) * 1000,
        steps: plan,
        searchSessionId: payload.search_session_id,
        queuePosition: payload.queue_position ?? previousTask?.queuePosition,
        queueVersion: payload.queue_version ?? previousTask?.queueVersion,
      });
      const controlKey = `${targetSessionId}:${jobId}`;
      taskControlFailureStates.get(controlKey)?.transition('task',status,jobId);
      panelRef.current?.observeTaskReceipt({...payload,status});
      const stored = useApplicationTaskStore.getState().sessions[targetSessionId]
        ?.find((task) => task.id === jobId);
      traceTaskUi("progress_store_observed", {
        job_id: jobId, search_session_id: payload.search_session_id,
        status, sequence: payload.sequence ?? latest?.sequence ?? 0,
        queue_version: payload.queue_version, queue_position: payload.queue_position,
        stored_status: stored?.status, stored_sequence: stored?.sequence,
        stored_queue_version: stored?.queueVersion, stored_queue_position: stored?.queuePosition,
      });
      if (payload.replay) {
        processedCoreProgressRef.current.set(jobId, new Set(entries.map(entry => entry.sequence)));
        return;
      }
      const processed =
        processedCoreProgressRef.current.get(jobId) || new Set<number>();
      processedCoreProgressRef.current.set(jobId, processed);
      const toolIds =
        coreToolIdsRef.current.get(jobId) || new Map<string, string>();
      coreToolIdsRef.current.set(jobId, toolIds);

      const deliveredFiles = deliveredFilesRef.current.get(jobId) || new Map<string, string>();
      deliveredFilesRef.current.set(jobId, deliveredFiles);
      const emitFiles = (files: NonNullable<SearchJobPayload["files"]>, atMs: number) => {
        const changed = files.filter((file) => {
          const key = getFileIdentityKey(file);
          const revision = JSON.stringify(file);
          if (deliveredFiles.get(key) === revision) return false;
          deliveredFiles.set(key, revision);
          return true;
        });
        if (!changed.length) return;
        onFileItems(targetSessionId, changed, new Date(atMs).toISOString());
        persistTimelineEvent(targetSessionId, {
          kind: "file", files: changed, timestamp: atMs / 1_000,
        });
      };

      entries
        .slice()
        .sort((left, right) => left.sequence - right.sequence)
        .forEach((entry) => {
          if (processed.has(entry.sequence)) return;
          processed.add(entry.sequence);
          const atMs = progressAtMs(entry);

          if (entry.stage === "file" && entry.files?.length) {
            emitFiles(entry.files, atMs);
            return;
          }

          if (entry.stage === "reasoning" && entry.content) {
            emitReasoning(targetSessionId, entry.content, atMs);
            return;
          }
          if (entry.stage === "subagent") {
            applyDuplexSubagentEvent(targetSessionId, entry.subagent_event);
            return;
          }
          if (entry.stage === "tool_call") {
            closeReasoning(targetSessionId, atMs);
            const rawId =
              entry.tool_call_id?.trim() || `sequence-${entry.sequence}`;
            const id = `full-duplex-core-${jobId}-${rawId}`;
            toolIds.set(rawId, id);
            emitToolCall(
              targetSessionId,
              {
                ...normalizeToolCallPayload(entry.tool_payload || {
                  name: entry.tool_name,
                  arguments: entry.tool_arguments,
                  description: entry.tool_description,
                  formatted_args: entry.tool_formatted_args,
                  display_name: entry.tool_display_name,
                }),
                id,
              },
              progressAtIso(entry),
            );
            return;
          }
          if (entry.stage === "tool_result") {
            const rawId = entry.tool_call_id?.trim() || "";
            const id =
              toolIds.get(rawId) ||
              `full-duplex-core-${jobId}-${rawId || `sequence-${entry.sequence}`}`;
            const nativePayload = entry.tool_payload;
            const normalized = normalizeToolResultPayload(nativePayload || {
              tool_name: entry.tool_name,
              result: toolResultText(entry.tool_result, entry.detail || ""),
              success: entry.tool_success !== false && entry.status !== "failed",
              summary: entry.tool_summary,
            });
            if (entry.status === "failed") {
              normalized.success = false;
              const receipt = nativePayload?.tool_result || nativePayload;
              if (receipt && typeof receipt === "object" && "rendered_result" in receipt
                && typeof receipt.rendered_result === "string") {
                normalized.result = receipt.rendered_result;
              }
            }
            emitToolResult(
              targetSessionId,
              { ...normalized, toolCallId: id },
              progressAtIso(entry),
              nativePayload
                ? (nativePayload.tool_result as Record<string, unknown> | undefined) || nativePayload
                : undefined,
            );
          }
        });

      // Final receipts can recover files that were absent from streamed progress.
      if (incoming.files?.length) emitFiles(incoming.files, Date.now());

      if (
        status === "completed" ||
        status === "failed" ||
        status === "cancelled"
      ) {
        closeReasoning(targetSessionId);
        const result = conversationJobsRef.current.takeResult(jobId);
        if (result) {
          onConversationItem(
            targetSessionId,
            "assistant",
            result,
            "tool_result",
          );
          persistTimelineEvent(targetSessionId, {
            kind: "assistant",
            content: result,
            presentation: "tool_result",
            timestamp: Date.now() / 1_000,
          });
          // Display/persistence is authoritative. Playback is optional and connection-scoped.
          if (runtimeSessionIdRef.current === targetSessionId)
            panelRef.current?.deliverToolResult(payload);
        }
      }
    },
    [
      closeReasoning,
      emitReasoning,
      emitToolCall,
      emitToolResult,
      progressAtIso,
      progressAtMs,
      onConversationItem,
      onFileItems,
      toolResultText,
    ],
  );

  const acceptQueue = useCallback(
    (snapshot: {
      search_session_id: string;
      queue_version: number;
      jobs: SearchJobPayload[];
    }) => {
      traceTaskUi("queue_received", snapshot);
      for (const payload of snapshot.jobs) {
        const existing = Object.values(
          useApplicationTaskStore.getState().sessions,
        )
          .flat()
          .find((task) => task.id === payload.job_id);
        // New versions are monotonic; retain sequence ordering for legacy hash snapshots.
        if (existing && (existing.queueVersion ?? -1) >= 2 ** 48
            && existing.queueVersion! > snapshot.queue_version) {
          traceTaskUi("queue_ignored", {
            job_id: payload.job_id, queue_version: snapshot.queue_version,
            stored_queue_version: existing.queueVersion, reason: "older_queue_version",
          });
          continue;
        }
        if (
          existing &&
          typeof existing.sequence === "number" &&
          typeof payload.sequence === "number" &&
          existing.sequence > payload.sequence
        )
          continue;
        handleCoreAgentProgress("progress", payload);
        const entry = Object.entries(
          useApplicationTaskStore.getState().sessions,
        ).find(([, tasks]) => tasks.some((item) => item.id === payload.job_id));
        const task = entry?.[1].find((item) => item.id === payload.job_id);
        if (task && entry)
          useApplicationTaskStore.getState().upsert(entry[0], {
            ...task,
            queueVersion: snapshot.queue_version,
            queuePosition: payload.queue_position,
          });
        const stored = entry && useApplicationTaskStore.getState().sessions[entry[0]]
          ?.find((item) => item.id === payload.job_id);
        traceTaskUi("queue_store_observed", {
          job_id: payload.job_id, search_session_id: snapshot.search_session_id,
          queue_version: snapshot.queue_version, queue_position: payload.queue_position,
          stored_status: stored?.status, stored_sequence: stored?.sequence,
          stored_queue_version: stored?.queueVersion, stored_queue_position: stored?.queuePosition,
        });
      }
    },
    [handleCoreAgentProgress],
  );

  useEffect(() => {
    const off = webClient.on<{
      search_session_id: string;
      queue_version: number;
      jobs: SearchJobPayload[];
    }>("video.search.queue", ({ payload }) => acceptQueue(payload));
    const unregister = registerApplicationTaskController(
      "video-duplex",
      async (task, action, beforeId) => {
        traceTaskUi("control_sent", {
          job_id: task.id, action, before_job_id: beforeId,
          search_session_id: task.searchSessionId, queue_version: task.queueVersion,
        });
        try {
          const result = await webRequest<{
            search_session_id: string;
            queue_version: number;
            jobs: SearchJobPayload[];
          }>(
            "video.search.control",
            {
              job_id: task.id,
              search_session_id: task.searchSessionId,
              action,
              queue_version: task.queueVersion,
              before_job_id: beforeId,
            },
            { timeoutMs: 0 },
          );
          traceTaskUi("control_received", { action, job_id: task.id, ...result });
          acceptQueue(result);
        } catch (error) {
          traceTaskUi("control_failed", {
            job_id: task.id, action, search_session_id: task.searchSessionId,
            message: error instanceof Error ? error.message : String(error),
          });
          const entry = Object.entries(useApplicationTaskStore.getState().sessions)
            .find(([,tasks])=>tasks.some(item=>item.id===task.id && item.pluginId===task.pluginId));
          const key = `${entry?.[0] || ''}:${task.id}`;
          const failureState = new DuplexFailureState({sessionId:entry?.[0]}, updated => {
            if (taskControlFailureStates.get(key) !== failureState) return;
            const current = entry && useApplicationTaskStore.getState().sessions[entry[0]]
              ?.find(item=>item.id===task.id && item.pluginId===task.pluginId);
            if (current) useApplicationTaskStore.getState().upsert(entry![0],{...current,controlFailure:updated});
            taskControlFailureStates.delete(key);
          });
          failureState.transition('task', task.failureContext?.state || task.status);
          const failure = failureState.failure('task', action, error,undefined,undefined,task.id);
          if (failure.resolution === 'waiting') {
            taskControlFailureStates.set(key,failureState);
            if (taskControlFailureStates.size > 128) taskControlFailureStates.delete(taskControlFailureStates.keys().next().value!);
            // Query only: never replay the failed mutation to discover its result.
            void webRequest<SearchJobPayload>('video.search.status',{
              job_id:task.id,search_session_id:task.searchSessionId,
            },{timeoutMs:5_000}).then(payload=>{
              if (taskControlFailureStates.get(key) === failureState) handleCoreAgentProgress('progress',payload);
            }).catch(()=>undefined);
          }
          throw new ApplicationTaskControlError(failure);
        }
      },
    );
    return () => {
      off();
      unregister();
    };
  }, [acceptQueue, handleCoreAgentProgress]);

  // Subscribe and recover both progress and final answers independently of media lifetime.
  useEffect(() => {
    const unsubscribe = (
      ["started", "progress", "completed", "failed", "cancelled"] as const
    ).map((event) =>
      webClient.on<SearchJobPayload>(`video.search.${event}`, ({ payload }) =>
        handleCoreAgentProgress(event, payload),
      ),
    );
    return () => {
      unsubscribe.forEach((off) => off());
    };
  }, [handleCoreAgentProgress]);

  useEffect(() => {
    if (!sessionId || sessionId === "new") return;
    let disposed = false;
    let loading = false;
    let refreshPending = false;
    const scope = conversationJobsRef.current.bind(sessionId);
    const recover = async () => {
      if (loading) { refreshPending = true; return; }
      loading = true;
      try {
        let offset: number | null = 0;
        while (offset !== null && !disposed) {
          const page: { jobs: SearchJobPayload[]; next_offset: number | null } =
            await webRequest("video.search.list", { search_session_id: scope, offset });
          for (const job of page.jobs) {
            if (!disposed) handleCoreAgentProgress("progress", { ...job, replay: true });
          }
          offset = page.next_offset;
        }
      } catch { /* Reconnect or the next history load retries the snapshot. */ }
      finally {
        loading = false;
        if (refreshPending && !disposed) { refreshPending = false; void recover(); }
      }
    };
    void recover();
    const offConnection = webClient.onStateChange((state) => {
      if (state === "ready") void retryConversationHistory(sessionId);
      if (state === "ready") void recover();
    });
    const offHistory = useChatStore.subscribe((state, previous) => {
      if (previous.runtimes[sessionId]?.isLoadingHistory && !state.runtimes[sessionId]?.isLoadingHistory)
        void recover();
    });
    return () => { disposed = true; offConnection(); offHistory(); };
  }, [sessionId, handleCoreAgentProgress]);

  // The native question queue owns both typed and delegated cards, including history restoration.
  const chatApprovalsRef = useRef(new Map<string, { request_id: string; duplexJobId?: string; source?: string; questions?: unknown[] }>());
  const syncChatApprovals = useCallback(() => {
    const target = runtimeSessionIdRef.current;
    const pending = new Map<string, { request_id: string; duplexJobId?: string; source?: string; questions?: unknown[] }>();
    for (const card of ((target && useChatStore.getState().getRuntime(target)?.pendingQuestions) || []).slice(0, 1)) {
      if (card.source !== "permission_interrupt" && (APPROVAL_SOURCES.has(card.source || "")
          || ["", "ask_user", "ask_user_interrupt"].includes(card.source || ""))) pending.set(card.request_id, card);
    }
    for (const [id, card] of chatApprovalsRef.current)
      if (!pending.has(id)) panelRef.current?.deliverChatApproval({ ...card, state: "answered" });
    for (const [id, card] of pending)
      if (!chatApprovalsRef.current.has(id)) panelRef.current?.deliverChatApproval({ ...card, state: "pending" });
    chatApprovalsRef.current = pending;
  }, []);
  useEffect(() => useChatStore.subscribe(syncChatApprovals), [syncChatApprovals]);

  const setPanelRef = useCallback((panel: VideoLivePanelHandle | null) => {
    panelRef.current = panel;
    registerTaskFullDuplexController(panel, async (targetSessionId) => {
      runtimeSessionIdRef.current = targetSessionId;
      chatApprovalsRef.current = new Map();
      syncChatApprovals();
      void retryConversationHistory(targetSessionId);
      return conversationJobsRef.current.bind(targetSessionId);
    }, cancelSessionTasks);
  }, [syncChatApprovals]);

  useEffect(
    () => () => {
      registerTaskFullDuplexController(null);
      panelRef.current?.stop();
    },
    [],
  );

  useEffect(() => {
    if (!enabled) {
      stopTaskFullDuplex();
      runtimeSessionIdRef.current = null;
    }
  }, [enabled]);

  return (
    <>
    <TaskFullDuplexControls />
    <VideoLivePanel
      ref={setPanelRef}
      prepareConversation={async (text) => {
        const target = await ensureTaskFullDuplexConversation(text);
        return target ? conversationJobsRef.current.bind(target) : undefined;
      }}
      onConversationItem={async (role, text, presentation) => {
        const run = getTaskFullDuplexRun();
        let targetSessionId = runtimeSessionIdRef.current || sessionId;
        if (!targetSessionId || targetSessionId === "new")
          targetSessionId = await ensureTaskFullDuplexConversation(role === "user" ? text : undefined)
            .catch((error) => { const state = new DuplexFailureState({run}); state.transition('runtime',getTaskFullDuplexRuntimeSnapshot().state); setTaskFullDuplexRuntimeFailure(state.failure('runtime','create_conversation',error)); return null; });
        if (run !== getTaskFullDuplexRun() || !targetSessionId || targetSessionId === "new") return;
        onConversationItem(targetSessionId, role, text, presentation);
        persistTimelineEvent(targetSessionId, {
          kind: role,
          content: text,
          presentation,
          timestamp: Date.now() / 1_000,
        });
      }}
      onAssistantStream={async (update) => {
        const run = getTaskFullDuplexRun();
        let targetSessionId = runtimeSessionIdRef.current || sessionId;
        if (!targetSessionId || targetSessionId === "new")
          targetSessionId = await ensureTaskFullDuplexConversation()
            .catch((error) => { const state = new DuplexFailureState({run}); state.transition('runtime',getTaskFullDuplexRuntimeSnapshot().state); setTaskFullDuplexRuntimeFailure(state.failure('runtime','create_conversation',error)); return null; });
        if (run !== getTaskFullDuplexRun() || !targetSessionId || targetSessionId === "new") return;
        onAssistantStream(targetSessionId, update);
        if (!update.final || !update.content.trim()) return;
        const persistenceKey = `${targetSessionId}:${update.streamId}`;
        if (persistedAssistantStreamsRef.current.has(persistenceKey)) return;
        persistedAssistantStreamsRef.current.add(persistenceKey);
        if (persistedAssistantStreamsRef.current.size > 64) {
          const oldest = persistedAssistantStreamsRef.current
            .values()
            .next().value;
          if (oldest) persistedAssistantStreamsRef.current.delete(oldest);
        }
        persistTimelineEvent(targetSessionId, {
          kind: "assistant",
          content: update.content,
          timestamp: Date.now() / 1_000,
        });
      }}
      onRuntimeState={(state) => {
        if (state === "starting") persistedAssistantStreamsRef.current.clear();
        if (state === "starting" || state === "active") {
          runtimeSessionIdRef.current ||= sessionId;
        }
        if (state === "idle") runtimeSessionIdRef.current = null;
        setTaskFullDuplexRuntimeState(state);
      }}
      onScreenSharingChange={setTaskDuplexScreenSharing}
      onFailure={setTaskFullDuplexRuntimeFailure}
      onCoreAgentProgress={handleCoreAgentProgress}
    />
    </>
  );
}
