/**
 * PRESENTATION 本地模拟：后端拒绝 PRESENTATION 或联调开关打开时，
 * 创建失败回落为浏览器内任务，Workbench 用基线 PPTX 元数据生成示意页。
 */

import type {
  RsiArtifactTaskCreateParams,
  RsiReportGetResult,
  RsiTaskGetResult,
  RsiTaskListItem,
  RsiTaskStatus,
  RsiTreeGetResult,
  RsiUsageGetResult,
} from './types';
import type { PptWorkbenchResult } from './pptRsiApi';

export const DEFAULT_PRESENTATION_PPTX = 'E:\\jiuwen\\officeclaw\\rsi\\黄仁勋-一页简介.pptx';

/** 前端 public 静态副本，绕过 file-api 沙箱，供 PresentationPreview 直接 fetch。 */
export const DEMO_PRESENTATION_PUBLIC_URL = '/rsi-demo/huang-renxun.pptx';

export function resolvePresentationPreviewUrl(artifactPath: string | null | undefined): string {
  const path = (artifactPath ?? '').trim();
  if (!path) return '';
  const name = path.split(/[\\/]/).pop() ?? '';
  if (
    path === DEFAULT_PRESENTATION_PPTX ||
    name.includes('黄仁勋') ||
    name === 'huang-renxun.pptx'
  ) {
    return DEMO_PRESENTATION_PUBLIC_URL;
  }
  return `/file-api/raw-file?path=${encodeURIComponent(path)}`;
}

const STORAGE_KEY = 'jiuwenswarm.rsi.ppt_local_sim_tasks';

export interface PptLocalSimTask {
  task_id: string;
  name: string;
  status: RsiTaskStatus;
  created_at: string;
  optimizer: string;
  max_iterations: number;
  optimization_instruction: string | null;
  artifact_path: string | null;
  template_path: string | null;
  materials_path: string | null;
}

const memory = new Map<string, PptLocalSimTask>();

function loadFromStorage(): void {
  if (typeof window === 'undefined' || memory.size > 0) return;
  try {
    const raw = window.sessionStorage.getItem(STORAGE_KEY);
    if (!raw) return;
    const list = JSON.parse(raw) as PptLocalSimTask[];
    if (!Array.isArray(list)) return;
    for (const item of list) {
      if (item?.task_id) memory.set(item.task_id, item);
    }
  } catch {
    /* ignore */
  }
}

function persist(): void {
  if (typeof window === 'undefined') return;
  try {
    window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify([...memory.values()]));
  } catch {
    /* ignore */
  }
}

export function isPptLocalSimTask(taskId: string): boolean {
  loadFromStorage();
  return memory.has(taskId) || taskId.startsWith('ppt-sim-');
}

export function getPptLocalSimTask(taskId: string): PptLocalSimTask | null {
  loadFromStorage();
  return memory.get(taskId) ?? null;
}

export function listPptLocalSimTasks(): PptLocalSimTask[] {
  loadFromStorage();
  return [...memory.values()].sort((a, b) => (a.created_at < b.created_at ? 1 : -1));
}

