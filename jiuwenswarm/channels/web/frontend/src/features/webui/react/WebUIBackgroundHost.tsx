/**
 * 应用背景宿主：在全部界面之下挂载 application.background，不接收输入与焦点。
 * 宿主策略经上下文传给 MediaSurface；有实例显示时在文档根元素上标记，供宿主外观使用。
 * 启动门控等待背景的第一张画面时，经上下文登记每个画面的结果和每个背景视图初始化的结束。
 */

import { useCallback, useContext, useMemo, useRef } from 'react';
import {
  BACKGROUND_SURFACE_POLICY,
  MediaSurfacePolicyContext,
  type MediaSurfaceHostPolicy,
} from '../renderer/adapters/webuiMediaSurface/hostPolicy.ts';
import type { WebUIRendererRegistry } from '../renderer/types.ts';
import type { WebUIRuntime } from '../runtime/types.ts';
import type { RegisteredView } from '../../webuiExtensionsV2/webuiRegistry.ts';
import { BACKGROUND_SLOT_ID } from '../appearance/look.ts';
import { WebUIHost } from './WebUIHost.tsx';
import { WorkspaceLookContext } from './workspaceLook.ts';
import './WebUIBackgroundHost.css';

export const BACKGROUND_DOCUMENT_ATTRIBUTE = 'data-webui-background';

export interface WebUIBackgroundHostProps {
  /** 测试或特殊宿主的注入点；生产环境由 WebUIProvider 提供。 */
  runtime?: WebUIRuntime;
  registry?: WebUIRendererRegistry;
}

export { BACKGROUND_SLOT_ID };

// React 18 has no typed inert prop; set the attribute directly.
const makeInert = (element: HTMLDivElement | null) => element?.setAttribute('inert', '');

export function WebUIBackgroundHost({ runtime, registry }: WebUIBackgroundHostProps) {
  const surfaces = useRef(0);
  const onPresence = useCallback((present: boolean) => {
    surfaces.current = Math.max(0, surfaces.current + (present ? 1 : -1));
    const root = document.documentElement;
    if (surfaces.current > 0) root.setAttribute(BACKGROUND_DOCUMENT_ATTRIBUTE, 'active');
    else root.removeAttribute(BACKGROUND_DOCUMENT_ATTRIBUTE);
  }, []);
  const look = useContext(WorkspaceLookContext);
  const viewSettled = useCallback((view: RegisteredView) => look?.viewSettled(view), [look]);
  const policy = useMemo<MediaSurfaceHostPolicy>(
    () => ({ ...BACKGROUND_SURFACE_POLICY, onPresence, onPicture: look?.background.mount }),
    [onPresence, look],
  );

  return (
    <div ref={makeInert} className="webui-background-host" data-testid="webui-background-host" aria-hidden="true">
      <MediaSurfacePolicyContext.Provider value={policy}>
        <WebUIHost
          slotId={BACKGROUND_SLOT_ID}
          runtime={runtime}
          registry={registry}
          onReadySettled={viewSettled}
          className="webui-background-host__slot"
          instanceClassName="webui-background-host__instance"
        />
      </MediaSurfacePolicyContext.Provider>
    </div>
  );
}
