import { gatewayFetch } from '../../services/gatewayFetch';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { CircleAlert } from 'lucide-react';
import { FileViewer } from '../AgentPanel/FileViewer';
import { containsIgnoredDirectory } from '../../features/fileTreeFilters';
import { isHistoryPreviewFile } from '../../features/historyFilePreview';
import { nativeConnections, webRequest } from '../../services/webClient';
import { rawServiceId } from '../../services/serviceIdentity';
import { getArchiveErrorCode, getArchiveErrorFinishingCause } from '../../features/workspace/archivedTaskClient';
import { useChatStore } from '../../stores/chatStore';
import { getWorkspaceModeRevision, useWorkspaceStore } from '../../stores/workspaceStore';
import { isEnterprise } from '../../edition';
import { toDisplaySessionTitle } from '../../utils/documentMessage';

function SessionErrorIndicator({ sessionId }: { sessionId: string }) {
  const error = useChatStore((state) => state.runtimes[sessionId]?.error);
  if (!error) return null;
  return (
    <span className="shrink-0 text-danger" title={error}>
      <CircleAlert size={14} />
    </span>
  );
}

interface SessionsPanelProps {
  currentSessionId: string;
  isConnected: boolean;
  isProcessing: boolean;
  mode?: string;
  onRestoreSession: (sessionId: string, mode?: string) => void | Promise<void>;
}

interface SessionListResponse {
  sessions?: unknown[];
  total?: number;
  limit?: number;
  offset?: number;
}

interface SessionFileItem {
  name: string;
  path: string;
  isMarkdown: boolean;
  isDirectory: boolean;
  depth: number;
}

interface ListFilesResponse {
  files?: unknown[];
}

/** list-files 在 Windows 上可能返回反斜杠 path，与前端字面量比较前需统一 */
function normalizeWorkspacePath(p: string): string {
  return p.replace(/\\/g, '/').replace(/\/+/g, '/').trim();
}

function pickNextSelectedSessionId(
  prev: string | null,
  sessionRows: SessionItem[],
  currentChatSessionId: string
): string | null {
  const ids = sessionRows.map(s => s.session_id);
  if (prev && ids.includes(prev)) return prev;
  if (currentChatSessionId && ids.includes(currentChatSessionId)) return currentChatSessionId;
  return sessionRows[0]?.session_id ?? null;
}

function formatDateTime(date: Date): string {
  const year = date.getFullYear();
  const month = String(date.getMonth() + 1).padStart(2, '0');
  const day = String(date.getDate()).padStart(2, '0');
  const hours = String(date.getHours()).padStart(2, '0');
  const minutes = String(date.getMinutes()).padStart(2, '0');
  const seconds = String(date.getSeconds()).padStart(2, '0');
  return `${year}-${month}-${day} ${hours}:${minutes}:${seconds}`;
}

function isPlausibleDate(date: Date): boolean {
  const year = date.getFullYear();
  return year >= 2020 && year <= 2100;
}

/** Shorten Discord IDs for list labels*/
function shortenDiscordIDForLabel(id: string): string {
  const s = id.trim();
  if (s.length <= 12) {
    return s;
  }
  return `${s.slice(0, 4)}…${s.slice(-4)}`;
}

