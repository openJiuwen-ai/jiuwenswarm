import { findSessionProject } from '../../features/workspace/projectTypes';
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Cable, Check, ChevronDown, CircleAlert, ClipboardList, Code2, Palette, Workflow } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { isEnterprise } from '../../edition';
import { useAdaptiveTooltip } from '../../hooks/useAdaptiveTooltip';
import { useChatStore, type ChatRuntime } from '../../stores/chatStore';
import { ACP_SESSION_LIMIT_MAX, useAcpSessionStore } from '../../stores/acpSessionStore';
import { webClient } from '../../services/webClient';
import {
  PROJECT_SESSION_PAGE_SIZE,
  useWorkspaceStore,
  useCronStore,
  filterJobsForProject,
  type SidebarCronJob,
} from '../../stores';
import { shouldDiscoverCronActiveSessions } from '../../features/cron/cronActiveSessionDiscovery';
import type { AgentMode, ProjectInfo, Session, WorkMode } from '../../types';
import {
  formatSessionTime,
  getProjectNewLabel,
  getSessionActivityAt,
  getSessionErrorMessage,
  getSessionIndicator,
  isSessionProcessing,
  getTaskStatusLabel,
  getViewedSessionId,
  sortSessionsForSidebar,
} from './sidebarModel';
import { projectCreateErrorKey } from './projectCreateErrors';
import { ConversationDecoration } from './ConversationDecoration';
import { SidebarMenu } from './SidebarMenu';
import { toggleSessionPin } from './useSidebarMenu';
import {
  isLikelyAbsolutePath,
} from '../../features/workspace/projectDirectoryPicker';
import { ProjectDirectoryList, ProjectNameField } from './ProjectDirectoryList';
import { toDisplaySessionTitle } from '../../utils/documentMessage';
import './ConversationSidebar.css';
import '../dialogs/dialogs.css';
import ArrowRightIcon from '../../assets/work-mode/arrow-right.svg?react';
import CollapseIcon from '../../assets/work-mode/collapse.svg?react';
import CloseIcon from '../../assets/work-mode/close.svg?react';
import CronIcon from '../../assets/定时任务.svg?react';
import FolderFoldIcon from '../../assets/work-mode/folder-fold.svg?react';
import FolderIcon from '../../assets/work-mode/folder.svg?react';
import { LoadingSpinner } from '../../components/ui/LoadingSpinner/LoadingSpinner';
import NewTaskIcon from '../../assets/work-mode/new-task.svg?react';
import PinIcon from '../../assets/work-mode/pin.svg?react';
import PlusIcon from '../../assets/work-mode/plus.svg?react';
import UnpinIcon from '../../assets/work-mode/unpin.svg?react';
import PanelCollapseIcon from '../../assets/panel-collapse.svg?react';
import {
  TASK_MODE_MAIN_SLOT,
  WEBUI_ICONS,
  WebUINavigationHost,
  useAppearancePart,
  useWebUIModeItems,
  useWebUISlotContext,
  type WebUIModeMenuItem,
  type WebUIStyleOverrides,
} from '../../features/webui';

const pluginTaskStyles: WebUIStyleOverrides = {
  Button: {
    unstyled: true,
    className: 'conversation-sidebar__new min-w-0 disabled:cursor-not-allowed disabled:opacity-50',
    activeClassName: 'is-active',
    icon: <ClipboardList aria-hidden />,
    iconClassName: 'flex shrink-0 items-center justify-center',
    labelClassName: 'min-w-0 truncate',
  },
  Box: { unstyled: true, className: 'flex min-w-0 flex-col gap-2' },
};

function renderPluginModeIcon(name?: string) {
  const Icon = name && Object.prototype.hasOwnProperty.call(WEBUI_ICONS, name) ? WEBUI_ICONS[name] : undefined;
  return Icon ? <Icon size={17} aria-hidden="true" /> : <Workflow size={17} aria-hidden="true" />;
}

const UNREAD_KEY = 'jiuwenswarm_session_unread';
const RELATIVE_TIME_REFRESH_MS = 60_000;
const ACP_SESSION_REFRESH_MS = 10_000;

export type NewConversationOptions = {
  preserveProject?: boolean;
  project?: Pick<ProjectInfo, 'project_id' | 'project_dir'>;
  /** 进入新对话时预填到输入框的文本（例如"通过聊天创建定时任务"引导语），见 App.tsx enterNewConversation */
  initialInputValue?: string;
  /** 进入新对话时一次性预选的技能，随首条消息迁移到真实会话。 */
  initialSelectedSkills?: string[];
  /** 扩展详情页"使用"按钮跳转——进入新对话时顺带打开这些插件/MCP 的会话内启用开关，
   * 见 App.tsx enterNewConversation。 */
  initialEnabledPlugins?: string[];
  initialEnabledMcps?: string[];
  /** 专家团「通过聊天创建」入口使用 4.9 高保真欢迎态。 */
  welcomeVariant?: 'group-create';
  /**
   * 强制新会话进入指定模式，覆盖"继承当前活动会话模式"的默认行为，也覆盖未发送的临时新会话
   * 草稿里残留的模式。用于扩展页"使用插件/使用 MCP/试试这样用"这类入口——插件/MCP 不支持
   * 集群模式，跳转会话时必须回到单 agent 模式（bug003）。见 App.tsx enterNewConversation。
   */
  forceMode?: AgentMode;
  /**
   * 进入新对话时的一次性会话 metadata，随首条消息经 chat.send 发送后清除。MCP 推荐问题
   * 等场景用「prefer_mcp」把「优先使用哪个 MCP」这类后台意图透传给后端，见 App.tsx
   * enterNewConversation / onUseExample。
   */
  metadata?: Record<string, unknown>;
  /**
   * 删除/归档当前活动会话后进入新对话时置位：不把已删除会话带入 previous_session_id，
   * 并由路由 replace 到 /chat/new，避免浏览器后退回到已删除会话。
   */
  clearPreviousSession?: boolean;
};

function isDefaultProject(project: ProjectInfo): boolean {
  return project.is_default || project.project_id === 'default' || project.project_id === 'default_code';
}

interface ConversationSidebarProps {
  activeSessionId: string | null;
  /** Keep activeSessionId for lifecycle actions but hide its selected style in the list. */
  hideActiveSessionSelection?: boolean;
  revealSessionId?: string | null;
  onSessionRevealed?: (sessionId: string) => void;
  onNew: (options?: NewConversationOptions) => void;
  onSelect: (session: Session) => void;
  onSelectDesignSession?: (project: ProjectInfo, sessionId: string) => void;
  activeDesignSessionId?: string;
  /** 主区域正在显示设计画布；workMode 持久化且不随路由切回，不能用它判断用户在看哪个会话 */
  designCanvasOpen?: boolean;
  /** 项目软删除成功后回调；上层可按 workMode 决定是否需要路由回退等 */
  onProjectRemoved?: (projectId: string, workMode: WorkMode) => void;
  /** 跳转到"定时任务"主面板；该入口原来在最左侧图标栏，现移到工作小窗口的"新建任务"下方 */
  onOpenCron: () => void;
  /** 当前是否正停留在定时任务面板，用于给下面这个入口按钮加选中态 */
  isCronActive: boolean;
  /** 侧边栏是否收起 */
  collapsed?: boolean;
  /** 小屏下侧边栏脱离文档流浮动 */
  floating?: boolean;
  /** 切换侧边栏收起/展开 */
  onToggleCollapse?: () => void;
  /** 隐藏模式行内的收起按钮（例如设计画布页把按钮挪到顶栏） */
  hideCollapseButton?: boolean;
  /** 收起态 hover 图标触发的临时展开（peek）：以悬浮层显示但不带蒙层，指针移开即收起 */
  peek?: boolean;
  /** peek 保活/收起用：面板根的鼠标进出（进入取消排程收起，移出排程收起） */
  onMouseEnter?: () => void;
  onMouseLeave?: () => void;
  /** 自定义模式主页面内点击“新建任务”：重载插件页面而不是离开当前模式 */
  onRestartPluginPage?: () => void;
}

