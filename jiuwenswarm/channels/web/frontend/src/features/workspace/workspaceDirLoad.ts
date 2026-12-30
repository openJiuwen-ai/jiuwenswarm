/** 工作空间列目录：同一路径复用进行中的请求，并限制并发。 */

import type { WorkspaceTreeData } from './workspaceTypes';

export const WORKSPACE_DIR_LOAD_CONCURRENCY = 4;

type FetchTree = (relativePath: string) => Promise<WorkspaceTreeData>;

export function createWorkspaceDirLoader(
  fetchTree: FetchTree,
  concurrency = WORKSPACE_DIR_LOAD_CONCURRENCY,
) {
  const inflight = new Map<string, Promise<WorkspaceTreeData>>();
  const waiters: Array<() => void> = [];
  let active = 0;
  const limit = Math.max(1, concurrency);

  const acquire = async () => {
    if (active >= limit) {
      await new Promise<void>((resolve) => {
        waiters.push(resolve);
      });
    }
    active += 1;
  };

  const release = () => {
    active = Math.max(0, active - 1);
    const next = waiters.shift();
    if (next) next();
  };

  const load = (relativePath: string, force = false): Promise<WorkspaceTreeData> => {
    const key = relativePath;
    const pending = inflight.get(key);
    if (pending) {
      // 强制刷新也先等当前在途请求结束，避免同一路径并发打出两份 tree。
      return force ? pending.then(() => load(relativePath, true)) : pending;
    }
    const task = (async () => {
      await acquire();
      try {
        return await fetchTree(relativePath);
      } finally {
        release();
      }
    })().finally(() => {
      if (inflight.get(key) === task) {
        inflight.delete(key);
      }
    });
    inflight.set(key, task);
    return task;
  };

  return {
    load,
    inflightSize: () => inflight.size,
  };
}
