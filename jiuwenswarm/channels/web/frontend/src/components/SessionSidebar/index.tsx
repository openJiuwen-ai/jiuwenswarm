/**
 * SessionSidebar Component
 *
 * Redesigned sidebar with logo and navigation.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Ellipsis } from 'lucide-react';
import './SessionSidebar.css';
import PlusIcon from '../../assets/sidebar/plus.svg?react';
import SettingsIcon from '../../assets/settings/app-navigation/settings.svg?react';
import UpdateIcon from '../../assets/sidebar/download-update.svg?react';
import WorkIcon from '../../assets/工作.svg?react';
import MemoryIcon from '../../assets/memory.svg?react';
import SkillDesignIcon from '../../assets/agent-management/agent-skill.svg?react';
import AgentDesignIcon from '../../assets/智能体.svg?react';
import PluginIcon from '../../assets/agent-management/extension.svg?react';
import ReaNavIcon from '../../assets/sidebar/rea.svg';
import type { SidebarNavKey } from '../../utils/frontendPlatform';
import type {
  ApplicationPluginContribution,
  ApplicationPluginNavKey,
} from '../../applicationPlugins/types';
import { EnterpriseContextSwitcher } from './EnterpriseContextSwitcher';
import { JiuwenMateModeSwitch } from '../../features/jiuwenmate/components/JiuwenMateModeSwitch';
import {
  AnchoredMenu,
  WebUIHost,
  useAppearancePart,
  useApplicationMenu,
  type UnifiedMenuItem,
} from '../../features/webui';
import { SidebarBrandLogo } from './SidebarBrandLogo';

type MainNavKey = SidebarNavKey | 'connectorMarket' | 'webui' | ApplicationPluginNavKey;

interface SessionSidebarProps {
  webUIReady?: boolean;
  activeNav: MainNavKey;
  onNavigate: (nav: MainNavKey) => void;
  onNewSession?: () => void;
  showNewSession?: boolean;
  hiddenNavItems?: MainNavKey[];
  applicationPlugins?: ApplicationPluginContribution[];
  /** 导航图标 hover 变化：进入传 key、移出传 null（multi-session 侧栏收起态的 hover 预览用） */
  onNavItemHover?: (key: MainNavKey | null) => void;
  onNavItemPointerDownCapture?: (key: MainNavKey) => void;
  onToggleJiuwenMate?: () => void;
}

interface NavItem {
  key: MainNavKey;
  labelKey?: string;
  label?: string;
  icon: React.ReactNode;
  position?: number;
}

const MAX_VISIBLE_NAV_ITEMS = 8;

// "扩展"（连接器市场：插件+MCP）导航图标——和 plugin.svg（Harness 插件管理，纯命名撞车、
// 业务无关）故意区分开，用网格/市场的视觉隐喻而不是拼图块。
const connectorMarketNavIcon = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.5}>
    <rect x="3" y="3" width="7" height="7" rx="1.5" strokeLinecap="round" strokeLinejoin="round" />
    <rect x="14" y="3" width="7" height="7" rx="1.5" strokeLinecap="round" strokeLinejoin="round" />
    <rect x="3" y="14" width="7" height="7" rx="1.5" strokeLinecap="round" strokeLinejoin="round" />
    <path strokeLinecap="round" strokeLinejoin="round" d="M17.5 14v7m-3.5-3.5h7" />
  </svg>
);

const teamNavIcon = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.5}>
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      d="M18 18.72a8.96 8.96 0 01-12 0m12 0a3.75 3.75 0 00-6 0m6 0A8.96 8.96 0 0012 15.75a8.96 8.96 0 00-6 2.97m12 0A9 9 0 1012 21a8.96 8.96 0 006-2.28zM15 9.75a3 3 0 11-6 0 3 3 0 016 0zm6 3a2.25 2.25 0 11-4.5 0 2.25 2.25 0 014.5 0zm-13.5 0a2.25 2.25 0 11-4.5 0 2.25 2.25 0 014.5 0z"
    />
  </svg>
);

