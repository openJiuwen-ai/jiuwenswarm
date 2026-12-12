export type FailureCode = 'unknown' | 'authentication' | 'access' | 'quota' | 'permission' | 'timeout'
  | 'address' | 'connection' | 'unsupported' | 'configuration' | 'parameter' | 'service'
  | 'screen_limit' | 'first_frame' | 'not_ready' | 'cancelled';

export interface ApplicationFailure {
  kind: 'application_failure';
  version: 1;
  namespace: string;
  domain: string;
  from: string;
  to: string;
  operation: string;
  code: FailureCode;
  reasonKey?: string;
  result?: FailureCode | 'failed' | 'closed';
  transitionConfirmed?: boolean;
  id?: string;
  revision?: number;
  correlation?: string;
  resolution?: 'confirmed' | 'waiting' | 'untracked';
  waitingFor?: string[];
  trackingIssue?: 'missing_rule' | 'missing_state';
  detail: string;
  scope?: { run?: number; sessionId?: string };
}

/** A typed boundary carries the snapshot taken before cleanup, never a translated summary. */
export class ApplicationFailureError extends Error {
  constructor(readonly failure: ApplicationFailure) {
    super(failure.detail);
    this.name = 'ApplicationFailureError';
  }
}

export function isApplicationFailure(value: unknown): value is ApplicationFailure {
  if (!value || typeof value !== 'object') return false;
  const data = value as Record<string, unknown>;
  return data.kind === 'application_failure' && data.version === 1
    && ['namespace', 'domain', 'from', 'to', 'operation', 'code', 'detail'].every(key => typeof data[key] === 'string');
}

export function formatApplicationFailure(failure: ApplicationFailure,
  translate: (key: string, options?: Record<string, string>) => string): string {
  const base = failure.namespace;
  const reason = translate(`${base}.reason.${failure.code === 'unknown' ? failure.domain : failure.code}`, {
    defaultValue: translate(`${base}.reason.${failure.domain}`, {
      defaultValue: translate(`${base}.reason.unknown`),
    }),
  });
  if (base !== 'videoLive.failure') return reason;
  if ((failure.revision || 0) > 0 && failure.resolution === 'confirmed') {
    const observed = translate(`${base}.summary.observed.${failure.domain}.${failure.to}`, {
      defaultValue: '',
      operation: translate(`${base}.operation.${failure.operation}`, { defaultValue: translate(`${base}.operation.unknown`) }),
      state: translate(`${base}.state.${failure.to}`, { defaultValue: translate(`${base}.state.unknown`) }),
    });
    if (observed) return observed;
  }
  const fallback = failure.code === 'unknown'
    ? translate(`${base}.summary.operation.${failure.operation}`, { defaultValue: reason })
    : translate(`${base}.summary.operationCause.${failure.operation}`, { reason, defaultValue: reason });
  if (!failure.reasonKey) return fallback;
  const specific = translate(`${base}.summary.specific.${failure.reasonKey}`, { reason, defaultValue: '' });
  if (!specific) return fallback;
  return failure.operation === 'socket_closed'
    ? translate(`${base}.summary.operationCause.socket_closed`, { reason: specific, defaultValue: fallback })
    : specific;
}

export function formatApplicationFailureContext(failure: ApplicationFailure,
  translate: (key: string, options?: Record<string, string>) => string): string {
  const base = failure.namespace;
  const label = (kind: string, value: string) => translate(`${base}.${kind}.${value}`, {
    defaultValue: translate(`${base}.${kind}.unknown`),
  });
  const from = label('state', failure.from);
  const confirmed = failure.transitionConfirmed ?? (failure.from !== failure.to && failure.to !== 'unknown');
  const to = failure.resolution === 'untracked' || !confirmed ? translate(`${base}.trackingIncomplete`)
    : label('state', failure.to);
  const result = label('result', failure.result || failure.code);
  return translate(`${base}.context`, {
    domain: label('domain', failure.domain), from,
    transition: `${result} → ${to}`,
    operation: label('operation', failure.operation),
  });
}
