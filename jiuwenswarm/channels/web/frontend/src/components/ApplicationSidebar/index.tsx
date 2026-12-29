/**
 * Unified navigation rail view shared by personal (`SessionSidebar`) and team (`JiuwenMateRail`) modes.
 * Owns visual structure, styles (`ApplicationSidebar.css`), overflow menu state, temporary restore-default-menu
 * state, and display acknowledgement receipts.
 */

import { useCallback, useEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Ellipsis, RotateCcw } from 'lucide-react';
import { AnchoredMenu } from '../../features/webui/react/AnchoredMenu.tsx';
import type { WebUIPageTarget } from '../../features/webui/react/WebUISlotContext.ts';
import { useApplicationMenu } from '../../features/webui/react/useApplicationMenu.tsx';
import type { UnifiedMenuItem } from '../../features/webui/react/menuLayout.ts';
import './ApplicationSidebar.css';

export interface ApplicationSidebarProps {
  builtinItems: readonly UnifiedMenuItem[];
  logo: ReactNode;
  headerContent?: ReactNode;
  footer?: ReactNode;
  style?: CSSProperties;
  navAriaLabel?: string;
  openMenuPage?: WebUIPageTarget | null;
  testId?: string;
  navTestId?: string;
  logoTestId?: string;
}

export function ApplicationSidebar({
  builtinItems,
  logo,
  headerContent,
  footer,
  style,
  navAriaLabel,
  openMenuPage,
  testId = 'application-sidebar',
  navTestId,
  logoTestId = 'session-sidebar-logo',
}: ApplicationSidebarProps) {
  const { t } = useTranslation();
  const [overflowOpen, setOverflowOpen] = useState(false);
  const [restoreDefaults, setRestoreDefaults] = useState(false);
  const overflowTriggerRef = useRef<HTMLButtonElement>(null);

  const {
    visibleItems,
    overflowItems,
    hasActiveOverflow,
    policy,
    markDisplayed,
    hiddenBuiltinCount,
  } = useApplicationMenu({
    builtinItems,
    ignoreVisibilityOverrides: restoreDefaults,
    openMenuPage,
  });

  const showOverflow = policy.enableOverflow && overflowItems.length > 0;
  const closeOverflow = useCallback(() => setOverflowOpen(false), []);
  const hasClickableItem = visibleItems.some((item) => !item.disabled)
    || overflowItems.some((item) => !item.disabled);
  const showRestoreDefaults = !restoreDefaults && !hasClickableItem && hiddenBuiltinCount > 0;

  useEffect(() => {
    if (!showOverflow) setOverflowOpen(false);
  }, [showOverflow]);

  // Reset the temporary override once no builtin items are hidden by policy anymore.
  useEffect(() => {
    if (hiddenBuiltinCount === 0 && restoreDefaults) {
      setRestoreDefaults(false);
    }
  }, [hiddenBuiltinCount, restoreDefaults]);

  // Acknowledge plugin MenuItem frames only after their respective host surface has committed.
  useEffect(() => {
    const visiblePluginKeys = visibleItems
      .filter((item) => item.source === 'plugin')
      .map((item) => item.id);
    if (visiblePluginKeys.length > 0) {
      markDisplayed(visiblePluginKeys);
    }
  }, [visibleItems, markDisplayed]);

  useEffect(() => {
    if (!overflowOpen) return;
    const overflowPluginKeys = overflowItems
      .filter((item) => item.source === 'plugin')
      .map((item) => item.id);
    if (overflowPluginKeys.length > 0) {
      markDisplayed(overflowPluginKeys);
    }
  }, [overflowOpen, overflowItems, markDisplayed]);

  // Keep legacy `session-sidebar-*` default test IDs for existing sidebar tests.
  const renderMenuItem = (item: UnifiedMenuItem, inOverflow = false) => (
    <button
      key={`${item.source}:${item.id}`}
      type="button"
      role={inOverflow ? 'menuitem' : undefined}
      disabled={item.disabled}
      aria-pressed={item.active}
      className={`icon-rail-nav-item${item.active ? ' icon-rail-nav-item--active' : ''}`}
      onClick={() => {
        if (item.disabled) return;
        if (inOverflow) setOverflowOpen(false);
        item.onSelect();
      }}
      onPointerDownCapture={item.meta?.onPointerDownCapture}
      onMouseEnter={item.meta?.onMouseEnter}
      onMouseLeave={item.meta?.onMouseLeave}
      aria-label={item.label}
      title={item.label}
      data-testid={item.meta?.testId ?? 'session-sidebar-nav-item'}
      data-variant={item.meta?.variant ?? item.id}
      data-model-setup-guide-target={item.meta?.guideTarget}
    >
      <span className="icon-rail-nav-item__icon">{item.icon}</span>
      <span className={`icon-rail-nav-item__label${item.meta?.multilineLabel ? ' icon-rail-nav-item__label--multiline' : ''}`}>
        {item.label}
      </span>
    </button>
  );

  const moreLabel = t('nav.more');
  const restoreLabel = t('nav.restoreDefaultMenu');

  return (
    <aside style={style} className="sidebar sidebar--icon-rail" data-testid={testId}>
      <div className="icon-rail-logo" data-testid={logoTestId}>
        {logo}
      </div>
      <nav className="icon-rail-scroll" aria-label={navAriaLabel} data-testid={navTestId}>
        {headerContent}
        {visibleItems.map((item) => renderMenuItem(item))}

        {showOverflow && (
          <div className="icon-rail-overflow">
            <button
              ref={overflowTriggerRef}
              type="button"
              aria-pressed={hasActiveOverflow}
              className={`icon-rail-nav-item icon-rail-overflow-trigger${hasActiveOverflow ? ' icon-rail-nav-item--active' : ''}`}
              onClick={() => setOverflowOpen((open) => !open)}
              aria-label={moreLabel}
              title={moreLabel}
              aria-expanded={overflowOpen}
              aria-haspopup="menu"
              data-testid="session-sidebar-overflow-button"
            >
              <span className="icon-rail-nav-item__icon"><Ellipsis size={16} aria-hidden="true" /></span>
              <span className="icon-rail-nav-item__label">{moreLabel}</span>
            </button>
            {overflowOpen && (
              <AnchoredMenu
                anchorRef={overflowTriggerRef}
                onClose={closeOverflow}
                className="icon-rail-overflow-menu"
                style={style}
                testId="session-sidebar-overflow-menu"
              >
                {overflowItems.map((item) => renderMenuItem(item, true))}
              </AnchoredMenu>
            )}
          </div>
        )}

        {showRestoreDefaults && (
          <button
            type="button"
            className="icon-rail-nav-item icon-rail-nav-item--restore"
            onClick={() => setRestoreDefaults(true)}
            aria-label={restoreLabel}
            title={restoreLabel}
            data-testid="session-sidebar-restore-default"
          >
            <span className="icon-rail-nav-item__icon"><RotateCcw size={16} aria-hidden="true" /></span>
            <span className="icon-rail-nav-item__label icon-rail-nav-item__label--multiline">{restoreLabel}</span>
          </button>
        )}

        <div className="icon-rail-spacer" />
      </nav>
      {footer}
    </aside>
  );
}
