import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { Download, FileText, LoaderCircle, RefreshCw } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { webRequest } from '../../services/webClient';
import { FilePreview, type PreviewArtifact } from '../ArtifactsPanel/FilePreview';
import { artifactDownloadUrl } from '../ArtifactsPanel/filePreviewModel';
import { PaginationBar, DEFAULT_PAGE_SIZE } from './Pagination';
import SimpleSelect from './SimpleSelect';

export interface CronRunArtifact {
  name: string;
  path?: string | null;
  download_token?: string | null;
  download_url?: string | null;
  size?: number | null;
  mime_type?: string | null;
  timestamp?: string | null;
}

export interface CronRunRecord {
  run_id: string;
  job_id: string;
  job_name: string;
  exec_session_id?: string | null;
  workspace_dir?: string | null;
  status: string;
  fire_at?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  duration_ms?: number | null;
  result_summary?: string | null;
  artifacts?: CronRunArtifact[];
  artifact_count?: number | null;
  error_text?: string | null;
}

type RunStatusKey = 'completed' | 'aborted' | 'timeout' | 'failed' | 'awaiting_approval' | 'running' | 'skipped';

const RUN_STATUS_ORDER: RunStatusKey[] = ['completed', 'aborted', 'timeout', 'failed', 'awaiting_approval', 'running', 'skipped'];

/** 终态运行：跳转按历史会话打开（历史恢复）。 */
const TERMINAL_RUN_STATUSES = new Set<string>(['completed', 'aborted', 'timeout', 'failed', 'skipped']);

function runStatusKey(status: string): RunStatusKey {
  const raw = String(status || '').trim().toLowerCase();
  return (RUN_STATUS_ORDER as string[]).includes(raw) ? (raw as RunStatusKey) : 'failed';
}

function artifactDownloadHref(artifact: CronRunArtifact): string | null {
  const token = String(artifact.download_token || '').trim();
  if (token) {
    return `/file-api/download?token=${encodeURIComponent(token)}`;
  }
  return artifactDownloadUrl({
    downloadUrl: String(artifact.download_url || '').trim() || undefined,
    path: String(artifact.path || '').trim() || undefined,
  });
}

function artifactPreviewResource(artifact: CronRunArtifact, runId: string, index: number): PreviewArtifact {
  const token = String(artifact.download_token || '').trim();
  return {
    id: `run-${runId}-${index}-${artifact.name}`,
    name: artifact.name,
    mimeType: String(artifact.mime_type || '').trim() || undefined,
    downloadUrl: token ? `/file-api/download?token=${encodeURIComponent(token)}` : String(artifact.download_url || '').trim() || undefined,
    path: String(artifact.path || '').trim() || undefined,
    size: typeof artifact.size === 'number' ? artifact.size : undefined,
  };
}