// "应用市场"导航图标——店面/雨棚隐喻，和"扩展"的网格图标、plugin.svg 区分开。
const appMarketNavIcon = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.5}>
    <path strokeLinecap="round" strokeLinejoin="round" d="M4.5 10.5V19a1.5 1.5 0 0 0 1.5 1.5h12a1.5 1.5 0 0 0 1.5-1.5v-8.5" />
    <path strokeLinecap="round" strokeLinejoin="round" d="M3 7.5h18v1.75a2.25 2.25 0 0 1-4.5 0 2.25 2.25 0 0 1-4.5 0 2.25 2.25 0 0 1-4.5 0 2.25 2.25 0 0 1-4.5 0Z" />
    <path strokeLinecap="round" strokeLinejoin="round" d="M9.75 20.5v-4a1.5 1.5 0 0 1 1.5-1.5h1.5a1.5 1.5 0 0 1 1.5 1.5v4" />
    <path strokeLinecap="round" strokeLinejoin="round" d="M5 7.5 6.7 4.9a2 2 0 0 1 1.68-.9h7.24a2 2 0 0 1 1.68.9L19 7.5" />
  </svg>
);

const experimentsNavIcon = (
  <svg viewBox="0 0 16 16" xmlns="http://www.w3.org/2000/svg" width="16.000000" height="16.000000" fill="none">
    <rect id="rsi" width="16.000000" height="16.000000" x="0.000000" y="0.000000" />
    <path
      id="形状结合"
      d="M10.25 1.5C10.42 1.5 10.58 1.53 10.73 1.59C10.88 1.65 11.01 1.74 11.13 1.86C11.25 1.98 11.34 2.12 11.4 2.26C11.46 2.41 11.49 2.57 11.49 2.74C11.49 2.91 11.46 3.07 11.4 3.22C11.34 3.37 11.25 3.5 11.13 3.62C11.01 3.74 10.87 3.83 10.73 3.89C10.66 3.92 10.58 3.94 10.5 3.96L10.5 6.45C10.5 6.45 10.5 6.54 10.52 6.59C10.52 6.59 10.55 6.68 10.58 6.72L13.51 11.44C13.72 11.77 13.82 12.11 13.83 12.45C13.83 12.79 13.75 13.13 13.56 13.47C13.37 13.81 13.13 14.07 12.84 14.24C12.55 14.41 12.21 14.5 11.82 14.5L4.21 14.5C3.82 14.5 3.48 14.41 3.19 14.24C2.9 14.07 2.66 13.81 2.47 13.47C2.28 13.13 2.19 12.79 2.2 12.45C2.2 12.11 2.32 11.78 2.52 11.44L5.45 6.72C5.45 6.72 5.49 6.64 5.51 6.59C5.52 6.55 5.53 6.5 5.53 6.45L5.53 3.96C5.45 3.94 5.37 3.92 5.3 3.89C5.15 3.83 5.02 3.74 4.9 3.62C4.78 3.5 4.69 3.36 4.63 3.22C4.57 3.07 4.54 2.91 4.54 2.74C4.54 2.57 4.57 2.41 4.63 2.26C4.69 2.11 4.78 1.98 4.9 1.86C5.02 1.74 5.16 1.65 5.3 1.59C5.45 1.53 5.61 1.5 5.78 1.5L10.28 1.5L10.25 1.5ZM10.44 2.94C10.44 2.94 10.34 3 10.25 3L5.75 3C5.67 3 5.6 2.98 5.56 2.94C5.52 2.9 5.5 2.84 5.5 2.75C5.5 2.66 5.52 2.6 5.56 2.56C5.6 2.52 5.66 2.5 5.75 2.5L10.25 2.5C10.33 2.5 10.4 2.52 10.44 2.56C10.48 2.6 10.5 2.66 10.5 2.75C10.5 2.84 10.48 2.9 10.44 2.94ZM6.5 4L9.5 4L9.5 6.46C9.5 6.6 9.52 6.74 9.56 6.87C9.6 7 9.65 7.12 9.72 7.23C9.49 7.2 9.27 7.2 9.07 7.21C8.74 7.23 8.33 7.34 7.84 7.52C7.43 7.67 7.11 7.75 6.88 7.77C6.62 7.79 6.33 7.76 6.02 7.68L6.29 7.24C6.37 7.12 6.42 6.99 6.46 6.86C6.5 6.73 6.52 6.59 6.52 6.45L6.52 3.99L6.5 4ZM9.13 8.22C9.51 8.19 9.95 8.27 10.46 8.45L12.65 11.98C12.75 12.15 12.81 12.31 12.81 12.48C12.81 12.65 12.77 12.82 12.67 12.99C12.57 13.16 12.45 13.29 12.31 13.38C12.16 13.47 11.99 13.51 11.8 13.51L4.19 13.51C3.99 13.51 3.82 13.47 3.68 13.38C3.53 13.29 3.41 13.17 3.32 12.99C3.22 12.82 3.18 12.65 3.18 12.48C3.18 12.31 3.24 12.14 3.34 11.98L5.45 8.59C5.99 8.76 6.49 8.82 6.94 8.79C7.27 8.77 7.68 8.66 8.17 8.48C8.58 8.33 8.9 8.25 9.13 8.23L9.13 8.22Z"
      fill="currentColor"
      fillRule="evenodd"
    />
  </svg>
);

