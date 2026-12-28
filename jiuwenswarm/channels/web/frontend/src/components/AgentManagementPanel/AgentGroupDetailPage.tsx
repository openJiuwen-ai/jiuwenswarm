import { useTranslation } from 'react-i18next';
import { isEnterprise } from '../../edition';
import { openAssetPublish } from '../../features/assetPublishEvents';
import { canShowAssetPublish } from '../../features/assetPublishState';
import type {
  AgentFileContent,
  AgentGroupCatalogItem,
  AgentGroupDetail,
  DefinitionFileEntry,
  RequestStatus,
} from '../../features/agentManagement';
import { AssetExportButton } from '../AssetTransfer/AssetExportButton';
import { DefinitionFilePreview } from './DefinitionFilePreview';
import BackIcon from '../../assets/work-mode/arrow-left.svg?react';
import EditIcon from '../../assets/work-mode/edit.svg?react';
import PromptSendIcon from '../../assets/agent-management/prompt-send.svg?react';
import UninstallIcon from '../../assets/agent-management/uninstall.svg?react';
import { DetailPromptChip, DetailSection, EntityAvatar, EntityHeader, MarkdownPane, PageToolbar, Tabs } from '../ui';

type AgentGroupDetailPageProps = {
  detail: AgentGroupDetail | null;
  loadingSummary: AgentGroupCatalogItem | null;
  detailStatus: RequestStatus;
  detailError: string | null;
  detailTab: 'content' | 'files';
  files: DefinitionFileEntry[];
  filesStatus: RequestStatus;
  filesError: string | null;
  selectedFilePath: string | null;
  fileContent: AgentFileContent | null;
  fileStatus: RequestStatus;
  fileError: string | null;
  actionNotice: string | null;
  actionNoticeError?: boolean;
  busy: boolean;
  onBack: () => void;
  onRetry: () => void;
  onTabChange: (tab: 'content' | 'files') => void;
  onRetryFiles: () => void;
  onSelectFile: (path: string) => void;
  onUse: (id: string) => void;
  onUsePrompt?: (id: string, prompt: string) => void;
  onInstall: (id: string, displayName: string) => void;
  onUninstall: (id: string) => void;
  onEdit?: (id: string) => void;
};