function parseSessionDisplayLabel(sessionId: string, t: (key: string, options?: Record<string, unknown>) => string): string {
  if (!sessionId) return t('sessions.unknownSession');

  // 微信 iLink：形如 userhash@im.wechat，以 .wechat 结尾
  if (sessionId.endsWith('.wechat')) {
    const wechatLabel = t('sessions.prefixes.wechat');
    const at = sessionId.lastIndexOf('@');
    const local =
      at >= 0 ? sessionId.slice(0, at) : sessionId.replace(/\.wechat$/i, '').trim();
    const idPart = local.trim() || sessionId;
    return `${wechatLabel}-${shortenDiscordIDForLabel(idPart)}`;
  }

  // 处理以 sess_、cron_、feishu_、wechat_、xiaoyi_、dingtalk_、tui_ 开头的会话ID
  const prefixes = ['sess_', 'web_', 'cron_', 'feishu_', 'wechat_', 'xiaoyi_', 'dingtalk_', 'wecom_', 'tui_'];
  const prefixMap: Record<string, string> = {
    'sess_': t('sessions.prefixes.session'),
    'web_': t('sessions.prefixes.session'),
    'cron_': t('sessions.prefixes.cron'),
    'feishu_': t('sessions.prefixes.feishu'),
    'wechat_': t('sessions.prefixes.wechat'),
    'xiaoyi_': t('sessions.prefixes.xiaoyi'),
    'dingtalk_': t('sessions.prefixes.dingtalk'),
    'wecom_': t('sessions.prefixes.wecom'),
    'tui_': t('sessions.prefixes.tui')
  };

  for (const prefix of prefixes) {
    if (sessionId.startsWith(prefix)) {
      const parts = sessionId.split('_');
      const hexTs = parts[1] ?? '';
      if (/^[0-9a-fA-F]+$/.test(hexTs)) {
        const raw = Number.parseInt(hexTs, 16);
        if (Number.isFinite(raw)) {
          // 先尝试将 hex 解析为毫秒
          let date = new Date(raw);
          if (!Number.isNaN(date.getTime()) && isPlausibleDate(date)) {
            return `${prefixMap[prefix]}-${formatDateTime(date)}`;
          }
          // 若毫秒解析失败（如 TUI 会话使用秒级时间戳），尝试将 hex 解析为秒后转毫秒
          date = new Date(raw * 1000);
          if (!Number.isNaN(date.getTime()) && isPlausibleDate(date)) {
            return `${prefixMap[prefix]}-${formatDateTime(date)}`;
          }
        }
      }
      return `${prefixMap[prefix]}-${t('sessions.unknownTime')}`;
    }
  }

  if (sessionId.startsWith('heartbeat_')) {
    // heartbeat_{hex_ms}_{suffix}
    const parts = sessionId.split('_');
    const hexTs = parts[1] ?? '';
    if (/^[0-9a-fA-F]+$/.test(hexTs)) {
      const ms = Number.parseInt(hexTs, 16);
      if (Number.isFinite(ms)) {
        const date = new Date(ms);
        if (!Number.isNaN(date.getTime()) && isPlausibleDate(date)) {
          return `${t('sessions.prefixes.heartbeat')}-${formatDateTime(date)}`;
        }
      }
    }
    return `${t('sessions.prefixes.heartbeat')}-${t('sessions.unknownTime')}`;
  }

  // discord_{channel_id}_{user_id} from Discord Channel (not hex timestamps)
  if (sessionId.startsWith('discord_')) {
    const parts = sessionId.split('_');
    const discordLabel = t('sessions.prefixes.discord');
    if (parts.length >= 3) {
      const ch = shortenDiscordIDForLabel(parts[1]);
      const user = shortenDiscordIDForLabel(parts[2]);
      return `${discordLabel}-${ch}/${user}`;
    }
  }

  // slack_{team_id}_{channel_id}_{thread_ts_or_user_id}
  if (sessionId.startsWith('slack_')) {
    const parts = sessionId.split('_');
    const slackLabel = t('sessions.prefixes.slack');
    if (parts.length >= 4) {
      const channel = shortenDiscordIDForLabel(parts[2]);
      const scope = shortenDiscordIDForLabel(parts[3]);
      return `${slackLabel}-${channel}/${scope}`;
    }
  }

  // 解析会话ID中可能包含的时间戳格式，如 YYYYMMDD_HHMMSS_xxxx
  const timestampRegex = /(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})/;
  const match = sessionId.match(timestampRegex);
  if (match) {
    const [, year, month, day, hours, minutes, seconds] = match;
    const date = new Date(`${year}-${month}-${day} ${hours}:${minutes}:${seconds}`);
    if (!Number.isNaN(date.getTime()) && isPlausibleDate(date)) {
      const prefix = sessionId.includes('_') ? sessionId.split('_')[0] : t('sessions.prefixes.unknown');
      return `${prefix}-${formatDateTime(date)}`;
    }
  }

  const prefix = sessionId.includes('_') ? sessionId.split('_')[0] : t('sessions.prefixes.unknown');
  return `${prefix}-${t('sessions.unknownTime')}`;
}

