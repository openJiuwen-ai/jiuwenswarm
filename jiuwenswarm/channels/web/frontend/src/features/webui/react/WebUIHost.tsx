/**
 * 槽位宿主：订阅所属挂载区的实例表，每个实例交给独立的内部实例视图。
 * 实例增删通过范围订阅处理，内容更新由实例视图自己订阅；更新 A 不执行 B 的适配器。
 * 服务端帧排在前面，页内实例按首次登记顺序排在其后，两者共用槽位的显示名额。
 */

import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useState,
  useSyncExternalStore,
  type CSSProperties,
  type ReactNode,
} from 'react';
import { createPortal } from 'react-dom';
import { preferenceVersion, subscribePreferences } from '../client/preferences.ts';
import type { WebUIRendererRegistry, WebUIStyleOverrides } from '../renderer/types.ts';
import type { WebUIInstanceSnapshot, WebUIMountHandle, WebUIMountOptions, WebUIRuntime } from '../runtime/types.ts';
import type { WebUINormalizedTarget } from '../contracts/normalized.ts';
import { componentCatalog } from '../catalog/componentCatalog.ts';
import type { WebUISlotScope } from '../catalog/types.ts';
import type { ConversationListItemContext, ExtensionContext } from '../../webuiExtensionsV2/extensionSdkTypes';
import { WebUIExtensionSlot } from '../../webuiExtensionsV2/WebUIExtensionRoot';
import type { RegisteredView } from '../../webuiExtensionsV2/webuiRegistry.ts';
import { WebUIInstanceView } from './WebUIInstanceView.tsx';
import { useOptionalWebUIAppContext } from './WebUIProvider.tsx';
import { selectSlotInstances } from './slotSelection.ts';
import { useWebUISlotContext } from './WebUISlotContext.ts';

const noopSubscribe = (): (() => void) => () => undefined;
const noopVersion = (): number => 0;

/**
 * Where list instances beyond `maxVisible` go. The mounting UI owns the trigger and the menu so
 * that these instances share one "more" entry with its own items.
 */
export interface WebUIHostOverflow {
  /** Receives the overflow instances; null while the menu is closed, which keeps them unmounted. */
  container: HTMLElement | null;
  /** Reports how many instances do not fit, so the owner can show its trigger. */
  onCountChange: (count: number) => void;
  /** Called after an overflow instance was activated, e.g. to close the menu. */
  onActivate?: () => void;
}

export interface WebUIHostProps {
  slotId: string;
  listItem?: ConversationListItemContext;
  sessionId?: string | null;
  scope?: WebUISlotScope;
  workMode?: ExtensionContext['workMode'];
  setDraft?: (text: string) => void;
  /** Keep the slot mounted (including page views) without rendering host DOM. */
  mountOnly?: boolean;
  mountLocal?: boolean;
  /** 消息级槽位使用：只消费该 instanceKey 的实例，并以其身份上报 ready。 */
  instanceKey?: string;
  packageId?: string;
  mountOptions?: WebUIMountOptions;
  layout?: 'row' | 'column';
  onActivate?: (target: WebUINormalizedTarget) => void;
  className?: string;
  style?: CSSProperties;
  instanceClassName?: string;
  /** Component styles supplied by the mounting UI, separate from plugin schema props. */
  styles?: WebUIStyleOverrides;
  selectedTarget?: WebUINormalizedTarget | null;
  maxVisible?: number;
  /** Host-local display cap for list slots; the slot registration budget is unchanged. */
  overflow?: WebUIHostOverflow;
  /** 每个页内视图结束 `ui.ready` 时通知，不论它是否提交了画面；启动门控用它等背景的第一张画面。 */
  onReadySettled?: (view: RegisteredView) => void;
  /** 测试或特殊宿主的注入点；生产环境由 WebUIProvider 提供。 */
  runtime?: WebUIRuntime;
  registry?: WebUIRendererRegistry;
}

interface WebUIHostScopeStore {
  subscribe: (listener: () => void) => () => void;
  getVersion: () => number;
}