export function AgentGroupDetailPage({
  detail,
  loadingSummary,
  detailStatus,
  detailError,
  detailTab,
  files,
  filesStatus,
  filesError,
  selectedFilePath,
  fileContent,
  fileStatus,
  fileError,
  actionNotice,
  actionNoticeError,
  busy,
  onBack,
  onRetry,
  onTabChange,
  onRetryFiles,
  onSelectFile,
  onUse,
  onUsePrompt,
  onInstall,
  onUninstall,
  onEdit,
}: AgentGroupDetailPageProps) {
  const { t } = useTranslation();
  if (detailStatus === 'loading')
    return (
      <div className="agent-management-detail agent-group-detail" data-testid="agent-group-detail" aria-busy="true">
        <button type="button" className="detail-back" data-testid="agent-group-detail-back" onClick={onBack}>
          <BackIcon aria-hidden="true" />
          {t('agentManagement.actions.back')}
        </button>
        <div className="detail-body flex-1 min-h-0 overflow-y-auto">
          {loadingSummary ? (
            <>
              <EntityHeader
                testId="agent-management-detail-header"
                avatar={{ name: loadingSummary.displayName, iconUrl: loadingSummary.avatarUrl, testId: 'agent-management-detail-avatar' }}
                title={loadingSummary.displayName}
                titleTestId="agent-management-detail-name"
                tags={[
                  ...(loadingSummary.category?.trim()
                    ? [t(`agentManagement.categories.${loadingSummary.category}`, { defaultValue: loadingSummary.category })]
                    : []),
                  t('agentManagement.detail.sourcePrefix', {
                    source: t(`agentManagement.source.${loadingSummary.source}`),
                  }),
                  ...(loadingSummary.installed ? [t('agentManagement.states.installed')] : []),
                ]}
              />
            </>
          ) : null}
          <div
            className="agent-management-detail--state"
            data-testid="agent-group-detail-state"
            data-variant="loading"
            role="status"
          >
            <p>{t('common.loading')}</p>
          </div>
        </div>
      </div>
    );
  if (detailStatus === 'error' || !detail)
    return (
      <div
        className="agent-management-detail agent-management-detail--state agent-management-state--error"
        role="alert"
        data-testid="agent-group-detail"
      >
        <button type="button" className="detail-back" data-testid="agent-group-detail-back" onClick={onBack}>
          <BackIcon aria-hidden="true" />
          {t('agentManagement.actions.back')}
        </button>
        <p>{detailError || t('agentManagement.group.states.detailError')}</p>
        <button
          type="button"
          className="agent-management-button agent-management-button--secondary"
          data-testid="agent-group-detail-retry"
          onClick={onRetry}
        >
          {t('common.retry')}
        </button>
      </div>
    );

  const canUse = detail.installed && detail.capabilities.canUse;
  const canDelete = detail.source === 'local' && !detail.installed;
  const canPreviewFiles =
    detail.capabilities.canPreviewFiles && (detail.source === 'local' || detail.source === 'hub' || detail.installed);
  const category = detail.category?.trim() || '';
  const categoryLabel = category ? t(`agentManagement.categories.${category}`, { defaultValue: category }) : null;
  const detailTags = detail.tags;
  return (
    <div className="agent-management-detail agent-group-detail" data-testid="agent-group-detail">
      <button type="button" className="detail-back" data-testid="agent-group-detail-back" onClick={onBack}>
        <BackIcon aria-hidden="true" />
        {t('agentManagement.actions.back')}
      </button>
      <div className="detail-body flex-1 min-h-0 overflow-y-auto">
        <EntityHeader
          testId="agent-management-detail-header"
          /* 头像走 EntityHeader 的结构化 EntityImageAvatar（共享 EntityAvatar 组件），与
             agent 模板详情页（agent-management-detail-avatar）同款，不再用自定义 GroupAvatar
             ReactNode：字母兜底取色与技能面板 / Agent 管理 / 连接器市场保持一致。 */
          avatar={{ name: detail.displayName, iconUrl: detail.avatarUrl, testId: 'agent-management-detail-avatar' }}
          title={detail.displayName}
          titleTestId="agent-management-detail-name"
          tags={[
            ...(categoryLabel ? [categoryLabel] : []),
            t('agentManagement.detail.sourcePrefix', {
              source: t(`agentManagement.source.${detail.source}`),
            }),
            ...(detail.installed ? [t('agentManagement.states.installed')] : []),
          ]}
          actions={
            /* 收敛到共享类 .detail-actions/.detail-action（index.css，与 plugin/MCP/agent 模板
               详情页同款）。原 .agent-management-detail__actions 一套私有类已删除。 */
            <div className="detail-actions">
              {canShowAssetPublish(detail.installed, detail.capabilities.canPublish) && !isEnterprise() ? (
                <button
                  type="button"
                  className="detail-action"
                  data-testid="agent-management-agent-group-publish"
                  onClick={() =>
                    openAssetPublish({
                      kind: 'agent_group',
                      local_id: detail.id,
                      avatar_url: detail.avatarUrl || undefined,
                    })
                  }
                >
                  <PromptSendIcon aria-hidden="true" />
                  {t('skills.actions.publish')}
                </button>
              ) : null}
              {/* 导出定位覆盖本地/内置/货架包；仅 Hub 未安装资产无本地物料，
                  不显示导出。 */}
              {!(detail.source === 'hub' && !detail.installed) ? (
                <AssetExportButton
                  kind="agent_group"
                  localId={detail.id}
                  disabled={busy}
                  testId="agent-management-agent-group-export"
                />
              ) : null}
              {detail.installed && detail.capabilities.canUninstall ? (
                <button
                  type="button"
                  className="detail-action"
                  data-testid="agent-group-detail-action"
                  data-variant="uninstall"
                  disabled={busy}
                  aria-busy={busy}
                  onClick={() => onUninstall(detail.id)}
                >
                  <UninstallIcon aria-hidden="true" />
                  {busy
                    ? t('agentManagement.group.actions.uninstalling')
                    : t('agentManagement.group.actions.uninstall')}
                </button>
              ) : null}
              {/* 本地创建即可编辑，不要求已安装：编辑改的是包内容，与安装状态无关 */}
              {detail.source === 'local' && onEdit ? (
                <button
                  type="button"
                  className="detail-action"
                  data-testid="agent-group-detail-action"
                  data-variant="edit"
                  disabled={busy}
                  aria-busy={busy}
                  onClick={() => onEdit(detail.id)}
                >
                  <EditIcon aria-hidden="true" />
                  {t('agentManagement.actions.edit')}
                </button>
              ) : null}
              {detail.installed ? (
                <button
                  type="button"
                  className="detail-action detail-action--use"
                  data-testid="agent-group-detail-action"
                  data-variant="use"
                  disabled={!canUse || busy}
                  aria-disabled={!canUse}
                  onClick={() => onUse(detail.id)}
                >
                  {t('agentManagement.group.actions.use')}
                </button>
              ) : (
                <>
                  {canDelete ? (
                    <button
                      type="button"
                      className="detail-action"
                      data-testid="agent-group-detail-action"
                      data-variant="delete"
                      disabled={busy}
                      aria-busy={busy}
                      onClick={() => onUninstall(detail.id)}
                    >
                      <UninstallIcon aria-hidden="true" />
                      {busy ? t('agentManagement.actions.deleting') : t('agentManagement.actions.delete')}
                    </button>
                  ) : null}
                  {detail.capabilities.canInstall ? (
                    <button
                      type="button"
                      className="detail-action detail-action--install"
                      data-testid="agent-group-detail-action"
                      data-variant="install"
                      disabled={busy}
                      aria-busy={busy}
                      onClick={() => onInstall(detail.id, detail.displayName)}
                    >
                      {busy
                        ? t('agentManagement.group.actions.installing')
                        : t('agentManagement.group.actions.install')}
                    </button>
                  ) : null}
                </>
              )}
            </div>
          }
        />
        {actionNotice ? (
          <div
            className={`agent-management-inline-notice${actionNoticeError ? ' agent-management-inline-notice--error' : ''}`}
            role="status"
          >
            {actionNotice}
          </div>
        ) : null}
        <DetailSection testId="agent-management-detail-ability" title={t('agentManagement.detail.ability')}>
          <p>{detail.description || t('agentManagement.unknownDescription')}</p>
        </DetailSection>
        <DetailSection
          className="agent-group-detail__members-section"
          title={t('agentManagement.group.detail.membersTitle')}
        >
          <div className="agent-group-detail__members" data-testid="agent-group-detail-members">
            {detail.members.map((member) => (
              <article
                className="agent-group-member-card"
                data-testid="agent-group-detail-member"
                data-variant={member.id}
                key={member.id}
              >
                <div className="agent-group-member-card__avatar-wrap">
                  <span className="agent-group-member-avatar" aria-hidden="true">
                    <EntityAvatar name={member.displayName} iconUrl={member.avatarUrl || null} />
                  </span>
                </div>
                <div className="agent-group-member-card__identity">
                  <strong title={member.displayName}>{member.displayName}</strong>
                  {member.role === 'leader' ? (
                    <span
                      className="agent-group-member-card__badge"
                      data-testid="agent-management-group-member-leader-badge"
                    >
                      {t('agentManagement.group.detail.leader')}
                    </span>
                  ) : null}
                </div>
              </article>
            ))}
          </div>
        </DetailSection>
        {detailTags.length > 0 || detail.skills.length > 0 ? (
          <>
            {detailTags.length > 0 ? (
              <DetailSection key="tags" testId="agent-group-detail-tags" title={t('agentManagement.detail.tags')}>
                <div className="detail-chip-row">
                  {detailTags.map((tag) => (
                    <span key={tag.id} className="detail-chip">
                      {tag.label}
                    </span>
                  ))}
                </div>
              </DetailSection>
            ) : null}
            {detail.skills.length > 0 ? (
              <DetailSection key="skills" title={t('agentManagement.detail.skills')}>
                <div className="detail-chip-row">
                  {detail.skills.map((skill) => (
                    <span key={skill.id} className="detail-chip">
                      {skill.name}
                    </span>
                  ))}
                </div>
              </DetailSection>
            ) : null}
          </>
        ) : null}
        {detail.quickInputs.length > 0 ? (
          <DetailSection title={t('agentManagement.detail.quickInputs')}>
            <div className="detail-prompt-list">
              {detail.quickInputs.map((prompt, index) => (
                <DetailPromptChip
                  key={`${index}-${prompt}`}
                  text={prompt}
                  disabled={!canUse || busy || !onUsePrompt}
                  onClick={() => onUsePrompt?.(detail.id, prompt)}
                  testId="agent-group-detail-prompt-send"
                  variant={prompt}
                />
              ))}
            </div>
          </DetailSection>
        ) : null}
        <div data-testid="agent-group-detail-tabs-section" className="flex flex-col min-h-0">
          <PageToolbar style={{ marginTop: 0, flexShrink: 0 }}>
            <Tabs
              role="tablist"
              ariaLabel={t('agentManagement.group.detail.tabsLabel')}
              wrapperTestId="agent-group-detail-tabs"
              itemTestId="agent-group-detail-tab"
              className="page-tabs"
              value={detailTab}
              onChange={onTabChange}
              items={[
                {
                  value: 'content',
                  label: t('agentManagement.group.detail.contentTab'),
                  testId: 'agent-group-detail-content-tab',
                },
                {
                  value: 'files',
                  label: t('agentManagement.group.detail.filesTab'),
                  testId: 'agent-group-detail-files-tab',
                },
              ]}
            />
          </PageToolbar>
          {detailTab === 'content' ? (
            <MarkdownPane
              testId="agent-group-detail-content"
              content={detail.details || null}
              emptyText={t('agentManagement.group.detail.noDetails')}
            />
          ) : canPreviewFiles ? (
            <DefinitionFilePreview
              files={files}
              filesStatus={filesStatus}
              filesError={filesError}
              selectedFilePath={selectedFilePath}
              fileContent={fileContent}
              fileStatus={fileStatus}
              fileError={fileError}
              onRetryFiles={onRetryFiles}
              onSelectFile={onSelectFile}
            />
          ) : (
            <div className="agent-management-file-preview agent-management-file-preview--unavailable">
              <div className="agent-management-file-state">{t('agentManagement.group.detail.filesUnavailable')}</div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
