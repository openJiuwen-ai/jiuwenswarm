import { nativeConnections } from '../services/webClient';
import { getWorkspaceContext } from '../services/nativeWorkspaceStorage';
import { rawServiceId, entityServiceId, remoteEntityKey } from '../services/serviceIdentity';
import { create } from 'zustand';
import i18n from '../i18n';
import { projectRegistryClient, ProjectRemoveResult } from '../features/workspace/projectRegistryClient';
import { archivedTaskClient, findBatchSessionResult } from '../features/workspace/archivedTaskClient';
import { persistWorkMode, readStoredWorkMode } from '../features/workspace/workModeStorage';
import type { ProjectInfo, Session, WorkMode } from '../types';
import { useChatStore } from './chatStore';
import { useSessionStore } from './sessionStore';
import { useCronStore } from './cronStore';
import { parseChatRoute } from '../multi-session/routing/route';
import { compareRecentSessions } from '../multi-session/sidebar/sidebarModel';

export const PROJECT_SESSION_PAGE_SIZE = 10;
const DEFAULT_PROJECT_ID = 'default';
const DEFAULT_CODE_PROJECT_ID = 'default_code';

function normalizeProject(project: ProjectInfo, fallbackWorkMode: WorkMode): ProjectInfo {
  return {
    ...project,
    work_mode: project.work_mode === 'code' || project.work_mode === 'work' || project.work_mode === 'design'
      ? project.work_mode
      : fallbackWorkMode,
    git: project.git ?? {
      enabled: false,
      repo_root: '',
      initialized_by_jiuwenswarm: false,
      detected_at: 0,
      status: fallbackWorkMode === 'code' ? 'unknown' : 'disabled',
      branch: '',
      error: '',
      is_dirty: false,
    },
  };
}

interface UpsertSessionOptions {
  isNew?: boolean;
}

interface WorkspaceState {
  workMode: WorkMode;
  conversationLimit: number;
  projects: ProjectInfo[];
  projectSessions: Record<string, Session[]>;
  projectSessionTotals: Record<string, number>;
  sessionVisibility: Record<string, { visibleCount: number }>;
  pinnedSessions: Session[];
  selectedProject: ProjectInfo | null;
  expandedProjectIds: Record<string, boolean>;
  isLoadingProjects: boolean;
  serviceErrors: Record<string, boolean>;
  error: string | null;
  setWorkMode: (workMode: WorkMode) => Promise<void>;
  loadProjects: (refreshEpoch?: number) => Promise<boolean>;
  loadProjectSessions: (projectId: string, limit?: number, refreshEpoch?: number) => Promise<void>;
  showMoreSessions: (projectId: string) => Promise<void>;
  collapseSessions: (projectId: string) => Promise<void>;
  setConversationLimit: (limit: number) => Promise<void>;
  loadPinnedSessions: (refreshEpoch?: number) => Promise<void>;
  setSelectedProject: (project: ProjectInfo | null) => void;
  toggleProjectExpanded: (projectId: string) => void;
  createProject: (name: string, projectDir: string) => Promise<ProjectInfo>;
  renameProject: (projectId: string, name: string) => Promise<void>;
  pinProject: (projectId: string, pinned: boolean) => Promise<void>;
  removeProject: (projectId: string) => Promise<ProjectRemoveResult>;
  hideProjectLocally: (projectId: string) => void;
  restoreProject: (projectId: string) => Promise<void>;
  removeSessions: (sessionIds: string[]) => void;
  archiveSession: (sessionId: string) => Promise<void>;
  /** 归档成功后同步从侧边栏移除会话，供 toast 与列表同帧更新。 */
  removeSessionLocally: (sessionId: string) => void;
  refreshWorkspaceData: () => Promise<void>;
  /**
   * 刷新工作区并同步刷新定时任务列表。
   *
   * 项目隐藏会停用其下定时任务并把它们从 `cron.list` 中剔除；恢复（显式恢复、
   * 同目录重建、撤销归档连带恢复项目）则让它们重新可见。只刷工作区会让
   * 侧边栏的 cron 缓存停留在隐藏前的状态。
   */
  refreshWorkspaceAndCron: () => Promise<void>;
  upsertSession: (session: Session, options?: UpsertSessionOptions) => void;
  pinSession: (sessionId: string, pinned: boolean) => Promise<void>;
  renameSession: (sessionId: string, title: string) => Promise<void>;
  patchSession: (sessionId: string, patch: Partial<Session>) => void;
  refreshSessionWorkspace: (session: Pick<Session, 'project_id' | 'session_id' | 'work_mode'> | null | undefined) => Promise<void>;
}

