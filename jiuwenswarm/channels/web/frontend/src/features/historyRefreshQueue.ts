import type { AskUserQuestionPayload } from '../types/websocket';

type PendingQuestions = readonly Pick<AskUserQuestionPayload, 'planApprovalKind'>[];

export function hasPendingPlanApproval(questions?: PendingQuestions): boolean {
  return questions?.some((question) => question.planApprovalKind === 'plan_approval') ?? false;
}

/** Coalesce recovery notifications without replacing a live turn or history load. */
export class HistoryRefreshQueue {
  private pending = new Set<string>();

  request(sessionId: string): void {
    this.pending.add(sessionId);
  }

  has(sessionId: string): boolean {
    return this.pending.has(sessionId);
  }

  shouldRetryAfterApproval(sessionId: string, before?: PendingQuestions, after?: PendingQuestions): boolean {
    if (before === after || !this.pending.has(sessionId)) return false;
    return hasPendingPlanApproval(before) && !hasPendingPlanApproval(after);
  }

  take(sessionId: string, busy: boolean, questions?: PendingQuestions): boolean {
    if (busy || !this.pending.has(sessionId) || hasPendingPlanApproval(questions)) return false;
    this.pending.delete(sessionId);
    return true;
  }
}
