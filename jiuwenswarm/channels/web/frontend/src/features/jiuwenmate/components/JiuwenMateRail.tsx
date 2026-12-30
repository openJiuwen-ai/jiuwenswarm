import { useMemo } from 'react';
import { Box, House, LayoutGrid, MessageCirclePlus, Puzzle, Settings2, Zap } from 'lucide-react';
import type { ComponentType, SVGProps } from 'react';
import { useTranslation } from 'react-i18next';
import MemoryIcon from '../../../assets/memory.svg?react';
import logo from '../../../assets/jiuwenmate/icons/logo.svg';
import { ApplicationSidebar } from '../../../components/ApplicationSidebar';
import type { UnifiedMenuItem } from '../../webui/react/menuLayout.ts';
import { visibleJiuwenMatePublicPages } from '../publicNav';
import type { JiuwenMateExistingPage } from '../types';
import { JiuwenMateModeSwitch } from './JiuwenMateModeSwitch';

export type JiuwenMateRailView = 'messages' | 'office';

interface JiuwenMateRailProps {
  activeView: JiuwenMateRailView | null;
  activePublicLabel: string | null;
  hiddenPages?: readonly JiuwenMateExistingPage[];
  onViewChange: (view: JiuwenMateRailView) => void;
  onOpenExistingPage: (nav: JiuwenMateExistingPage, labelKey: string) => void;
  onExit: () => void;
}

const localItems = [
  { value: 'office' as const, labelKey: 'jiuwenmate.nav.office', icon: House, order: 100 },
  { value: 'messages' as const, labelKey: 'jiuwenmate.nav.messages', icon: MessageCirclePlus, order: 200 },
];

const existingIcons: Record<string, ComponentType<SVGProps<SVGSVGElement>>> = {
  'jiuwenmate.nav.plaza': LayoutGrid,
  'jiuwenmate.nav.assets': Box,
  'nav.memory': MemoryIcon,
  'jiuwenmate.nav.skills': Zap,
  'jiuwenmate.nav.extensions': Puzzle,
  'jiuwenmate.nav.settings': Settings2,
};

const PUBLIC_PAGE_ORDER: Readonly<Record<JiuwenMateExistingPage, number>> = {
  agents: 300,
  personalContext: 400,
  memory: 500,
  skills: 600,
  connectorMarket: 700,
  settings: 800,
};

export function JiuwenMateRail({
  activeView,
  activePublicLabel,
  hiddenPages = [],
  onViewChange,
  onOpenExistingPage,
  onExit,
}: JiuwenMateRailProps) {
  const { t } = useTranslation();

  const builtinItems = useMemo<UnifiedMenuItem[]>(() => {
    const nativeItems: UnifiedMenuItem[] = localItems.map((item) => {
      const Icon = item.icon;
      return {
        id: item.value,
        source: 'builtin',
        order: item.order,
        active: activePublicLabel == null && activeView === item.value,
        label: t(item.labelKey),
        icon: <Icon aria-hidden />,
        onSelect: () => onViewChange(item.value),
        meta: {
          variant: item.value,
          testId: 'jiuwenmate-rail-local-item',
        },
      };
    });
    const publicItems: UnifiedMenuItem[] = visibleJiuwenMatePublicPages(hiddenPages).map((item) => {
      const Icon = existingIcons[item.labelKey];
      return {
        id: item.nav,
        source: 'builtin',
        order: PUBLIC_PAGE_ORDER[item.nav],
        active: activePublicLabel === item.labelKey,
        label: t(item.labelKey),
        icon: <Icon aria-hidden />,
        onSelect: () => onOpenExistingPage(item.nav, item.labelKey),
        meta: {
          variant: item.labelKey,
          testId: 'jiuwenmate-rail-existing-item',
        },
      };
    });
    return [...nativeItems, ...publicItems];
  }, [activePublicLabel, activeView, hiddenPages, onOpenExistingPage, onViewChange, t]);

  return (
    <ApplicationSidebar
      builtinItems={builtinItems}
      logo={<img src={logo} alt="JiuwenMate" width={28} height={28} />}
      navAriaLabel="JiuwenMate"
      testId="jiuwenmate-rail"
      navTestId="jiuwenmate-rail-nav"
      logoTestId="jiuwenmate-rail-logo"
      footer={<JiuwenMateModeSwitch active label={t('jiuwenmate.mode.personal')} onToggle={onExit} />}
    />
  );
}