function findProject(projects: ProjectInfo[], projectId: string): ProjectInfo | null {
  return projects.find((project) => project.project_id === projectId) ?? null;
}

function isDefaultProjectId(projectId: string): boolean {
  const rawId = rawServiceId(projectId);
  return rawId === DEFAULT_PROJECT_ID || rawId === DEFAULT_CODE_PROJECT_ID;
}

function isDefaultProject(project: ProjectInfo): boolean {
  return project.is_default || isDefaultProjectId(project.project_id);
}

// 默认项目节点由后端按固定中文文案实时生成、不入库也不可重命名，
// 因此按当前 UI 语言在展示层替换即可，不存在覆盖用户自定义名称的风险。
export function getProjectDisplayName(project: ProjectInfo): string {
  return isDefaultProject(project) ? i18n.t('multiSession.project.defaultProjectName') : project.name;
}

function designDefaultProject(): ProjectInfo {
  return {
    project_id: DEFAULT_PROJECT_ID,
    name: i18n.t('multiSession.project.defaultProjectName'),
    project_dir: '',
    pinned: false,
    pin_order: 0,
    is_default: true,
    hidden: false,
    work_mode: 'design',
    git: {
      enabled: false,
      repo_root: '',
      initialized_by_jiuwenswarm: false,
      detected_at: 0,
      status: 'disabled',
      branch: '',
      error: '',
      is_dirty: false,
    },
    session_count: 0,
    last_message_at: null,
    last_user_message_at: null,
    created_at: 0,
  };
}

function findDefaultProjectId(projects: ProjectInfo[], serviceId: string, workMode: WorkMode): string {
  const project = projects.find((candidate) => isDefaultProject(candidate)
    && candidate.work_mode === workMode && entityServiceId(candidate.project_id) === serviceId);
  const rawId = workMode === 'code' ? DEFAULT_CODE_PROJECT_ID : DEFAULT_PROJECT_ID;
  return project?.project_id ?? (serviceId === 'local' ? rawId : remoteEntityKey(serviceId, rawId));
}

/**
 * 收集项目在前端持有的会话 ID（项目会话列表 + 置顶区 + 已打开的会话）。
 *
 * 项目隐藏后其会话在后端完整保留，但前端一律不可见；侧边栏列表由
 * `refreshWorkspaceData` 重新拉取即可消失，而 `sessionStore` 里已实例化的
 * 会话（含聊天区正在展示的 `currentSession`）必须显式移除，否则出现
 * “侧边栏节点消失了、聊天区内容还在”的割裂状态。
 */
function collectProjectSessionIds(state: WorkspaceState, projectId: string): string[] {
  const ids = new Set<string>();
  for (const session of state.projectSessions[projectId] || []) {
    ids.add(session.session_id);
  }
  for (const session of state.pinnedSessions) {
    if (session.project_id === projectId) ids.add(session.session_id);
  }
  const sessionState = useSessionStore.getState();
  for (const session of sessionState.sessions) {
    if (session.project_id === projectId) ids.add(session.session_id);
  }
  if (sessionState.currentSession?.project_id === projectId) {
    ids.add(sessionState.currentSession.session_id);
  }
  return [...ids];
}


function findProjectIdForSession(
  projects: ProjectInfo[], session: Pick<Session, 'project_id' | 'session_id' | 'work_mode'>,
): string {
  const projectId = session.project_id?.trim();
  const serviceId = entityServiceId(session.session_id) ?? entityServiceId(projectId) ?? 'local';
  const workMode = session.work_mode || 'work';
  if (projectId && entityServiceId(projectId) === serviceId) {
    const project = findProject(projects, projectId);
    if (project?.work_mode === workMode) return project.project_id;
    if (!projects.length && !isDefaultProjectId(projectId)) return projectId;
  }
  return findDefaultProjectId(projects, serviceId, workMode);
}

function patchSessionLists(
  lists: Record<string, Session[]>,
  sessionId: string,
  patch: Partial<Session>,
  options: { removeFromProjectLists?: boolean } = {},
): Record<string, Session[]> {
  let changed = false;
  const next: Record<string, Session[]> = {};
  for (const [projectId, sessions] of Object.entries(lists)) {
    const patched = sessions
      .map((session) => {
        if (session.session_id !== sessionId) return session;
        changed = true;
        return { ...session, ...patch };
      })
      .filter((session) => !(options.removeFromProjectLists && session.session_id === sessionId));
    next[projectId] = patched;
  }
  return changed ? next : lists;
}

