import { RsiSessionHarnessPicker } from './features/rsi/components/RsiSessionHarnessPicker';
import { RsiRailPeek } from './features/rsi/components/RsiRailPeek';
import { useRsiStore } from './features/rsi/rsiStore';
import { useMediaQuery, useSecondarySidebarPeek, useSecondarySidebarPreference } from './hooks/useSecondarySidebar';
/**
 * App 主组件
 *
 * 应用主布局，整合所有组件
 */

import { useState, useCallback, useEffect, useRef, Component, ReactNode, useMemo, lazy, Suspense, type PointerEvent as ReactPointerEvent } from 'react';
import { ChatPanel } from './components/ChatPanel';
import { SessionSidebar } from './components/SessionSidebar';
import { SkillPanel } from './components/SkillPanel';
import { WorkspacePanel } from './components/WorkspacePanel/index';
import { ApprovalsPanel } from './components/ApprovalsPanel';
import { TeamPanel } from './components/TeamPanel';
import { SessionsPanel } from './components/SessionsPanel';
import CronPanel from './components/CronPanel';
import LongHorizonReminderToasts from './components/LongHorizonReminderToast';
import HeartbeatPanel from './components/HeartbeatPanel';
import { ToolPanel } from './components/ToolPanel';
import { ConfigPanel } from './components/ConfigPanel';
import { ChannelsPanel } from './components/ChannelsPanel';
import { PersonalContextPanel } from './components/PersonalContext';
import { SettingsPage } from './features/settings/SettingsPage';
import { settingsPageDefinition } from './features/settings/registry/openSourceDefinition';
import { DigitalAvatarPanel } from './components/DigitalAvatarPanel';
import { BrowserPanel } from './components/BrowserPanel';
import { UpdatePanel } from './components/UpdatePanel';
import { A2AIngressPanel } from './components/A2AIngressPanel';
import { ExtensionsHubPanel } from './components/ExtensionsHubPanel';
import {
  ShareImageDocument,
  exportShareImageNode,
  type ShareImageSnapshot,
} from './features/shareImageExport';
import type { CodeReviewTarget } from './features/code-mode/types';

import { FEATURE_APP_UPDATER_UI, FEATURE_PERSONAL_CONTEXT_UI } from './featureFlags';
import { ENTERPRISE_HIDDEN_NAV_ITEMS, isEnterprise } from './edition';
import {
  beginHistoryRestore,
  fetchHistoryPage,
  HISTORY_GET_METHOD,
  type HistoryRestoreHandle,
  type HistoryHarnessReplayItem,
  type FetchHistoryPageResult,
} from './features/historyRestore';
import { prefetchHistoryPages } from './features/historyPagination';
import {
  normalizeToolCallPayload,
  normalizeToolResultPayload,
} from './features/tool-events/toolEventNormalizer';
import {
  useWebSocket,
  mergePersistedGoalCompletionMessages,
  stampGoalObjectiveMessages,
  useCronJobSync,
  useNotificationSync,
} from './hooks';
import { webRequest } from './services/webClient';
import { OPEN_SESSION_EVENT, requestOpenSession, type OpenSessionDetail } from './features/longHorizon/sessionNav';
import { getWebTransport } from './utils/env';
import {
  bindCronLiveWatchLifecycle,
  dismissCronAskUser,
  isCronAskUserDismissed,
  settleCronSessionRuntime,
  shouldAcceptCronAskUserQuestion,
} from './features/cron/cronLiveWatch';
import { useTeamPanelState } from './features/teamPanelState';
import { AgentMode, MediaItem, Permission, UserAnswer, ModelEntry, type Message, type Session, type UserAnswerStatus } from './types';
import {
  ensureSessionRuntimes,
  useSessionStore,
  useChatStore,
  useTodoStore,
  useGoalStore,
  useHarnessStore,
  usePlanStore,
  useWorkspaceStore,
  useCronStore,
  useSubagentStore,
} from './stores';
import { useNotificationStore } from './stores/notificationStore';
import { chatRoutePath } from './multi-session/routing/route';
import { useChatRoute } from './multi-session/routing/useChatRoute';
import {
  EnterprisePermissionRequestGate,
  parseEnterprisePermissionMode,
} from './features/enterprisePermission/enterprisePermissionState';
import {
  MAIN_NAV_STORAGE_KEY,
  parseStoredMainNav,
  resolveMainNavAfterRoute,
  type MainNavKey,
} from './features/mainNavigationState';
import { ConversationSidebar, type NewConversationOptions } from './multi-session/sidebar/ConversationSidebar';
import { DeleteDialog, NoticeDialog } from './multi-session/dialogs/Dialogs';
import {
  NEW_CONVERSATION_ID,
  createConversationTitle,
  forgetCreatedConversation,
  isConversationMissing,
  registerCreatedConversation,
  resolveNewConversationEntrySettings,
  resetNewConversationRuntime,
} from './multi-session/state/newConversationLifecycle';
import { toDisplaySessionTitle } from './utils/documentMessage';
import { createConversationSession, isWorkspaceQuotaError } from './multi-session/state/createConversationSession';
import { useTranslation } from 'react-i18next';
import { getRuntimeScope } from './services/runtimeScope';
import {
  normalizeA2UIEnabled,
  setA2UIFeatureEnabled,
} from './features/a2ui/featureConfig';
import {
  buildA2UIClientEventContent,
  setA2UIActionHandler,
} from './features/a2ui/actionBridge';
import {
  isDesktopSaveCancelled,
  isDesktopSaveOk,
} from './utils/desktopSave';
import type { DesktopSaveApiResult } from './utils/desktopSave';
import { generateUuidV4 } from './utils/uuid';
import { setMcpAppMessageHandler } from './features/mcpApps/mcpAppContext';
import {
  ModelSetupGuide,
  type ModelSetupGuideStep,
} from './features/modelSetupGuide/ModelSetupGuide';
import { isSetupGuideEnabled } from './features/modelSetupGuide/modelSetupGuideState';
import {
  SingleAgentSurface,
  type ChatSurfaceView,
} from './features/trajectory/SingleAgentSurface';
import {
  normalizeTrajectoryUiEnabled,
  setTrajectoryUiEnabled,
  useTrajectoryUiEnabled,
  normalizeDiagnosisEnabled,
  setDiagnosisEnabled,
  useDiagnosisEnabled,
} from './features/trajectory/featureConfig';
import { RsiPage } from './features/rsi/RsiPage';
import {
  normalizeRSIEnabled,
  setRSIFeatureEnabled,
  useRSIFeatureEnabled,
} from './features/rsi/featureConfig';
import { useWorkspaceQuotaEnabled } from './features/workspace/useWorkspaceQuotaEnabled';
import './App.css';

const LazyTrajectoryPanel = lazy(async () => {
  const module = await import('./features/trajectory/TrajectoryPanel');
  return { default: module.TrajectoryPanel };
});
const LazyDiagnosisHistoryPanel = lazy(async () => {
  const module = await import('./features/trajectory/DiagnosisHistoryPanel');
  return { default: module.DiagnosisHistoryPanel };
});

const TEAM_SESSION_MODES = new Set(['team', 'team.plan', 'code.team']);
const CHAT_PANEL_DEFAULT_WIDTH_PCT = 33.33;
const CHAT_PANEL_MIN_WIDTH_PCT = 20;
const CHAT_PANEL_MAX_WIDTH_PCT = 70;

type ChatPanelResizeDrag = {
  pointerId: number;
  startX: number;
  startPct: number;
  containerWidth: number;
};
const PREVIEW_MODEL_SETUP_GUIDE = import.meta.env.DEV
  && new URLSearchParams(window.location.search).get('modelSetupGuide') === '1';

function isTeamMode(mode: string): boolean {
  return TEAM_SESSION_MODES.has(mode);
}

function shouldPreviewModelSetupGuide(): boolean {
  return PREVIEW_MODEL_SETUP_GUIDE;
}

function isCronConversation(session: Pick<Session, 'cron_id'>): boolean {
  return Boolean(session.cron_id);
}

/** 与 project.get_sessions 一致：cron 执行会话不进普通对话；长程会话即使带 cron_id 也留在对话列表。 */
function belongsInConversationList(session: Pick<Session, 'session_id' | 'cron_id'>): boolean {
  if (!session.cron_id) return true;
  return session.session_id.startsWith('longhorizon_');
}

async function refreshCronListsAfterDelete(
  deletedSessionIds: ReadonlySet<string>,
  fallbackProjectId?: string,
): Promise<void> {
  const cronStore = useCronStore.getState();
  const projectIds = new Set<string>();
  if (fallbackProjectId) {
    projectIds.add(fallbackProjectId);
  }
  for (const [jobId, sessions] of Object.entries(cronStore.cronSessions)) {
    if (sessions.some((session) => deletedSessionIds.has(session.session_id))) {
      const projectId = cronStore.jobs.find((item) => item.id === jobId)?.project_id || 'default';
      void cronStore.loadCronSessions(projectId, jobId);
      projectIds.add(projectId);
    }
  }
  for (const [projectId, sessions] of Object.entries(cronStore.projectCronSessions)) {
    if (sessions.some((session) => deletedSessionIds.has(session.session_id))) {
      projectIds.add(projectId);
    }
  }
  await Promise.all(
    [...projectIds].map((projectId) => cronStore.loadProjectCronSessions(projectId)),
  );
}

type LoadedHistoryPage = {
  pageIdx: number;
  totalPages: number;
  result: FetchHistoryPageResult | null;
};

type AgentsTeamsSavePayload = {
  agents: Record<string, {
    model: { ref: string };
    skills: string[];
  }>;
  team: Array<{
    team_name: string;
    lifecycle: string;
    teammate_mode: string;
    spawn_mode: string;
    enable_permissions: boolean;
    leader: { member_name: string; display_name: string; persona: string; agent_key: string };
    teammate: { agent_key: string };
    predefined_members: Array<{ member_name: string; display_name: string; persona: string; prompt_hint: string; agent_key: string }>;
  }>;
};

type ConfigSaveAllPayload = {
  config?: Record<string, string>;
  models?: ModelEntry[];
  agents?: AgentsTeamsSavePayload["agents"];
  team?: AgentsTeamsSavePayload["team"];
};

type WindowWithPyWebview = Window & {
  pywebview?: {
    api?: {
      save_data_url?: (
        dataUrl: string,
        filename: string,
      ) => DesktopSaveApiResult;
    };
  };
};

function getWorkContextForSession(sessionId: string): {
  project_id?: string;
  project_dir?: string;
} {
  const sessionState = useSessionStore.getState();
  const workspaceState = useWorkspaceStore.getState();
  const session =
    sessionState.currentSession?.session_id === sessionId
      ? sessionState.currentSession
      : sessionState.sessions.find((item) => item.session_id === sessionId);
  const selectedProject = workspaceState.selectedProject;

  return {
    project_id: session?.project_id || selectedProject?.project_id || undefined,
    project_dir: session?.project_dir || selectedProject?.project_dir || undefined,
  };
}

function clearTeamRuntimeState(sessionId: string): void {
  const sessionStore = useSessionStore.getState();
  sessionStore.setTeamMembers(sessionId, []);
  sessionStore.setTeamTaskEvents(sessionId, []);
  sessionStore.setTeamTasks(sessionId, []);
  sessionStore.setTeamMemberExecutionEvents(sessionId, []);
  sessionStore.clearAllTeamMemberContextCompressionStatus(sessionId);
  sessionStore.setTeamHistoryMessages(sessionId, []);
  sessionStore.setTeamHumanShareCommands(sessionId, []);
}

function waitForNextPaint(): Promise<void> {
  return new Promise((resolve) => {
    requestAnimationFrame(() => resolve());
  });
}

// 错误边界组件
interface ErrorBoundaryState {
  hasError: boolean;
  error: Error | null;
}

class ErrorBoundary extends Component<
  { children: ReactNode },
  ErrorBoundaryState
> {
  constructor(props: { children: ReactNode }) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error: Error): ErrorBoundaryState {
    return { hasError: true, error };
  }

  componentDidCatch(error: Error, errorInfo: React.ErrorInfo) {
    console.error('React Error:', error, errorInfo);
  }

  render() {
    if (this.state.hasError) {
      return <ErrorFallback error={this.state.error} />;
    }
    return this.props.children;
  }
}

function ErrorFallback({ error }: { error: Error | null }) {
  const { t } = useTranslation();
  return (
    <div className="flex items-center justify-center h-screen bg-bg text-text p-8">
      <div className="max-w-2xl card">
        <h1 className="text-2xl font-bold text-danger mb-4">
          {t('app.errorTitle')}
        </h1>
        <p className="text-text-muted mb-4">
          {error?.message || t('app.unknownError')}
        </p>
        <pre className="bg-secondary p-4 rounded-lg text-sm overflow-auto max-h-64 font-mono">
          {error?.stack}
        </pre>
        <button
          onClick={() => window.location.reload()}
          className="btn primary mt-4"
        >
          {t('app.reload')}
        </button>
      </div>
    </div>
  );
}

function downloadDataUrl(dataUrl: string, filename: string): void {
  const link = document.createElement('a');
  link.href = dataUrl;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
}

async function saveShareImage(dataUrl: string, filename: string): Promise<boolean> {
  const pywebviewApi = (window as WindowWithPyWebview).pywebview?.api;
  if (pywebviewApi?.save_data_url) {
    const result = await pywebviewApi.save_data_url(dataUrl, filename);
    if (isDesktopSaveCancelled(result)) {
      return false;
    }
    if (!isDesktopSaveOk(result)) {
      throw new Error('share_desktop_save_failed');
    }
    return true;
  }
  downloadDataUrl(dataUrl, filename);
  return true;
}

/** 切换会话时等待历史预载的上限：超过则放弃预载直接翻转视图，由 bootstrap effect 兜底 */
const HISTORY_PRELOAD_MAX_WAIT_MS = 1500;

/** 企业版「新建会话默认授权模式」的本地偏好键：按用户 / 群组 / 机器人隔离。 */
function enterprisePermissionPreferenceKey(): string {
  const scope = getRuntimeScope();
  return `jiuwenclaw-enterprise-permission:${scope.userId || ''}:${scope.groupId || ''}:${scope.botId || ''}`;
}

function readEnterprisePermissionPreference(): Permission {
  try {
    return localStorage.getItem(enterprisePermissionPreferenceKey()) === 'full_access' ? 'full_access' : 'default';
  } catch {
    return 'default';
  }
}

function writeEnterprisePermissionPreference(value: Permission): void {
  try {
    localStorage.setItem(enterprisePermissionPreferenceKey(), value);
  } catch {
    // Storage unavailable; keep current-session state.
  }
}

