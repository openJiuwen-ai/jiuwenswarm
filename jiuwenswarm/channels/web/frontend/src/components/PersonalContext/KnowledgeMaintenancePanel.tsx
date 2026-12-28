import { useCallback, useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { CardDetailsToggle, CategoryHeader, MaintenanceIcon, ServiceCardFrame, StatusIcon } from './ServiceCardLayout';
import { Switch } from '../Switch';
import { formatRunTimestamp } from './formatRunTimestamp';
import { pcApi, type KnowledgeMaintenanceRun, type KnowledgeMaintenanceStatus } from '../../services/personalContextApi';

const POLL_MS = 5000;
type MatchesAction = (view: KnowledgeMaintenanceStatus) => boolean;

function manualRunIds(view: KnowledgeMaintenanceStatus | null) {
  return [view?.manual, view?.running, ...(view?.history ?? [])]
    .filter((run): run is KnowledgeMaintenanceRun => run?.kind === 'manual')
    .map((run) => run.id);
}

function newManualRun(before: KnowledgeMaintenanceStatus | null): MatchesAction {
  const known = new Set(manualRunIds(before));
  return (view) => view.supported && manualRunIds(view).some((id) => !known.has(id));
}

function stoppedRun(id: string): MatchesAction {
  return (view) => view.supported && (
    (view.running !== undefined && (view.running?.id !== id || view.running.status === 'stopping')) ||
    !!view.history?.some((run) => run.id === id && !!run.ended_at)
  );
}

interface KnowledgeMaintenancePanelProps {
  isConnected: boolean;
  isActive?: boolean;
  refreshKnowledge: () => Promise<boolean>;
  onSetAutomatic: (enabled: boolean) => Promise<void>;
  automaticWriteBlocked?: boolean;
  collectionSettled?: (run: KnowledgeMaintenanceRun) => boolean;
}

export function KnowledgeMaintenancePanel({
  isConnected, isActive = true, refreshKnowledge, collectionSettled, onSetAutomatic, automaticWriteBlocked = false,
}: KnowledgeMaintenancePanelProps) {
  const { t } = useTranslation();
  const [result, setResult] = useState<KnowledgeMaintenanceStatus | null>(null);
  const [writing, setWriting] = useState(false);
  const [notice, setNotice] = useState<'requestError' | 'unconfirmedAction' | null>(null);
  const pendingAction = useRef<MatchesAction | null>(null);
  const [readFailed, setReadFailed] = useState(false);
  const revision = useRef(0);
  const writeInFlight = useRef(false);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const lastCompletion = useRef('');
  const showView = useCallback((view: KnowledgeMaintenanceStatus) => {
    setResult(view);
    setReadFailed(false);
    if (pendingAction.current?.(view)) {
      pendingAction.current = null;
      setNotice(null);
    }
  }, []);

  useEffect(() => {
    if (!isConnected) {
      setReadFailed(true);
      return;
    }
    if (!isActive) return;
    let disposed = false;
    let reading = false;
    const read = async () => {
      if (reading || writeInFlight.current) return;
      reading = true;
      const current = revision.current;
      try {
        const view = await pcApi.getKnowledgeMaintenance();
        if (disposed || revision.current !== current) return;
        showView(view);
        const saved = view.history?.slice().reverse().find((run) => run.ended_at && run.batches?.some((item) => item.saved));
        if (saved && lastCompletion.current !== saved.id) {
          if (await refreshKnowledge().catch(() => false)) lastCompletion.current = saved.id;
        }
      } catch {
        if (!disposed && revision.current === current) setReadFailed(true);
      } finally {
        reading = false;
      }
    };
    void read();
    const poll = window.setInterval(() => void read(), POLL_MS);
    return () => { disposed = true; revision.current += 1; window.clearInterval(poll); };
  }, [isConnected, isActive, refreshKnowledge, showView]);

  const writeThenRead = async (write: () => Promise<KnowledgeMaintenanceStatus | void>, matches: MatchesAction) => {
    if (writeInFlight.current) return;
    writeInFlight.current = true;
    const current = ++revision.current;
    setWriting(true);
    pendingAction.current = null;
    setNotice(null);
    try {
      // A lost reply is not a rejected mutation. Reconcile without issuing the command a second time.
      let receipt: KnowledgeMaintenanceStatus | void = undefined;
      try {
        receipt = await write();
      } catch (error) {
        // A disconnect invalidates old reads, not the pending action on this mounted panel.
        if (!mounted.current) return;
        // PCS returns an error payload for a definite rejection; transport failures have no such receipt.
        if (typeof (error as { payload?: { error?: unknown } } | null)?.payload?.error === 'string') {
          setNotice('requestError');
        } else {
          pendingAction.current = matches;
          setNotice('unconfirmedAction');
        }
      }
      if (revision.current !== current) return;
      const view = receipt ?? await pcApi.getKnowledgeMaintenance();
      if (revision.current === current) showView(view);
    } catch {
      if (revision.current === current) setReadFailed(true);
    } finally {
      writeInFlight.current = false;
      if (mounted.current) setWriting(false);
    }
  };

  const visible = (run: KnowledgeMaintenanceRun) => run.kind !== 'local' || !collectionSettled || collectionSettled(run);
  const current = result?.running && visible(result.running) ? result.running : null;
  const history = (result?.history ?? []).filter(visible);
  const periodic: KnowledgeMaintenanceRun | null = current?.kind === 'periodic' ? current
    : result?.supported ? {
      id: 'periodic', kind: 'periodic',
      status: typeof result.automatic !== 'boolean' ? 'automatic_unknown' : result.automatic ? 'idle' : 'disabled',
    } : null;
  const local = current?.kind === 'local' ? current : result?.local && visible(result.local) ? result.local : null;
  const activeManual = current?.kind === 'manual' ? current : null;
  const queuedManual = result?.manual && result.manual.id !== activeManual?.id ? result.manual : null;
  const stopping = current?.status === 'stopping';
  const canStop = current?.status === 'running';
  const unavailable = result?.supported === false;
  const controlsReady = isConnected && !readFailed && !!result && !unavailable && !writing;
  const statusMessage = !isConnected || readFailed
    ? (result ? 'personalContext.maintenance.showingLastStatus' : 'personalContext.maintenance.statusUnreadable')
    : !result ? 'personalContext.maintenance.statusLoading' : null;
  const startAction = (
    <button type="button" className="pc-services__action-link" data-testid="personal-context-maintenance-action"
      disabled={!controlsReady || result?.enabled === false || !!queuedManual}
      onClick={() => void writeThenRead(pcApi.startKnowledgeMaintenance, newManualRun(result))}>{t('personalContext.maintenance.start')}</button>
  );
  const stopAction = current && (canStop || stopping) && (
    <button type="button" className="pc-services__action-link" disabled={!controlsReady || stopping}
      data-testid="personal-context-maintenance-stop" onClick={() => void writeThenRead(pcApi.stopKnowledgeMaintenance, stoppedRun(current.id))}>
      {t('personalContext.maintenance.stop')}
    </button>
  );
  const automaticToggle = result?.enabled === true && typeof result.automatic === 'boolean' && <>
    <span className="pc-services__card-schedule-divider" aria-hidden="true" />
    <span className="pc-services__maintenance-switch">
      <span className="pc-services__card-freq" aria-hidden="true">{t('personalContext.maintenance.automaticLabel')}</span>
      <Switch checked={result.automatic} disabled={!controlsReady || automaticWriteBlocked}
        title={t(result.automatic ? 'personalContext.maintenance.disableAutomatic' : 'personalContext.maintenance.enableAutomatic')}
        onChange={(enabled) => void writeThenRead(() => onSetAutomatic(enabled), (view) => view.supported && view.automatic === enabled)} />
    </span>
  </>;
  const task = (run: KnowledgeMaintenanceRun) => (
    <MaintenanceTask key={run.id} run={run} action={run === current ? stopAction : undefined} />
  );

  return (
    <section className="pc-services__maintenance-panel" data-testid="personal-context-maintenance">
      <CategoryHeader icon={<MaintenanceIcon />} title={t('personalContext.maintenance.title')} />
      <div className="pc-services__cards pc-services__maintenance">
        {notice && <div className="pc-services__failure" role="alert">{t(`personalContext.maintenance.${notice}`)}</div>}
        {statusMessage && <p className="pc-services__result" role="status">{t(statusMessage)}</p>}
        {unavailable ? <div className="pc-services__empty">
          <p className="pc-services__empty-text">{t('personalContext.maintenance.unavailable')}</p>
        </div> : result && <>
          {periodic && <MaintenanceTask key={periodic.id} run={periodic}
            action={<>{startAction}{periodic === current && stopAction}{automaticToggle}</>} />}
          {local && task(local)}
          {activeManual && task(activeManual)}
          {queuedManual && task(queuedManual)}
          {!!history.length && <section className="pc-services__maintenance-history" aria-label={t('personalContext.maintenance.recent')}>
            <h4 className="pc-services__history-title">{t('personalContext.maintenance.recent')}</h4>
            {[...history].reverse().map((run) => <MaintenanceTask key={run.id} run={run} history />)}
          </section>}
        </>}
      </div>
    </section>
  );
}

// Share the collection cards' status indicators, not their fetching state machine or labels.
function maintenanceIndicator(status: string) {
  switch (status) {
    case 'idle': case 'waiting': case 'queued': return 'stateWaiting';
    case 'checking': case 'running': return 'stateCollecting';
    case 'stopping': return 'stateStopping';
    case 'automatic_unknown': case 'disabled': case 'stopped': return 'stateStopped';
    case 'completed': case 'no_work': case 'daily_limit': return 'stateCompleted';
    case 'partial': case 'deferred': case 'conflict': case 'not_saved': return 'statePartial';
    case 'interrupted': return 'stateCancelled';
    default: return 'stateFailed';
  }
}

function RunTime({ run }: { run: KnowledgeMaintenanceRun }) {
  const { t } = useTranslation();
  // Older history can lack completion or start timestamps. A registration is not an execution.
  for (const [raw, label] of [
    [run.ended_at, 'personalContext.services.finishedAt'],
    [run.started_at, 'personalContext.services.startedAt'],
    [run.registered_at, 'personalContext.maintenance.registeredAt'],
  ] as const) {
    const formatted = formatRunTimestamp(raw);
    if (raw && formatted) return <span className="pc-services__card-last-run">
      <span>{t(label)}</span><time dateTime={raw}>{formatted}</time>
    </span>;
  }
  return <span className="pc-services__card-last-run">{t('personalContext.maintenance.timeUnrecorded')}</span>;
}

function MaintenanceTask({ run, action, history = false }: {
  run: KnowledgeMaintenanceRun; action?: ReactNode; history?: boolean;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const detailsId = useId();
  const tone = maintenanceIndicator(run.status);
  const hasDetails = Boolean(run.current_directory || run.context_rebuilt || run.reason ||
    run.remaining_directories != null || run.token_usage || run.batches?.length);
  const reason = (code: string) => t(`personalContext.maintenance.reasons.${code}`, {
    defaultValue: t('personalContext.maintenance.requestError'),
  });
  return (
    <ServiceCardFrame title={t(`personalContext.maintenance.kinds.${run.kind}`)}
      testId="personal-context-maintenance-task" variant={run.id} kind={run.kind}>
      <div className="pc-services__card-body" data-testid="personal-context-maintenance-summary">
        <div className="pc-services__card-schedule">
          <span className="pc-services__card-freq">{t('personalContext.maintenance.directories', { count: run.directory_count ?? 0 })}</span>
          <span className="pc-services__card-schedule-divider" aria-hidden="true" />
          <span className="pc-services__card-freq">{t('personalContext.maintenance.documents', { count: run.document_count ?? 0 })}</span>
          {history && <>
            <span className="pc-services__card-schedule-divider" aria-hidden="true" />
            <RunTime run={run} />
          </>}
        </div>
        <div className="pc-services__card-status">
          <StatusIcon statusKey={tone} />
          <span className={`pc-services__status-text pc-services__status-text--${tone}`} data-variant={run.status}>
            {t(`personalContext.maintenance.states.${run.status}`, { defaultValue: t('personalContext.maintenance.states.failed') })}
          </span>
          {hasDetails && <CardDetailsToggle expanded={expanded} detailsId={detailsId}
            testId="personal-context-maintenance-details-toggle"
            label={t(expanded ? 'personalContext.services.hideDetails' : 'personalContext.services.viewDetails')}
            onClick={() => setExpanded((value) => !value)} />}
        </div>
        {action && <div className="pc-services__card-actions">{action}</div>}
      </div>
      {hasDetails && expanded && <div id={detailsId} data-testid="personal-context-maintenance-details"
        className={`pc-services__maintenance-details ${tone === 'stateFailed' ? 'pc-services__failure' : 'pc-services__run-details'}`}>
        {run.current_directory && <p>{t('personalContext.maintenance.currentDirectory', { path: run.current_directory })}</p>}
        {run.context_rebuilt && <p>{t('personalContext.maintenance.contextRebuilt')}</p>}
        {run.reason && <p>{reason(run.reason)}</p>}
        {run.remaining_directories != null && <p>{t('personalContext.maintenance.remaining', {
          directories: run.remaining_directories, documents: run.remaining_documents ?? 0,
        })}</p>}
        {run.token_usage && <p>{run.token_usage.total_tokens == null
          ? t('personalContext.services.tokenUsageUnavailable')
          : t(run.token_usage.has_estimate ? 'personalContext.maintenance.tokensEstimated' : 'personalContext.maintenance.tokens',
            { count: run.token_usage.total_tokens })}{run.token_usage.incomplete && ` ${t('personalContext.maintenance.tokensIncomplete')}`}</p>}
        {run.batches?.map((item, index) => <div key={item.id ?? index} className="pc-services__maintenance-batch">
          <strong>{item.directory === '.' ? t('personalContext.maintenance.root') : item.directory}</strong>
          <p>{t(`personalContext.maintenance.states.${item.status}`, { defaultValue: t('personalContext.maintenance.states.failed') })}</p>
          {item.reason && <p>{reason(item.reason)}</p>}
          {!!item.issues?.length && <div data-testid="personal-context-maintenance-validation-details">
            <p>{t('personalContext.maintenance.validationDetails')}</p>
            {item.issues.map((issue, issueIndex) => <p key={issueIndex}>{t(`personalContext.maintenance.issues.${issue}`, {
              defaultValue: t('personalContext.maintenance.issues.integrity'),
            })}</p>)}
          </div>}
          {!item.saved && !!item.reviewed?.length && <p>{t('personalContext.maintenance.unpublished')} {item.reviewed.join('、')}</p>}
          {!!item.changed?.length && <p>{t('personalContext.maintenance.changed')} {item.changed.join('、')}</p>}
          {!!item.upgraded?.length && <p>{t('personalContext.maintenance.approved')} {item.upgraded.join('、')}</p>}
          {!!item.skipped?.length && <p>{t('personalContext.maintenance.skipped')} {item.skipped.join('、')}</p>}
          {item.skip_reasons && Object.entries(item.skip_reasons).map(([path, explanation]) => <p key={path}>{path} {explanation}</p>)}
          {item.moved && Object.entries(item.moved).map(([original, destination]) => <p key={original}>
            {t('personalContext.maintenance.moved', { original, destination })}</p>)}
          {item.capacity && Object.entries(item.capacity).map(([kind, counts]) => <p key={kind}>
            {t(`personalContext.maintenance.capacity.${kind}`, counts)}</p>)}
        </div>)}
      </div>}
    </ServiceCardFrame>
  );
}
