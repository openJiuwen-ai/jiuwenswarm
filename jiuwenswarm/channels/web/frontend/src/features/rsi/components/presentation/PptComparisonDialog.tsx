import { useEffect, useId, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { PresentationPreview } from '../../../../components/ArtifactsPanel/PresentationPreview';
import {
  pptGenerateComparisonSummary,
  pptWorkbenchGet,
  type PptComparisonSummary,
  type PptVersionInfo,
  type PptWorkbenchResult,
} from '../../pptRsiApi';

const METRICS = [
  ['new_count', 'new'],
  ['resolved_count', 'resolved'],
  ['reopened_count', 'reopened'],
] as const;

interface Props {
  taskId: string;
  versions: PptVersionInfo[];
  activeArtifactId: string;
  onClose: () => void;
}

export function PptComparisonDialog({ taskId, versions, activeArtifactId, onClose }: Props) {
  const { t } = useTranslation();
  const titleId = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const activeIndex = versions.findIndex((version) => version.artifact_id === activeArtifactId);
  const initialEnd = activeIndex < 0 ? versions.length - 1 : Math.max(1, activeIndex);
  const [beforeId, setBeforeId] = useState(versions[initialEnd - 1].artifact_id);
  const [afterId, setAfterId] = useState(versions[initialEnd].artifact_id);
  const [result, setResult] = useState<{
    before: PptWorkbenchResult;
    after: PptWorkbenchResult;
  } | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    dialog.current?.showModal();
  }, []);

  useEffect(() => {
    let current = true;
    setResult(null);
    setFailed(false);
    async function load() {
      const before = await pptWorkbenchGet({ task_id: taskId, artifact_id: beforeId });
      if (!current) return;
      const after = await pptWorkbenchGet({
        task_id: taskId,
        artifact_id: afterId,
        compare_from_artifact_id: beforeId,
      });
      if (current) setResult({ before, after });
    }
    void load().catch(() => {
      if (current) setFailed(true);
    });
    return () => {
      current = false;
    };
  }, [taskId, beforeId, afterId]);

  const beforeIndex = versions.findIndex((version) => version.artifact_id === beforeId);
  const afterIndex = versions.findIndex((version) => version.artifact_id === afterId);
  const rounds = result?.after.comparison_rounds ?? [];
  const hasTrackedRounds = rounds.some((round) => round.new_count !== null);
  const partial = rounds.some((round) => round.new_count === null || round.coverage_incomplete);
  const totals = {
    new_count: 0,
    resolved_count: 0,
    reopened_count: 0,
  };
  for (const round of rounds) {
    for (const [field] of METRICS) totals[field] += round[field] ?? 0;
  }
  const beforeVersion = versions[beforeIndex]?.version ?? beforeId;
  const afterVersion = versions[afterIndex]?.version ?? afterId;
  const beforeOpen = result?.before.evaluated_open_issue_count;
  const afterOpen = result?.after.evaluated_open_issue_count;
  const delta = beforeOpen != null && afterOpen != null ? afterOpen - beforeOpen : null;

  return (
    <dialog ref={dialog} className="rsi-ppt-comparison" aria-labelledby={titleId} onClose={onClose}>
      <header className="rsi-ppt-comparison__header">
        <h2 id={titleId}>{t('rsi.pptCompare.title')}</h2>
        <button type="button" className="rsi-ppt-vtab" onClick={() => dialog.current?.close()}>
          {t('rsi.pptCompare.close')}
        </button>
      </header>
      <div className="rsi-ppt-comparison__columns">
        {([
          { side: 'before', selected: beforeId, onSelect: setBeforeId, options: versions.slice(0, afterIndex) },
          { side: 'after', selected: afterId, onSelect: setAfterId, options: versions.slice(beforeIndex + 1) },
        ] as const).map(({ side, selected, onSelect, options }) => {
          const deck = result?.[side];
          return (
            <section key={side} className="rsi-ppt-comparison__deck">
              <label>
                {t(`rsi.pptCompare.${side}`)}
                <select className="rsi-input" value={selected} onChange={(event) => onSelect(event.target.value)}>
                  {options.map((version) => (
                    <option key={version.artifact_id} value={version.artifact_id}>{version.version}</option>
                  ))}
                </select>
              </label>
              {deck?.render_status === 'ready' && deck.download_url ? (
                <PresentationPreview
                  artifactId={`${taskId}:${deck.artifact_id}`}
                  url={deck.download_url}
                  title={`${versions.find((version) => version.artifact_id === selected)?.version}.pptx`}
                  compact
                />
              ) : (
                <p role={failed ? 'alert' : 'status'}>
                  {t(`rsi.pptCompare.${failed ? 'loadError' : result ? 'previewUnavailable' : 'loading'}`)}
                </p>
              )}
            </section>
          );
        })}
      </div>
      {result ? (
        <section className="rsi-ppt-comparison__summary">
          <h3>{t('rsi.pptCompare.summary')}</h3>
          <dl className="rsi-ppt-comparison__balance">
            <div>
              <dt>{t('rsi.pptCompare.baselineOpen', { version: beforeVersion })}</dt>
              <dd>{beforeOpen ?? t('rsi.pptCompare.unavailable')}</dd>
            </div>
            <div>
              <dt>{t('rsi.pptCompare.targetOpen', { version: afterVersion })}</dt>
              <dd>{afterOpen ?? t('rsi.pptCompare.unavailable')}</dd>
            </div>
            {delta != null ? (
              <div>
                <dt>{t('rsi.pptCompare.openDelta')}</dt>
                <dd>{delta > 0 ? `+${delta}` : delta}</dd>
              </div>
            ) : null}
          </dl>
          {hasTrackedRounds ? (
            <p>{t('rsi.pptCompare.overview', { before: beforeVersion, after: afterVersion, ...totals })}</p>
          ) : <p>{t('rsi.pptCompare.noTracking')}</p>}
          {partial && hasTrackedRounds ? <p>{t('rsi.pptCompare.partial')}</p> : null}
          {rounds.some((round) => (round.new_count ?? 0) > 0 || (round.resolved_count ?? 0) > 0) ? (
            <ComparisonModelSummary
              key={JSON.stringify([taskId, beforeId, afterId])}
              taskId={taskId}
              beforeId={beforeId}
              afterId={afterId}
            />
          ) : null}
          {rounds.map((round) => (
            <div key={round.artifact_id} className="rsi-ppt-comparison__round">
              <p>
                <strong>{round.version}</strong>
                {' · '}
                {round.new_count === null
                  ? t('rsi.pptCompare.noTracking')
                  : METRICS.map(([field, label]) => `${t(`rsi.pptCompare.${label}`)} ${round[field]}`).join(' · ')}
              </p>
              {round.highlights.length ? (
                <details>
                  <summary>{t('rsi.pptCompare.excerpts')}</summary>
                  <ul>
                    {round.highlights.map((item, index) => (
                      <li key={index}>
                        <strong>{t(`rsi.pptCompare.${item.change}`)}</strong>
                        <span>{item.description}{item.description.length === 400 ? '…' : ''}</span>
                      </li>
                    ))}
                  </ul>
                </details>
              ) : null}
            </div>
          ))}
        </section>
      ) : null}
    </dialog>
  );
}