function usesMergedTaskList(state: WorkspaceState, projectId: string): boolean {
  return nativeConnections.getSnapshot().visible.length > 1
    && (isDefaultProjectId(projectId) || findProject(state.projects, projectId)?.is_default === true);
}

function getVisibleCount(state: WorkspaceState, projectId: string): number {
  if (usesMergedTaskList(state, projectId)) return state.conversationLimit;
  return state.sessionVisibility[projectId]?.visibleCount ?? PROJECT_SESSION_PAGE_SIZE;
}

function normalizeActivityTime(value: number | undefined): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return null;
  const milliseconds = value < 1e11 ? value * 1000 : value;
  return Number.isFinite(milliseconds) && milliseconds > 0 ? milliseconds : null;
}

function getSessionActivityAt(session: Pick<Session, 'last_user_message_at' | 'last_message_at' | 'updated_at' | 'created_at'>): number {
  const numericActivity = normalizeActivityTime(session.last_user_message_at)
    ?? normalizeActivityTime(session.last_message_at);
  if (numericActivity !== null) return numericActivity;
  const updatedAt = Date.parse(session.updated_at);
  if (!Number.isNaN(updatedAt)) return updatedAt;
  const createdAt = Date.parse(session.created_at);
  return Number.isNaN(createdAt) ? 0 : createdAt;
}

function upsertSessionByActivity(sessions: Session[], nextSession: Session, mergedTaskList = false): Session[] {
  const withoutExisting = sessions.filter((session) => session.session_id !== nextSession.session_id);
  const next = [nextSession, ...withoutExisting];
  return next.sort(mergedTaskList ? compareRecentSessions : (left, right) => getSessionActivityAt(right) - getSessionActivityAt(left));
}

function getSessionTitle(session: Pick<Session, 'display_title' | 'title'> | undefined): string {
  return session?.display_title?.trim() || session?.title?.trim() || '';
}

function getLocalSessionsById(): Map<string, Session> {
  const sessionState = useSessionStore.getState();
  const sessions = new Map(sessionState.sessions.map((session) => [session.session_id, session]));
  if (sessionState.currentSession) {
    sessions.set(sessionState.currentSession.session_id, sessionState.currentSession);
  }
  return sessions;
}

function mergeLocalTitle(serverSession: Session, localSession: Session | undefined): Session {
  if (getSessionTitle(serverSession) || !localSession) return serverSession;
  const localTitle = getSessionTitle(localSession);
  if (!localTitle) return serverSession;
  return {
    ...serverSession,
    title: localSession.title || localTitle,
    display_title: localSession.display_title || localTitle,
  };
}

function mergeLocalSessionTitles(serverSessions: Session[]): Session[] {
  const localSessions = getLocalSessionsById();
  return serverSessions.map((session) => mergeLocalTitle(session, localSessions.get(session.session_id)));
}

function findWorkspaceSession(state: WorkspaceState, sessionId: string): Session | undefined {
  const pinnedSession = state.pinnedSessions.find((session) => session.session_id === sessionId);
  if (pinnedSession) return pinnedSession;
  for (const sessions of Object.values(state.projectSessions)) {
    const projectSession = sessions.find((session) => session.session_id === sessionId);
    if (projectSession) return projectSession;
  }
  const sessionState = useSessionStore.getState();
  if (sessionState.currentSession?.session_id === sessionId) return sessionState.currentSession;
  return sessionState.sessions.find((session) => session.session_id === sessionId);
}

function mergeSessionProjectContext(session: Session, previousSession: Session | undefined): Session {
  if (!previousSession) return session;
  return {
    ...session,
    project_id: session.project_id || previousSession.project_id || '',
    project_dir: session.project_dir || previousSession.project_dir || '',
  };
}

function mergeVisibleSessionTitles(serverSessions: Session[], visibleSessions: Session[]): Session[] {
  const localSessions = getLocalSessionsById();
  const visibleSessionsById = new Map(visibleSessions.map((session) => [session.session_id, session]));
  return serverSessions.map((session) => mergeLocalTitle(
    session,
    localSessions.get(session.session_id) ?? visibleSessionsById.get(session.session_id),
  ));
}

