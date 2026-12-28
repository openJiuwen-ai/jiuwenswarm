import type {
  AskUserQuestionPayload,
  UserAnswer,
} from '../types';

const PERMISSION_SOURCES = new Set(['permission_interrupt']);

function boundedIdentity(value: unknown, limit: number): string | undefined {
  if (typeof value !== 'string') return undefined;
  const normalized = value.trim();
  return normalized && normalized.length <= limit ? normalized : undefined;
}

function teamApprovalIdentity(payload: AskUserQuestionPayload): string | undefined {
  const scope = payload.skill_approval_card?.agent_scope_id
    ?? (payload.teamApprovalOwner ? `team:tool:${payload.teamApprovalOwner}` : undefined);
  if (payload.source !== 'permission_interrupt' || typeof scope !== 'string' || !scope.startsWith('team:')
    || !boundedIdentity(payload.interruptId, 512) || !boundedIdentity(payload.request_id, 512)) return undefined;
  return JSON.stringify([scope, payload.interruptId, payload.request_id]);
}

export function pendingQuestionIdentity(payload: AskUserQuestionPayload): string | undefined {
  if (PERMISSION_SOURCES.has(payload.source ?? '')) {
    const kind = permissionQuestionKind(payload.questions);
    if (!kind) return undefined;
    if (kind === 'smart') {
      return `permission\u0000${boundedIdentity(payload.questions[0].card_id, 512)}`;
    }
  }
  const team = teamApprovalIdentity(payload);
  if (team) return team;
  const requestId = boundedIdentity(payload.request_id, 512);
  if (!requestId) return undefined;
  return `interaction\u0000${payload.source ?? ''}\u0000${requestId}`;
}

export function permissionQuestionKind(
  questions: AskUserQuestionPayload['questions'],
): 'legacy' | 'smart' | undefined {
  if (
    !Array.isArray(questions) || !questions.length ||
    questions.some((question) => !question || typeof question !== 'object' || Array.isArray(question))
  ) return undefined;
  if (questions.every((question) => !Object.prototype.hasOwnProperty.call(question, 'card_id'))) {
    return 'legacy';
  }
  return questions.length === 1 && boundedIdentity(questions[0].card_id, 512) ? 'smart' : undefined;
}

export function enqueuePendingQuestions(
  queue: readonly AskUserQuestionPayload[],
  payload: AskUserQuestionPayload,
): AskUserQuestionPayload[] {
  const next = [...queue];
  const identity = pendingQuestionIdentity(payload);
  if (!identity) return next;
  const existing = next.findIndex((candidate) => pendingQuestionIdentity(candidate) === identity);
  if (existing >= 0) next[existing] = payload;
  else next.push(payload);
  return next;
}

export function clearPermissionQuestions(
  queue: readonly AskUserQuestionPayload[],
): AskUserQuestionPayload[] {
  return queue.filter((item) => !PERMISSION_SOURCES.has(item.source ?? ''));
}

export function shouldClearPermissionQuestionsForLifecycleEvent(
  event: 'retract' | 'pause' | 'cancel' | 'supplement',
  success = true,
): boolean {
  return event === 'retract' || (success && (event === 'cancel' || event === 'supplement'));
}

export function consumePendingQuestion(
  queue: readonly AskUserQuestionPayload[],
  payload: AskUserQuestionPayload,
): AskUserQuestionPayload[] {
  const identity = pendingQuestionIdentity(payload);
  if (!identity) return [...queue];
  const index = queue.findIndex((candidate) => pendingQuestionIdentity(candidate) === identity);
  if (index < 0) return [...queue];
  return [...queue.slice(0, index), ...queue.slice(index + 1)];
}

// ask_user 答完后，后端 runtime 快照仍可能带着这道题（例如 Team 作答未清理
// 根执行的等待状态），webClient 恢复执行时会把它当实时事件重新派发。按会话
// 记住已答的 request_id，入队前过滤，避免同一道题反复弹出。
const ASK_USER_SOURCE = 'ask_user_interrupt';
const ANSWERED_QUESTION_LIMIT = 512;
const answeredQuestionKeys = new Set<string>();

