import { MessageDeliveryInfo } from '../teamArea/MessageDeliveryInfo';
import { gatewayFetch } from '../../services/gatewayFetch';
import { GatewayImage, GatewayVideo, needsGatewayResource, downloadGatewayResource } from '../../features/webui/client/GatewayResources';
/**
 * MessageItem 组件
 *
 * 单条消息显示，支持 TTS 朗读
 */

import { useOrganizationConversationKey } from '../../features/teamOrganization/conversation';
import { useConversationLeaderIdentity } from '../../features/teamOrganization/leaderIdentity';
import { useState, useCallback, useContext, useEffect, useRef, useMemo, memo } from 'react';
import type { ReactNode } from 'react';
import {
  Check,
  ChevronRight,
  CircleMinus,
  Copy,
  GitFork,
  Info,
  LoaderCircle,
  Package,
  Server,
  Square,
  Target,
  Volume2,
  Wrench,
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import {
  contextCompressionElapsedText,
  contextCompressionInterruptedText,
  contextCompressionStageText,
  contextCompressionTerminalText,
  formatCompressionResultMetric,
  formatCompressionTokenCount,
} from '../../utils/contextCompression';
import {
  useContextCompressionElapsed,
  useMonotonicCompressionPercent,
} from '../../hooks/useCompressionElapsed';
import { ContextCompressionProgressBar } from './ContextCompressionProgressBar';
import {
  Message,
  FileDownloadItem,
  ContextCompressionRuntime,
  ContextCompressionSummary,
  WebError,
} from '../../types';
import { StreamingContent } from './StreamingContent';
import { CollapsibleMessage } from './CollapsibleMessage';
import { FileDownloadMediaPreviewContext } from './FileDownloadMediaPreviewContext';
import { useAdaptiveTooltip } from '../../hooks/useAdaptiveTooltip';
import { ToolCallDisplay } from './ToolCallDisplay';
import { MediaRenderer, stripUploadDocumentBlocks } from './MediaRenderer';
import { stripSwarmflowAdvisory } from '../../utils/swarmflowAdvisory';
import { A2UIMessageContent } from '../../features/a2ui/A2UIMessageContent';
import { QaSummaryCard } from '../InteractionSlot/QaSummaryCard';
import { isQaSummaryContent } from '../InteractionSlot/qaSummary';
import { GoalCompletedCard } from '../GoalBar/GoalCompletedCard';
import { isGoalCompletedContent } from '../GoalBar/goalCompletedMessage';
import { a2uiContentToText } from '../../features/a2ui/a2uiContent';
import { formatTimestamp, onTtsStop, sanitizeTtsText } from '../../utils';
import { useSpeechSynthesis } from '../../hooks';
import clsx from 'clsx';
import { MarkdownRenderer } from '../../components/MarkdownRenderer';
import { isTeamP2PMessageToUser, parseTeamEventMessage } from './teamEventUtils';
import { memberNameFromMessageId } from '../../features/teamLeaderMessages';
import { MENTION_ESCAPE } from '../teamArea/memberConversation';
import { TeamLeaderAvatar, TeamMemberAvatar, TimelineAvatar } from '../TeamMemberAvatar';
import { isTeamLeaderMember } from '../../utils/teamMemberAvatar';
import { AgentAvatar } from '../AgentAvatar';
import { fileArtifactId } from '../ArtifactsPanel';
import { openArtifactPanel } from '../../features/teamPanelState';
import { openSingleAgentPanel } from '../../features/singleAgentPanelState';
import { WebUIHost, type WebUIHostProps } from '../../features/webui';
import { openFileInDesktopBrowser } from '../../features/desktopBrowserFile';
import { executeDesktopSave, type DesktopSaveApiResult } from '../../utils/desktopSave';
import { FileIcon } from '../FileIcon';
import { isEnterprise } from '../../edition';
import { fileDownloadHead, prepareFileDownload } from '../../services/fileDownload';
import { isManagerLoginRedirectPending } from '../../auth/manager/authSession';
import { useAgentCatalogStore } from '../../stores/agentCatalogStore';
import skillPackageIcon from '../../assets/skill.svg';
import { webRequest } from '../../services/webClient';
import {
  runMcpCommandWithFeedback,
  type McpCommandPayload,
  type McpToolItem,
} from './slashCommands/registry';
import {
  shouldExecuteRegisteredSlashCommand,
  supportsWebSlashCommands,
  type SlashCommandExecutionOptions,
} from './slashCommands/semantics';
import { conversationKey, parseConversationKey, useChatStore } from '../../stores/chatStore';
import { useTeamSelectorStore } from '../../stores/teamSelectorStore';
import { resolveOrganizationTeamIdentity, resolveOrganizationTeamLabel } from '../../features/teamOrganization/teamIdentity';
import {
  findReferencedAssets,
  normalizePath,
  resolveAssetDisplayNames,
  selectSessionAssets,
  useSessionAssetsStore,
} from '../../features/sessionAssets/sessionAssets';
import type { MediaItem } from '../../types/message';
import { useSessionStore } from '../../stores/sessionStore';
import type { AgentGroupIdentity } from '../../features/agentManagement';
import { extractTokenFromDownloadUrl } from '../../utils/fileDownloadDedup';
import { writeClipboard } from '../../utils/writeClipboard';
import { isSkillPackageFile } from '../../utils/skillPackageFile';
import { resolveChatFileCategory, type ChatFileCategory } from '../../utils/chatFileCategory';
import {
  resolveTeamLeaderDisplayName,
  type TeamLeaderIdentity,
} from '../../features/teamLeaderIdentity';
import { resolveTeamGroupDisplayName } from '../../features/teamGroupIdentity';

const CHAT_FILE_CATEGORY_LABEL_KEY: Record<ChatFileCategory, string> = {
  skill: 'chatUi.fileTypeSkill',
  pdf: 'chatUi.fileTypePdf',
  spreadsheet: 'chatUi.fileTypeSpreadsheet',
  presentation: 'chatUi.fileTypePresentation',
  image: 'chatUi.fileTypeImage',
  document: 'chatUi.fileTypeDocument',
  file: 'chatUi.fileTypeFile',
};

function openArtifactPanelForActiveMode(selectedArtifactId: string): void {
  const sessionId = useChatStore.getState().activeSessionId;
  const mode = useSessionStore.getState().runtimes[sessionId ?? '']?.mode ?? 'agent';
  if (mode === 'team' || mode === 'auto_harness') {
    openArtifactPanel(selectedArtifactId);
    return;
  }
  openSingleAgentPanel('artifacts', selectedArtifactId);
}

export const MarkdownMessageBody = memo(function MarkdownMessageBody({
  content,
  className,
  testId,
}: {
  content: string;
  className?: string;
  testId?: string;
}) {
  return (
    <MarkdownRenderer
      content={content}
      className={clsx('chat-text chat-markdown', className)}
      testId={testId}
    />
  );
});

function CompactCommandDivider({ output }: { output: string }) {
  return (
    <div
      className="chat-compact-divider animate-fade-in"
      data-testid="chat-panel-compact-divider"
    >
      <span className="chat-compact-divider__line" aria-hidden="true" />
      <span className="chat-compact-divider__label">{output}</span>
      <span className="chat-compact-divider__line" aria-hidden="true" />
    </div>
  );
}

/** 工具名 + 说明列表；说明缺失时隐藏该行。 */
function McpToolsList({ tools }: { tools: McpToolItem[] }) {
  return (
    <div className="chat-mcp-list" data-testid="chat-panel-mcp-tools-list">
      {tools.map((tool) => {
        const desc = tool.description?.trim();
        return (
          <div
            key={tool.name}
            className="chat-mcp-tool-row"
            data-testid="chat-panel-mcp-tool-row"
            data-variant={tool.name}
          >
            <span className="chat-mcp-tool-row__dot" aria-hidden="true">
              <Wrench size={13} strokeWidth={2} />
            </span>
            <div className="chat-mcp-tool-row__main">
              <div
                className="chat-mcp-tool-row__name"
                data-testid="chat-panel-mcp-tool-row-name"
              >
                {tool.name}
              </div>
              {desc && (
                <div
                  className="chat-mcp-tool-row__desc"
                  data-testid="chat-panel-mcp-tool-row-description"
                >
                  {desc}
                </div>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}

/** /mcp 命令请求期间的占位卡片，拿到结果后原地替换为结果卡片。 */
function McpLoadingCommandOutput({ command }: { command: string }) {
  const { t } = useTranslation();
  return (
    <div
      className="flex justify-center my-2 animate-fade-in"
      data-testid="chat-panel-mcp-command-output"
    >
      <article
        className="chat-mcp-card"
        data-testid="chat-panel-mcp-card"
        data-variant="loading"
        aria-busy="true"
      >
        <div className="chat-mcp-loading" role="status" aria-live="polite">
          <span className="chat-mcp-loading__spinner" aria-hidden="true">
            <LoaderCircle size={18} className="chat-mcp-spinner" />
          </span>
          <div className="chat-mcp-loading__text">
            <div
              className="chat-mcp-loading__title"
              data-testid="chat-panel-mcp-loading-title"
            >
              {t('chat.slash.mcpLoading')}
            </div>
            <div
              className="chat-mcp-loading__command"
              data-testid="chat-panel-mcp-loading-command"
            >
              {command}
            </div>
          </div>
        </div>
      </article>
    </div>
  );
}

/** 仅无名 `/mcp show` 的已启用服务列表支持点击查看详情；`/mcp` 与 `/mcp list` 不可点击。 */
function isMcpShowListCommand(command: string): boolean {
  const tokens = command.trim().split(/\s+/);
  return tokens.length === 2
    && tokens[0].toLowerCase() === '/mcp'
    && tokens[1].toLowerCase() === 'show';
}

/**
 * /mcp 结构化结果卡片：list 列表、show 详情字段网格、list_tools 工具列表。
 * 旧历史消息没有 mcpCommandResult 时仍走上面的纯文本分支。
 */
function McpStructuredCommandOutput({
  payload,
  command,
  sessionId,
}: {
  payload: McpCommandPayload;
  command: string;
  sessionId: string;
}) {
  const { t } = useTranslation();
  const mode = useSessionStore((s) => s.runtimes[sessionId]?.mode ?? 'agent');
  const allowOpenDetail = isMcpShowListCommand(command) && supportsWebSlashCommands(mode, isEnterprise());
  const [pendingServer, setPendingServer] = useState<string | null>(null);

  const handleOpenDetail = useCallback(async (serverName: string) => {
    if (pendingServer) return;
    if (!sessionId) return;
    const currentMode = useSessionStore.getState().runtimes[sessionId]?.mode ?? 'agent';
    // 与 InputArea 提交链路同一套门控：个人版 team / 命令目录未勾选 show 时不触发请求。
    const enterprise = isEnterprise();
    let options: SlashCommandExecutionOptions = {};
    if (enterprise) {
      let allowedArgs: string[] | null | undefined;
      try {
        const catalog = await webRequest<{ commands?: { name: string; allowed_args?: string[] }[] }>(
          'commands.list',
          { work_mode: currentMode },
          { timeoutMs: 15000 },
        );
        const meta = (catalog.commands ?? []).find((c) => c.name.toLowerCase() === 'mcp');
        allowedArgs = meta ? meta.allowed_args : null;
      } catch {
        allowedArgs = undefined;
      }
      options = { enterprise: true, allowedArgs };
    }
    if (!shouldExecuteRegisteredSlashCommand('mcp', `show ${serverName}`, currentMode, options)) return;
    setPendingServer(serverName);
    try {
      await runMcpCommandWithFeedback(
        {
          addMessage: useChatStore.getState().addMessage,
          updateMessage: useChatStore.getState().updateMessage,
        },
        sessionId,
        currentMode,
        `/mcp show ${serverName}`,
        { action: 'show', name: serverName },
      );
    } finally {
      setPendingServer(null);
    }
  }, [pendingServer, sessionId]);

  const formatTransport = (transport?: string): string => {
    const normalized = (transport ?? '').trim().toLowerCase();
    if (normalized === 'sse') return t('chat.slash.mcpTransportSse');
    if (normalized === 'stdio') return t('chat.slash.mcpTransportStdio');
    if (normalized === 'http' || normalized === 'streamable_http' || normalized === 'streamable-http') {
      return t('chat.slash.mcpTransportHttp');
    }
    return transport?.trim() || '—';
  };

  const renderHeader = (
    icon: ReactNode,
    title: string,
    count: number | null,
    summary?: ReactNode,
  ) => (
    <header className="chat-mcp-card__header" data-testid="chat-panel-mcp-card-header">
      <span className="chat-mcp-card__icon" aria-hidden="true">
        {icon}
      </span>
      <div className="chat-mcp-card__heading">
        <h2 className="chat-mcp-card__title" data-testid="chat-panel-mcp-card-title">
          {title}
        </h2>
        {count !== null && (
          <span className="chat-mcp-card__count" data-testid="chat-panel-mcp-card-count">
            {count}
          </span>
        )}
        <span className="chat-mcp-card__chip" data-testid="chat-panel-mcp-card-command">
          {command}
        </span>
      </div>
      {summary ? <div className="chat-mcp-card__summary">{summary}</div> : null}
    </header>
  );

  const renderEmpty = (title: string, subtitle?: string) => (
    <div className="chat-mcp-empty" data-testid="chat-panel-mcp-empty">
      <span className="chat-mcp-empty__icon" aria-hidden="true">
        <CircleMinus size={17} strokeWidth={1.8} />
      </span>
      <div className="chat-mcp-empty__title" data-testid="chat-panel-mcp-empty-title">
        {title}
      </div>
      {subtitle && (
        <div className="chat-mcp-empty__sub" data-testid="chat-panel-mcp-empty-subtitle">
          {subtitle}
        </div>
      )}
    </div>
  );

  if (payload.type === 'detail') {
    const item = payload.item;
    const description = item.description?.trim();
    const enabled = Boolean(item.enabled);
    const toolsValue = item.tool_count_status === 'unavailable'
      ? t('chat.slash.mcpToolsUnavailable')
      : t('chat.slash.mcpToolsCountAvailable', { count: item.tool_count ?? 0 });
    const embeddedTools = Array.isArray(payload.tools) && item.tool_count_status !== 'unavailable'
      ? payload.tools
      : undefined;
    return (
      <div
        className="flex justify-center my-2 animate-fade-in"
        data-testid="chat-panel-mcp-command-output"
      >
        <article
          className="chat-mcp-card"
          data-testid="chat-panel-mcp-card"
          data-variant="detail"
        >
          {renderHeader(
            <Package size={17} strokeWidth={1.8} />,
            item.name,
            null,
            <span
              className={clsx(
                'chat-mcp-status',
                enabled ? 'chat-mcp-status--enabled' : 'chat-mcp-status--disabled',
              )}
              data-testid="chat-panel-mcp-detail-status"
              data-variant={enabled ? 'enabled' : 'disabled'}
            >
              {enabled ? t('chat.slash.mcpEnabled') : t('chat.slash.mcpDisabled')}
            </span>,
          )}
          <div className="chat-mcp-detail__body">
            <div className="chat-mcp-detail__grid">
              {description && (
                <div
                  className="chat-mcp-field chat-mcp-field--wide"
                  data-testid="chat-panel-mcp-detail-field"
                  data-variant="description"
                >
                  <div className="chat-mcp-field__label">{t('chat.slash.mcpFieldDescription')}</div>
                  <div className="chat-mcp-field__value">{description}</div>
                </div>
              )}
              <div
                className="chat-mcp-field"
                data-testid="chat-panel-mcp-detail-field"
                data-variant="transport"
              >
                <div className="chat-mcp-field__label">{t('chat.slash.mcpFieldTransport')}</div>
                <div className="chat-mcp-field__value">{formatTransport(item.transport)}</div>
              </div>
              <div
                className="chat-mcp-field"
                data-testid="chat-panel-mcp-detail-field"
                data-variant="tools"
              >
                <div className="chat-mcp-field__label">{t('chat.slash.mcpFieldTools')}</div>
                <div className="chat-mcp-field__value">{toolsValue}</div>
              </div>
              {item.url?.trim() && (
                <div
                  className="chat-mcp-field chat-mcp-field--wide"
                  data-testid="chat-panel-mcp-detail-field"
                  data-variant="url"
                >
                  <div className="chat-mcp-field__label">{t('chat.slash.mcpFieldUrl')}</div>
                  <div className="chat-mcp-field__value chat-mcp-field__value--mono">
                    {item.url.trim()}
                  </div>
                </div>
              )}
            </div>
          </div>
          {embeddedTools !== undefined && (
            <section className="chat-mcp-detail__tools" data-testid="chat-panel-mcp-detail-tools">
              <div className="chat-mcp-detail__tools-header">
                <span className="chat-mcp-detail__tools-title">
                  {t('chat.slash.mcpToolsCardTitle')}
                </span>
                <span
                  className="chat-mcp-card__count"
                  data-testid="chat-panel-mcp-detail-tools-count"
                >
                  {embeddedTools.length}
                </span>
              </div>
              {embeddedTools.length === 0
                ? renderEmpty(t('chat.slash.mcpToolsEmpty'))
                : <McpToolsList tools={embeddedTools} />}
            </section>
          )}
        </article>
      </div>
    );
  }

  const items = payload.items ?? [];
  const enabledCount = items.filter((item) => item.enabled).length;
  const disabledCount = items.length - enabledCount;
  const summary = items.length > 0 ? (
    <>
      {enabledCount > 0 && (
        <span
          className="chat-mcp-status chat-mcp-status--enabled"
          data-testid="chat-panel-mcp-summary-enabled"
        >
          {t('chat.slash.mcpEnabledCount', { count: enabledCount })}
        </span>
      )}
      {disabledCount > 0 && (
        <span
          className="chat-mcp-status chat-mcp-status--disabled"
          data-testid="chat-panel-mcp-summary-disabled"
        >
          {t('chat.slash.mcpDisabledCount', { count: disabledCount })}
        </span>
      )}
    </>
  ) : undefined;
  return (
    <div
      className="flex justify-center my-2 animate-fade-in"
      data-testid="chat-panel-mcp-command-output"
    >
      <article
        className="chat-mcp-card"
        data-testid="chat-panel-mcp-card"
        data-variant="list"
      >
        {renderHeader(
          <Server size={17} strokeWidth={1.8} />,
          t('chat.slash.mcpServicesTitle'),
          items.length,
          summary,
        )}
        {items.length === 0
          ? renderEmpty(t('chat.slash.mcpEmpty'), t('chat.slash.mcpEmptySub'))
          : (
            <div className="chat-mcp-list" data-testid="chat-panel-mcp-list">
              {items.map((item) => {
                const description = item.description?.trim();
                const transport = item.transport?.trim() ?? '';
                const meta = item.url?.trim()
                  || (transport.toLowerCase() === 'stdio' ? t('chat.slash.mcpLocalProcessMeta') : '');
                const avatar = item.name.trim().charAt(0).toUpperCase() || '?';
                const isClickable = allowOpenDetail && item.enabled;
                const isPending = pendingServer === item.name;
                const rowContent = (
                  <>
                    <span className="chat-mcp-row__avatar" aria-hidden="true">
                      {avatar}
                    </span>
                    <div className="chat-mcp-row__main">
                      <div className="chat-mcp-row__name-line">
                        <span className="chat-mcp-row__name" data-testid="chat-panel-mcp-row-name">
                          {item.name}
                        </span>
                        {transport && (
                          <span
                            className="chat-mcp-tag"
                            data-testid="chat-panel-mcp-row-transport"
                          >
                            {transport}
                          </span>
                        )}
                      </div>
                      {description && (
                        <div
                          className="chat-mcp-row__desc"
                          data-testid="chat-panel-mcp-row-description"
                        >
                          {description}
                        </div>
                      )}
                      {meta && (
                        <div className="chat-mcp-row__meta" data-testid="chat-panel-mcp-row-meta">
                          {meta}
                        </div>
                      )}
                    </div>
                    <div className="chat-mcp-row__side">
                      <span
                        className={clsx(
                          'chat-mcp-status',
                          item.enabled ? 'chat-mcp-status--enabled' : 'chat-mcp-status--disabled',
                        )}
                        data-testid="chat-panel-mcp-row-status"
                        data-variant={item.enabled ? 'enabled' : 'disabled'}
                      >
                        {item.enabled ? t('chat.slash.mcpEnabled') : t('chat.slash.mcpDisabled')}
                      </span>
                      {isClickable && (
                        <span className="chat-mcp-row__chevron" aria-hidden="true">
                          {isPending ? (
                            <LoaderCircle size={15} className="chat-mcp-spinner" />
                          ) : (
                            <ChevronRight size={15} />
                          )}
                        </span>
                      )}
                    </div>
                  </>
                );
                if (!isClickable) {
                  return (
                    <div
                      key={item.name}
                      className={clsx('chat-mcp-row', !item.enabled && 'chat-mcp-row--disabled')}
                      data-testid="chat-panel-mcp-row"
                      data-variant={item.name}
                    >
                      {rowContent}
                    </div>
                  );
                }
                return (
                  <button
                    key={item.name}
                    type="button"
                    className="chat-mcp-row chat-mcp-row--clickable"
                    data-testid="chat-panel-mcp-row"
                    data-variant={item.name}
                    title={t('chat.slash.mcpViewDetail')}
                    disabled={pendingServer !== null}
                    aria-busy={isPending}
                    onClick={() => void handleOpenDetail(item.name)}
                  >
                    {rowContent}
                  </button>
                );
              })}
            </div>
          )}
      </article>
    </div>
  );
}

export function TeamMemberMessageFrame({
  member: actor,
  showAvatar = true,
  children,
  contentClassName,
  teamLeaderIdentity,
  teamGroupIdentity,
  sourceTeamId,
}: {
  member?: string;
  showAvatar?: boolean;
  children: ReactNode;
  contentClassName?: string;
  teamLeaderIdentity?: TeamLeaderIdentity | null;
  teamGroupIdentity?: AgentGroupIdentity | null;
  sourceTeamId?: string;
}) {
  const { i18n } = useTranslation();
  const timeline = useContext(TimelineAvatar);
  const sessionId = useChatStore((s) => (timeline ? null : s.activeSessionId));
  const member = actor ?? 'team_leader';
  const selectedConversation = useOrganizationConversationKey(sessionId);
  const owner = timeline?.conversationId ?? selectedConversation;
  const activeSessionId =
    sourceTeamId && owner ? conversationKey(parseConversationKey(owner).sessionId, sourceTeamId) : owner;
  const teamMembers = useSessionStore((s) => s.runtimes[activeSessionId ?? '']?.teamMembers);
  // 头像旁的成员名：leader 使用显式 session identity，否则固定 Jiuwen；其他成员
  // 使用名册 display name，查不到退回 member_id。
  // 订阅名册而非 getState 直读，成员迟到时名字能跟着刷新（同 TeamMemberAvatar 的考量）。
  const memberName = useMemo(() => {
    const id = member?.trim() ?? '';
    if (!id) return '';
    if (isTeamLeaderMember(id)) {
      return resolveTeamGroupDisplayName(teamGroupIdentity, i18n.language)
        || resolveTeamLeaderDisplayName(teamLeaderIdentity, i18n.language)
        || 'Jiuwen';
    }
    const known = teamMembers?.find((item) => item.member_id === id);
    return known?.name?.trim() || id;
  }, [i18n.language, member, teamGroupIdentity, teamLeaderIdentity, teamMembers]);

  const actorIdentity = isTeamLeaderMember(member)
    ? teamGroupIdentity
      ? {
          agentTemplateId: teamGroupIdentity.id,
          displayName: resolveTeamGroupDisplayName(teamGroupIdentity, i18n.language),
          ...(teamGroupIdentity.avatarUrl ? { avatar: teamGroupIdentity.avatarUrl } : {}),
        }
      : teamLeaderIdentity ?? undefined
    : undefined;

  return (
    <div className="team-member-message animate-fade-in" data-testid="chat-panel-team-member-message">
      {/* 与单 agent 的 assistant-row 一致：无头像时整列不渲染，正文直接对齐最左边。 */}
      {showAvatar ? (
        <div className="team-member-message__header" data-testid="chat-panel-team-member-message-header">
          {actor === undefined ? (
            <TeamLeaderAvatar
              conversationId={activeSessionId}
              originalFace={actorIdentity && <AgentAvatar identityOverride={actorIdentity} alt="" />}
            />
          ) : (
            <TeamMemberAvatar
              member={member}
              conversationId={activeSessionId}
              originalFace={actorIdentity && <AgentAvatar identityOverride={actorIdentity} alt="" />}
            />
          )}
          {memberName ? <span className="chat-avatar-name">{memberName}</span> : null}
        </div>
      ) : null}
      <div className={clsx('team-member-message__body', contentClassName)} data-testid="chat-panel-team-member-message-body">
        {children}
      </div>
    </div>
  );
}

const CONTENT_AFTER_DISPLAY_ONLY: NonNullable<WebUIHostProps['mountOptions']> = {
  notifyReady: false,
};

/**
 * Renders `conversation.session.content.after` for one turn row.
 *
 * When mounted while an external `mountOnly` owner already holds the turn
 * (`ownedExternally=true`), this host remains display-only (`mountLocal=false`,
 * `notifyReady: false`) for its mount lifetime so active turns do not emit
 * duplicate backend `ui.ready` events and visible completed turns do not re-run
 * page `ui.ready` when a newer turn takes over the external owner.
 */
export function ContentAfterSlotHost({
  sessionId,
  requestId,
  ownedExternally = false,
}: {
  sessionId: string;
  requestId: string;
  ownedExternally?: boolean;
}) {
  const [delegatedToOwner] = useState(ownedExternally);
  return (
    <WebUIHost
      slotId="conversation.session.content.after"
      sessionId={sessionId}
      instanceKey={requestId}
      mountLocal={!delegatedToOwner}
      mountOptions={delegatedToOwner ? CONTENT_AFTER_DISPLAY_ONLY : undefined}
      className="mt-2 mb-3"
    />
  );
}

function TeamLeaderPlainTextMessage({
  member,
  content,
  renderTextActions,
  messageId,
  timestamp,
  isStreaming = false,
  hideMeta = false,
  showAvatar = true,
  fileItems,
  disableA2UIInteraction = false,
  teamLeaderIdentity,
  teamGroupIdentity,
  sourceTeamId,
  recipient,
  contentAfterSlot,
}: {
  member?: string;
  content: string;
  renderTextActions: (text: string) => ReactNode;
  messageId: string;
  timestamp: string;
  isStreaming?: boolean;
  hideMeta?: boolean;
  showAvatar?: boolean;
  fileItems?: FileDownloadItem[];
  disableA2UIInteraction?: boolean;
  teamLeaderIdentity?: TeamLeaderIdentity | null;
  teamGroupIdentity?: AgentGroupIdentity | null;
  sourceTeamId?: string;
  recipient?: string;
  contentAfterSlot?: ReactNode;
}) {
  const { t } = useTranslation();
  return (
    <TeamMemberMessageFrame
      member={member}
      showAvatar={showAvatar}
      teamLeaderIdentity={teamLeaderIdentity}
      teamGroupIdentity={teamGroupIdentity}
      sourceTeamId={sourceTeamId}
    >
      {recipient && (
        <div className="mb-1 text-xs text-text-muted"
          data-testid="chat-panel-human-delivery-recipient" data-variant={recipient}>
          {t('team.process.sentTo', { member: recipient })}
        </div>
      )}
      {fileItems && fileItems.length > 0 && (
        <FileDownloadList
          files={fileItems}
          className="chat-message-file-list"
          onPreview={(index) => {
            if (openFileInDesktopBrowser(fileItems[index])) return;
            openArtifactPanelForActiveMode(fileArtifactId(fileItems[index]));
          }}
        />
      )}
      <div className="team-member-message__plain" data-testid="chat-panel-team-leader-message-plain">
        <A2UIMessageContent
          content={content}
          messageId={messageId}
          isStreaming={isStreaming}
          disableInteraction={disableA2UIInteraction}
        />
      </div>
      {contentAfterSlot}
      {!isStreaming && !hideMeta && (
        <div
          data-testid="chat-panel-message-meta"
          className="flex items-center gap-1 text-sm mt-2 text-text-meta justify-start"
        >
          <span data-testid="chat-panel-message-timestamp">{formatTimestamp(timestamp)}</span>
          {renderTextActions(content)}
        </div>
      )}
    </TeamMemberMessageFrame>
  );
}

export function ContextCompressionLines({
  runtime,
  summary,
  showSummary = true,
}: {
  runtime?: ContextCompressionRuntime;
  summary?: ContextCompressionSummary;
  showSummary?: boolean;
}) {
  const { t } = useTranslation();
  const runningElapsedSeconds = useContextCompressionElapsed(runtime);
  const progressPercent = useMonotonicCompressionPercent({
    runKey: runtime?.operationId || runtime?.startedAt,
    status: runtime?.status,
    progress: runtime?.progress,
    processor: runtime?.processor,
    elapsedSeconds: runningElapsedSeconds,
    beforeTokens: runtime?.beforeTokens ?? runtime?.progress?.targetTokens,
  });
  const showRuntime = Boolean(runtime?.summary);
  const finalSummary = !runtime && showSummary && summary && summary.count > 0 ? summary : null;
  if (!showRuntime && !finalSummary) return null;

  const isRunning = runtime?.status === 'running';
  const isCompleted = runtime?.status === 'completed';
  const isFailed = runtime?.status === 'failed';
  // 用户暂停/取消的压缩：SDK 发 cancelled/paused（reason=user_cancel/user_pause），
  // 按中断呈现中性文案，不进 failed 红色态。
  const interruptedText = contextCompressionInterruptedText(t, runtime?.status);
  const terminalText = contextCompressionTerminalText(t, runtime?.status, runtime?.reason);
  const summaryItems = (finalSummary?.summaries ?? []).filter(Boolean);
  const detailText = summaryItems
    .map((item, index) => `${index + 1}. ${item}`)
    .join('\n');

  const runtimeLabel = isRunning
    ? contextCompressionStageText(t, {
        stage: runtime?.progress?.stage,
        processor: runtime?.processor,
        fallback: runtime?.summary ?? '',
      })
    : terminalText ?? runtime?.summary ?? '';
  const targetTokens = runtime?.beforeTokens ?? runtime?.progress?.targetTokens;
  const runtimeMeta = isRunning
    ? (targetTokens ? `~${formatCompressionTokenCount(targetTokens)} tokens` : null)
    : isCompleted
      ? formatCompressionResultMetric(runtime?.beforeTokens, runtime?.afterTokens, runtime?.savedPercent)
      : null;

  return (
    <div className="context-compression-lines" data-testid="chat-panel-context-compression-lines">
      {showRuntime && runtime && (
        <div
          className="mt-2"
          data-testid="chat-panel-context-compression-runtime"
          data-variant={isRunning ? 'running' : isFailed ? 'failed' : interruptedText ? 'cancelled' : 'done'}
        >
          <ContextCompressionProgressBar
            status={runtime.status}
            variant="standard"
            label={runtimeLabel}
            percent={progressPercent}
            metaText={runtimeMeta}
            elapsedText={
              isRunning && runningElapsedSeconds !== undefined
                ? contextCompressionElapsedText(t, runningElapsedSeconds)
                : undefined
            }
            showPercent={isRunning || isCompleted}
            showTrack={isRunning || isCompleted || Boolean(interruptedText)}
            testIdPrefix="chat-panel-context-compression"
          />
        </div>
      )}
      {finalSummary && (
        <div
          className="mt-2 flex items-center gap-1.5 text-xs text-text-muted"
          title={detailText || undefined}
          data-testid="chat-panel-context-compression-summary"
        >
          <Info className="h-3.5 w-3.5" strokeWidth={1.8} />
          <span>
            {t('chat.contextCompressionCompleted', { count: finalSummary.count })}
          </span>
        </div>
      )}
    </div>
  );
}

/** @成员 提及匹配器：名册成员按 显示名 与 member_id 双轨匹配（输入框 @ 候选的
 * label 就是 name || member_id），名字长的优先，避免「架构师」吃掉「系统架构师」。 */
interface TeamMentionMatcher {
  regex: RegExp;
  labelToMemberId: Map<string, string>;
}

interface MentionRosterMember {
  member_id?: string | null;
  name?: string | null;
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function buildTeamMentionMatcher(
  teamMembers: MentionRosterMember[] | undefined | null,
): TeamMentionMatcher | null {
  if (!teamMembers?.length) return null;
  const labelToMemberId = new Map<string, string>();
  const labels: string[] = [];
  for (const member of teamMembers) {
    const memberId = member.member_id?.trim();
    if (!memberId || memberId === 'user') continue;
    const memberLabels = [member.name?.trim() ?? '', memberId].filter(Boolean);
    for (const label of memberLabels) {
      if (!labelToMemberId.has(label)) {
        labelToMemberId.set(label, memberId);
        labels.push(label);
      }
    }
  }
  if (!labels.length) return null;
  labels.sort((a, b) => b.length - a.length);
  const alternation = labels.map(escapeRegExp).join('|');
  // 成员输入栏转义过的 @（前缀 U+2060）只是正文文字，不算点名。
  return { regex: new RegExp(`(?<!${MENTION_ESCAPE})@(${alternation})`, 'g'), labelToMemberId };
}

/** 把纯文本段里的 @成员 渲染成提及 chip；没有匹配器时原样返回文本。 */
function renderMentionChips(
  text: string,
  matcher: TeamMentionMatcher | null | undefined,
  keyBase: string,
): ReactNode[] {
  if (!text) return [];
  if (!matcher) return [text];
  const parts: ReactNode[] = [];
  matcher.regex.lastIndex = 0;
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let seq = 0;
  while ((match = matcher.regex.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push(text.slice(lastIndex, match.index));
    }
    const label = match[1];
    parts.push(
      <span
        key={`${keyBase}-${seq++}`}
        className="chat-message-mention-chip"
        data-testid="chat-panel-message-mention-chip"
        data-variant={label}
      >
        <span className="chat-message-mention-chip__label">@{label}</span>
      </span>
    );
    lastIndex = matcher.regex.lastIndex;
  }
  if (lastIndex < text.length) {
    parts.push(text.slice(lastIndex));
  }
  return parts;
}

/** 解析 content 里的 {{skill:名称}} 与 @成员 标记，返回 chip 与文字交织的节点数组 */
function renderRichContent(
  content: string,
  mentionMatcher?: TeamMentionMatcher | null,
): ReactNode[] {
  const parts: ReactNode[] = [];
  const regex = /\{\{skill:([^}]+)\}\}/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let key = 0;
  while ((match = regex.exec(content)) !== null) {
    if (match.index > lastIndex) {
      parts.push(
        ...renderMentionChips(content.slice(lastIndex, match.index), mentionMatcher, `mention-${key}`),
      );
    }
    parts.push(
      <span
        key={`skill-${key++}`}
        className="chat-message-skill-chip"
        data-testid="chat-panel-message-skill-chip"
        data-variant={match[1]}
      >
        <span className="chat-message-skill-chip__icon" aria-hidden="true" />
        <span className="chat-message-skill-chip__label">{match[1]}</span>
      </span>
    );
    lastIndex = regex.lastIndex;
  }
  if (lastIndex < content.length) {
    parts.push(...renderMentionChips(content.slice(lastIndex), mentionMatcher, `mention-${key}`));
  }
  return parts;
}

/** 提取 content 里被 @ 的成员 member_id（按首次出现顺序去重）。 */
function extractMentionedMembers(content: string, matcher: TeamMentionMatcher | null): string[] {
  if (!matcher) return [];
  const memberIds: string[] = [];
  const seen = new Set<string>();
  matcher.regex.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = matcher.regex.exec(content)) !== null) {
    const memberId = matcher.labelToMemberId.get(match[1]);
    if (memberId && !seen.has(memberId)) {
      seen.add(memberId);
      memberIds.push(memberId);
    }
  }
  return memberIds;
}

/** 取消息的发言成员 id：team-leader / team-member 气泡取自消息 id，team.event 取自 payload。 */
function messageActorMemberId(message: Message): string {
  const id = message.id ?? '';
  if (id.startsWith('team-leader-')) return 'team_leader';
  const memberName = memberNameFromMessageId(id);
  if (memberName) return memberName;
  const event = parseTeamEventMessage(message);
  return event?.fromMember || '';
}

/**
 * @成员「已接收待回复」占位气泡：用户消息被服务端确认（runtime.accepted 清掉
 * isAcceptedPending）后，给被 @ 且尚未发声的成员挂一枚弹动三点的占位气泡；该成员的
 * 第一条输出（team-member 气泡 / team.event）到达即消失。只挂在最后一条用户消息上，
 * 新一轮发出后旧占位自然退场；会话不在处理中（历史恢复、本轮已结束）也不显示。
 */
function MentionReplyPending({ messageId, content }: { messageId: string; content: string }) {
  const { t } = useTranslation();
  // A detached history is not waiting for anyone; it never borrows the open conversation.
  const timeline = useContext(TimelineAvatar);
  const conversationId = useOrganizationConversationKey(useChatStore((s) => (timeline ? null : s.activeSessionId)));
  const teamMembers = useSessionStore((s) => s.runtimes[conversationId ?? '']?.teamMembers);
  const messages = useChatStore((s) => s.runtimes[conversationId ?? '']?.messages);
  const isProcessing = useChatStore((s) => Boolean(s.runtimes[conversationId ?? '']?.isProcessing));

  const matcher = useMemo(() => buildTeamMentionMatcher(teamMembers), [teamMembers]);
  const pendingMembers = useMemo(() => {
    if (!messages || !matcher || !isProcessing) return [];
    let index = -1;
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      if (messages[i].id === messageId) {
        index = i;
        break;
      }
    }
    if (index < 0) return [];
    // 仅最后一条用户消息挂占位：新一轮发出后，上一轮的占位自然退场。
    for (let i = messages.length - 1; i > index; i -= 1) {
      if (messages[i].role === 'user') return [];
    }
    // 服务端确认（runtime.accepted 回填 isAcceptedPending）后才出现，乐观渲染阶段不弹。
    if (messages[index].isAcceptedPending) return [];
    const mentioned = extractMentionedMembers(content, matcher);
    if (!mentioned.length) return [];
    const replied = new Set<string>();
    for (let i = index + 1; i < messages.length; i += 1) {
      const actor = messageActorMemberId(messages[i]);
      if (actor) replied.add(actor);
    }
    return mentioned.filter((memberId) => !replied.has(memberId));
  }, [content, isProcessing, matcher, messageId, messages]);

  if (!pendingMembers.length) return null;

  return (
    <div
      className="mention-reply-pending animate-fade-in"
      data-testid="chat-panel-mention-reply-pending"
    >
      {pendingMembers.map((memberId) => (
        <div
          key={memberId}
          className="mention-reply-pending__item"
          data-testid="chat-panel-mention-reply-pending-item"
          data-variant={memberId}
        >
          <TeamMemberAvatar member={memberId} />
          <div className="mention-reply-pending__stack">
            <span className="chat-avatar-name">
              {teamMembers?.find((item) => item.member_id === memberId)?.name?.trim() || memberId}
            </span>
            <span className="mention-reply-pending__bubble">
              <span className="mention-reply-pending__dots" aria-hidden="true">
                <i />
                <i />
                <i />
              </span>
              <span className="mention-reply-pending__text">{t('chatUi.processing')}</span>
            </span>
          </div>
        </div>
      ))}
    </div>
  );
}

export function getMessageActor(message: Message): string | null {
  // team-leader 气泡偶发会落成 assistant；按 id 识别，避免 team 聚类把头像判丢。
  if (message.id?.startsWith('team-leader-')) {
    return 'team_leader';
  }

  // 队友气泡同理：id 里带着成员名，头像与身份标注都用它。
  const memberName = memberNameFromMessageId(message.id);
  if (memberName) {
    return memberName;
  }

  if (message.role !== 'system') {
    return null;
  }

  if (message.content?.startsWith('team.event:')) {
    const event = parseTeamEventMessage(message);
    return event?.fromMember || null;
  }

  return null;
}

interface MessageItemProps {
  message: Message;
  autoSpeak?: boolean;
  showAvatar?: boolean;
  disableA2UIInteraction?: boolean;
  hideMeta?: boolean;
  contentAfterRequestId?: string;
  contentAfterOwnedExternally?: boolean;
  /**
   * Session the actions of an error message belong to. It follows the interactive slots of the
   * timeline, so it is empty where none are mounted: static history previews and work blocks.
   */
  errorActionsSessionId?: string;
  disableCollapse?: boolean;
  enableAssistantAvatar?: boolean;
  /** Explicit session-frozen identity override for Team leader rendering. */
  teamLeaderIdentityOverride?: TeamLeaderIdentity | null;
  /** Selected Expert Team identity for the top-level conversation surface. */
  teamGroupIdentityOverride?: AgentGroupIdentity | null;
  onForkFromMessage?: (message: Message) => Promise<void>;
}

export const MessageItem = memo(function MessageItem({
  message,
  autoSpeak = false,
  showAvatar = true,
  disableA2UIInteraction = false,
  hideMeta = false,
  contentAfterRequestId,
  contentAfterOwnedExternally = false,
  errorActionsSessionId = '',
  disableCollapse = false,
  enableAssistantAvatar = false,
  teamLeaderIdentityOverride,
  teamGroupIdentityOverride,
  onForkFromMessage,
}: MessageItemProps) {
  const { t } = useTranslation();
  const agentCatalog = useAgentCatalogStore((state) => state.catalog);
  const {
    id,
    role,
    content,
    timestamp,
    isStreaming,
    toolCall,
    toolResult,
    audioBase64,
    audioMime,
    mediaItems,
    fileItems,
    isGoalObjectiveMessage,
    isCommandOutput,
    commandName,
    commandInput,
    commandOutput,
    mcpCommandResult,
    mcpCommandPending,
    isCompactTaskStatus,
    agentTemplateName,
    crossSession,
  } = message;
  const [hasAutoSpoken, setHasAutoSpoken] = useState(false);
  const [isAudioPlaying, setIsAudioPlaying] = useState(false);
  const [isExpanded, setIsExpanded] = useState(false);
  const [copied, setCopied] = useState(false);
  const [isForking, setIsForking] = useState(false);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const { tooltip, handlers: tooltipHandlers } = useAdaptiveTooltip({ placement: 'top' });
  const activeSessionId = useChatStore((state) => state.activeSessionId);
  const timeline = useContext(TimelineAvatar);
  const identitySessionId = timeline
    ? parseConversationKey(timeline.conversationId).sessionId
    : (activeSessionId ?? '');
  const contentAfterSlot =
    role !== 'user' && contentAfterRequestId && identitySessionId ? (
      <ContentAfterSlotHost
        key={`${identitySessionId}/${contentAfterRequestId}`}
        sessionId={identitySessionId}
        requestId={contentAfterRequestId}
        ownedExternally={contentAfterOwnedExternally}
      />
    ) : null;
  const sourceTeam = useTeamSelectorStore((state) =>
    state.runtimes[identitySessionId]?.teams.find((team) => team.team_id === message.sourceTeamId),
  );
  const sourceGroupSnapshot = useSessionStore((state) =>
    message.sourceTeamId
      ? state.runtimes[conversationKey(identitySessionId, message.sourceTeamId)]?.teamGroupIdentity
      : null,
  );
  const sourceGroupIdentity = message.sourceTeamId
    ? resolveOrganizationTeamIdentity(sourceTeam, [], sourceGroupSnapshot) : null;
  const sourceTeamLabel = message.sourceTeamId
    ? resolveOrganizationTeamLabel(sourceTeam, [], message.sourceTeamId) : '';
  // 任务素材（@名称 引用）：素材存在后端，历史消息里只有 @名称 文本。
  // 渲染用户气泡时按名称解析成缩略图，这样刷新/重进会话依然能看到素材。
  // 静态历史只读取所属会话的素材，没有所属会话时不借用当前打开的会话。
  const sessionAssets = useSessionAssetsStore(selectSessionAssets(identitySessionId));
  const sessionTeamLeaderIdentity = useConversationLeaderIdentity(timeline ? null : activeSessionId);
  const teamLeaderIdentity = teamLeaderIdentityOverride ?? sessionTeamLeaderIdentity;
  // @成员提及：用户气泡内高亮 chip 与「待回复」占位气泡共用一份名册匹配器
  // （成员名按 显示名/member_id 双轨、最长优先匹配，见 buildTeamMentionMatcher）。
  const mentionConversationId = useOrganizationConversationKey(identitySessionId);
  const teamMembers = useSessionStore((s) => s.runtimes[mentionConversationId ?? '']?.teamMembers);
  const mentionMatcher = useMemo(
    () =>
      role === 'user' && content?.includes('@')
        ? buildTeamMentionMatcher(teamMembers)
        : null,
    [content, role, teamMembers],
  );

  // TTS
  const { isSpeaking, speak, stop, isSupported: ttsSupported } = useSpeechSynthesis({
    language: 'zh-CN',
    rate: 1.1,
  });

  // 朗读消息
  const stopGeneratedAudio = useCallback(() => {
    if (audioRef.current) {
      audioRef.current.pause();
      audioRef.current.currentTime = 0;
      audioRef.current = null;
    }
    setIsAudioPlaying(false);
  }, []);

  const playGeneratedAudio = useCallback(async () => {
    if (!audioBase64) {
      return false;
    }

    stopGeneratedAudio();
    const audio = new Audio(
      `data:${audioMime || 'audio/mpeg'};base64,${audioBase64}`
    );
    audioRef.current = audio;
    audio.onended = () => {
      setIsAudioPlaying(false);
    };
    audio.onerror = () => {
      setIsAudioPlaying(false);
    };

    try {
      await audio.play();
      setIsAudioPlaying(true);
      return true;
    } catch {
      setIsAudioPlaying(false);
      return false;
    }
  }, [audioBase64, audioMime, stopGeneratedAudio]);

  const handleSpeak = useCallback((text: string) => {
    if (audioBase64) {
      if (isAudioPlaying) {
        stopGeneratedAudio();
        return;
      }
      void playGeneratedAudio();
      return;
    }

    if (isSpeaking) {
      stop();
    } else if (text) {
      const readableContent = a2uiContentToText(text) || text;
      const cleanContent = sanitizeTtsText(readableContent);
      if (cleanContent) {
        speak(cleanContent);
      }
    }
  }, [
    audioBase64,
    isAudioPlaying,
    isSpeaking,
    playGeneratedAudio,
    speak,
    stop,
    stopGeneratedAudio,
  ]);

  const handleCopy = useCallback(async (text: string) => {
    const raw = role === 'user' ? stripUploadDocumentBlocks(stripSwarmflowAdvisory(content)) : text;
    if (!raw) return;
    const copyContent = a2uiContentToText(raw) || raw;
    const ok = await writeClipboard(copyContent);
    if (!ok) return;
    setCopied(true);
    window.setTimeout(() => setCopied(false), 2000);
  }, [content, role]);

  const handleForkFromMessage = useCallback(async () => {
    if (!onForkFromMessage || isForking) return;
    setIsForking(true);
    try {
      await onForkFromMessage(message);
    } catch {
      window.alert(t('chatUi.forkFromMessageFailed'));
    } finally {
      setIsForking(false);
    }
  }, [isForking, message, onForkFromMessage, t]);

  // 自动朗读新消息（仅助手消息，由父组件通过 autoSpeak 控制）
  useEffect(() => {
    if (autoSpeak && role === 'assistant' && !isStreaming && !hasAutoSpoken && content) {
      handleSpeak(content);
      setHasAutoSpoken(true);
    }
  }, [autoSpeak, role, isStreaming, hasAutoSpoken, content, handleSpeak]);

  useEffect(() => {
    return () => {
      stopGeneratedAudio();
    };
  }, [stopGeneratedAudio]);

  useEffect(() => {
    return onTtsStop(() => {
      stopGeneratedAudio();
      stop();
    });
  }, [stopGeneratedAudio, stop]);

  function renderTextActions(text: string) {
    if (!text || hideMeta) return null;
    const showTTS = role !== 'user' && (ttsSupported || audioBase64);
    const isPlaying = audioBase64 ? isAudioPlaying : isSpeaking;
    return (
      <>
        <div className="relative" data-testid="chat-panel-message-copy">
          <button
            data-testid="chat-panel-message-copy-btn"
            data-tooltip={copied ? t('chatUi.copied') : t('chatUi.copyMessage')}
            aria-label={copied ? t('chatUi.copied') : t('chatUi.copyMessage')}
            {...tooltipHandlers}
            onClick={() => void handleCopy(text)}
            className={clsx(
              'px-1 py-1.5 rounded-md',
              copied ? 'text-accent' : 'hover:bg-secondary'
            )}
          >
            {copied ? (
              <Check className="w-4 h-4" strokeWidth={1.5} />
            ) : (
              <Copy className="w-4 h-4" strokeWidth={1.5} />
            )}
          </button>
          {tooltip}
        </div>
        {showTTS && (
          <div className="relative" data-testid="chat-panel-message-tts">
            <button
              data-testid="chat-panel-message-tts-btn"
              data-variant={isPlaying ? 'playing' : 'idle'}
              data-tooltip={isPlaying ? t('chatUi.stopReading') : t('chatUi.readMessage')}
              aria-label={isPlaying ? t('chatUi.stopReading') : t('chatUi.readMessage')}
              {...tooltipHandlers}
              onClick={() => handleSpeak(text)}
              className={clsx(
                'px-1 py-1.5 rounded-md ',
                isPlaying
                  ? 'text-accent bg-accent/10'
                  : 'hover:bg-secondary'
              )}
            >
              {isPlaying ? (
                <Square className="w-4 h-4 fill-current" strokeWidth={1.5} />
              ) : (
                <Volume2 className="w-4 h-4" strokeWidth={1.5} />
              )}
            </button>
            {tooltip}
          </div>
        )}
      </>
    );
  }

  // 工具调用/结果消息
  if (role === 'tool') {
    return (
      <>
        <ToolCallDisplay
          toolCall={toolCall}
          toolResult={toolResult}
        />
        {contentAfterSlot}
      </>
    );
  }

  // 交互问答「问题澄清」回显卡（ask_user 确认后前端合成注入）。
  // 注意：ask_user 中断会清空 currentStreamId，恢复执行后 send_file_to_user 的
  // 文件可能经 addFileItems 兜底挂到本合成卡片消息上（历史恢复同理），需一并
  // 渲染 FileDownloadList，否则产物卡片（含技能保存按钮）不可见。
  if (isQaSummaryContent(content)) {
    const qaFileItems = fileItems?.length ? fileItems : null;
    return (
      <>
        <QaSummaryCard content={content} />
        {qaFileItems && (
          <div className="flex justify-start" data-testid="chat-panel-qa-summary-file-list">
            <div className="w-full max-w-[640px]">
              <FileDownloadList
                files={qaFileItems}
                className="chat-message-file-list"
                onPreview={(index) => {
                  if (openFileInDesktopBrowser(qaFileItems[index])) return;
                  openArtifactPanelForActiveMode(fileArtifactId(qaFileItems[index]));
                }}
              />
            </div>
          </div>
        )}
        {contentAfterSlot}
      </>
    );
  }

  // 目标完成回显卡（目标实时跳变到 completed 时前端合成注入）
  if (isGoalCompletedContent(content)) {
    return (
      <>
        <GoalCompletedCard content={content} />
        {contentAfterSlot}
      </>
    );
  }

  // 系统消息
  if (role === 'system') {
    // slash 命令输出按命令类型路由：compact 使用时间线分隔条，
    // 其余命令退回通用文本；isCommandOutput 标记不会影响其他 system 消息。
    if (isCommandOutput) {
      // 任务状态记录只用于恢复压缩任务进度，不作对话展示。
      if (isCompactTaskStatus) return null;
      const newlineIdx = content.indexOf('\n');
      const command = commandInput ?? (newlineIdx >= 0 ? content.slice(0, newlineIdx) : content);
      const output = commandOutput ?? (newlineIdx >= 0 ? content.slice(newlineIdx + 1).trim() : '');
      const normalizedCommandName = commandName || command.match(/^\/([\w-]+)/)?.[1]?.toLowerCase();

      if (normalizedCommandName === 'compact') {
        return <CompactCommandDivider output={output} />;
      }

      // /mcp 请求进行中：先展示加载卡片，完成后原地更新为结果。
      if (normalizedCommandName === 'mcp' && mcpCommandPending) {
        return <McpLoadingCommandOutput command={command} />;
      }

      // 结构化 /mcp 结果卡片；旧历史无 payload 时继续走下面的纯文本分支。
      if (normalizedCommandName === 'mcp' && mcpCommandResult) {
        return <McpStructuredCommandOutput payload={mcpCommandResult} command={command} sessionId={identitySessionId} />;
      }

      return (
        <div className="flex justify-center my-2 animate-fade-in">
          <div className="w-[85%] max-w-[44rem] px-2 py-0.5 text-xs leading-5 text-left text-text-muted">
            <span className="font-mono">{command}</span>
            {output && (
              <span className="mt-0.5 block whitespace-pre-wrap break-words">{output}</span>
            )}
          </div>
        </div>
      );
    }
 	     // 检查是否为 chat.session_result 事件
 	     if (content && content.startsWith('chat.session_result:')) {
 	       const [, jsonStr] = content.split('chat.session_result:');
 	       try {
 	         const sessionData = JSON.parse(jsonStr);
 	         const { description, result } = sessionData;
 	         
        return (
          <>
            <div className="chat-tool-card animate-rise" data-testid="chat-panel-session-result-card">
              <div
                className="cursor-pointer"
                onClick={() => setIsExpanded(!isExpanded)}
                data-testid="chat-panel-session-result-card-header"
              >
                <div className="flex items-center gap-2">
                  <span className="w-5 h-5 rounded bg-accent-2-subtle text-accent-2 flex items-center justify-center text-sm">
                    <svg className="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={2}>
                      <path strokeLinecap="round" strokeLinejoin="round" d="M9 12h3.75M9 15h3.75M9 18h3.75m3 .75H18a2.25 2.25 0 002.25-2.25V6.108c0-1.135-.845-2.098-1.976-2.192a48.424 48.424 0 00-1.123-.08m-5.801 0c-.065.21-.1.433-.1.664 0 .414.336.75.75.75h4.5a.75.75 0 00.75-.75 2.25 2.25 0 00-.1-.664m-5.8 0A2.251 2.251 0 0113.5 2.25H15c1.012 0 1.867.668 2.15 1.586m-5.8 0c-.376.023-.75.05-1.124.08C9.095 4.01 8.25 4.973 8.25 6.108V19.5a2.25 2.25 0 002.25 2.25h.75m0-3h-3.75m0 0h-3.75m0 0H9m1.5 3h3.75m-3.75 0H9m1.5 3h3.75m-3.75 0H9m1.5 3h3.75m-3.75 0H9" />
                    </svg>
                  </span>
                  <span className="font-mono text-sm font-medium text-text" data-testid="chat-panel-session-result-card-title">
                    {t('chat.sessionTaskCompleted', { description: description || t('chatUi.toolGroup.sessionTaskUnknown') })}
                  </span>
                  <span className="text-text-muted text-sm">
                    {isExpanded ? '▼' : '▶'}
                  </span>
                </div>
              </div>
              {isExpanded && (
                <div className="mt-2 p-2 rounded-md bg-card border border-border" data-testid="chat-panel-session-result-card-details">
                  {description && (
                    <div className="mb-2" data-testid="chat-panel-session-result-card-description">
                      <div className="font-mono text-xs text-text-muted mb-1">Description:</div>
                      <pre className="font-mono text-sm text-text overflow-x-auto whitespace-pre-wrap">
                        {description}
                      </pre>
                    </div>
                  )}
                  {result && (
                    <div data-testid="chat-panel-session-result-card-result">
                      <div className="font-mono text-xs text-text-muted mb-1">Result:</div>
                      <pre className="font-mono text-sm text-text overflow-x-auto whitespace-pre-wrap max-h-60">
                        {result}
                      </pre>
                    </div>
                  )}
                </div>
              )}
            </div>
            {contentAfterSlot}
          </>
        );
      } catch (e) {
        // 如果解析失败，显示原始内容
        return (
          <>
            <div className="flex justify-center my-4 animate-fade-in" data-testid="chat-panel-session-result-fallback">
              <div className="px-4 py-2 rounded-full bg-secondary border border-border text-text-muted text-sm">
                {content}
              </div>
            </div>
            {contentAfterSlot}
          </>
        );
      }
 	     }
	     
	     // 检查是否为团队消息
	     if (content && content.startsWith('team.event:')) {
	       const event = parseTeamEventMessage(message);
	       if (event) {
	           // 面向用户的团队消息直接展示在主会话
	           if (event.isLeaderToUser || isTeamP2PMessageToUser(event)) {
	             return (
	               <div data-testid="chat-panel-user-directed-team-message" data-variant={message.sourceTeamId}>
                     {message.sourceTeamId && (
                       <div className="mb-1 text-xs font-medium text-text-muted"
                         data-testid="chat-panel-message-source-team" data-variant={message.sourceTeamId}>
                         {sourceTeamLabel}
                       </div>
                     )}
	               <TeamLeaderPlainTextMessage
	                 renderTextActions={renderTextActions}
	                 member={event.fromMember}
	                 content={event.content}
                     fileItems={message.fileItems}
                     recipient={event.recipientIsHuman ? event.toMember : undefined}
	                 messageId={id}
	                 timestamp={timestamp}
	                 isStreaming={isStreaming}
	                 hideMeta={hideMeta}
	                 showAvatar={showAvatar}
	                 teamLeaderIdentity={message.sourceTeamId
                       ? { agentTemplateId: '', displayName: sourceTeamLabel } : teamLeaderIdentity}
	                 teamGroupIdentity={message.sourceTeamId ? sourceGroupIdentity : teamGroupIdentityOverride}
                     sourceTeamId={message.sourceTeamId}
                     contentAfterSlot={contentAfterSlot}
	               />
	               </div>
	             );
	           }
	           
	           // p2p 和 broadcast 消息展示
	           return (
	               <TeamMemberMessageFrame
	               member={event.fromMember}
	               showAvatar={showAvatar}
	               teamLeaderIdentity={teamLeaderIdentity}
	             >
	               <div className="team-member-message__card" data-testid="chat-panel-team-event-card">
	                 <div className="team-member-message__content" data-testid="chat-panel-team-event-card-content">
	                   {event.isP2P && event.toMember && (
	                     <span className="team-event-group-chip team-event-group-chip--p2p" data-testid="chat-panel-team-event-chip-p2p">
	                       @{event.toMember}
	                     </span>
	                   )}
	                   {event.isBroadcast && (
	                     <span className="team-event-group-chip team-event-group-chip--broadcast" data-testid="chat-panel-team-event-chip-broadcast">
	                       {t('chat.teamBroadcastTarget')}
	                     </span>
	                   )}
	                   <MessageDeliveryInfo event={event} />
	                   <MarkdownMessageBody
	                     content={event.content}
	                     className="team-message-markdown team-message-markdown--inline" data-testid="chat-panel-team-event-card-body"
	                   />
	                 </div>
	               </div>
	               {contentAfterSlot}
	             </TeamMemberMessageFrame>
	           );
	       }
	       return (
	         <>
	           <div className="flex justify-center my-4 animate-fade-in" data-testid="chat-panel-team-event-fallback">
	             <div className="px-4 py-2 rounded-full bg-secondary border border-border text-text-muted text-sm">
	               {content}
	             </div>
	           </div>
	           {contentAfterSlot}
	         </>
	       );
	     }
	     
	     // 检查是否为 team_leader 消息（通过 ID 判断）
	     const isTeamLeaderMsg = id && id.startsWith('team-leader-');
	     
	     if (isTeamLeaderMsg) {
	       let messageContent = content;
	       
	       if (content.startsWith('team.leader:')) {
	         const jsonStr = content.slice('team.leader:'.length);
	         try {
	           const data = JSON.parse(jsonStr);
	           messageContent = data.content;
	         } catch (e) {
	         }
	       }
	       
	       return (
	         <TeamLeaderPlainTextMessage
	           renderTextActions={renderTextActions}
	           content={messageContent || (isStreaming ? t('chat.receiving') : '')}
	           messageId={id}
	           timestamp={timestamp}
	           isStreaming={isStreaming}
	           hideMeta={hideMeta}
	           showAvatar={showAvatar}
	           fileItems={fileItems}
	           disableA2UIInteraction={disableA2UIInteraction}
	           teamLeaderIdentity={teamLeaderIdentity}
	           teamGroupIdentity={teamGroupIdentityOverride}
	           contentAfterSlot={contentAfterSlot}
	         />
	       );
	     }
	     
	     // 队友气泡：内容本身就是纯文字（没有 team.leader 那样的 JSON 包装），
	     // 成员名从 id 里取，用来渲染身份与头像。
	     const teamMemberName = memberNameFromMessageId(id);

	     if (teamMemberName) {
	       return (
	         <TeamLeaderPlainTextMessage
	           renderTextActions={renderTextActions}
	           member={teamMemberName}
              timestamp={timestamp}
	           content={content || (isStreaming ? t('chat.receiving') : '')}
	           messageId={id}
	           isStreaming={isStreaming}
	           showAvatar={showAvatar}
	           fileItems={fileItems}
	           disableA2UIInteraction={disableA2UIInteraction}
	           contentAfterSlot={contentAfterSlot}
	         />
	       );
	     }

    // The error of a failed turn is a full-width bar; its actions sit on the right of the bar.
    if (message.turnError) {
      return (
        <div className="flex flex-col my-4 animate-fade-in">
          <div className="flex w-full items-start gap-3 rounded-lg border border-border bg-secondary px-4 py-3 text-sm">
            <div className="min-w-0 flex-1 text-text-muted" data-testid="chat-panel-system-message-bubble">
              {content}
            </div>
            {message.turnErrorRequestId && errorActionsSessionId ? (
              <div className="shrink-0">
                <WebUIHost
                  slotId="message.error.actions"
                  sessionId={errorActionsSessionId}
                  instanceKey={message.turnErrorRequestId}
                  layout="row"
                />
              </div>
            ) : null}
          </div>
          {contentAfterSlot}
        </div>
      );
    }

    return (
      <>
        <div className="flex justify-center my-4 animate-fade-in" data-testid="chat-panel-system-message-bubble">
          <div className="px-4 py-2 rounded-full bg-secondary border border-border text-text-muted text-sm">
            {content}
          </div>
        </div>
        {contentAfterSlot}
      </>
    );
  }

  // 用户/助手消息。用户气泡剔除机器注入的 advisory 后再去掉上传文档提示块，
  // 历史渲染只展示用户真正输入的原文。
  const isUser = role === 'user';
  const displayContent = isUser ? stripSwarmflowAdvisory(stripUploadDocumentBlocks(content)) : content;
  const rawMediaItems = mediaItems?.length ? mediaItems : null;
  // 上传时改过名的文件，历史消息里只存了原始 filename（displayName 不落盘），刷新页面后会
  // 退化成 EMXN1y8qOw....webp。按路径从会话素材表把用户起的名字补回来。
  const baseMediaItems = rawMediaItems
    ? resolveAssetDisplayNames(rawMediaItems, sessionAssets)
    : null;
  // 用户气泡里用 @名称 引用的素材，按当前会话素材表解析成可渲染的缩略图。
  // 只在用户消息上做；素材表为空时不产生任何额外渲染。
  let referencedMediaItems: MediaItem[] | null = null;
  if (isUser && displayContent && sessionAssets.length > 0) {
    const refs = findReferencedAssets(displayContent, sessionAssets);
    if (refs.length > 0) {
      const shown = new Set((baseMediaItems ?? []).map((item) => normalizePath(item.path ?? '')));
      const extra: MediaItem[] = [];
      for (const ref of refs) {
        if (shown.has(normalizePath(ref.path))) continue;
        shown.add(normalizePath(ref.path));
        extra.push({
          type: ref.kind === 'image' || ref.kind === 'video' || ref.kind === 'audio' ? ref.kind : 'document',
          mimeType: '',
          filename: ref.path.split(/[\\/]/).pop() || ref.name,
          displayName: ref.name,
          path: ref.path,
        });
      }
      referencedMediaItems = extra.length > 0 ? extra : null;
    }
  }
  const visibleMediaItems = referencedMediaItems
    ? [...(baseMediaItems ?? []), ...referencedMediaItems]
    : baseMediaItems;
  const visibleFileItems = fileItems?.length ? fileItems : null;
  const hasDisplayText = Boolean(displayContent);
  const hasBubbleContent = isUser
    ? hasDisplayText || isStreaming
    : Boolean(content) || Boolean(visibleMediaItems) || Boolean(visibleFileItems);
  const showFork = Boolean(
    !isEnterprise() &&
      onForkFromMessage &&
      !isStreaming &&
      (role === 'user' || role === 'assistant') &&
      hasBubbleContent
  );

  const withAssistantAvatar = !isUser && enableAssistantAvatar;

  return (
    <div
    data-testid="chat-panel-message-row"
    className={clsx(
      'message-row flex animate-rise',
      isUser ? 'justify-end' : 'justify-start',
      withAssistantAvatar && 'assistant-row',
      withAssistantAvatar && !showAvatar && 'assistant-row--no-avatar'
    )}>
      {withAssistantAvatar && showAvatar ? (
        <div className="assistant-row__avatar" data-testid="chat-panel-assistant-row-avatar">
          {role === 'assistant' && agentTemplateName ? (
            <AgentAvatar agentId={agentTemplateName} alt="" />
          ) : (
            <TeamLeaderAvatar />
          )}
        </div>
      ) : null}
      <div
        className={clsx(
          'chat-bubble-wrapper  min-w-0',
          isUser && 'flex-1',
          !isUser && visibleFileItems && 'chat-bubble-wrapper--with-files'
        )}
        data-testid="chat-panel-bubble-wrapper"
      >
        {!isUser && message.agentTemplateName && (
          <div className="chat-message-expert">
            {agentCatalog?.find(
              (item) => item.id === message.agentTemplateName || item.runtimePackageName === message.agentTemplateName,
            )?.displayName || message.agentTemplateName}
          </div>
        )}
        {!isUser && (
          <div className="hidden" data-testid="chat-panel-thinking-summary" aria-hidden="true" />
        )}

        {isUser && visibleMediaItems && (
          <MediaRenderer items={visibleMediaItems} align="end" variant="above" />
        )}

        {hasBubbleContent && (
          <div
            className={clsx(
              'chat-bubble relative group',
              isUser ? 'user' : 'assistant',
              !isUser && message.presentation === 'tool_result' && 'chat-bubble--tool-result',
              !isUser && !isStreaming && 'markdown',
              isStreaming && 'streaming'
            )}
            data-testid="chat-panel-message-bubble"
            data-variant={isUser ? 'user' : 'assistant'}
            data-state={isStreaming ? 'streaming' : 'final'}
          >
            {!isUser && message.presentation === 'tool_result' && (
              <div className="chat-bubble__result-label">{t('chat.toolResultLabel')} · Jiuwen Core Agent</div>
            )}
            {isStreaming ? (
              isUser ? (
                <StreamingContent content={displayContent} />
              ) : (
                <A2UIMessageContent
                  key={`${id}-streaming`}
                  content={content}
                  messageId={id}
                  isStreaming={true}
                  disableInteraction={disableA2UIInteraction}
                />
              )
            ) : (
              <>
                {isUser ? (
                  hasDisplayText ? (
                    <CollapsibleMessage
                      length={displayContent.length}
                      className="chat-text"
                      testId="chat-panel-message-text"
                      disableCollapse={disableCollapse}
                    >
                      <span className="whitespace-pre-wrap">{renderRichContent(displayContent, mentionMatcher)}</span>
                    </CollapsibleMessage>
                  ) : null
                ) : (
                  <A2UIMessageContent
                    key={`${id}-final`}
                    content={content}
                    messageId={id}
                    disableInteraction={disableA2UIInteraction}
                  />
                )}
                {!isUser && visibleMediaItems && (
                  <MediaRenderer items={visibleMediaItems} align="start" />
                )}
                {visibleFileItems && (
                  <FileDownloadList
                    files={visibleFileItems}
                    className="chat-message-file-list"
                    onPreview={(index) => {
                      if (openFileInDesktopBrowser(visibleFileItems[index])) return;
                      openArtifactPanelForActiveMode(fileArtifactId(visibleFileItems[index]));
                    }}
                  />
                )}
              </>
            )}
          </div>
        )}

        {contentAfterSlot}

        {!isStreaming && !hideMeta && (
          <div
            data-testid="chat-panel-message-meta"
            className={clsx(
              'flex items-center gap-1 text-sm mt-2 text-text-meta',
              isUser ? 'justify-end' : 'justify-start'
            )}
          >
            <span data-testid="chat-panel-message-timestamp">{formatTimestamp(timestamp)}</span>

            {isUser && isGoalObjectiveMessage && (
              <span className="inline-flex items-center gap-1 rounded-full bg-secondary px-2 py-0.5 text-xs text-text-meta" data-testid="chat-panel-message-goal-badge">
                <Target className="w-3 h-3" strokeWidth={2} />
                {t('goal.badge')}
              </span>
            )}

            {isUser && crossSession && (
              <span
                className="inline-flex items-center gap-1 rounded-full bg-secondary px-2 py-0.5 text-xs text-text-meta"
                data-testid="chat-panel-message-cross-session-badge"
                title={crossSession.sourceSessionId}
              >
                {t('crossSession.messageBadge', {
                  title: crossSession.sourceTitle || crossSession.sourceSessionId,
                })}
              </span>
            )}

            {renderTextActions(displayContent)}

            {showFork && (
              <div className="relative" data-testid="chat-panel-message-fork">
                <button
                  type="button"
                  data-testid="chat-panel-message-fork-btn"
                  data-tooltip={t('chatUi.forkFromMessage')}
                  aria-label={t('chatUi.forkFromMessage')}
                  {...tooltipHandlers}
                  onClick={() => void handleForkFromMessage()}
                  disabled={isForking}
                  className={clsx(
                    'px-1 py-1.5 rounded-md hover:bg-secondary',
                    isForking && 'cursor-wait opacity-50'
                  )}
                >
                  <GitFork className="w-4 h-4" strokeWidth={1.5} />
                </button>
                {tooltip}
              </div>
            )}

            {!isUser && message.outputOrder?.requestId ? (
              <>
                <WebUIHost
                  slotId="message.assistant.meta"
                  sessionId={activeSessionId}
                  instanceKey={message.outputOrder.requestId}
                  layout="row"
                />
                <WebUIHost
                  slotId="conversation.turn.footer.actions"
                  sessionId={activeSessionId}
                  instanceKey={message.outputOrder.requestId}
                  layout="row"
                />
              </>
            ) : null}
          </div>
        )}

        {/* @成员「已接收待回复」占位：仅在用户消息命中名册成员时渲染，内部自订阅消息流。 */}
        {isUser && mentionMatcher && !isStreaming && (
          <MentionReplyPending messageId={id} content={displayContent} />
        )}
      </div>
    </div>
  );
});

function skillPackageDisplayName(file: FileDownloadItem): string {
  const raw = (file.name || file.path || '').replace(/\\/g, '/').split('/').pop() || '';
  return raw || 'skill';
}

function resolveFileDownloadToken(file: FileDownloadItem): string | undefined {
  const direct = file.download_token?.trim();
  if (direct) return direct;
  return extractTokenFromDownloadUrl(file.download_url)?.trim() || undefined;
}

function isImportOverwriteRequired(error: unknown): boolean {
  const code = (error as WebError | undefined)?.code;
  if (code === 'SKILL_IMPORT_OVERWRITE_REQUIRED' || code === 'SKILL_ALREADY_EXISTS') {
    return true;
  }
  const msg = error instanceof Error ? error.message : String(error);
  return msg.includes('已存在') || msg.includes('force=true') || msg.includes('IMPORT_OVERWRITE');
}

const SAVED_SKILLS_KEY = 'saved_skill_tokens';

function persistSavedToken(token: string) {
  try {
    const raw = localStorage.getItem(SAVED_SKILLS_KEY);
    const set = raw ? new Set<string>(JSON.parse(raw)) : new Set<string>();
    set.add(token);
    localStorage.setItem(SAVED_SKILLS_KEY, JSON.stringify([...set]));
  } catch { /* ignore */ }
}

function getSavedSkillTokens(): Set<string> {
  try {
    const raw = localStorage.getItem(SAVED_SKILLS_KEY);
    return raw ? new Set<string>(JSON.parse(raw)) : new Set<string>();
  } catch { return new Set<string>(); }
}

export function FileDownloadList({
  files,
  className,
  onPreview,
}: {
  files: FileDownloadItem[];
  className?: string;
  onPreview?: (index: number) => void;
}) {
  const { t } = useTranslation();
  const [expiredSet, setExpiredSet] = useState<Set<number>>(new Set());
  const mediaPreviewEnabled = useContext(FileDownloadMediaPreviewContext);
  const [savingIndex, setSavingIndex] = useState<number | null>(null);
  const [savedIndex, setSavedIndex] = useState<Set<number>>(new Set());
  const [saveSuccessIndex, setSaveSuccessIndex] = useState<number | null>(null);
  const sessionId = useChatStore((s) => s.activeSessionId);

  useEffect(() => {
    let cancelled = false;
    files.forEach((file, index) => {
      if (!file.download_url) return;
      const gatewayResource = needsGatewayResource(file.download_url);
      const enterpriseDownload = !gatewayResource && isEnterprise();
      const head = gatewayResource
        ? gatewayFetch(file.download_url, { method: 'HEAD' })
        : fileDownloadHead(file.download_url);
      head
        .then((res) => {
          if (!cancelled) {
            setExpiredSet((prev) => {
              const next = new Set(prev);
              if (res.ok && enterpriseDownload) next.delete(index);
              else if (!res.ok && (!enterpriseDownload || [403, 404, 410].includes(res.status))) next.add(index);
              return next;
            });
          }
        })
        .catch(() => {
          if (!cancelled && !enterpriseDownload) {
            setExpiredSet((prev) => new Set(prev).add(index));
          }
        });
    });
    return () => { cancelled = true; };
  }, [files]);

  // 按当前令牌重建已保存索引。同路径内容变化会换新 token，旧的「已保存」不能残留。
  useEffect(() => {
    const savedTokens = getSavedSkillTokens();
    const restored = new Set<number>();
    files.forEach((file, index) => {
      const token = resolveFileDownloadToken(file);
      if (token && savedTokens.has(token)) restored.add(index);
    });
    setSavedIndex(restored);
  }, [files]);

  const handleDownload = async (file: FileDownloadItem, index: number) => {
    const pathHref = isEnterprise() && file.path
      ? `/file-api/raw-file?path=${encodeURIComponent(file.path)}`
      : '';
    const href = file.download_url || pathHref;
    if (expiredSet.has(index) || !href) return;
    if (needsGatewayResource(href)) {
      try { await downloadGatewayResource(href, file.name || 'download'); }
      catch { window.alert(t('artifacts.downloadFailed', { name: file.name })); }
      return;
    }
    if (file.download_url && isEnterprise() && !(await prepareFileDownload(file.download_url))) {
      // 会话失效已跳转登录页并带过期提示，这里不再弹检查网络的误导文案。
      if (!isManagerLoginRedirectPending()) {
        window.alert(t('artifacts.downloadFailed', { name: file.name }));
      }
      return;
    }

    const pywebviewApi = (window as Window & { pywebview?: { api?: { download_file?: (url: string, filename: string) => DesktopSaveApiResult } } }).pywebview?.api;
    if (pywebviewApi?.download_file) {
      const outcome = await executeDesktopSave(() =>
        pywebviewApi.download_file!(href, file.name || 'download')
      );
      if (outcome === 'failed') {
        window.alert(t('artifacts.downloadFailed', { name: file.name }));
      }
      return;
    }
    const link = document.createElement('a');
    link.href = href;
    link.download = file.name || '';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  };

  const handleSaveSkill = async (file: FileDownloadItem, index: number) => {
    if (expiredSet.has(index) || savingIndex !== null || savedIndex.has(index)) return;
    const downloadToken = resolveFileDownloadToken(file);
    if (!downloadToken) return;
    if (!sessionId) {
      window.alert(t('chatUi.saveSkillNoSession'));
      return;
    }

    const importParams = (force: boolean) => ({
      download_token: downloadToken,
      force,
      session_id: sessionId,
    });

    setSavingIndex(index);
    try {
      await webRequest('skills.import_local', importParams(false));
      persistSavedToken(downloadToken);
      setSavedIndex((prev) => new Set(prev).add(index));
      setSaveSuccessIndex(index);
      setTimeout(() => setSaveSuccessIndex(null), 2000);
    } catch (error) {
      if (isImportOverwriteRequired(error)) {
        const errorMsg = error instanceof Error ? error.message : String(error);
        const overwrite = window.confirm(t('chatUi.saveSkillOverwriteConfirm', { message: errorMsg }));
        if (!overwrite) return;
        try {
          await webRequest('skills.import_local', importParams(true));
          persistSavedToken(downloadToken);
          setSavedIndex((prev) => new Set(prev).add(index));
          setSaveSuccessIndex(index);
          setTimeout(() => setSaveSuccessIndex(null), 2000);
        } catch (err2) {
          console.error('skills.import_local force error:', err2);
          window.alert(err2 instanceof Error ? err2.message : String(err2));
        }
      } else {
        console.error('skills.import_local error:', error);
        window.alert(error instanceof Error ? error.message : String(error));
      }
    } finally {
      setSavingIndex(null);
    }
  };

  return (
    <div data-testid="chat-panel-file-download-list"
    className={clsx('mt-2 space-y-2', className)}>
      {files.map((file, index) => {
        const expired = expiredSet.has(index);
        const isSkill = isSkillPackageFile(file);
        const displayName = isSkill ? skillPackageDisplayName(file) : file.name;
        const downloadToken = resolveFileDownloadToken(file);
        const isSaving = savingIndex === index;
        const isSaved = savedIndex.has(index);
        const isImage = !isSkill && Boolean(file.mime_type && file.mime_type.startsWith('image/')) && Boolean(file.download_url);
        const isVideo = !isSkill && Boolean(file.mime_type && file.mime_type.startsWith('video/')) && Boolean(file.download_url);
        const showImagePreview = mediaPreviewEnabled && isImage && !expired;
        const showVideoPreview = mediaPreviewEnabled && isVideo && !expired;
        const showPreview = showImagePreview || showVideoPreview;
        return (
          <div
            key={`${file.name}-${index}`}
            data-testid="chat-panel-file-download-item"
            data-variant={file.name}
            className={clsx(
              'chat-panel-file-download-item group',
              showPreview && 'chat-panel-file-download-item--with-preview',
              expired
                ? 'chat-panel-file-download-item--expired'
                : !onPreview && 'chat-panel-file-download-item--no-preview',
            )}
            onClick={() => {
              if (!expired) onPreview?.(index);
            }}
          >
            <div className="chat-panel-file-download-item__row">
            <button
              type="button"
              data-testid="chat-panel-file-download-preview"
              className="flex min-w-0 flex-1 items-center gap-3 text-left"
              disabled={expired || !onPreview}
              onClick={(event) => {
                event.stopPropagation();
                onPreview?.(index);
              }}
              title={onPreview ? t('artifacts.openPreview', { name: displayName }) : undefined}
              aria-label={onPreview ? t('artifacts.openPreview', { name: displayName }) : undefined}
            >
              {isSkill ? (
                <GatewayImage
                  src={skillPackageIcon}
                  alt=""
                  aria-hidden="true"
                  draggable={false}
                  width={24}
                  height={24}
                  data-testid="file-icon"
                  data-variant="skill"
                  className="flex-shrink-0 select-none"
                  style={{ width: 24, height: 24, display: 'block', flexShrink: 0 }}
                />
              ) : (
                <FileIcon fileName={file.name} size={24} className="flex-shrink-0 select-none" />
              )}
              <div className="flex-1 min-w-0" data-testid="chat-panel-file-download-info">
                <div className="text-sm font-medium text-text leading-snug truncate" data-testid="chat-panel-file-download-name">{displayName}</div>
                <div className="flex items-center gap-1.5 mt-0.5" data-testid="chat-panel-file-download-meta">
                  <span className="text-xs text-text-muted" data-testid="chat-panel-file-download-type">{t(CHAT_FILE_CATEGORY_LABEL_KEY[resolveChatFileCategory(file)])}</span>
                  {expired && (
                    <span className="inline-flex items-center px-1 py-px rounded text-[10px] font-mono font-medium text-danger bg-danger/10 leading-none" data-testid="chat-panel-file-download-expired">
                      {t('chatUi.fileExpired')}
                    </span>
                  )}
                </div>
              </div>
            </button>
            {isSkill ? (
              <div className="flex-shrink-0 flex items-center gap-2">
                {saveSuccessIndex === index && (
                  <span className="text-xs font-medium text-ok whitespace-nowrap">{t('chatUi.saveSkillSuccess')}</span>
                )}
                <button
                  type="button"
                  className={clsx(
                    'flex-shrink-0 px-3 h-8 rounded-lg flex items-center justify-center text-sm font-medium transition-colors',
                    expired || isSaved
                      ? 'text-text-muted/40 cursor-not-allowed'
                      : isSaving
                        ? 'text-text-muted cursor-wait'
                        : 'text-accent hover:bg-accent-subtle'
                  )}
                  disabled={expired || isSaving || isSaved || !downloadToken}
                  onClick={(event) => {
                    event.stopPropagation();
                    void handleSaveSkill(file, index);
                  }}
                  title={isSaved ? t('chatUi.saveSkillSaved') : t('chatUi.saveSkill')}
                >
                  {isSaving ? t('chatUi.saveSkillSaving') : isSaved ? t('chatUi.saveSkillSaved') : t('chatUi.saveSkill')}
                </button>
              </div>
            ) : (
              <button
                type="button"
                data-testid="chat-panel-file-download-btn"
                className={clsx(
                  'flex-shrink-0 w-8 h-8 rounded-lg flex items-center justify-center  ',
                  expired
                    ? 'text-text-muted/40'
                    : 'text-text-muted hover:text-accent hover:bg-accent-subtle'
                )}
                disabled={expired}
                onClick={(event) => {
                  event.stopPropagation();
                  void handleDownload(file, index);
                }}
                title={t('artifacts.download')}
                aria-label={t('artifacts.download')}
              >
                {expired ? (
                  <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={1.5}>
                    <path strokeLinecap="round" strokeLinejoin="round" d="M12 9v3.75m9-.75a9 9 0 11-18 0 9 9 0 0118 0zm-9 3.75h.008v.008H12v-.008z" />
                  </svg>
                ) : (
                  <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={1.5}>
                    <path strokeLinecap="round" strokeLinejoin="round" d="M3 16.5v2.25A2.25 2.25 0 005.25 21h13.5A2.25 2.25 0 0021 18.75V16.5M16.5 12L12 16.5m0 0L7.5 12m4.5 4.5V3" />
                  </svg>
                )}
              </button>
            )}
            </div>
            {showImagePreview && (
              <GatewayImage
                src={file.download_url}
                alt={displayName}
                className="chat-panel-file-download-image-preview"
                data-testid="chat-panel-file-download-image-preview"
                loading="lazy"
              />
            )}
            {showVideoPreview && (
              <GatewayVideo
                src={file.download_url}
                controls
                preload="metadata"
                className="chat-panel-file-download-video-preview"
                data-testid="chat-panel-file-download-video-preview"
                onClick={(event) => event.stopPropagation()}
              >
              </GatewayVideo>
            )}
          </div>
        );
      })}
    </div>
  );
}