interface ConversationListItemProps {
  session: Session;
  onReveal?: (sessionId: string) => void;
  runtime?: ChatRuntime;
  active: boolean;
  nested: boolean;
  unread: boolean;
  now: number;
  onSelect: () => void;
  menuScope?: 'project' | 'conversation';
  activeSessionId: string | null;
  onLeaveActiveSession: () => void;
}

export function getProcessingTransitions(
  previous: Record<string, boolean>,
  sessions: Session[],
  runtimes: Record<string, ChatRuntime>,
  activeSessionId: string | null,
): { snapshot: Record<string, boolean>; completedInBackground: string[] } {
  const snapshot: Record<string, boolean> = {};
  const completedInBackground: string[] = [];
  for (const session of sessions) {
    const sessionId = session.session_id;
    const processing = runtimes[sessionId]?.isProcessing ?? session.is_processing === true;
    snapshot[sessionId] = processing;
    if (previous[sessionId] && !processing && sessionId !== activeSessionId) {
      completedInBackground.push(sessionId);
    }
  }
  return { snapshot, completedInBackground };
}

function getSessionTitle(session: Session, fallback: string): string {
  const raw = session.display_title?.trim() || session.title?.trim() || fallback;
  return toDisplaySessionTitle(raw) || fallback;
}

function loadUnreadSessions(): Set<string> {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(UNREAD_KEY) || '[]');
    if (!Array.isArray(value)) return new Set();
    return new Set(value.filter((id): id is string => typeof id === 'string'));
  } catch {
    return new Set();
  }
}

function ConversationListItem({
  session,
  onReveal,
  runtime,
  active,
  nested,
  unread,
  now,
  onSelect,
  menuScope = 'conversation',
  activeSessionId,
  onLeaveActiveSession,
}: ConversationListItemProps) {
  const { t, i18n } = useTranslation();
  const itemRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!onReveal) return;
    itemRef.current?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
    onReveal(session.session_id);
  }, [onReveal, session.session_id]);
  const [menuOpen, setMenuOpen] = useState(false);
  const { tooltip: itemTooltip, handlers: itemTooltipHandlers } = useAdaptiveTooltip();
  const { tooltip: truncationTooltip, handlers: truncationTooltipHandlers } = useAdaptiveTooltip({
    anchorRef: itemRef,
    offsetY: 2,
    align: 'left',
  });
  const title = getSessionTitle(session, t('multiSession.untitled'));
  const titleTooltipHandlers = {
    onMouseEnter: (event: React.MouseEvent<HTMLSpanElement>) => {
      const el = event.currentTarget;
      el.setAttribute('data-tooltip', el.scrollWidth > el.clientWidth ? title : '');
      truncationTooltipHandlers.onMouseEnter(event);
    },
    onMouseLeave: (event: React.MouseEvent<HTMLSpanElement>) => {
      event.currentTarget.setAttribute('data-tooltip', '');
      truncationTooltipHandlers.onMouseLeave();
    },
    onFocus: (event: React.FocusEvent<HTMLSpanElement>) => {
      const el = event.currentTarget;
      el.setAttribute('data-tooltip', el.scrollWidth > el.clientWidth ? title : '');
      truncationTooltipHandlers.onFocus(event);
    },
    onBlur: (event: React.FocusEvent<HTMLSpanElement>) => {
      event.currentTarget.setAttribute('data-tooltip', '');
      truncationTooltipHandlers.onBlur();
    },
  };
  const sessionProcessing = session.is_processing === true;
  const processing = isSessionProcessing(runtime, sessionProcessing);
  const errorMessage = getSessionErrorMessage(runtime, sessionProcessing, session);
  const indicator = getSessionIndicator(runtime, unread, sessionProcessing, Boolean(errorMessage));

  let status: React.ReactNode;
  if (indicator === 'waiting') {
    status = (
      <span
        className="conversation-list-item__status-waiting"
        title={getTaskStatusLabel(indicator, t)}
        data-testid="multi-session-conversation-list-item-status-waiting"
      >
        <span>{t('multiSession.status.waiting')}</span>
      </span>
    );
  } else if (indicator === 'processing') {
    status = (
      <span
        title={getTaskStatusLabel(indicator, t)}
        data-testid="multi-session-conversation-list-item-status-processing"
      >
        <LoadingSpinner />
      </span>
    );
  } else if (indicator === 'unread') {
    status = (
      <span
        className="conversation-list-item__status-dot"
        title={t('multiSession.completedUnread')}
        aria-hidden="true"
        data-testid="multi-session-conversation-list-item-status-unread"
      />
    );
  } else if (indicator === 'error') {
    status = (
      <span
        title={errorMessage ?? getTaskStatusLabel(indicator, t)}
        data-testid="multi-session-conversation-list-item-status-error"
      >
        <CircleAlert className="conversation-list-item__status-error" size={14} strokeWidth={1.8} aria-hidden="true" />
      </span>
    );
  } else {
    status = (
      <span
        className="conversation-list-item__status-read"
        title={getTaskStatusLabel(indicator, t)}
        data-testid="multi-session-conversation-list-item-status-read"
      >
        <span>{formatSessionTime(getSessionActivityAt(session), now, i18n.language, t)}</span>
      </span>
    );
  }

  return (
    <div
      ref={itemRef}
      className={`conversation-list-item conversation-sidebar__row-el${active ? ' is-active' : ''}${menuOpen ? ' is-menu-open' : ''}${nested ? ' conversation-list-item--nested' : ''}`}
      data-testid="multi-session-conversation-list-item"
      data-variant={session.session_id}
    >
      <button
        type="button"
        className="conversation-list-item__main"
        onClick={onSelect}
        data-testid="multi-session-conversation-list-item-main"
      >
        <ConversationDecoration position="prefix" session={session} processing={processing} />
        <span
          className="conversation-list-item__title"
          data-testid="multi-session-conversation-list-item-title"
          data-tooltip=""
          {...titleTooltipHandlers}
        >
          {title}
        </span>
        <ConversationDecoration position="suffix" session={session} processing={processing} />
        {session.npc_session && (
          <span className="shrink-0 text-xs text-text-muted" data-testid="multi-session-conversation-list-item-npc">
            {t('chat.npcSessionLabel')}
          </span>
        )}
        <span
          className="conversation-list-item__meta"
          data-testid="multi-session-conversation-list-item-status"
          data-variant={indicator}
        >
          {status}
        </span>
      </button>
      {session.type !== 'group_chat' && <SidebarMenu
        type="session"
        session={session}
        scope={menuScope}
        activeSessionId={activeSessionId}
        onLeaveActiveSession={onLeaveActiveSession}
        onOpenChange={setMenuOpen}
        triggerTooltipHandlers={itemTooltipHandlers}
      />}
      <button
        type="button"
        className="conversation-list-item__pin-action"
        onClick={(event) => {
          event.stopPropagation();
          void toggleSessionPin(session, t);
        }}
        aria-label={
          session.pinned ? t('multiSession.project.unpinConversation') : t('multiSession.project.pinConversation')
        }
        data-tooltip={
          session.pinned ? t('multiSession.project.unpinConversation') : t('multiSession.project.pinConversation')
        }
        data-testid="multi-session-conversation-list-item-pin"
        {...itemTooltipHandlers}
      >
        {session.pinned ? <UnpinIcon aria-hidden /> : <PinIcon aria-hidden />}
      </button>
      {itemTooltip}
      {truncationTooltip}
    </div>
  );
}