function answeredQuestionKey(sessionId: string, requestId: string): string {
  return `${sessionId}\u0000${requestId}`;
}

// A team snapshot requested before delivery can still arrive after the answer.
export function markTeamApprovalAnswered(sessionId: string, payload: AskUserQuestionPayload): void {
  const team = teamApprovalIdentity(payload);
  if (team && sessionId) rememberAnsweredKey(JSON.stringify([sessionId, team]));
}

function rememberAnsweredKey(key: string): void {
  answeredQuestionKeys.delete(key);
  answeredQuestionKeys.add(key);
  if (answeredQuestionKeys.size > ANSWERED_QUESTION_LIMIT) {
    const oldest = answeredQuestionKeys.values().next().value;
    if (oldest !== undefined) answeredQuestionKeys.delete(oldest);
  }
}

export function markQuestionsAnswered(sessionId: string, requestIds: Iterable<string>): void {
  for (const raw of requestIds) {
    const requestId = boundedIdentity(raw, 512);
    if (!sessionId || !requestId) continue;
    rememberAnsweredKey(answeredQuestionKey(sessionId, requestId));
  }
}

/** History echoes are identified by session/request even when source was not persisted. */
export function isQuestionAnswered(sessionId: string, rawRequestId: string): boolean {
  const requestId = boundedIdentity(rawRequestId, 512);
  return Boolean(requestId && answeredQuestionKeys.has(answeredQuestionKey(sessionId, requestId)));
}

export function isAnsweredAskUserQuestion(
  sessionId: string,
  payload: AskUserQuestionPayload,
): boolean {
  const team = teamApprovalIdentity(payload);
  if (team) return answeredQuestionKeys.has(JSON.stringify([sessionId, team]));
  if (payload.source !== ASK_USER_SOURCE) return false;
  return isQuestionAnswered(sessionId, payload.request_id);
}

export function dropAnsweredAskUserQuestions(
  sessionId: string,
  queue: readonly AskUserQuestionPayload[],
): AskUserQuestionPayload[] {
  return queue.filter((item) => !isAnsweredAskUserQuestion(sessionId, item));
}

export function bindPendingPermissionCard(
  answers: UserAnswer[],
  questions: AskUserQuestionPayload['questions'],
): UserAnswer[] {
  const kind = permissionQuestionKind(questions);
  if (!kind || !answers.length || (kind === 'smart' && answers.length !== 1)) return [];
  if (kind === 'legacy') {
    return answers.map((answer) => {
      const bound = { ...answer };
      delete bound.card_id;
      return bound;
    });
  }
  const cardId = boundedIdentity(questions[0]?.card_id, 512);
  if (!cardId) return [];
  const answer = { ...answers[0] };
  delete answer.card_id;
  return [{ ...answer, card_id: cardId }];
}

const SWARMFLOW_HUMAN_SOURCE = 'swarmflow_human';

/**
 * Detect a swarmflow human reply that arrived after the session's team runtime
 * was gone: the failure surfaces as a chat.error carrying the reply receipt's
 * own `ok: false` plus the raw `not_active` code. Other team paths that can
 * surface the same code (their payloads carry different markers) stay on the
 * normal error path.
 */
export function isStaleSwarmflowHumanReply(payload: { error?: unknown; ok?: unknown }): boolean {
  return typeof payload.error === 'string'
    && payload.error === 'not_active'
    && payload.ok === false;
}

/** Swarmflow human prompts that a stale reply invalidates for the session. */
export function swarmflowHumanQuestions(
  queue: readonly AskUserQuestionPayload[],
): AskUserQuestionPayload[] {
  return queue.filter((item) => item.source === SWARMFLOW_HUMAN_SOURCE);
}