export function createPptLocalSimTask(params: RsiArtifactTaskCreateParams): {
  task_id: string;
  status: RsiTaskStatus;
  listItem: RsiTaskListItem;
} {
  loadFromStorage();
  const taskId = `ppt-sim-${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
  const createdAt = new Date().toISOString();
  const artifactPath = params.artifact_path?.trim() || DEFAULT_PRESENTATION_PPTX;
  const record: PptLocalSimTask = {
    task_id: taskId,
    name: params.name.trim() || '演示文稿模拟',
    status: 'RUNNING',
    created_at: createdAt,
    optimizer: params.model_refs.optimizer,
    max_iterations: params.max_iterations ?? 3,
    optimization_instruction: params.optimization_instruction?.trim() || null,
    artifact_path: artifactPath,
    template_path: params.template_path?.trim() || null,
    materials_path: params.materials_path?.trim() || null,
  };
  memory.set(taskId, record);
  persist();
  return {
    task_id: taskId,
    status: 'RUNNING',
    listItem: {
      task_id: taskId,
      name: record.name,
      scenario: 'ARTIFACT',
      artifact_type: 'PRESENTATION',
      status: 'RUNNING',
      iter: { current: 0, total: record.max_iterations },
      score: 86,
      best: 'V2',
      base: 71,
      gain: 15,
      running: true,
      created_at: createdAt,
    },
  };
}

export function patchPptLocalSimStatus(taskId: string, status: RsiTaskStatus): void {
  loadFromStorage();
  const cur = memory.get(taskId);
  if (!cur) return;
  memory.set(taskId, { ...cur, status });
  persist();
}

export function removePptLocalSimTask(taskId: string): void {
  loadFromStorage();
  memory.delete(taskId);
  persist();
}

export function buildPptLocalSimTaskGet(taskId: string): RsiTaskGetResult | null {
  const sim = getPptLocalSimTask(taskId);
  if (!sim) return null;
  return {
    task_id: sim.task_id,
    name: sim.name,
    scenario: 'ARTIFACT',
    artifact_type: 'PRESENTATION',
    status: sim.status,
    config: {
      model: { optimizer: sim.optimizer, tester: null },
      input_file: null,
      max_iterations: sim.max_iterations,
      optimization_instruction: sim.optimization_instruction,
      artifact_path: sim.artifact_path,
      template_path: sim.template_path,
      materials_path: sim.materials_path,
      web_proxy_configured: false,
    },
    progress: {
      iteration: 1,
      total_iterations: sim.max_iterations,
      score: 86,
      baseline: 71,
    },
    best_artifact: {
      artifact_id: `${sim.task_id}-v2`,
      name: 'V2',
      adopted: true,
    },
    usage: {
      tokens: { input: 12000, output: 4800, cache_hit: 800 },
      cost_estimate: 0.42,
      call_count: 6,
    },
  };
}

export function buildPptLocalSimReport(taskId: string): RsiReportGetResult | null {
  const sim = getPptLocalSimTask(taskId);
  if (!sim) return null;
  return {
    status: sim.status,
    best_score: 86,
    baseline: 71,
    metrics: {
      eval_passed: 7,
      eval_total: 8,
      pruned_count: 0,
      iterations: 1,
      best_artifact_id: `${sim.task_id}-v2`,
    },
    usage: {
      tokens: { input: 12000, output: 4800, cache_hit: 800 },
      cost_estimate: 0.42,
      call_count: 6,
    },
    best_artifact: {
      artifact_id: `${sim.task_id}-v2`,
      name: 'V2',
      adopted: true,
    },
    report_summary: `本地模拟：基于「${fileName(sim.artifact_path)}」生成演示文稿预览。`,
    markdown: null,
  };
}

export function buildPptLocalSimUsage(taskId: string): RsiUsageGetResult | null {
  const task = buildPptLocalSimTaskGet(taskId);
  if (!task?.usage) return null;
  return {
    usage: task.usage,
    per_iteration: [{ iteration: 1, usage: task.usage }],
    usage_by_node: null,
  };
}

export function buildPptLocalSimTree(taskId: string): RsiTreeGetResult | null {
  if (!getPptLocalSimTask(taskId)) return null;
  return {
    depth: 1,
    iteration: 1,
    nodes: [
      {
        node_id: `${taskId}-root`,
        iteration: 0,
        parent_id: null,
        type: 'ROOT',
        adopted: true,
        score: 71,
        description: '基线 PPTX',
        snapshot_artifact_id: `${taskId}-v0`,
        failure_reason: null,
        failure_class: null,
        changes: null,
        extra: null,
      },
      {
        node_id: `${taskId}-v2`,
        iteration: 1,
        parent_id: `${taskId}-root`,
        type: 'ADOPTED',
        adopted: true,
        score: 86,
        description: '本地模拟优化稿',
        snapshot_artifact_id: `${taskId}-v2`,
        failure_reason: null,
        failure_class: null,
        changes: [
          {
            group: 'slides',
            operation: 'modify',
            target: 'narrative',
            summary: '强化人物简介叙事',
          },
        ],
        extra: null,
      },
    ],
  };
}

function fileName(path: string | null): string {
  if (!path) return 'baseline.pptx';
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] || path;
}

/** 用基线 PPTX / 优化指令生成黄仁勋主题示意页（一页简介可扩成多页预览）。 */
export function buildPptLocalSimWorkbench(taskId: string, artifactId?: string): PptWorkbenchResult | null {
  const sim = getPptLocalSimTask(taskId);
  if (!sim) return null;
  const baseName = fileName(sim.artifact_path);
  const instruction = sim.optimization_instruction || '生成黄仁勋简介演示文稿';
  const active = artifactId || `${sim.task_id}-v2`;
  const slideDefs = [
    { title: '封面', body: '黄仁勋 · Jensen Huang' },
    { title: '一页简介', body: `来源：${baseName}` },
    { title: '人物定位', body: 'NVIDIA 创始人兼 CEO' },
    { title: '关键标签', body: 'GPU · CUDA · AI 基础设施' },
    { title: '优化指令', body: instruction },
    { title: '叙事建议', body: '开场亮身份 → 成就时间线 → 行业影响 → 金句收束' },
    { title: '视觉建议', body: '深色科技风、高对比人像、少量数据点' },
    { title: '下一页行动', body: '可继续迭代版式、补时间线与引用出处' },
  ];
  return {
    task_id: taskId,
    artifact_id: active,
    versions: [
      { version: 'V0', artifact_id: `${sim.task_id}-v0`, label: 'V0', score: 71 },
      { version: 'V1', artifact_id: `${sim.task_id}-v1`, label: 'V1', score: 79 },
      { version: 'V2', artifact_id: `${sim.task_id}-v2`, label: 'V2', score: 86 },
    ],
    slides: slideDefs.map((slide, index) => ({
      index,
      title: slide.body,
      thumb_url: null,
      preview_url: null,
      locked: index === 0,
    })),
    evaluation_summary: {
      total_score: 86,
      content: 90,
      visual: 82,
      story: 88,
    },
    open_issue_count: 1,
    render_status: 'ready',
    download_url: null,
  };
}

export function isPresentationUnsupportedError(error: unknown): boolean {
  const parts: string[] = [];
  if (error instanceof Error) parts.push(error.message);
  if (typeof error === 'object' && error) {
    const rec = error as { message?: unknown; code?: unknown; payload?: unknown };
    if (rec.message != null) parts.push(String(rec.message));
    if (rec.code != null) parts.push(String(rec.code));
    if (rec.payload != null) parts.push(JSON.stringify(rec.payload));
  } else if (error != null) {
    parts.push(String(error));
  }
  const text = parts.join(' ');
  const lower = text.toLowerCase();
  if (text.includes('PRESENTATION') && (text.includes('非法') || lower.includes('invalid') || lower.includes('illegal') || lower.includes('unsupported'))) {
    return true;
  }
  return text.includes('artifact_type') && text.includes('PRESENTATION');
}