interface SessionItem {
  session_id: string;
  title?: string;
  channel_id?: string;
  user_id?: string;
  team_name?: string;
  last_message_at?: number;
  created_at?: number;
  message_count?: number;
  mode?: string;
}

function toSessionItems(raw: unknown[]): SessionItem[] {
  return raw
    .map((item) => {
      // 兼容新格式(对象 {session_id: "..."})和旧格式(纯字符串)
      if (typeof item === 'string') {
        return { session_id: item.trim() } as SessionItem;
      }
      if (item && typeof item === 'object' && 'session_id' in item) {
        const rec = item as Record<string, unknown>;
        const sid = rec.session_id;
        if (typeof sid !== 'string' || sid.trim().length === 0) {
          return null;
        }
        return {
          session_id: sid.trim(),
          title: typeof rec.title === 'string' ? rec.title : undefined,
          channel_id: typeof rec.channel_id === 'string' ? rec.channel_id : undefined,
          user_id: typeof rec.user_id === 'string' ? rec.user_id : undefined,
          team_name: typeof rec.team_name === 'string' ? rec.team_name : undefined,
          last_message_at: typeof rec.last_message_at === 'number' ? rec.last_message_at : undefined,
          created_at: typeof rec.created_at === 'number' ? rec.created_at : undefined,
          message_count: typeof rec.message_count === 'number' ? rec.message_count : undefined,
          mode: typeof rec.mode === 'string' ? rec.mode : undefined,
        } as SessionItem;
      }
      return null;
    })
    .filter((item): item is SessionItem => item !== null);
}

function toSessionFiles(raw: unknown[]): SessionFileItem[] {
  const rows: SessionFileItem[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const rec = item as Record<string, unknown>;
    const name = rec.name;
    const path = rec.path;
    const isMarkdown = rec.isMarkdown;
    const isDirectory = rec.isDirectory;
    if (
      typeof name !== 'string' ||
      typeof path !== 'string' ||
      typeof isMarkdown !== 'boolean' ||
      typeof isDirectory !== 'boolean'
    ) {
      continue;
    }
    rows.push({ name, path, isMarkdown, isDirectory, depth: 0 });
  }
  return rows;
}

function isPreviewableSessionFile(fileName: string): boolean {
  const lowerName = fileName.toLowerCase();
  return lowerName.endsWith('.md') || lowerName.endsWith('.mdx') || lowerName.endsWith('.json') || isHistoryPreviewFile(fileName);
}

