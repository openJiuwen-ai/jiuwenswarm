import { type KeyboardEvent, type MouseEvent, type ReactNode } from 'react';
import { EntityHeader, type EntityHeaderAvatar, type EntityHeaderTag } from '../EntityHeader/EntityHeader';
import { useAdaptiveTooltip } from '../../../hooks/useAdaptiveTooltip';
import './PageCard.css';

export interface PageCardActionProps {
  icon: ReactNode;
  onClick?: (e: MouseEvent<HTMLButtonElement>) => void;
  disabled?: boolean;
  tooltip?: string;
}

/** 悬停浮现的单个主操作按钮（.page-card__actions，占位在标题行右侧文档流内）。
 *  与 action 互斥：action 优先，传了 action 时 defaultButton/actionSlot 均忽略。
 *  defaultButton 与 actionSlot 可同传：两者并排渲染在悬停容器内（actionSlot 在前，
 *  如「⋯」菜单 + 主按钮），只传其一时行为不变。 */
export interface PageCardDefaultButton {
  text: string;
  onClick?: (e: MouseEvent<HTMLButtonElement>) => void;
  disabled?: boolean;
  busy?: boolean;
  className?: string;
  testId?: string;
  variant?: string;
}

export type PageCardAvatar = EntityHeaderAvatar;

export interface PageCardProps {
  avatar: PageCardAvatar;
  title: string;
  titleEnd?: ReactNode;
  /** Optional control rendered before the avatar, e.g. a batch-selection checkbox. */
  leading?: ReactNode;
  label?: EntityHeaderTag[];
  action?: PageCardActionProps;
  actionSlot?: ReactNode;
  defaultButton?: PageCardDefaultButton;
  description?: string;
  onClick?: () => void;
  interactive?: boolean;
  selected?: boolean;
  disabled?: boolean;
  actionsHover?: boolean;
  ariaLabel?: string;
  className?: string;
  testId?: string;
  headerTestId?: string;
  variant?: string;
}

export function PageCard({
  avatar,
  title,
  titleEnd,
  leading,
  label,
  action,
  actionSlot,
  defaultButton,
  description,
  onClick,
  interactive = false,
  selected,
  disabled = false,
  actionsHover = false,
  ariaLabel,
  className,
  testId,
  headerTestId,
  variant,
}: PageCardProps) {
  const classNames = ['page-card'];
  if (className) classNames.push(className);
  if (selected) classNames.push('page-card--selected');
  if (disabled) classNames.push('page-card--disabled');

  const { tooltip, handlers: tooltipHandlers } = useAdaptiveTooltip({ placement: 'top' });

  const hasLabel = Array.isArray(label) && label.length > 0;
  const handleKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!interactive || disabled || !onClick || event.target !== event.currentTarget) return;
    if (event.key !== 'Enter' && event.key !== ' ') return;
    event.preventDefault();
    onClick();
  };

  const iconAction = action ? (
    <button
      type="button"
      className="page-card-action"
      disabled={action.disabled}
      onClick={(e) => {
        e.stopPropagation();
        action.onClick?.(e);
      }}
      data-tooltip={action.tooltip}
      {...(action.tooltip ? tooltipHandlers : {})}
    >
      {action.icon}
    </button>
  ) : null;

  const defaultButtonAction = defaultButton ? (
    <div className="page-card__actions" onClick={(e) => e.stopPropagation()}>
      {actionSlot}
      <button
        type="button"
        className={['page-card__default-button', defaultButton.className].filter(Boolean).join(' ')}
        data-testid={defaultButton.testId ?? 'page-card-default-button'}
        data-variant={defaultButton.variant ?? variant}
        disabled={defaultButton.disabled}
        aria-disabled={defaultButton.disabled || undefined}
        aria-busy={defaultButton.busy || undefined}
        onClick={(e) => {
          e.stopPropagation();
          defaultButton.onClick?.(e);
        }}
      >
        {defaultButton.text}
      </button>
    </div>
  ) : null;

  const actionNode = action ? iconAction : (defaultButtonAction ?? actionSlot);

  return (
    <div
      onClick={disabled ? undefined : onClick}
      onKeyDown={handleKeyDown}
      role={interactive ? 'button' : undefined}
      tabIndex={interactive && !disabled ? 0 : undefined}
      aria-label={interactive ? ariaLabel : undefined}
      aria-disabled={interactive && disabled ? true : undefined}
      aria-pressed={interactive && selected !== undefined ? selected : undefined}
      className={[...classNames, ...(interactive ? ['page-card--interactive'] : [])].join(' ')}
      data-testid={testId}
      data-variant={variant}
    >
      <EntityHeader
        variant="card"
        testId={headerTestId}
        avatar={avatar}
        title={title}
        titleEnd={titleEnd}
        leading={leading}
        tags={hasLabel ? label : undefined}
        actions={actionsHover ? <div className="page-card-actions-hover">{actionNode}</div> : actionNode}
      />
      {description ? <div className="page-card__body">{description}</div> : null}
      {tooltip}
    </div>
  );
}
