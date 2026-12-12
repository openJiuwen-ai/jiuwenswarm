import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { rsiReportGet } from '../rsiApi';
import type { PptAnalysisStage, PptTokenStatus, RsiReportGetResult } from '../types';

function version(id: string | null | undefined): string {
  return id?.replace(/^ppt-v(\d+)$/i, 'V$1') ?? '';
}

export function PptAnalysisDialog({ taskId, onClose }: { taskId: string; onClose: () => void }) {
  const { t, i18n } = useTranslation();
  const dialog = useRef<HTMLDialogElement>(null);
  const [result, setResult] = useState<RsiReportGetResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    dialog.current?.showModal();
  }, []);
  useEffect(() => {
    let active = true;
    void rsiReportGet(taskId)
      .then((report) => { if (active) setResult(report); })
      .catch(() => { if (active) setFailed(true); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [taskId]);

  const number = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 1 });
  const minutes = new Intl.NumberFormat(i18n.language, { maximumFractionDigits: 2 });
  const duration = (seconds: number | null) => seconds == null
    ? t('rsi.analysis.unavailable')
    : t('rsi.analysis.minutes', { value: minutes.format(seconds / 60) });
  const tokens = (value: number | null, status: PptTokenStatus) => {
    if (value == null || status === 'unavailable') return t('rsi.analysis.unavailable');
    return status === 'partial'
      ? t('rsi.analysis.partial', { value: number.format(value) })
      : number.format(value);
  };
  function label(stage: PptAnalysisStage) {
    const source = version(stage.artifact_id);
    const destination = version(stage.output_artifact_id);
    const kind = t('rsi.analysis.stage.' + stage.kind);
    if (stage.kind === 'modify') {
      return [kind, source && (destination ? source + ' → ' + destination : source)].filter(Boolean).join(' · ');
    }
    return [kind, destination || source].filter(Boolean).join(' · ');
  }
  const analysis = result?.presentation_analysis;
  const legacyTokens = result?.usage?.tokens;
  return (
    <dialog ref={dialog} className="rsi-config-dialog rsi-analysis-dialog" onClose={onClose} aria-labelledby="rsi-analysis-title">
      <div className="rsi-config-dialog__inner">
        <header className="rsi-config-dialog__header">
          <h2 id="rsi-analysis-title">{t('rsi.analysis.title')}</h2>
          <button type="button" className="rsi-config-dialog__close" onClick={onClose} aria-label={t('rsi.detail.actionClose')}>×</button>
        </header>
        <div className="rsi-config-dialog__body">
          {loading && <p role="status">{t('rsi.analysis.loading')}</p>}
          {failed && <p role="alert">{t('rsi.analysis.error')}</p>}
          {!loading && !failed && !analysis && (
            <>
              {legacyTokens && <p>{t('rsi.analysis.totalTokens')} {number.format(legacyTokens.input + legacyTokens.output)}</p>}
              <p>{t('rsi.analysis.legacy')}</p>
            </>
          )}
          {analysis && (
            <>
              <p>{t('rsi.analysis.totalDuration')} {duration(analysis.total_duration_seconds)}
                {' · '}{t('rsi.analysis.totalTokens')} {tokens(analysis.total_tokens, analysis.token_status)}</p>
              {analysis.unassigned_tokens > 0 && (
                <p>{t('rsi.analysis.unassigned', { value: number.format(analysis.unassigned_tokens) })}</p>
              )}
              <p>{t('rsi.analysis.timing')}</p>
              {analysis.stages.length > 0 ? (
                <table className="rsi-analysis-table">
                  <thead><tr><th>{t('rsi.analysis.phase')}</th><th>{t('rsi.analysis.duration')}</th><th>Token</th></tr></thead>
                  <tbody>
                    {analysis.stages.map((stage) => (
                      <tr key={stage.attempts[0]?.id}>
                        <th scope="row">
                          <details>
                            <summary>{label(stage)}</summary>
                            {stage.selection_status && <small>{t('rsi.analysis.' + stage.selection_status)}</small>}
                            <ol>
                              {stage.attempts.map((attempt) => (
                                <li key={attempt.id}>
                                  {t('rsi.analysis.' + attempt.status)} · {duration(attempt.duration_seconds)}
                                  {' · '}{tokens(attempt.tokens, attempt.token_status)} Token
                                </li>
                              ))}
                            </ol>
                          </details>
                        </th>
                        <td>{duration(stage.duration_seconds)}</td>
                        <td>{tokens(stage.tokens, stage.token_status)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : <p>{t('rsi.analysis.legacy')}</p>}
            </>
          )}
        </div>
      </div>
    </dialog>
  );
}
