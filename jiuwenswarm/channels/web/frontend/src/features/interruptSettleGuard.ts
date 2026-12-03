/**
 * 权威终态后的 metadata 快照守卫（pause/cancel、Goal 或普通轮次完成）。
 *
 * pause/cancel ack 已经权威收尾本轮时，worker 运行态快照可能滞后于收尾
 * （leader 流记录未退役、team 轮未排空），session.get_metadata 会继续报
 * processing。若前端允许这个快照回写 isProcessing，停止按钮会在
 * 「点停止 → ack 收尾 → 快照拉回 processing」的环里永久卡死。
 *
 * 守卫语义：pause/cancel 或 Goal 终态已收尾的会话内，快照的
 * processing=true 不得点亮本地状态；窗口在收到真实
 * processing_status(true)（带 event_type 的线帧）或用户发起新一轮发送时
 * 结束。断线重连后的首次快照（allowDowngrade）不受此守卫约束——那是恢复
 * 运行态的合法通道。
 */

/**
 * metadata 快照是否允许把本地 processing 拉起来。
 *
 * @param metadataIsProcessing 快照报告的 is_processing
 * @param interruptSettled 本会话是否存在未结束的权威收尾窗口
 * @param allowDowngrade 断线重连后的首次快照（允许快照纠正运行态）
 */
export function maySnapshotRelightProcessing(
  metadataIsProcessing: boolean,
  interruptSettled: boolean,
  allowDowngrade: boolean,
): boolean {
  if (!metadataIsProcessing) return true;
  if (!interruptSettled) return true;
  // A reconnect snapshot is the legitimate channel to restore a running
  // turn whose terminal events were lost while disconnected.
  return allowDowngrade;
}

/**
 * processing_status(true) 事件帧是否允许点亮 processing。
 *
 * webClient 的 resumeExecutions 会用快照结果合成无 event_type 的
 * processing_status 事件；interrupt 刚收尾时这类合成帧是滞后快照的回声，
 * 不得重新点亮。真实线帧带 event_type，放行并结束收尾窗口。
 */
export function mayProcessingTrueFrameRelight(
  hasEventType: boolean,
  interruptSettled: boolean,
): boolean {
  if (hasEventType) return true;
  return !interruptSettled;
}

/**
 * worker 实例变化是否应当作为执行中断报给用户。
 *
 * 旧的 resume cursor 在 worker 更换后必然失效，只能说明需要重拉历史；
 * 只有后端或本地仍存在活跃执行时，才代表这一轮确实被中断。
 */
export function shouldReportWorkerInterruption(
  snapshotInterrupted: boolean,
  metadataIsProcessing: boolean,
  localForegroundIsProcessing: boolean,
): boolean {
  return snapshotInterrupted && (metadataIsProcessing || localForegroundIsProcessing);
}

interface ProcessingRoundIdentity {
  requestId: string | undefined;
  roundId: string | undefined;
  executionId: string | undefined;
  ownerExecutionId?: string;
  ownerRequestId?: string;
  worker: string | undefined;
  sequence: number | undefined;
  revision: number;
}

interface ProcessingRoundState {
  start?: ProcessingRoundIdentity;
  settled: ProcessingRoundIdentity[];
  effectsRevision?: number;
  settlementEpoch?: number;
}

function processingRoundIdentity(
  payload: Record<string, unknown>,
  revision: number,
): ProcessingRoundIdentity {
  const text = (value: unknown): string | undefined =>
    typeof value === 'string' && value.trim() ? value.trim() : undefined;
  const round = payload.round_id ?? payload.rid;
  const marker = payload.runtime_event as Record<string, unknown> | undefined;
  return {
    requestId: text(payload.turn_request_id) ?? text(payload.request_id),
    roundId: typeof round === 'number' && Number.isFinite(round) ? String(round) : text(round),
    executionId: text(payload.execution_id),
    worker: text(marker?.worker_instance),
    sequence: typeof marker?.sequence === 'number' ? marker.sequence : undefined,
    revision,
  };
}

/** Attribute delayed lifecycle frames without treating an observer as a new owner. */
export class ProcessingRoundGuard {
  private sessions = new Map<string, ProcessingRoundState>();