function ProjectEntityRow({
  project,
  title,
  path,
  isExpanded,
  hasUnreadCronResult = false,
  archiveSessionsDisabled,
  onToggle,
  onNew,
  newLabel,
  onRemoved,
}: {
  project: ProjectInfo;
  title: string;
  path?: string;
  isExpanded: boolean;
  hasUnreadCronResult?: boolean;
  archiveSessionsDisabled: boolean;
  onToggle: () => void;
  onNew: () => void;
  newLabel?: string;
  onRemoved?: (projectId: string) => void;
}) {
  const { t } = useTranslation();
  const mainRef = useRef<HTMLButtonElement>(null);
  const tooltipId = useId();
  const [menuOpen, setMenuOpen] = useState(false);
  const { tooltip: rowTooltip, handlers: rowTooltipHandlers } = useAdaptiveTooltip({ align: 'left' });
  const [tooltipPos, setTooltipPos] = useState<{ left: number; top: number } | null>(null);
  // 分别跟踪 hover 与 focus 状态：任一活跃即保持 tooltip，避免 mouseleave/blur 互相误清
  const hoverRef = useRef(false);
  const focusRef = useRef(false);

  const showTooltip = (source: 'hover' | 'focus') => {
    if (source === 'hover') hoverRef.current = true;
    else focusRef.current = true;
    if (!path || !mainRef.current) return;
    const rect = mainRef.current.getBoundingClientRect();
    setTooltipPos({ left: rect.left, top: rect.bottom + 6 });
  };

  const hideTooltip = (source: 'hover' | 'focus') => {
    if (source === 'hover') hoverRef.current = false;
    else focusRef.current = false;
    if (hoverRef.current || focusRef.current) return;
    setTooltipPos(null);
  };

  return (
    <div
      className={`conversation-entity-row conversation-sidebar__row-el${menuOpen ? ' is-menu-open' : ''}`}
      data-testid="multi-session-project-row"
      data-variant={project.project_id}
    >
      <button
        type="button"
        ref={mainRef}
        className="conversation-entity-row__main"
        onClick={(event) => {
          onToggle();
          // 鼠标点击（detail>0）展开/收起后立即收起路径提示，避免浮层残留；键盘触发的点击保留 focus 提示
          if (event.detail > 0) {
            hoverRef.current = false;
            setTooltipPos(null);
          }
        }}
        title={path ? undefined : title}
        aria-describedby={path ? tooltipId : undefined}
        onMouseEnter={() => showTooltip('hover')}
        onMouseLeave={() => hideTooltip('hover')}
        onFocus={() => {
          // 仅键盘导航（:focus-visible）显示 focus 提示；鼠标点击也会触发 focus，
          // 若不区分会导致点击后 focusRef 残留为 true，鼠标移出时 tooltip 无法消失
          if (mainRef.current?.matches(':focus-visible')) showTooltip('focus');
        }}
        onBlur={() => hideTooltip('focus')}
        data-testid="multi-session-project-row-main"
      >
        <span className="conversation-entity-row__icon">
          {isExpanded ? <FolderFoldIcon aria-hidden /> : <FolderIcon aria-hidden />}
        </span>
        <span className="conversation-entity-row__text">
          <span className="conversation-entity-row__title" data-testid="multi-session-project-row-title">
            {title}
          </span>
        </span>
        {hasUnreadCronResult ? (
          <span
            className="conversation-list-item__status-dot"
            aria-hidden="true"
            data-testid="multi-session-project-row-cron-unread"
          />
        ) : null}
        {isExpanded ? (
          <CollapseIcon className="conversation-entity-row__chevron" aria-hidden />
        ) : (
          <ArrowRightIcon className="conversation-entity-row__chevron" aria-hidden />
        )}
      </button>
      <button
        type="button"
        className="conversation-entity-row__plus"
        onClick={(event) => {
          event.stopPropagation();
          onNew();
        }}
        aria-label={newLabel || t('multiSession.project.newConversation')}
        data-tooltip={newLabel || t('multiSession.project.newConversation')}
        data-testid="multi-session-project-row-new-conversation"
        {...rowTooltipHandlers}
      >
        <PlusIcon aria-hidden />
      </button>
      <SidebarMenu
        type="project"
        project={project}
        archiveSessionsDisabled={archiveSessionsDisabled}
        onRemoved={onRemoved}
        onOpenChange={setMenuOpen}
        triggerTooltipHandlers={rowTooltipHandlers}
      />
      {tooltipPos && path
        ? createPortal(
            <ProjectPathTooltip id={tooltipId} title={title} path={path} anchor={tooltipPos} mainRef={mainRef} />,
            document.body,
          )
        : null}
      {rowTooltip}
    </div>
  );
}

function ProjectPathTooltip({
  id,
  title,
  path,
  anchor,
  mainRef,
}: {
  id: string;
  title: string;
  path: string;
  anchor: { left: number; top: number };
  mainRef: React.RefObject<HTMLButtonElement | null>;
}) {
  const tipRef = useRef<HTMLDivElement>(null);
  const [placed, setPlaced] = useState<{ left: number; top: number } | null>(null);

  useLayoutEffect(() => {
    const tip = tipRef.current;
    const main = mainRef.current;
    if (!tip || !main) return;
    const reposition = () => {
      const tipRect = tip.getBoundingClientRect();
      const mainRect = main.getBoundingClientRect();
      const margin = 6;
      let top = mainRect.bottom + margin;
      // 下方空间不足则翻转到上方
      if (top + tipRect.height > window.innerHeight) {
        top = mainRect.top - tipRect.height - margin;
      }
      let left = mainRect.left;
      // 右侧溢出则向左收
      if (left + tipRect.width > window.innerWidth - margin) {
        left = Math.max(margin, window.innerWidth - tipRect.width - margin);
      }
      setPlaced({ left, top });
    };
    reposition();
    // 滚动/缩放/列表重排时按钮位置会变，需重算定位
    window.addEventListener('scroll', reposition, true);
    window.addEventListener('resize', reposition);
    return () => {
      window.removeEventListener('scroll', reposition, true);
      window.removeEventListener('resize', reposition);
    };
  }, [mainRef]);

  return (
    <div
      ref={tipRef}
      id={id}
      className="project-path-tooltip"
      role="tooltip"
      data-testid="multi-session-project-path-tooltip"
      style={{
        position: 'fixed',
        left: placed ? placed.left : anchor.left,
        top: placed ? placed.top : anchor.top,
        opacity: placed ? 1 : 0,
      }}
    >
      <div className="project-path-tooltip__row">
        <FolderIcon className="project-path-tooltip__icon" aria-hidden />
        <span className="project-path-tooltip__name" data-testid="multi-session-project-path-tooltip-name">
          {title}
        </span>
      </div>
      <div className="project-path-tooltip__divider" />
      <div className="project-path-tooltip__row project-path-tooltip__row--muted">
        <FolderIcon className="project-path-tooltip__icon project-path-tooltip__icon--muted" aria-hidden />
        <span className="project-path-tooltip__path" dir="ltr" data-testid="multi-session-project-path-tooltip-path">
          {path}
        </span>
      </div>
    </div>
  );
}

function ProjectCreateDialog({
  error,
  onCancel,
  onSubmit,
}: {
  error?: string | null;
  onCancel: () => void;
  onSubmit: (name: string, projectDir: string, additionalDirs: string[]) => void;
}) {
  const { t } = useTranslation();
  const [name, setName] = useState('');
  const [projectDir, setProjectDir] = useState('');
  const [additionalDirs, setAdditionalDirs] = useState<string[]>([]);
  const projectName = name.trim();
  const canSubmit = Boolean(projectName);

  return (
    <div
      className="conversation-path-dialog-backdrop"
      role="presentation"
      data-testid="multi-session-project-create-dialog-backdrop"
    >
      <form
        className="conversation-path-dialog project-editor"
        data-testid="multi-session-project-create-dialog"
        onSubmit={(event) => {
          event.preventDefault();
          if (canSubmit) {
            onSubmit(projectName, projectDir.trim(), additionalDirs.filter((path) => path.trim()));
          }
        }}
      >
        <button
          type="button"
          className="conversation-path-dialog__close"
          aria-label={t('common.close')}
          onClick={onCancel}
          data-testid="multi-session-project-create-dialog-close"
        >
          <CloseIcon aria-hidden className="text-text-meta" />
        </button>
        <div
          className="conversation-path-dialog__title"
          data-testid="multi-session-project-create-dialog-title"
        >
          {t('multiSession.project.createBlank')}
        </div>
        <ProjectNameField id="multi-session-project-create-dialog-name"
          className="conversation-path-dialog__input"
          data-testid="multi-session-project-create-dialog-name"
          value={name}
          onChange={(event) => setName(event.target.value)}
          placeholder={t('multiSession.project.namePlaceholder')}
          autoFocus
        />
        <ProjectDirectoryList primary={projectDir} onPrimaryChange={setProjectDir}
          primaryTestId="multi-session-project-create-dialog-path"
          directories={additionalDirs} onChange={setAdditionalDirs} />
        {error ? (
          <div className="conversation-path-dialog__error" data-testid="multi-session-project-create-dialog-error">
            {error}
          </div>
        ) : null}
        <div className="conversation-path-dialog__actions" data-testid="multi-session-project-create-dialog-actions">
          <button type="button" onClick={onCancel} data-testid="multi-session-project-create-dialog-cancel">
            {t('multiSession.project.cancel')}
          </button>
          <button type="submit" disabled={!canSubmit} data-testid="multi-session-project-create-dialog-confirm">
            {t('multiSession.project.createBlank')}
          </button>
        </div>
      </form>
    </div>
  );
}