// "个人上下文"导航图标——文档/知识库隐喻，内联 SVG 避免引入缺失的图标资源。
const personalContextNavIcon = (
  <svg viewBox="0 0 16 16" width="16" height="16" fill="none">
    <path
      fillRule="evenodd"
      d="M12 3C13.1046 3 14 3.89543 14 5C14 6.10457 13.1046 7 12 7L2 7C2 7 2.99999 6 2.99999 5C2.99999 4 2 3 2 3L12 3Z"
      stroke="currentColor"
      strokeLinejoin="round"
      strokeWidth={1}
    />
    <path
      fillRule="evenodd"
      d="M10 0C11.1046 0 12 0.89543 12 2C12 3.10457 11.1046 4 10 4L0 4C0 4 0.999991 3 0.999991 2C0.999992 1 0 0 0 0L10 0Z"
      stroke="currentColor"
      strokeLinejoin="round"
      strokeWidth={1}
      transform="matrix(-1,0,0,1,14,9)"
    />
  </svg>
);


const workspaceNavIcon = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.5}>
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      d="M2.25 12.75V12A2.25 2.25 0 014.5 9.75h15A2.25 2.25 0 0121.75 12v.75m-8.69-6.44l-2.12-2.12a1.5 1.5 0 00-1.061-.44H4.5A2.25 2.25 0 002.25 6v12a2.25 2.25 0 002.25 2.25h15A2.25 2.25 0 0021.75 18V9a2.25 2.25 0 00-2.25-2.25h-5.379a1.5 1.5 0 01-1.06-.44z"
    />
  </svg>
);

/** 7519：「我的申请」文档图标，挂在侧栏底部 spacer 下方，不与工作空间共用文件夹。 */
const approvalsNavIcon = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.5}>
    <path
      strokeLinecap="round"
      strokeLinejoin="round"
      d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z"
    />
  </svg>
);

