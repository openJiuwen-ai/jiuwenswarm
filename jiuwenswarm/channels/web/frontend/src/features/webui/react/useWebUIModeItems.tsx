import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { useTranslation } from 'react-i18next';
import type { ChatModeOption } from '../../../types';
import type { LocalizedText } from '../catalog/components/localizedText.ts';
import { preferenceVersion, readInstanceVisibility, subscribePreferences } from '../client/preferences.ts';
import type { WebUINormalizedTarget } from '../contracts/normalized.ts';
import { resolveLocalizedText } from '../renderer/useLocalizedText.ts';
import type { WebUIMountHandle, WebUIRuntime } from '../runtime/types.ts';
import { useOptionalWebUIAppContext } from './WebUIProvider.tsx';
import type { ExtensionContext } from '../../webuiExtensionsV2/extensionSdkTypes';
import { WebUIExtensionSlot, useWebUIExtensionContext } from '../../webuiExtensionsV2/WebUIExtensionRoot';

export const CHAT_MODE_MENU_SLOT = 'conversation.input.mode.menu';
export const TASK_MODE_MENU_SLOT = 'task.mode.menu';
export const TASK_MODE_MAIN_SLOT = 'task.mode.main';

export interface WebUIModeMenuItem {
  /** Opaque instance key in the runtime instance table. */
  key: string;
  target: WebUINormalizedTarget;
  title: string;
  description?: string;
  icon?: string;
  disabled: boolean;
  /** Whether the ModeItem root declared an upstream ui.click action. */
  hasClickEvent: boolean;
  revision: number;
  localFrameId: number;
}

const noopSubscribe = (): (() => void) => () => undefined;
const emptySnapshot = () => '';
const noItems: readonly WebUIModeMenuItem[] = Object.freeze([]);

interface SharedModeMenuOwner {
  handle: WebUIMountHandle;
  consumers: number;
}

const owners = {
  [TASK_MODE_MENU_SLOT]: new WeakMap<WebUIRuntime, SharedModeMenuOwner>(),
  [CHAT_MODE_MENU_SLOT]: new WeakMap<WebUIRuntime, SharedModeMenuOwner>(),
};
type ModeMenuSlot = keyof typeof owners;

function acquireModeMenuOwner(runtime: WebUIRuntime, slot: ModeMenuSlot): WebUIMountHandle {
  const modeMenuOwners = owners[slot];
  const existing = modeMenuOwners.get(runtime);
  if (existing) {
    existing.consumers += 1;
    return existing.handle;
  }
  const handle = runtime.mountSlot('', slot, { scope: 'application' });
  modeMenuOwners.set(runtime, { handle, consumers: 1 });
  void handle.notifyReady();
  return handle;
}

function releaseModeMenuOwner(runtime: WebUIRuntime, slot: ModeMenuSlot, handle: WebUIMountHandle): void {
  const modeMenuOwners = owners[slot];
  const existing = modeMenuOwners.get(runtime);
  if (!existing || existing.handle !== handle) return;
  existing.consumers -= 1;
  if (existing.consumers > 0) return;
  modeMenuOwners.delete(runtime);
  handle.release();
}

function visibleModeItem(runtime: WebUIRuntime, key: string) {
  const instance = runtime.getInstance(key);
  const frame = instance?.frame;
  if (!instance || !frame || frame.tree.component !== 'ModeItem') return;
  try {
    if (readInstanceVisibility(frame)) return { instance, frame };
  } catch {
    return;
  }
}

/** A queued selection can outlive its plugin contribution. */
export function isChatModeOptionAvailable(runtime: WebUIRuntime, option: ChatModeOption): boolean {
  const scope = runtime.getScopeSnapshot('', CHAT_MODE_MENU_SLOT);
  return scope.mounted && scope.instanceKeys.some((key) => {
    const item = visibleModeItem(runtime, key);
    if (!item?.instance.connected || item.frame.tree.props.disabled === true) return false;
    const { packageId, instanceKey } = item.instance.target;
    return packageId === option.package_id && instanceKey === option.instance_key;
  });
}

/**
 * Shares an application-scoped mount per runtime and menu slot, exposing structured
 * `ModeItem` declarations for the host mode switcher to render with native menu DOM and styles.
 */
