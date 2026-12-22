import type {
  ReaEnhancedInstallResult,
  ReaSetupJob,
  ReaSetupScan,
} from './types';

export const ACTIVE_INSTALL_JOB_STORAGE_KEY = 'reaSetup.activeJob.v2';
export const SCAN_CACHE_STORAGE_KEY = 'reaSetup.scan.v5';
export const REMAINING_DISPLAY_INTERVAL_MS = 30000;

export type ReaSetupRequestFailure = 'stale-job' | 'retryable' | 'fatal';

type ReaSetupError = {
  code?: unknown;
  message?: unknown;
  retriable?: unknown;
};

type Sleep = (milliseconds: number) => Promise<void>;

const RETRYABLE_REA_SETUP_ERROR_CODES = new Set([
  'CONTEXT_CHANGED',
  'HTTP_ERROR',
  'REQUEST_TIMEOUT',
  'SERVICE_UNAVAILABLE',
  'WS_CONNECT_TIMEOUT',
  'WS_DISCONNECTED',
  'WS_NOT_READY',
]);

export type VisualState =
  | 'available'
  | 'installing'
  | 'verifying'
  | 'needsAction'
  | 'unsupported'
  | 'notInstalled'
  | 'partial'
  | 'failed';

export function normalizeCapabilityMemberVisualState(
  state: VisualState,
): VisualState {
  return state === 'partial' ? 'available' : state;
}

export interface ReaSetupVisualStats {
  total: number;
  available: number;
  partial: number;
  installed: number;
  installing: number;
  needsAction: number;
  notInstalled: number;
  unsupported: number;
  failed: number;
}

export function summarizeReaSetupVisualStates(
  states: readonly VisualState[],
  includePartialAsInstalled = false,
): ReaSetupVisualStats {
  return {
    total: states.length,
    available: states.filter((state) => state === 'available').length,
    partial: states.filter((state) => state === 'partial').length,
    installed: states.filter(
      (state) => state === 'available' || (includePartialAsInstalled && state === 'partial'),
    ).length,
    installing: states.filter(
      (state) => state === 'installing' || state === 'verifying',
    ).length,
    needsAction: states.filter((state) => state === 'needsAction').length,
    notInstalled: states.filter(
      (state) => (
        state === 'notInstalled'
        || (!includePartialAsInstalled && state === 'partial')
      ),
    ).length,
    unsupported: states.filter((state) => state === 'unsupported').length,
    failed: states.filter((state) => state === 'failed').length,
  };
}

export function isReaSetupGroupComplete(stats: ReaSetupVisualStats): boolean {
  const applicable = stats.total - stats.unsupported;
  return applicable > 0
    && stats.installed === applicable
    && stats.installing === 0
    && stats.needsAction === 0
    && stats.notInstalled === 0
    && stats.failed === 0;
}

export function isReaSetupCardsComplete(
  cards: readonly {
    visualState: VisualState;
    members: readonly { visualState: VisualState }[];
  }[],
): boolean {
  const applicable = cards.filter((card) => card.visualState !== 'unsupported');
  if (applicable.length === 0) return false;
  return applicable.every((card) => (
    card.visualState === 'available'
    || (
      card.visualState === 'partial'
      && card.members.length > 0
      && card.members.every(
        (member) => member.visualState === 'available'
          || member.visualState === 'unsupported',
      )
    )
  ));
}

export function hasPendingReaCapabilityInstall(
  cards: readonly {
    visualState: VisualState;
    members: readonly { visualState: VisualState }[];
  }[],
): boolean {
  return cards.some((card) => (
    card.visualState === 'notInstalled'
    || card.visualState === 'failed'
    || card.members.some(
      (member) => member.visualState === 'notInstalled' || member.visualState === 'failed',
    )
  ));
}

export function canConfigureReaCapability(options: {
  state: VisualState;
  memberCount: number;
  hasAssistedSetup: boolean;
}): boolean {
  return options.memberCount <= 1
    && options.hasAssistedSetup
    && options.state !== 'unsupported'
    && options.state !== 'installing'
    && options.state !== 'verifying';
}