const mainNavItems: NavItem[] = [
  { key: 'chat', labelKey: 'nav.work', icon: <WorkIcon aria-hidden /> },
  { key: 'agents', labelKey: 'nav.agent', icon: <AgentDesignIcon aria-hidden /> },
  { key: 'workspace', labelKey: 'nav.workspace', icon: workspaceNavIcon },
  { key: 'teams', labelKey: 'nav.teams', icon: teamNavIcon },
  { key: 'skills', labelKey: 'nav.skills', icon: <SkillDesignIcon aria-hidden /> },
  { key: 'rea', labelKey: 'nav.rea', icon: <img src={ReaNavIcon} alt="" width={16} height={16} /> },
  { key: 'connectorMarket', labelKey: 'nav.connectorMarket', icon: connectorMarketNavIcon },
  { key: 'appMarket', labelKey: 'nav.appMarket', icon: appMarketNavIcon },
  { key: 'experiments', labelKey: 'nav.experiments', icon: experimentsNavIcon },
  { key: 'personalContext', labelKey: 'nav.personalContext', icon: personalContextNavIcon },
  { key: 'memory', labelKey: 'nav.memory', icon: <MemoryIcon aria-hidden /> },
  { key: 'settings', labelKey: 'nav.settings', icon: <SettingsIcon aria-hidden /> },
  { key: 'updatepanel', labelKey: 'nav.update', icon: <UpdateIcon aria-hidden /> },
];

