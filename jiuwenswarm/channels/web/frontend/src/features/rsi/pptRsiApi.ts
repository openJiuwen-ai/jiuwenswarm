import type { PptBrief, PptBriefQuestionItem } from './pptBriefForm';
/**
 * Presentation RSI API：workbench / version / render + HTTP URL helpers。
 * `rsi_use_mock=true` 时使用示意页，真实请求直接返回后端结果。
 */

import { webRequest } from '../../services/webClient';
import { buildPptLocalSimWorkbench } from './pptLocalSim';

const RSI_MOCK_STORAGE_KEY = 'rsi_use_mock';
const RSI_SESSION_STORAGE_KEY = 'jiuwenswarm.rsi.session_id';

export type PptRenderStatus = 'ready' | 'pending' | 'failed';

export interface PptSlideInfo {
  index: number;
  title: string;
  thumb_url: string | null;
  preview_url: string | null;
  locked?: boolean;
}

export interface PptVersionInfo {
  version: string;
  artifact_id: string;
  label?: string;
  score?: number | null;
  /** 该版本自己的分项分；切换 tabs 时优先用这个，避免沿用最佳版汇总。 */
  evaluation_summary?: PptEvaluationSummary | null;
}

export interface PptEvaluationSummary {
  total_score?: number | null;
  content?: number | null;
  visual?: number | null;
  story?: number | null;
  [key: string]: number | null | undefined;
}

export interface PptComparisonRound {
  artifact_id: string;
  version: string;
  new_count: number | null;
  resolved_count: number | null;
  reopened_count: number | null;
  coverage_incomplete: boolean;
  highlights: { change: 'new' | 'resolved' | 'reopened'; description: string }[];
}

export interface PptComparisonSummary {
  new_issues: string[];
  resolved_issues: string[];
}

export interface PptWorkbenchResult {
  ppt_backend?: 'html' | 'relay_native';
  host_status?: string | null;
  task_id: string;
  artifact_id: string;
  versions: PptVersionInfo[];
  slides: PptSlideInfo[];
  evaluation_summary: PptEvaluationSummary | null;
  open_issue_count: number;
  evaluated_open_issue_count?: number | null;
  comparison_rounds?: PptComparisonRound[];
  render_status: PptRenderStatus;
  download_url?: string | null;
  /** Brief 追问文案；有值且任务 PAUSED 时前端弹窗确认。 */
  brief_question?: string | null;
  wait_reason?: string | null;
  brief_revision?: number;
  brief?: PptBrief | null;
  brief_questions?: PptBriefQuestionItem[];
  brief_answers?: Record<string, string | string[]>;
  /** 问卷阶段展示「思考」摘要用的原始优化指令。 */
  requirement?: string | null;
  outline?: PptOutlineSlide[] | null;
  content_pages?: PptContentPage[] | null;
  /** 流程当前状态，用来在问卷、大纲、内容之间保持同一条步骤，而不是先跳到渲染页。 */
  flow_status?: string | null;
  /** 当前大纲或内容阶段里，模型已经写出的思考。 */
  stage_thought?: string | null;
}

export interface PptOutlineSlide {
  index: number;
  title: string;
  description: string;
  badge?: 'cover' | 'closing' | null;
}

export interface PptContentPage {
  index: number;
  title: string;
  body: string;
  badge?: 'cover' | 'closing' | null;
}

export const PPT_RSI_EVENTS = {
  renderReady: 'ppt.rsi.render.ready',
  renderFailed: 'ppt.rsi.render.failed',
  renderProgress: 'ppt.rsi.render.progress',
  artifactUpdated: 'ppt.rsi.artifact.updated',
} as const;

const METHOD = {
  workbenchGet: 'ppt.rsi.workbench.get',
  workbenchRender: 'ppt.rsi.workbench.render',
  versionList: 'ppt.rsi.version.list',
  briefAnswer: 'ppt.rsi.brief.answer',
} as const;

type WireRecord = Record<string, unknown>;

function isMockEnabled(): boolean {
  try {
    return typeof window !== 'undefined' && window.localStorage.getItem(RSI_MOCK_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
}

function getRsiSessionId(): string {
  if (typeof window === 'undefined') return 'rsi_session';
  try {
    const stored = window.sessionStorage.getItem(RSI_SESSION_STORAGE_KEY)?.trim();
    if (stored) return stored;
  } catch {
    /* privacy mode */
  }
  return 'rsi_session';
}

function withRsiSession(params: WireRecord): WireRecord {
  return { ...params, session_id: getRsiSessionId() };
}

function asRecord(value: unknown): WireRecord | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as WireRecord) : null;
}