export function isReaCapabilityManuallyConfigurable(options: {
  hasAssistedSetup: boolean;
  installMode?: string;
  installSupported?: boolean;
  autoInstall?: boolean;
}): boolean {
  if (!options.hasAssistedSetup) return false;
  if (['manual', 'manual_license', 'system'].includes(options.installMode ?? '')) {
    return true;
  }
  return options.installSupported === false && options.autoInstall === false;
}

export function shouldShowReaCapabilityGuide(options: {
  configureVisible: boolean;
  guideActionCount: number;
  id: string;
  state: VisualState;
  memberCount: number;
}): boolean {
  if (options.configureVisible) return false;
  if (options.id === 'hopper') return true;
  return options.guideActionCount > 0
    || options.state === 'partial'
    || (
      options.memberCount > 1
      && options.state === 'needsAction'
    )
    || options.state === 'unsupported'
    || options.state === 'failed';
}

type JobStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

export function readCachedReaSetupScan(storage: JobStorage | null): ReaSetupScan | null {
  if (!storage) return null;
  try {
    const raw = storage.getItem(SCAN_CACHE_STORAGE_KEY);
    if (!raw) return null;
    const value = JSON.parse(raw) as Partial<ReaSetupScan>;
    if (
      typeof value.ready !== 'boolean'
      || !value.platform_id
      || !Array.isArray(value.base)
      || !Array.isArray(value.enhanced)
      || !Array.isArray(value.enhanced_plan)
    ) {
      storage.removeItem(SCAN_CACHE_STORAGE_KEY);
      return null;
    }
    return value as ReaSetupScan;
  } catch {
    storage.removeItem(SCAN_CACHE_STORAGE_KEY);
    return null;
  }
}

export function writeCachedReaSetupScan(storage: JobStorage | null, scan: ReaSetupScan): void {
  if (!storage) return;
  try {
    storage.setItem(SCAN_CACHE_STORAGE_KEY, JSON.stringify(scan));
  } catch {
    // Cache is best effort and never authoritative.
  }
}

export function clearCachedReaSetupScan(storage: JobStorage | null): void {
  if (!storage) return;
  try {
    storage.removeItem(SCAN_CACHE_STORAGE_KEY);
  } catch {
    // Storage can be unavailable in restricted browser contexts.
  }
}

function isActiveStatus(status: ReaSetupJob['status'] | undefined): boolean {
  return status === 'queued' || status === 'running';
}

export function classifyCompletedReaSetupJob(
  job: Pick<ReaSetupJob, 'status' | 'error'>,
): 'cancelled' | 'error' | null {
  if (job.status === 'cancelled') return 'cancelled';
  if (job.status === 'failed' && typeof job.error === 'string' && job.error.trim()) {
    return 'error';
  }
  return null;
}

const defaultSleep: Sleep = (milliseconds) =>
  new Promise((resolve) => setTimeout(resolve, milliseconds));

export function classifyReaSetupRequestError(error: unknown): ReaSetupRequestFailure {
  if (!error || typeof error !== 'object') return 'fatal';
  const candidate = error as ReaSetupError;
  const code = typeof candidate.code === 'string' ? candidate.code : '';
  const message = typeof candidate.message === 'string' ? candidate.message : '';
  if (
    code === 'REA_SETUP_JOB_NOT_FOUND'
    || message.includes('REA install job not found')
  ) {
    return 'stale-job';
  }
  if (candidate.retriable === true || RETRYABLE_REA_SETUP_ERROR_CODES.has(code)) {
    return 'retryable';
  }
  return 'fatal';
}

export interface PollReaSetupJobOptions {
  initial: ReaSetupJob;
  load: (jobId: string) => Promise<ReaSetupJob>;
  onUpdate: (job: ReaSetupJob) => void;
  onStale: () => void | Promise<void>;
  isCurrent?: () => boolean;
  onTransientFailure?: (error: unknown) => void;
  pollIntervalMs?: number;
  retryIntervalMs?: number;
  sleep?: Sleep;
}