function formatDuration(ms?: number | null): string {
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms < 0) return '-';
  const totalSeconds = Math.round(ms / 1000);
  if (totalSeconds < 60) return `${totalSeconds}s`;
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  if (minutes < 60) return seconds ? `${minutes}m${seconds}s` : `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  return `${hours}h${minutes % 60}m`;
}

function formatSize(size?: number | null): string {
  if (typeof size !== 'number' || !Number.isFinite(size) || size <= 0) return '';
  if (size < 1024) return `${size}B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)}KB`;
  return `${(size / 1024 / 1024).toFixed(1)}MB`;
}

function formatRunTime(iso?: string | null): string {
  const raw = String(iso || '').trim();
  if (!raw) return '-';
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return raw;
  return parsed.toLocaleString();
}

function statusLabelKey(key: RunStatusKey): string {
  return `cron.runHistory.status.${key}`;
}

// 表头单元格：与任务列表表格的 Th 完全同构（首列 px-4，其余列带左分隔线），
// 保证两个 tab 的表格视觉一致。
function Th({ children, first }: { children: ReactNode; first?: boolean }) {
  return (
    <th className="py-3 font-medium">
      <span className={`inline-block ${first ? 'px-4' : 'border-l border-border pl-4 pr-4'}`}>{children}</span>
    </th>
  );
}

interface RunHistoryListProps {
  /** 可选任务列表（当前用户的 web 任务）。 */
  jobs: { id: string; name: string }[];
  /** 从任务列表行菜单进入时预选的任务 id。 */
  focusJobId?: string | null;
  /** 跳转"触发的会话"（传 session_id 字符串，复用 CronPanel 的会话导航）。 */
  onSelectSession: (
    session: string,
    options?: {
      historyView?: boolean;
      job_id?: string;
      job_name?: string;
      /** 待审批运行：走既有审批卡回放路径（reusePendingApproval）。 */
      reusePendingApproval?: boolean;
    },
  ) => void;
}

export default function RunHistoryList({ jobs, focusJobId, onSelectSession }: RunHistoryListProps) {
  const { t } = useTranslation();
  const [selectedJobId, setSelectedJobId] = useState<string>(focusJobId || jobs[0]?.id || '');
  const [runs, setRuns] = useState<CronRunRecord[]>([]);
  const [total, setTotal] = useState(0);
  // 总量计数超上限（后端 truncated=true）时的提示开关。
  const [truncated, setTruncated] = useState(false);
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [expandedRunId, setExpandedRunId] = useState<string | null>(null);
  const [previewArtifact, setPreviewArtifact] = useState<PreviewArtifact | null>(null);
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE);

  useEffect(() => {
    if (focusJobId) {
      setSelectedJobId(focusJobId);
      setPage(1);
    }
  }, [focusJobId]);

  useEffect(() => {
    if (!selectedJobId && jobs.length > 0) {
      setSelectedJobId(jobs[0].id);
    }
  }, [jobs, selectedJobId]);

  // pageSize 作参数传入而非闭包捕获：每页条数切换后请求要立刻带上新值。
  // requestSeq 守卫：任务/页码快速切换时丢弃过期响应，防止旧数据覆盖当前任务。
  const requestSeq = useRef(0);
  const loadRuns = useCallback(
    async (jobId: string, targetPage: number, targetPageSize: number) => {
      if (!jobId) {
        setRuns([]);
        setTotal(0);
        return;
      }
      const seq = ++requestSeq.current;
      setLoading(true);
      setError(null);
      try {
        const payload = await webRequest<{ runs?: CronRunRecord[]; total?: number; truncated?: boolean }>('cron.job.runs', {
          id: jobId,
          page: targetPage,
          page_size: targetPageSize,
        });
        if (seq !== requestSeq.current) return;
        setRuns(Array.isArray(payload?.runs) ? payload.runs : []);
        setTotal(typeof payload?.total === 'number' ? payload.total : 0);
        setTruncated(payload?.truncated === true);
      } catch (err) {
        if (seq !== requestSeq.current) return;
        setRuns([]);
        setTotal(0);
        setTruncated(false);
        setError(err instanceof Error ? err.message : String(err));
      } finally {
        if (seq === requestSeq.current) {
          setLoading(false);
        }
      }
    },
    [],
  );

  useEffect(() => {
    void loadRuns(selectedJobId, page, pageSize);
  }, [loadRuns, selectedJobId, page, pageSize]);

  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const jobOptions = useMemo(
    () => jobs.map((job) => ({ value: job.id, label: job.name })),
    [jobs],
  );

  if (jobs.length === 0) {
    return (
      <div className="flex flex-col items-center gap-2 rounded-lg border border-border py-16 text-text-muted">
        <p className="text-sm">{t('cron.runHistory.emptyJobs')}</p>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-3">
      {/* 任务选择 + 刷新 */}
      <div className="flex items-center gap-2">
        <SimpleSelect
          value={selectedJobId}
          onChange={(v) => {
            setSelectedJobId(v);
            setPage(1);
            setExpandedRunId(null);
          }}
          options={jobOptions}
          className="max-w-[360px] flex-1"
        />
        <button
          onClick={() => void loadRuns(selectedJobId, page, pageSize)}
          className="flex items-center gap-1.5 rounded-md border border-border bg-card px-3 py-1.5 text-sm text-text hover:border-accent"
          data-testid="cron-runs-refresh"
        >
          {loading ? <LoaderCircle size={14} className="animate-spin" /> : <RefreshCw size={14} />}
          {t('cron.runHistory.refresh')}
        </button>
      </div>

      {/* 运行列表：表头/单元格/行样式与任务列表表格同构（Th + bg-bg-muted + px-4 py-3） */}
      <div className="overflow-visible rounded-lg border border-border">
        <table className="w-full border-collapse text-sm">
          <thead>
            <tr className="border-b border-border bg-bg-muted text-left text-text">
              <Th first>{t('cron.runHistory.statusColumn')}</Th>
              <Th>{t('cron.runHistory.fireAt')}</Th>
              <Th>{t('cron.runHistory.duration')}</Th>
              <Th>{t('cron.runHistory.summary')}</Th>
              <Th>{t('cron.runHistory.artifacts')}</Th>
              <Th>{t('cron.runHistory.actions')}</Th>
            </tr>
          </thead>
          <tbody>
            {loading && (
              <tr>
                <td colSpan={6} className="py-8 text-center text-sm text-text-muted">
                  <span className="inline-flex items-center gap-2">
                    <LoaderCircle size={14} className="animate-spin" />
                    {t('common.loading')}
                  </span>
                </td>
              </tr>
            )}
            {!loading && error && (
              <tr>
                <td colSpan={6} className="py-8 text-center text-sm text-warn">
                  {t('cron.runHistory.loadFailed')}: {error}
                </td>
              </tr>
            )}
            {!loading && !error && runs.length === 0 && (
              <tr>
                <td colSpan={6} className="py-8 text-center text-sm text-text-muted">
                  {t('cron.runHistory.empty')}
                </td>
              </tr>
            )}
            {!loading &&
              !error &&
              runs.map((run) => {
                const statusKey = runStatusKey(run.status);
                const expanded = expandedRunId === run.run_id;
                const artifacts = Array.isArray(run.artifacts) ? run.artifacts : [];
                const artifactCount = typeof run.artifact_count === 'number' ? run.artifact_count : artifacts.length;
                const summary = String(run.result_summary || run.error_text || '').trim();
                return (
                  <Fragment key={run.run_id}>
                    <tr
                      className="cursor-pointer border-b border-border transition-colors hover:bg-bg-hover"
                      onClick={() => setExpandedRunId(expanded ? null : run.run_id)}
                      data-testid={`cron-run-row-${run.run_id}`}
                    >
                      <td className="px-4 py-3">
                        <span
                          className={
                            statusKey === 'completed'
                              ? 'text-accent'
                              : statusKey === 'failed' || statusKey === 'awaiting_approval'
                                ? 'text-warn'
                                : 'text-text-muted'
                          }
                        >
                          ● {t(statusLabelKey(statusKey))}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-text" title={formatRunTime(run.finished_at || run.started_at)}>
                        {formatRunTime(run.fire_at)}
                      </td>
                      <td className="px-4 py-3 text-text">{formatDuration(run.duration_ms)}</td>
                      <td className="px-4 py-3 text-text">
                        <span className="block max-w-[360px] truncate" title={summary}>
                          {summary || '-'}
                        </span>
                      </td>
                      <td className="px-4 py-3">
                        {artifactCount > 0 ? (
                          <span className="inline-flex items-center gap-1 text-text">
                            <FileText size={13} className="text-cron-action-link" /> {artifactCount}
                          </span>
                        ) : (
                          <span className="text-text-muted">0</span>
                        )}
                      </td>
                      <td className="px-4 py-3">
                        {run.exec_session_id && (
                          <button
                            onClick={(e) => {
                              e.stopPropagation();
                              // 跳历史会话按运行状态分三路：终态（completed/
                              // aborted/timeout/failed/skipped）走通知跳转通道
                              // 做历史恢复——否则会走进立即执行的 keep-live
                              // 逻辑，页面停在「执行中」；running 走直播；
                              // 待审批走既有 reusePendingApproval 路径回放
                              // 审批卡，用户能看到并处理待审批卡片。
                              if (run.status === 'awaiting_approval') {
                                onSelectSession(run.exec_session_id || '', {
                                  reusePendingApproval: true,
                                });
                                return;
                              }
                              onSelectSession(run.exec_session_id || '', {
                                historyView: TERMINAL_RUN_STATUSES.has(run.status),
                                job_id: run.job_id || '',
                                job_name: jobs.find((job) => job.id === run.job_id)?.name,
                              });
                            }}
                            className="text-sm text-cron-action-link hover:opacity-80"
                            title={run.exec_session_id}
                          >
                            {t('cron.runHistory.view')}
                          </button>
                        )}
                      </td>
                    </tr>
                    {expanded && (
                      <tr className="border-b border-border bg-bg-muted">
                        <td colSpan={6} className="px-4 py-3">
                          <div className="flex flex-col gap-2">
                            {artifacts.length > 0 ? (
                              <div className="flex flex-wrap items-center gap-2">
                                {artifacts.map((artifact, index) => {
                                  const href = artifactDownloadHref(artifact);
                                  return (
                                    <span
                                      key={`${run.run_id}-${index}-${artifact.name}`}
                                      className="inline-flex items-center gap-1.5 rounded-full border border-border bg-card px-2.5 py-1 text-xs text-text"
                                    >
                                      <button
                                        onClick={() => setPreviewArtifact(artifactPreviewResource(artifact, run.run_id, index))}
                                        className="max-w-[220px] truncate hover:text-cron-action-link hover:underline"
                                        title={artifact.name}
                                      >
                                        {artifact.name}
                                      </button>
                                      {formatSize(artifact.size) && (
                                        <span className="text-text-muted">{formatSize(artifact.size)}</span>
                                      )}
                                      {href && (
                                        <a
                                          href={href}
                                          download={artifact.name}
                                          className="text-text-muted hover:text-cron-action-link"
                                          title={t('cron.runHistory.download')}
                                        >
                                          <Download size={12} />
                                        </a>
                                      )}
                                    </span>
                                  );
                                })}
                              </div>
                            ) : (
                              <p className="text-xs text-text-muted">{t('cron.runHistory.noArtifacts')}</p>
                            )}
                            {run.workspace_dir && (
                              <p className="text-xs text-text-muted" title={run.workspace_dir}>
                                {t('cron.runHistory.workspaceDir')}: <span className="font-mono">{run.workspace_dir}</span>
                              </p>
                            )}
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
          </tbody>
        </table>
      </div>

      {/* 分页：与任务列表同款分页条（每页条数下拉 + 范围提示 + 页码组） */}
      <PaginationBar
        currentPage={page}
        totalPages={totalPages}
        pageSize={pageSize}
        totalCount={total}
        onPageChange={setPage}
        onPageSizeChange={(size) => {
          setPageSize(size);
          setPage(1);
        }}
      />
      {truncated && (
        <p className="text-xs text-text-muted" data-testid="cron-runs-truncated-hint">
          {t('cron.runHistory.truncatedHint', { count: total })}
        </p>
      )}

      {/* 产物预览弹层 */}
      {previewArtifact && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-overlay-cron-dialog p-6"
          onClick={() => setPreviewArtifact(null)}
          role="dialog"
          aria-label={previewArtifact.name}
        >
          <div
            className="flex max-h-[85vh] w-full max-w-4xl flex-col overflow-hidden rounded-lg border border-border bg-card shadow-xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-border px-4 py-2.5">
              <span className="truncate text-sm font-semibold text-text-strong" title={previewArtifact.name}>
                {previewArtifact.name}
              </span>
              <div className="flex items-center gap-2">
                {(() => {
                  const href = artifactDownloadUrl({
                    downloadUrl: previewArtifact.downloadUrl,
                    path: previewArtifact.path,
                  });
                  return href ? (
                    <a
                      href={href}
                      download={previewArtifact.name}
                      className="inline-flex items-center gap-1 text-xs text-cron-action-link hover:underline"
                    >
                      <Download size={13} /> {t('cron.runHistory.download')}
                    </a>
                  ) : null;
                })()}
                <button
                  onClick={() => setPreviewArtifact(null)}
                  className="rounded p-1 text-text-muted hover:bg-bg-hover"
                >
                  ✕
                </button>
              </div>
            </div>
            <div className="min-h-[320px] flex-1 overflow-auto p-5">
              <FilePreview artifact={previewArtifact} />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