export function SessionsPanel({
  currentSessionId,
  isConnected,
  isProcessing,
  mode,
  onRestoreSession,
}: SessionsPanelProps) {
  const { t } = useTranslation();
  const workMode = useWorkspaceStore((state) => state.workMode);
  const [sessions, setSessions] = useState<SessionItem[]>([]);
  const [loadingSessions, setLoadingSessions] = useState(true);
  const [sessionsError, setSessionsError] = useState<string | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(null);
  const [deletingSessionId, setDeletingSessionId] = useState<string | null>(null);
  const [files, setFiles] = useState<SessionFileItem[]>([]);
  const [loadingFiles, setLoadingFiles] = useState(false);
  const [filesError, setFilesError] = useState<string | null>(null);
  const [selectedFile, setSelectedFile] = useState<SessionFileItem | null>(null);
  const [filePreviewReloadNonce, setFilePreviewReloadNonce] = useState(0);

  const selectedFileRef = useRef<SessionFileItem | null>(null);
  selectedFileRef.current = selectedFile;
  const selectedSessionIdRef = useRef<string | null>(selectedSessionId);
  selectedSessionIdRef.current = selectedSessionId;
  const currentSessionIdRef = useRef(currentSessionId);
  currentSessionIdRef.current = currentSessionId;
  const sessionListRequestIdRef = useRef(0);
  const filesRequestIdRef = useRef(0);

  useEffect(() => () => {
    sessionListRequestIdRef.current += 1;
    filesRequestIdRef.current += 1;
  }, []);

  const loadSessionFilesForSession = useCallback(
    async (
      sessionId: string | null,
      options?: { preserveSelectionPath?: string | null }
    ) => {
      const requestId = ++filesRequestIdRef.current;
      const modeRevision = getWorkspaceModeRevision();
      const isCurrent = () => requestId === filesRequestIdRef.current
        && modeRevision === getWorkspaceModeRevision();
      const preservePath = options?.preserveSelectionPath;
      const preserve =
        typeof preservePath === 'string' && preservePath.length > 0;

      if (!sessionId) {
        setLoadingFiles(false);
        setFiles([]);
        setFilesError(null);
        setSelectedFile(null);
        return;
      }
      setLoadingFiles(true);
      setFilesError(null);
      if (!preserve) {
        setSelectedFile(null);
      }
      try {
        // The session's service serves its own files; a session of the host itself reads the host's files.
        const fileRequest = (path: string, init?: RequestInit) => nativeConnections.fileRequest(sessionId, path, init);
        const sessionDir = rawServiceId(sessionId);
        const fetchDirEntries = async (dir: string, depth: number): Promise<SessionFileItem[]> => {
          if (!isCurrent()) return [];
          const encodedDir = encodeURIComponent(dir);
          const resp = await fileRequest(`/file-api/list-files?dir=${encodedDir}`, { cache: 'no-store' });
          if (!resp.ok) {
            const text = await resp.text();
            throw new Error(`HTTP ${resp.status}: ${text.substring(0, 120)}`);
          }
          const payload = (await resp.json()) as ListFilesResponse;
          if (!isCurrent()) return [];
          const rows = Array.isArray(payload?.files) ? toSessionFiles(payload.files) : [];
          const withDepth = rows.map((item) => ({ ...item, depth }));
          const result: SessionFileItem[] = [];
          for (const item of withDepth) {
            if (containsIgnoredDirectory(item.path)) {
              continue;
            }
            result.push(item);
            if (!item.isDirectory) continue;
            const children = await fetchDirEntries(item.path, depth + 1);
            result.push(...children);
          }
          return result;
        };

        const rootDir = `agent/sessions/${sessionDir}`;
        const rows = await fetchDirEntries(rootDir, 0);
        if (!isCurrent()) return;

        // Check for todo.json in DeepAgent workspace todo directory
        const todoPath = `agent/workspace/todo/${sessionDir}/todo.json`;
        try {
          const todoResp = await fileRequest(`/file-api/file-content?path=${encodeURIComponent(todoPath)}`, { cache: 'no-store' });
          if (todoResp.ok) {
            rows.push({
              name: 'todo.json',
              path: todoPath,
              isMarkdown: false,
              isDirectory: false,
              depth: 0,
            });
          }
        } catch {
          // todo.json not found or error, ignore
        }

        if (!isCurrent()) return;
        setFiles(rows);
        if (preserve && preservePath) {
          const np = normalizeWorkspacePath(preservePath);
          const match = rows.find(
            (f) => !f.isDirectory && normalizeWorkspacePath(f.path) === np
          );
          if (match) {
            setSelectedFile(match);
            setFilePreviewReloadNonce((n) => n + 1);
          } else {
            const prev = selectedFileRef.current;
            if (prev && normalizeWorkspacePath(prev.path) === np) {
              setFilePreviewReloadNonce((n) => n + 1);
            } else {
              setSelectedFile(null);
            }
          }
        } else {
          // 自动选择第一个可预览的文件
          const firstPreviewableFile = rows.find(
            (f) => !f.isDirectory && isPreviewableSessionFile(f.name)
          );
          if (firstPreviewableFile) {
            setSelectedFile(firstPreviewableFile);
          }
        }
      } catch (error) {
        if (!isCurrent()) return;
        console.error('Failed to load session files:', error);
        setFiles([]);
        setFilesError(error instanceof Error && error.message === 'NATIVE_SERVICE_HTTP_UNDECLARED'
          ? t('webuiExtensions.serviceFilesUnavailable') : t('sessions.errors.loadFiles'));
        setSelectedFile(null);
      } finally {
        if (isCurrent()) setLoadingFiles(false);
      }
    },
    [t]
  );

  const loadSessions = useCallback(async () => {
    const requestId = ++sessionListRequestIdRef.current;
    const modeRevision = getWorkspaceModeRevision();
    const requestedWorkMode = useWorkspaceStore.getState().workMode;
    const isCurrent = () => requestId === sessionListRequestIdRef.current
      && modeRevision === getWorkspaceModeRevision()
      && requestedWorkMode === useWorkspaceStore.getState().workMode;
    filesRequestIdRef.current += 1;
    setLoadingSessions(true);
    try {
      const payload = await webRequest<SessionListResponse>('session.list', {
        limit: 20,
        work_mode: requestedWorkMode,
      });
      if (!isCurrent()) return;
      const rows = Array.isArray(payload?.sessions) ? toSessionItems(payload.sessions) : [];
      setSessions(rows);
      setSessionsError(null);
      // 必须在 setState 之外同步算出 nextSelected：await 之后的函数式 setState 在 React 18+ 可能延后执行，
      // 若依赖 updater 内对 nextSelected 的赋值，此处仍为 null，会误调 loadSessionFilesForSession(null) 并清空文件列表。
      const nextSelected = pickNextSelectedSessionId(
        selectedSessionIdRef.current,
        rows,
        currentSessionIdRef.current
      );
      setSelectedSessionId(nextSelected);
      const openPath = selectedFileRef.current?.path ?? null;
      const nOpen = openPath ? normalizeWorkspacePath(openPath) : '';
      const sessionPrefix = nextSelected
        ? normalizeWorkspacePath(`agent/sessions/${nextSelected}/`)
        : '';
      const underNext = Boolean(nOpen && sessionPrefix && nOpen.startsWith(sessionPrefix));
      await loadSessionFilesForSession(
        nextSelected,
        underNext ? { preserveSelectionPath: openPath } : undefined
      );
    } catch (error) {
      if (!isCurrent()) return;
      console.error('Failed to load sessions:', error);
      setSessions([]);
      setSessionsError(t('sessions.errors.loadSessions'));
      setSelectedSessionId(null);
      void loadSessionFilesForSession(null);
    } finally {
      if (isCurrent()) setLoadingSessions(false);
    }
  }, [t, loadSessionFilesForSession]);

  useEffect(() => {
    void loadSessions();
    // Refresh on mount, language and work-mode changes, without polling on selection.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [t, workMode]);

  // 登录态或账号切换后，列表里可能还留着上一个账号的会话，重新拉一次。
  useEffect(() => {
    const handler = () => {
      void loadSessions();
    };
    window.addEventListener('jiuwen:sessions-refresh', handler);
    return () => window.removeEventListener('jiuwen:sessions-refresh', handler);
  }, [loadSessions]);

  // 聊天处理完成后刷新会话列表，拾取自动生成的标题
  const prevProcessingRef = useRef(false);
  useEffect(() => {
    if (prevProcessingRef.current && !isProcessing) {
      void loadSessions();
    }
    prevProcessingRef.current = isProcessing;
  }, [isProcessing, loadSessions]);

  const handleDeleteSession = async (session: SessionItem) => {
    const sessionId = session.session_id;
    const displayLabel = parseSessionDisplayLabel(sessionId, t);
    const isTeamSession = session.mode === 'team' && Boolean(session.team_name);
    const confirmed = window.confirm(
      isTeamSession
        ? t('sessions.deleteTeamSessionConfirm', {
            session: displayLabel,
            team: session.team_name
          })
        : t('sessions.deleteConfirm', { session: displayLabel })
    );
    if (!confirmed) return;

    setDeletingSessionId(sessionId);
    try {
      await webRequest('session.delete', { session_id: sessionId });
      await loadSessions();
      if (selectedSessionId === sessionId) {
        setSelectedFile(null);
      }
    } catch (error) {
      console.error('Failed to delete session:', error);
      setSessionsError(getArchiveErrorCode(error) === 'SESSION_BUSY'
        ? t(getArchiveErrorFinishingCause(error) === 'subagent'
          ? 'multiSession.project.errors.deleteSessionSubagentFinishing'
          : getArchiveErrorFinishingCause(error) === 'team'
            ? 'multiSession.project.errors.deleteSessionFinishing'
            : 'multiSession.project.errors.deleteSessionBusy')
        : t('sessions.errors.deleteSession', { sessionId }));
    } finally {
      setDeletingSessionId(null);
    }
  };

  const selectedSessionLabel = useMemo(
    () => (selectedSessionId ? parseSessionDisplayLabel(selectedSessionId, t) : t('sessions.noneSelected')),
    [selectedSessionId, t]
  );
  const isWebSession = Boolean(
    selectedSessionId?.startsWith('sess_') || selectedSessionId?.startsWith('web_')
  );
  const restoreWhileProcessing = isEnterprise() && mode === 'team';
  const canRestoreSelectedSession = isWebSession && isConnected && (restoreWhileProcessing || !isProcessing);
  const restoreButtonTitle = !isConnected
    ? t('sessions.restoreDisabledNotConnected')
    : isProcessing && !restoreWhileProcessing
      ? t('sessions.restoreDisabledProcessing')
      : !isWebSession
        ? t('sessions.restoreDisabledUnsupported')
        : t('sessions.restore');

  return (
    <div className="flex-1 min-h-0" data-testid="sessions-panel-root">
      <div className="card w-full h-full flex flex-col" data-testid="sessions-panel-card">
        <div className="flex items-center justify-between gap-4 mb-4" data-testid="sessions-panel-header">
          <div>
            <h2 className="text-lg font-semibold" data-testid="sessions-panel-title">{t('sessions.title')}</h2>
            <p className="text-sm text-text-muted mt-1" data-testid="sessions-panel-subtitle">{t('sessions.subtitle')}</p>
          </div>
          <button
            type="button"
            onClick={() => void loadSessions()}
            disabled={loadingSessions}
            className="btn !px-3 !py-1.5 disabled:opacity-50 disabled:cursor-not-allowed"
            data-testid="sessions-panel-refresh-button"
          >
            {loadingSessions ? t('common.refreshing') : t('common.refresh')}
          </button>
        </div>

        {sessionsError ? (
          <div className="mb-4 rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-sm text-danger" data-testid="sessions-panel-error">
            {sessionsError}
          </div>
        ) : null}

        <div className="flex-1 min-h-0 grid grid-cols-[minmax(0,1fr)_minmax(0,4fr)] gap-4">
          <div className="rounded-xl border border-border bg-card/70 backdrop-blur-sm overflow-hidden shadow-sm flex flex-col min-h-0" data-testid="sessions-panel-history-column">
            <div className="px-4 py-3 bg-secondary/30 border-b border-border" data-testid="sessions-panel-history-header">
              <div className="flex items-stretch justify-between gap-4">
                <div>
                  <h3 className="text-sm font-medium text-text" data-testid="sessions-panel-history-title">{t('sessions.history')}</h3>
                  <p className="text-xs text-text-muted mt-1 mono" data-testid="sessions-panel-history-count">
                    {t('sessions.count', { count: sessions.length })}
                  </p>
                </div>
                <button
                  type="button"
                  title={restoreButtonTitle}
                  disabled={!canRestoreSelectedSession}
                  onClick={() => {
                    if (!selectedSessionId || !canRestoreSelectedSession) return;
                    const selectedSession = sessions.find(s => s.session_id === selectedSessionId);
                    void onRestoreSession(selectedSessionId, selectedSession?.mode);
                  }}
                  className="btn !px-3 !py-1.5 shrink-0 disabled:opacity-50 disabled:cursor-not-allowed"
                  data-testid="sessions-panel-restore-button"
                >
                  {t('sessions.restore')}
                </button>
              </div>
            </div>
            <div className="flex-1 overflow-auto p-2 space-y-1" data-testid="sessions-panel-history-list">
              {!loadingSessions && sessions.length === 0 ? (
                <div className="h-full flex items-center justify-center text-sm text-text-muted" data-testid="sessions-panel-history-empty">{t('sessions.empty')}</div>
              ) : (
                sessions.map((session) => (
                  <div key={session.session_id} className="group grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2" data-testid="sessions-panel-session-row" data-variant={session.session_id}>
                    <button
                      type="button"
                      className={`w-full min-w-0 text-left px-3 py-2 rounded-lg border text-sm  ${
                        selectedSessionId === session.session_id
                          ? 'border-[var(--color-border-accent)] bg-accent-subtle text-text'
                          : 'border-transparent hover:bg-secondary/40 text-text-muted hover:text-text'
                      }`}
                      onClick={() => {
                        if (selectedSessionId === session.session_id) return;
                        setSelectedSessionId(session.session_id);
                        void loadSessionFilesForSession(session.session_id);
                      }}
                      title={toDisplaySessionTitle(session.title || '') || parseSessionDisplayLabel(session.session_id, t)}
                      data-testid="sessions-panel-session-item"
                    >
                      <span className="flex items-center gap-2">
                        <span className="truncate block flex-1" data-testid="sessions-panel-session-item-title">{toDisplaySessionTitle(session.title || '') || parseSessionDisplayLabel(session.session_id, t)}</span>
                        <SessionErrorIndicator sessionId={session.session_id} />
                      </span>
                      {session.mode === 'team' && session.team_name ? (
                        <span className="mt-1 block truncate text-[11px] text-text-muted" data-testid="sessions-panel-session-item-team-label">
                          {t('sessions.teamLabel', { team: session.team_name })}
                        </span>
                      ) : null}
                    </button>
                    <button
                      type="button"
                      title={t('sessions.delete')}
                      className="shrink-0 p-1.5 rounded-md text-text-muted hover:text-danger hover:bg-danger-subtle  disabled:opacity-50"
                      disabled={deletingSessionId === session.session_id}
                      onClick={() => void handleDeleteSession(session)}
                      data-testid="sessions-panel-session-item-delete"
                    >
                      <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24" strokeWidth={1.5}>
                        <path strokeLinecap="round" strokeLinejoin="round" d="M14.74 9l-.346 9m-4.788 0L9.26 9m9.968-3.21c.342.052.682.107 1.022.166m-1.022-.165L18.16 19.673a2.25 2.25 0 01-2.244 2.077H8.084a2.25 2.25 0 01-2.244-2.077L4.772 5.79m14.456 0a48.108 48.108 0 00-3.478-.397m-12 .562c.34-.059.68-.114 1.022-.165m0 0a48.11 48.11 0 013.478-.397m7.5 0v-.916c0-1.18-.91-2.164-2.09-2.201a51.964 51.964 0 00-3.32 0c-1.18.037-2.09 1.022-2.09 2.201v.916m7.5 0a48.667 48.667 0 00-7.5 0" />
                      </svg>
                    </button>
                  </div>
                ))
              )}
            </div>
          </div>

          <div className="rounded-xl border border-border bg-card/70 backdrop-blur-sm overflow-hidden shadow-sm grid grid-cols-[minmax(0,1fr)_minmax(0,3fr)] min-h-0" data-testid="sessions-panel-files-column">
            <div className="border-r border-border flex flex-col min-h-0">
              <div className="px-4 py-3 bg-secondary/30 border-b border-border" data-testid="sessions-panel-files-header">
                <div>
                  <h3 className="text-sm font-medium text-text" data-testid="sessions-panel-files-title">{t('sessions.files')}</h3>
                  <p className="text-xs text-text-muted mt-1 truncate" title={selectedSessionLabel} data-testid="sessions-panel-files-selected-label">
                    {selectedSessionLabel}
                  </p>
                </div>
              </div>
              <div className="flex-1 overflow-auto p-2" data-testid="sessions-panel-files-list">
                {!selectedSessionId ? (
                  <div className="h-full flex items-center justify-center text-sm text-text-muted" data-testid="sessions-panel-files-empty" data-variant="unselected">{t('sessions.selectFirst')}</div>
                ) : loadingFiles ? (
                  <div className="h-full flex items-center justify-center text-sm text-text-muted" data-testid="sessions-panel-files-empty" data-variant="loading">{t('sessions.loadingFiles')}</div>
                ) : filesError ? (
                  <div className="rounded-md border border-danger/30 bg-danger/10 px-3 py-2 text-xs text-danger" data-testid="sessions-panel-files-error">{filesError}</div>
                ) : files.length === 0 ? (
                  <div className="h-full flex items-center justify-center text-sm text-text-muted" data-testid="sessions-panel-files-empty" data-variant="empty">{t('sessions.emptyFiles')}</div>
                ) : (
                  <div className="space-y-1">
                    {files.map((file) => {
                      const canPreview = !file.isDirectory && isPreviewableSessionFile(file.name);
                      return (
                        <button
                          key={file.path}
                          type="button"
                          className={`w-full text-left px-3 py-2 rounded-lg border text-sm  ${
                            canPreview &&
                              normalizeWorkspacePath(selectedFile?.path ?? '') ===
                                normalizeWorkspacePath(file.path)
                              ? 'border-[var(--color-border-accent)] bg-accent-subtle text-text'
                              : 'border-transparent text-text-muted'
                          } ${canPreview ? 'hover:bg-secondary/40 hover:text-text' : 'cursor-default'}`}
                          onClick={() => {
                            if (!canPreview) return;
                            setSelectedFile(file);
                          }}
                          data-testid="sessions-panel-file-item"
                          data-variant={file.path}
                        >
                          <span className="flex items-center justify-between gap-2">
                            <span
                              className="truncate block"
                              style={{ paddingLeft: `${file.depth * 16}px` }}
                              data-testid="sessions-panel-file-item-name"
                            >
                              {file.name}
                            </span>
                            {file.isDirectory ? (
                              <span className="text-[10px] px-1.5 py-0.5 rounded border border-border bg-secondary/50 text-text-muted" data-testid="sessions-panel-file-item-directory-badge">
                                {t('sessions.folder')}
                              </span>
                            ) : !canPreview ? (
                              <span className="text-[10px] px-1.5 py-0.5 rounded border border-border bg-secondary/50 text-text-muted" data-testid="sessions-panel-file-item-not-previewable-badge">
                                {t('sessions.notPreviewable')}
                              </span>
                            ) : null}
                          </span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            </div>
            <div className="flex-1 min-h-0" data-testid="sessions-panel-file-preview">
              {selectedFile ? (
                <FileViewer
                  filePath={selectedFile.path}
                  fileName={selectedFile.name}
                  reloadNonce={filePreviewReloadNonce}
                  request={selectedSessionId
                    ? (path, init) => nativeConnections.fileRequest(selectedSessionId, path, init)
                    : gatewayFetch}
                />
              ) : (
                <div className="h-full flex items-center justify-center text-text-muted" data-testid="sessions-panel-file-preview-empty">
                  {t('sessions.selectFile')}
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
