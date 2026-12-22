import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { ChevronDown } from 'lucide-react';
import { pcApi, type KnowledgeMaintenanceRun, type KnowledgeMaintenanceStatus } from '../../services/personalContextApi';

const POLL_MS = 5000;

interface KnowledgeMaintenancePanelProps {
  isConnected: boolean;
  refreshKnowledge: () => Promise<boolean>;
  collectionSettled?: (run: KnowledgeMaintenanceRun) => boolean;
}

export function KnowledgeMaintenancePanel({ isConnected, refreshKnowledge, collectionSettled }: KnowledgeMaintenancePanelProps) {
  const { t } = useTranslation();
  const [result, setResult] = useState<KnowledgeMaintenanceStatus | null>(null);
  const [writing, setWriting] = useState(false);
  const [error, setError] = useState(false);
  const revision = useRef(0);
  const lastCompletion = useRef('');

  useEffect(() => {
    if (!isConnected) return;
    let disposed = false;
    let reading = false;
    const read = async () => {
      if (reading) return;
      reading = true;
      const current = revision.current;
      try {
        const view = await pcApi.getKnowledgeMaintenance();
        if (disposed || revision.current !== current) return;
        setResult(view);
        const saved = view.history?.slice().reverse().find((run) => run.ended_at && run.batches?.some((item) => item.saved));
        if (saved && lastCompletion.current !== saved.id) {
          if (await refreshKnowledge()) lastCompletion.current = saved.id;
        }
      } catch {
        // Optional status reads never block the normal collection panel.
      } finally {
        reading = false;
      }
    };
    void read();
    const poll = window.setInterval(() => void read(), POLL_MS);
    return () => { disposed = true; window.clearInterval(poll); };
  }, [isConnected, refreshKnowledge]);

  const act = async (stop: boolean) => {
    revision.current += 1;
    setWriting(true);
    setError(false);
    try {
      setResult(await (stop ? pcApi.stopKnowledgeMaintenance() : pcApi.startKnowledgeMaintenance()));
    } catch {
      setError(true);
    } finally {
      revision.current += 1;
      setWriting(false);
    }
  };

  const visible = (run: KnowledgeMaintenanceRun) => run.kind !== 'local' || !collectionSettled || collectionSettled(run);
  const current = result?.running && visible(result.running) ? result.running : null;
  const history = (result?.history ?? []).filter(visible);
  const periodic: KnowledgeMaintenanceRun = current?.kind === 'periodic' ? current : {
    id: 'periodic', kind: 'periodic', status: result?.automatic ? 'idle' : 'disabled',
  };
  const local = current?.kind === 'local' ? current : result?.local && visible(result.local) ? result.local : null;
  const activeManual = current?.kind === 'manual' ? current : null;
  const manual = result?.manual;
  const stopping = current?.status === 'stopping';
  const canStop = current?.status === 'running';
  const unavailable = result?.supported === false;
  return (
    <section className="pc-services__maintenance" data-testid="personal-context-maintenance">
      <div className="pc-services__head-row">
        <h3 className="pc-services__list-title">{t('personalContext.maintenance.title')}</h3>
        <button type="button" className="pc-services__action-link"
          data-testid="personal-context-maintenance-action"
          disabled={!isConnected || writing || unavailable || result?.enabled === false || !!manual}
          onClick={() => void act(false)}>{t('personalContext.maintenance.start')}</button>
      </div>
      {error && <p role="alert">{t('personalContext.maintenance.requestError')}</p>}
      {unavailable ? <p>{t('personalContext.maintenance.unavailable')}</p> : <>
        <MaintenanceTask key={periodic.id} run={periodic} />
        {local && <MaintenanceTask key={local.id} run={local} />}
        {activeManual && <MaintenanceTask key={activeManual.id} run={activeManual} />}
        {manual && <MaintenanceTask key={manual.id} run={manual} />}
        {(canStop || stopping) && <button type="button" className="pc-services__action-link"
          disabled={!isConnected || writing || stopping} data-testid="personal-context-maintenance-stop"
          onClick={() => void act(true)}>{t('personalContext.maintenance.stop')}</button>}
        {!!history.length && <div className="pc-services__maintenance-history">
          <h4>{t('personalContext.maintenance.recent')}</h4>
          {[...history].reverse().map((run) => <MaintenanceTask key={run.id} run={run} recent />)}
        </div>}
      </>}
    </section>
  );
}

function MaintenanceTask({ run, recent = false }: { run: KnowledgeMaintenanceRun; recent?: boolean }) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const detailsId = `maintenance-${run.id}-${recent ? 'recent' : 'task'}`;
  const reason = (code: string) => t(`personalContext.maintenance.reasons.${code}`, {
    defaultValue: t('personalContext.maintenance.requestError'),
  });
  return (
    <article className="pc-services__maintenance-task" data-testid="personal-context-maintenance-task" data-kind={run.kind} data-variant={run.id}>
      <h4>{t(`personalContext.maintenance.kinds.${run.kind}`)}</h4>
      <div className="pc-services__maintenance-summary" data-testid="personal-context-maintenance-summary">
        <span data-variant={run.status}>{t(`personalContext.maintenance.states.${run.status}`, {
          defaultValue: t('personalContext.maintenance.states.failed'),
        })}</span>
        <span>{t('personalContext.maintenance.directories', { count: run.directory_count ?? 0 })}</span>
        <span>{t('personalContext.maintenance.documents', { count: run.document_count ?? 0 })}</span>
        <button type="button" className="pc-services__details-toggle" aria-expanded={expanded} aria-controls={detailsId}
          data-testid="personal-context-maintenance-details-toggle" onClick={() => setExpanded((value) => !value)}>
          {t(expanded ? 'personalContext.services.hideDetails' : 'personalContext.services.viewDetails')}
          <ChevronDown size={12} aria-hidden="true" />
        </button>
      </div>
      {expanded && <div id={detailsId} className="pc-services__maintenance-details" data-testid="personal-context-maintenance-details">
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
    </article>
  );
}