  accepts(
    sessionId: string,
    payload: Record<string, unknown>,
    context: {
      revision: number;
      ownerRequestId: string | undefined;
      localSendPending: boolean;
      pendingRequestId: string | undefined;
    },
  ): boolean {
    if (payload.runtime_recovery_revision !== undefined) return true;
    let state = this.sessions.get(sessionId);
    if (
      state &&
      Math.max(state.start?.revision ?? 0, state.settled[state.settled.length - 1]?.revision ?? 0) > context.revision
    ) {
      this.sessions.delete(sessionId);
      state = undefined;
    }
    const incoming = processingRoundIdentity(payload, context.revision);
    if (
      context.localSendPending && payload.is_processing === false &&
      (!context.pendingRequestId || incoming.requestId !== context.pendingRequestId)
    ) return false;
    const start = state?.start;
    const sameWorker = (other: ProcessingRoundIdentity): boolean =>
      !incoming.worker || !other.worker || incoming.worker === other.worker;
    if (
      start && incoming.worker && incoming.worker === start.worker &&
      incoming.sequence !== undefined && start.sequence !== undefined && incoming.sequence < start.sequence
    ) {
      return false;
    }
    const currentRequest = context.localSendPending ? context.pendingRequestId : context.ownerRequestId;
    // Only a previously settled identity proves that a mismatched request is
    // old. An unfamiliar observer request can still deliver this round's idle.
    return !state?.settled.some((settled) => {
      if (settled.revision >= context.revision || !sameWorker(settled)) return false;
      if (incoming.roundId && settled.roundId && incoming.roundId !== settled.roundId) return false;
      const matchesRequest = incoming.requestId && settled.requestId
        ? incoming.requestId === settled.requestId
        : incoming.executionId && incoming.executionId === settled.executionId &&
          incoming.roundId !== undefined && incoming.roundId === settled.roundId;
      const matchesOldRound = incoming.roundId && incoming.roundId === settled.roundId &&
        start?.roundId && sameWorker(start) && start.roundId !== incoming.roundId;
      if (!matchesRequest && !matchesOldRound) return false;
      return (context.localSendPending && !currentRequest) ||
        (currentRequest && incoming.requestId && currentRequest !== incoming.requestId) ||
        (start && sameWorker(start) && start.roundId && incoming.roundId && start.roundId !== incoming.roundId);
    });
  }

  observe(sessionId: string, payload: Record<string, unknown>, revision: number, settlementEpoch?: number): void {
    const marker = payload.runtime_event as Record<string, unknown> | undefined;
    if (payload.runtime_recovery_revision !== undefined || marker?.replayed === true) return;
    const identity = processingRoundIdentity(payload, revision);
    const state: ProcessingRoundState = this.sessions.get(sessionId) ?? { settled: [] };
    if (payload.is_processing === true && typeof payload.event_type === 'string') {
      state.start = identity;
      state.settlementEpoch = undefined;
    } else if (payload.is_processing === false && payload.is_complete === true) {
      identity.ownerExecutionId = state.start?.revision === revision ? state.start.executionId : undefined;
      identity.ownerRequestId = state.start?.revision === revision ? state.start.requestId : undefined;
      state.settled.push(identity);
      state.settlementEpoch = settlementEpoch;
      if (state.settled.length > 32) state.settled.shift();
    } else {
      return;
    }
    this.sessions.delete(sessionId);
    this.sessions.set(sessionId, state);
    if (this.sessions.size > 256) this.sessions.delete(this.sessions.keys().next().value!);
  }

