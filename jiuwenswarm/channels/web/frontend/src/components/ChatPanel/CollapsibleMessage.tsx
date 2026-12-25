/**
 * Collapsible long message content.
 *
 * Wraps a long text body in a 收起/展开 (collapse/expand) toggle so a long user
 * input does not push the rest of the conversation out of view. The body is
 * rendered collapsed by default when its length exceeds ``COLLAPSE_THRESHOLD``;
 * shorter messages render verbatim with no toggle.
 */
import { memo, useMemo, useState, type ReactNode } from 'react';
import { ChevronDown, ChevronUp } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import clsx from 'clsx';

/** Messages at or below this many characters never collapse. */
const COLLAPSE_THRESHOLD = 200;
/** Lines visible while collapsed (matches the CSS -webkit-line-clamp value). */
const COLLAPSED_LINE_COUNT = 6;

interface CollapsibleMessageProps {
  /** Plain-text length used to decide whether the toggle appears. */
  length: number;
  /** Rendered body shown when expanded (or when below threshold). */
  children: ReactNode;
  className?: string;
  testId?: string;
  /** Render children verbatim without clamp or toggle (e.g. static export/preview). */
  disableCollapse?: boolean;
}

function CollapsibleMessageImpl({
  length,
  children,
  className,
  testId,
  disableCollapse = false,
}: CollapsibleMessageProps) {
  const { t } = useTranslation();
  const collapsible = !disableCollapse && length > COLLAPSE_THRESHOLD;
  const [expanded, setExpanded] = useState(false);

  const toggleLabel = useMemo(
    () => (expanded ? t('chatUi.collapse') : t('chatUi.expand')),
    [expanded, t],
  );

  if (!collapsible) {
    return (
      <div className={className} data-testid={testId}>
        {children}
      </div>
    );
  }

  return (
    <div
      className={clsx('chat-collapsible', expanded && 'chat-collapsible--expanded', className)}
      data-testid={testId ?? 'chat-panel-collapsible'}
    >
      <div
        className={clsx('chat-collapsible__body', !expanded && 'chat-collapsible__body--clamped')}
      >
        {children}
      </div>
      <button
        type="button"
        className="chat-collapsible__toggle"
        onClick={() => setExpanded((prev) => !prev)}
        aria-expanded={expanded}
        title={expanded ? toggleLabel : `${toggleLabel} (${COLLAPSED_LINE_COUNT} ${t('chatUi.collapseLinesSuffix')})`}
        data-testid="chat-panel-collapsible-toggle"
      >
        {expanded ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
        <span>{toggleLabel}</span>
      </button>
    </div>
  );
}

export const CollapsibleMessage = memo(CollapsibleMessageImpl);
