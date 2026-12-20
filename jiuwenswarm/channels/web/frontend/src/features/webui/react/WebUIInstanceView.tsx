/**
 * 内部实例视图：独立订阅自己的实例快照，持有错误边界、显示确认与绑定当前帧的交互接口。
 * 内容更新只通知本实例，不触发其他实例或同范围其他实例视图。
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useSyncExternalStore, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import type { WebUINormalizedNode } from '../contracts/normalized.ts';
import { WebUISchemaRenderer } from '../renderer/SchemaRenderer.tsx';
import { createComponentStateStore } from '../renderer/componentState.ts';
import type { WebUIRendererRegistry, WebUIStyleOverrides } from '../renderer/types.ts';
import type { WebUIInstanceError, WebUIInstanceSnapshot, WebUINodeBinding, WebUIRuntime } from '../runtime/types.ts';
import { WebUIInstanceErrorBoundary } from './WebUIInstanceErrorBoundary.tsx';
import { browserClientCapabilities } from '../client/browserClient.ts';
import { requestPanelOpen } from '../client/panelNavigation.ts';
import { componentRendererRegistry } from '../renderer/adapters/componentRegistry.ts';
import { useClientPreference } from '../client/preferences.ts';
import type { WebUINormalizedRenderFrame } from '../contracts/normalized.ts';
import { allowsIframeMessageBridge } from '../iframeMessageBridge.ts';

export interface WebUIInstanceViewProps {
  runtime: WebUIRuntime;
  registry: WebUIRendererRegistry;
  instanceKey: string;
  mountLeaseId?: number;
  styles?: WebUIStyleOverrides;
  selected?: boolean;
  /** Current chat session, used by application-scope sources to open a session right panel. */
  hostSessionId?: string | null;
  /** Report that the current frame was confirmed on screen, or that drawing it failed. */
  onFrameStatus?: (status: 'displayed' | 'failed') => void;
}

export function WebUIInstanceView({
  runtime, registry, instanceKey, mountLeaseId, styles, selected, hostSessionId, onFrameStatus,
}: WebUIInstanceViewProps) {
  useSyncExternalStore(
    (listener) => runtime.subscribeInstance(instanceKey, listener),
    () => runtime.getInstanceVersion(instanceKey),
    () => runtime.getInstanceVersion(instanceKey),
  );
  const instance = runtime.getInstance(instanceKey);
  const frame = instance?.frame;
  // An instance a package renders in this page follows its record, not a consumer of the slot.
  const page = instance?.target.source === 'page';
  const onScreen = useOnScreen();
  const bindNode = useCallback((frameId: number, key: string) => (page
    ? runtime.bindPageNode(instanceKey, frameId, key, onScreen)
    : runtime.bindNode(instanceKey, frameId, key, mountLeaseId)), [runtime, instanceKey, page, onScreen, mountLeaseId]);
  const clientFrameActive = useSyncExternalStore(
    browserClientCapabilities.subscribe,
    () => !frame?.activationGeneration || browserClientCapabilities.acceptsFrame({
      target: { package_id: frame.target.packageId }, activation_generation: frame.activationGeneration,
    }),
    () => !frame?.activationGeneration,
  );
  const onDisplay = useCallback((revision: number, frameId: number) => {
    if (runtime.reportDisplayed(instanceKey, revision, frameId)) onFrameStatus?.('displayed');
  }, [runtime, instanceKey, onFrameStatus]);
  const onFailure = useCallback((revision: number, frameId: number, error: Error) => {
    if (runtime.reportRenderFailure(instanceKey, revision, error.message, frameId)) onFrameStatus?.('failed');
  }, [runtime, instanceKey, onFrameStatus]);
  const openPanel = useCallback((key: string) => {
    if (frame && runtime.getInstance(instanceKey)?.lifetimeId === instance?.lifetimeId) {
      requestPanelOpen(runtime, frame.target, key, hostSessionId);
    }
  }, [frame, runtime, instanceKey, instance?.lifetimeId, hostSessionId]);
  const presentationClosed = useCallback((reason: string, revision: number, presentationId: number) => {
    runtime.reportPageClosed(instanceKey, reason, revision, presentationId);
  }, [runtime, instanceKey]);
  if (!clientFrameActive) return null;
  return <>
    {/* A page instance reports a failed first frame itself; the alert below then stands in for the tree. */}
    {(instance?.frame || !page) && <WebUIInstanceContent
      instance={instance}
      // A page frame was checked against the component catalog, so it renders with that catalog's adapters.
      registry={page ? componentRendererRegistry : registry}
      styles={styles} selected={selected}
      keepMounted={!!frame && runtime.getCatalog().getSlot(frame.target.slotId)?.rerender === 'keep-mounted'}
      bindNode={bindNode} onDisplay={onDisplay} onFailure={onFailure} openPanel={openPanel}
      onPresentationClosed={page ? presentationClosed : undefined}
    />}
    {page && instance?.actionFailed && <PageActionFailure />}
  </>;
}

/**
 * Whether this view is on screen; the callbacks of a page instance end with the view that shows it.
 * Children bind their nodes in layout effects before this component's own layout effect runs.
 */
function useOnScreen(): () => boolean {
  const alive = useRef(true);
  useLayoutEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  return useCallback(() => alive.current, []);
}

