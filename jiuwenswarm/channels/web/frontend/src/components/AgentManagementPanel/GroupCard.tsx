import { useTranslation } from 'react-i18next';
import type { AgentGroupCatalogItem } from '../../features/agentManagement';
import { PageCard, type PageCardDefaultButton } from '../ui';
import { CardMoreMenu } from './CardMoreMenu';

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
  // 卡片悬停浮现 ⋯；菜单为受控 open 态：点击/触屏可开、外点与 Esc 收起（CardMoreMenu）
  const menu = canEdit || canUninstall ? (
    <CardMoreMenu
      label={t('agentManagement.group.card.actions', { name: item.displayName })}
      triggerTestId="agent-group-card-more"
      menuTestId="agent-group-card-menu"
    >
      {canEdit ? (
        <button
          type="button"
          role="menuitem"
          disabled={busy}
          onClick={
            busy
              ? undefined
              : (e) => {
                  e.stopPropagation();
                  onEdit?.(item.id);
                }
          }
          className="flex items-center w-full px-3 py-2 text-xs text-left text-text hover:bg-secondary disabled:opacity-40 disabled:cursor-not-allowed"
          data-testid="agent-group-card-edit"
        >
          {t('agentManagement.actions.edit')}
        </button>
      ) : null}
      {canUninstall ? (
        <button
          type="button"
          role="menuitem"
          disabled={busy}
          onClick={
            busy
              ? undefined
              : (e) => {
                  e.stopPropagation();
                  onUninstall?.(item.id);
                }
          }
          className="flex items-center w-full px-3 py-2 text-xs text-left text-text hover:bg-secondary disabled:opacity-40 disabled:cursor-not-allowed"
          data-testid="agent-group-card-uninstall"
        >
          {t('agentManagement.group.actions.uninstall')}
        </button>
      ) : null}
    </CardMoreMenu>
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
