import { createElement, useRef, useState, type ReactNode } from 'react';
import { createPortal, flushSync } from 'react-dom';
import { Archive, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { toast } from '../../components/ui';
import {
  getArchiveErrorCode,
  getArchiveErrorFinishingCause,
  batchResultFinishingCause,
  archivedTaskClient,
  findBatchSessionResult,
} from '../../features/workspace/archivedTaskClient';
import { isTeamAgentMode } from '../../features/planMode/wireMode';
import { TEAM_QUOTA_INVALIDATED_EVENT } from '../../services/teamApi';
import { projectRegistryClient } from '../../features/workspace/projectRegistryClient';
import { requestSettingsModule } from '../../features/settings/settingsNavigation';
import {
  useChatStore,
  useCronStore,
  useGoalStore,
  useHarnessStore,
  usePlanStore,
  useSessionStore,
  useSubagentStore,
  useTodoStore,
  useTeamSelectorStore,
  useWorkspaceStore,
} from '../../stores';
import type { ProjectInfo, Session } from '../../types';
import { toDisplaySessionTitle } from '../../utils/documentMessage';
import { forgetCreatedConversation } from '../state/newConversationLifecycle';
import { deleteSessionViewport } from '../../features/chatTimeline/sessionViewportCache';
import { DeleteDialog } from '../dialogs/Dialogs';
import { ProjectArchiveDialog, resolveProjectArchiveSessionCount } from './ProjectArchiveDialog';
import { projectCreateErrorKey } from './projectCreateErrors';
import { isLikelyAbsolutePath } from '../../features/workspace/projectDirectoryPicker';
import { ProjectDirectoryList, ProjectNameField, useProjectDirectories } from './ProjectDirectoryList';
import type { SidebarMenuItem } from './SidebarMenu.types';
import { getProjectMenuItems, getSessionMenuItems } from './sidebarMenuSchema';
import DeleteIcon from '../../assets/work-mode/delete.svg?react';
import EditIcon from '../../assets/work-mode/edit.svg?react';
import FolderIcon from '../../assets/work-mode/folder.svg?react';
import PinIcon from '../../assets/work-mode/pin.svg?react';
import UnpinIcon from '../../assets/work-mode/unpin.svg?react';

export type SidebarMenuOptions =
  | {
      type: 'session';
      session: Session;
      /** 项目内会话用不同置顶文案；cron 会话会自动禁用归档 */
      scope?: 'project' | 'conversation';
      activeSessionId: string | null;
      onLeaveActiveSession: () => void;
    }
  | {
      type: 'project';
      project: ProjectInfo;
      archiveSessionsDisabled?: boolean;
      /** 项目移除成功后回调（如 Design 页需要离开已移除项目的路由） */
      onRemoved?: (projectId: string) => void;
    };

type RenameTarget =
  | { kind: 'project'; id: string; value: string; primary: string; directories: string[]; directoryInfo?: ProjectInfo['directories']; revision?: string }
  | { kind: 'session'; id: string; value: string };

type Translate = (key: string, options?: Record<string, unknown>) => string;

function isDefaultProject(project: ProjectInfo): boolean {
  return project.is_default || project.project_id === 'default' || project.project_id === 'default_code';
}

function isCronSession(session: Session): boolean {
  return Boolean(session.cron_id) || session.session_id.startsWith('cron_');
}

function getSessionTitle(session: Session, fallback: string): string {
  const raw = session.display_title?.trim() || session.title?.trim() || fallback;
  return toDisplaySessionTitle(raw) || fallback;
}

function archiveErrorKey(error: unknown): string {
  const code = getArchiveErrorCode(error);
  if (code === 'OPERATION_IN_PROGRESS') {
    return 'multiSession.project.errors.archiveSessionFinalizing';
  }
  if (code === 'SESSION_BUSY') {
    // 会话会自行结束，引导稍后重试，而不是让用户先手动停止一个已经停过的
    // 会话。成因不同文案不同：subagent 退出与 Team 回合收尾是两件事。
    const cause = getArchiveErrorFinishingCause(error);
    if (cause === 'subagent') {
      return 'multiSession.project.errors.archiveSessionSubagentFinishing';
    }
    return cause === 'team'
      ? 'multiSession.project.errors.archiveSessionFinishing'
      : 'multiSession.project.errors.archiveSessionBusy';
  }
  if (code === 'FORBIDDEN') return 'multiSession.project.errors.archiveForbidden';
  if (code === 'NOT_FOUND') return 'multiSession.project.errors.archiveNotFound';
  return 'multiSession.project.errors.archiveFailed';
}

function refreshExpandedCronSessions() {
  const cronStore = useCronStore.getState();
  for (const [groupId, isOpen] of Object.entries(cronStore.expandedCronGroups)) {
    if (!isOpen) continue;
    const cronId = groupId.startsWith('cron-') ? groupId.slice(5) : groupId;
    const job = cronStore.jobs.find((j) => j.id === cronId);
    if (!job) continue;
    void cronStore.loadCronSessions(job.project_id || 'default', cronId);
  }
}

/** 会话置顶/取消置顶（菜单项与行内置顶按钮共用） */
export async function toggleSessionPin(session: Session, translate: Translate): Promise<void> {
  try {
    await useWorkspaceStore.getState().pinSession(session.session_id, !session.pinned);
  } catch (error) {
    // 缺任务标识的存量 cron 会话被后端 FORBIDDEN 拒绝：给出可读原因而不是
    // 生涩的通用失败文案（会话仍留在原列表，用户不会丢失入口）。
    const code = getArchiveErrorCode(error);
    if (code === 'PIN_METADATA_UNREADABLE') {
      toast.open({ content: translate('multiSession.project.pinMetadataUnreadable'), variant: 'error' });
    } else if (code === 'FORBIDDEN') {
      toast.open({
        content: translate('multiSession.project.errors.pinCronNoIdentity'),
        variant: 'error',
      });
    } else {
      toast.open({
        content: `${translate('multiSession.project.pinFailed')}: ${error instanceof Error ? error.message : String(error)}`,
        variant: 'error',
      });
    }
  } finally {
    refreshExpandedCronSessions();
  }
}

function openArchiveFailureToast(content: string) {
  toast.open({
    content,
    variant: 'error',
    duration: 5,
  });
}

/** 移除/恢复项目失败时的可翻译文案；重名冲突、定时任务停止失败与会话运行中都给出可操作提示。 */
function projectActionErrorText(error: unknown, translate: Translate): string {
  const code = getArchiveErrorCode(error);
  if (code === 'PROJECT_NAME_CONFLICT') {
    return translate('multiSession.project.errors.projectNameConflict');
  }
  if (code === 'CRON_STOP_FAILED') {
    return translate('multiSession.project.errors.cronStopFailed');
  }
  if (code === 'OPERATION_IN_PROGRESS') {
    return translate('multiSession.project.errors.removeSessionFinalizing');
  }
  if (code === 'SESSION_BUSY') {
    return translate('multiSession.project.errors.removeSessionBusy');
  }
  return error instanceof Error ? error.message : String(error);
}

function openArchiveSuccessToast(
  translate: Translate,
  options: { content: string; onUndo: () => Promise<void>; replaceExisting?: boolean },
) {
  // 单会话归档替换旧提示；批量归档可能与失败 toast 并存
  if (options.replaceExisting !== false) {
    toast.closeAll();
  }
  toast.open({
    content: options.content,
    icon: createElement(Archive, { 'aria-hidden': true, size: 16, strokeWidth: 1.8 }),
    duration: 5,
    actions: [
      {
        label: translate('multiSession.project.archiveView'),
        onClick: () => requestSettingsModule('archivedTasks'),
      },
      {
        label: translate('multiSession.project.archiveUndo'),
        onClick: () => {
          void (async () => {
            try {
              await options.onUndo();
            } catch (error) {
              openArchiveFailureToast(translate(archiveErrorKey(error)));
            }
          })();
        },
      },
    ],
  });
}

function RenameDialog({
  title,
  initialValue,
  project,
  placeholder,
  error,
  onCancel,
  onSubmit,
  onRemove,
  hidden = false,
}: {
  title: string;
  initialValue: string;
  project?: Extract<RenameTarget, { kind: 'project' }>;
  placeholder: string;
  error?: string | null;
  onCancel: () => void;
  onRemove?: () => void;
  hidden?: boolean;
  onSubmit: (value: string, directories?: string[], primary?: string) => void;
}) {
  const { t } = useTranslation();
  const [value, setValue] = useState(initialValue);
  const folders = useProjectDirectories(project?.primary, project?.directories);
  const { primary, directories } = folders;

  const NameInput = project ? ProjectNameField : 'input';
  return (
    <div className="conversation-path-dialog-backdrop" style={hidden ? { display: 'none' } : undefined} role="presentation" data-testid="multi-session-path-dialog-backdrop">
      <form
        className={project ? "conversation-path-dialog project-editor" : "conversation-path-dialog"}
        data-testid="multi-session-path-dialog"
        onSubmit={async (event) => {
          event.preventDefault();
          const trimmed = value.trim();
          if (!trimmed || folders.busy) return;
          if (!project) {
            onSubmit(trimmed);
            return;
          }
          const next = await folders.resolve();
          if (!next || (project.primary && !next.primary)) return;
          onSubmit(trimmed,
            next.directories !== project.directories ? next.directories : undefined,
            next.primary !== project.primary ? next.primary : undefined);
        }}
      >
        {project && <button type="button" className="conversation-path-dialog__close" aria-label={t('common.close')} onClick={onCancel}>
          <X size={16} aria-hidden />
        </button>}
        <div className="conversation-path-dialog__title" data-testid="multi-session-path-dialog-title">{title}</div>
        <NameInput
          id="multi-session-path-dialog-input"
          className="conversation-path-dialog__input"
          data-testid="multi-session-path-dialog-input"
          readOnly={folders.checking}
          value={value}
          onChange={(event) => setValue(event.target.value)}
          placeholder={placeholder}
          maxLength={200}
          autoFocus
        />
        {project && (
          <ProjectDirectoryList draft={folders} primaryTestId="multi-session-project-edit-primary"
            requireDirectory={Boolean(project.primary)} directoryInfo={project.directoryInfo} />
        )}
        {project && (folders.manualPath?.trim() || primary !== project.primary || directories.length !== project.directories.length
          || directories.some((path, i) => path !== project.directories[i])) && (
          <p className="project-editor__hint" role="status">{t('multiSession.project.newChatsOnly')}</p>
        )}
        {error ? <div className="conversation-path-dialog__error" data-testid="multi-session-path-dialog-error">{error}</div> : null}
        <div className="conversation-path-dialog__actions" data-testid="multi-session-path-dialog-actions">
          {onRemove && <button type="button" className="conversation-project-remove-action" onClick={onRemove} disabled={folders.checking}
            data-testid="multi-session-project-edit-remove">{t('multiSession.project.removeProject')}</button>}
          <button type="button" onClick={onCancel} data-testid="multi-session-path-dialog-cancel">{t('multiSession.project.cancel')}</button>
          <button type="submit" disabled={folders.busy || !value.trim() || (!!project?.primary && !primary.trim())} data-testid="multi-session-path-dialog-confirm">{t(project ? 'common.save' : 'multiSession.project.confirm')}</button>
        </div>
      </form>
    </div>
  );
}

function ProjectRemoveDialog({
  project,
  error,
  notice,
  deleting,
  onCancel,
  onDelete,
}: {
  project: ProjectInfo;
  error?: string | null;
  notice?: string | null;
  deleting: boolean;
  onCancel: () => void;
  onDelete: () => void;
}) {
  const { t } = useTranslation();
  return (
    <DeleteDialog
      title={project.name}
      dialogTitle={t('multiSession.project.removeProject')}
      confirmLabel={t('multiSession.project.removeProjectConfirm')}
      descriptionKey="multiSession.project.removeProjectDescription"
      descriptionValues={{ projectName: project.name }}
      deleting={deleting}
      error={error ?? null}
      notice={notice ?? null}
      onCancel={onCancel}
      onDelete={onDelete}
    />
  );
}

function menuIcon(key: string, pinned: boolean): ReactNode {
  if (key === 'pin') {
    return pinned
      ? createElement(UnpinIcon, { 'aria-hidden': true })
      : createElement(PinIcon, { 'aria-hidden': true });
  }
  if (key === 'rename') return createElement(EditIcon, { 'aria-hidden': true });
  if (key === 'archive' || key === 'archive-sessions') {
    return key === 'archive'
      ? createElement(Archive, { 'aria-hidden': true, size: 16, strokeWidth: 1.8 })
      : createElement(FolderIcon, { 'aria-hidden': true });
  }
  if (key === 'delete') return createElement(DeleteIcon, { 'aria-hidden': true });
  return null;
}

/** 侧边栏菜单业务 Hook：生成 items schema + 弹框；不负责列表布局 */
export function useSidebarMenu(options: SidebarMenuOptions): {
  items: SidebarMenuItem[];
  dialogs: ReactNode;
} {
  const { t } = useTranslation();
  const [renameTarget, setRenameTarget] = useState<RenameTarget | null>(null);
  const [renameError, setRenameError] = useState<string | null>(null);
  const [deleteProjectTarget, setDeleteProjectTarget] = useState<ProjectInfo | null>(null);
  const [projectAction, setProjectAction] = useState<'delete' | 'archive'>('delete');
  const [deleteProjectBusy, setDeleteProjectBusy] = useState(false);
  const [deleteProjectError, setDeleteProjectError] = useState<string | null>(null);
  const [deleteProjectNotice, setDeleteProjectNotice] = useState<string | null>(null);
  const [deleteSessionTarget, setDeleteSessionTarget] = useState<Session | null>(null);
  const [deleteSessionBusy, setDeleteSessionBusy] = useState(false);
  const [deleteSessionError, setDeleteSessionError] = useState<string | null>(null);
  /** 打开归档确认框时快照会话数，避免提交过程中标题随列表刷新变化 */
  const [archiveDialogSessionCount, setArchiveDialogSessionCount] = useState<number | null>(null);
  const archiveInFlightRef = useRef(new Set<string>());

  const {
    renameSession,
    renameProject,
    pinProject,
    removeProject,
    archiveSession,
    removeSessionLocally,
    workMode,
  } = useWorkspaceStore();
  const loadCronSessions = useCronStore((s) => s.loadCronSessions);

  const activeSessionId = options.type === 'session' ? options.activeSessionId : null;
  const onLeaveActiveSession = options.type === 'session' ? options.onLeaveActiveSession : () => {};

  function leaveIfActive(sessionId: string) {
    if (sessionId === activeSessionId) onLeaveActiveSession();
  }

  function purgeSessionRuntimes(sessionId: string) {
    forgetCreatedConversation(sessionId);
    useSessionStore.getState().removeSession(sessionId);
    useSessionStore.getState().removeRuntime(sessionId);
    useTeamSelectorStore.getState().removeRuntime(sessionId);
    useChatStore.getState().removeRuntime(sessionId);
    useSubagentStore.getState().removeRuntime(sessionId);
    useTodoStore.getState().removeRuntime(sessionId);
    useHarnessStore.getState().removeRuntime(sessionId);
    useGoalStore.getState().removeRuntime(sessionId);
    // Plan 模式的 runtime（active、pendingExplicitEntry）也按 session 挂在内存里，
    // 侧边栏删除漏掉它会让已删会话的 plan 状态永久残留；App.tsx 的
    // handleTeamSessionsDeleted 删除路径已包含这条，这里对齐补齐。
    usePlanStore.getState().removeRuntime(sessionId);
    deleteSessionViewport(sessionId);
  }

  async function archiveSessionAction(session: Session) {
    const opKey = `session:${session.session_id}`;
    if (archiveInFlightRef.current.has(opKey)) return;
    archiveInFlightRef.current.add(opKey);
    try {
      await archiveSession(session.session_id);
      flushSync(() => {
        removeSessionLocally(session.session_id);
        openArchiveSuccessToast(t, {
          content: t('multiSession.project.conversationArchived'),
          onUndo: async () => {
            const response = await archivedTaskClient.unarchiveSession(session.session_id);
            const entry = findBatchSessionResult(response, session.session_id);
            if (!entry?.ok) {
              const error = new Error(entry?.error || 'Failed to unarchive session');
              Object.assign(error, {
                code: entry?.code,
                finishing: entry?.finishing,
                subagent_finishing: entry?.subagent_finishing,
              });
              throw error;
            }
            await useWorkspaceStore.getState().refreshWorkspaceAndCron();
          },
        });
      });
      leaveIfActive(session.session_id);
    } catch (error) {
      openArchiveFailureToast(t(archiveErrorKey(error)));
      await useWorkspaceStore.getState().refreshWorkspaceData();
    } finally {
      archiveInFlightRef.current.delete(opKey);
    }
  }

  async function deleteSession(session: Session) {
    await archivedTaskClient.deleteSession(session.session_id);
    // Legacy session metadata can omit the mode even though Session requires it.
    const mode = (session as { mode?: string }).mode;
    if (!mode || isTeamAgentMode(mode) || session.team_name) {
      window.dispatchEvent(new Event(TEAM_QUOTA_INVALIDATED_EVENT));
    }
    purgeSessionRuntimes(session.session_id);
    removeSessionLocally(session.session_id);
    if (session.cron_id) {
      void loadCronSessions(session.project_id || 'default', session.cron_id);
    } else {
      const cronStore = useCronStore.getState();
      for (const [jobId, sessions] of Object.entries(cronStore.cronSessions)) {
        if (sessions.some((item) => item.session_id === session.session_id)) {
          const job = cronStore.jobs.find((j) => j.id === jobId);
          void cronStore.loadCronSessions(job?.project_id || 'default', jobId);
        }
      }
    }
    await useWorkspaceStore.getState().refreshWorkspaceData();
    leaveIfActive(session.session_id);
  }

  async function submitRename(value: string, directories?: string[], primary?: string) {
    if (!renameTarget) return;
    setRenameError(null);
    try {
      if (renameTarget.kind === 'project') {
        if ([primary, ...(directories ?? [])].some((path) => path && !isLikelyAbsolutePath(path))) {
          setRenameError(t('multiSession.project.absolutePathError'));
          return;
        }
        await renameProject(renameTarget.id, value, directories, primary, renameTarget.revision);
      } else {
        await renameSession(renameTarget.id, value);
        refreshExpandedCronSessions();
      }
      setRenameTarget(null);
    } catch (error) {
      const key = projectCreateErrorKey(error);
      setRenameError(key ? t(key) : error instanceof Error ? error.message : String(error));
    }
  }

  async function submitDeleteProject() {
    if (!deleteProjectTarget || (projectAction === 'delete' && isDefaultProject(deleteProjectTarget))) return;
    // 运行中会话已按需求「略过」：确定键只关闭对话框，不重试归档操作
    if (deleteProjectNotice) {
      setDeleteProjectNotice(null);
      setDeleteProjectError(null);
      setDeleteProjectTarget(null);
      setArchiveDialogSessionCount(null);
      return;
    }
    setDeleteProjectBusy(true);
    setDeleteProjectError(null);
    try {
      const projectId = deleteProjectTarget.project_id;
      if (projectAction === 'delete') {
        const removed = await removeProject(projectId);
        setRenameTarget((target) => target?.kind === 'project' && target.id === projectId ? null : target);
        if (options.type === 'project') options.onRemoved?.(projectId);
        // 项目下没有定时任务时只提示“项目已移除”；字段缺失（旧网关）沿用原文案。
        toast.open({
          content: removed.stopped_cron_jobs === 0
            ? t('multiSession.project.projectRemoved')
            : t('multiSession.project.projectRemovedSummary'),
          variant: 'success',
          actions: [{
            label: t('multiSession.project.archiveUndo'),
            onClick: () => {
              void useWorkspaceStore.getState().restoreProject(projectId).catch((error) => {
                toast.open({ content: projectActionErrorText(error, t), variant: 'error' });
              });
            },
          }],
        });
      } else {
        const result = await projectRegistryClient.archiveSessions(projectId);
        const succeededIds = result.results.filter((item) => item.ok).map((item) => item.session_id);
        const failedItems = result.results.filter((item) => !item.ok);
        const workspace = useWorkspaceStore.getState();
        workspace.removeSessions(succeededIds);
        await Promise.all([workspace.loadProjects(), workspace.loadProjectSessions(projectId), workspace.loadPinnedSessions()]);
        setDeleteProjectTarget(null);
        setArchiveDialogSessionCount(null);
        if (activeSessionId && succeededIds.includes(activeSessionId)) {
          onLeaveActiveSession();
        }
        if (succeededIds.length > 0) {
          openArchiveSuccessToast(t, {
            content: t('multiSession.project.sessionsArchived', { count: succeededIds.length }),
            replaceExisting: failedItems.length === 0,
            onUndo: async () => {
              const response = await archivedTaskClient.unarchiveSessions(succeededIds);
              const failed = response.results.filter((item) => !item.ok);
              if (failed.length) {
                const error = new Error(failed[0]?.error || 'Failed to unarchive sessions');
                Object.assign(error, { code: failed[0]?.code });
                throw error;
              }
              // 撤销归档若命中"项目已移除"的会话，会连带恢复项目，其定时任务
              // 重新可见（默认停用），cron 列表要一起刷新。
              await useWorkspaceStore.getState().refreshWorkspaceAndCron();
            },
          });
        }
        if (failedItems.length > 0) {
          const busyItems = failedItems.filter((item) => item.code === 'SESSION_BUSY');
          const finishingItems = busyItems.filter((item) => batchResultFinishingCause(item) !== null);
          const subagentItems = busyItems.filter((item) => batchResultFinishingCause(item) === 'subagent');
          const failureContent = subagentItems.length === failedItems.length
            ? t('multiSession.project.archiveBatchFailedSubagentFinishing', { count: subagentItems.length })
            : finishingItems.length === failedItems.length
            ? t('multiSession.project.archiveBatchFailedFinishing', { count: finishingItems.length })
            : busyItems.length === failedItems.length
            ? t('multiSession.project.archiveBatchFailedRunning', { count: busyItems.length })
            : t('multiSession.project.archiveBatchFailed', { count: failedItems.length });
          openArchiveFailureToast(failureContent);
        }
        return;
      }
      setDeleteProjectTarget(null);
      setArchiveDialogSessionCount(null);
    } catch (error) {
      if (projectAction === 'archive') {
        setDeleteProjectTarget(null);
        setArchiveDialogSessionCount(null);
        openArchiveFailureToast(t(archiveErrorKey(error)));
        return;
      }
      setDeleteProjectError(projectActionErrorText(error, t));
    } finally {
      setDeleteProjectBusy(false);
    }
  }

  async function submitDeleteSession() {
    if (!deleteSessionTarget) return;
    setDeleteSessionBusy(true);
    setDeleteSessionError(null);
    try {
      await deleteSession(deleteSessionTarget);
      setDeleteSessionTarget(null);
      toast.open({ content: t('multiSession.project.conversationDeleted'), variant: 'success' });
    } catch (error) {
      const code = getArchiveErrorCode(error);
      setDeleteSessionError(
        error instanceof Error && error.message
          ? error.message
          : code === 'SESSION_BUSY'
            ? t('multiSession.project.errors.deleteSessionBusy')
            : t('multiSession.errors.delete'),
      );
    } finally {
      setDeleteSessionBusy(false);
    }
  }

  // 弹窗内联在行元素里时，:focus-within 触发的 z-index:10 会把 fixed 弹窗
  // 封顶在行的堆叠上下文内，开启轨迹后被 z-index:19 的视图切换工具栏盖住；
  // 挂到 body 才能真正全屏遮罩
  const dialogs: ReactNode = createPortal(
    <>
      {renameTarget ? (
        <RenameDialog
          title={t(renameTarget.kind === 'project' ? 'multiSession.project.editProject' : 'multiSession.project.rename')}
          project={renameTarget.kind === 'project' ? renameTarget : undefined}
          initialValue={renameTarget.value}
          placeholder={t('multiSession.project.renamePlaceholder')}
          error={renameError}
          onCancel={() => {
            setRenameError(null);
            setRenameTarget(null);
          }}
          onSubmit={submitRename}
          hidden={Boolean(deleteProjectTarget)}
          onRemove={options.type === 'project' && renameTarget.kind === 'project' && !isDefaultProject(options.project)
            ? () => {
                setProjectAction('delete');
                setDeleteProjectError(null);
                setDeleteProjectNotice(null);
                setDeleteProjectTarget(options.project);
              }
            : undefined}
        />
      ) : null}
      {deleteProjectTarget && projectAction === 'archive' ? (
        <ProjectArchiveDialog
          open
          sessionCount={archiveDialogSessionCount}
          archiving={deleteProjectBusy}
          onCancel={() => {
            if (deleteProjectBusy) return;
            setArchiveDialogSessionCount(null);
            setDeleteProjectTarget(null);
          }}
          onConfirm={() => { void submitDeleteProject(); }}
        />
      ) : null}
      {deleteProjectTarget && projectAction === 'delete' ? (
        <ProjectRemoveDialog
          project={deleteProjectTarget}
          deleting={deleteProjectBusy}
          error={deleteProjectError}
          notice={deleteProjectNotice}
          onCancel={() => {
            if (deleteProjectBusy) return;
            setDeleteProjectError(null);
            setDeleteProjectNotice(null);
            setDeleteProjectTarget(null);
          }}
          onDelete={() => { void submitDeleteProject(); }}
        />
      ) : null}
      {deleteSessionTarget ? (
        <DeleteDialog
          title={getSessionTitle(deleteSessionTarget, t('multiSession.untitled'))}
          dialogTitle={t('multiSession.deleteDialog.attention')}
          descriptionKey="multiSession.deleteDialog.permanentConfirm"
          descriptionValues={{}}
          confirmLabel={t('multiSession.project.confirm')}
          deleting={deleteSessionBusy}
          error={deleteSessionError}
          onCancel={() => {
            if (deleteSessionBusy) return;
            setDeleteSessionError(null);
            setDeleteSessionTarget(null);
          }}
          onDelete={() => { void submitDeleteSession(); }}
        />
      ) : null}
    </>,
    document.body,
  );

  let items: SidebarMenuItem[] = [];

  if (options.type === 'session') {
    const { session, scope = 'conversation' } = options;
    const pinned = Boolean(session.pinned);
    const cron = isCronSession(session);
    const handlers: Record<string, () => void> = {
      pin: () => { void toggleSessionPin(session, t); },
      rename: () => {
        setRenameError(null);
        setRenameTarget({
          kind: 'session',
          id: session.session_id,
          value: getSessionTitle(session, t('multiSession.untitled')),
        });
      },
      archive: () => { void archiveSessionAction(session); },
      delete: () => {
        setDeleteSessionError(null);
        setDeleteSessionTarget(session);
      },
    };
    items = getSessionMenuItems(pinned, t, {
      scope,
      archivable: !cron && workMode !== 'design',
    }).map((def) => ({
      ...def,
      icon: menuIcon(def.key, pinned),
      onSelect: handlers[def.key] ?? (() => {}),
    }));
    return { items, dialogs };
  }

  const { project, archiveSessionsDisabled } = options;
  const pinned = Boolean(project.pinned);
  const handlers: Record<string, () => void> = {
    pin: () => { void pinProject(project.project_id, !project.pinned); },
    rename: () => {
      setRenameError(null);
      setRenameTarget({
        kind: 'project', id: project.project_id, value: project.name,
        primary: project.directories?.find((folder) => folder.is_primary)?.path ?? project.project_dir,
        directories: project.directories?.filter((folder) => !folder.is_primary).map((folder) => folder.path)
          ?? project.additional_dirs ?? [],
        directoryInfo: project.directories,
        revision: project.edit_revision,
      });
    },
    delete: () => {
      setProjectAction('delete');
      setDeleteProjectError(null);
      setDeleteProjectNotice(null);
      setArchiveDialogSessionCount(null);
      setDeleteProjectTarget(project);
    },
    'archive-sessions': () => {
      setProjectAction('archive');
      setDeleteProjectError(null);
      setDeleteProjectNotice(null);
      const workspace = useWorkspaceStore.getState();
      setArchiveDialogSessionCount(resolveProjectArchiveSessionCount(
        project,
        workspace.projectSessionTotals,
        workspace.pinnedSessions,
      ));
      setDeleteProjectTarget(project);
    },
  };
  items = getProjectMenuItems(pinned, t, {
    isDefault: isDefaultProject(project),
    archiveSessionsDisabled,
    archivable: workMode !== 'design',
  }).map((def) => ({
    ...def,
    icon: menuIcon(def.key, pinned),
    onSelect: handlers[def.key] ?? (() => {}),
  }));

  return { items, dialogs };
}
