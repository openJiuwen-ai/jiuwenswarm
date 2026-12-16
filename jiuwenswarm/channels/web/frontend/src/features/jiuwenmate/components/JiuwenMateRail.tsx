import { Box, House, LayoutGrid, MessageCirclePlus, Puzzle, Settings2, Zap } from 'lucide-react';
import type { ComponentType, SVGProps } from 'react';
import { useTranslation } from 'react-i18next';
import MemoryIcon from '../../../assets/memory.svg?react';
import defaultLogo from '../../../assets/jiuwenmate/icons/logo.svg';
import { SidebarBrandLogo } from '../../../components/SessionSidebar/SidebarBrandLogo';
import { SidebarFooter } from '../../../components/SessionSidebar/SidebarFooter';
import '../../../components/SessionSidebar/SessionSidebar.css';
import { visibleJiuwenMatePublicPages } from '../publicNav';
import type { JiuwenMateExistingPage } from '../types';
import { JiuwenMateModeSwitch } from './JiuwenMateModeSwitch';

export type JiuwenMateRailView = 'messages' | 'office';

interface JiuwenMateRailProps {
  webUIReady: boolean;
  activeView: JiuwenMateRailView;
  activePublicLabel: string | null;
  hiddenPages?: readonly JiuwenMateExistingPage[];
  onViewChange: (view: JiuwenMateRailView) => void;
  onOpenExistingPage: (nav: JiuwenMateExistingPage, labelKey: string) => void;
  onExit: () => void;
}

const localItems = [
  { value: 'office' as const, labelKey: 'jiuwenmate.nav.office', icon: House },
  { value: 'messages' as const, labelKey: 'jiuwenmate.nav.messages', icon: MessageCirclePlus },
];

const existingIcons: Record<string, ComponentType<SVGProps<SVGSVGElement>>> = {
  'jiuwenmate.nav.plaza': LayoutGrid,
  'jiuwenmate.nav.assets': Box,
  'nav.memory': MemoryIcon,
  'jiuwenmate.nav.skills': Zap,
  'jiuwenmate.nav.extensions': Puzzle,
  'jiuwenmate.nav.settings': Settings2,
};

export function JiuwenMateRail({
  webUIReady,
  activeView,
  activePublicLabel,
  hiddenPages = [],
  onViewChange,
  onOpenExistingPage,
  onExit,
}: JiuwenMateRailProps) {
  const { t } = useTranslation();
  return (
    <aside className="sidebar sidebar--icon-rail" data-testid="jiuwenmate-rail">
      <div className="icon-rail-logo" aria-label="JiuwenMate" data-testid="jiuwenmate-rail-logo">
        <SidebarBrandLogo defaultLogo={defaultLogo} alt="" />
      </div>
      <nav className="icon-rail-scroll" aria-label="JiuwenMate" data-testid="jiuwenmate-rail-nav">
        {localItems.map((item) => {
          const Icon = item.icon;
          const active = activePublicLabel == null && activeView === item.value;
          return (
            <button
              key={item.value}
              type="button"
              className={`icon-rail-nav-item${active ? ' icon-rail-nav-item--active' : ''}`}
              aria-pressed={active}
              onClick={() => onViewChange(item.value)}
              data-testid="jiuwenmate-rail-local-item"
              data-variant={item.value}
            >
              <span className="icon-rail-nav-item__icon"><Icon aria-hidden /></span>
              <span className="icon-rail-nav-item__label">{t(item.labelKey)}</span>
            </button>
          );
        })}
        {visibleJiuwenMatePublicPages(hiddenPages).map((item) => {
          const Icon = existingIcons[item.labelKey];
          const active = activePublicLabel === item.labelKey;
          return (
            <button
              key={item.labelKey}
              type="button"
              className={`icon-rail-nav-item${active ? ' icon-rail-nav-item--active' : ''}`}
              aria-pressed={active}
              onClick={() => onOpenExistingPage(item.nav, item.labelKey)}
              data-testid="jiuwenmate-rail-existing-item"
              data-variant={item.labelKey}
            >
              <span className="icon-rail-nav-item__icon"><Icon aria-hidden /></span>
              <span className="icon-rail-nav-item__label">{t(item.labelKey)}</span>
            </button>
          );
        })}
      </nav>
      <JiuwenMateModeSwitch active label={t('jiuwenmate.mode.personal')} onToggle={onExit} />
      <SidebarFooter ready={webUIReady} />
    </aside>
  );
}
