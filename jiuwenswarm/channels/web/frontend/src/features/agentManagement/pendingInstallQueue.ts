export type PendingInstallMode = 'catalog' | 'group-picker';

export interface PendingInstallJob {
  id: string;
  mode: PendingInstallMode;
  /**
   * 任务来自「上传文件创建」流程：面板据此把连接续跑的落定结果接回上传
   * 对话框（成功关窗提示 / 失败在窗内展示原因并回滚专家导入）。
   */
  origin?: 'upload';
  pendingConnectors: string[];
}

export interface PendingInstallQueue {
  active: PendingInstallJob | null;
  waiting: PendingInstallJob[];
}

export function createPendingInstallQueue(): PendingInstallQueue {
  return { active: null, waiting: [] };
}

export function enqueuePendingInstall(queue: PendingInstallQueue, job: PendingInstallJob): PendingInstallQueue {
  if (queue.active?.id === job.id || queue.waiting.some((item) => item.id === job.id)) return queue;
  if (!queue.active) return { active: job, waiting: queue.waiting };
  return { ...queue, waiting: [...queue.waiting, job] };
}

export function advancePendingInstallQueue(queue: PendingInstallQueue): {
  finished: PendingInstallJob | null;
  queue: PendingInstallQueue;
} {
  const [next, ...waiting] = queue.waiting;
  return {
    finished: queue.active,
    queue: { active: next ?? null, waiting },
  };
}