function shouldKeepPendingLocalSession(session: Session): boolean {
  if (session.pinned) return false;
  if (!getSessionTitle(session)) return false;
  const runtime = useChatStore.getState().getRuntime(session.session_id);
  return session.is_processing === true
    || runtime?.isProcessing === true
    || runtime?.isPaused === true;
}

function reconcileVisibleProjectSessions(serverSessions: Session[], visibleSessions: Session[]): Session[] {
  const mergedServerSessions = mergeVisibleSessionTitles(serverSessions, visibleSessions);
  const serverSessionIds = new Set(serverSessions.map((session) => session.session_id));
  const pendingLocalSessions = visibleSessions.filter(
    (session) => !serverSessionIds.has(session.session_id) && shouldKeepPendingLocalSession(session),
  );
  return [...pendingLocalSessions, ...mergedServerSessions];
}

function getReconciledTotal(serverTotal: number | undefined, sessions: Session[]): number {
  const normalizedServerTotal = typeof serverTotal === 'number' && Number.isFinite(serverTotal)
    ? serverTotal
    : 0;
  return Math.max(normalizedServerTotal, sessions.length);
}

function getProjectSessionListsAfterPin(
  state: WorkspaceState,
  projectId: string,
  session: Session,
  pinned: boolean,
): Record<string, Session[]> {
  if (pinned) {
    return state.projectSessions;
  }
  return {
    ...state.projectSessions,
    [projectId]: upsertSessionByActivity(state.projectSessions[projectId] || [], session, usesMergedTaskList(state, projectId)),
  };
}

/** 工作区全量刷新代数：新刷新开始时递增，过期请求在写回前丢弃，避免归档/撤销竞态导致列表闪烁。 */
let workspaceRefreshEpoch = 0;
let projectListRequestId = 0;
let appliedProjectListRequestId = 0;
let workspaceModeRevision = 0;
let projectSessionsRequestId = 0;
let pinnedSessionsRequestId = 0;
const pendingProjectSessionRequests = new Map<string, number>();

export function getWorkspaceModeRevision(): number {
  return workspaceModeRevision;
}

