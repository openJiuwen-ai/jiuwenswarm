import clsx from 'clsx';
import { AlertTriangle, CheckCircle2, Loader2, PauseCircle } from 'lucide-react';
import './ContextCompressionProgressBar.css';

export type ContextCompressionBarStatus =
  | 'running'
  | 'completed'
  | 'unchanged'
  | 'failed'
  | 'cancelled'
  | 'paused';

export interface ContextCompressionProgressBarProps {
  status: ContextCompressionBarStatus;
  label: string;
  percent: number;
  variant?: 'standard' | 'compact';
  elapsedText?: string;
  metaText?: string | null;
  showPercent?: boolean;
  showTrack?: boolean;
  className?: string;
  testIdPrefix?: string;
}

export function ContextCompressionProgressBar({
  status,
  label,
  percent,
  variant = 'standard',
  elapsedText,
  metaText,
  showPercent = true,
  showTrack,
  className,
  testIdPrefix = 'context-compression-progress',
}: ContextCompressionProgressBarProps) {
  const clampedPercent = Math.max(0, Math.min(100, Math.round(percent)));
  const isRunning = status === 'running';
  const isCompleted = status === 'completed';
  const isFailed = status === 'failed';
  const isInterrupted = status === 'paused' || status === 'cancelled';
  const shouldRenderTrack =
    showTrack !== undefined ? showTrack : isRunning || isCompleted || isInterrupted;

  const valueTextParts = [label];
  if (showPercent && (isRunning || isCompleted)) {
    valueTextParts.push(`${clampedPercent}%`);
  }
  if (elapsedText) {
    valueTextParts.push(elapsedText);
  }

  return (
    <div
      className={clsx(
        'context-compression-progress',
        `context-compression-progress--${variant}`,
        `context-compression-progress--${status}`,
        className,
      )}
      role="status"
      aria-live="polite"
      data-testid={testIdPrefix}
      data-variant={status}
    >
      <div className="context-compression-progress__header">
        <span className="context-compression-progress__lead">
          {isRunning && (
            <Loader2
              className="context-compression-progress__icon context-compression-progress__icon--spin"
              size={variant === 'compact' ? 13 : 14}
              strokeWidth={2}
              aria-hidden="true"
            />
          )}
          {isCompleted && (
            <CheckCircle2
              className="context-compression-progress__icon"
              size={variant === 'compact' ? 13 : 14}
              strokeWidth={2}
              aria-hidden="true"
            />
          )}
          {isFailed && (
            <AlertTriangle
              className="context-compression-progress__icon"
              size={variant === 'compact' ? 13 : 14}
              strokeWidth={2}
              aria-hidden="true"
            />
          )}
          {isInterrupted && (
            <PauseCircle
              className="context-compression-progress__icon"
              size={variant === 'compact' ? 13 : 14}
              strokeWidth={2}
              aria-hidden="true"
            />
          )}
          <span
            className={clsx(
              'context-compression-progress__label',
              isRunning && 'context-compression-running-text',
            )}
            data-testid={`${testIdPrefix}-label`}
          >
            {label}
          </span>
          {metaText && (
            <span
              className="context-compression-progress__meta"
              data-testid={`${testIdPrefix}-meta`}
            >
              {metaText}
            </span>
          )}
        </span>
        <span className="context-compression-progress__tail">
          {showPercent && (isRunning || isCompleted) && (
            <span
              className="context-compression-progress__percent"
              data-testid={`${testIdPrefix}-percent`}
            >
              {clampedPercent}%
            </span>
          )}
          {elapsedText && (
            <span
              className="context-compression-progress__elapsed context-compression-elapsed"
              data-testid={`${testIdPrefix}-elapsed`}
            >
              {elapsedText}
            </span>
          )}
        </span>
      </div>

      {shouldRenderTrack && (
        <div
          className="context-compression-progress__track"
          role="progressbar"
          aria-label={label}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={clampedPercent}
          aria-valuetext={valueTextParts.join(' · ')}
          data-testid={`${testIdPrefix}-track`}
        >
          <div
            className="context-compression-progress__fill"
            data-testid={`${testIdPrefix}-fill`}
            style={{ width: `${clampedPercent}%` }}
          />
        </div>
      )}
    </div>
  );
}