function CronJobRow({
  job,
  cronExpanded,
  isCronUnread,
  onRowClick,
}: {
  job: SidebarCronJob;
  cronExpanded: boolean;
  isCronUnread: boolean;
  onRowClick: () => void;
}) {
  const rowRef = useRef<HTMLDivElement>(null);
  const { tooltip, handlers } = useAdaptiveTooltip({ anchorRef: rowRef, offsetY: 2, align: 'left' });
  const nameTooltipHandlers = {
    onMouseEnter: (event: React.MouseEvent<HTMLSpanElement>) => {
      const el = event.currentTarget;
      el.setAttribute('data-tooltip', el.scrollWidth > el.clientWidth ? job.name : '');
      handlers.onMouseEnter(event);
    },
    onMouseLeave: (event: React.MouseEvent<HTMLSpanElement>) => {
      event.currentTarget.setAttribute('data-tooltip', '');
      handlers.onMouseLeave();
    },
    onFocus: (event: React.FocusEvent<HTMLSpanElement>) => {
      const el = event.currentTarget;
      el.setAttribute('data-tooltip', el.scrollWidth > el.clientWidth ? job.name : '');
      handlers.onFocus(event);
    },
    onBlur: (event: React.FocusEvent<HTMLSpanElement>) => {
      event.currentTarget.setAttribute('data-tooltip', '');
      handlers.onBlur();
    },
  };
  return (
    <>
      <div
        ref={rowRef}
        className={`conversation-sidebar__cron-row conversation-sidebar__row-el${cronExpanded ? ' is-expanded' : ''}`}
        onClick={onRowClick}
        data-testid="multi-session-cron-job-row"
        data-variant={job.id}
      >
        <CronIcon className="conversation-sidebar__cron-row-icon" aria-hidden />
        <span
          className="conversation-sidebar__cron-row-name"
          data-tooltip=""
          data-testid="multi-session-cron-job-row-name"
          {...nameTooltipHandlers}
        >
          {job.name}
        </span>
        {isCronUnread && (
          <span
            className="conversation-list-item__status-dot"
            aria-hidden="true"
            data-testid="multi-session-cron-job-row-unread"
          />
        )}
        {cronExpanded ? (
          <CollapseIcon className="conversation-sidebar__cron-row-chevron" aria-hidden />
        ) : (
          <ArrowRightIcon className="conversation-sidebar__cron-row-chevron" aria-hidden />
        )}
      </div>
      {tooltip}
    </>
  );
}