function AppContent() {
  const rsiEnabled = useRSIFeatureEnabled();
  const [rsiRailCollapsedByUser, setRsiRailCollapsed] = useSecondarySidebarPreference();
  const rsiNarrow = useMediaQuery('(max-width: 1250px)');
  const rsiRailCollapsed = rsiRailCollapsedByUser || rsiNarrow;
  const rsiListKnownEmpty = useRsiStore((state) => state.listLoadedOnce && state.list.length === 0);
  const [rsiOpenCreateNonce, setRsiOpenCreateNonce] = useState(0);
  const { target: sidebarPeek, open: openSidebarPeek, hover: hoverSidebarPeek,
    close: closeSidebarPeek, surfaceProps: peekSurfaceProps } = useSecondarySidebarPeek();
  const canPeekExperiments = rsiEnabled && rsiRailCollapsed && !rsiListKnownEmpty;
  useEffect(() => {
    if (!canPeekExperiments) closeSidebarPeek();
  }, [canPeekExperiments, closeSidebarPeek]);
  const { t, i18n } = useTranslation();
  const { route, navigate } = useChatRoute();
  const routeKey = route.kind === 'chat-session'
    ? `chat-session:${route.sessionId}`
    : route.kind;
  const previousRouteKeyRef = useRef(routeKey);
  const tRef = useRef(t);
  // 优先使用存储的会话 ID，避免每次刷新创建新会话
  const [sessionId, setSessionId] = useState<string>(() => {
    if (route.kind === 'chat-session') return route.sessionId;
    return 'new';
  });
  const [chatSurfaceViews, setChatSurfaceViews] = useState<Record<string, ChatSurfaceView>>({});
  const [trajectoryUiRequested, setTrajectoryUiRequested] = useState(false);

  const enterpriseMode = isEnterprise();
  const [enterprisePermission, setEnterprisePermission] = useState<Permission>(() => {
    // 已存在会话的授权模式必须以后端为准（进入会话时由 loadEnterprisePermissionForSession 拉取）；
    // localStorage 只作为“新建会话”的默认值，避免首帧显示已失效的缓存状态。
    if (route.kind === 'chat-session') return 'default';
    return readEnterprisePermissionPreference();
  });
  // 授权模式是否“未知”：进入会话时后端查询失败或响应非法即为未知。未知态下选择器显示
  // “权限模式未知”并提供重试，而不是静默显示“默认权限”造成 UI 与后端实际判定不一致。
  const [enterprisePermissionUnknown, setEnterprisePermissionUnknown] = useState(
    () => enterpriseMode && route.kind === 'chat-session',
  );
  const enterprisePermissionRef = useRef<Permission>(enterprisePermission);
  const enterprisePermissionUnknownRef = useRef(enterprisePermissionUnknown);
  // 在途请求顺序守卫：旧会话的 GET 响应、早于新一轮设置的失败回滚都不得覆盖当前状态。
  const enterprisePermissionGateRef = useRef(new EnterprisePermissionRequestGate());
  // 已发起（或已完成）授权模式加载的会话，供 sessionId effect 判断是否还需补拉取。
  const enterprisePermissionLoadedForRef = useRef<string | null>(null);
  const [enterprisePermissionNotice, setEnterprisePermissionNotice] = useState<{ title: string; message: string } | null>(null);
  const updateEnterprisePermission = useCallback((value: Permission, unknown: boolean) => {
    enterprisePermissionRef.current = value;
    enterprisePermissionUnknownRef.current = unknown;
    setEnterprisePermission(value);
    setEnterprisePermissionUnknown(unknown);
  }, []);
  const setEnterprisePermissionForSession = useCallback(async (value: Permission) => {
    const sid = sessionIdRef.current;
    const previous = { value: enterprisePermissionRef.current, unknown: enterprisePermissionUnknownRef.current };
    // 作废在途 GET：切换会话时较早发出的 GET 若晚于本次设置返回，不得把界面改回旧模式。
    const ticket = enterprisePermissionGateRef.current.invalidate();
    // 乐观更新 UI；后端设置失败时回滚，避免前端显示与后端实际模式不一致。
    updateEnterprisePermission(value, false);
    writeEnterprisePermissionPreference(value);
    if (!enterpriseMode || !sid || sid === NEW_CONVERSATION_ID) return;
    try {
      const result = await webRequest<{ mode?: Permission; persisted?: boolean }>(
        'permissions.session.authorization_mode.set',
        { session_id: sid, mode: value },
      );
      if (result?.persisted === false) throw new Error('authorization mode was not persisted');
    } catch (error) {
      // 期间若已有新一轮设置或会话切换，本次失败不得覆盖其结果。
      if (!enterprisePermissionGateRef.current.accept(ticket, sid, sessionIdRef.current)) return;
      console.error('Failed to set enterprise session permission:', error);
      // 本地缓存一并回滚，否则下次刷新 / 新建会话会把失败的目标值当作默认偏好。
      updateEnterprisePermission(previous.value, previous.unknown);
      writeEnterprisePermissionPreference(previous.value);
      setEnterprisePermissionNotice({
        title: t('chat.config.permission.enterpriseSetFailedTitle'),
        message: t('chat.config.permission.enterpriseSetFailed'),
      });
    }
  }, [enterpriseMode, t, updateEnterprisePermission]);
  /**
   * 新建会话后、发送首条消息前，把当前授权模式写入会话（await 完成）。
   * 返回是否真正生效；失败时以后端状态为准回滚 UI，避免“前端显示完全授权、
   * 后端仍按默认权限执行”或反之。
   */
  const applyPermissionToNewSession = useCallback(async (newSid: string): Promise<boolean> => {
    if (!enterpriseMode) return true;
    // 新会话的授权态由本函数决定，sessionId effect 不必再补一次 GET。
    enterprisePermissionLoadedForRef.current = newSid;
    const permission = enterprisePermissionRef.current;
    // 服务端对新会话默认即 default（未设置 ≡ default），只有完全授权才需要写入；
    // 否则每个新会话都会落一个仅含 {"mode":"default"} 的占位文件。
    if (permission !== 'full_access') {
      updateEnterprisePermission('default', false);
      return true;
    }
    const ticket = enterprisePermissionGateRef.current.invalidate();
    try {
      const result = await webRequest<{ mode?: Permission; persisted?: boolean }>(
        'permissions.session.authorization_mode.set',
        { session_id: newSid, mode: permission },
      );
      if (result?.persisted === false) throw new Error('authorization mode was not persisted');
      updateEnterprisePermission(permission, false);
      return true;
    } catch (error) {
      // 期间若用户又切换了会话或改了模式，交由那一轮决定状态，这里不再回填。
      if (!enterprisePermissionGateRef.current.isCurrent(ticket)) return false;
      console.error('Failed to apply enterprise permission to new session:', error);
      // 响应可能丢失：再查一次服务端状态，以服务端为准。
      let serverPermission: Permission | null = null;
      try {
        const serverState = await webRequest<unknown>(
          'permissions.session.authorization_mode.get',
          { session_id: newSid },
        );
        serverPermission = parseEnterprisePermissionMode(serverState);
      } catch {
        serverPermission = null;
      }
      if (!enterprisePermissionGateRef.current.isCurrent(ticket)) return false;
      if (serverPermission === null) {
        // 服务端状态也拿不到：进入未知态；ref 回到本地偏好，仅作为新建会话的默认值。
        updateEnterprisePermission(readEnterprisePermissionPreference(), true);
        setEnterprisePermissionNotice({
          title: t('chat.config.permission.enterpriseLoadFailedTitle'),
          message: t('chat.config.permission.enterpriseLoadFailed'),
        });
        return false;
      }
      // ref 与本地缓存一并以服务端为准，否则下一次新建会话仍会沿用失败的目标值。
      updateEnterprisePermission(serverPermission, false);
      writeEnterprisePermissionPreference(serverPermission);
      if (serverPermission !== permission) {
        setEnterprisePermissionNotice({
          title: t('chat.config.permission.enterpriseSetFailedTitle'),
          message: t('chat.config.permission.enterpriseSetFailed'),
        });
      }
      return serverPermission === permission;
    }
  }, [enterpriseMode, t, updateEnterprisePermission]);
  /** 以后端为准加载指定会话的授权模式；失败或响应非法时进入“未知”态并提示。 */
  const loadEnterprisePermissionForSession = useCallback(async (sid: string): Promise<Permission | null> => {
    if (!enterpriseMode || !sid || sid === NEW_CONVERSATION_ID) return null;
    enterprisePermissionLoadedForRef.current = sid;
    const ticket = enterprisePermissionGateRef.current.invalidate();
    try {
      const payload = await webRequest<unknown>('permissions.session.authorization_mode.get', { session_id: sid });
      // 期间若已切换会话或发起设置，丢弃这份过期响应。
      if (!enterprisePermissionGateRef.current.accept(ticket, sid, sessionIdRef.current)) return null;
      const mode = parseEnterprisePermissionMode(payload);
      if (mode === null) throw new Error('invalid session authorization mode payload');
      updateEnterprisePermission(mode, false);
      return mode;
    } catch (error) {
      if (!enterprisePermissionGateRef.current.accept(ticket, sid, sessionIdRef.current)) return null;
      console.error('Failed to load enterprise session permission:', error);
      // 未知态：界面显示“权限模式未知”并提供重试；ref 回到本地偏好，仅作为新建会话的默认值。
      updateEnterprisePermission(readEnterprisePermissionPreference(), true);
      setEnterprisePermissionNotice({
        title: t('chat.config.permission.enterpriseLoadFailedTitle'),
        message: t('chat.config.permission.enterpriseLoadFailed'),
      });
      return null;
    }
  }, [enterpriseMode, t, updateEnterprisePermission]);
  const retryEnterprisePermissionLoad = useCallback(() => {
    void loadEnterprisePermissionForSession(sessionIdRef.current);
  }, [loadEnterprisePermissionForSession]);
  const cronJobPullSyncEnabled = enterpriseMode && getWebTransport() === 'http';
  useCronJobSync(cronJobPullSyncEnabled);
  // 通知铃铛：与业务形态解耦的通用能力——两种传输都轮询（WS 模式下
  // notification.* 方法经 WebChannel 派发同样可达）；旧网关由 store 的
  // 404/METHOD_NOT_FOUND 降级隐藏铃铛。
  useNotificationSync(true);
  const enterpriseBlockedNav = useMemo(
    () => new Set<MainNavKey>(enterpriseMode ? ENTERPRISE_HIDDEN_NAV_ITEMS : (['approvals'] as const)),
    [enterpriseMode],
  );
  const [activeNav, setActiveNav] = useState<MainNavKey>(() => {
    let stored: string | null = null;
    try {
      stored = window.sessionStorage.getItem(MAIN_NAV_STORAGE_KEY);
    } catch {
      // Storage may be unavailable in private/locked-down browser contexts.
    }
    return parseStoredMainNav(stored, {
      blocked: enterpriseMode ? ENTERPRISE_HIDDEN_NAV_ITEMS : ['approvals'],
      updaterEnabled: FEATURE_APP_UPDATER_UI,
    });
  });
  const [serverConfig, setServerConfig] = useState<Record<string, unknown> | null>(null);
  const trajectoryUiEnabled = useTrajectoryUiEnabled();
  const diagnosisEnabled = useDiagnosisEnabled();
  const rsiFeatureEnabled = useRSIFeatureEnabled();
  const workspaceQuotaEnabled = useWorkspaceQuotaEnabled();
  const [configError, setConfigError] = useState<string | null>(null);
  const [initialDataLoaded, setInitialDataLoaded] = useState(false);
  const [restartModalOpen, setRestartModalOpen] = useState(false);
  const [restartSuccess, setRestartSuccess] = useState(false);
  const [isExportingShare, setIsExportingShare] = useState(false);
  const [shareExportSnapshot, setShareExportSnapshot] = useState<ShareImageSnapshot | null>(null);
  const [restartSeenDisconnect, setRestartSeenDisconnect] = useState(false);
  const [appliedWithoutRestart, setAppliedWithoutRestart] = useState(false);
  const [a2uiRefreshPending, setA2uiRefreshPending] = useState(false);
  const [saveToastVisible, setSaveToastVisible] = useState(false);
  const [configChangedConfirmOpen, setConfigChangedConfirmOpen] = useState(false);
  const [proactiveToastVisible, setProactiveToastVisible] = useState(false);
  const [proactiveToastMessage, setProactiveToastMessage] = useState('');
  const [securityAlertVisible, setSecurityAlertVisible] = useState(false);
  const [securityAlertContent, setSecurityAlertContent] = useState('');
  const [hasVisitedSkills, setHasVisitedSkills] = useState(activeNav === 'skills');
  const [hasVisitedChannels, setHasVisitedChannels] = useState(activeNav === 'channels');
  const [hasVisitedPersonalContext, setHasVisitedPersonalContext] = useState(activeNav === 'personalContext');
  // 诊断面板保活：切走再切回不丢流式输出（卸载会销毁流式状态并断 SSE）
  const [hasVisitedDiagnosis, setHasVisitedDiagnosis] = useState(activeNav === 'diagnosis');
  // RSI 实验页左栏（实验管理栏）收起态；DST 无 dev 侧二级侧栏体系，用本地状态承载。
  const [sidebarMorePanelOpen, setSidebarMorePanelOpen] = useState(false);
  const [modelSetupGuideStep, setModelSetupGuideStep] = useState<ModelSetupGuideStep | null>(null);
  const [modelSetupGuideManual, setModelSetupGuideManual] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Session | null>(null);
  const [dialogBusy, setDialogBusy] = useState(false);
  const [dialogError, setDialogError] = useState<string | null>(null);
  const [createErrorNotice, setCreateErrorNotice] = useState<{ title: string; message?: string } | null>(null);
  const [composerFocusNonce, setComposerFocusNonce] = useState(0);
  const [missingSessionId, setMissingSessionId] = useState<string | null>(null);
  const startupUpdateCheckRef = useRef(false);
  const modelSetupGuideEvaluatedRef = useRef(false);
  /** 从 SkillNet 等入口跳转配置页时，首次展开对应配置分组（如第三方服务） */
  const [configInitialExpandGroup, setConfigInitialExpandGroup] = useState<string | null>(null);

  useEffect(() => {
    tRef.current = t;
  }, [t]);

  useEffect(() => {
    try {
      window.sessionStorage.setItem(MAIN_NAV_STORAGE_KEY, activeNav);
    } catch {
      // Keep navigation functional when storage is unavailable.
    }
  }, [activeNav]);

  useEffect(() => {
    if (activeNav !== 'configpanel') {
      setConfigInitialExpandGroup(null);
    }
    if (activeNav === 'chat') {
      const { defaultModelName, setSelectedModelName } = useSessionStore.getState();
      const runtime = useSessionStore.getState().getRuntime(sessionId);
      if (defaultModelName && !runtime?.selectedModelName) {
        useSessionStore.getState().ensureRuntime(sessionId);
        setSelectedModelName(sessionId, defaultModelName);
      }
    }
  }, [activeNav, sessionId]);

  useEffect(() => {
    if (!FEATURE_APP_UPDATER_UI && activeNav === 'updatepanel') {
      setActiveNav('chat');
    }
  }, [activeNav]);

  // 个人上下文入口开关关闭时，回退到对话页，避免恢复出失效导航。
  // 设置页当前仅承载个人上下文模块，随开关一并回退。
  useEffect(() => {
    if (!FEATURE_PERSONAL_CONTEXT_UI && (activeNav === 'personalContext' || activeNav === 'settings')) {
      setActiveNav('chat');
    }
  }, [activeNav]);

  // 功能开关关闭后残留的 sessionStorage 导航态不应继续渲染诊断面板
  // （面板 API 会 403）。照搬 updatepanel 的 redirect 模式。
  useEffect(() => {
    if (!diagnosisEnabled && activeNav === 'diagnosis') {
      setActiveNav('chat');
    }
  }, [activeNav, diagnosisEnabled]);

  // RSI 开关关闭后残留的 sessionStorage 导航态不应继续渲染实验页。
  useEffect(() => {
    if (!rsiFeatureEnabled && activeNav === 'experiments') {
      setActiveNav('chat');
    }
  }, [activeNav, rsiFeatureEnabled]);

  // 配额特性关闭时隐藏工作空间；申请页仅企业版 + 配额开，残留会话态回退对话页。
  useEffect(() => {
    if (activeNav === 'agents' && !workspaceQuotaEnabled) {
      setActiveNav('chat');
      return;
    }
    if (activeNav === 'approvals' && (!enterpriseMode || !workspaceQuotaEnabled)) {
      setActiveNav('chat');
    }
  }, [activeNav, enterpriseMode, workspaceQuotaEnabled]);

  useEffect(() => {
    const handler = (e: Event) => {
      const nav = (e as CustomEvent<MainNavKey>).detail;
      if (!nav || enterpriseBlockedNav.has(nav)) return;
      if (nav === 'agents' && !workspaceQuotaEnabled) return;
      if (nav === 'approvals' && (!enterpriseMode || !workspaceQuotaEnabled)) return;
      setActiveNav(nav);
      if (nav === 'skills') setHasVisitedSkills(true);
      if (nav === 'channels') setHasVisitedChannels(true);
      if (nav === 'personalContext') setHasVisitedPersonalContext(true);
      if (nav === 'diagnosis') setHasVisitedDiagnosis(true);
    };
    window.addEventListener('jiuwen:nav', handler);
    return () => window.removeEventListener('jiuwen:nav', handler);
  }, [enterpriseBlockedNav, enterpriseMode, workspaceQuotaEnabled]);

  const restartAutoCloseTimerRef = useRef<number | null>(null);
  const saveToastTimerRef = useRef<number | null>(null);
  const proactiveToastTimerRef = useRef<number | null>(null);
  const hasChangesRef = useRef(false);
  const [historyLoadingMore, setHistoryLoadingMore] = useState(false);
  const [historyPrepending, setHistoryPrepending] = useState(false);
  const [historyRetrySessions, setHistoryRetrySessions] = useState<ReadonlySet<string>>(
    () => new Set()
  );
  /** 仅用于强制重跑「首屏 history」effect：从会话列表恢复时若 sessionId 未变，也要重新拉 history 并恢复 historyPagerMeta */
  const [historyBootstrapKey, setHistoryBootstrapKey] = useState(0);
  const sessionIdRef = useRef(sessionId);
  const sessionRestoreQueueRef = useRef<Promise<void>>(Promise.resolve());
  const historyLoadingSessionsRef = useRef(new Set<string>());
  const historyRestoreHandlesRef = useRef(new Map<string, HistoryRestoreHandle>());
  const historyPageHandlesRef = useRef(new Map<string, HistoryRestoreHandle>());
  const historyPagePromisesRef = useRef(new Map<string, Promise<LoadedHistoryPage | null>>());
  const historyPageCancelRef = useRef(new Map<string, () => void>());
  const historyBackgroundPrefetchTokensRef = useRef(new Map<string, number>());
  const creatingSessionRef = useRef(false);
  /** 离开新建任务页后，仍未发送的临时会话可以被再次打开。 */
  const pendingNewConversationRef = useRef(route.kind === 'chat-new');
  const sessionIdsCreatedInThisPageRef = useRef(new Set<string>());
  const shareExportRef = useRef<HTMLDivElement>(null);
  const shareExportFilenameRef = useRef('jiuwenswarm-share.png');
  const shareExportTokenRef = useRef(0);
  const preserveSelectedProjectOnChatNewRef = useRef(false);
  const newConversationProjectRef = useRef<Pick<Session, 'project_id' | 'project_dir'> | null>(null);
  const newConversationPreviousSessionRef = useRef<{
    sessionId: string;
    mode: AgentMode;
  } | null>(null);
  /** 为 true 表示刚从「会话列表」恢复；history 为空时在 useEffect 的 onEmpty 中提示一次 */
  const historyRestoreFromPanelHintRef = useRef(false);
  const { loadProjects, setSelectedProject } = useWorkspaceStore();

  const setHistoryRetryAvailable = useCallback((sid: string, available: boolean) => {
    setHistoryRetrySessions((current) => {
      if (current.has(sid) === available) {
        return current;
      }
      const next = new Set(current);
      if (available) {
        next.add(sid);
      } else {
        next.delete(sid);
      }
      return next;
    });
  }, []);

  useEffect(() => {
    sessionIdRef.current = sessionId;
    setHistoryLoadingMore(false);
    setHistoryPrepending(historyLoadingSessionsRef.current.has(sessionId));
  }, [sessionId]);

  useEffect(() => {
    if (!sessionId || sessionId === NEW_CONVERSATION_ID) return;
    useSubagentStore.getState().hydrateRuntime(sessionId);
  }, [sessionId]);

  const {
    teamAreaExpanded,
    teamAreaActiveTab,
    teamAreaActiveDetailTab,
    teamAreaSelectedMemberId,
    teamAreaSelectedArtifactId,
    setTeamAreaExpanded,
    setTeamAreaActiveTab,
    setTeamAreaActiveDetailTab,
    setTeamAreaSelectedMemberId,
    setTeamAreaSelectedArtifactId,
  } = useTeamPanelState();

  useEffect(() => {
    const previousRouteKey = previousRouteKeyRef.current;
    previousRouteKeyRef.current = routeKey;
    setActiveNav(current => resolveMainNavAfterRoute(current, {
      previousRouteKey,
      routeKey,
      routeKind: route.kind,
    }));
    if (route.kind === 'chat-session') {
      sessionIdRef.current = route.sessionId;
      setSessionId(route.sessionId);
    } else if (route.kind === 'chat-new') {
      const newChatPath = chatRoutePath({ kind: 'chat-new' }).split('?')[0];
      if (window.location.pathname !== newChatPath) navigate({ kind: 'chat-new' }, { replace: true });
      pendingNewConversationRef.current = true;
      if (preserveSelectedProjectOnChatNewRef.current) {
        preserveSelectedProjectOnChatNewRef.current = false;
      } else {
        useWorkspaceStore.getState().setSelectedProject(null);
      }
      sessionIdRef.current = 'new';
      setSessionId('new');
      setTeamAreaExpanded(false);
    }
  }, [navigate, route, routeKey, setTeamAreaExpanded]);

  useEffect(() => {
    ensureSessionRuntimes(sessionId);
    useChatStore.getState().setActiveSessionId(sessionId);
  }, [sessionId]);

  useEffect(() => {
    if (!initialDataLoaded) {
      return;
    }
    void loadProjects();
  }, [initialDataLoaded, loadProjects]);

  const { setCurrentSession, setAvailableModels, setMode, setTeamLeaderMemberIds } = useSessionStore();
  const sessions = useSessionStore((s) => s.sessions);
  const currentSession = useSessionStore((s) => s.currentSession);
  const [rsiHarnessDrafts, setRsiHarnessDrafts] = useState<Record<string, string>>({});
  const routeSessionId = route.kind === 'chat-session' ? route.sessionId : null;
  const projects = useWorkspaceStore((s) => s.projects);
  const sessionTitle = useMemo(() => {
    const session = currentSession?.session_id === sessionId
      ? currentSession
      : sessions.find((s) => s.session_id === sessionId);
    const raw = session?.title?.trim() ?? '';
    return toDisplaySessionTitle(raw);
  }, [currentSession, sessions, sessionId]);
  const sessionProjectName = useMemo(() => {
    const session = currentSession?.session_id === sessionId
      ? currentSession
      : sessions.find((s) => s.session_id === sessionId);
    if (!session?.project_dir) return '';
    const project = projects.find((item) => !item.is_default && item.project_dir === session.project_dir);
    return project?.name?.trim() ?? '';
  }, [currentSession, projects, sessions, sessionId]);
  const sessionProject = useMemo(() => {
    const session = currentSession?.session_id === sessionId
      ? currentSession
      : sessions.find((item) => item.session_id === sessionId);
    if (!session) return null;
    return projects.find((project) => (
      (!project.is_default && project.project_id === session.project_id)
      || Boolean(project.project_dir && project.project_dir === session.project_dir)
    )) ?? null;
  }, [currentSession, projects, sessions, sessionId]);
  const mode = useSessionStore((s) => s.runtimes[sessionId]?.mode ?? 'agent');
  const chatSurfaceView: ChatSurfaceView = trajectoryUiEnabled
    && (mode === 'agent' || mode === 'team')
    ? (chatSurfaceViews[sessionId] ?? 'chat')
    : 'chat';
  const selectChatSurfaceView = useCallback((nextView: ChatSurfaceView) => {
    if (nextView === 'trajectory') setTrajectoryUiRequested(true);
    setChatSurfaceViews((current) => (
      current[sessionId] === nextView
        ? current
        : { ...current, [sessionId]: nextView }
    ));
  }, [sessionId]);
  const teamTaskEvents = useSessionStore((s) => s.runtimes[sessionId]?.teamTaskEvents ?? []);
  const teamTasks = useSessionStore((s) => s.runtimes[sessionId]?.teamTasks ?? []);
  const teamMembers = useSessionStore((s) => s.runtimes[sessionId]?.teamMembers ?? []);
  const [chatPanelWidthPct, setChatPanelWidthPct] = useState(CHAT_PANEL_DEFAULT_WIDTH_PCT);
  const chatPanelResizeDragRef = useRef<ChatPanelResizeDrag | null>(null);
  const [codeReviewTarget, setCodeReviewTarget] = useState<CodeReviewTarget | null>(null);
  const [heartbeatPanelOpen, setHeartbeatPanelOpen] = useState(false);

  useEffect(() => {
    setCodeReviewTarget(null);
  }, [sessionId]);

  // 心跳面板是会话级功能，切换会话时收起，避免带着上一个会话的任务列表进入新会话
  useEffect(() => {
    setHeartbeatPanelOpen(false);
  }, [sessionId]);

  const handleToggleHeartbeatPanel = useCallback(() => {
    setHeartbeatPanelOpen((v) => !v);
  }, []);

  const handleToggleDetailPanel = useCallback((expanded: boolean) => {
    // 团队/代码审核面板和心跳面板互斥，共用右侧工作区同一栏
    setHeartbeatPanelOpen(false);
    if (expanded && mode !== 'team' && teamAreaActiveTab === 'team') {
      setTeamAreaActiveTab('planning');
    }
    setTeamAreaExpanded(expanded);
  }, [mode, setTeamAreaActiveTab, setTeamAreaExpanded, teamAreaActiveTab]);

  const handleOpenCodeReview = useCallback((target: CodeReviewTarget) => {
    setHeartbeatPanelOpen(false);
    setCodeReviewTarget(target);
    setTeamAreaActiveTab('review');
    setTeamAreaExpanded(true);
  }, [setTeamAreaActiveTab, setTeamAreaExpanded]);

  const handleDividerPointerDown = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (event.button !== 0 || chatPanelResizeDragRef.current) return;
    const container = event.currentTarget.parentElement;
    if (!container) return;
    const containerWidth = container.getBoundingClientRect().width;
    if (containerWidth <= 0) return;

    event.preventDefault();
    document.body.classList.add('workspace-resize-active');
    event.currentTarget.setPointerCapture(event.pointerId);
    chatPanelResizeDragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startPct: chatPanelWidthPct,
      containerWidth,
    };
  }, [chatPanelWidthPct]);

  const handleDividerPointerMove = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    const drag = chatPanelResizeDragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    const dx = event.clientX - drag.startX;
    const nextWidthPct = drag.startPct + (dx / drag.containerWidth) * 100;
    const clampedWidthPct = Math.min(
      CHAT_PANEL_MAX_WIDTH_PCT,
      Math.max(CHAT_PANEL_MIN_WIDTH_PCT, nextWidthPct),
    );
    setChatPanelWidthPct(clampedWidthPct);
  }, []);

  const clearChatPanelResize = useCallback((pointerId?: number): boolean => {
    if (pointerId !== undefined && chatPanelResizeDragRef.current?.pointerId !== pointerId) return false;
    chatPanelResizeDragRef.current = null;
    document.body.classList.remove('workspace-resize-active');
    return true;
  }, []);

  const finishDividerResize = useCallback((event: ReactPointerEvent<HTMLDivElement>) => {
    if (!clearChatPanelResize(event.pointerId)) return;
    if (event.currentTarget.hasPointerCapture(event.pointerId)) {
      event.currentTarget.releasePointerCapture(event.pointerId);
    }
  }, [clearChatPanelResize]);

  const clearMessages = useChatStore((s) => s.clearMessages);
  const clearSubtasks = useChatStore((s) => s.clearSubtasks);
  const addMessage = useChatStore((s) => s.addMessage);
  const addToolCall = useChatStore((s) => s.addToolCall);
  const addToolResult = useChatStore((s) => s.addToolResult);
  const settleHistoricalToolExecutions = useChatStore((s) => s.settleHistoricalToolExecutions);
  const prependMessages = useChatStore((s) => s.prependMessages);
  const isProcessing = useChatStore((s) => s.runtimes[sessionId]?.isProcessing ?? false);
  const isPaused = useChatStore((s) => s.runtimes[sessionId]?.isPaused ?? false);
  const hasPendingQuestion = useChatStore((s) => Boolean(s.runtimes[sessionId]?.pendingQuestion));
  const setProcessing = useChatStore((s) => s.setProcessing);
  const setThinking = useChatStore((s) => s.setThinking);
  const setLoadingHistory = useChatStore((s) => s.setLoadingHistory);
  const setHistoryPagerMeta = useChatStore((s) => s.setHistoryPagerMeta);
  /** 自「恢复会话」加载 history 后的分页元数据；与消息一样按 session 隔离。 */
  const historyPagerMeta = useChatStore((s) => s.runtimes[sessionId]?.historyPagerMeta ?? null);
  const setPaused = useChatStore((s) => s.setPaused);
  const messages = useChatStore((s) => s.runtimes[sessionId]?.messages ?? []);
  const isLoadingHistory = useChatStore((s) => s.runtimes[sessionId]?.isLoadingHistory ?? false);
  const replaceHistoryMessages = useChatStore((s) => s.replaceHistoryMessages);
  const applyHistoryMessagesKeepLive = useChatStore((s) => s.applyHistoryMessagesKeepLive);
  const restoreReasoningSegments = useChatStore((s) => s.restoreReasoningSegments);
  const setPendingQuestion = useChatStore((s) => s.setPendingQuestion);
  const isRestoringHistorySession = isLoadingHistory && !historyPagerMeta && messages.length === 0;
  const isRestoringTeamHistory = mode === 'team' && isRestoringHistorySession;

  useEffect(() => {
    if (!serverConfig) {
      if (sessionId) setTeamLeaderMemberIds(sessionId, []);
      return;
    }
    const leaderIds = Object.entries(serverConfig)
      .filter(([key]) => /^team_leader_member_name_\d+$/.test(key) || /^team_\d+_leader_member_name$/.test(key))
      .map(([, value]) => (typeof value === 'string' ? value.trim() : ''))
      .filter(Boolean);
    if (sessionId) setTeamLeaderMemberIds(sessionId, leaderIds);
  }, [serverConfig, sessionId, setTeamLeaderMemberIds]);

  const disposeInFlightHistoryHandles = useCallback((sid?: string) => {
    const cancelSession = (targetSid: string) => {
      const prevToken = historyBackgroundPrefetchTokensRef.current.get(targetSid) ?? 0;
      historyBackgroundPrefetchTokensRef.current.set(targetSid, prevToken + 1);
      historyLoadingSessionsRef.current.delete(targetSid);
      setHistoryRetryAvailable(targetSid, false);
      if (targetSid === sessionIdRef.current) {
        setHistoryPrepending(false);
        setHistoryLoadingMore(false);
      }
      setLoadingHistory(targetSid, false);
      historyRestoreHandlesRef.current.get(targetSid)?.dispose();
      historyRestoreHandlesRef.current.delete(targetSid);
      for (const [key, handle] of Array.from(historyPageHandlesRef.current.entries())) {
        if (!key.startsWith(`${targetSid}:`)) continue;
        handle.dispose();
        historyPageHandlesRef.current.delete(key);
        historyPagePromisesRef.current.delete(key);
        historyPageCancelRef.current.get(key)?.();
        historyPageCancelRef.current.delete(key);
      }
    };

    if (sid) {
      cancelSession(sid);
      return;
    }

    for (const targetSid of new Set([
      ...historyRestoreHandlesRef.current.keys(),
      ...Array.from(historyPageHandlesRef.current.keys(), (key) => key.split(':', 1)[0]),
      ...historyLoadingSessionsRef.current,
    ])) {
      cancelSession(targetSid);
    }
  }, [setHistoryRetryAvailable, setLoadingHistory]);

  useEffect(() => () => disposeInFlightHistoryHandles(), [disposeInFlightHistoryHandles]);
  const todos = useTodoStore((s) => s.runtimes[sessionId]?.todos ?? []);
  const clearTodos = useTodoStore((s) => s.clearTodos);
  const extensionReady = useHarnessStore((s) => s.runtimes[sessionId]?.extensionReady ?? null);
  const resetHarnessStore = useHarnessStore((s) => s.reset);
  const proactiveNotificationMessage = useHarnessStore((s) => s.proactiveNotificationMessage);
  const setProactiveNotification = useHarnessStore((s) => s.setProactiveNotification);

  const subagentCount = useSubagentStore((s) => Object.keys(s.runtimes[sessionId]?.subagentsById ?? {}).length);
  const toolPanelHasContent = useMemo(() => {
    const hasMessages = messages.length > 0;
    const hasCodeEnvironment = sessionProject?.work_mode === 'code' && sessionId !== NEW_CONVERSATION_ID;
    const hasSubagents = subagentCount > 0;
    switch (mode) {
      case 'auto_harness':
        return Boolean(extensionReady?.runtimePath) || hasMessages;
      case 'team':
        return isRestoringTeamHistory || teamTaskEvents.length > 0 || teamTasks.length > 0 || teamMembers.length > 0 || hasMessages || hasCodeEnvironment || hasSubagents;
      default:
        return todos.length > 0 || hasMessages || hasCodeEnvironment || hasSubagents;
    }
  }, [mode, todos.length, teamTaskEvents.length, teamTasks.length, teamMembers.length, extensionReady?.runtimePath, messages.length, isRestoringTeamHistory, sessionId, sessionProject?.work_mode, subagentCount]);
  // 单 agent 模式同样复用集群模式的展开布局（百分比宽度 + 可拖拽分割线），
  // 避免右侧面板与聊天面板平分空间导致宽度与集群模式不一致；auto_harness 走收起态分支。
  const isTeamAreaExpanded = mode !== 'auto_harness' && teamAreaExpanded && toolPanelHasContent && !heartbeatPanelOpen;
  const trajectoryTaskPanelAvailable = toolPanelHasContent || isRestoringTeamHistory;
  const effectiveTeamAreaExpanded = isTeamAreaExpanded;
  const hideTrajectorySessions = false;
  const hideTrajectoryTasks = false;

  // WebSocket 连接 - provider 由后端配置决定 - provider 由后端配置决定，前端默认不在 URL query 传递
  const {
    isConnected,
    connectionState,
    request,
    persistMedia,
    persistDocuments,
    sendMessage,
    sendLongHorizonKick,
    sendStructuredChatContent,
    pause,
    cancel,
    supplement,
    sendUserAnswer,
    setGoalObjective,
    pauseGoal,
    resumeGoal,
    clearGoal,
    refreshGoal,
    drainTaskQueueIfIdle,
  } = useWebSocket({
    activeSessionId: sessionId,
    onConnect: () => console.log('Connected'),
    onDisconnect: () => {
      console.log('Disconnected');
    },
    onError: (error) => {
      console.error('WebSocket error:', error);
    },
    onConfigChanged: () => {
      handleConfigChanged();
    },
  });

  const applyHistoryPageResult = useCallback((sid: string, result: FetchHistoryPageResult) => {
    // 只 stamp 徽章：merge 完成卡只适合整页 replace（首次 history 恢复）。
    // 这里若再 merge，localStorage 里的完成卡不在本页 messages 里就会被再次注入，
    // prepend 又不按 id 去重，导致完成卡重复。
    prependMessages(sid, stampGoalObjectiveMessages(sid, result.messages));
    for (const item of result.toolReplay) {
      if (item.kind === 'tool_call') {
        const n = normalizeToolCallPayload(item.payload);
        addToolCall(
          sid,
          {
            id: n.id,
            name: n.name,
            arguments: n.arguments,
            description: n.description,
            formatted_args: n.formatted_args,
            display_name: n.display_name,
            source_skill: n.source_skill,
            memberName: n.memberName,
          },
          { startedAt: item.at }
        );
      } else {
        const n = normalizeToolResultPayload(item.payload);
        addToolResult(
          sid,
          {
            toolName: n.toolName,
            result: n.result,
            success: n.success,
            toolCallId: n.toolCallId,
            summary: n.summary,
            skillTree: n.skillTree,
            ...(n.mcpApp ? { mcpApp: n.mcpApp } : {}),
            ...(n.timedOut ? { timedOut: true } : {}),
            ...(n.beamSearch ? { beamSearch: n.beamSearch } : {}),
          },
          { updatedAt: item.at }
        );
      }
    }
    settleHistoricalToolExecutions(sid);

    const harnessStore = useHarnessStore.getState();
    const harnessRuntime = harnessStore.getRuntime(sid);
    for (const item of result.harnessReplay) {
      if (item.kind === 'harness_message') {
        const content = typeof item.payload.content === 'string' ? item.payload.content : '';
        const stage = typeof item.payload.stage === 'string' ? item.payload.stage : undefined;
        if (content) {
          harnessStore.addHarnessMessage(sid, content, stage);
          if (stage) {
            const existingStage = harnessRuntime?.stageResults.find((s) => s.stage === stage);
            if (existingStage?.status !== 'running') {
              harnessStore.updateStageResult(sid, {
                stage,
                stageLabel: content,
                status: 'running',
                messages: [],
                metrics: {},
              });
            }
          }
        }
      } else if (item.kind === 'harness_stage_result') {
        const stage = typeof item.payload.stage === 'string' ? item.payload.stage : '';
        const status = typeof item.payload.status === 'string' ? item.payload.status : 'success';
        const error = typeof item.payload.error === 'string' ? item.payload.error : undefined;
        const messages = Array.isArray(item.payload.messages) ? item.payload.messages : [];
        const metrics = item.payload.metrics || {};
        if (stage) {
          harnessStore.updateStageResult(sid, {
            stage,
            status: status as 'success' | 'failed' | 'timeout',
            error,
            messages,
            metrics,
          });
        }
      }
    }

    if (result.reasoningReplay.length > 0) {
      const store = useChatStore.getState();
      const current = store.runtimes[sid]?.reasoningSegments ?? [];
      const currentItems = current.map((segment) => ({
        at: new Date(segment.startedAt + 1).toISOString(),
        text: segment.text,
      }));
      store.restoreReasoningSegments(sid, [...result.reasoningReplay, ...currentItems]);
    }
  }, [addToolCall, addToolResult, prependMessages, settleHistoricalToolExecutions]);

  const fetchHistoryPageResult = useCallback(async (
    sid: string,
    pageIdx: number,
    fallbackTotalPages: number
  ): Promise<LoadedHistoryPage | null> => {
    const pageKey = `${sid}:${pageIdx}`;
    const existingPromise = historyPagePromisesRef.current.get(pageKey);
    if (existingPromise) return existingPromise;

    const promise = new Promise<LoadedHistoryPage | null>((resolve) => {
      let settled = false;
      const settleCanceled = () => settle(null);
      const settle = (page: LoadedHistoryPage | null) => {
        if (settled) return;
        settled = true;
        if (historyPageCancelRef.current.get(pageKey) === settleCanceled) {
          historyPageCancelRef.current.delete(pageKey);
        }
        historyPageHandlesRef.current.delete(pageKey);
        historyPagePromisesRef.current.delete(pageKey);
        resolve(page);
      };
      historyPageCancelRef.current.set(pageKey, settleCanceled);

      const pageHandle = fetchHistoryPage({
        sessionId: sid,
        pageIdx,
        onReady: (result) => {
          const totalPages = result.totalPages ?? fallbackTotalPages;
          settle({ pageIdx, totalPages, result });
        },
        onEmpty: (emptyTotalPages) => {
          const totalPages = emptyTotalPages ?? fallbackTotalPages;
          settle({ pageIdx, totalPages, result: null });
        },
        onError: (message) => {
          console.warn('[history.page]', message);
        },
      });
      historyPageHandlesRef.current.set(pageKey, pageHandle);

      void request(HISTORY_GET_METHOD, {
        session_id: sid,
        page_idx: pageIdx,
      }).catch((error) => {
        pageHandle.dispose();
        if (historyPageHandlesRef.current.get(pageKey) === pageHandle) {
          historyPageHandlesRef.current.delete(pageKey);
        }
        console.error('Failed to load older history:', error);
        settle(null);
      });
    });
    historyPagePromisesRef.current.set(pageKey, promise);
    return promise;
  }, [request]);

  const applyLoadedHistoryPage = useCallback((sid: string, page: LoadedHistoryPage) => {
    if (page.result) {
      applyHistoryPageResult(sid, page.result);
    }
    setHistoryPagerMeta(sid, {
      loadedPages: page.pageIdx,
      totalPages: page.totalPages,
    });
  }, [applyHistoryPageResult, setHistoryPagerMeta]);

  const startBackgroundHistoryPrefetch = useCallback((sid: string, initialLoadedPages: number, initialTotalPages: number) => {
    if (initialLoadedPages >= initialTotalPages || historyLoadingSessionsRef.current.has(sid)) {
      return;
    }
    const token = (historyBackgroundPrefetchTokensRef.current.get(sid) ?? 0) + 1;
    historyBackgroundPrefetchTokensRef.current.set(sid, token);
    historyLoadingSessionsRef.current.add(sid);
    setHistoryRetryAvailable(sid, false);
    if (sessionIdRef.current === sid) {
      setHistoryPrepending(true);
    }

    void (async () => {
      try {
        const outcome = await prefetchHistoryPages({
          initialLoadedPages,
          initialTotalPages,
          isCurrent: () => token === historyBackgroundPrefetchTokensRef.current.get(sid),
          fetchPage: (pageIdx, totalPages) =>
            fetchHistoryPageResult(sid, pageIdx, totalPages),
          applyPage: (page) => {
            applyLoadedHistoryPage(sid, page);
          },
          waitForNextPaint,
        });
        if (
          outcome === 'failed' &&
          token === historyBackgroundPrefetchTokensRef.current.get(sid)
        ) {
          setHistoryRetryAvailable(sid, true);
        }
      } finally {
        historyLoadingSessionsRef.current.delete(sid);
        if (sessionIdRef.current === sid) {
          setHistoryPrepending(false);
        }
      }
    })();
  }, [
    applyLoadedHistoryPage,
    fetchHistoryPageResult,
    setHistoryRetryAvailable,
  ]);

  const upsertSessionMetadata = useCallback((session: Session, options: { setCurrent?: boolean } = {}) => {
    const sessionStore = useSessionStore.getState();
    const exists = sessionStore.sessions.some((item) => item.session_id === session.session_id);
    if (exists) {
      sessionStore.updateSession(session.session_id, session);
    } else {
      sessionStore.addSession(session);
    }
    if (options.setCurrent) {
      sessionStore.setCurrentSession(session);
    }
  }, []);

  const loadSessionMetadata = useCallback(async (targetSessionId: string): Promise<Session | null> => {
    try {
      const session = await request<Session>('session.get_metadata', {
        session_id: targetSessionId,
      });
      upsertSessionMetadata(session, { setCurrent: sessionIdRef.current === targetSessionId });
      if (sessionIdRef.current === targetSessionId) {
        setMissingSessionId((current) => (current === targetSessionId ? null : current));
        // 同 handleRestoreSession：拿到后端 metadata 里的 model 后还原 selectedModelName，
        // 覆盖"targetSession 为空、走 loadSessionMetadata"这条恢复路径（如从 cron 触发
        // 会话列表点进来的占位 session 之后补全元数据的场景，bug002）。
        if (session?.model) {
          useSessionStore.getState().setSelectedModelName(targetSessionId, session.model);
        }
      }
      return session;
    } catch (error) {
      console.warn('Failed to fetch session metadata:', error);
      if (sessionIdRef.current === targetSessionId) {
        setMissingSessionId(targetSessionId);
      }
      return null;
    }
  }, [request, upsertSessionMetadata]);

  // 获取服务端配置（通过 WS 方法）
  const fetchConfig = useCallback(async () => {
    try {
      const config = await request<Record<string, unknown>>('config.get');
      setA2UIFeatureEnabled(normalizeA2UIEnabled(config.a2ui_enabled));
      setRSIFeatureEnabled(normalizeRSIEnabled(config.rsi_enabled));
      setTrajectoryUiEnabled(normalizeTrajectoryUiEnabled(config.trajectory_ui_enabled));
      setDiagnosisEnabled(normalizeDiagnosisEnabled(config.diagnosis_enabled));
      setServerConfig(config);
      setConfigError(null);
      if (!modelSetupGuideEvaluatedRef.current) {
        modelSetupGuideEvaluatedRef.current = true;
        // Enterprise hides configpanel, so the model setup guide has no valid
        // second-step target and must not be started in this edition.
        if (!enterpriseMode && (shouldPreviewModelSetupGuide() || isSetupGuideEnabled(config.setup_guide_enabled))) {
          setActiveNav('chat');
          setModelSetupGuideManual(false);
          setModelSetupGuideStep(1);
        }
      }
    } catch (error) {
      console.error('Failed to fetch config:', error);
      setServerConfig(null);
      setConfigError(t('app.configError'));
    }
    // 同步获取多模型列表
    try {
      const resp = await request<{ models: ModelEntry[]; active_model: string }>('models.list');
      if (resp?.models) {
        setAvailableModels(resp.models, resp.active_model);
      }
    } catch (error) {
      console.warn('Failed to fetch models list:', error);
    }
  }, [enterpriseMode, request, t, setAvailableModels]);

  useEffect(() => {
    let active = true;
    if (!isConnected) { setRSIFeatureEnabled(false); return; }
    void webRequest<{ enabled: boolean }>('rsi.capabilities').then((result) => {
      if (active) setRSIFeatureEnabled(result.enabled === true);
    }).catch(() => { if (active) setRSIFeatureEnabled(false); });
    return () => { active = false; };
  }, [isConnected]);

  useEffect(() => {
    if (!rsiEnabled && activeNav === 'experiments') setActiveNav('chat');
  }, [rsiEnabled, activeNav]);

  useEffect(() => {
    if (!FEATURE_APP_UPDATER_UI || !isConnected || startupUpdateCheckRef.current) {
      return;
    }
    startupUpdateCheckRef.current = true;
    const timeoutId = window.setTimeout(() => {
      void request('updater.check', { manual: false })
        .then((payload) => {
          window.dispatchEvent(new CustomEvent('jiuwenswarm:updater-status', { detail: payload }));
        })
        .catch((updateError) => {
          console.warn('Startup updater check failed:', updateError);
        });
    }, 5000);
    return () => {
      window.clearTimeout(timeoutId);
    };
  }, [isConnected, request]);

  const clearRestartAutoCloseTimer = useCallback(() => {
    if (restartAutoCloseTimerRef.current != null) {
      window.clearTimeout(restartAutoCloseTimerRef.current);
      restartAutoCloseTimerRef.current = null;
    }
  }, []);

  const closeRestartModal = useCallback(() => {
    clearRestartAutoCloseTimer();
    setRestartModalOpen(false);
    setRestartSuccess(false);
    setRestartSeenDisconnect(false);
    setAppliedWithoutRestart(false);
    setA2uiRefreshPending(false);
  }, [clearRestartAutoCloseTimer]);

  const clearSaveToastTimer = useCallback(() => {
    if (saveToastTimerRef.current != null) {
      window.clearTimeout(saveToastTimerRef.current);
      saveToastTimerRef.current = null;
    }
  }, []);

  const clearProactiveToastTimer = useCallback(() => {
    if (proactiveToastTimerRef.current != null) {
      window.clearTimeout(proactiveToastTimerRef.current);
      proactiveToastTimerRef.current = null;
    }
  }, []);

  const showSaveToast = useCallback(() => {
    setSaveToastVisible(true);
    clearSaveToastTimer();
    saveToastTimerRef.current = window.setTimeout(() => {
      setSaveToastVisible(false);
      saveToastTimerRef.current = null;
    }, 3000);
  }, [clearSaveToastTimer]);

  const securityAlertTimerRef = useRef<number | null>(null);

  useEffect(() => {
    const handleSecurityAlert = (e: CustomEvent) => {
      setSecurityAlertContent(e.detail.message);
      setSecurityAlertVisible(true);
      if (securityAlertTimerRef.current) {
        clearTimeout(securityAlertTimerRef.current);
      }
      securityAlertTimerRef.current = window.setTimeout(() => {
        setSecurityAlertVisible(false);
        securityAlertTimerRef.current = null;
      }, 5000);
    };
    window.addEventListener('security-alert', handleSecurityAlert as EventListener);
    return () => {
      window.removeEventListener('security-alert', handleSecurityAlert as EventListener);
      if (securityAlertTimerRef.current) clearTimeout(securityAlertTimerRef.current);
    };
  }, []);

  const validateModelConfig = useCallback(
    async (fields: {
      api_base: string;
      api_key: string;
      model: string;
      model_provider: string;
      reasoning_level?: string;
    }) => {
      await request('config.validate_model', fields, { timeoutMs: 60000 });
    },
    [request],
  );

  const handleModelsReplaceAll = useCallback(async (models: ModelEntry[]) => {
    await request('models.replace_all', { models });
  }, [request]);

  const handleConfigChanged = useCallback(() => {
    if (hasChangesRef.current) {
      setConfigChangedConfirmOpen(true);
      return;
    }
    void fetchConfig();
  }, [fetchConfig]);

  const handleHasChangesChange = useCallback((hasChanges: boolean) => {
    hasChangesRef.current = hasChanges;
  }, []);

  const handleModelsRefresh = useCallback(async () => {
    try {
      const resp = await request<{ models: ModelEntry[]; active_model: string }>('models.list');
      if (resp?.models) {
        setAvailableModels(resp.models, resp.active_model);
      }
    } catch (error) {
      console.warn('Failed to refresh models list:', error);
    }
  }, [request, setAvailableModels]);

  const saveConfigAndRestart = useCallback(async (updates: Record<string, string>) => {
    const payload = await request<{ updated?: string[]; applied_without_restart?: boolean }>(
      'config.set',
      updates
    );
    if ('trajectory_ui_enabled' in updates) {
      if (!payload?.updated?.includes('trajectory_ui_enabled')) {
        throw new Error(t('config.errors.trajectoryUiUnsupported'));
      }
      setTrajectoryUiEnabled(normalizeTrajectoryUiEnabled(updates.trajectory_ui_enabled));
    }
    if ('diagnosis_enabled' in updates) {
      if (payload?.updated?.includes('diagnosis_enabled')) {
        setDiagnosisEnabled(normalizeDiagnosisEnabled(updates.diagnosis_enabled));
      }
    }
    setServerConfig((prev) => {
      if (!prev) return updates;
      const next: Record<string, unknown> = { ...prev, ...updates };
      // Keep the bilingual memory_forbidden_description dictionary structure.
      if (typeof prev?.memory_forbidden_description === 'object' && prev.memory_forbidden_description !== null
          && !Array.isArray(prev.memory_forbidden_description) && updates.memory_forbidden_description !== undefined) {
        const prevDict = prev.memory_forbidden_description as Record<string, string>;
        const lang = i18n.language || 'zh';
        next.memory_forbidden_description = { ...prevDict, [lang]: updates.memory_forbidden_description };
      }
      return next;
    });
    setConfigError(null);
    setRestartModalOpen(true);
    setRestartSuccess(false);
    setRestartSeenDisconnect(false);
    if ('a2ui_enabled' in updates) {
      setAppliedWithoutRestart(false);
      setA2uiRefreshPending(true);
      setRestartSuccess(true);
      clearRestartAutoCloseTimer();
      restartAutoCloseTimerRef.current = window.setTimeout(() => {
        closeRestartModal();
        window.location.reload();
      }, 5000);
    } else {
      setAppliedWithoutRestart(payload?.applied_without_restart === true);
      clearRestartAutoCloseTimer();
      if (payload?.applied_without_restart === true) {
        setRestartSuccess(true);
        restartAutoCloseTimerRef.current = window.setTimeout(() => {
          closeRestartModal();
        }, 5000);
      }
    }
  }, [clearRestartAutoCloseTimer, closeRestartModal, request, t]);

  const savePermissionSilent = useCallback(async (updates: Record<string, string>) => {
    try {
      await request<{ updated?: string[]; applied_without_restart?: boolean }>('config.set', updates);
      setServerConfig((prev) => {
        if (!prev) return updates;
        return { ...prev, ...updates };
      });
    } catch (error) {
      console.error('Failed to save permission:', error);
      setRestartModalOpen(true);
      setRestartSuccess(false);
      setRestartSeenDisconnect(false);
      setAppliedWithoutRestart(false);
    }
  }, [request]);

  const applyConfigSaveUiState = useCallback((appliedWithoutRestart: boolean) => {
    setConfigError(null);
    setRestartModalOpen(true);
    setRestartSuccess(false);
    setRestartSeenDisconnect(false);
    setAppliedWithoutRestart(appliedWithoutRestart);
    clearRestartAutoCloseTimer();
    if (appliedWithoutRestart) {
      setRestartSuccess(true);
      restartAutoCloseTimerRef.current = window.setTimeout(() => {
        closeRestartModal();
      }, 5000);
    }
  }, [clearRestartAutoCloseTimer, closeRestartModal]);

  const buildAgentsTeamsFlatConfig = useCallback((payload: AgentsTeamsSavePayload) => {
    const updates: Record<string, string> = {};
    const agentCount = Object.keys(payload.agents).length;
    Object.entries(payload.agents).forEach(([name, agent], idx) => {
      updates[`agent_name_${idx}`] = name;
      updates[`agent_model_${idx}`] = agent.model.ref;
      updates[`agent_skills_${idx}`] = agent.skills.join(',');
    });
    for (let i = agentCount; i < 10; i++) {
      updates[`agent_name_${i}`] = "";
      updates[`agent_model_${i}`] = "";
      updates[`agent_skills_${i}`] = "";
    }
    payload.team.forEach((team, idx) => {
      // 使用与后端一致的键名格式：team_${idx}_name
      updates[`team_${idx}_name`] = team.team_name;
      updates[`team_${idx}_lifecycle`] = team.lifecycle;
      updates[`team_${idx}_teammate_mode`] = team.teammate_mode;
      updates[`team_${idx}_spawn_mode`] = team.spawn_mode;
      updates[`team_${idx}_enable_permissions`] = String(team.enable_permissions);
      updates[`team_${idx}_leader_member_name`] = team.leader.member_name;
      updates[`team_${idx}_leader_display_name`] = team.leader.display_name;
      updates[`team_${idx}_leader_persona`] = team.leader.persona;
      updates[`team_${idx}_leader_agent_key`] = team.leader.agent_key;
      updates[`team_${idx}_teammate_agent_key`] = team.teammate.agent_key;
      updates[`team_${idx}_predefined_members`] = team.predefined_members?.length
        ? JSON.stringify(team.predefined_members)
        : "";
    });
    for (let i = payload.team.length; i < 10; i++) {
      // 使用与后端一致的键名格式：team_${i}_name
      updates[`team_${i}_name`] = "";
      updates[`team_${i}_lifecycle`] = "";
      updates[`team_${i}_teammate_mode`] = "";
      updates[`team_${i}_spawn_mode`] = "";
      updates[`team_${i}_enable_permissions`] = "";
      updates[`team_${i}_leader_member_name`] = "";
      updates[`team_${i}_leader_display_name`] = "";
      updates[`team_${i}_leader_persona`] = "";
      updates[`team_${i}_leader_agent_key`] = "";
      updates[`team_${i}_teammate_agent_key`] = "";
      updates[`team_${i}_predefined_members`] = "";
    }
    return updates;
  }, []);

  const handleAgentsTeamsSave = useCallback(async (payload: AgentsTeamsSavePayload) => {
    const result = await request<{ updated?: string[]; applied_without_restart?: boolean }>(
      'config.set',
      payload as unknown as Record<string, string>
    );
    // 更新前端配置缓存
    const updates = buildAgentsTeamsFlatConfig(payload);
    setServerConfig((prev: Record<string, unknown> | null) => ({ ...prev, ...updates }));
    applyConfigSaveUiState(result?.applied_without_restart === true);
  }, [applyConfigSaveUiState, buildAgentsTeamsFlatConfig, request]);

  const saveAllConfigAndRestart = useCallback(async (payload: ConfigSaveAllPayload) => {
    const isA2UIChange = payload.config && 'a2ui_enabled' in payload.config;
    const result = await request<{ updated?: string[]; applied_without_restart?: boolean }>(
      'config.save_all',
      payload as unknown as Record<string, unknown>
    );
    if (payload.config && 'trajectory_ui_enabled' in payload.config) {
      if (!result?.updated?.includes('trajectory_ui_enabled')) {
        throw new Error(t('config.errors.trajectoryUiUnsupported'));
      }
      setTrajectoryUiEnabled(normalizeTrajectoryUiEnabled(payload.config.trajectory_ui_enabled));
    }
    if (payload.config && 'diagnosis_enabled' in payload.config) {
      if (result?.updated?.includes('diagnosis_enabled')) {
        setDiagnosisEnabled(normalizeDiagnosisEnabled(payload.config.diagnosis_enabled));
      }
    }
    setServerConfig((prev) => {
      const next: Record<string, unknown> = { ...(prev ?? {}) };
      if (payload.config) {
        Object.assign(next, payload.config);
        if (typeof prev?.memory_forbidden_description === 'object' && prev.memory_forbidden_description !== null
            && !Array.isArray(prev.memory_forbidden_description)
            && payload.config.memory_forbidden_description !== undefined) {
          const prevDict = prev.memory_forbidden_description as Record<string, string>;
          const lang = i18n.language || 'zh';
          next.memory_forbidden_description = {
            ...prevDict,
            [lang]: payload.config.memory_forbidden_description,
          };
        }
      }
      if (payload.agents !== undefined || payload.team !== undefined) {
        const agents = payload.agents || {};
        const team = payload.team || [];
        Object.assign(next, buildAgentsTeamsFlatConfig({
          agents,
          team,
        }));
      }
      return next;
    });
    if (isA2UIChange) {
      // Show modal then refresh page after 5 seconds
      setConfigError(null);
      setRestartModalOpen(true);
      setRestartSuccess(true);
      setRestartSeenDisconnect(false);
      setAppliedWithoutRestart(false);
      setA2uiRefreshPending(true);
      clearRestartAutoCloseTimer();
      restartAutoCloseTimerRef.current = window.setTimeout(() => {
        closeRestartModal();
        window.location.reload();
      }, 5000);
    } else {
      applyConfigSaveUiState(result?.applied_without_restart === true);
    }
  }, [applyConfigSaveUiState, buildAgentsTeamsFlatConfig, i18n.language, request, t]);

  useEffect(() => {
    if (!restartModalOpen || restartSuccess) {
      return;
    }
    if (!isConnected) {
      setRestartSeenDisconnect(true);
      return;
    }
    if (restartSeenDisconnect && isConnected) {
      setRestartSuccess(true);
      clearRestartAutoCloseTimer();
      restartAutoCloseTimerRef.current = window.setTimeout(() => {
        closeRestartModal();
      }, 5000);
    }
  }, [
    clearRestartAutoCloseTimer,
    closeRestartModal,
    isConnected,
    restartModalOpen,
    restartSeenDisconnect,
    restartSuccess,
  ]);

  useEffect(() => {
    return () => {
      clearRestartAutoCloseTimer();
      clearSaveToastTimer();
      clearProactiveToastTimer();
    };
  }, [clearProactiveToastTimer, clearRestartAutoCloseTimer, clearSaveToastTimer]);

  useEffect(() => {
    const message = proactiveNotificationMessage?.trim();
    if (!message) return;
    setProactiveToastMessage(message);
    setProactiveToastVisible(true);
    clearProactiveToastTimer();
    proactiveToastTimerRef.current = window.setTimeout(() => {
      setProactiveToastVisible(false);
      setProactiveNotification(null);
      proactiveToastTimerRef.current = null;
    }, 8000);
  }, [clearProactiveToastTimer, proactiveNotificationMessage, setProactiveNotification]);

  useEffect(() => {
    if (!isConnected || initialDataLoaded) {
      return;
    }
    void (async () => {
      await fetchConfig();
      setInitialDataLoaded(true);
    })();
  }, [fetchConfig, initialDataLoaded, isConnected]);

  useEffect(() => {
    if (!isConnected || !routeSessionId) {
      setMissingSessionId(null);
      return;
    }
    void loadSessionMetadata(routeSessionId);
  }, [isConnected, loadSessionMetadata, routeSessionId]);

  // 聊天处理完成后更新本地会话元数据，以便拾取自动生成的标题等更新。
  const prevProcessingBySessionRef = useRef(new Map<string, boolean>());
  useEffect(() => {
    if (!sessionId || sessionId === NEW_CONVERSATION_ID) {
      return;
    }

    const prevProcessing = prevProcessingBySessionRef.current.get(sessionId) ?? false;
    if (prevProcessing && !isProcessing) {
      if (hasPendingQuestion) {
        return;
      }
      void (async () => {
        const session = await loadSessionMetadata(sessionId);
        // 只把普通对话（含长程）刷进侧栏。cron 执行会话已由 chat.final 的
        // loadCronSessions 进定时任务组，再 upsert 会在「对话」下多出一条。
        if (session && belongsInConversationList(session)) {
          useWorkspaceStore.getState().upsertSession(session);
        }
      })();
    }
    prevProcessingBySessionRef.current.set(sessionId, isProcessing);
  }, [sessionId, isProcessing, hasPendingQuestion, loadSessionMetadata]);

  // 连接成功后从服务端同步 preferred_language 到前端显示。
  // 企业版 preferred_language 无独立持久化（personal-only YAML overlay），
  // get_conf 只能读到全局只读 config.yaml 默认 zh；若仍用它覆盖 i18n，
  // 会冲掉 localStorage 里用户刚选的 en，刷新后语言回中文。
  useEffect(() => {
    if (!isConnected || isEnterprise()) return;
    void webRequest<{ preferred_language?: string }>('locale.get_conf')
      .then((payload) => {
        const lang = payload?.preferred_language;
        if (lang === 'zh' || lang === 'en') {
          i18n.changeLanguage(lang);
        }
      })
      .catch(() => {});
  }, [isConnected]);

  /**
   * 发起一次全量历史恢复：订阅 history.message 流 + 发送 history.get，最后一帧 done 后
   * 一次性 replaceHistoryMessages 落库。bootstrap effect 与"切换会话预载"共用这套回放
   * 回调，保证两种入口行为一致——预载在视图翻转前把目标会话消息填进 runtime，翻转后
   * ChatPanel 直接渲染完整时间线，消除"空态 loading → 时间线整块弹出"的切换跳闪；
   * 预载超时/失败则交给 sessionId 变化后的 bootstrap effect 走常规恢复路径兜底。
   * 返回 done：resolve(true)=恢复完成（含空会话），resolve(false)=恢复失败。
   */
  const startHistoryRestore = useCallback((sid: string): { done: Promise<boolean> } => {
    let settleDone!: (ok: boolean) => void;
    const done = new Promise<boolean>((resolve) => { settleDone = resolve; });
    // 只认「还在飞」：结束后若仍因思考段/工具列表判 busy，会 keep-live 跳过
    // reasoning 回放，切走再回来只剩工具、思考丢失。
    const cronLiveBusy = () => {
      if (!sid.startsWith('cron_')) return false;
      const runtime = useChatStore.getState().getRuntime(sid);
      if (!runtime) return false;
      return Boolean(
        runtime.isProcessing ||
        runtime.pendingQuestion ||
        runtime.currentStreamId,
      );
    };
    /** 内存里已有助手正文而 history 本轮缺正文时，禁止整表覆盖抹掉实时气泡。 */
    const cronShouldKeepLiveAgainstThinHistory = (historyMessages: Message[]) => {
      if (!sid.startsWith('cron_')) return false;
      const runtime = useChatStore.getState().getRuntime(sid);
      if (!runtime) return false;
      const memAssistants = runtime.messages.filter(
        (m) => m.role === 'assistant' && String(m.content || '').trim(),
      ).length;
      if (memAssistants === 0) return false;
      const histAssistants = historyMessages.filter(
        (m) => m.role === 'assistant' && String(m.content || '').trim(),
      ).length;
      return memAssistants > histAssistants;
    };
    const restoreHandle = beginHistoryRestore({
      sessionId: sid,
      onReady: (messages, totalPages) => {
        historyRestoreFromPanelHintRef.current = false;
        // "目标完成"回显消息纯前端合成，从未写进后端 session 历史，history.get 拉回来的
        // messages 里不会有它——按时间戳把本地持久化的记录补回去，见
        // hooks/useWebSocket.ts 的 applyIncomingGoal/mergePersistedGoalCompletionMessages。
        // 同时给命中"曾经设置过目标"的 user 消息回填 isGoalObjectiveMessage 徽章标记，
        // 见 stampGoalObjectiveMessages。
        const stamped = stampGoalObjectiveMessages(
          sid,
          mergePersistedGoalCompletionMessages(sid, messages),
        );
        // cron 监听流进行中，或内存正文比 history 更完整：只补消息，不清实时态。
        if (cronLiveBusy() || cronShouldKeepLiveAgainstThinHistory(stamped)) {
          applyHistoryMessagesKeepLive(sid, stamped);
        } else {
          replaceHistoryMessages(sid, stamped);
        }
        const restoredTotalPages = totalPages ?? 1;
        setHistoryPagerMeta(sid, {
          loadedPages: 1,
          totalPages: restoredTotalPages,
        });
        setLoadingHistory(sid, false);
        startBackgroundHistoryPrefetch(sid, 1, restoredTotalPages);
        queueMicrotask(() => {
          if (historyRestoreHandlesRef.current.get(sid) === restoreHandle) {
            historyRestoreHandlesRef.current.delete(sid);
          }
        });
        settleDone(true);
      },
      onEmpty: (emptyTotalPages) => {
        // 全新 cron_* 常先空历史；若已在听流，不能 replace 空列表清掉实时态。
        if (!cronLiveBusy()) {
          replaceHistoryMessages(sid, mergePersistedGoalCompletionMessages(sid, []));
        }
        const restoredTotalPages = emptyTotalPages ?? 1;
        setHistoryPagerMeta(sid, {
          loadedPages: 1,
          totalPages: restoredTotalPages,
        });
        if (historyRestoreFromPanelHintRef.current) {
          historyRestoreFromPanelHintRef.current = false;
          if (!cronLiveBusy()) {
            addMessage(sid, {
              id: `history-restore-empty-${Date.now()}`,
              role: 'system',
              content: tRef.current('sessions.restoreEmpty'),
              timestamp: new Date().toISOString(),
            });
          }
        }
        setLoadingHistory(sid, false);
        startBackgroundHistoryPrefetch(sid, 1, restoredTotalPages);
        if (historyRestoreHandlesRef.current.get(sid) === restoreHandle) {
          historyRestoreHandlesRef.current.delete(sid);
        }
        settleDone(true);
      },
      onToolReplay: (items) => {
        // 监听流已有工具态时不要用历史回放盖掉。
        if (cronLiveBusy()) return;
        clearSubtasks(sid);
        for (const item of items) {
          if (item.kind === 'tool_call') {
            const n = normalizeToolCallPayload(item.payload);
            addToolCall(
              sid,
              {
                id: n.id,
                name: n.name,
                arguments: n.arguments,
                description: n.description,
                formatted_args: n.formatted_args,
                display_name: n.display_name,
                source_skill: n.source_skill,
                memberName: n.memberName,
              },
              { startedAt: item.at }
            );
          } else {
            const n = normalizeToolResultPayload(item.payload);
            addToolResult(
              sid,
              {
                toolName: n.toolName,
                result: n.result,
                success: n.success,
                toolCallId: n.toolCallId,
                summary: n.summary,
                skillTree: n.skillTree,
                ...(n.mcpApp ? { mcpApp: n.mcpApp } : {}),
                ...(n.timedOut ? { timedOut: true } : {}),
                ...(n.beamSearch ? { beamSearch: n.beamSearch } : {}),
              },
              { updatedAt: item.at }
            );
          }
        }
        settleHistoricalToolExecutions(sid);
      },
      onHarnessReplay: (items: HistoryHarnessReplayItem[]) => {
        if (cronLiveBusy()) return;
        const harnessStore = useHarnessStore.getState();
        const harnessRuntime = harnessStore.getRuntime(sid);
        for (const item of items) {
          if (item.kind === 'harness_message') {
            const content = typeof item.payload.content === 'string' ? item.payload.content : '';
            const stage = typeof item.payload.stage === 'string' ? item.payload.stage : undefined;
            if (content) {
              harnessStore.addHarnessMessage(sid, content, stage);
              // Update stage result with running status and label from message
              if (stage) {
                const existingStage = harnessRuntime?.stageResults.find((s) => s.stage === stage);
                if (existingStage?.status !== 'running') {
                  harnessStore.updateStageResult(sid, {
                    stage,
                    stageLabel: content,
                    status: 'running',
                    messages: [],
                    metrics: {},
                  });
                }
              }
            }
          } else if (item.kind === 'harness_stage_result') {
            const stage = typeof item.payload.stage === 'string' ? item.payload.stage : '';
            const status = typeof item.payload.status === 'string' ? item.payload.status : 'success';
            const error = typeof item.payload.error === 'string' ? item.payload.error : undefined;
            const messages = Array.isArray(item.payload.messages) ? item.payload.messages : [];
            const metrics = item.payload.metrics || {};
            if (stage) {
              harnessStore.updateStageResult(sid, {
                stage,
                status: status as 'success' | 'failed' | 'timeout',
                error,
                messages,
                metrics,
              });
            }
          }
        }
      },
      onReasoningReplay: (items) => {
        if (cronLiveBusy()) return;
        restoreReasoningSegments(sid, items);
      },
      onAskUserReplay: (question) => {
        // 监听流已挂审批卡时保留实时卡；否则按历史回放。
        if (cronLiveBusy() && useChatStore.getState().getRuntime(sid)?.pendingQuestion) {
          return;
        }
        if (question) {
          if (
            !shouldAcceptCronAskUserQuestion(sid, {
              request_id: question.request_id,
              source: question.source,
            })
          ) {
            return;
          }
          const askRid = String(question.request_id || '').trim();
          if (askRid && isCronAskUserDismissed(sid, askRid)) {
            return;
          }
          const runtime = useChatStore.getState().getRuntime(sid);
          const hasAssistant = (runtime?.messages ?? []).some(
            (m: { role?: string; content?: string }) =>
              m.role === 'assistant' && String(m.content || '').trim(),
          );
          // keep-live 时窗口里往往已有续跑正文，而 history 尚未带上 answered/final，
          // materialize 会把 permission 卡当成仍 pending——有终态正文则不再挂卡。
          if (
            question.source === 'permission_interrupt' &&
            hasAssistant &&
            !runtime?.pendingQuestion
          ) {
            if (askRid) {
              dismissCronAskUser(sid, askRid);
            }
            return;
          }
        }
        // replaceHistoryMessages 会把 pendingQuestion 清掉；回放必须在它之后。
        setPendingQuestion(sid, question);
        if (question) {
          setProcessing(sid, true);
          setThinking(sid, false);
        }
      },
      onError: (message) => {
        console.warn('[history.restore]', message);
        setLoadingHistory(sid, false);
        settleDone(false);
      },
    });
    historyRestoreHandlesRef.current.set(sid, restoreHandle);

    // 调用历史会话接口
    void (async () => {
      try {
        await request(HISTORY_GET_METHOD, {
          session_id: sid,
          page_idx: 1,
        });
      } catch (error) {
        historyRestoreFromPanelHintRef.current = false;
        restoreHandle.dispose();
        if (historyRestoreHandlesRef.current.get(sid) === restoreHandle) {
          historyRestoreHandlesRef.current.delete(sid);
        }
        // 发生错误时，设置 historyPagerMeta 为 null，显示欢迎信息
        setHistoryPagerMeta(sid, null);
        console.error('Failed to load history:', error);
        setLoadingHistory(sid, false);
        // 忽略 "invalid page_idx or session history not found" 错误，因为这是新会话的正常情况
        const errorMessage = error instanceof Error ? error.message : String(error);
        if (sessionIdRef.current === sid && !errorMessage.includes('invalid page_idx or session history not found')) {
          clearMessages(sid);
          addMessage(sid, {
            id: `history-load-failed-${Date.now()}`,
            role: 'system',
            content: tRef.current('sessions.errors.restoreFailed', { sessionId: sid }),
            timestamp: new Date().toISOString(),
          });
        }
        settleDone(false);
      }
    })();
    return { done };
  }, [
    request,
    addMessage,
    addToolCall,
    addToolResult,
    settleHistoricalToolExecutions,
    clearMessages,
    clearSubtasks,
    setLoadingHistory,
    setHistoryPagerMeta,
    replaceHistoryMessages,
    applyHistoryMessagesKeepLive,
    restoreReasoningSegments,
    startBackgroundHistoryPrefetch,
    setPendingQuestion,
    setProcessing,
    setThinking,
  ]);

  // 轮询兜底刷新：企业版 HTTP 无 cron 结果 push。syncJobRuns 在当前窗口属于
  // 刚跑完的任务时投递刷新（不要求它仍是任务上的最新会话）。
  const pendingActiveHistoryRefresh = useCronStore((s) => s.pendingActiveHistoryRefresh);
  useEffect(() => {
    if (!pendingActiveHistoryRefresh) return;
    // consume 物先置空再判断，保证 effect 幂等、不会因同一值重复触发
    const sid = useCronStore.getState().consumeActiveHistoryRefresh();
    if (!sid) return;
    // 仅当该会话仍是当前激活会话时刷新，避免竞态下刷新到已切走的会话
    if (useChatStore.getState().activeSessionId !== sid) return;
    startHistoryRestore(sid);
  }, [pendingActiveHistoryRefresh, startHistoryRestore]);

  // 企业版 HTTP 不在网关 WebSocket 上。为当前 cron_* 与仍在 processing 的 cron
  // 维持 live；切走不拆仍在跑的订阅，否则收不到 processing_status=false 会干转。
  useEffect(() => bindCronLiveWatchLifecycle(), []);

  // 未经 performSessionRestore 进入会话的路径（首屏直开、浏览器前进 / 后退）同样以后端为准：
  // 拉取完成前显示“未知”，不沿用上一个会话的模式或本地缓存的偏好。
  useEffect(() => {
    if (!enterpriseMode || !isConnected) return;
    if (!sessionId || sessionId === NEW_CONVERSATION_ID) return;
    if (enterprisePermissionLoadedForRef.current === sessionId) return;
    updateEnterprisePermission(enterprisePermissionRef.current, true);
    void loadEnterprisePermissionForSession(sessionId);
  }, [enterpriseMode, isConnected, loadEnterprisePermissionForSession, sessionId, updateEnterprisePermission]);

  // 当会话 ID 变化或页面加载时，自动加载历史会话
  useEffect(() => {
    if (!isConnected || !sessionId || sessionId === NEW_CONVERSATION_ID) return;
    
    if (sessionIdsCreatedInThisPageRef.current.has(sessionId)) {
      setHistoryPagerMeta(sessionId, null);
      setHistoryLoadingMore(false);
      setLoadingHistory(sessionId, false);
      return;
    }

    // 新建会话时跳过历史加载
    const isNew = useChatStore.getState().runtimes[sessionId]?.isNewSession ?? false;
    if (isNew) {
      useChatStore.getState().setNewSession(sessionId, false);
      setHistoryPagerMeta(sessionId, null);  // 新会话无历史，不显示分页栏
      setLoadingHistory(sessionId, false);
      return;
    }

    // 当前页面新建的会话已在上方复用实时内存数据；对于其他会话，
    // historyPagerMeta 表示已完成 history 首屏恢复，可直接复用并继续补齐剩余分页。
    const existingRuntime = useChatStore.getState().getRuntime(sessionId);
    if (existingRuntime && existingRuntime.historyPagerMeta) {
      setLoadingHistory(sessionId, false);
      startBackgroundHistoryPrefetch(
        sessionId,
        existingRuntime.historyPagerMeta.loadedPages,
        existingRuntime.historyPagerMeta.totalPages
      );
      return;
    }

    // 清理之前的历史加载句柄
    disposeInFlightHistoryHandles(sessionId);
    setHistoryPagerMeta(sessionId, null);
    setHistoryLoadingMore(false);
    
    setLoadingHistory(sessionId, true);
    startHistoryRestore(sessionId);
  }, [
    isConnected,
    sessionId,
    historyBootstrapKey,
    disposeInFlightHistoryHandles,
    setLoadingHistory,
    setHistoryPagerMeta,
    startHistoryRestore,
  ]);

  // 会话切换/页面加载时主动拉一次当前 Goal 状态（协议文档 v2 §11 推荐流程）——不然刷新页面
  // 后 GoalBar 要等下一次 goal.updated 推送才会重新出现，目标 paused/静默期时甚至会一直缺失
  // （2026-07-21 真机联调发现，见 backend-requests.md #1 末尾）。新会话（promoted from 'new'）
  // 同样可能已经有 Goal（欢迎页 armed 流程可以直接创建），不跳过。
  // get 完如果 status 是 active，按 §11 第4步再补发一次流式 resume——不是"目标被暂停了要恢复"，
  // 是"重新抢一次输出听筒"：切会话/刷新导致之前监听后端输出的那条连接断了，目标可能还在后台跑，
  // 这时候没人在听它的实时输出（chat.delta/chat.reasoning 等）。resume 对一个本来就 active 的
  // 目标发是幂等的（状态不会变），抢到听筒就能继续收到实时输出，抢不到收 runtime.accepted，
  // 都不算错误。
  useEffect(() => {
    if (!isConnected || !sessionId || sessionId === NEW_CONVERSATION_ID) return;
    void (async () => {
      await refreshGoal(sessionId);
      // 等 get 落地这段时间里用户可能已经切到别的会话，避免对着旧会话发 resume。
      if (sessionIdRef.current !== sessionId) return;
      const goal = useGoalStore.getState().runtimes[sessionId]?.goal;
      if (goal?.status === 'active') {
        void resumeGoal(sessionId);
      }
    })();
  }, [isConnected, sessionId, refreshGoal, resumeGoal]);

  const requestComposerFocus = useCallback(() => {
    setComposerFocusNonce((nonce) => nonce + 1);
  }, []);

  const enterNewConversation = useCallback((targetMode: AgentMode = mode, options: NewConversationOptions = {}) => {
    const currentSessionId = sessionIdRef.current;
    const currentRuntime = useSessionStore.getState().getRuntime(currentSessionId);
    const pendingNewRuntime = useSessionStore.getState().getRuntime(NEW_CONVERSATION_ID);
    const shouldRestorePendingNewConversation =
      currentSessionId !== NEW_CONVERSATION_ID
      && pendingNewConversationRef.current
      && Boolean(pendingNewRuntime);
    newConversationPreviousSessionRef.current =
      currentSessionId && currentSessionId !== NEW_CONVERSATION_ID
        ? {
          sessionId: currentSessionId,
          mode: currentRuntime?.mode ?? mode,
        }
        : null;
    // 返回尚未发送的新建任务时，恢复该临时会话自己的模式和模型；真正开始一个新任务时，
    // 仍固定使用配置的默认模型，不继承当前正式会话手动切换过的模型。
    // 默认模型列表尚未加载完成时兜底沿用当前会话的模型，避免新会话没有模型可用。
    const { mode: nextMode, selectedModelName } = resolveNewConversationEntrySettings(
      targetMode,
      useSessionStore.getState().defaultModelName,
      currentRuntime?.selectedModelName ?? null,
      shouldRestorePendingNewConversation ? pendingNewRuntime : null,
    );
    const selectedProject = options.project ?? useWorkspaceStore.getState().selectedProject;
    const projectDir = options.project?.project_dir ?? selectedProject?.project_dir ?? null;
    disposeInFlightHistoryHandles(
      currentSessionId !== NEW_CONVERSATION_ID ? currentSessionId : undefined,
    );
    setHistoryLoadingMore(false);
    resetNewConversationRuntime({ mode: nextMode, selectedModelName, projectDir });
    // 新建会话页展示的是“本地偏好”，尚未关联任何服务端会话，不存在未知态。
    if (enterpriseMode) updateEnterprisePermission(enterprisePermissionRef.current, false);
    if (options.initialInputValue) {
      useChatStore.getState().setInputValue(NEW_CONVERSATION_ID, options.initialInputValue);
    }
    if (options.preserveProject) {
      preserveSelectedProjectOnChatNewRef.current = true;
      newConversationProjectRef.current = selectedProject
        ? {
          project_id: selectedProject.project_id,
          project_dir: selectedProject.project_dir,
        }
        : null;
    } else {
      newConversationProjectRef.current = null;
      setSelectedProject(null);
    }
    sessionIdRef.current = NEW_CONVERSATION_ID;
    setSessionId(NEW_CONVERSATION_ID);
    setCurrentSession(null);
    setTeamAreaExpanded(false);
    navigate({ kind: 'chat-new' });
    setActiveNav('chat');
    requestComposerFocus();
  }, [disposeInFlightHistoryHandles, enterpriseMode, mode, navigate, requestComposerFocus, setCurrentSession, setSelectedProject, setTeamAreaExpanded, updateEnterprisePermission]);

  const handleNewSession = useCallback(async (options?: NewConversationOptions) => {
    enterNewConversation(mode, options);
  }, [enterNewConversation, mode]);

  // 切换模式
  const handleSwitchMode = useCallback((targetMode: AgentMode) => {
    const currentId = sessionIdRef.current;
    if (useChatStore.getState().getRuntime(currentId)?.isProcessing) return;
    if (currentId === NEW_CONVERSATION_ID) {
      setMode(NEW_CONVERSATION_ID, targetMode);
      return;
    }
    enterNewConversation(targetMode);
  }, [enterNewConversation, setMode]);

  /**
   * 专家团绑定前：保证有真实 session（欢迎页 ``new`` 会先 session.create），
   * 再交给 ``team.binding.create`` + ``team.session.bind``。
   */
  const ensureSessionForExpertTeam = useCallback(async (): Promise<string> => {
    const currentSessionId = sessionIdRef.current;
    if (currentSessionId && currentSessionId !== NEW_CONVERSATION_ID) {
      setMode(currentSessionId, 'team');
      return currentSessionId;
    }

    if (creatingSessionRef.current) {
      throw new Error(t('multiSession.errors.create'));
    }
    creatingSessionRef.current = true;
    setMode(NEW_CONVERSATION_ID, 'team');
    const newRuntime = useSessionStore.getState().getRuntime(NEW_CONVERSATION_ID);
    const runtimeSettings = {
      mode: 'team' as AgentMode,
      selectedModelName: useSessionStore.getState().getEffectiveModelName(NEW_CONVERSATION_ID),
      projectDir: newRuntime?.projectDirectory ?? null,
    };
    const baseWorkContext = getWorkContextForSession(NEW_CONVERSATION_ID);
    const preservedProject = newConversationProjectRef.current;
    const workContext = {
      project_id: baseWorkContext.project_id || preservedProject?.project_id,
      project_dir: baseWorkContext.project_dir || preservedProject?.project_dir,
      work_mode: useWorkspaceStore.getState().workMode,
    };
    // 标题必须先空着：首条用户消息才会按内容自动命名（前后端都认 empty title）。
    // 写死「专家团」/「未命名对话」都会挡住自动改名。
    try {
      const createParams: Record<string, unknown> = {
        create_token: generateUuidV4(),
        mode: 'team',
        is_swarm: true,
        title: '',
        work_mode: workContext.work_mode,
      };
      const previousSession = newConversationPreviousSessionRef.current;
      if (previousSession) {
        createParams.previous_session_id = previousSession.sessionId;
        createParams.previous_mode = previousSession.mode;
      }
      if (runtimeSettings.selectedModelName) {
        createParams.model_name = runtimeSettings.selectedModelName;
      }
      if (workContext.project_id) {
        createParams.project_id = workContext.project_id;
      }
      if (workContext.project_dir) {
        createParams.project_dir = workContext.project_dir;
      }
      const created = await createConversationSession(request, createParams);
      const newSid = created.session_id;
      await applyPermissionToNewSession(newSid);
      const createdSession = registerCreatedConversation(
        created.session_id,
        runtimeSettings,
        Date.now(),
        '',
        {
          project_id: created.project_id || workContext.project_id,
          project_dir: created.project_dir || workContext.project_dir,
          work_mode: created.work_mode || workContext.work_mode,
        },
      );
      const pendingSkills = useSessionStore.getState().getRuntime(NEW_CONVERSATION_ID)?.selectedSkills ?? [];
      pendingSkills.forEach((skill) => useSessionStore.getState().addSelectedSkill(newSid, skill));
      useSessionStore.getState().clearSelectedSkills(NEW_CONVERSATION_ID);
      if (usePlanStore.getState().isActive(NEW_CONVERSATION_ID)) {
        usePlanStore.getState().setActive(newSid, true, {
          explicitEntry: usePlanStore
            .getState()
            .hasPendingExplicitEntry(NEW_CONVERSATION_ID),
        });
      }
      usePlanStore.getState().removeRuntime(NEW_CONVERSATION_ID);
      pendingNewConversationRef.current = false;
      useSessionStore.getState().removeRuntime(NEW_CONVERSATION_ID);
      useWorkspaceStore.getState().upsertSession(createdSession, { isNew: true });
      sessionIdsCreatedInThisPageRef.current.add(newSid);
      useChatStore.getState().setProcessing(NEW_CONVERSATION_ID, false);
      // 只建会话、尚未发消息，不要留在 processing
      useChatStore.getState().setProcessing(newSid, false);
      sessionIdRef.current = newSid;
      setSessionId(newSid);
      useChatStore.getState().setActiveSessionId(newSid);
      navigate({ kind: 'chat-session', sessionId: newSid }, { replace: true });
      newConversationProjectRef.current = null;
      newConversationPreviousSessionRef.current = null;
      return newSid;
    } catch (error) {
      console.error('Failed to create conversation for expert team bind:', error);
      const quotaHit = isWorkspaceQuotaError(error);
      setCreateErrorNotice(quotaHit
        ? {
          title: t('multiSession.errors.quotaExceededTitle'),
          message: t('multiSession.errors.quotaExceeded'),
        }
        : { title: t('multiSession.errors.create') });
      throw error instanceof Error ? error : new Error(t('multiSession.errors.create'));
    } finally {
      creatingSessionRef.current = false;
    }
  }, [applyPermissionToNewSession, navigate, request, setMode, t]);

  const handleSendMessage = useCallback(async (content: string, mediaItems?: MediaItem[]) => {
    const currentSessionId = sessionIdRef.current;
    if (!currentSessionId) return;
    if (currentSessionId === NEW_CONVERSATION_ID) {
      if (creatingSessionRef.current) return;
      creatingSessionRef.current = true;
      useChatStore.getState().setProcessing(NEW_CONVERSATION_ID, true);
      const newRuntime = useSessionStore.getState().getRuntime(NEW_CONVERSATION_ID);
      const runtimeSettings = {
        mode: newRuntime?.mode ?? mode,
        selectedModelName: useSessionStore.getState().getEffectiveModelName(NEW_CONVERSATION_ID),
        projectDir: newRuntime?.projectDirectory ?? null,
      };
      const baseWorkContext = getWorkContextForSession(NEW_CONVERSATION_ID);
      const preservedProject = newConversationProjectRef.current;
      const workContext = {
        project_id: baseWorkContext.project_id || preservedProject?.project_id,
        project_dir: baseWorkContext.project_dir || preservedProject?.project_dir,
        work_mode: useWorkspaceStore.getState().workMode,
      };
      try {
        const createParams: Record<string, unknown> = {
          create_token: generateUuidV4(),
          mode: runtimeSettings.mode,
          is_swarm: runtimeSettings.mode === 'team',
          title: createConversationTitle(content).slice(0, 100),
          work_mode: workContext.work_mode,
        };
        const previousSession = newConversationPreviousSessionRef.current;
        if (previousSession) {
          createParams.previous_session_id = previousSession.sessionId;
          createParams.previous_mode = previousSession.mode;
        }
        if (runtimeSettings.selectedModelName) {
          createParams.model_name = runtimeSettings.selectedModelName;
        }
        if (workContext.project_id) {
          createParams.project_id = workContext.project_id;
        }
        if (workContext.project_dir) {
          createParams.project_dir = workContext.project_dir;
        }
        const created = await createConversationSession(request, createParams);
        const newSid = created.session_id;
        // 必须在发送首条消息前完成授权模式设置，否则首条消息可能按默认权限执行。
        await applyPermissionToNewSession(newSid);
        const createdSession = registerCreatedConversation(
          created.session_id,
          runtimeSettings,
          Date.now(),
          content,
          {
            project_id: created.project_id || workContext.project_id,
            project_dir: created.project_dir || workContext.project_dir,
            work_mode: created.work_mode || workContext.work_mode,
          },
        );
        // 迁移 'new' 会话的已选技能到新会话
        const pendingSkills = useSessionStore.getState().getRuntime(NEW_CONVERSATION_ID)?.selectedSkills ?? [];
        pendingSkills.forEach((skill) => useSessionStore.getState().addSelectedSkill(newSid, skill));
        useSessionStore.getState().clearSelectedSkills(NEW_CONVERSATION_ID);
        // Plan 开关是按 session 存的。欢迎页上开关记在 'new' 名下，这里必须搬到真实
        // 会话，否则 sendMessage 取到的是新会话的默认值 false，这条消息就不会带
        // `.plan`，整个 Plan 流程（只读约束、计划审批弹窗）全都不会触发。
        if (usePlanStore.getState().isActive(NEW_CONVERSATION_ID)) {
          // 连"用户手动打开开关"这个一次性标记一起搬过去：欢迎页那次点击就是显式
          // 进入 Plan，标记决定这条消息是否带 plan_entry_source。
          usePlanStore.getState().setActive(newSid, true, {
            explicitEntry: usePlanStore
              .getState()
              .hasPendingExplicitEntry(NEW_CONVERSATION_ID),
          });
        }
        usePlanStore.getState().removeRuntime(NEW_CONVERSATION_ID);
        pendingNewConversationRef.current = false;
        useSessionStore.getState().removeRuntime(NEW_CONVERSATION_ID);
        useWorkspaceStore.getState().upsertSession(createdSession, { isNew: true });
        sessionIdsCreatedInThisPageRef.current.add(newSid);
        useChatStore.getState().setProcessing(NEW_CONVERSATION_ID, false);
        sessionIdRef.current = newSid;
        setSessionId(newSid);
        navigate({ kind: 'chat-session', sessionId: newSid }, { replace: true });
        const goalArmedOnNew = useGoalStore.getState().runtimes[NEW_CONVERSATION_ID]?.armed ?? false;
        useGoalStore.getState().setArmed(NEW_CONVERSATION_ID, false);
        if (goalArmedOnNew) {
          // 欢迎页 "+" 选了「目标」：这条内容不走普通 chat.send，
          // 本地落一条 user 消息（供徽章匹配）后改调 command.goal（见 InputArea.tsx 的同款分流逻辑）
          useChatStore.getState().addMessage(newSid, {
            id: `user-${Date.now()}`,
            role: 'user',
            content,
            timestamp: new Date().toISOString(),
            isGoalObjectiveMessage: true,
          });
          setGoalObjective(newSid, content);
        } else {
          const harnessId = rsiEnabled ? rsiHarnessDrafts[currentSessionId] : undefined;
          const sent = await sendMessage(content, newSid, mediaItems, harnessId);
          if (sent && harnessId !== undefined) {
            setRsiHarnessDrafts(({ [currentSessionId]: _draft, ...rest }) => ({ ...rest, [newSid]: harnessId }));
          }
          if (!sent) {
            useChatStore.getState().setInputValue(newSid, content);
          }
        }
        newConversationProjectRef.current = null;
        newConversationPreviousSessionRef.current = null;
      } catch (error) {
        useChatStore.getState().setProcessing(NEW_CONVERSATION_ID, false);
        useChatStore.getState().setThinking(NEW_CONVERSATION_ID, false);
        useChatStore.getState().setInputValue(NEW_CONVERSATION_ID, content);
        console.error('Failed to create conversation:', error);
        const quotaHit = isWorkspaceQuotaError(error);
        setCreateErrorNotice(quotaHit
          ? {
            title: t('multiSession.errors.quotaExceededTitle'),
            message: t('multiSession.errors.quotaExceeded'),
          }
          : { title: t('multiSession.errors.create') });
      } finally {
        creatingSessionRef.current = false;
      }
      return;
    }
    disposeInFlightHistoryHandles(currentSessionId);
    const sent = await sendMessage(
      content, currentSessionId, mediaItems, rsiEnabled ? rsiHarnessDrafts[currentSessionId] : undefined,
    );
    if (sent) {
      const sessionState = useSessionStore.getState();
      const session =
        sessionState.currentSession?.session_id === currentSessionId
          ? sessionState.currentSession
          : sessionState.sessions.find((item) => item.session_id === currentSessionId);
      await useWorkspaceStore.getState().refreshSessionWorkspace(session);
    } else {
      useChatStore.getState().setInputValue(currentSessionId, content);
    }
  }, [applyPermissionToNewSession, disposeInFlightHistoryHandles, mode, navigate, request, rsiEnabled, rsiHarnessDrafts, sendMessage, setGoalObjective, t]);

  const handlePersistMedia = useCallback((content: string, mediaItems: MediaItem[]) => {
    const currentSessionId = sessionIdRef.current;
    if (!currentSessionId || currentSessionId === NEW_CONVERSATION_ID) {
      return Promise.reject(new Error('会话未就绪，请稍后重试'));
    }
    return persistMedia(content, currentSessionId, mediaItems);
  }, [persistMedia]);

  const handlePersistDocuments = useCallback((content: string, mediaItems: MediaItem[]) => {
    const currentSessionId = sessionIdRef.current;
    if (!currentSessionId || currentSessionId === NEW_CONVERSATION_ID) {
      return Promise.reject(new Error('会话未就绪，请稍后重试'));
    }
    return persistDocuments(content, currentSessionId, mediaItems);
  }, [persistDocuments]);

  useEffect(() => {
    return setA2UIActionHandler((message) => {
      const currentSessionId = sessionIdRef.current;
      if (!currentSessionId || currentSessionId === NEW_CONVERSATION_ID) return;
      return sendStructuredChatContent(
        buildA2UIClientEventContent(message),
        currentSessionId,
      );
    });
  }, [sendStructuredChatContent]);

  useEffect(() => setMcpAppMessageHandler(async (targetSessionId, content) => {
    if (!targetSessionId || targetSessionId === NEW_CONVERSATION_ID) return false;
    const runtime = useChatStore.getState().getRuntime(targetSessionId);
    if (runtime?.isProcessing || runtime?.queuePaused) return false;
    return sendMessage(content, targetSessionId);
  }), [sendMessage]);

  const handleInterrupt = useCallback((newInput?: string) => {
    const currentSessionId = sessionIdRef.current;
    if (!currentSessionId || currentSessionId === NEW_CONVERSATION_ID) return;
    const trimmed = newInput?.trim();
    if (!trimmed) return;
    void supplement(currentSessionId, trimmed);
  }, [supplement]);

  const handleCancel = useCallback(() => {
    const currentSessionId = sessionIdRef.current;
    if (!currentSessionId || currentSessionId === NEW_CONVERSATION_ID) return;
    // 目标是否 active 决定停止按钮要不要顺带把目标转为 paused——约定行为：其它状态
    // （paused/blocked/completed/无目标）下，停止只结束会话，不碰目标本身。
    const isGoalActive = useGoalStore.getState().runtimes[currentSessionId]?.goal?.status === 'active';
    if (mode === 'team') {
      void pause(currentSessionId);
      if (isGoalActive) void pauseGoal(currentSessionId);
      return;
    }
    // agent 模式下有队列任务时，暂停队列自动发送
    if (mode === 'agent') {
      const runtime = useChatStore.getState().getRuntime(currentSessionId);
      if (runtime && runtime.taskQueue.length > 0) {
        useChatStore.getState().setQueuePaused(currentSessionId, true);
      }
    }
    void cancel(currentSessionId);
    if (isGoalActive) void pauseGoal(currentSessionId);
  }, [cancel, mode, pause, pauseGoal]);

  /**
   * 删除目标：active 时除了清目标，还要顺带结束当前会话输出——复用停止按钮同一套中断调用
   * （team 走 pause、其余走 cancel）。先清目标再补发中断，避免目标还没清掉那个空档被
   * "ACTIVE 目标保持交互打开"的后端逻辑又续上一轮。非 active 状态下只清目标，不打断当前
   * 会话（如果还有一轮在自然跑完，让它继续）。
   */
  const handleClearGoal = useCallback(
    (sessionId: string) => {
      const isGoalActive = useGoalStore.getState().runtimes[sessionId]?.goal?.status === 'active';
      void clearGoal(sessionId);
      if (!isGoalActive) return;
      if (mode === 'team') {
        void pause(sessionId);
      } else {
        void cancel(sessionId);
      }
    },
    [cancel, clearGoal, mode, pause]
  );

  const handleUserAnswer = useCallback((
    requestId: string,
    answers: UserAnswer[],
    source?: string,
    status?: UserAnswerStatus,
  ) => {
    const currentSessionId = sessionIdRef.current;
    if (!currentSessionId || currentSessionId === NEW_CONVERSATION_ID) {
      return Promise.resolve(false);
    }
    return sendUserAnswer(currentSessionId, requestId, answers, source, status);
  }, [sendUserAnswer]);

  const handleLoadMoreHistory = useCallback(async () => {
    if (!historyPagerMeta) return;
    if (historyLoadingSessionsRef.current.has(sessionId) || historyPagerMeta.loadedPages >= historyPagerMeta.totalPages) return;

    const sid = sessionId;
    const nextPage = historyPagerMeta.loadedPages + 1;
    const fallbackTotal = historyPagerMeta.totalPages;
    const prevToken = historyBackgroundPrefetchTokensRef.current.get(sid) ?? 0;
    const token = prevToken + 1;
    historyBackgroundPrefetchTokensRef.current.set(sid, token);
    historyLoadingSessionsRef.current.add(sid);
    setHistoryRetryAvailable(sid, false);
    setHistoryLoadingMore(true);
    setLoadingHistory(sid, true);
    let page: LoadedHistoryPage | null = null;
    try {
      page = await fetchHistoryPageResult(sid, nextPage, fallbackTotal);
      if (
        page &&
        token === historyBackgroundPrefetchTokensRef.current.get(sid)
      ) {
        applyLoadedHistoryPage(sid, page);
      }
    } finally {
      historyLoadingSessionsRef.current.delete(sid);
      setHistoryLoadingMore(false);
      setLoadingHistory(sid, false);
    }
    if (token !== historyBackgroundPrefetchTokensRef.current.get(sid)) {
      return;
    }
    if (!page) {
      setHistoryRetryAvailable(sid, true);
      return;
    }
    startBackgroundHistoryPrefetch(sid, page.pageIdx, page.totalPages);
  }, [
    applyLoadedHistoryPage,
    fetchHistoryPageResult,
    historyPagerMeta,
    sessionId,
    setHistoryRetryAvailable,
    setLoadingHistory,
    startBackgroundHistoryPrefetch,
  ]);

  const chatHistoryPager = useMemo(() => {
    if (!historyPagerMeta) return null;
    return {
      loadedPages: historyPagerMeta.loadedPages,
      totalPages: historyPagerMeta.totalPages,
      loadingMore: historyLoadingMore,
      prepending: historyPrepending,
      retryAvailable: historyRetrySessions.has(sessionId),
      onLoadMore: handleLoadMoreHistory,
    };
  }, [
    handleLoadMoreHistory,
    historyLoadingMore,
    historyPagerMeta,
    historyPrepending,
    historyRetrySessions,
    sessionId,
  ]);

  const performSessionRestore = useCallback(
    async (
      targetSessionId: string,
      targetMode?: string,
      targetSession?: Session,
      options?: { skipHistoryLoad?: boolean; seedUserMessage?: string },
    ) => {
      const previousSessionId = sessionIdRef.current;
      const previousMode =
        useSessionStore.getState().getRuntime(previousSessionId)?.mode ?? mode;
      const resolvedMode = targetMode ?? targetSession?.mode ?? previousMode;
      disposeInFlightHistoryHandles(targetSessionId);
      const existingRuntime = useChatStore.getState().getRuntime(targetSessionId);
      if (!existingRuntime) {
        useChatStore.getState().ensureRuntime(targetSessionId);
        setProcessing(targetSessionId, false);
        setThinking(targetSessionId, false);
        setPaused(targetSessionId, false);
        clearTeamRuntimeState(targetSessionId);
        clearMessages(targetSessionId);
        clearTodos(targetSessionId);
        clearSubtasks(targetSessionId);
        resetHarnessStore(targetSessionId);
        historyRestoreFromPanelHintRef.current = true;
      }
      // 确保 session runtime 存在；否则 useSessionStore.setMode 会因找不到 runtime 而直接跳过，
      // 导致从会话页签恢复后前端 mode 不会切换到目标会话对应的 mode。
      ensureSessionRuntimes(targetSessionId);
      // historyLoadingMore 是全局单例（非按会话），切换后一律复位，避免上一会话遗留的
      // "加载更多"转圈挂到新会话上。但 historyPagerMeta 是按会话的"历史已完整加载"标记：
      // 目标会话已加载过就别清——清了会让翻转后的 bootstrap effect 把它当成从未加载过而
      // 整页重拉历史，replaceHistoryMessages 换掉整条时间线（render key 重排+滚动效果
      // 重跑），这就是"切回已访问会话时的跳闪"。只有即将走预载/重载路径的会话才清旧状态。
      setHistoryLoadingMore(false);
      // 立即执行打开的全新 cron_*：预载仍可走 history（用于补任务内容 user 消息），
      // 但 restore 路径会 keep-live，避免清掉监听流。这里先标 processing，时间线不要「已完成」。
      if (options?.skipHistoryLoad && targetSessionId.startsWith('cron_')) {
        historyRestoreFromPanelHintRef.current = false;
        setProcessing(targetSessionId, true);
        setThinking(targetSessionId, false);
        const seed = String(options.seedUserMessage || '').trim();
        if (seed) {
          const runtime = useChatStore.getState().getRuntime(targetSessionId);
          const hasUser = Boolean(runtime?.messages.some((m) => m.role === 'user'));
          if (!hasUser) {
            addMessage(targetSessionId, {
              id: `cron-seed-${targetSessionId}`,
              role: 'user',
              content: seed,
              timestamp: new Date().toISOString(),
            });
          }
        }
      }
      // 切回已跑完但仍标 processing 的 cron_*（连点立即执行切走漏收尾）：
      // job.last_session_id 已指向本会话则强制收口，否则 keep-live 会永远转圈。
      if (
        targetSessionId.startsWith('cron_') &&
        existingRuntime &&
        !options?.skipHistoryLoad &&
        existingRuntime.isProcessing &&
        !existingRuntime.pendingQuestion
      ) {
        const finishedOnServer = useCronStore
          .getState()
          .jobs.some((job) => (job.last_session_id || '').trim() === targetSessionId);
        if (finishedOnServer) {
          settleCronSessionRuntime(targetSessionId);
        }
      }
      // 已结束的 cron_*：切回时强制重拉历史。内存里可能只有思考/工具、缺正文，
      // 且旧 historyPagerMeta 会让 bootstrap 直接跳过恢复。
      const cronRuntimeAfterSettle = useChatStore.getState().getRuntime(targetSessionId);
      const cronNeedsHistoryReload =
        Boolean(targetSessionId.startsWith('cron_')) &&
        Boolean(cronRuntimeAfterSettle || existingRuntime) &&
        !options?.skipHistoryLoad &&
        !cronRuntimeAfterSettle?.isProcessing &&
        !cronRuntimeAfterSettle?.pendingQuestion &&
        !cronRuntimeAfterSettle?.currentStreamId;
      if (cronNeedsHistoryReload) {
        setHistoryPagerMeta(targetSessionId, null);
      }
      const willLoadHistory =
        !options?.skipHistoryLoad &&
        (!(cronRuntimeAfterSettle ?? existingRuntime)?.historyPagerMeta || cronNeedsHistoryReload) &&
        !(cronRuntimeAfterSettle ?? existingRuntime)?.isNewSession &&
        !sessionIdsCreatedInThisPageRef.current.has(targetSessionId);
      if (willLoadHistory) {
        setHistoryPagerMeta(targetSessionId, null);
        setLoadingHistory(targetSessionId, true);
      }

      // 切换原子化：并行发起 session.switch 生命周期与目标会话历史预载，两者都就绪后再翻转
      // 视图。旧实现先翻转 sessionId，ChatPanel 会先渲染一帧"空时间线+加载中"，history
      // 到达后整块时间线弹出并滚底——即切换会话后的跳闪。预载 1.5s 封顶：超时/失败不再
      // 等待，翻转后由 bootstrap effect 走常规恢复路径兜底（等价旧行为）。
      let switchError: unknown = null;
      const switchPromise =
        previousSessionId && previousSessionId !== targetSessionId
          ? request('session.switch', {
              session_id: targetSessionId,
              previous_session_id: previousSessionId,
              previous_mode: previousMode,
              mode: resolvedMode,
            }).catch((error: unknown) => {
              switchError = error;
              return null;
            })
          : Promise.resolve(true as const);
      const preloadPromise = willLoadHistory ? startHistoryRestore(targetSessionId).done : null;

      const switchOk = await switchPromise;
      if (switchOk === null) {
        if (isTeamMode(resolvedMode)) {
          console.error('Failed to switch team session:', switchError);
          window.alert(t('sessions.errors.switchSession'));
          return;
        }
        console.warn('Session switch lifecycle hook failed; continuing restore:', switchError);
      }
      if (preloadPromise) {
        await Promise.race([
          preloadPromise,
          new Promise<void>((resolve) => { window.setTimeout(resolve, HISTORY_PRELOAD_MAX_WAIT_MS); }),
        ]);
      }

      sessionIdRef.current = targetSessionId;
      // 同步切 activeSessionId（缺省由 effect 在渲染后才补同步）：否则切换后首帧
      // ChatPanel 仍按上一个会话读取消息，旧会话内容会在新会话标题下闪回一帧。
      useChatStore.getState().setActiveSessionId(targetSessionId);
      setSessionId(targetSessionId);
      if (enterpriseMode) {
        // 权限 GET 不阻塞视图切换和后续恢复队列。先进入未知态，避免沿用上一个会话的
        // 模式；响应仍由票据和当前会话 ID 守卫，旧响应不得覆盖新会话。
        updateEnterprisePermission(enterprisePermissionRef.current, true);
        void loadEnterprisePermissionForSession(targetSessionId);
      }
      if (targetSession) {
        upsertSessionMetadata(targetSession, { setCurrent: true });
        // 会话打开时若后端 metadata 带 model（首条 chat.send 显式携带 model_name 时
        // 由后端落盘），写进 runtime.selectedModelName——单 Agent 与集群（team）会话
        // 同样恢复，保证刷新页面后模型选择不回退到默认模型。
        if (targetSession.model) {
          useSessionStore.getState().setSelectedModelName(targetSessionId, targetSession.model);
        }
      } else {
        setCurrentSession(null);
      }
      if (resolvedMode) {
        setMode(targetSessionId, resolvedMode as AgentMode);
      }
      setActiveNav('chat');
      navigate({ kind: 'chat-session', sessionId: targetSessionId });
      if (!options?.skipHistoryLoad) {
        setHistoryBootstrapKey((k) => k + 1);
      }
      requestComposerFocus();
      if (!targetSession) {
        void loadSessionMetadata(targetSessionId);
      }
    },
    [
      clearMessages,
      clearSubtasks,
      clearTodos,
      disposeInFlightHistoryHandles,
      loadEnterprisePermissionForSession,
      mode,
      navigate,
      loadSessionMetadata,
      request,
      requestComposerFocus,
      resetHarnessStore,
      setActiveNav,
      setCurrentSession,
      setHistoryLoadingMore,
      setHistoryPagerMeta,
      setLoadingHistory,
      setMode,
      setPaused,
      setProcessing,
      setSessionId,
      setThinking,
      updateEnterprisePermission,
      addMessage,
      startHistoryRestore,
      t,
      upsertSessionMetadata,
    ]
  );

  const handleRestoreSession = useCallback(
    (
      targetSessionId: string,
      targetMode?: string,
      targetSession?: Session,
      options?: { skipHistoryLoad?: boolean; seedUserMessage?: string },
    ): Promise<void> => {
      // WebSocket requests are processed concurrently by AgentServer. Queue
      // navigation here so rapid A -> B -> C clicks cannot race and let an
      // older response overwrite the latest selected session.
      const queuedRestore = sessionRestoreQueueRef.current
        .catch(() => undefined)
        .then(() => performSessionRestore(
          targetSessionId,
          targetMode,
          targetSession,
          options,
        ));
      sessionRestoreQueueRef.current = queuedRestore.catch(() => undefined);
      return queuedRestore;
    },
    [performSessionRestore],
  );

  const requestSessionNavigation = useCallback((target: Session | 'new', options?: NewConversationOptions) => {
    if (target === 'new') { enterNewConversation(mode, options); return; }
    void handleRestoreSession(target.session_id, target.mode, target);
  }, [enterNewConversation, handleRestoreSession, mode]);

  const openLongHorizonSession = useCallback((
    targetSessionId: string,
    title?: string,
    kickQuery?: string,
    extra?: { taskId?: string; stageId?: string; plainTitle?: boolean; cronJobId?: string },
  ) => {
    const existing = useChatStore.getState().getRuntime(targetSessionId);
    const hasChat = (existing?.messages ?? []).some(
      (message) => message.role === 'user' || message.role === 'assistant',
    );
    const sessionTitle = (() => {
      const raw = (title || '').trim();
      // 通用跳转（通知铃铛等）：标题原样；长程入口维持既有前缀风格。
      if (extra?.plainTitle) {
        if (raw) return raw;
        // 跳转方未带标题（如会话轮通知）时，用会话在本地列表里的既有标题，
        // 避免空标题占位行把侧栏里的真实标题顶成"未命名对话"。
        const known = useSessionStore
          .getState()
          .sessions.find((item) => item.session_id === targetSessionId)?.title;
        return String(known || '').trim();
      }
      if (!raw) return '长程任务';
      return raw.startsWith('长程') ? raw : `长程·${raw}`;
    })();
    const workContext = getWorkContextForSession(targetSessionId);
    const nowIso = new Date().toISOString();
    const placeholderSession: Session = {
      session_id: targetSessionId,
      title: sessionTitle,
      project_id: workContext.project_id || '',
      project_dir: workContext.project_dir || '',
      mode: 'agent',
      status: 'active',
      message_count: 0,
      created_at: nowIso,
      updated_at: nowIso,
    };
    // Sidebar reads workspaceStore.projectSessions — upsert immediately so the
    // 长程 session appears without waiting for history / LLM / list refresh.
    upsertSessionMetadata(placeholderSession, { setCurrent: true });
    // 定时任务会话的侧栏行在 cron 会话组（cronStore 数据），不进普通会话列表：
    // 占位会话塞进 workspaceStore 会在会话区多出一条普通样式的行。
    if (!extra?.cronJobId) {
      useWorkspaceStore.getState().upsertSession(placeholderSession, { isNew: true });
    }

    // 空执行会话不要走 history.restore：空结果会把「现在做」开场冲成空白页。
    if (kickQuery && !hasChat) {
      useChatStore.getState().ensureRuntime(targetSessionId);
      useChatStore.getState().setNewSession(targetSessionId, true);
    }
    void handleRestoreSession(
      targetSessionId,
      'agent',
      placeholderSession,
      { skipHistoryLoad: Boolean(kickQuery && !hasChat) },
    ).then(() => {
      if (kickQuery) {
        return sendLongHorizonKick(targetSessionId, kickQuery, extra);
      }
    });
  }, [handleRestoreSession, sendLongHorizonKick, upsertSessionMetadata]);

  useEffect(() => {
    const handler = (e: Event) => {
      const detail = (e as CustomEvent<OpenSessionDetail>).detail;
      if (!detail?.sessionId) return;
      openLongHorizonSession(
        detail.sessionId,
        detail.title,
        detail.kickQuery,
        {
          taskId: detail.taskId,
          stageId: detail.stageId,
          plainTitle: detail.plainTitle,
          cronJobId: detail.cronJobId,
        },
      );
    };
    window.addEventListener(OPEN_SESSION_EVENT, handler);
    return () => window.removeEventListener(OPEN_SESSION_EVENT, handler);
  }, [openLongHorizonSession]);

  const handleTeamSessionsDeleted = useCallback(async (sessionIds: string[]) => {
    const deletedSessionIds = new Set(sessionIds);
    const sessionState = useSessionStore.getState();

    for (const deletedSessionId of deletedSessionIds) {
      forgetCreatedConversation(deletedSessionId);
      sessionState.removeSession(deletedSessionId);
      sessionState.removeRuntime(deletedSessionId);
      useChatStore.getState().removeRuntime(deletedSessionId);
      useTodoStore.getState().removeRuntime(deletedSessionId);
      useHarnessStore.getState().removeRuntime(deletedSessionId);
      useGoalStore.getState().removeRuntime(deletedSessionId);
      useSubagentStore.getState().removeRuntime(deletedSessionId);
      usePlanStore.getState().removeRuntime(deletedSessionId);
    }

    if (routeSessionId && deletedSessionIds.has(routeSessionId)) {
      setMissingSessionId(routeSessionId);
    }

    const workspaceState = useWorkspaceStore.getState();
    const loadedProjectIds = Object.keys(workspaceState.projectSessions);
    await workspaceState.loadProjects();
    await Promise.all(loadedProjectIds.map((projectId) => workspaceState.loadProjectSessions(projectId)));

    await refreshCronListsAfterDelete(deletedSessionIds);
    // 会话已删：重拉一次通知（服务端删除联动已清其通知，不等下一拍轮询）。
    void useNotificationStore.getState().poll();
  }, [routeSessionId]);

  const handleDeleteConversation = useCallback(async () => {
    if (!deleteTarget) return;
    const runtime = useChatStore.getState().getRuntime(deleteTarget.session_id);
    if (runtime?.isProcessing || runtime?.pendingQuestion) return;
    setDialogBusy(true); setDialogError(null);
    try {
      const deletedSession = deleteTarget;
      await request('session.delete', { session_id: deleteTarget.session_id });
      forgetCreatedConversation(deleteTarget.session_id);
      useSessionStore.getState().removeSession(deleteTarget.session_id);
      useSessionStore.getState().removeRuntime(deleteTarget.session_id);
      useChatStore.getState().removeRuntime(deleteTarget.session_id);
      useTodoStore.getState().removeRuntime(deleteTarget.session_id);
      useHarnessStore.getState().removeRuntime(deleteTarget.session_id);
      useGoalStore.getState().removeRuntime(deleteTarget.session_id);
      useSubagentStore.getState().removeRuntime(deleteTarget.session_id);
      usePlanStore.getState().removeRuntime(deleteTarget.session_id);
      const deletingCurrent = sessionIdRef.current === deleteTarget.session_id;
      setDeleteTarget(null);
      await useWorkspaceStore.getState().refreshSessionWorkspace(deletedSession);
      await refreshCronListsAfterDelete(
        new Set([deletedSession.session_id]),
        isCronConversation(deletedSession)
          ? (deletedSession.project_id?.trim() || 'default')
          : undefined,
      );
      // 会话已删：重拉一次通知（服务端删除联动已清其通知，不等下一拍轮询）。
      void useNotificationStore.getState().poll();
      if (deletingCurrent) {
        enterNewConversation();
      }
    } catch { setDialogError(t('multiSession.errors.delete')); }
    finally { setDialogBusy(false); }
  }, [deleteTarget, enterNewConversation, request, t]);

  const handleNavigate = useCallback((nav: MainNavKey) => {
    if (enterpriseBlockedNav.has(nav)) return false;
    if (nav === 'agents' && !workspaceQuotaEnabled) return false;
    if (nav === 'approvals' && (!enterpriseMode || !workspaceQuotaEnabled)) return false;
    closeSidebarPeek();
    setRsiOpenCreateNonce(0);
    setActiveNav(nav);
    if (modelSetupGuideStep === 1 && nav === 'configpanel') {
      setModelSetupGuideStep(2);
    }
    if (nav === 'skills') setHasVisitedSkills(true);
    if (nav === 'channels') setHasVisitedChannels(true);
    if (nav === 'personalContext') setHasVisitedPersonalContext(true);
    if (nav === 'diagnosis') setHasVisitedDiagnosis(true);
    return true;
  }, [closeSidebarPeek, enterpriseBlockedNav, enterpriseMode, modelSetupGuideStep, workspaceQuotaEnabled]);

  const skipModelSetupGuide = useCallback(() => {
    setModelSetupGuideStep(null);
    setModelSetupGuideManual(false);
  }, []);

  const acknowledgeModelSetupGuide = useCallback(() => {
    setModelSetupGuideStep(null);
    setModelSetupGuideManual(false);

    void request('config.set', { setup_guide_enabled: 'false' })
      .then(() => {
        setServerConfig((current) => ({
          ...(current ?? {}),
          setup_guide_enabled: 'false',
        }));
      })
      .catch((error) => {
        console.error('Failed to disable setup guide:', error);
      });
  }, [request]);


  const handleExportShare = useCallback(async () => {
    const currentSessionId = sessionIdRef.current;
    if (!currentSessionId || currentSessionId === NEW_CONVERSATION_ID || (isProcessing && !isPaused) || isExportingShare) {
      return;
    }
    setIsExportingShare(true);
    try {
      const params = new URLSearchParams({
        session_id: currentSessionId,
      });
      const response = await fetch(`/share-api/snapshot?${params.toString()}`, {
        cache: 'no-store',
      });
      const contentType = response.headers.get('content-type') || '';
      if (!response.ok) {
        let detail = '';
        try {
          const payload = await response.json();
          detail = typeof payload?.error === 'string' ? payload.error : '';
        } catch {
          detail = await response.text().catch(() => '');
        }
        throw new Error(detail || `HTTP ${response.status}`);
      }
      if (!contentType.includes('application/json')) {
        throw new Error('share_snapshot_not_json');
      }
      const payload = await response.json() as {
        filename?: string;
        snapshot?: ShareImageSnapshot;
      };
      if (!payload.snapshot) {
        throw new Error('missing_snapshot');
      }
      shareExportFilenameRef.current = payload.filename || payload.snapshot.metadata?.filename || 'jiuwenswarm-share.png';
      setShareExportSnapshot(payload.snapshot);
    } catch (error) {
      console.error('Failed to export share image:', error);
      const detail = error instanceof Error && error.message ? `: ${error.message}` : '';
      window.alert(`${t('share.exportFailed')}${detail}`);
      setIsExportingShare(false);
      setShareExportSnapshot(null);
    }
  }, [isExportingShare, isPaused, isProcessing, t]);

  useEffect(() => {
    if (!shareExportSnapshot) {
      return;
    }
    const token = shareExportTokenRef.current + 1;
    shareExportTokenRef.current = token;

    void (async () => {
      try {
        const node = shareExportRef.current;
        if (!node) {
          throw new Error('share_image_node_missing');
        }
        const dataUrl = await exportShareImageNode(node);
        if (shareExportTokenRef.current !== token) {
          return;
        }
        const saved = await saveShareImage(dataUrl, shareExportFilenameRef.current);
        if (saved) {
          showSaveToast();
        }
      } catch (error) {
        console.error('Failed to render share image:', error);
        const detail = error instanceof Error && error.message ? `: ${error.message}` : '';
        window.alert(`${t('share.exportFailed')}${detail}`);
      } finally {
        if (shareExportTokenRef.current === token) {
          setIsExportingShare(false);
          setShareExportSnapshot(null);
        }
      }
    })();
  }, [shareExportSnapshot, showSaveToast, t]);

  const routeSessionMissing = routeSessionId !== null
    && initialDataLoaded
    && missingSessionId === routeSessionId
    && isConversationMissing(routeSessionId, true, sessions);
  const showConversationNotFound = route.kind === 'not-found' || routeSessionMissing;
  const showWorkspaceDivider = isTeamAreaExpanded && !showConversationNotFound;
  const isNewSessionPromotion = Boolean(sessionId && sessionIdsCreatedInThisPageRef.current.has(sessionId));
  const composerFocusKey = showConversationNotFound ? null : `${sessionId}:${composerFocusNonce}`;

  useEffect(() => {
    if (!showWorkspaceDivider) clearChatPanelResize();
    return () => {
      clearChatPanelResize();
    };
  }, [clearChatPanelResize, showWorkspaceDivider]);

  return (
    <div
      className={`shell shell--icon-rail ${sidebarMorePanelOpen ? 'shell--more-panel-open' : ''}`}
      data-testid="app-shell"
      data-session-id={sessionId}
    >
      {/* Navigation Sidebar */}
      <SessionSidebar
        activeNav={activeNav}
        onNavigate={(nav) => {
          if (handleNavigate(nav) && nav === 'experiments' && canPeekExperiments) {
            openSidebarPeek('experiments');
          }
        }}
        onExperimentHover={(hovering) => hoverSidebarPeek(hovering && canPeekExperiments ? 'experiments' : null)}
        appVersion={typeof serverConfig?.app_version === 'string' ? serverConfig.app_version : ''}
        isConnected={isConnected}
        onNewSession={handleNewSession}
        showNewSession={false}
        hiddenNavItems={(() => {
          // 个人版 base 恒藏 approvals（申请页仅企业版）；企业版由 quota flag 决定是否藏。
          const base: MainNavKey[] = enterpriseMode
            ? ['sessions', 'history', ...ENTERPRISE_HIDDEN_NAV_ITEMS]
            : ['sessions', 'history', 'approvals'];
          if (!rsiEnabled) base.push('experiments');
          const withDiagnosis = diagnosisEnabled ? base : [...base, 'diagnosis' as MainNavKey];
          const withRsi = rsiFeatureEnabled ? withDiagnosis : [...withDiagnosis, 'experiments' as MainNavKey];
          if (workspaceQuotaEnabled) {
            return withRsi;
          }
          return enterpriseMode
            ? [...withRsi, 'agents', 'approvals']
            : [...withRsi, 'agents'];
        })()}
        onMorePanelOpenChange={setSidebarMorePanelOpen}
      />

      {modelSetupGuideStep ? (
        <ModelSetupGuide
          step={modelSetupGuideStep}
          manual={modelSetupGuideManual}
          onAcknowledge={acknowledgeModelSetupGuide}
          onSkip={skipModelSetupGuide}
        />
      ) : null}

      {/* Main Content */}
      <main className={`content ${activeNav === 'chat' ? 'content--chat' : ''} ${activeNav === 'a2aingress' ? 'content--a2a' : ''} ${effectiveTeamAreaExpanded ? 'content--team-expanded' : ''}`}>
        {canPeekExperiments && sidebarPeek === 'experiments' && (
          <div className="rsi-rail-peek-host" {...peekSurfaceProps}>
            <RsiRailPeek
              onOpenExperiments={() => handleNavigate('experiments')}
              onCreate={() => {
                if (handleNavigate('experiments')) setRsiOpenCreateNonce(1);
              }}
              onPin={rsiNarrow ? undefined : () => {
                if (handleNavigate('experiments')) setRsiRailCollapsed(false);
              }}
            />
          </div>
        )}
        {configError && (
          <div className="card mb-4">
            <div className="text-sm text-text-muted">
              {configError}. {t('app.configErrorHint')}
              <span className="mono"> python -m tests.web_gateway_jiuwenclaw_integration </span>
              {t('app.configErrorDefault')}
              <span className="mono"> jiuwenswarm/channels/web/frontend/.env.local </span>
              {t('app.configErrorEnv')} <span className="mono">VITE_API_BASE</span> {t('common.and')} <span className="mono">VITE_WS_BASE</span>.
            </div>
          </div>
        )}

        {activeNav === 'chat' && (
          <>
            <div className="chat-layout flex-1 flex min-h-0 overflow-hidden">
              {hideTrajectorySessions ? null : <ConversationSidebar
                activeSessionId={sessionId === NEW_CONVERSATION_ID ? null : sessionId}
                onNew={(options) => requestSessionNavigation('new', options)}
                onSelect={requestSessionNavigation}
                onDelete={(session) => { setDialogError(null); setDeleteTarget(session); }}
                onOpenCron={() => handleNavigate('cron')}
                isCronActive={false}
              />}
              <div className="chat-workspace flex-1 flex min-h-0 overflow-hidden">
                {showConversationNotFound && (
                  <div className="flex-1 flex flex-col items-center justify-center gap-4">
                    <h1 className="text-lg font-semibold text-text">{t('multiSession.notFound.title')}</h1>
                    <div className="flex gap-2">
                      <button className="btn primary" onClick={() => enterNewConversation()}>
                        {t('multiSession.notFound.newConversation')}
                      </button>
                    </div>
                  </div>
                )}
                {/* Chat Panel - 在展开时可拖拽调整宽度 */}
                <div
                  className={`${showConversationNotFound ? 'hidden' : 'flex'} chat-layout__surface p-3 pt-0 flex-col min-w-0 min-h-0 ${effectiveTeamAreaExpanded ? '' : 'flex-1'}`}
                  style={effectiveTeamAreaExpanded ? { width: `${chatPanelWidthPct}%` } : undefined}
                >
                  <SingleAgentSurface
                    activeView={chatSurfaceView}
                    chat={<>
                      {rsiEnabled && mode === 'agent' && (
                        <RsiSessionHarnessPicker
                          value={rsiHarnessDrafts[sessionId] ??
                            (currentSession?.session_id === sessionId ? currentSession.rsi_harness_installation_id : undefined) ?? ''}
                          disabled={isProcessing || isPaused}
                          onChange={(value) => setRsiHarnessDrafts((drafts) => ({ ...drafts, [sessionId]: value }))}
                        />
                      )}
                      <ChatPanel
                      onSendMessage={handleSendMessage}
                      onPersistMedia={handlePersistMedia}
                      onPersistDocuments={handlePersistDocuments}
                      onInterrupt={handleInterrupt}
                      onCancel={handleCancel}
                      onSwitchMode={handleSwitchMode}
                      isProcessing={isProcessing}
                      onUserAnswer={handleUserAnswer}
                      onExportShare={handleExportShare}
                      isExportingShare={isExportingShare}
                      canExportShare={Boolean(sessionId && sessionId !== NEW_CONVERSATION_ID && (!isProcessing || isPaused))}
                      sessionTitle={sessionTitle}
                      sessionProjectName={sessionProjectName}
                      sessionProject={sessionProject}
                      teamAreaExpanded={isTeamAreaExpanded}
                      autoFocusKey={composerFocusKey}
                      onNavigateToSkills={() => handleNavigate('skills')}
                      onToggleTeamArea={handleToggleDetailPanel}
                      onOpenCodeReview={handleOpenCodeReview}
                      permissionsEnabled={serverConfig?.permissions_enabled !== 'false'}
                      enterprisePermission={enterprisePermission}
                      enterprisePermissionUnknown={enterprisePermissionUnknown}
                      onEnterprisePermissionChange={setEnterprisePermissionForSession}
                      onRetryEnterprisePermission={retryEnterprisePermissionLoad}
                      heartbeatPanelOpen={heartbeatPanelOpen}
                      onToggleHeartbeatPanel={handleToggleHeartbeatPanel}
                      onSavePermission={savePermissionSilent}
                      historyPager={chatHistoryPager}
                      isHistoryRestoring={isRestoringHistorySession}
                      onSetGoal={setGoalObjective}
                      onPauseGoal={pauseGoal}
                      onResumeGoal={resumeGoal}
                      onClearGoal={handleClearGoal}
                      onDrainTaskQueueIfIdle={drainTaskQueueIfIdle}
                      ensureSessionForExpertTeam={ensureSessionForExpertTeam}
                    />
                    </>}
                    chatLabel={t('nav.chat')}
                    mode={mode}
                    onViewChange={selectChatSurfaceView}
                    tabListLabel={t('trajectory.tabs.aria')}
                    trajectory={<Suspense fallback={<div className="trajectory-view-loading">{t('trajectory.loading')}</div>}>
                      <LazyTrajectoryPanel active={chatSurfaceView === 'trajectory'} mode={mode} sessionId={sessionId} />
                    </Suspense>}
                    trajectoryEnabled={trajectoryUiEnabled}
                    trajectoryLabel={t('trajectory.tabs.trajectory')}
                    showNavigation={sessionId !== NEW_CONVERSATION_ID}
                    trajectoryRequested={trajectoryUiRequested}
                  />
                </div>

                {/* 可拖拽分割线 */}
                {showWorkspaceDivider && (
                  <div
                    className="resize-divider resize-divider--workspace touch-none select-none"
                    role="separator"
                    aria-orientation="vertical"
                    onPointerDown={handleDividerPointerDown}
                    onPointerMove={handleDividerPointerMove}
                    onPointerUp={finishDividerResize}
                    onPointerCancel={finishDividerResize}
                    onLostPointerCapture={(event) => {
                      clearChatPanelResize(event.pointerId);
                    }}
                  />
                )}

                {/* Tool Panel / Expanded Team Panel */}
                {trajectoryTaskPanelAvailable && !hideTrajectoryTasks && !showConversationNotFound && !heartbeatPanelOpen && (
                  <ToolPanel
                    sessionId={sessionId}
                    project={sessionProject}
                    isNewSessionPromotion={isNewSessionPromotion}
                    teamAreaExpanded={teamAreaExpanded}
                    teamAreaActiveTab={teamAreaActiveTab}
                    teamAreaActiveDetailTab={teamAreaActiveDetailTab}
                    teamAreaSelectedMemberId={teamAreaSelectedMemberId}
                    codeReviewTarget={codeReviewTarget}
                    teamAreaSelectedArtifactId={teamAreaSelectedArtifactId}
                    setTeamAreaExpanded={setTeamAreaExpanded}
                    setTeamAreaActiveTab={setTeamAreaActiveTab}
                    setTeamAreaActiveDetailTab={setTeamAreaActiveDetailTab}
                    setTeamAreaSelectedMemberId={setTeamAreaSelectedMemberId}
                    setCodeReviewTarget={setCodeReviewTarget}
                    setTeamAreaSelectedArtifactId={setTeamAreaSelectedArtifactId}
                  />
                )}

                {/* 心跳面板：跟 ToolPanel 一样占用右侧工作区一栏，而不是浮在页面上方的浮层 */}
                {heartbeatPanelOpen && sessionId && sessionId !== NEW_CONVERSATION_ID && !showConversationNotFound && (
                  <HeartbeatPanel sessionId={sessionId} onClose={() => setHeartbeatPanelOpen(false)} />
                )}
              </div>
            </div>
          </>
        )}
        {activeNav === 'agents' && workspaceQuotaEnabled && (
          <div className="app-section">
            <WorkspacePanel sessionId={sessionId} />
          </div>
        )}
        {activeNav === 'approvals' && enterpriseMode && workspaceQuotaEnabled && (
          <div className="app-section">
            <ApprovalsPanel />
          </div>
        )}
        {activeNav === 'teams' && (
          <div className="app-section">
            <TeamPanel onSessionsDeleted={handleTeamSessionsDeleted} />
          </div>
        )}
        {activeNav === 'sessions' && (
          <div className="app-section">
            <SessionsPanel
              currentSessionId={sessionId}
              isConnected={isConnected}
              isProcessing={isProcessing}
              onRestoreSession={handleRestoreSession}
              isRemoteSessionStorage={
                typeof serverConfig?.gateway_web_session_storage === 'string' &&
                serverConfig.gateway_web_session_storage.trim().toLowerCase() === 'remote'
              }
            />
          </div>
        )}
        {rsiEnabled && activeNav === 'experiments' && (
          <div className="app-section">
            <RsiPage
              collapsed={rsiRailCollapsed}
              onCollapse={() => {
                closeSidebarPeek();
                setRsiRailCollapsed(true);
              }}
              openCreateNonce={rsiOpenCreateNonce}
            />
          </div>
        )}
        {activeNav === 'cron' && (
          <div className="chat-layout flex-1 flex min-h-0 overflow-hidden">
            <ConversationSidebar
              // 停留在定时任务时，项目/会话列表不应该还显示"选中"效果——定时任务和它们是同一级的
              // 互斥选中关系，传 null 让列表里的选中态清空（沿用"新建会话时传 null"的既有语义）
              activeSessionId={null}
              onNew={(options) => requestSessionNavigation('new', options)}
              onSelect={requestSessionNavigation}
              onDelete={(session) => { setDialogError(null); setDeleteTarget(session); }}
              onOpenCron={() => handleNavigate('cron')}
              isCronActive
            />
            <div className="chat-workspace flex-1 flex min-h-0 overflow-hidden">
              <CronPanel
                sessionId={sessionId}
                onCreateViaChat={(initialInputValue) => requestSessionNavigation('new', { initialInputValue })}
                onSelectSession={(session, selectOptions) => {
                  if (typeof session === 'string') {
                    // 运行历史跳已终态会话（historyView）：复用通知铃铛的跳转
                    // 通道——展开对应任务组、正常历史恢复；走立即执行的
                    // keep-live 路径会让页面永远停在「执行中」（终态会话没有
                    // 事件流来清 processing 标记）。
                    if (selectOptions?.historyView) {
                      const cronState = useCronStore.getState();
                      const jobId = String(selectOptions.job_id || '').trim();
                      if (jobId) {
                        const groupKey = `cron-${jobId}`;
                        if (!cronState.isCronGroupExpanded(groupKey)) {
                          cronState.toggleCronGroup(groupKey);
                        }
                        const projectId = cronState.jobs.find((job) => job.id === jobId)?.project_id;
                        if (projectId) {
                          void cronState.loadProjectCronSessions(projectId);
                        }
                      }
                      requestOpenSession({
                        sessionId: session,
                        title: String(selectOptions.job_name || '').trim() || undefined,
                        plainTitle: true,
                        cronJobId: jobId || undefined,
                      });
                      return;
                    }
                    // 立即执行返回的 session_id 可能还未在后端创建（agent 刚开始执行），
                    // 构造最小 Session 占位对象，让 upsertSessionMetadata 直接加入会话列表，
                    // 避免 loadSessionMetadata 立即失败导致"对话不存在或已删除"。
                    // 后续 cron 广播到达时会刷新会话列表补全完整元数据。
                    // skipHistoryLoad 只跳过切换预载；bootstrap 仍会拉历史，且 cron
                    // 进行中走 keep-live，只补任务内容、不清监听流。
                    // 复用待审批会话：必须拉历史回放审批卡，勿当新 run 只 seed + 干转。
                    const reusePending = Boolean(selectOptions?.reusePendingApproval);
                    void handleRestoreSession(session, undefined, {
                      session_id: session,
                      title: '',
                      project_id: '',
                      project_dir: '',
                      mode: 'agent',
                      status: 'active',
                      message_count: 0,
                      created_at: new Date().toISOString(),
                      updated_at: new Date().toISOString(),
                    }, {
                      skipHistoryLoad: !reusePending,
                      seedUserMessage: reusePending ? undefined : selectOptions?.seedUserMessage,
                    });
                    return;
                  }
                  requestSessionNavigation(session);
                }}
              />
            </div>
          </div>
        )}
        {activeNav === 'configpanel' && (
          <div className="app-section">
            <ConfigPanel
              config={serverConfig}
              isConnected={isConnected}
              sessionId={sessionId}
              onSaveConfig={saveConfigAndRestart}
              onSaveAllConfig={saveAllConfigAndRestart}
              onValidateModel={validateModelConfig}
              initialExpandGroupTag={configInitialExpandGroup}
              onModelsReplaceAll={handleModelsReplaceAll}
              onModelValidate={validateModelConfig}
              onModelsRefresh={handleModelsRefresh}
              onAgentsTeamsSave={handleAgentsTeamsSave}
              onHasChangesChange={handleHasChangesChange}
            />
          </div>
        )}
        {activeNav === 'browserpanel' && (
          <div className="app-section">
            <BrowserPanel isConnected={isConnected} request={request} />
          </div>
        )}
        {activeNav === 'a2aingress' && (
          <div className="app-section min-h-0">
            <A2AIngressPanel isConnected={isConnected} request={request} />
          </div>
        )}
        {FEATURE_APP_UPDATER_UI && activeNav === 'updatepanel' && (
          <div className="app-section">
            <UpdatePanel isConnected={isConnected} request={request} />
          </div>
        )}
        {hasVisitedDiagnosis && (
          <div className={`app-section min-h-0 ${activeNav === 'diagnosis' ? '' : 'is-hidden'}`}>
            <Suspense fallback={null}>
              <LazyDiagnosisHistoryPanel request={request} currentSessionId={sessionId} />
            </Suspense>
          </div>
        )}

        {hasVisitedSkills && (
          <div className={`app-section ${activeNav === 'skills' ? '' : 'is-hidden'}`}>
            <SkillPanel
              sessionId={sessionId}
              isActive={activeNav === 'skills'}
              onNavigateToConfig={() => {
                setConfigInitialExpandGroup('third_party_api');
                setActiveNav('configpanel');
              }}
            />
          </div>
        )}
        {hasVisitedChannels && (
          <div className={`app-section ${activeNav === 'channels' ? '' : 'is-hidden'}`}>
            <ChannelsPanel isConnected={isConnected} />
          </div>
        )}
        {FEATURE_PERSONAL_CONTEXT_UI && hasVisitedPersonalContext && (
          <div className={`app-section ${activeNav === 'personalContext' ? '' : 'is-hidden'}`}>
            <PersonalContextPanel isConnected={isConnected} isActive={activeNav === 'personalContext'} />
          </div>
        )}
        {FEATURE_PERSONAL_CONTEXT_UI && activeNav === 'settings' && (
          <div className="app-section">
            <SettingsPage
              definition={settingsPageDefinition}
              isConnected={isConnected}
              connectionState={connectionState}
              request={request}
            />
          </div>
        )}
        {activeNav === 'digitalavatar' && (
          <div className="app-section app-section--stack min-h-0">
            <DigitalAvatarPanel isConnected={isConnected} />
          </div>
        )}
        {activeNav === 'extensions' && (
          <div className="app-section">
            <ExtensionsHubPanel sessionId={sessionId} isConnected={isConnected} />
          </div>
        )}
      </main>

      {deleteTarget && (
        <DeleteDialog
          title={deleteTarget.title || t('multiSession.untitled')}
          deleting={dialogBusy}
          error={dialogError}
          onCancel={() => setDeleteTarget(null)}
          onDelete={() => { void handleDeleteConversation(); }}
        />
      )}

      {createErrorNotice && (
        <NoticeDialog
          title={createErrorNotice.title}
          message={createErrorNotice.message}
          onClose={() => setCreateErrorNotice(null)}
        />
      )}

      {enterprisePermissionNotice && (
        <NoticeDialog
          title={enterprisePermissionNotice.title}
          message={enterprisePermissionNotice.message}
          onClose={() => setEnterprisePermissionNotice(null)}
        />
      )}

      {/* 连接状态提示 */}
      {!isConnected && (
        <div className="app-toast-wrapper app-toast-wrapper--top">
          <div className="app-connection-toast animate-rise">
            {serverConfig ? t('connection.connecting') : t('connection.loadingConfig')}
          </div>
        </div>
      )}

      {saveToastVisible && (
        <div className="app-toast-wrapper app-toast-wrapper--top-center">
          <div className="app-session-toast animate-rise">
            {t('common.saveSuccess')}
          </div>
        </div>
      )}

      {proactiveToastVisible && proactiveToastMessage && (
        <div className="app-toast-wrapper app-toast-wrapper--top-center" data-testid="proactive-notification-toast">
          <div className="bg-warn-subtle text-warn px-4 py-2 rounded-lg shadow-lg animate-rise text-sm">
            {proactiveToastMessage}
          </div>
        </div>
      )}

      <LongHorizonReminderToasts />

      {/* 安全警告提示 */}
      {securityAlertVisible && (
        <div className="app-toast-wrapper app-toast-wrapper--top">
          <div className="app-security-alert animate-rise">
            <div className="app-security-alert__header">
              <div className="app-security-alert__title">
                <span>⚠️</span>
                <span className="text-xs font-medium text-text">{t('app.securityAlertTitle')}</span>
              </div>
              <button
                type="button"
                onClick={() => {
                  setSecurityAlertVisible(false);
                  if (securityAlertTimerRef.current) {
                    clearTimeout(securityAlertTimerRef.current);
                    securityAlertTimerRef.current = null;
                  }
                }}
                className="app-security-alert__close"
              >
                <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={2}>
                  <path strokeLinecap="round" strokeLinejoin="round" d="M6 18L18 6M6 6l12 12" />
                </svg>
              </button>
            </div>
            <div className="app-security-alert__content text-sm">
              {securityAlertContent}
            </div>
          </div>
        </div>
      )}

      {/* 配置保存后重启状态弹窗 */}
      {restartModalOpen && (
        <div className="app-restart-modal">
          <div className="app-restart-modal__backdrop" />
          <div className="app-restart-modal__panel">
            <div className="flex flex-col items-center text-center">
              {!restartSuccess ? (
                <div className="w-12 h-12 rounded-full border-4 border-border border-t-accent animate-spin mb-4" />
              ) : (
                <div className="w-12 h-12 rounded-full bg-ok/15 text-ok flex items-center justify-center mb-4">
                  <svg className="w-7 h-7" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
                    <path strokeLinecap="round" strokeLinejoin="round" d="M5 13l4 4L19 7" />
                  </svg>
                </div>
              )}
              <h3 className="text-base font-semibold text-text mb-1">
                {!restartSuccess
                  ? t('app.restarting')
                  : a2uiRefreshPending
                    ? t('app.a2uiRefresh')
                    : appliedWithoutRestart
                      ? t('app.configApplied')
                      : t('app.restartSuccess')}
              </h3>
              <p className="text-sm text-text-muted mb-5">
                {!restartSuccess
                  ? t('app.restartWaiting')
                  : a2uiRefreshPending
                    ? t('app.a2uiRefreshDesc')
                    : appliedWithoutRestart
                      ? t('app.configAppliedDesc')
                      : t('app.restartSuccessDesc')}
              </p>
              {restartSuccess && (
                <button
                  type="button"
                  onClick={() => {
                    if (a2uiRefreshPending) {
                      window.location.reload();
                    } else {
                      closeRestartModal();
                    }
                  }}
                  className="btn primary !px-4 !py-2"
                >
                  {t('common.ok')}
                </button>
              )}
            </div>
          </div>
        </div>
      )}

      {configChangedConfirmOpen && (
        <div className="app-restart-modal">
          <div className="app-restart-modal__backdrop" />
          <div className="app-restart-modal__panel">
            <div className="flex flex-col items-center text-center">
              <div className="w-12 h-12 rounded-full bg-warn-subtle text-warn flex items-center justify-center mb-4">
                <svg className="w-7 h-7" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
                  <path strokeLinecap="round" strokeLinejoin="round" d="M12 9v4m0 4h.01M10.29 3.86L1.82 18a2 2 0 001.71 3h16.94a2 2 0 001.71-3L13.71 3.86a2 2 0 00-3.42 0z" />
                </svg>
              </div>
              <h3 className="text-base font-semibold text-text mb-1">{t('config.errors.configChangedTitle')}</h3>
              <p className="text-sm text-text-muted mb-5">{t('config.errors.configChangedDesc')}</p>
              <div className="flex gap-3">
                <button type="button" onClick={() => { setConfigChangedConfirmOpen(false); void fetchConfig(); }} className="btn primary !px-4 !py-2">
                  {t('config.errors.configChangedConfirm')}
                </button>
                <button type="button" onClick={() => setConfigChangedConfirmOpen(false)} className="btn !px-4 !py-2">
                  {t('config.errors.configChangedCancel')}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      <div className="share-image-stage" aria-hidden="true">
        <ShareImageDocument ref={shareExportRef} snapshot={shareExportSnapshot} />
      </div>
    </div>
  );
}

function App() {
  return (
    <ErrorBoundary>
      <AppContent />
    </ErrorBoundary>
  );
}

export default App;
