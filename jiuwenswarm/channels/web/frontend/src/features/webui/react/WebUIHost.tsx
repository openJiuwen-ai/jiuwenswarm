/**
 * 槽位宿主：订阅所属挂载区的实例表，每个实例交给独立的内部实例视图。
 * 实例增删通过范围订阅处理，内容更新由实例视图自己订阅；更新 A 不执行 B 的适配器。
 * 服务端帧排在前面，页内实例按首次登记顺序排在其后，两者共用槽位的显示名额。
 */

import { useEffect, useMemo, useState, useSyncExternalStore, type CSSProperties, type ReactNode } from 'react';
import { preferenceVersion, subscribePreferences } from '../client/preferences.ts';
import type { WebUIRendererRegistry, WebUIStyleOverrides } from '../renderer/types.ts';
import type { WebUIMountHandle, WebUIMountOptions, WebUIRuntime } from '../runtime/types.ts';
import type { WebUINormalizedTarget } from '../contracts/normalized.ts';
import { componentCatalog } from '../catalog/componentCatalog.ts';
import type { WebUISlotScope } from '../catalog/types.ts';
import type { ExtensionContext } from '../../webuiExtensionsV2/extensionSdkTypes';
import { WebUIExtensionSlot } from '../../webuiExtensionsV2/WebUIExtensionRoot';
import { WebUIInstanceView } from './WebUIInstanceView.tsx';
import { useOptionalWebUIAppContext } from './WebUIProvider.tsx';
import { selectSlotInstances } from './slotSelection.ts';
import { useWebUISlotContext } from './WebUISlotContext.ts';

const noopSubscribe = (): (() => void) => () => undefined;
const noopVersion = (): number => 0;

export interface WebUIHostProps {
  slotId: string;
  /**
   * The conversation as the local service knows it, for a session slot that is not read from the page
   * context. Omitted, the page context supplies it; null when another service owns the conversation.
   */
  sessionId?: string | null;
  scope?: WebUISlotScope;
  /** The key of the new conversation a draft view belongs to. */
  draftId?: string;
  workMode?: ExtensionContext['workMode'];
  setDraft?: (text: string) => void;
  /** Starts the draft on another workspace source; offered to the view as ops.conversation.setService. */
  setService?: (serviceId: string) => void | Promise<void>;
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
  sessionId: sessionOverride,
  scope: scopeOverride,
  draftId,
  workMode,
  setDraft,
  setService,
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
  const isApplicationSlot = resolvedScope === 'application';
  // The conversation as the local service knows it: null for a conversation that another service owns.
  const serviceSessionId = sessionOverride === undefined ? (isApplicationSlot ? '' : viewContext.sessionId) : sessionOverride;
  // The conversation as this page knows it: a browser session, a draft, or the application scope. The instance
  // table and the page views of this slot follow it, whichever service owns the conversation.
  const tableSessionId = resolvedScope === 'draft' ? draftId ?? null
    : isApplicationSlot ? '' : viewContext.sessionKey ?? sessionOverride ?? serviceSessionId;
  const legalScope = !!slotRule?.scopes.includes(resolvedScope) && !slotRule.declarationOnly;
  // Only the local service is asked for frames, and only for a conversation it knows.
  const asksService = resolvedScope !== 'draft' && legalScope
    && (isApplicationSlot ? serviceSessionId === '' : !!serviceSessionId);
  // A draft and a conversation of another service still show what the packages of this page register.
  const showsTable = legalScope && tableSessionId !== null;
  const [mountHandle, setMountHandle] = useState<WebUIMountHandle | null>(null);
  const preference = useSyncExternalStore(subscribePreferences, preferenceVersion, preferenceVersion);

  const scopeStore = useMemo<WebUIHostScopeStore | null>(() => {
    if (!runtime || !showsTable || tableSessionId === null) {
      return null;
    }
    return {
      subscribe: (listener: () => void) => runtime.subscribeScope(tableSessionId, slotId, listener),
      getVersion: () => runtime.getScopeVersion(tableSessionId, slotId),
    };
  }, [runtime, tableSessionId, slotId, showsTable]);

