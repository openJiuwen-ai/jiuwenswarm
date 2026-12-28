import type { ReactNode } from 'react';
import { BookOpenCheck, ChevronDown } from 'lucide-react';

export function MaintenanceIcon() {
  return <BookOpenCheck className="pc-services__maintenance-icon" size={24} aria-hidden="true" />;
}

type CategoryProps = {
  icon: ReactNode;
  title: string;
  gitcode?: boolean;
  children?: ReactNode;
};

export function CategoryButton({
  icon, title, gitcode, children, active, unauthorized = false, onClick, testId,
}: CategoryProps & { active: boolean; unauthorized?: boolean; onClick: () => void; testId?: string }) {
  return (
    <button
      type="button"
      className={`pc-services__cat${active ? ' is-active' : ''}${unauthorized ? ' is-disabled' : ''}`}
      aria-pressed={active}
      data-testid={testId}
      onClick={onClick}
    >
      <span className={`pc-services__cat-icon${gitcode ? ' pc-services__cat-icon--gitcode' : ''}`}>{icon}</span>
      <span className="pc-services__cat-name">{title}</span>
      {children}
    </button>
  );
}

export function CategoryHeader({ icon, title, gitcode, children }: CategoryProps) {
  return (
    <div className="pc-services__list-head">
      <div className="pc-services__list-head-left">
        <span className={`pc-services__list-icon${gitcode ? ' pc-services__list-icon--gitcode' : ''}`}>{icon}</span>
        <h3 className="pc-services__list-title">{title}</h3>
      </div>
      {children}
    </div>
  );
}

export function ServiceCardFrame({ title, tooltip, testId, variant, kind, children }: {
  title: string; tooltip?: string; testId: string; variant: string; kind?: string; children: ReactNode;
}) {
  return (
    <article className="pc-services__card" data-testid={testId} data-variant={variant} data-kind={kind}>
      <div className="pc-services__card-head" title={tooltip}>{title}</div>
      {children}
    </article>
  );
}

export function CardDetailsToggle({ expanded, detailsId, onClick, testId, label }: {
  expanded: boolean; detailsId: string; onClick: () => void; testId: string; label: string;
}) {
  return (
    <button type="button" className="pc-services__details-toggle" aria-expanded={expanded}
      aria-controls={detailsId} data-testid={testId} onClick={onClick}>
      {label}<ChevronDown size={12} aria-hidden="true" />
    </button>
  );
}

const RING = 'M8 3C5.24 3 3 5.24 3 8C3 10.76 5.24 13 8 13C10.76 13 13 10.76 13 8C13 5.24 10.76 3 8 3ZM8 11C6.34 11 5 9.66 5 8C5 6.34 6.34 5 8 5C9.66 5 11 6.34 11 8C11 9.66 9.66 11 8 11Z';
const WAITING = 'M11 11L5 11L5 9.03003L3 9.03003L3 11C3 12.1 3.9 13 5 13L11 13C12.1 13 13 12.1 13 11L13 9.03003L11 9.03003L11 11ZM11 3L5 3C3.9 3 3 3.9 3 5L3 7.03L5 7.03L5 5L11 5L11 7.03L13 7.03L13 5C13 3.9 12.1 3 11 3Z';

export function StatusIcon({ statusKey }: { statusKey: string }) {
  const pulse = statusKey === 'stateCollecting' ? ' pc-services__status-svg--pulse' : '';
  return (
    <svg aria-hidden="true" className={`pc-services__status-svg pc-services__status-text--${statusKey}${pulse}`}
      viewBox="0 0 16 16" width="14" height="14">
      <path d={statusKey === 'stateWaiting' ? WAITING : RING} fill="currentColor" fillRule="nonzero" />
    </svg>
  );
}