  recoverFromSnapshot(
    sessionId: string,
    payload: Record<string, unknown>,
    revision: number,
    settlementEpoch: number,
  ): ProcessingRoundIdentity | undefined {
    const state = this.sessions.get(sessionId);
    const settled = state?.settled.filter((item) => item.revision === revision) ?? [];
    if (!state || !settled.length || state.settlementEpoch !== settlementEpoch) return;
    if (payload.is_processing !== true || payload.recovery_pending === true) return;
    if (payload.runtime_recovery_revision !== revision) return;
    if (payload.runtime_recovery_settlement !== settlementEpoch) return;
    const worker = typeof payload.worker_instance === 'string' ? payload.worker_instance : undefined;
    const latest = settled[settled.length - 1];
    if (!worker || !latest.worker) return;
    if (typeof payload.cursor !== 'number' || !Number.isSafeInteger(payload.cursor)) return;
    if (worker === latest.worker) {
      if (latest.sequence === undefined || payload.cursor < latest.sequence) return;
    }
    const record = (value: unknown): Record<string, unknown> | undefined =>
      value !== null && typeof value === 'object' ? value as Record<string, unknown> : undefined;
    const records = (value: unknown): Record<string, unknown>[] => Array.isArray(value)
      ? value.map(record).filter((item): item is Record<string, unknown> => item !== undefined) : [];
    const text = (value: unknown): string | undefined => typeof value === 'string' && value ? value : undefined;
    const executions = records(payload.executions);
    const isObserver = (execution: Record<string, unknown>): boolean =>
      execution.work_kind === 'goal_attach' || record(execution.team)?.observation_only === true;
    const observers = executions.filter(isObserver);
    const observerIds = new Set(observers.map((item) => text(item.execution_id)).filter(Boolean));
    const observerRequests = new Set(observers.map((item) => text(item.request_id)).filter(Boolean));
    const currentIdentities = [...settled];
    if (state.start?.revision === revision) currentIdentities.push(state.start);
    const identities = [...state.settled, ...currentIdentities];
    const owners = new Set(identities.flatMap((item) => [item.executionId, item.ownerExecutionId]).filter(Boolean));
    const requests = new Set(identities.flatMap((item) => [item.requestId, item.ownerRequestId]).filter(Boolean));
    // A different execution is new only relative to this round's business
    // owner. An observer or an older round cannot supply that evidence.
    const currentOwners = new Set(currentIdentities.flatMap((item) => [item.executionId, item.ownerExecutionId])
      .filter((id) => id && !observerIds.has(id)));
    const currentRequests = new Set(currentIdentities.flatMap((item) => [item.requestId, item.ownerRequestId])
      .filter((id) => id && !observerRequests.has(id)));
    const dispatches = records(payload.dispatches);
    for (const dispatch of dispatches) {
      const executionId = text(dispatch.execution_id);
      if (requests.has(text(dispatch.request_id)) && executionId) owners.add(executionId);
      if (currentRequests.has(text(dispatch.request_id)) && executionId && !observerIds.has(executionId)) {
        currentOwners.add(executionId);
      }
    }
    for (const execution of executions) {
      const executionId = text(execution.execution_id);
      const requestId = text(execution.request_id);
      const rootRequestId = text(execution.root_request_id) ?? requestId;
      if (owners.has(executionId)) requests.add(rootRequestId);
      if (requests.has(requestId) || requests.has(rootRequestId)) {
        if (executionId) owners.add(executionId);
      }
      if (currentRequests.has(requestId) || currentRequests.has(rootRequestId)) {
        if (executionId && !isObserver(execution)) currentOwners.add(executionId);
      }
    }
    if (!currentOwners.size) return;
    const current = executions.find((execution) => {
      if (execution.session_id !== undefined && execution.session_id !== sessionId) return false;
      if (!['queued', 'running', 'waiting_for_control'].includes(String(execution.state))) return false;
      if (isObserver(execution) || execution.cancellation_requested === true) return false;
      const executionId = text(execution.execution_id);
      const requestId = text(execution.root_request_id) ?? text(execution.request_id);
      if (!executionId || !requestId) return false;
      return !owners.has(executionId) && !requests.has(requestId);
    });
    if (!current) return;
    const identity: ProcessingRoundIdentity = {
      requestId: text(current.root_request_id) ?? text(current.request_id),
      executionId: text(current.execution_id),
      worker,
      sequence: payload.cursor,
      roundId: undefined,
      revision: revision + 1,
    };
    state.start = identity;
    state.settlementEpoch = undefined;
    return identity;
  }

  claimCompletionEffects(sessionId: string, revision: number): boolean {
    const state = this.sessions.get(sessionId);
    if (!state || state.effectsRevision === revision) return false;
    state.effectsRevision = revision;
    return true;
  }
}