  const version = useSyncExternalStore(
    scopeStore ? scopeStore.subscribe : noopSubscribe,
    scopeStore ? scopeStore.getVersion : noopVersion,
    scopeStore ? scopeStore.getVersion : noopVersion,
  );

  useEffect(() => {
    if (!runtime) return undefined;
    const options = { ...mountOptions, instanceKey, packageId, scope: resolvedScope };
    const service = asksService && serviceSessionId !== null
      ? runtime.mountSlot(serviceSessionId, slotId, options) : undefined;
    // Only the runtime address that the page displays holds its page frames. It can differ from the
    // local service address, or have no service address at all (a draft or a remote conversation).
    const table = showsTable && tableSessionId !== null && (!service || service.sessionId !== tableSessionId)
      ? runtime.mountSlot(tableSessionId, slotId, { ...options, notifyReady: false }) : service;
    setMountHandle(table ?? null);
    void service?.notifyReady();
    return () => {
      if (table !== service) table?.release();
      service?.release();
    };
  }, [runtime, serviceSessionId, tableSessionId, slotId, instanceKey, packageId, asksService, showsTable,
    mountOptions, resolvedScope]);

  const scope = useMemo(
    () => (runtime && showsTable && tableSessionId !== null ? runtime.getScopeSnapshot(tableSessionId, slotId) : null),
    [runtime, tableSessionId, slotId, version, showsTable],
  );
  // The selection every consumer of a slot applies, the entry dialog included. A preference change
  // re-reads the visibility of each frame.
  const selection = useMemo(() => (runtime && showsTable && tableSessionId !== null && scope
    ? selectSlotInstances(runtime, tableSessionId, slotId, { instanceKey, packageId }) : null),
  [runtime, tableSessionId, slotId, instanceKey, packageId, scope, preference]);

  /** Mount the page views of this slot and tell them it is ready. */
  function mounts(): ReactNode {
    return legalScope && mountLocal && (isApplicationSlot || tableSessionId !== null)
      ? <WebUIExtensionSlot mountOnly slot={slotId} scope={resolvedScope} sessionKey={tableSessionId ?? undefined}
        workMode={workMode}
        sessionId={resolvedScope === 'session' ? serviceSessionId ?? undefined : undefined} instanceKey={instanceKey}
        packageId={packageId} setDraft={setDraft} setService={setService} selectedTarget={selectedTarget} />
      : null;
  }

  if (!runtime || !registry || !showsTable || tableSessionId === null || !scope?.mounted || !selection) {
    return <>{mounts()}</>;
  }
  const { shown } = selection;

  if (shown.length === 0) {
    return <>{mounts()}</>;
  }

  return (
    <>
      {mounts()}
      <div
        className={`webui-host flex ${layout === 'row' ? 'flex-row items-center' : 'flex-col'} gap-2 ${className ?? ''}`.trim()}
        style={style}
        data-testid="webui-host"
        data-variant={slotId}
        data-connected={scope?.connected ? 'true' : 'false'}
      >
        {shown.map((instance) => (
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
              if (target) onActivate(target);
            } : undefined}
          >
            <WebUIInstanceView
              key={mountHandle?.mountLeaseId}
              runtime={runtime}
              registry={registry}
              instanceKey={instance.key}
              mountLeaseId={mountHandle?.mountLeaseId}
              styles={styles}
              hostSessionId={viewContext.sessionKey ?? viewContext.sessionId}
              selected={!!selectedTarget && selectedTarget.sessionId === instance.target.sessionId
                && selectedTarget.packageId === instance.target.packageId
                && selectedTarget.instanceKey === instance.target.instanceKey}
            />
          </div>
        ))}
      </div>
    </>
  );
}