export const useWorkspaceStore = create<WorkspaceState>((set, get) => ({
  workMode: readStoredWorkMode(),
  conversationLimit: PROJECT_SESSION_PAGE_SIZE,
  projects: [],
  projectSessions: {},
  projectSessionTotals: {},
  sessionVisibility: {},
  pinnedSessions: [],
  selectedProject: null,
  expandedProjectIds: {},
  isLoadingProjects: false,
  serviceErrors: {},
  error: null,

  setWorkMode: async (workMode) => {
    if (get().workMode === workMode) return;
    workspaceModeRevision += 1;
    // Invalidate pending lists even when switching back to a previously used mode.
    appliedProjectListRequestId = ++projectListRequestId;
    persistWorkMode(workMode);
    set({
      workMode,
      conversationLimit: PROJECT_SESSION_PAGE_SIZE,
      projects: [],
      projectSessions: {},
      projectSessionTotals: {},
      sessionVisibility: {},
      pinnedSessions: [],
      selectedProject: null,
      expandedProjectIds: {},
      error: null,
    });
    const activeSessionId = useChatStore.getState().activeSessionId;
    if (workMode === 'work' && activeSessionId) {
      useSessionStore.getState().removeEnabledPlugin(activeSessionId, 'ttse');
    }
    await get().loadProjects();
  },

  loadProjects: async (refreshEpoch?: number) => {
    const requestId = ++projectListRequestId;
    const workspace = getWorkspaceContext();
    const requestedWorkMode = get().workMode;
    set({ isLoadingProjects: true, error: null });
    try {
      const visible = nativeConnections.getSnapshot().visible;
      const serviceIds = visible.length ? visible : [undefined];
      const results = await Promise.allSettled(serviceIds.map((serviceId) => projectRegistryClient.list('all', requestedWorkMode, serviceId)));
      if (get().workMode !== requestedWorkMode || workspace !== getWorkspaceContext()) return true;
      if (refreshEpoch !== undefined && refreshEpoch !== workspaceRefreshEpoch) return true;
      if (requestId < appliedProjectListRequestId) return true;
      const failure = results.find((entry) => entry.status === 'rejected');
      if (!visible.length && failure?.status === 'rejected') throw failure.reason;
      const serviceErrors: Record<string, boolean> = {};
      const projects = results.flatMap((entry, index) => {
        const serviceId = serviceIds[index];
        if (entry.status === 'fulfilled') return (entry.value.projects ?? []).map((project) => normalizeProject(project, requestedWorkMode));
        if (!serviceId) return [];
        serviceErrors[serviceId] = true;
        return get().projects.filter((project) => entityServiceId(project.project_id) === serviceId);
      });
      if (requestedWorkMode === 'design' && !projects.some(isDefaultProject)) {
        projects.push(designDefaultProject());
      }
      appliedProjectListRequestId = requestId;
      set((state) => {
        // 项目会话需要经过 Gateway → AgentServer，并且后端每次查询都会扫描
        // 当前用户的会话元数据。首屏若把所有历史项目默认展开，会同时触发 N 次
        // 全量扫描；仅默认项目初始展开，其余项目在用户展开时再加载。
        const expandedProjectIds = { ...state.expandedProjectIds };
        for (const project of projects) {
          if (expandedProjectIds[project.project_id] === undefined) {
            expandedProjectIds[project.project_id] = isDefaultProject(project);
          }
        }
        return {
          projects,
          expandedProjectIds,
          serviceErrors,
          selectedProject: state.selectedProject
            ? findProject(projects, state.selectedProject.project_id)
            : null,
          isLoadingProjects: requestId === projectListRequestId ? false : state.isLoadingProjects,
        };
      });
      await get().loadPinnedSessions(refreshEpoch);
      return results.some((entry) => entry.status === 'fulfilled');
    } catch (error) {
      if (requestId !== projectListRequestId || workspace !== getWorkspaceContext()) return true;
      if (get().workMode !== requestedWorkMode) return true;
      if (refreshEpoch !== undefined && refreshEpoch !== workspaceRefreshEpoch) return true;
      set({ isLoadingProjects: false, error: error instanceof Error ? error.message : String(error) });
      return false;
    }
  },

  loadProjectSessions: async (projectId, limit, refreshEpoch) => {
    const requestedRefreshEpoch = refreshEpoch ?? workspaceRefreshEpoch;
    if (requestedRefreshEpoch !== workspaceRefreshEpoch) return;
    const requestedLimit = limit ?? getVisibleCount(get(), projectId);
    const workspace = getWorkspaceContext();
    const mode = get().workMode;
    const modeRevision = getWorkspaceModeRevision();
    const requestId = ++projectSessionsRequestId;
    pendingProjectSessionRequests.set(projectId, requestId);
    const isCurrent = () => pendingProjectSessionRequests.get(projectId) === requestId
      && workspace === getWorkspaceContext()
      && get().workMode === mode
      && getWorkspaceModeRevision() === modeRevision
      && requestedRefreshEpoch === workspaceRefreshEpoch;
    // Keep pagination intent while this read is pending so refreshes use it too.
    set((state) => ({
      sessionVisibility: { ...state.sessionVisibility, [projectId]: { visibleCount: requestedLimit } },
    }));
    try {
      const payload = await projectRegistryClient.getSessions(projectId, requestedLimit, mode);
      if (!isCurrent()) return;
      const sessions = reconcileVisibleProjectSessions(
        (payload.sessions || []).filter((session) => (session.work_mode || 'work') === mode),
        get().projectSessions[projectId] || [],
      );
      const total = getReconciledTotal(payload.total, sessions);
      set((state) => ({
        projectSessions: {
          ...state.projectSessions,
          [projectId]: sessions,
        },
        projectSessionTotals: {
          ...state.projectSessionTotals,
          [projectId]: total,
        },
        sessionVisibility: {
          ...state.sessionVisibility,
          [projectId]: { visibleCount: requestedLimit },
        },
      }));
    } catch (error) {
      if (!isCurrent()) return;
      console.error('Failed to load project sessions', error);
      set((state) => ({
        error: error instanceof Error ? error.message : String(error),
        projectSessions: Object.prototype.hasOwnProperty.call(state.projectSessions, projectId)
          ? state.projectSessions
          : { ...state.projectSessions, [projectId]: [] },
      }));
    } finally {
      if (pendingProjectSessionRequests.get(projectId) === requestId) {
        pendingProjectSessionRequests.delete(projectId);
      }
    }
  },

  showMoreSessions: async (projectId) => {
    const state = get();
    const currentVisibleCount = getVisibleCount(state, projectId);
    const nextVisibleCount = currentVisibleCount + PROJECT_SESSION_PAGE_SIZE;
    await get().loadProjectSessions(projectId, nextVisibleCount);
  },

  collapseSessions: async (projectId) => {
    await get().loadProjectSessions(projectId, PROJECT_SESSION_PAGE_SIZE);
  },

  setConversationLimit: async (limit) => {
    set({ conversationLimit: limit });
    const { projects, loadProjectSessions } = get();
    await Promise.all(projects.filter(isDefaultProject).map(({ project_id }) => loadProjectSessions(project_id)));
  },

  loadPinnedSessions: async (refreshEpoch) => {
    const requestedRefreshEpoch = refreshEpoch ?? workspaceRefreshEpoch;
    if (requestedRefreshEpoch !== workspaceRefreshEpoch) return;
    const requestId = ++pinnedSessionsRequestId;
    const workspace = getWorkspaceContext();
    const requestedWorkMode = get().workMode;
    const modeRevision = getWorkspaceModeRevision();
    const isCurrent = () => requestId === pinnedSessionsRequestId
      && workspace === getWorkspaceContext()
      && get().workMode === requestedWorkMode
      && getWorkspaceModeRevision() === modeRevision
      && requestedRefreshEpoch === workspaceRefreshEpoch;
    try {
      const visible = nativeConnections.getSnapshot().visible;
      const serviceIds = visible.length ? visible : [undefined];
      const results = await Promise.allSettled(serviceIds.map((serviceId) => projectRegistryClient.pinnedSessions(serviceId)));
      if (!isCurrent()) return;
      const failure = results.find((entry) => entry.status === 'rejected');
      if (!visible.length && failure?.status === 'rejected') throw failure.reason;
      const { workMode, projects, pinnedSessions } = get();
      const sessions = results.flatMap((entry, index) => entry.status === 'fulfilled'
        ? entry.value.sessions ?? []
        : pinnedSessions.filter((session) => entityServiceId(session.session_id) === serviceIds[index]));
      const visibleProjectIds = new Set(projects.map((project) => project.project_id));
      set({
        pinnedSessions: mergeLocalSessionTitles(sessions)
          .filter((session) => {
            if (session.work_mode) return session.work_mode === workMode;
            if (session.project_id) return visibleProjectIds.has(session.project_id);
            return workMode === 'work';
          }),
      });
    } catch (error) {
      if (!isCurrent()) return;
      console.error('Failed to load pinned sessions', error);
      set({ error: error instanceof Error ? error.message : String(error) });
    }
  },

  setSelectedProject: (project) => set({ selectedProject: project }),
  toggleProjectExpanded: (projectId) => set((state) => ({
    expandedProjectIds: {
      ...state.expandedProjectIds,
      [projectId]: !state.expandedProjectIds[projectId],
    },
  })),

  createProject: async (name, projectDir) => {
    const creationContext = getWorkspaceContext();
    const modeRevision = getWorkspaceModeRevision();
    const isCurrent = () => creationContext === getWorkspaceContext() && modeRevision === getWorkspaceModeRevision();
    const workspace = nativeConnections.getSnapshot();
    const serviceId = projectDir
      ? workspace.services.find((service) => service.transport === 'local')?.id
      : entityServiceId(useChatStore.getState().activeSessionId) ?? workspace.defaultConnection;
    if (workspace.services.length && !serviceId) throw new Error(i18n.t('webuiExtensions.serviceDisconnected'));
    const created = await projectRegistryClient.create(name, projectDir, get().workMode, serviceId);
    if (!isCurrent()) return created.project;
    await get().loadProjects();
    if (!isCurrent()) return created.project;
    // 用同一目录 + work_mode 创建项目会恢复被隐藏的同名项目，其定时任务
    // 重新回到 cron 列表（默认停用）；cron 缓存必须跟着刷一次。
    await useCronStore.getState().loadJobs();
    if (!isCurrent()) return created.project;
    const project = findProject(get().projects, created.project_id);
    if (!project) throw new Error('project.create returned a project that is missing from project.list');
    set((state) => ({
      expandedProjectIds: { ...state.expandedProjectIds, [project.project_id]: true },
    }));
    return project;
  },

  renameProject: async (projectId, name) => {
    await projectRegistryClient.rename(projectId, name);
    await get().loadProjects();
  },

  pinProject: async (projectId, pinned) => {
    await projectRegistryClient.pin(projectId, pinned);
    await get().loadProjects();
  },

  hideProjectLocally: (projectId) => {
    const ids = collectProjectSessionIds(get(), projectId);
    get().removeSessions(ids);
    set((state) => ({
      projects: state.projects.filter((project) => project.project_id !== projectId),
      selectedProject: state.selectedProject?.project_id === projectId ? null : state.selectedProject,
    }));
  },

  removeProject: async (projectId) => {
    const result = await projectRegistryClient.remove(projectId);
    get().hideProjectLocally(projectId);
    // 隐藏的项目不能再作为新建会话的默认归属：后端会拒绝它的会话绑定。
    if (get().selectedProject?.project_id === projectId) {
      const { projects, workMode } = get();
      const fallback = findProject(projects, findDefaultProjectId(projects, entityServiceId(projectId) ?? 'local', workMode));
      set({ selectedProject: fallback });
    }
    // The mutation is complete. Slow list reconciliation must not keep the
    // confirmation dialog busy or turn a successful removal into an error.
    void get().refreshWorkspaceAndCron().catch((error) => {
      console.warn('Failed to refresh workspace after project removal', error);
    });
    return result;
  },

  restoreProject: async (projectId) => {
    await projectRegistryClient.restore(projectId);
    await get().refreshWorkspaceAndCron();
  },

  archiveSession: async (sessionId) => {
    const response = await archivedTaskClient.archiveSession(sessionId);
    const result = findBatchSessionResult(response, sessionId);
    if (!result?.ok) {
      const error = new Error(result?.error || 'Failed to archive session');
      // finishing 透传给 UI：SESSION_BUSY 时区分「回合收尾中」与「运行中」文案。
      Object.assign(error, { code: result?.code, finishing: result?.finishing === true });
      throw error;
    }
  },

  removeSessionLocally: (sessionId) => {
    set((state) => {
      let ownerProjectId: string | null = null;
      for (const [projectId, sessions] of Object.entries(state.projectSessions)) {
        if (sessions.some((session) => session.session_id === sessionId)) {
          ownerProjectId = projectId;
          break;
        }
      }
      if (
        !ownerProjectId
        && !state.pinnedSessions.some((session) => session.session_id === sessionId)
      ) {
        return state;
      }
      return {
        projectSessions: patchSessionLists(
          state.projectSessions,
          sessionId,
          {},
          { removeFromProjectLists: true },
        ),
        pinnedSessions: state.pinnedSessions.filter((session) => session.session_id !== sessionId),
        projectSessionTotals: ownerProjectId
          ? {
              ...state.projectSessionTotals,
              [ownerProjectId]: Math.max(0, (state.projectSessionTotals[ownerProjectId] ?? 1) - 1),
            }
          : state.projectSessionTotals,
      };
    });
  },

  // 归档/恢复/删除相关事件与操作后的统一对账入口：刷新项目、置顶会话
  // 以及默认项目与已展开项目的会话列表。用 epoch 丢弃过期写回，避免归档/撤销交错时列表闪烁。
  refreshWorkspaceData: async () => {
    const epoch = ++workspaceRefreshEpoch;
    // loadProjects 内部会以同一 epoch 刷新置顶会话，此处无需重复请求。
    await get().loadProjects(epoch);
    if (epoch !== workspaceRefreshEpoch) return;
    const state = get();
    await Promise.all(state.projects
      .filter((project) => isDefaultProject(project) || Boolean(state.expandedProjectIds[project.project_id]))
      .map((project) => state.loadProjectSessions(project.project_id, undefined, epoch)));
  },

  refreshWorkspaceAndCron: async () => {
    await get().refreshWorkspaceData();
    await useCronStore.getState().loadJobs();
  },

  removeSessions: (sessionIds) => {
    const ids = new Set(sessionIds);
    // 项目菜单没有单会话菜单的当前路由回调，批量归档也必须退出已移除的会话。
    const route = parseChatRoute(window.location.pathname);
    if (route?.kind === 'chat-session' && ids.has(route.sessionId)) {
      window.history.replaceState(null, '', '/chat/new');
      window.dispatchEvent(new PopStateEvent('popstate'));
    }
    for (const id of ids) useSessionStore.getState().removeSession(id);
    set((state) => ({
      projectSessions: Object.fromEntries(Object.entries(state.projectSessions).map(([id, sessions]) => [
        id, sessions.filter((session) => !ids.has(session.session_id)),
      ])),
      pinnedSessions: state.pinnedSessions.filter((session) => !ids.has(session.session_id)),
    }));
  },

  upsertSession: (session, options = {}) => {
    const isCronSession = Boolean(session.cron_id?.trim());
    set((current) => {
      if ((session.work_mode || 'work') !== current.workMode) return current;
      const remainingProjectSessions = patchSessionLists(current.projectSessions, session.session_id, {}, {
        removeFromProjectLists: true,
      });
      // cron 会话由 cronStore 在对应定时任务节点展示。WebSocket / metadata
      // 的增量更新不能把它临时插入项目普通会话列表，否则在下一次全量刷新前
      // 会同时出现在两个位置。已置顶的会话沿用现有规则，展示在置顶区。
      if (isCronSession && !session.pinned) {
        return {
          projectSessions: remainingProjectSessions,
          pinnedSessions: current.pinnedSessions.filter(
            (item) => item.session_id !== session.session_id,
          ),
        };
      }
      const projectId = findProjectIdForSession(current.projects, session);
      const currentProjectSessions = current.projectSessions[projectId] || [];
      const sessionWasVisible = currentProjectSessions.some((item) => item.session_id === session.session_id);
      const pinnedSessions = session.pinned
        ? upsertSessionByActivity(current.pinnedSessions, session)
        : current.pinnedSessions.filter((item) => item.session_id !== session.session_id);
      const visibleCount = getVisibleCount(current, projectId);
      const projectSessions = session.pinned
        ? currentProjectSessions.filter((item) => item.session_id !== session.session_id)
        : upsertSessionByActivity(currentProjectSessions, session, usesMergedTaskList(current, projectId)).slice(0, visibleCount);
      const currentTotal = current.projectSessionTotals[projectId] ?? currentProjectSessions.length;
      const nextTotal = options.isNew && !sessionWasVisible
        ? currentTotal + 1
        : currentTotal;

      return {
        pinnedSessions,
        projectSessions: {
          ...remainingProjectSessions,
          [projectId]: projectSessions,
        },
        projectSessionTotals: {
          ...current.projectSessionTotals,
          [projectId]: nextTotal,
        },
      };
    });
  },

  pinSession: async (sessionId, pinned) => {
    const sessionState = useSessionStore.getState();
    const previousSession = findWorkspaceSession(get(), sessionId);
    const result = await projectRegistryClient.pinSession(sessionId, pinned);
    const latestSession = await projectRegistryClient.getSessionMetadata(sessionId);
    const patch = {
      ...mergeSessionProjectContext(latestSession, previousSession),
      pinned: result.pinned,
      pin_order: result.pin_order,
    };
    const projectId = findProjectIdForSession(get().projects, patch);
    sessionState.updateSession(sessionId, patch);
    set((state) => ({
      projectSessions: patchSessionLists(
        getProjectSessionListsAfterPin(state, projectId, patch, pinned),
        sessionId,
        patch,
        { removeFromProjectLists: pinned },
      ),
      pinnedSessions: pinned
        ? state.pinnedSessions
        : state.pinnedSessions.filter((item) => item.session_id !== sessionId),
    }));
    await get().loadPinnedSessions();
    await get().loadProjectSessions(projectId);
  },

  renameSession: async (sessionId, title) => {
    const result = await projectRegistryClient.renameSession(sessionId, title);
    const renamedAt = new Date().toISOString();
    const patch: Partial<Session> = {
      title: result.title,
      display_title: result.title,
      is_custom_title: true,
      title_source: 'user',
      renamed_at: renamedAt,
    };
    useSessionStore.getState().updateSession(sessionId, patch);
    set((state) => ({
      projectSessions: patchSessionLists(state.projectSessions, sessionId, patch),
      pinnedSessions: state.pinnedSessions.map((session) => (
        session.session_id === sessionId ? { ...session, ...patch } : session
      )),
    }));
    await get().loadPinnedSessions();
    const sessionState = useSessionStore.getState();
    const session =
      sessionState.currentSession?.session_id === sessionId
        ? sessionState.currentSession
        : sessionState.sessions.find((item) => item.session_id === sessionId);
    const projectId = session ? findProjectIdForSession(get().projects, session) : null;
    if (projectId) await get().loadProjectSessions(projectId);
  },

  patchSession: (sessionId, patch) => {
    set((state) => ({
      projectSessions: patchSessionLists(state.projectSessions, sessionId, patch),
      pinnedSessions: state.pinnedSessions.map((session) => (
        session.session_id === sessionId ? { ...session, ...patch } : session
      )),
    }));
  },

  refreshSessionWorkspace: async (session) => {
    await get().loadProjects();
    const projectId = session ? findProjectIdForSession(get().projects, session) : null;
    if (projectId) {
      await get().loadProjectSessions(projectId);
    }
  },
}));