export function SessionSidebar({
  webUIReady = true,
  activeNav,
  onNavigate,
  onNewSession,
  showNewSession = true,
  hiddenNavItems = [],
  applicationPlugins = [],
  onNavItemHover,
  onNavItemPointerDownCapture,
  onToggleJiuwenMate,
}: SessionSidebarProps) {
  const { t } = useTranslation();
  const sidebarStyle = useAppearancePart('colors')?.surfaces?.sidebar;
  const footerMountOptions = useMemo(() => ({ notifyReady: webUIReady }), [webUIReady]);
  const [overflowOpen, setOverflowOpen] = useState(false);
  const overflowTriggerRef = useRef<HTMLButtonElement>(null);

  const handleNewSession = useCallback(() => {
    onNavigate('chat');
    if (onNewSession) {
      onNewSession();
    }
  }, [onNavigate, onNewSession]);

  const handleNavClick = useCallback((nav: MainNavKey) => {
    onNavigate(nav);
  }, [onNavigate]);

  const getNavItemLabel = useCallback(
    (item: NavItem) => (item.labelKey ? t(item.labelKey) : item.label || item.key),
    [t],
  );
  const builtinMenuItems = useMemo<UnifiedMenuItem[]>(() => {
    const applicationPluginItems: NavItem[] = applicationPlugins
      .filter((plugin) => plugin.enabled !== false)
      .map((plugin, index) => ({
        key: plugin.nav_key as MainNavKey,
        labelKey: plugin.title_i18n_key,
        label: plugin.title,
        icon: <PluginIcon aria-hidden />,
        position: plugin.position ?? mainNavItems.length + index,
      }));
    const allNavItems: NavItem[] = [
      ...mainNavItems.map((item, index) => ({ ...item, position: index })),
      ...applicationPluginItems,
      {
        key: 'approvals',
        labelKey: 'nav.approvals',
        icon: approvalsNavIcon,
        position: mainNavItems.length + applicationPluginItems.length,
      },
    ];
    return allNavItems
      .filter((item) => !hiddenNavItems.includes(item.key))
      .map((item, index) => ({
        id: item.key,
        source: 'builtin' as const,
        // Map builtin positions to a sparse scale so plugin MenuItem entries can sort between them.
        order: ((item.position ?? (allNavItems.length + index)) + 1) * 100,
        // 定时任务（cron）是"任务"区内与会话同级的视图，没有独立的导航图标，
        // 因此进入定时任务时"任务"导航项也应保持选中态
        active: activeNav === item.key || (item.key === 'chat' && activeNav === 'cron'),
        label: getNavItemLabel(item),
        icon: item.icon,
        onSelect: () => handleNavClick(item.key),
        meta: {
          variant: item.key,
          testId: 'session-sidebar-nav-item',
          multilineLabel: item.key === 'personalContext',
          guideTarget: item.key === 'settings' ? 'settings' : undefined,
          onPointerDownCapture: () => onNavItemPointerDownCapture?.(item.key),
          onMouseEnter: () => onNavItemHover?.(item.key),
          onMouseLeave: () => onNavItemHover?.(null),
        },
      }));
  }, [
    applicationPlugins,
    hiddenNavItems,
    activeNav,
    getNavItemLabel,
    handleNavClick,
    onNavItemPointerDownCapture,
    onNavItemHover,
  ]);

  const {
    visibleItems,
    overflowItems,
    hasActiveOverflow,
    policy,
    markDisplayed,
    localViews,
  } = useApplicationMenu({
    builtinItems: builtinMenuItems,
    defaultMaxVisible: MAX_VISIBLE_NAV_ITEMS,
  });

  const showOverflow = policy.enableOverflow && overflowItems.length > 0;
  const closeOverflow = useCallback(() => setOverflowOpen(false), []);

  useEffect(() => {
    if (!showOverflow) setOverflowOpen(false);
  }, [showOverflow]);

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

  const renderMenuItem = (item: UnifiedMenuItem, inOverflow = false) => (
    <button
      key={`${item.source}:${item.id}`}
      type="button"
      role={inOverflow ? 'menuitem' : undefined}
      disabled={item.disabled}
      className={`icon-rail-nav-item disabled:cursor-not-allowed disabled:opacity-50${item.active ? ' icon-rail-nav-item--active' : ''}`}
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

  return (
    <aside style={sidebarStyle} className="sidebar sidebar--icon-rail" data-testid="session-sidebar-rail">
      {localViews}
      <div className="icon-rail-logo" data-testid="session-sidebar-logo">
        <SidebarBrandLogo />
      </div>
      <div className="icon-rail-scroll">
        {showNewSession && (
          <button
            className="icon-rail-nav-item"
            onClick={handleNewSession}
            data-testid="session-sidebar-new-session-button"
          >
            <span className="icon-rail-nav-item__icon">
              <PlusIcon aria-hidden width="16" height="16" />
            </span>
            <span className="icon-rail-nav-item__label">{t('chat.newSession')}</span>
          </button>
        )}

        {visibleItems.map((item) => renderMenuItem(item))}

        {showOverflow && (
          <div className="icon-rail-overflow">
            <button
              ref={overflowTriggerRef}
              type="button"
              className={`icon-rail-nav-item icon-rail-overflow-trigger${hasActiveOverflow ? ' icon-rail-nav-item--active' : ''}`}
              onClick={() => setOverflowOpen((open) => !open)}
              aria-label={t('nav.more')}
              title={t('nav.more')}
              aria-expanded={overflowOpen}
              aria-haspopup="menu"
              data-testid="session-sidebar-overflow-button"
            >
              <span className="icon-rail-nav-item__icon"><Ellipsis size={16} aria-hidden="true" /></span>
              <span className="icon-rail-nav-item__label">{t('nav.more')}</span>
            </button>
            {overflowOpen && (
              <AnchoredMenu
                anchorRef={overflowTriggerRef}
                onClose={closeOverflow}
                className="icon-rail-overflow-menu"
                style={sidebarStyle}
                testId="session-sidebar-overflow-menu"
              >
                {overflowItems.map((item) => renderMenuItem(item, true))}
              </AnchoredMenu>
            )}
          </div>
        )}
        <div className="icon-rail-spacer" />

      </div>
      {onToggleJiuwenMate ? (
        <JiuwenMateModeSwitch
          active={false}
          label={t('jiuwenmate.mode.enter')}
          onToggle={onToggleJiuwenMate}
        />
      ) : null}
      <EnterpriseContextSwitcher />
      <WebUIHost slotId="application.sidebar.footer" sessionId=""
        mountOptions={footerMountOptions}
        className="icon-rail-user-slot" instanceClassName="flex justify-center"
      />
    </aside>
  );
}