function asString(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : value == null ? fallback : String(value);
}

function asNullableString(value: unknown): string | null {
  if (value == null) return null;
  const text = String(value).trim();
  return text || null;
}

function asNumber(value: unknown, fallback = 0): number {
  const n = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(n) ? n : fallback;
}

function asNullableNumber(value: unknown): number | null {
  if (value == null || value === '') return null;
  const n = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

/** Compact-5 对齐的静态 mock（8 页示意）。 */
export function buildPptMockWorkbench(taskId: string, artifactId = 'art_mock_v2'): PptWorkbenchResult {
  const titles = ['封面', '议程', '目标', '增长', '风险', '案例', '行动', '附录'];
  const bodies = [
    'Q3 业务复盘',
    '本次议程',
    '季度目标回顾',
    '增长拆解',
    '风险与依赖',
    '重点案例',
    '下一阶段行动',
    '附录与数据口径',
  ];
  return {
    task_id: taskId,
    artifact_id: artifactId,
    versions: [
      { version: 'V0', artifact_id: 'art_mock_v0', label: 'V0', score: 71 },
      { version: 'V1', artifact_id: 'art_mock_v1', label: 'V1', score: 79 },
      { version: 'V2', artifact_id: artifactId, label: 'V2', score: 86 },
    ],
    slides: titles.map((title, index) => ({
      index,
      title: bodies[index] ?? title,
      thumb_url: null,
      preview_url: null,
      locked: index === 0,
    })),
    evaluation_summary: {
      total_score: 86,
      content: 88,
      visual: 84,
      story: 86,
    },
    open_issue_count: 2,
    render_status: 'ready',
    download_url: null,
  };
}

function normalizeRenderStatus(value: unknown): PptRenderStatus {
  const normalized = String(value ?? '')
    .trim()
    .toLowerCase();
  if (normalized === 'pending' || normalized === 'failed' || normalized === 'ready') return normalized;
  return 'ready';
}

function normalizeSlide(raw: unknown, fallbackIndex: number): PptSlideInfo {
  const rec = asRecord(raw) ?? {};
  return {
    index: asNumber(rec.index ?? rec.slide_index, fallbackIndex),
    title: asString(rec.title ?? rec.name, `第 ${fallbackIndex + 1} 页`),
    thumb_url: asNullableString(rec.thumb_url ?? rec.thumbnail_url),
    preview_url: asNullableString(rec.preview_url ?? rec.slide_url),
    locked: rec.locked === true || rec.accepted === true,
  };
}

function normalizeComparisonRound(value: unknown): PptComparisonRound {
  const row = asRecord(value) ?? {};
  return {
    artifact_id: asString(row.artifact_id),
    version: asString(row.version),
    new_count: asNullableNumber(row.new_count),
    resolved_count: asNullableNumber(row.resolved_count),
    reopened_count: asNullableNumber(row.reopened_count),
    coverage_incomplete: row.coverage_incomplete === true,
    highlights: Array.isArray(row.highlights) ? row.highlights.flatMap((value) => {
      const item = asRecord(value);
      const change = item?.change;
      const description = asNullableString(item?.description);
      return description && (change === 'new' || change === 'resolved' || change === 'reopened')
        ? [{ change, description }]
        : [];
    }) : [],
  };
}

function normalizeVersion(raw: unknown, fallbackIndex: number): PptVersionInfo {
  const rec = asRecord(raw) ?? {};
  const version = asString(rec.version ?? rec.label, `V${fallbackIndex}`);
  const evaluation = normalizeEvaluation(rec.evaluation_summary ?? rec.scores);
  const score = asNullableNumber(rec.score) ?? evaluation?.total_score ?? null;
  return {
    version,
    artifact_id: asString(rec.artifact_id, `art_${version.toLowerCase()}`),
    label: asNullableString(rec.label) ?? version,
    score,
    evaluation_summary: evaluation,
  };
}

function normalizeEvaluation(raw: unknown): PptEvaluationSummary | null {
  const rec = asRecord(raw);
  if (!rec) return null;
  return {
    total_score: asNullableNumber(rec.total_score ?? rec.score),
  };
}

function normalizeBriefAnswers(value: unknown): Record<string, string | string[]> {
  const raw = asRecord(value);
  if (!raw) return {};
  const answers: Record<string, string | string[]> = {};
  for (const [key, item] of Object.entries(raw)) {
    if (typeof item === 'string') answers[key] = item;
    else if (Array.isArray(item) && item.every(part => typeof part === 'string')) answers[key] = item;
  }
  return answers;
}

function normalizeWorkbench(value: unknown, taskId: string): PptWorkbenchResult {
  const raw = asRecord(value) ?? {};
  const slidesRaw = Array.isArray(raw.slides) ? raw.slides : [];
  const versionsRaw = Array.isArray(raw.versions) ? raw.versions : [];
  const versions = versionsRaw.map((item, i) => normalizeVersion(item, i));
  const artifactId = asString(raw.artifact_id, '');
  const active = versions.find((item) => item.artifact_id === artifactId);
  const topLevel = normalizeEvaluation(raw.evaluation_summary ?? raw.scores);
  // 优先当前版本自带的 evaluation_summary；避免顶层仍是最佳版分数导致分项空白或错版。
  let evaluation = active?.evaluation_summary ?? topLevel;
  if (active?.score != null) {
    if (evaluation == null) {
      evaluation = { total_score: active.score, content: null, visual: null, story: null };
    } else if (
      evaluation.total_score == null ||
      Number(evaluation.total_score) !== Number(active.score)
    ) {
      evaluation = {
        ...evaluation,
        total_score: active.score,
        ...(active.evaluation_summary ?? {}),
      };
      if (evaluation.total_score == null) evaluation.total_score = active.score;
    }
  }
  return {
    task_id: asString(raw.task_id, taskId),
    artifact_id: artifactId,
    versions,
    slides: slidesRaw.map((item, i) => normalizeSlide(item, i)),
    evaluation_summary: evaluation,
    open_issue_count: asNumber(raw.open_issue_count, 0),
    evaluated_open_issue_count: asNullableNumber(raw.evaluated_open_issue_count),
    comparison_rounds: Array.isArray(raw.comparison_rounds)
      ? raw.comparison_rounds.map(normalizeComparisonRound)
      : undefined,
    render_status: normalizeRenderStatus(raw.render_status ?? raw.status),
    ppt_backend: raw.ppt_backend === 'relay_native' ? 'relay_native' : 'html',
    host_status: asNullableString(raw.host_status),
    download_url: asNullableString(raw.download_url),
    brief_question: asNullableString(raw.brief_question ?? raw.question),
    wait_reason: asNullableString(raw.wait_reason),
    brief_revision: asNumber(raw.brief_revision, 0),
    brief: asRecord(raw.brief) as unknown as PptBrief | null,
    brief_questions: Array.isArray(raw.brief_questions) ? raw.brief_questions as PptBriefQuestionItem[] : [],
    brief_answers: normalizeBriefAnswers(raw.brief_answers),
    requirement: asNullableString(raw.requirement),
    outline: Array.isArray(raw.outline) ? raw.outline as PptOutlineSlide[] : null,
    content_pages: Array.isArray(raw.content_pages) ? raw.content_pages as PptContentPage[] : null,
    flow_status: asNullableString(raw.flow_status),
    stage_thought: asNullableString(raw.stage_thought),
  };
}

export function pptThumbnailUrl(taskId: string, artifactId: string, slideIndex: number): string {
  const session = encodeURIComponent(getRsiSessionId());
  return `/api/ppt-rsi/${encodeURIComponent(taskId)}/artifacts/${encodeURIComponent(artifactId)}/slides/${slideIndex}/thumb?session_id=${session}`;
}

export function pptSlideUrl(taskId: string, artifactId: string, slideIndex: number): string {
  const session = encodeURIComponent(getRsiSessionId());
  return `/api/ppt-rsi/${encodeURIComponent(taskId)}/artifacts/${encodeURIComponent(artifactId)}/slides/${slideIndex}/preview?session_id=${session}`;
}

export function pptDownloadUrl(taskId: string, artifactId?: string): string {
  const session = encodeURIComponent(getRsiSessionId());
  const art = artifactId ? `?artifact_id=${encodeURIComponent(artifactId)}&session_id=${session}` : `?session_id=${session}`;
  return `/api/ppt-rsi/${encodeURIComponent(taskId)}/download${art}`;
}

export async function pptGenerateComparisonSummary(
  taskId: string,
  beforeId: string,
  afterId: string,
): Promise<PptComparisonSummary> {
  const result = await webRequest<{ comparison_summary: PptComparisonSummary }>(
    METHOD.workbenchGet,
    withRsiSession({
      task_id: taskId,
      artifact_id: afterId,
      compare_from_artifact_id: beforeId,
      generate_comparison_summary: true,
    }),
    { timeoutMs: 80_000 },
  );
  const summary = result.comparison_summary;
  if (!summary || !Array.isArray(summary.new_issues) || !Array.isArray(summary.resolved_issues)) {
    throw new Error('Invalid comparison summary response');
  }
  return summary;
}

export async function pptWorkbenchGet(params: {
  task_id: string;
  artifact_id?: string;
  compare_from_artifact_id?: string;
}): Promise<PptWorkbenchResult> {
  if (isMockEnabled()) {
    return buildPptLocalSimWorkbench(params.task_id, params.artifact_id) ??
      buildPptMockWorkbench(params.task_id, params.artifact_id);
  }
  const value = await webRequest<unknown>(
    METHOD.workbenchGet,
    withRsiSession({
      task_id: params.task_id,
      ...(params.artifact_id ? { artifact_id: params.artifact_id } : {}),
      ...(params.compare_from_artifact_id ? { compare_from_artifact_id: params.compare_from_artifact_id } : {}),
    }),
  );
  const normalized = normalizeWorkbench(value, params.task_id);
  // 没有页列表时保留服务端状态。生成中也会先返回 download_url，文件还没写出来，
  // 不能据此把 pending 改成 ready，否则预览会去下载并显示失败。
  if (!normalized.slides.length) {
    const status =
      normalized.render_status === 'failed'
        ? 'failed'
        : normalized.render_status === 'ready'
          ? 'ready'
          : 'pending';
    return {
      ...normalized,
      artifact_id: normalized.artifact_id || params.artifact_id || 'art_v0',
      versions: normalized.versions.length
        ? normalized.versions
        : [{ version: 'V0', artifact_id: normalized.artifact_id || 'art_v0', label: '生成中', score: null }],
      slides: [],
      render_status: status,
    };
  }
  return normalized;
}

export async function pptVersionList(taskId: string): Promise<PptVersionInfo[]> {
  if (isMockEnabled()) {
    return (buildPptLocalSimWorkbench(taskId) ?? buildPptMockWorkbench(taskId)).versions;
  }
  const value = await webRequest<unknown>(METHOD.versionList, withRsiSession({ task_id: taskId }));
  const raw = asRecord(value) ?? {};
  const list = Array.isArray(raw.versions) ? raw.versions : Array.isArray(value) ? value : [];
  return list.map((item, i) => normalizeVersion(item, i));
}

export async function pptWorkbenchRender(params: {
  task_id: string;
  artifact_id?: string;
}): Promise<{ accepted: boolean }> {
  if (isMockEnabled()) {
    return { accepted: true };
  }
  const value = await webRequest<unknown>(
    METHOD.workbenchRender,
    withRsiSession({
      task_id: params.task_id,
      ...(params.artifact_id ? { artifact_id: params.artifact_id } : {}),
    }),
  );
  const raw = asRecord(value) ?? {};
  return { accepted: raw.accepted !== false };
}

export async function pptBriefAnswer(params: {
  task_id: string;
  answer?: string;
  question_answers?: Record<string, string | string[]>;
  outline?: PptOutlineSlide[];
  content_pages?: PptContentPage[];
  brief_revision?: number;
}): Promise<{ status: string }> {
  if (isMockEnabled()) {
    return { status: 'RUNNING' };
  }
  const value = await webRequest<unknown>(
    METHOD.briefAnswer,
    withRsiSession({
      task_id: params.task_id,
      answer: params.answer,
      ...(params.question_answers ? { question_answers: params.question_answers } : {}),
      ...(params.outline ? { outline: params.outline } : {}),
      ...(params.content_pages ? { content_pages: params.content_pages } : {}),
      ...(params.brief_revision != null ? { brief_revision: params.brief_revision } : {}),
    }),
  );
  const raw = asRecord(value) ?? {};
  return { status: asString(raw.status, 'RUNNING') };
}

export function normalizePptRenderEvent(payload: unknown): {
  task_id: string;
  artifact_id?: string;
  status: PptRenderStatus;
} | null {
  const raw = asRecord(payload);
  if (!raw) return null;
  const taskId = asNullableString(raw.task_id);
  if (!taskId) return null;
  return {
    task_id: taskId,
    artifact_id: asNullableString(raw.artifact_id) ?? undefined,
    status: normalizeRenderStatus(raw.status ?? raw.render_status ?? 'ready'),
  };
}
