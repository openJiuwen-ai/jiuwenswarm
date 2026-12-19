import { useTranslation } from 'react-i18next';
import { formatApplicationFailure, formatApplicationFailureContext, type ApplicationFailure } from './applicationFailure';

export function ApplicationFailureNotice({ failure }: { failure: ApplicationFailure }) {
  const { t } = useTranslation();
  return (
    <div className="min-w-0 whitespace-pre-wrap break-words text-sm text-text-muted" data-testid="application-task-failure">
      <div>{formatApplicationFailure(failure, t)}</div>
      <details data-testid="application-task-failure-details">
        <summary>{t(`${failure.namespace}.details`)}</summary>
        <div>{formatApplicationFailureContext(failure, t)}</div>
        {failure.resolution === 'waiting' && <div>{t(`${failure.namespace}.waitingHint`)}</div>}
        <div>{failure.detail}</div>
        <div>{`domain=${failure.domain}; from=${failure.from}; to=${failure.to}; operation=${failure.operation}; code=${failure.code}; result=${failure.result || failure.code}; transitionConfirmed=${failure.transitionConfirmed ?? 'unknown'}; resolution=${failure.resolution || 'legacy'}; waitingFor=${failure.waitingFor?.join(',') || ''}`}</div>
      </details>
    </div>
  );
}
