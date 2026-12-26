import { webRequest } from '../../services/webClient';
import type { Session } from '../../types';
import type { ProjectInfo, WorkMode } from './projectTypes';

export interface ProjectSessionBatchResult {
  project_id: string;
  succeeded_count: number;
  failed_count: number;
  results: { session_id: string; ok: boolean; code?: string; error?: string; finishing?: boolean; subagent_finishing?: boolean }[];
}

export interface ProjectRemoveResult {
  project_id: string;
  hidden: boolean;
  affected_sessions: number;
  /** 项目下的定时任务总数（含移除前已停用的）；0 表示项目下没有定时任务。 */
  stopped_cron_jobs?: number;
}

export const projectRegistryClient = {
  // Omit name so older servers reject this request without creating a project.
  // The first request may wait for the AgentServer worker to start.
  checkDirectory: (projectDir: string) =>
    webRequest<{ available: boolean }>('project.create', {
      project_dir: projectDir, validate_only: true,
    }, { timeoutMs: 30000 }),
  list: (filter: 'all' | 'pinned' | 'unpinned' = 'all', workMode?: WorkMode) =>
    webRequest<{ projects: ProjectInfo[] }>('project.list', {
      filter,
      ...(workMode ? { work_mode: workMode } : {}),
    }),
  getSessions: (projectId: string, limit?: number, workMode?: WorkMode) =>
    webRequest<{ sessions: Session[]; total: number }>('project.get_sessions', {
      project_id: projectId,
      ...(limit !== undefined ? { limit } : {}),
      ...(workMode ? { work_mode: workMode } : {}),
    }),
  getCronSessions: (projectId: string, cronId?: string, limit?: number, offset?: number) =>
    webRequest<{ sessions: Session[]; total: number }>('project.get_cron_sessions', {
      project_id: projectId,
      ...(cronId ? { cron_id: cronId } : {}),
      ...(limit !== undefined ? { limit } : {}),
      ...(offset !== undefined ? { offset } : {}),
    }),
  create: (name: string, projectDir: string, workMode: WorkMode, additionalDirs?: string[]) =>
    webRequest<{
      project_id: string;
      project_dir: string;
      restored: boolean;
      work_mode: WorkMode;
      git: ProjectInfo['git'];
      project: ProjectInfo;
    }>('project.create', { name, project_dir: projectDir, work_mode: workMode, additional_dirs: additionalDirs }),
  rename: (projectId: string, name: string, additionalDirs?: string[], primary?: string, expectedRevision?: string) =>
    webRequest<Pick<ProjectInfo, 'project_id' | 'name' | 'project_dir' | 'work_mode'>>('project.rename', {
      project_id: projectId, name, additional_dirs: additionalDirs, project_dir: primary,
      expected_revision: expectedRevision,
    }),
  pin: (projectId: string, pinned: boolean) => webRequest<{ pinned: boolean; pin_order: number }>('project.pin', { project_id: projectId, pinned }),
  // 移除要先停用并停止该项目下全部定时任务（在途执行最长等待 10s），
  // 再统计受影响的会话数；默认 15s 在大工作区会假超时，而后端不回滚。
  remove: (projectId: string) => webRequest<ProjectRemoveResult>('project.remove', { project_id: projectId }, { timeoutMs: 60000 }),
  restore: (projectId: string) => webRequest<{ project_id: string; restored: boolean; work_mode: WorkMode; affected_sessions: number }>('project.restore', { project_id: projectId }, { timeoutMs: 30000 }),
  archiveSessions: (projectId: string) => webRequest<ProjectSessionBatchResult>('project.sessions.archive', { project_id: projectId }, { timeoutMs: 120000 }),
  deleteArchivedSessions: (projectId: string) => webRequest<ProjectSessionBatchResult>('project.sessions.delete_archived', { project_id: projectId }, { timeoutMs: 120000 }),
  pinnedSessions: () => webRequest<{ sessions: Session[] }>('project.pinned_sessions'),
  getSessionMetadata: (sessionId: string) => webRequest<Session>('session.get_metadata', { session_id: sessionId }),
  pinSession: (sessionId: string, pinned: boolean) => webRequest<{ pinned: boolean; pin_order: number }>('session.pin', { session_id: sessionId, pinned }),
  renameSession: (sessionId: string, title: string) => webRequest<{ session_id: string; title: string }>('session.rename', { session_id: sessionId, title }),
};
