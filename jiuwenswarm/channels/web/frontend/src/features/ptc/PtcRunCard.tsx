import { useState } from 'react';
import {
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Code2,
  LoaderCircle,
  XCircle,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { PtcRunRecord, PtcRunStatus, PtcSubCallStatus } from './ptcStore';

function formatDuration(ms: number | undefined): string | null {
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms < 0) return null;
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(2)}s`;
}

function runStatusI18nKey(status: PtcRunStatus): string {
  switch (status) {
    case 'completed':
      return 'chat.ptc.status.completed';
    case 'failed':
      return 'chat.ptc.status.failed';
    case 'timed_out':
      return 'chat.ptc.status.timedOut';
    case 'cancelled':
      return 'chat.ptc.status.cancelled';
    case 'interrupted':
      return 'chat.ptc.status.interrupted';
    case 'yielded':
      return 'chat.ptc.status.yielded';
    case 'waiting_approval':
      return 'chat.ptc.status.waitingApproval';
    default:
      return 'chat.ptc.status.running';
  }
}

function subCallStatusI18nKey(status: PtcSubCallStatus): string {
  switch (status) {
    case 'succeeded':
      return 'chat.ptc.subcall.succeeded';
    case 'failed':
      return 'chat.ptc.subcall.failed';
    case 'rejected':
      return 'chat.ptc.subcall.rejected';
    case 'aborted':
      return 'chat.ptc.subcall.aborted';
    default:
      return 'chat.ptc.subcall.running';
  }
}

function StatusIcon({ status }: { status: PtcRunStatus }) {
  if (status === 'completed') {
    return <CheckCircle2 size={15} style={{ color: 'var(--color-success, currentColor)' }} aria-hidden="true" />;
  }
  if (status === 'failed' || status === 'timed_out' || status === 'cancelled' || status === 'interrupted') {
    return <XCircle size={15} style={{ color: 'var(--color-danger, currentColor)' }} aria-hidden="true" />;
  }
  return <LoaderCircle size={15} className="animate-spin" style={{ color: 'var(--color-accent, currentColor)' }} aria-hidden="true" />;
}

export function PtcRunCard({ run, supplemental = false }: { run: PtcRunRecord; supplemental?: boolean }) {
  const { t } = useTranslation();
  const [codeOpen, setCodeOpen] = useState(false);
  const [timelineOpen, setTimelineOpen] = useState(true);
  const [outputOpen, setOutputOpen] = useState(run.consoleChunks.length > 0 || Boolean(run.outerResultText));
  const [expandedSubCalls, setExpandedSubCalls] = useState<Record<string, boolean>>({});

  const durationLabel = formatDuration(run.durationMs);
  const toggleSubCall = (id: string) => {
    setExpandedSubCalls((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  return (
    <div
      className="ptc-run-card"
      data-testid="ptc-run-card"
      data-run-id={run.runId}
      data-status={run.status}
      style={{
        border: '1px solid var(--color-border)',
        borderRadius: '10px',
        background: 'var(--color-bg-elevated, var(--color-bg-subtle))',
        margin: '6px 0',
        overflow: 'hidden',
        fontSize: '12px',
      }}
    >
      {/* Header */}
      {!supplemental && (
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '8px',
          padding: '8px 12px',
          borderBottom: '1px solid var(--color-border)',
          background: 'var(--color-bg-subtle)',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', minWidth: 0 }}>
          <Code2 size={15} style={{ color: 'var(--color-accent, currentColor)', flexShrink: 0 }} aria-hidden="true" />
          <span
            style={{
              fontWeight: 600,
              color: 'var(--color-text-primary)',
              overflow: 'hidden',
              textOverflow: 'ellipsis',
              whiteSpace: 'nowrap',
            }}
          >
            {run.description || t('chat.ptc.card.defaultTitle')}
          </span>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexShrink: 0, color: 'var(--color-text-secondary)' }}>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
            <StatusIcon status={run.status} />
            <span>{t(runStatusI18nKey(run.status))}</span>
          </span>
          <span>{t('chat.ptc.card.subcallCount', { count: run.subCalls.length })}</span>
          {durationLabel && (
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '3px' }}>
              <Clock size={12} aria-hidden="true" />
              {durationLabel}
            </span>
          )}
        </div>
      </div>

      )}

      {/* Section 1: Script Code (collapsed by default) */}
      {!supplemental && run.code && (
        <div style={{ borderBottom: '1px solid var(--color-border)' }}>
          <button
            type="button"
            onClick={() => setCodeOpen((v) => !v)}
            aria-expanded={codeOpen}
            style={{
              width: '100%',
              display: 'flex',
              alignItems: 'center',
              gap: '6px',
              padding: '6px 12px',
              background: 'transparent',
              border: 'none',
              cursor: 'pointer',
              color: 'var(--color-text-secondary)',
              textAlign: 'left',
              fontSize: '12px',
            }}
          >
            {codeOpen ? <ChevronDown size={14} aria-hidden="true" /> : <ChevronRight size={14} aria-hidden="true" />}
            <span>{t('chat.ptc.card.scriptSection')}</span>
          </button>
          {codeOpen && (
            <pre
              style={{
                margin: 0,
                padding: '8px 12px',
                overflowX: 'auto',
                maxHeight: '280px',
                background: 'var(--color-bg-base)',
                color: 'var(--color-text-primary)',
                fontFamily: 'monospace',
                fontSize: '11.5px',
                lineHeight: 1.5,
              }}
            >
              <code>{run.code}</code>
            </pre>
          )}
        </div>
      )}

      {/* Section 2: Sub-call Timeline */}
      {run.subCalls.length > 0 && (
        <div style={{ borderBottom: '1px solid var(--color-border)' }}>
          <button
            type="button"
            onClick={() => setTimelineOpen((v) => !v)}
            aria-expanded={timelineOpen}
            style={{
              width: '100%',
              display: 'flex',
              alignItems: 'center',
              gap: '6px',
              padding: '6px 12px',
              background: 'transparent',
              border: 'none',
              cursor: 'pointer',
              color: 'var(--color-text-secondary)',
              textAlign: 'left',
              fontSize: '12px',
            }}
          >
            {timelineOpen ? <ChevronDown size={14} aria-hidden="true" /> : <ChevronRight size={14} aria-hidden="true" />}
            <span>{t('chat.ptc.card.timelineSection', { count: run.subCalls.length })}</span>
          </button>
          {timelineOpen && (
            <div style={{ padding: '4px 12px 8px', display: 'flex', flexDirection: 'column', gap: '4px' }}>
              {run.subCalls.map((sc) => {
                const isExpanded = Boolean(expandedSubCalls[sc.subCallId]);
                const scDuration = formatDuration(sc.durationMs);
                return (
                  <div
                    key={sc.subCallId}
                    data-testid="ptc-subcall-item"
                    data-status={sc.status}
                    style={{
                      border: '1px solid var(--color-border)',
                      borderRadius: '6px',
                      background: 'var(--color-bg-base)',
                    }}
                  >
                    <button
                      type="button"
                      onClick={() => toggleSubCall(sc.subCallId)}
                      aria-expanded={isExpanded}
                      style={{
                        width: '100%',
                        display: 'flex',
                        alignItems: 'center',
                        justifyContent: 'space-between',
                        gap: '8px',
                        padding: '5px 8px',
                        background: 'transparent',
                        border: 'none',
                        cursor: 'pointer',
                        color: 'var(--color-text-primary)',
                        fontSize: '12px',
                      }}
                    >
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: '6px' }}>
                        {isExpanded ? <ChevronDown size={12} aria-hidden="true" /> : <ChevronRight size={12} aria-hidden="true" />}
                        <span style={{ color: 'var(--color-text-secondary)' }}>#{sc.index}</span>
                        <code style={{ fontFamily: 'monospace' }}>{sc.toolName}</code>
                      </span>
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px', color: 'var(--color-text-secondary)' }}>
                        <span>{t(subCallStatusI18nKey(sc.status))}</span>
                        {scDuration && <span>{scDuration}</span>}
                      </span>
                    </button>
                    {isExpanded && (sc.argumentsSummary || sc.resultSummary) && (
                      <div style={{ padding: '6px 10px', borderTop: '1px solid var(--color-border)', display: 'flex', flexDirection: 'column', gap: '6px' }}>
                        {sc.argumentsSummary && (
                          <div>
                            <div style={{ color: 'var(--color-text-secondary)', marginBottom: '2px' }}>{t('chat.ptc.card.argumentsLabel')}</div>
                            <pre style={{ margin: 0, whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontFamily: 'monospace', fontSize: '11px' }}>
                              {sc.argumentsSummary}
                            </pre>
                          </div>
                        )}
                        {sc.resultSummary && (
                          <div>
                            <div style={{ color: 'var(--color-text-secondary)', marginBottom: '2px' }}>{t('chat.ptc.card.resultLabel')}</div>
                            <pre style={{ margin: 0, whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontFamily: 'monospace', fontSize: '11px' }}>
                              {sc.resultSummary}
                            </pre>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {/* Section 3: Console & Return Output */}
      {(!supplemental || !run.outerResultText) &&
        (run.consoleChunks.length > 0 || run.outerResultText || run.spilledOutputPath) && (
        <div>
          <button
            type="button"
            onClick={() => setOutputOpen((v) => !v)}
            aria-expanded={outputOpen}
            style={{
              width: '100%',
              display: 'flex',
              alignItems: 'center',
              gap: '6px',
              padding: '6px 12px',
              background: 'transparent',
              border: 'none',
              cursor: 'pointer',
              color: 'var(--color-text-secondary)',
              textAlign: 'left',
              fontSize: '12px',
            }}
          >
            {outputOpen ? <ChevronDown size={14} aria-hidden="true" /> : <ChevronRight size={14} aria-hidden="true" />}
            <span>{t('chat.ptc.card.outputSection')}</span>
          </button>
          {outputOpen && (
            <div style={{ padding: '6px 12px 10px' }}>
              <pre
                style={{
                  margin: 0,
                  padding: '8px',
                  borderRadius: '6px',
                  maxHeight: '240px',
                  overflow: 'auto',
                  background: 'var(--color-bg-base)',
                  color: 'var(--color-text-primary)',
                  fontFamily: 'monospace',
                  fontSize: '11.5px',
                  whiteSpace: 'pre-wrap',
                  wordBreak: 'break-word',
                }}
              >
                {run.outerResultText || run.consoleChunks.join('\n')}
              </pre>
              {run.spilledOutputPath && (
                <div style={{ marginTop: '6px', color: 'var(--color-text-secondary)', fontSize: '11px' }}>
                  {t('chat.ptc.card.spilledOutputHint', { path: run.spilledOutputPath })}
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