/** Translate an instance error by its detail key, falling back to the backend message or the code. */
function useInstanceErrorText(): (error: WebUIInstanceError) => string {
  const { t, i18n } = useTranslation();
  return (error) => {
    const fallback = error.message || error.code;
    if (!error.detailKey || !i18n.exists(error.detailKey)) return fallback;
    const translated = t(error.detailKey, { ...(error.detailParams ?? {}), defaultValue: fallback });
    return typeof translated === 'string' && translated ? translated : fallback;
  };
}

function InstanceErrorBanner({ error }: { error: WebUIInstanceError }) {
  const errorText = useInstanceErrorText();
  return (
    <div
      className="webui-instance-error"
      data-testid="webui-instance-error"
      data-variant={error.code}
      role="alert"
    >
      {errorText(error)}
    </div>
  );
}

function PageActionFailure() {
  const { t } = useTranslation();
  return <p role="alert" data-testid="web-extensions-view-error">{t('webuiExtensions.actionFailed')}</p>;
}

interface WebUIInstanceContentProps {
  instance: WebUIInstanceSnapshot | undefined;
  registry: WebUIRendererRegistry;
  keepMounted?: boolean;
  styles?: WebUIStyleOverrides;
  selected?: boolean;
  bindNode(frameId: number, nodeKey: string): WebUINodeBinding;
  onDisplay(revision: number, frameId: number): void;
  onFailure(revision: number, frameId: number, error: Error): void;
  openPanel?: (instanceKey: string) => void;
  onPresentationClosed?: (reason: string, revision: number, presentationId: number) => void;
}

export function WebUIInstanceContent({
  instance,
  registry,
  keepMounted,
  styles,
  selected,
  bindNode,
  onDisplay,
  onFailure,
  openPanel,
  onPresentationClosed,
}: WebUIInstanceContentProps) {
  const frame = instance?.frame;
  const hasFrame = !!frame;
  const componentState = useMemo(
    () => createComponentStateStore(),
    [bindNode, instance?.key, instance?.connected, instance?.lifetimeId, hasFrame],
  );
  useLayoutEffect(() => {
    const nodes = new Map<string, string>();
    const visit = (node: WebUINormalizedNode) => {
      nodes.set(node.key, node.component);
      node.children.forEach(visit);
      Object.values(node.contentGroups ?? {}).forEach((group) => group.forEach(visit));
    };
    if (frame) visit(frame.tree);
    componentState.prune(nodes);
  }, [frame, componentState]);
  const frameId = instance?.localFrameId ?? 0;
  const mountKey = keepMounted ? `lifetime:${instance?.lifetimeId ?? ''}` : frameId;
  // A display acknowledgement does not rebuild an unchanged component tree.
  const renderedTree = useMemo(() => {
    if (!frame || !instance) return null;
    return (
      <WebUISchemaRenderer
        tree={frame.tree}
        registry={registry}
        context={{
          instanceKey: instance.key,
          styleScope: instance.styleScope,
          sessionId: frame.target.sessionId,
          packageId: frame.target.packageId,
          messageBridge: allowsIframeMessageBridge(frame.target.packageId, frame.target.slotId),
          renderRevision: frame.revision,
          renderFrameId: frameId,
          connected: instance.connected,
          componentState,
          styles,
          selected,
          openPanel,
          onPresentationClosed,
        }}
        renderGeneration={mountKey}
        bindNode={(nodeKey) => bindNode(frameId, nodeKey)}
      />
    );
  }, [
    frame,
    registry,
    instance?.key,
    instance?.styleScope,
    instance?.connected,
    frameId,
    componentState,
    styles,
    selected,
    openPanel,
    onPresentationClosed,
    bindNode,
    mountKey,
  ]);

  if (!instance) return null;
  if (!frame) {
    if (!instance.error) return null;
    return <InstanceErrorBanner error={instance.error} />;
  }

  const revision = frame.revision;
  const renderFailure = instance.renderFailure?.revision === revision ? instance.renderFailure.message : null;
  return (
    <WebUIInstanceErrorBoundary
      key={mountKey}
      resetKey={frameId}
      fallback={
        renderFailure ? (
          <div
            className="webui-instance-error"
            data-testid="webui-instance-error"
            data-variant="render_failed"
            role="alert"
          >
            {renderFailure}
          </div>
        ) : null
      }
      onError={(error) => onFailure(revision, frameId, error)}
    >
      <WebUIVisibleInstance frame={frame}>
        {instance.error ? <InstanceErrorBanner error={instance.error} /> : null}
        {renderedTree}
        <WebUIRenderConfirmation revision={revision} frameId={frameId} onDisplay={onDisplay} />
      </WebUIVisibleInstance>
    </WebUIInstanceErrorBoundary>
  );
}

function WebUIVisibleInstance({ frame, children }: { frame: WebUINormalizedRenderFrame; children: ReactNode }) {
  const visible = useClientPreference(frame.target.packageId, frame.visibleWhen);
  return visible ? children : null;
}

/** 在 React 提交后确认当前帧已显示；渲染失败时不会执行到这里。 */
function WebUIRenderConfirmation({ revision, frameId, onDisplay }: {
  revision: number;
  frameId: number;
  onDisplay(revision: number, frameId: number): void;
}): ReactNode {
  useEffect(() => {
    onDisplay(revision, frameId);
  }, [revision, frameId, onDisplay]);
  return null;
}