export async function pollReaSetupJob({
  initial,
  load,
  onUpdate,
  onStale,
  isCurrent = () => true,
  onTransientFailure,
  pollIntervalMs = 750,
  retryIntervalMs = 1500,
  sleep = defaultSleep,
}: PollReaSetupJobOptions): Promise<ReaSetupJob | null> {
  let current = initial;
  onUpdate(current);
  while (isActiveStatus(current.status) && isCurrent()) {
    await sleep(pollIntervalMs);
    if (!isCurrent()) return current;
    for (;;) {
      try {
        current = await load(current.job_id);
        break;
      } catch (error) {
        const failure = classifyReaSetupRequestError(error);
        if (failure === 'stale-job') {
          if (isCurrent()) await onStale();
          return null;
        }
        if (failure === 'retryable') {
          if (!isCurrent()) return current;
          onTransientFailure?.(error);
          await sleep(retryIntervalMs);
          if (!isCurrent()) return current;
          continue;
        }
        throw error;
      }
    }
    if (!isCurrent()) return current;
    onUpdate(current);
  }
  return current;
}

export interface CancelReaSetupJobOptions {
  jobId: string;
  cancel: (jobId: string) => Promise<ReaSetupJob>;
  onStale: () => void | Promise<void>;
  isCurrent?: () => boolean;
  retryIntervalMs?: number;
  sleep?: Sleep;
}

export async function cancelReaSetupJob({
  jobId,
  cancel,
  onStale,
  isCurrent = () => true,
  retryIntervalMs = 1500,
  sleep = defaultSleep,
}: CancelReaSetupJobOptions): Promise<ReaSetupJob | null> {
  while (isCurrent()) {
    try {
      return await cancel(jobId);
    } catch (error) {
      const failure = classifyReaSetupRequestError(error);
      if (failure === 'stale-job') {
        if (isCurrent()) await onStale();
        return null;
      }
      if (failure === 'retryable') {
        await sleep(retryIntervalMs);
        continue;
      }
      throw error;
    }
  }
  return null;
}

export function readPersistedActiveJob(storage: JobStorage | null): ReaSetupJob | null {
  if (!storage) return null;
  try {
    const raw = storage.getItem(ACTIVE_INSTALL_JOB_STORAGE_KEY);
    if (!raw) return null;
    const value = JSON.parse(raw) as Partial<ReaSetupJob>;
    if (
      !value.job_id
      || (value.kind !== 'base' && value.kind !== 'enhanced')
      || !isActiveStatus(value.status)
      || typeof value.started_at !== 'number'
    ) {
      storage.removeItem(ACTIVE_INSTALL_JOB_STORAGE_KEY);
      return null;
    }
    return value as ReaSetupJob;
  } catch {
    storage.removeItem(ACTIVE_INSTALL_JOB_STORAGE_KEY);
    return null;
  }
}

export function persistActiveJob(storage: JobStorage | null, job: ReaSetupJob | null): void {
  if (!storage) return;
  try {
    if (!job || !isActiveStatus(job.status)) {
      storage.removeItem(ACTIVE_INSTALL_JOB_STORAGE_KEY);
      return;
    }
    storage.setItem(ACTIVE_INSTALL_JOB_STORAGE_KEY, JSON.stringify(job));
  } catch {
    // Persistence is best effort when local storage is unavailable.
  }
}

function positiveNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : null;
}

export function estimateRemainingSeconds(
  job: ReaSetupJob | null,
  previousSeconds: number | null = null,
): number | null {
  if (!job || !isActiveStatus(job.status)) return null;
  const detail = job.detail;
  const rate = positiveNumber(detail?.bytes_per_second);
  const cumulativeDownloaded = positiveNumber(detail?.cumulative_downloaded_bytes);
  const cumulativeTotal = positiveNumber(detail?.cumulative_total_bytes);
  if (
    rate
    && cumulativeTotal
    && cumulativeDownloaded != null
    && cumulativeTotal > cumulativeDownloaded
  ) {
    return Math.max(1, Math.ceil((cumulativeTotal - cumulativeDownloaded) / rate));
  }
  const downloadEta = positiveNumber(detail?.eta_seconds);
  if (downloadEta) return Math.max(1, Math.ceil(downloadEta));
  return previousSeconds != null ? Math.max(1, Math.round(previousSeconds)) : null;
}