function ComparisonModelSummary({ taskId, beforeId, afterId }: {
  taskId: string;
  beforeId: string;
  afterId: string;
}) {
  const { t } = useTranslation();
  const [summary, setSummary] = useState<PptComparisonSummary | null>(null);
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);

  async function generate() {
    setPending(true);
    setFailed(false);
    try {
      setSummary(await pptGenerateComparisonSummary(taskId, beforeId, afterId));
    } catch {
      setFailed(true);
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="rsi-ppt-comparison__model">
      {summary ? (
        <>
          <p>{t('rsi.pptCompare.modelSource')}</p>
          <div className="rsi-ppt-comparison__columns">
            {(['new_issues', 'resolved_issues'] as const).map((field) => (
              <section key={field}>
                <h4>{t(`rsi.pptCompare.${field}`)}</h4>
                {summary[field].length ? (
                  <ul>{summary[field].map((item, index) => <li key={index}>{item}</li>)}</ul>
                ) : <p>{t('rsi.pptCompare.noSummaryEvidence')}</p>}
              </section>
            ))}
          </div>
        </>
      ) : (
        <button type="button" className="rsi-ppt-vtab" onClick={() => void generate()} disabled={pending}>
          {t(pending ? 'rsi.pptCompare.generatingSummary' : 'rsi.pptCompare.generateSummary')}
        </button>
      )}
      {failed ? <p role="alert">{t('rsi.pptCompare.summaryFailed')}</p> : null}
    </div>
  );
}