export function WebUIHost({
  slotId,
  listItem,
  sessionId: sessionOverride,
  scope: scopeOverride,
  workMode,
  setDraft,
  mountOnly = false,
  mountLocal = true,
  instanceKey,
  packageId,
  mountOptions,
  layout = 'column',
  onActivate,
  className,
  style,
  instanceClassName,
  styles,
  selectedTarget,
  maxVisible,
  overflow,
  onReadySettled,
  runtime: runtimeOverride,
  registry: registryOverride,
}: WebUIHostProps) {
  const context = useOptionalWebUIAppContext();
  const viewContext = useWebUISlotContext();
  const runtime = runtimeOverride ?? context?.runtime;
  const registry = registryOverride ?? context?.registry;
  const slotRule = (runtime?.getCatalog() ?? componentCatalog).getSlot(slotId);
  const resolvedScope = scopeOverride ?? mountOptions?.scope
    ?? (sessionOverride === '' && slotRule?.scopes.includes('application') ? 'application' : slotRule?.scopes[0]) ?? 'session';
  const requiresSession = resolvedScope === 'session';
  const sessionId = sessionOverride === undefined ? (requiresSession ? viewContext.sessionId : '') : sessionOverride;
  const sessionKey = requiresSession ? (sessionId ?? undefined) : undefined;
  const legalScope = !!slotRule?.scopes.includes(resolvedScope) && !slotRule.declarationOnly;
  // A new-conversation draft belongs to the browser. There is no service-side session to notify.
  const hasTarget = legalScope && (requiresSession ? !!sessionId : sessionId === '');
  const [mountHandle, setMountHandle] = useState<WebUIMountHandle | null>(null);
  const preference = useSyncExternalStore(subscribePreferences, preferenceVersion, preferenceVersion);

  const scopeStore = useMemo<WebUIHostScopeStore | null>(() => {
    if (!runtime || !hasTarget || sessionId === null) {
      return null;
    }
    return {
      subscribe: (listener: () => void) => runtime.subscribeScope(sessionId, slotId, listener),
      getVersion: () => runtime.getScopeVersion(sessionId, slotId),
    };
  }, [runtime, sessionId, slotId, hasTarget]);

  const version = useSyncExternalStore(
    scopeStore ? scopeStore.subscribe : noopSubscribe,
    scopeStore ? scopeStore.getVersion : noopVersion,
    scopeStore ? scopeStore.getVersion : noopVersion,
  );

  // Replace the slot owner before a page view can draw its first frame from ui.ready.
  useLayoutEffect(() => {
    if (!runtime || !hasTarget || sessionId === null) {
      return undefined;
    }
    const handle = runtime.mountSlot(sessionId, slotId, {
      ...mountOptions,
      instanceKey,
      packageId,
      scope: resolvedScope,
    });
    setMountHandle(handle);
    void handle.notifyReady();
    return () => handle.release();
  }, [runtime, sessionId, slotId, instanceKey, packageId, hasTarget, mountOptions, resolvedScope]);

  const scope = useMemo(
    () => (runtime && hasTarget && sessionId !== null ? runtime.getScopeSnapshot(sessionId, slotId) : null),
    [runtime, sessionId, slotId, version, hasTarget],
  );
  // The selection every consumer of a slot applies, the entry dialog included. A preference change
  // re-reads the visibility of each frame.
  const selection = useMemo(() => (runtime && hasTarget && sessionId !== null && scope?.mounted
    ? selectSlotInstances(runtime, sessionId, slotId, { instanceKey, packageId, maxVisible }) : null),
  [runtime, sessionId, slotId, instanceKey, packageId, maxVisible, scope, preference]);
  const overflowCount = selection && overflow
    ? Math.max(0, selection.matching.length - selection.shown.length)
    : 0;

  const onOverflowCountChange = overflow?.onCountChange;
  useEffect(() => {
    onOverflowCountChange?.(overflowCount);
    return () => onOverflowCountChange?.(0);
  }, [overflowCount, onOverflowCountChange]);

  /** Mount the page views of this slot; each is notified that the slot is ready. */
  function mounts(): ReactNode {
    return hasTarget && mountLocal ? (
      <WebUIExtensionSlot
        mountOnly
        listItem={listItem}
        slot={slotId}
        scope={resolvedScope}
        sessionKey={sessionKey}
        workMode={workMode}
        sessionId={resolvedScope === 'session' ? (sessionId ?? undefined) : undefined}
        instanceKey={instanceKey}
        packageId={packageId}
        setDraft={setDraft}
        selectedTarget={selectedTarget}
        onReadySettled={onReadySettled}
      />
    ) : null;
  }

  if (mountOnly || !runtime || !registry || !hasTarget || sessionId === null || !scope || !scope.mounted || !selection) {
    return <>{mounts()}</>;
  }
  const { shown } = selection;
  const overflowInstances = overflow ? selection.matching.filter(
    (instance) => !shown.some((visible) => visible.key === instance.key),
  ) : [];
  const renderInstance = (instance: WebUIInstanceSnapshot, hidden = false) => (
    <div
      key={instance.key}
      className={`webui-host-instance ${instanceClassName ?? ''}`.trim()}
      data-testid="webui-host-instance"
      data-variant={instance.key}
      onClick={onActivate ? (event) => {
        if (event.defaultPrevented) return;
        const control = event.target instanceof Element ? event.target.closest('button, [role="button"]') : null;
        if (!control || control.hasAttribute('disabled') || control.getAttribute('aria-disabled') === 'true') return;
        const target = runtime.getInstance(instance.key)?.target;
        if (target) {
          onActivate(target);
          if (hidden) overflow?.onActivate?.();
        }
      } : undefined}
    >
      <WebUIInstanceView
        key={mountHandle?.mountLeaseId}
        runtime={runtime}
        registry={registry}
        instanceKey={instance.key}
        mountLeaseId={mountHandle?.mountLeaseId}
        styles={styles}
        hostSessionId={viewContext.sessionId}
        selected={!!selectedTarget && selectedTarget.sessionId === instance.target.sessionId
          && selectedTarget.packageId === instance.target.packageId
          && selectedTarget.instanceKey === instance.target.instanceKey}
      />
    </div>
  );

  const overflowPortal = overflow?.container && overflowInstances.length > 0
    ? createPortal(overflowInstances.map((instance) => renderInstance(instance, true)), overflow.container)
    : null;

  if (shown.length === 0) {
    return <>{mounts()}{overflowPortal}</>;
  }

  return (
    <>
      {mounts()}
      <div
        className={`webui-host flex ${layout === 'row' ? 'flex-row items-center' : 'flex-col'} gap-2 ${className ?? ''}`.trim()}
        style={style}
        data-testid="webui-host"
        data-variant={slotId}
        data-connected={scope.connected ? 'true' : 'false'}
      >
        {shown.map((instance) => renderInstance(instance))}
      </div>
      {overflowPortal}
    </>
  );
}