export function estimatePaceRemainingSeconds(
  job: ReaSetupJob | null,
  percent: number,
  elapsedSeconds: number,
): number | null {
  if (!job || !isActiveStatus(job.status)) return null;
  const boundedPercent = Math.max(0, Math.min(100, percent));
  const estimatedMinimum = positiveNumber(job.estimated_seconds_min);
  if (elapsedSeconds < 10 || boundedPercent < 3) {
    return estimatedMinimum == null ? null : Math.max(1, Math.round(estimatedMinimum));
  }

  const pace = elapsedSeconds * (100 - boundedPercent) / Math.max(3, boundedPercent);
  const estimatedMaximum = positiveNumber(job.estimated_seconds_max);
  const minimumRemaining = Math.min(15, Math.max(5, pace * 0.15));
  const maximumRemaining = Math.max(
    minimumRemaining,
    estimatedMaximum ?? (estimatedMinimum == null ? pace * 2 : estimatedMinimum * 1.5),
  );
  return Math.max(1, Math.round(Math.max(minimumRemaining, Math.min(pace, maximumRemaining))));
}

export function mergeReaSetupScan(
  previous: ReaSetupScan | null,
  next: ReaSetupScan,
  scope: 'all' | 'base' | 'enhanced',
): ReaSetupScan {
  if (scope !== 'base') return next;
  const baseSnapshot = previous ?? next;
  return {
    ...baseSnapshot,
    ...next,
    enhanced: previous?.enhanced ?? [],
    enhanced_plan: previous?.enhanced_plan ?? [],
    capability_cards: previous?.capability_cards ?? [],
    rea_inventory_diagnostics: {
      ...(previous?.rea_inventory_diagnostics ?? {}),
      ...(next.rea_inventory_diagnostics ?? {}),
    },
  };
}

export function resolveEnhancedVisualState(evidence: {
  planState?: string;
  available?: boolean | null;
  inventoryState?: string | null;
}): VisualState {
  if (evidence.available === true && evidence.inventoryState === 'configured') {
    return 'available';
  }
  if (evidence.planState === 'unsupported') return 'unsupported';
  if (evidence.planState === 'needs_action') return 'needsAction';
  if (evidence.inventoryState === 'partial') return 'partial';
  if (evidence.inventoryState === 'configured' && evidence.available === false) {
    return 'failed';
  }
  return 'notInstalled';
}

export function isEnhancedResultReady(
  result: Pick<
    ReaEnhancedInstallResult,
    'ok' | 'verified' | 'source' | 'state'
  >,
): boolean {
  return (
    (result.state === 'installed' || result.state === 'reused')
    && result.ok === true
    && (result.verified === true || result.source === 'live-mcp')
  );
}

export function resolveActiveComponentVisualState(evidence: {
  stepStates: readonly string[];
  resultState?: string;
  resultSource?: string | null;
}): VisualState | null {
  if (evidence.resultState === 'failed') return 'failed';
  if (evidence.resultState === 'needs_action') return 'needsAction';
  if (evidence.resultState === 'unsupported') return 'unsupported';
  if (evidence.stepStates.includes('failed')) return 'failed';
  if (evidence.resultSource === 'live-mcp') return 'available';
  if (evidence.stepStates.includes('running')) return 'installing';
  if (
    evidence.resultState === 'installed'
    || evidence.resultState === 'reused'
    || (
      evidence.stepStates.length > 0
      && evidence.stepStates.every((state) => state === 'succeeded' || state === 'skipped')
    )
  ) {
    return 'verifying';
  }
  return null;
}