export function ConversationSidebar({
  activeSessionId,
  hideActiveSessionSelection = false,
  revealSessionId,
  onSessionRevealed,
  onNew,
  onSelect,
  onOpenCron,
  onSelectDesignSession,
  activeDesignSessionId,
  designCanvasOpen = false,
  onProjectRemoved,
  isCronActive,
  collapsed = false,
  floating = false,
  onToggleCollapse,
  hideCollapseButton = false,
  peek = false,
  onMouseEnter,
  onMouseLeave,
  onRestartPluginPage,
}: ConversationSidebarProps) {
  const { t } = useTranslation();
  const sidebarStyle = useAppearancePart('colors')?.surfaces?.sidebar;
  const enterprise = isEnterprise();
  const { tooltip: conversationsTooltip, handlers: conversationsTooltipHandlers } = useAdaptiveTooltip();
  const { tooltip: newProjectTooltip, handlers: newProjectTooltipHandlers } = useAdaptiveTooltip({ align: 'left' });
  const runtimes = useChatStore((state) => state.runtimes);
  const [relativeTimeNow, setRelativeTimeNow] = useState(Date.now);
  const [unreadSessions, setUnreadSessions] = useState(loadUnreadSessions);
  const [pathDialogOpen, setPathDialogOpen] = useState(false);
  const [pathDialogError, setPathDialogError] = useState<string | null>(null);
  const [workModeMenuOpen, setWorkModeMenuOpen] = useState(false);
  const workModeMenuRef = useRef<HTMLDivElement>(null);
  const previousProcessing = useRef<Record<string, boolean>>({});

  const leaveActiveSession = () => onNew({ clearPreviousSession: true });

  useEffect(() => {
    if (!pathDialogError || pathDialogOpen) return;
    const timeoutId = window.setTimeout(() => setPathDialogError(null), 3000);
    return () => window.clearTimeout(timeoutId);
  }, [pathDialogError, pathDialogOpen]);

  const {
    workMode,
    projects,
    projectSessions,
    projectSessionTotals,
    sessionVisibility,
    pinnedSessions,
    expandedProjectIds,
    setSelectedProject,
    toggleProjectExpanded,
    createProject,
    loadProjectSessions,
    showMoreSessions,
    collapseSessions,
    setWorkMode,
  } = useWorkspaceStore();

  useEffect(() => {
    if (!workModeMenuOpen) return;
    const close = (event: MouseEvent) => {
      if (!workModeMenuRef.current?.contains(event.target as Node)) setWorkModeMenuOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setWorkModeMenuOpen(false);
    };
    document.addEventListener('mousedown', close);
    document.addEventListener('keydown', closeOnEscape);
    return () => {
      document.removeEventListener('mousedown', close);
      document.removeEventListener('keydown', closeOnEscape);
    };
  }, [workModeMenuOpen]);

  const acpEnabled = useAcpSessionStore((s) => s.enabled);
  const acpViewActive = useAcpSessionStore((s) => s.active);
  const acpSessions = useAcpSessionStore((s) => s.sessions);
  const acpSessionTotal = useAcpSessionStore((s) => s.total);
  const acpSessionsRequested = useAcpSessionStore((s) => s.requested);
  const acpSessionsLoading = useAcpSessionStore((s) => s.loading);
  const acpSessionsError = useAcpSessionStore((s) => s.error);
  const setAcpViewActive = useAcpSessionStore((s) => s.setActive);
  const loadAcpSessions = useAcpSessionStore((s) => s.load);
  const loadMoreAcpSessions = useAcpSessionStore((s) => s.loadMore);
  const {
    activePage,
    onOpenPage,
    onOpenNativeChat,
    onClosePage,
    selectedMode: selectedPluginMode,
    onSelectMode,
  } = useWebUISlotContext();
  const {
    items: pluginModeItems,
    activateItem: activatePluginModeItem,
  } = useWebUIModeItems({ enabled: !enterprise });

  const activePagePluginModeItem = useMemo(
    () => (
      !enterprise && activePage?.slotId === TASK_MODE_MAIN_SLOT
        ? pluginModeItems.find(
          (item) =>
            item.target.sessionId === activePage.sessionId &&
            item.target.packageId === activePage.packageId &&
            item.target.instanceKey === activePage.instanceKey,
        ) ?? null
        : null
    ),
    [enterprise, activePage, pluginModeItems],
  );
  const selectedPluginModeItem = useMemo(
    () => (
      !enterprise && selectedPluginMode
        ? pluginModeItems.find(
          (item) =>
            item.target.sessionId === selectedPluginMode.sessionId &&
            item.target.packageId === selectedPluginMode.packageId &&
            item.target.instanceKey === selectedPluginMode.instanceKey,
        ) ?? null
        : null
    ),
    [enterprise, selectedPluginMode, pluginModeItems],
  );
  const activePluginModeItem = selectedPluginModeItem ?? activePagePluginModeItem;
  const pluginModeActive = activePluginModeItem !== null;
  const pluginPageActive = activePage?.slotId === TASK_MODE_MAIN_SLOT;
  const pluginPageTargetKey = pluginPageActive
    ? `${activePage.sessionId}|${activePage.packageId}|${activePage.instanceKey}`
    : null;
  const matchedPluginPageTargetRef = useRef<string | null>(null);
  const selectedPluginModeKey = !enterprise && selectedPluginMode
    ? `${selectedPluginMode.sessionId}|${selectedPluginMode.packageId}|${selectedPluginMode.instanceKey}`
    : null;
  const matchedSelectedPluginModeRef = useRef<string | null>(null);

  const handleNewTask = () => {
    setSelectedProject(null);
    if (pluginPageActive) {
      onRestartPluginPage?.();
      return;
    }
    onNew();
  };

  const handleOpenCron = () => {
    if (pluginPageActive) {
      onRestartPluginPage?.();
      return;
    }
    onOpenCron();
  };

  useEffect(() => {
    if (enterprise || peek || !pluginPageTargetKey) {
      matchedPluginPageTargetRef.current = null;
      return;
    }
    if (activePagePluginModeItem) {
      matchedPluginPageTargetRef.current = pluginPageTargetKey;
      return;
    }
    if (matchedPluginPageTargetRef.current !== pluginPageTargetKey) return;
    matchedPluginPageTargetRef.current = null;
    onClosePage?.();
  }, [enterprise, peek, pluginPageTargetKey, activePagePluginModeItem, onClosePage]);

  useEffect(() => {
    if (enterprise || peek || !selectedPluginModeKey) {
      matchedSelectedPluginModeRef.current = null;
      return;
    }
    if (selectedPluginModeItem) {
      matchedSelectedPluginModeRef.current = selectedPluginModeKey;
      return;
    }
    if (matchedSelectedPluginModeRef.current !== selectedPluginModeKey) return;
    matchedSelectedPluginModeRef.current = null;
    onSelectMode?.(null);
  }, [enterprise, peek, selectedPluginModeKey, selectedPluginModeItem, onSelectMode]);

  // ACP 视图只在个人版提供：企业版没有模式切换菜单
  const showAcpEntry = !enterprise && acpEnabled;
  const acpView = showAcpEntry && acpViewActive;
  // 菜单选中项：插件自定义模式与内置模式 / ACP 互斥单选
  const selectedMode: WorkMode | 'acp' | 'plugin' = pluginModeActive ? 'plugin' : acpView ? 'acp' : workMode;

  const switchWorkMode = async (nextMode: WorkMode) => {
    setWorkModeMenuOpen(false);
    if (enterprise && nextMode !== 'work') return;
    if (acpViewActive) setAcpViewActive(false);
    onSelectMode?.(null);
    if (nextMode === workMode) {
      if (pluginPageActive || selectedPluginModeItem) {
        if (pluginPageActive) onClosePage?.();
        onNew();
      }
      return;
    }
    // setWorkMode applies the new mode synchronously and then refreshes the project list.
    // Entering the new conversation before that refresh resolves keeps a slow project.list
    // response from navigating the user back to the welcome page after they already started.
    const switching = setWorkMode(nextMode);
    if (pluginPageActive) onClosePage?.();
    onNew();
    await switching;
  };

  const openAcpView = () => {
    setWorkModeMenuOpen(false);
    if (!showAcpEntry) return;
    onSelectMode?.(null);
    if (!acpView) setAcpViewActive(true);
    if (pluginPageActive) {
      onClosePage?.();
      onNew();
    }
  };

  const selectPluginMode = (item: WebUIModeMenuItem) => {
    if (item.disabled) return;
    setWorkModeMenuOpen(false);
    if (item.openPage) {
      const opened = onOpenPage?.({ ...item.target, slotId: TASK_MODE_MAIN_SLOT });
      if (opened === false) return;
      if (acpViewActive) setAcpViewActive(false);
      activatePluginModeItem(item);
      onSelectMode?.(null);
      return;
    }
    if (onOpenNativeChat?.() === false) return;
    if (acpViewActive) setAcpViewActive(false);
    activatePluginModeItem(item);
    onSelectMode?.({
      sessionId: item.target.sessionId,
      packageId: item.target.packageId,
      instanceKey: item.target.instanceKey,
    });
    if (activePage) onClosePage?.();
  };

  useEffect(() => {
    if (enterprise && workMode !== 'work') void setWorkMode('work');
  }, [enterprise, workMode, setWorkMode]);

  // ACP 会话由外部客户端创建，web 收不到推送：进入视图时加载，之后可见期间轮询刷新。
  // peek 实例复用共享 store，不重复拉取。
  useEffect(() => {
    if (peek || !acpView) return;
    void loadAcpSessions();
    const reload = () => {
      if (document.visibilityState === 'visible') void loadAcpSessions();
    };
    const intervalId = window.setInterval(reload, ACP_SESSION_REFRESH_MS);
    document.addEventListener('visibilitychange', reload);
    return () => {
      window.clearInterval(intervalId);
      document.removeEventListener('visibilitychange', reload);
    };
  }, [peek, acpView, loadAcpSessions]);

  const cronJobs = useCronStore((s) => s.jobs);
  const loadCronJobs = useCronStore((s) => s.loadJobs);
  const expandedCronGroups = useCronStore((s) => s.expandedCronGroups);
  const toggleCronGroup = useCronStore((s) => s.toggleCronGroup);
  const cronSessions = useCronStore((s) => s.cronSessions);
  const cronSessionsLoading = useCronStore((s) => s.cronSessionsLoading);
  const loadCronSessions = useCronStore((s) => s.loadCronSessions);
  const unreadCronJobs = useCronStore((s) => s.unreadCronJobs);
  const clearCronJobUnread = useCronStore((s) => s.clearCronJobUnread);

  // peek（hover 预览）实例不重复拉取：数据来自共享 store，内联实例负责加载
  useEffect(() => {
    if (peek) return;
    void loadCronJobs();
  }, [peek, loadCronJobs]);

  // 企业 HTTP：轻量轮询 list，只为发现 active_session_id（到点跑起来），
  // 再交给后台 live；不在这里根据 last_session_id 标未读。
  useEffect(() => {
    if (peek || !shouldDiscoverCronActiveSessions()) return;
    const reload = () => {
      void loadCronJobs();
    };
    const intervalId = window.setInterval(reload, 5000);
    const onVisibilityChange = () => {
      if (document.visibilityState === 'visible') reload();
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      window.clearInterval(intervalId);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [peek, loadCronJobs]);

  // 监听 agent 工具调用结果：当 cron 相关工具执行后刷新侧边栏定时任务
  // peek 实例不订阅：hover 短暂挂载，避免每次进出重复订阅/退订
  useEffect(() => {
    if (peek) return;
    const CRON_TOOL_PREFIX = 'cron_';
    const unsubscribe = webClient.on('chat.tool_result', (event) => {
      const payload = event.payload as Record<string, unknown>;
      const inner = (payload?.tool_result as Record<string, unknown>) ?? payload;
      const toolName = String(inner?.tool_name ?? inner?.name ?? '');
      if (toolName === 'cron' || toolName.startsWith(CRON_TOOL_PREFIX)) {
        void loadCronJobs();
      }
    });
    return unsubscribe;
  }, [peek, loadCronJobs]);

  // 按项目归属定时任务
  const jobsByProject = useMemo(() => {
    const map = new Map<string, SidebarCronJob[]>();
    for (const project of projects) {
      const jobs = filterJobsForProject(cronJobs, project.project_id);
      if (jobs.length > 0) map.set(project.project_id, jobs);
    }
    return map;
  }, [cronJobs, projects]);

  useEffect(() => {
    const timer = window.setInterval(() => setRelativeTimeNow(Date.now()), RELATIVE_TIME_REFRESH_MS);
    return () => window.clearInterval(timer);
  }, []);

  const viewedSessionId = getViewedSessionId(designCanvasOpen, activeSessionId, activeDesignSessionId);

  useEffect(() => {
    if (!viewedSessionId) return;
    setUnreadSessions((current) => {
      if (!current.has(viewedSessionId)) return current;
      const next = new Set(current);
      next.delete(viewedSessionId);
      return next;
    });
  }, [viewedSessionId]);

  useEffect(() => {
    localStorage.setItem(UNREAD_KEY, JSON.stringify([...unreadSessions]));
  }, [unreadSessions]);

  const previousExpansion = useRef({ workMode, ids: new Set<string>() });

  useEffect(() => {
    // A list refresh replaces the expansion map even when no project was opened.
    const previous = previousExpansion.current;
    const ids = new Set<string>();
    for (const { project_id: id } of projects) {
      if (!id || !expandedProjectIds[id]) continue;
      ids.add(id);
      if (previous.workMode !== workMode || !previous.ids.has(id)) {
        void loadProjectSessions(id);
      }
    }
    previousExpansion.current = { workMode, ids };
  }, [expandedProjectIds, loadProjectSessions, projects, workMode]);

  const defaultProject = useMemo(() => projects.find(isDefaultProject), [projects]);

  const pinnedProjects = useMemo(
    () => projects.filter((project) => project.pinned && !isDefaultProject(project)),
    [projects],
  );
  const regularProjects = useMemo(
    () => projects.filter((project) => !project.pinned && !isDefaultProject(project))
      .sort((a, b) => b.created_at - a.created_at),
    [projects],
  );
  const sortedProjectSessions = useMemo(() => {
    const sorted: Record<string, Session[]> = {};
    for (const [projectId, list] of Object.entries(projectSessions)) {
      sorted[projectId] = sortSessionsForSidebar(list.filter((session) => session.type !== 'group_chat'));
    }
    return sorted;
  }, [projectSessions]);
  const conversationSessions = useMemo(() => {
    if (defaultProject) return sortedProjectSessions[defaultProject.project_id] || [];
    return [];
  }, [defaultProject, sortedProjectSessions]);
  const orderedPinnedSessions = useMemo(
    () => sortSessionsForSidebar(pinnedSessions.filter((session) => session.type !== 'group_chat')),
    [pinnedSessions],
  );
  const observedSidebarSessions = useMemo(() => {
    const byId = new Map<string, Session>();
    for (const session of orderedPinnedSessions) {
      byId.set(session.session_id, session);
    }
    for (const list of Object.values(sortedProjectSessions)) {
      for (const session of list) {
        byId.set(session.session_id, session);
      }
    }
    return Array.from(byId.values());
  }, [orderedPinnedSessions, sortedProjectSessions]);

  useEffect(() => {
    const { snapshot, completedInBackground } = getProcessingTransitions(
      previousProcessing.current,
      observedSidebarSessions,
      runtimes,
      viewedSessionId,
    );
    previousProcessing.current = snapshot;
    if (completedInBackground.length > 0) {
      setUnreadSessions((current) => new Set([...current, ...completedInBackground]));
    }
  }, [observedSidebarSessions, runtimes, viewedSessionId]);

  async function handleCreateProject(name: string, projectDir: string, additionalDirs: string[]) {
    setPathDialogError(null);
    if ([projectDir, ...additionalDirs].some((path) => path && !isLikelyAbsolutePath(path))) {
      setPathDialogError(t('multiSession.project.absolutePathError'));
      return;
    }
    try {
      await createProject(name, projectDir, additionalDirs.length ? additionalDirs : undefined);
      setPathDialogOpen(false);
    } catch (error) {
      const errorKey = projectCreateErrorKey(error);
      setPathDialogError(errorKey ? t(errorKey) : error instanceof Error ? error.message : String(error));
    }
  }

  function openCreateDialog() {
    setPathDialogError(null);
    setPathDialogOpen(true);
  }

  function openListedSession(session: Session) {
    if (acpView || workMode !== 'design') {
      onSelect(session);
      return;
    }
    const project = projects.find((item) => item.project_id === session.project_id) || defaultProject;
    if (!project || !onSelectDesignSession) {
      onSelect(session);
      return;
    }
    setSelectedProject(project.is_default ? null : project);
    onSelectDesignSession(project, session.session_id);
  }

  function renderSession(session: Session, options: { nested?: boolean; projectMenu?: boolean; projectId?: string } = {}) {
    const nested = options.nested === true;
    const projectMenu = options.projectMenu === true;
    const designActive = workMode === 'design' && activeDesignSessionId === session.session_id;
    const sessionActive = !hideActiveSessionSelection && (
      workMode === 'design' && !acpView ? designActive : activeSessionId === session.session_id
    );
    const shouldReveal = !collapsed && options.projectId === session.project_id
      && activeSessionId === session.session_id && revealSessionId === session.session_id;
    return (
      <ConversationListItem
        key={session.session_id}
        session={session}
        onReveal={shouldReveal ? onSessionRevealed : undefined}
        runtime={runtimes[session.session_id]}
        active={sessionActive}
        nested={nested}
        unread={unreadSessions.has(session.session_id)}
        now={relativeTimeNow}
        onSelect={() => openListedSession(session)}
        menuScope={projectMenu ? 'project' : 'conversation'}
        activeSessionId={viewedSessionId}
        onLeaveActiveSession={leaveActiveSession}
      />
    );
  }

  function renderCronJob(job: SidebarCronJob, projectId: string, nested = false) {
    const cronGroupId = `cron-${job.id}`;
    const cronExpanded = expandedCronGroups[cronGroupId] ?? false;
    const triggerSessions = cronSessions[job.id] || [];
    const isCronSessionsLoading = cronSessionsLoading[job.id] ?? false;
    const isCronUnread = Boolean(unreadCronJobs[job.id]);
    return (
      <div
        key={`cron-wrapper-${job.id}`}
        className={`conversation-sidebar__session-wrapper${nested ? ' conversation-sidebar__session-wrapper--nested' : ''}`}
      >
        <CronJobRow
          job={job}
          cronExpanded={cronExpanded}
          isCronUnread={isCronUnread}
          onRowClick={() => {
            toggleCronGroup(cronGroupId);
            if (isCronUnread) clearCronJobUnread(job.id);
            if (!cronExpanded) {
              void loadCronSessions(projectId, job.id);
            }
          }}
        />
        {cronExpanded ? (
          <div className="conversation-sidebar__cron-sessions" data-testid="multi-session-cron-job-sessions">
            {isCronSessionsLoading ? (
              <div
                className="conversation-sidebar__cron-sessions-loading"
                data-testid="multi-session-cron-job-sessions-loading"
              >
                {t('common.loading')}
              </div>
            ) : triggerSessions.length > 0 ? (
              triggerSessions.map((ts) => (
                <ConversationListItem
                  key={ts.session_id}
                  session={ts}
                  runtime={runtimes[ts.session_id]}
                  active={!hideActiveSessionSelection && activeSessionId === ts.session_id}
                  nested={false}
                  unread={unreadSessions.has(ts.session_id)}
                  now={relativeTimeNow}
                  onSelect={() => {
                    clearCronJobUnread(job.id);
                    onSelect(ts);
                  }}
                  menuScope="conversation"
                  activeSessionId={activeSessionId}
                  onLeaveActiveSession={leaveActiveSession}
                />
              ))
            ) : (
              <div
                className="conversation-sidebar__cron-sessions-empty"
                data-testid="multi-session-cron-job-sessions-empty"
              >
                {t('multiSession.project.noSessions')}
              </div>
            )}
          </div>
        ) : null}
      </div>
    );
  }

  function getSessionProject(session: Session): ProjectInfo | undefined {
    return findSessionProject(projects, session);
  }

  function renderSessionPagination(projectId: string, nested = false) {
    const visibleCount = sessionVisibility[projectId]?.visibleCount ?? PROJECT_SESSION_PAGE_SIZE;
    const renderedCount = projectSessions[projectId]?.length ?? 0;
    const total = projectSessionTotals[projectId] ?? projectSessions[projectId]?.length ?? 0;
    const canShowMore = total > renderedCount;
    const canCollapse = visibleCount > PROJECT_SESSION_PAGE_SIZE;

    if (!canShowMore && !canCollapse) return null;

    return (
      <div
        className={`conversation-sidebar__pagination${nested ? ' conversation-sidebar__pagination--nested' : ''}`}
        data-testid="multi-session-pagination"
      >
        {canShowMore ? (
          <button
            type="button"
            className="conversation-sidebar__pagination-button"
            onClick={() => {
              void showMoreSessions(projectId);
            }}
            data-testid="multi-session-pagination-show-more"
          >
            {t('multiSession.showMore')}
          </button>
        ) : null}
        {canCollapse ? (
          <button
            type="button"
            className="conversation-sidebar__pagination-button"
            onClick={() => {
              void collapseSessions(projectId);
            }}
            data-testid="multi-session-pagination-collapse"
          >
            {t('multiSession.collapse')}
          </button>
        ) : null}
      </div>
    );
  }

  function renderProject(project: ProjectInfo) {
    const sessionsLoaded = Object.prototype.hasOwnProperty.call(projectSessions, project.project_id);
    const sessionsForProject = sortedProjectSessions[project.project_id] || [];
    const expanded = Boolean(expandedProjectIds[project.project_id]);
    const hasUnreadCronResult = (jobsByProject.get(project.project_id) || []).some((job) =>
      Boolean(unreadCronJobs[job.id]),
    );
    // 折叠项目可能尚未加载会话列表，不能只看 sessionsForProject.length；
    // 用后端统计的会话总数兜底判断项目是否还有普通会话
    const nonPinnedSessionCount = projectSessionTotals[project.project_id] ?? project.session_count;

    const hasPinnedOrdinarySession = pinnedSessions.some((session) => {
      const belongsToProject =
        session.project_id === project.project_id || getSessionProject(session)?.project_id === project.project_id;

      const isCronSession =
        Boolean(session.cron_id) ||
        session.session_id.startsWith('cron_') ||
        session.session_id.startsWith('heartbeat_');

      return belongsToProject && !isCronSession;
    });

    const archiveSessionsDisabled = nonPinnedSessionCount === 0 && !hasPinnedOrdinarySession;

    return (
      <div
        key={project.project_id}
        className="conversation-sidebar__group"
        data-testid="multi-session-project-group"
        data-variant={project.project_id}
      >
        <ProjectEntityRow
          project={project}
          title={project.name}
          path={project.project_dir || undefined}
          isExpanded={expanded}
          hasUnreadCronResult={hasUnreadCronResult}
          archiveSessionsDisabled={archiveSessionsDisabled}
          newLabel={getProjectNewLabel(project.name, t)}
          onToggle={() => toggleProjectExpanded(project.project_id)}
          onNew={() => {
            setSelectedProject(project);
            onNew({ preserveProject: true, project });
          }}
          onRemoved={(projectId) => onProjectRemoved?.(projectId, workMode)}
        />
        {expanded ? (
          <div className="conversation-sidebar__group-list" data-testid="multi-session-project-group-list">
            {workMode !== 'design'
              ? (jobsByProject.get(project.project_id) || []).map((job) => renderCronJob(job, project.project_id, true))
              : null}
            {sessionsForProject.length > 0 ? (
              sessionsForProject.map((session) => renderSession(session, {
                nested: true, projectMenu: true, projectId: project.project_id,
              }))
            ) : sessionsLoaded &&
              (workMode === 'design' || (jobsByProject.get(project.project_id) || []).length === 0) ? (
              <div className="conversation-sidebar__empty" data-testid="multi-session-project-group-empty">
                {t('multiSession.project.noConversations')}
              </div>
            ) : null}
            {renderSessionPagination(project.project_id, true)}
          </div>
        ) : null}
      </div>
    );
  }

  function renderAcpSessions() {
    const canShowMore = acpSessionTotal > acpSessionsRequested && acpSessionsRequested < ACP_SESSION_LIMIT_MAX;
    return (
      <div
        className="conversation-sidebar__group conversation-sidebar__group--conversations"
        data-testid="multi-session-acp-group"
      >
        <div className="conversation-sidebar__section-heading" data-testid="multi-session-acp-heading">
          <span className="conversation-sidebar__label" data-testid="multi-session-acp-label">
            {t('multiSession.acp.sessions')}
          </span>
        </div>
        <div className="conversation-sidebar__group-list" data-testid="multi-session-acp-list">
          {acpSessions.length > 0 ? (
            acpSessions.map((session) => renderSession(session))
          ) : acpSessionsError ? (
            <div className="conversation-sidebar__empty" data-testid="multi-session-acp-error">
              {t('multiSession.acp.loadFailed')}
            </div>
          ) : acpSessionsLoading ? (
            <div className="conversation-sidebar__empty" data-testid="multi-session-acp-loading">
              <LoadingSpinner testId="multi-session-acp-loading-spinner" />
            </div>
          ) : (
            <div className="conversation-sidebar__empty" data-testid="multi-session-acp-empty">
              {t('multiSession.acp.empty')}
            </div>
          )}
          {canShowMore ? (
            <div className="conversation-sidebar__pagination" data-testid="multi-session-acp-pagination">
              <button
                type="button"
                className="conversation-sidebar__pagination-button"
                onClick={() => void loadMoreAcpSessions()}
                disabled={acpSessionsLoading}
                data-testid="multi-session-acp-pagination-show-more"
              >
                {t('multiSession.showMore')}
              </button>
            </div>
          ) : null}
        </div>
      </div>
    );
  }

  const hasPinnedSection = (!enterprise && pinnedProjects.length > 0) || orderedPinnedSessions.length > 0;

  // peek（hover 预览）不带蒙层：蒙层属于"固定展开"态，peek 的消失由指针移开驱动
  const showOverlay = floating && !collapsed && !peek;

  return (
    <>
      {showOverlay && (
        <div
          className="conversation-sidebar__overlay"
          data-testid="multi-session-sidebar-overlay"
          onClick={onToggleCollapse}
        />
      )}
      <aside
        style={sidebarStyle}
        className={`conversation-sidebar${floating ? ' is-floating' : ''}${collapsed ? ' is-collapsed' : ''}`}
        onMouseEnter={onMouseEnter}
        onMouseLeave={onMouseLeave}
        aria-label={t('multiSession.conversations')}
        data-testid="multi-session-sidebar"
      >
        <div className="conversation-sidebar__inner">
          <div ref={workModeMenuRef} className="conversation-sidebar__mode" data-testid="multi-session-work-mode">
            <button
              type="button"
              className="conversation-sidebar__mode-trigger"
              onClick={() => {
                if (!enterprise) setWorkModeMenuOpen((open) => !open);
              }}
              aria-haspopup={enterprise ? undefined : 'menu'}
              aria-expanded={enterprise ? undefined : workModeMenuOpen}
              style={enterprise ? { cursor: 'default' } : undefined}
              data-testid="multi-session-work-mode-trigger"
            >
              <span
                data-testid="multi-session-work-mode-label"
                data-variant={
                  enterprise
                    ? 'work'
                    : activePluginModeItem
                      ? `plugin:${activePluginModeItem.target.packageId}:${activePluginModeItem.target.instanceKey}`
                      : acpView
                        ? 'acp'
                        : workMode
                }
              >
                {activePluginModeItem
                  ? activePluginModeItem.title
                  : acpView
                    ? t('multiSession.acp.label')
                    : !enterprise && workMode === 'code'
                      ? t('codeMode.code')
                      : !enterprise && workMode === 'design'
                        ? t('nav.design')
                        : t('codeMode.work')}
              </span>
              {!enterprise && <ChevronDown size={15} className={workModeMenuOpen ? 'is-open' : ''} />}
            </button>
            {!enterprise && workModeMenuOpen ? (
              <div className="conversation-sidebar__mode-menu" role="menu" data-testid="multi-session-work-mode-menu">
                <button
                  type="button"
                  className={selectedMode === 'work' ? 'is-active' : ''}
                  onClick={() => void switchWorkMode('work')}
                  role="menuitemradio"
                  aria-checked={selectedMode === 'work'}
                  data-testid="multi-session-work-mode-menu-work"
                >
                  <Workflow size={17} />
                  <span>
                    <strong>{t('codeMode.work')}</strong>
                    <small>{t('codeMode.workDescription')}</small>
                  </span>
                  {selectedMode === 'work' ? <Check size={16} /> : null}
                </button>
                <button
                  type="button"
                  className={selectedMode === 'code' ? 'is-active' : ''}
                  onClick={() => void switchWorkMode('code')}
                  role="menuitemradio"
                  aria-checked={selectedMode === 'code'}
                  data-testid="multi-session-work-mode-menu-code"
                >
                  <Code2 size={17} />
                  <span>
                    <strong>{t('codeMode.code')}</strong>
                    <small>{t('codeMode.codeDescription')}</small>
                  </span>
                  {selectedMode === 'code' ? <Check size={16} /> : null}
                </button>
                <button
                  type="button"
                  className={selectedMode === 'design' ? 'is-active' : ''}
                  onClick={() => void switchWorkMode('design')}
                  role="menuitemradio"
                  aria-checked={selectedMode === 'design'}
                  data-testid="multi-session-work-mode-menu-design"
                >
                  <Palette size={17} />
                  <span>
                    <strong>{t('nav.design')}</strong>
                    <small>{t('designer.subtitle')}</small>
                  </span>
                  {selectedMode === 'design' ? <Check size={16} /> : null}
                </button>
                {showAcpEntry && (
                  <button
                    type="button"
                    className={selectedMode === 'acp' ? 'is-active' : ''}
                    onClick={openAcpView}
                    role="menuitemradio"
                    aria-checked={selectedMode === 'acp'}
                    data-testid="multi-session-work-mode-menu-acp"
                  >
                    <Cable size={17} />
                    <span>
                      <strong>{t('multiSession.acp.label')}</strong>
                      <small>{t('multiSession.acp.description')}</small>
                    </span>
                    {selectedMode === 'acp' ? <Check size={16} /> : null}
                  </button>
                )}
                {pluginModeItems.map((item) => {
                  const isActive = activePluginModeItem?.key === item.key;
                  return (
                    <button
                      key={item.key}
                      type="button"
                      className={isActive ? 'is-active' : ''}
                      disabled={item.disabled}
                      onClick={() => selectPluginMode(item)}
                      role="menuitemradio"
                      aria-checked={isActive}
                      data-testid="multi-session-work-mode-menu-plugin"
                      data-variant={`${item.target.packageId}:${item.target.instanceKey}`}
                    >
                      {renderPluginModeIcon(item.icon)}
                      <span>
                        <strong>{item.title}</strong>
                        {item.description ? <small>{item.description}</small> : null}
                      </span>
                      {isActive ? <Check size={16} /> : null}
                    </button>
                  );
                })}
              </div>
            ) : null}
            {onToggleCollapse && !hideCollapseButton && (
              <button
                type="button"
                className="conversation-sidebar__mode-collapse"
                onClick={onToggleCollapse}
                aria-label={t(peek ? 'common.expandAndPin' : 'common.collapse')}
                title={t(peek ? 'common.expandAndPin' : 'common.collapse')}
                data-testid="multi-session-sidebar-collapse"
              >
                <PanelCollapseIcon aria-hidden />
              </button>
            )}
          </div>
          <div className="conversation-sidebar__operations" data-testid="multi-session-operations">
            <button
              type="button"
              className="conversation-sidebar__new"
              onClick={handleNewTask}
              data-testid="multi-session-new-conversation-button"
            >
              <NewTaskIcon aria-hidden />
              <span data-testid="multi-session-new-conversation-label">{t('multiSession.newConversation')}</span>
            </button>
            {workMode !== 'design' ? (
              <button
                type="button"
                className={`conversation-sidebar__new${isCronActive ? ' is-active' : ''}`}
                onClick={handleOpenCron}
                data-testid="multi-session-open-cron-button"
              >
                <CronIcon aria-hidden />
                <span data-testid="multi-session-open-cron-label">{t('nav.cron')}</span>
              </button>
            ) : null}
            <WebUINavigationHost
              slotId="task.function"
              className="min-w-0"
              instanceClassName="flex min-w-0 flex-col gap-2"
              styles={pluginTaskStyles}
            />
          </div>
          <div className="conversation-sidebar__body" data-testid="multi-session-sidebar-body">
            {!acpView && hasPinnedSection ? (
              <div
                className="conversation-sidebar__group conversation-sidebar__group--pinned"
                data-testid="multi-session-pinned-group"
              >
                <div className="conversation-sidebar__section-heading" data-testid="multi-session-pinned-group-heading">
                  <span className="conversation-sidebar__label" data-testid="multi-session-pinned-group-label">
                    {t('multiSession.project.pinned')}
                  </span>
                </div>
                <div className="conversation-sidebar__group-list" data-testid="multi-session-pinned-group-list">
                  {orderedPinnedSessions.map((session) => {
                    const project = getSessionProject(session);
                    return renderSession(session, {
                      projectMenu: Boolean(project && !isDefaultProject(project)),
                    });
                  })}
                  {!enterprise && pinnedProjects.map((project) => renderProject(project))}
                </div>
              </div>
            ) : null}
            {pathDialogError && !pathDialogOpen ? (
              <div
                className="app-toast-wrapper app-toast-wrapper--top-center"
                data-testid="multi-session-path-error-toast"
              >
                <div
                  className="app-session-toast"
                  role="status"
                  aria-live="polite"
                  data-testid="multi-session-path-error-toast-message"
                >
                  {pathDialogError}
                </div>
              </div>
            ) : null}
            {!enterprise && !acpView && (
            <div
              className="conversation-sidebar__group conversation-sidebar__project-add"
              data-testid="multi-session-project-add-group"
            >
              <div className="conversation-sidebar__section-heading" data-testid="multi-session-project-add-heading">
                <span className="conversation-sidebar__label" data-testid="multi-session-project-add-label">
                  {t('multiSession.project.projects')}
                </span>
                <div className="conversation-sidebar__section-actions">
                  <button
                    type="button"
                    className="conversation-sidebar__section-action"
                    onClick={openCreateDialog}
                    aria-label={t('multiSession.project.newProject')}
                    aria-haspopup="dialog"
                    data-tooltip={t('multiSession.project.newProject')}
                    data-testid="multi-session-new-project-button"
                    {...newProjectTooltipHandlers}
                  >
                    <PlusIcon aria-hidden />
                  </button>
                </div>
              </div>
              <div className="conversation-sidebar__group-list" data-testid="multi-session-project-add-list">
                {regularProjects.length === 0 ? (
                  <div className="conversation-sidebar__empty" data-testid="multi-session-project-add-empty">
                    {t('multiSession.project.noProjects')}
                  </div>
                ) : null}
                {regularProjects.map((project) => renderProject(project))}
              </div>
            </div>
            )}
            {acpView ? renderAcpSessions() : (
            <div
              className="conversation-sidebar__group conversation-sidebar__group--conversations"
              data-testid="multi-session-conversations-group"
            >
              <div className="conversation-sidebar__section-heading" data-testid="multi-session-conversations-heading">
                <span className="conversation-sidebar__label" data-testid="multi-session-conversations-label">
                  {t('multiSession.conversations')}
                </span>
                <button
                  type="button"
                  className="conversation-sidebar__section-new"
                  onClick={handleNewTask}
                  aria-label={t('multiSession.project.newConversation')}
                  data-tooltip={t('multiSession.project.newConversation')}
                  data-testid="multi-session-conversations-new-button"
                  {...conversationsTooltipHandlers}
                >
                  <PlusIcon aria-hidden />
                </button>
              </div>
              <div className="conversation-sidebar__group-list" data-testid="multi-session-conversations-list">
                {workMode !== 'design' && defaultProject
                  ? (jobsByProject.get(defaultProject.project_id) || []).map((job) =>
                      renderCronJob(job, defaultProject.project_id),
                    )
                  : null}
                {conversationSessions.length > 0 ? (
                  conversationSessions.map((session) => renderSession(session, { projectId: defaultProject?.project_id }))
                ) : workMode === 'design' ||
                  !defaultProject ||
                  (jobsByProject.get(defaultProject.project_id) || []).length === 0 ? (
                  <div className="conversation-sidebar__empty" data-testid="multi-session-conversations-empty">
                    {t('multiSession.project.noConversations')}
                  </div>
                ) : null}
                {defaultProject ? renderSessionPagination(defaultProject.project_id, false) : null}
              </div>
            </div>
            )}
          </div>
        </div>
        {pathDialogOpen ? (
          <ProjectCreateDialog
            error={pathDialogError}
            onCancel={() => {
              setPathDialogError(null);
              setPathDialogOpen(false);
            }}
            onSubmit={(name, projectDir, additionalDirs) => void handleCreateProject(name, projectDir, additionalDirs)}
          />
        ) : null}
        {conversationsTooltip}
        {newProjectTooltip}
      </aside>
    </>
  );
}
