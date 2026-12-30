import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Ellipsis, Pencil, Trash2 } from 'lucide-react';
import type { AgentGroupCatalogItem } from '../../features/agentManagement';
import { PageCard, type PageCardDefaultButton } from '../ui';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '../ui/DropdownMenu/DropdownMenu';

type GroupCardProps = {
  item: AgentGroupCatalogItem;
  busy: boolean;
  /** 「⋯」管理菜单（编辑/卸载）仅在我的页出现，广场卡片保持只读入口 */
  scope?: 'catalog' | 'mine';
  onOpen: (id: string) => void;
  onUse: (id: string) => void;
  onInstall: (id: string, displayName: string) => void;
  onEdit?: (id: string) => void;
  onUninstall?: (id: string) => void;
};

export function GroupCard({ item, busy, scope = 'catalog', onOpen, onUse, onInstall, onEdit, onUninstall }: GroupCardProps) {
  const { t } = useTranslation();
  const [menuOpen, setMenuOpen] = useState(false);
  const canUse = item.installed && item.capabilities.canUse;
  const canInstall = !item.installed && item.capabilities.canInstall;
  // 编辑只开放给本地创建的团（与后端 NOT_EDITABLE 门控一致）；卸载沿用安装态 + 能力位
  const canEdit = scope === 'mine' && item.source === 'local' && Boolean(onEdit);
  const canUninstall = scope === 'mine' && item.installed && item.capabilities.canUninstall && Boolean(onUninstall);
  const description = item.description || t('agentManagement.unknownDescription');
  const label = item.tags.length > 0 ? item.tags.map((tag) => tag.label) : undefined;
  const avatar = { name: item.displayName, iconUrl: item.avatarUrl, testId: 'agent-management-group-card-avatar' };
  const defaultButton: PageCardDefaultButton | undefined = canUse
    ? {
        text: t('agentManagement.group.actions.use'),
        testId: 'agent-group-card-action',
        variant: 'use',
        disabled: busy,
        className: 'agent-management-card-action--use',
        onClick: () => onUse(item.id),
      }
    : canInstall
      ? {
          text: busy ? t('agentManagement.group.actions.installing') : t('agentManagement.group.actions.install'),
          testId: 'agent-group-card-action',
          variant: 'install',
          disabled: busy,
          busy,
          onClick: () => onInstall(item.id, item.displayName),
        }
      : undefined;
  const menu = canEdit || canUninstall ? (
    <DropdownMenu open={menuOpen} onOpenChange={setMenuOpen}>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          className="page-card-action"
          data-testid="agent-group-card-more"
          title={t('agentManagement.group.card.actions', { name: item.displayName })}
          aria-label={t('agentManagement.group.card.actions', { name: item.displayName })}
        >
          <Ellipsis size={16} aria-hidden="true" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent side="bottom" align="end" data-testid="agent-group-card-menu">
        {canEdit ? (
          <DropdownMenuItem
            icon={<Pencil size={16} aria-hidden="true" />}
            testId="agent-group-card-edit"
            disabled={busy}
            onSelect={() => onEdit?.(item.id)}
          >
            {t('agentManagement.actions.edit')}
          </DropdownMenuItem>
        ) : null}
        {canUninstall ? (
          <DropdownMenuItem
            icon={<Trash2 size={16} aria-hidden="true" />}
            testId="agent-group-card-uninstall"
            danger
            disabled={busy}
            onSelect={() => onUninstall?.(item.id)}
          >
            {t('agentManagement.group.actions.uninstall')}
          </DropdownMenuItem>
        ) : null}
      </DropdownMenuContent>
    </DropdownMenu>
  ) : null;

  return (
    <PageCard
      className="agent-management-page-card agent-group-card"
      testId={`agent-group-card-${item.id}`}
      headerTestId="agent-group-card-open"
      variant={item.id}
      onClick={() => onOpen(item.id)}
      interactive
      ariaLabel={t('agentManagement.group.card.open', { name: item.displayName })}
      avatar={avatar}
      title={item.displayName}
      label={label}
      description={description}
      actionSlot={menu}
      defaultButton={defaultButton}
    />
  );
}