export function aggregateCapabilityVisualState(
  memberStates: readonly VisualState[],
  options: {
    liveState?: VisualState;
    noMembersState?: VisualState;
  } = {},
): VisualState {
  if (memberStates.length === 0) {
    return options.noMembersState ?? options.liveState ?? 'notInstalled';
  }
  if (memberStates.every((state) => state === 'unsupported')) return 'unsupported';
  if (memberStates.every((state) => state === 'available')) return 'available';
  if (memberStates.some((state) => state === 'installing')) return 'installing';
  if (memberStates.some((state) => state === 'verifying')) return 'verifying';
  if (memberStates.some((state) => state === 'available')) return 'partial';
  if (memberStates.some((state) => state === 'failed')) return 'failed';
  if (options.liveState) return options.liveState;
  if (memberStates.some((state) => state === 'needsAction')) return 'needsAction';
  return 'notInstalled';
}

export function shouldShowContinueInstallCompletionHint(
  cards: readonly {
    visualState: VisualState;
    members: readonly { visualState: VisualState }[];
  }[],
): boolean {
  if (cards.length === 0) return false;
  const isTerminalState = (state: VisualState): boolean =>
    state === 'available'
    || state === 'needsAction'
    || state === 'unsupported';
  return cards.every(
    (card) =>
      isTerminalState(card.visualState)
      || (
        card.visualState === 'partial'
        && card.members.length > 0
        && card.members.every((member) => isTerminalState(member.visualState))
      ),
  );
}

export function stabilizeRemainingSeconds(
  job: ReaSetupJob | null,
  candidateSeconds: number | null,
  previousSeconds: number | null,
): number | null {
  if (!job || !isActiveStatus(job.status)) return null;
  if (candidateSeconds == null) return previousSeconds;
  if (previousSeconds == null) return Math.max(1, Math.round(candidateSeconds));

  const previous = Math.max(1, previousSeconds);
  const maximumGrowth = Math.max(previous + 30, Math.ceil(previous * 1.5));
  const boundedCandidate = Math.max(1, Math.min(candidateSeconds, maximumGrowth));
  const smoothing = boundedCandidate < previous ? 0.4 : 0.3;
  return Math.max(1, Math.round(previous + (boundedCandidate - previous) * smoothing));
}

export interface DisplayedRemainingTime {
  jobId: string;
  seconds: number;
  updatedAt: number;
}

export function selectDisplayedRemainingSeconds(
  jobId: string,
  candidateSeconds: number | null,
  previous: DisplayedRemainingTime | null,
  nowMs: number,
  minimumIntervalMs = REMAINING_DISPLAY_INTERVAL_MS,
): DisplayedRemainingTime | null {
  if (candidateSeconds == null) return null;
  if (previous?.jobId === jobId) {
    const elapsed = Math.max(0, nowMs - previous.updatedAt);
    const relativeChange =
      Math.abs(candidateSeconds - previous.seconds) / Math.max(1, previous.seconds);
    if (elapsed < minimumIntervalMs && relativeChange < 0.25) {
      return previous;
    }
    if (
      previous.seconds >= 60
      && candidateSeconds >= 60
      && Math.ceil(previous.seconds / 60) === Math.ceil(candidateSeconds / 60)
      && relativeChange < 0.35
    ) {
      return previous;
    }
  }
  return {
    jobId,
    seconds: Math.max(1, Math.round(candidateSeconds)),
    updatedAt: nowMs,
  };
}

export function formatProgressDuration(
  value: number,
): { value: number; unit: 'minutes' | 'seconds' } {
  const seconds = Math.max(1, Math.ceil(value));
  if (seconds < 60) return { value: seconds, unit: 'seconds' };
  return { value: Math.max(1, Math.ceil(seconds / 60)), unit: 'minutes' };
}

export function messageWithoutEta(message: string): string {
  return message.replace(/[，,]\s*预计剩余\s*\d+\s*秒/g, '').trim();
}