export function useWebUIModeItems({
  enabled = true,
  slot = TASK_MODE_MENU_SLOT,
  workMode,
}: {
  enabled?: boolean;
  slot?: ModeMenuSlot;
  workMode?: ExtensionContext['workMode'];
} = {}) {
  const context = useOptionalWebUIAppContext();
  const runtime = context?.runtime;
  const extensions = useWebUIExtensionContext()?.registry;
  const { i18n } = useTranslation();
  const language = i18n.resolvedLanguage ?? i18n.language ?? 'zh';
  const [handle, setHandle] = useState<WebUIMountHandle | null>(null);
  const preferences = useSyncExternalStore(subscribePreferences, preferenceVersion, preferenceVersion);

  const store = useMemo(() => {
    if (!runtime || !enabled) return null;
    return {
      subscribe(listener: () => void) {
        let unsubscribeInstances: (() => void)[] = [];
        const subscribeInstances = () => {
          unsubscribeInstances.forEach((unsubscribe) => unsubscribe());
          unsubscribeInstances = runtime.getScopeSnapshot('', slot).instanceKeys
            .map((key) => runtime.subscribeInstance(key, listener));
        };
        const unsubscribeScope = runtime.subscribeScope('', slot, () => {
          subscribeInstances();
          listener();
        });
        subscribeInstances();
        return () => {
          unsubscribeScope();
          unsubscribeInstances.forEach((unsubscribe) => unsubscribe());
        };
      },
      getSnapshot: () => JSON.stringify([
        runtime.getScopeVersion('', slot),
        ...runtime.getScopeSnapshot('', slot).instanceKeys.map((key) => [
          key,
          runtime.getInstanceVersion(key),
        ]),
      ]),
    };
  }, [runtime, enabled, slot]);

  const version = useSyncExternalStore(
    store?.subscribe ?? noopSubscribe,
    store?.getSnapshot ?? emptySnapshot,
    store?.getSnapshot ?? emptySnapshot,
  );

  const aliveRef = useRef(true);
  useLayoutEffect(() => {
    aliveRef.current = true;
    if (!runtime || !enabled) {
      setHandle(null);
      return () => {
        aliveRef.current = false;
      };
    }
    const owner = acquireModeMenuOwner(runtime, slot);
    setHandle(owner);
    return () => {
      aliveRef.current = false;
      releaseModeMenuOwner(runtime, slot, owner);
    };
  }, [runtime, enabled, slot]);

  const items = useMemo<readonly WebUIModeMenuItem[]>(() => {
    if (!runtime || !enabled || !handle) return noItems;
    const scope = runtime.getScopeSnapshot('', slot);
    if (!scope.mounted) return noItems;
    const resolved: WebUIModeMenuItem[] = [];
    for (const key of scope.instanceKeys) {
      const item = visibleModeItem(runtime, key);
      if (!item) continue;
      const { instance, frame } = item;
      const root = frame.tree;
      const title = resolveLocalizedText(root.props.title as LocalizedText | undefined, language)?.trim();
      if (!title) continue;
      const description = resolveLocalizedText(root.props.description as LocalizedText | undefined, language)?.trim() || undefined;
      const icon = typeof root.props.icon === 'string' ? root.props.icon : undefined;
      const disabled = root.props.disabled === true || !instance.connected;
      resolved.push({
        key,
        target: instance.target,
        title,
        ...(description ? { description } : {}),
        ...(icon ? { icon } : {}),
        disabled,
        hasClickEvent: Object.prototype.hasOwnProperty.call(root.events, 'ui.click'),
        revision: frame.revision,
        localFrameId: instance.localFrameId,
      });
    }
    return resolved;
  }, [runtime, enabled, slot, handle, version, language, preferences]);

  // Confirm displayed frames so upstream ui.click dispatches pass binding liveness checks.
  useEffect(() => {
    if (!runtime || !enabled || items.length === 0) return;
    for (const item of items) {
      runtime.reportDisplayed(item.key, item.revision, item.localFrameId);
    }
  }, [runtime, enabled, items]);

  const activateItem = useCallback((item: WebUIModeMenuItem) => {
    if (!runtime || !handle || item.disabled || !item.hasClickEvent) return;
    const instance = runtime.getInstance(item.key);
    const frame = instance?.frame;
    if (!instance || !frame || frame.tree.component !== 'ModeItem') return;
    runtime.reportDisplayed(item.key, frame.revision, instance.localFrameId);
    const isPage = instance.target.source === 'page';
    const binding = isPage
      ? runtime.bindPageNode(item.key, instance.localFrameId, frame.tree.key, () => aliveRef.current)
      : runtime.bindNode(item.key, instance.localFrameId, frame.tree.key, handle.mountLeaseId);
    void binding.emit('ui.click', {}).finally(() => binding.release());
  }, [runtime, handle]);

  const localViews = enabled && extensions
    ? <WebUIExtensionSlot mountOnly slot={slot} scope="application" workMode={workMode} />
    : null;

  return { items, activateItem, localViews };
}
