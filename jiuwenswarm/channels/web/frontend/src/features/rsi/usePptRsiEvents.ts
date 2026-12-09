/**
 * Presentation RSI 渲染事件订阅。仅在 Workbench 挂载期间生效。
 */

import { useEffect } from 'react';
import { webClient } from '../../services/webClient';
import { PPT_RSI_EVENTS, normalizePptRenderEvent, type PptRenderStatus } from './pptRsiApi';

export interface PptRenderEventHandler {
  (event: { task_id: string; artifact_id?: string; status: PptRenderStatus }): void;
}

/**
 * 订阅 ppt.rsi.render.* / artifact.updated，回调刷新 workbench.get。
 */
export function usePptRsiEvents(enabled: boolean, taskId: string | null, onEvent: PptRenderEventHandler): void {
  useEffect(() => {
    if (!enabled || !taskId) return;

    const handle = ({ payload }: { payload: unknown }) => {
      const normalized = normalizePptRenderEvent(payload);
      if (!normalized || normalized.task_id !== taskId) return;
      onEvent(normalized);
    };

    const offReady = webClient.on(PPT_RSI_EVENTS.renderReady, handle);
    const offFailed = webClient.on(PPT_RSI_EVENTS.renderFailed, handle);
    const offProgress = webClient.on(PPT_RSI_EVENTS.renderProgress, handle);
    const offUpdated = webClient.on(PPT_RSI_EVENTS.artifactUpdated, handle);

    return () => {
      offReady();
      offFailed();
      offProgress();
      offUpdated();
    };
  }, [enabled, taskId, onEvent]);
}
